"""The owner's own terminals in Code. Each one is a real shell on this computer, started in a project's folder and
joined to a pseudo terminal, so everything that works in a terminal works here: colours, prompts, programs that draw the
whole screen.

A terminal belongs to the server, not to the page. It carries on while its panel is closed or the page is reloaded, and
the last of what it printed is kept so the page can show it again when it comes back. Nothing is written to disk and
nothing outlives the server.

A terminal can also be started to run one command and nothing else, which is how a project's servers are run. That
kind is kept after its command ends, so what it printed last can still be read.

These are for the owner. Agents never reach them: an agent's commands go through its own tools, which are held to the
project's locks and limits."""
import os
import shutil
import signal
import subprocess
import threading
import uuid
from pathlib import Path

WINDOWS = os.name == "nt"
MOST = 8  # terminals open at once in one project
KEPT_BYTES = 512_000  # how much of what a terminal printed is kept for a page that comes back to it
READ_BYTES = 65_536
MOST_INPUT = 100_000  # characters taken in one go, which covers a large paste
MOST_COLS, MOST_ROWS = 500, 200
EXTRA = "TERMINAL_SHELLS"  # more shells, set by the owner: "Name=command with arguments; Other name=command"

open_terminals = {}  # id -> Terminal
guard = threading.Lock()


class Refused(Exception):
    """The terminal could not be started, with a reason the page can show."""


def git_bash():
    """Git's own bash on Windows. Plain bash on the path there is usually the one that starts Linux, which is offered as itself."""
    git = shutil.which("git")
    bash = Path(git).resolve().parent.parent / "bin" / "bash.exe" if git else None

    return [str(bash), "--login", "-i"] if bash and bash.is_file() else None


def on_path(*command):
    return lambda: [shutil.which(command[0]), *command[1:]] if shutil.which(command[0]) else None


def known():
    """Each shell this computer might have: a name for the page and how to find it. The first one found is the one a
    new terminal starts with."""
    if WINDOWS:
        return [
            ("PowerShell", on_path("pwsh.exe", "-NoLogo")), ("Windows PowerShell", on_path("powershell.exe", "-NoLogo")),
            ("Command Prompt", on_path("cmd.exe")), ("Git Bash", git_bash), ("Linux (WSL)", on_path("wsl.exe")),
        ]

    own = os.environ.get("SHELL")  # the one this person has chosen for themselves comes first

    return [(Path(own).name, on_path(own, "-i"))] * bool(own) + [(name, on_path(name, "-i")) for name in ("bash", "zsh", "sh")]


def extra():
    """Shells the owner added in TERMINAL_SHELLS. One whose program is not on this computer is left out, like any other."""
    import shlex

    found = []

    for entry in (os.getenv(EXTRA) or "").split(";"):
        name, _, command = entry.partition("=")
        words = shlex.split(command, posix=not WINDOWS) if command.strip() else []

        if name.strip() and words:
            found.append((name.strip(), on_path(*words)))

    return found


def shells():
    """The shells that can be started here, by name, each once. The owner's own come first."""
    found = {}

    for name, find in [*extra(), *known()]:
        if name not in found:
            command = find()

            if command:
                found[name] = command

    return found


NOT_PASSED_ON = {"DATABASE_URL"}  # where this service keeps its own data. A project that reads the same name would write into it


def clean_environment():
    """What a shell is started with: everything the server has, keys for the model providers included, since this is
    the owner's own computer and their own terminal. The one thing held back is the address of this service's database."""
    environment = {name: value for name, value in os.environ.items() if name not in NOT_PASSED_ON}

    if not WINDOWS:
        environment.update(TERM="xterm-256color", COLORTERM="truecolor")

    return environment


class PosixShell:
    """A shell on a pseudo terminal, on Linux and macOS."""

    def __init__(self, command, folder, cols, rows):
        import pty

        self.inside, outside = pty.openpty()
        self.resize(cols, rows)
        self.process = subprocess.Popen(
            command, cwd=folder, env=clean_environment(), stdin=outside, stdout=outside, stderr=outside, close_fds=True,
            start_new_session=True, preexec_fn=self.take_terminal,  # its own group, so closing it ends what it started too
        )
        os.close(outside)

    @staticmethod
    def take_terminal():
        import fcntl
        import termios

        fcntl.ioctl(0, termios.TIOCSCTTY, 0)  # the pseudo terminal becomes the shell's own, so Ctrl+C reaches what runs in it

    def read(self):
        try:
            return os.read(self.inside, READ_BYTES) or None
        except OSError:
            return None  # the shell has gone

    def write(self, data):
        while data:
            data = data[os.write(self.inside, data):]

    def resize(self, cols, rows):
        import fcntl
        import struct
        import termios

        fcntl.ioctl(self.inside, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def started_here(self):
        """Everything still running that was started in this terminal. A shell puts what it runs in the background in a
        group of its own, so the shell's group alone would miss it. All of it shares the shell's session."""
        found = []

        for entry in Path("/proc").glob("[0-9]*"):  # not there on macOS, where only the shell's own group is ended
            try:
                session = int((entry / "stat").read_text().rsplit(")", 1)[1].split()[3])
            except (OSError, ValueError, IndexError):
                continue

            if session == self.process.pid and int(entry.name) != self.process.pid:
                found.append(int(entry.name))

        return found

    def close(self):
        rest = self.started_here()

        for sign in (signal.SIGHUP, signal.SIGKILL):
            try:
                os.killpg(self.process.pid, sign)
                self.process.wait(timeout=2)
                break
            except ProcessLookupError:
                break
            except subprocess.TimeoutExpired:
                continue

        for pid in rest:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

        try:
            os.close(self.inside)
        except OSError:
            pass

    def wait(self):
        return self.process.wait()


class WindowsShell:
    """A shell on a Windows pseudo console, through the pywinpty package."""

    def __init__(self, command, folder, cols, rows):
        try:
            from winpty import PtyProcess
        except ImportError:
            raise Refused("The terminal needs the pywinpty package, which is not installed yet. Run start.bat restart.")

        self.process = PtyProcess.spawn(command, cwd=folder, env=clean_environment(), dimensions=(rows, cols))

    def read(self):
        try:
            return self.process.read(READ_BYTES).encode("utf-8")  # empty when there was nothing yet, which is not the end
        except Exception:
            return None  # the shell has gone

    def write(self, data):
        self.process.write(data.decode("utf-8", "replace"))

    def resize(self, cols, rows):
        self.process.setwinsize(rows, cols)

    def close(self):
        self.process.terminate(force=True)

    def wait(self):
        return self.process.wait()


def one_command(command):
    """How one command line is run without a shell staying open after it: by the command shell every computer of this
    kind has."""
    return [shutil.which("cmd.exe") or "cmd.exe", "/d", "/s", "/c", command] if WINDOWS else [shutil.which("sh") or "/bin/sh", "-c", command]


class Terminal:
    def __init__(self, project_id, number, name, command, folder, cols, rows, kept=False):
        self.id = uuid.uuid4().hex
        self.project_id = project_id
        self.number = number
        self.name = name
        self.is_kept = kept  # it stays, with what it printed, after its command has ended
        self.kept = bytearray()
        self.begins = 0  # how many bytes were printed before the first one still kept
        self.ended = False
        self.code = None
        self.lock = threading.Lock()
        self.shell = (WindowsShell if WINDOWS else PosixShell)(command, folder, cols, rows)
        threading.Thread(target=self.listen, daemon=True, name=f"terminal-{self.id}").start()

    def listen(self):
        """Keeps what the shell prints, until the shell ends."""
        while (data := self.shell.read()) is not None:
            with self.lock:
                self.kept += data
                over = len(self.kept) - KEPT_BYTES

                if over > 0:
                    del self.kept[:over]
                    self.begins += over

        try:
            self.code = self.shell.wait()
        finally:
            self.ended = True

    def since(self, after):
        """What was printed after the first `after` bytes, and how many bytes have been printed up to the end of it. A
        page that asks for something no longer kept, or for more than there ever was, gets everything that is kept."""
        with self.lock:
            end = self.begins + len(self.kept)
            start = after if self.begins <= after <= end else self.begins

            return bytes(self.kept[start - self.begins:start - self.begins + READ_BYTES]), min(start + READ_BYTES, end)

    def shown(self):
        return {"id": self.id, "name": self.name, "number": self.number, "kept": self.is_kept, "ended": self.ended}

    def text(self):
        """What it printed that is still kept, as text."""
        with self.lock:
            return bytes(self.kept).decode("utf-8", "replace")


def start(project, shell=None, cols=80, rows=24, run=None, inside="", name=None):
    """Starts a shell in the project's folder. shell is one of the names from shells(), or None for the first of them.
    With run, it runs that one command instead, in the folder `inside` the project, under the name given, and is kept
    after the command ends."""
    folder = (Path(project.path) / inside).resolve()

    if not Path(project.path).is_dir():
        raise Refused("That project's folder is no longer on this computer.")

    if not folder.is_dir() or not folder.is_relative_to(Path(project.path).resolve()):
        raise Refused("That folder is not in the project.")

    if run is None:
        found = shells()

        if not found:
            raise Refused("No shell was found on this computer.")

        if shell is not None and shell not in found:
            raise Refused("That shell is not on this computer.")

        name = shell or next(iter(found))
        command = found[name]
    else:
        command = one_command(run)

    with guard:
        mine = [terminal for terminal in open_terminals.values() if terminal.project_id == project.id and not terminal.ended]

        if len(mine) >= MOST:
            raise Refused(f"{MOST} terminals are open in this project already. Close one first.")

        number = max((terminal.number for terminal in mine), default=0) + 1

        try:
            terminal = Terminal(project.id, number, name, command, str(folder), cols, rows, kept=run is not None)
        except OSError as error:
            raise Refused(f"{name} could not be started: {error}")

        open_terminals[terminal.id] = terminal

    return terminal


def of(project_id):
    """The terminals running in a project, oldest first. One whose shell has ended is forgotten here."""
    with guard:
        for gone in [terminal.id for terminal in open_terminals.values() if terminal.ended and not terminal.is_kept]:
            del open_terminals[gone]

        return sorted((terminal for terminal in open_terminals.values() if terminal.project_id == project_id), key=lambda terminal: terminal.number)


def find(project_id, terminal_id):
    terminal = open_terminals.get(terminal_id)

    if terminal is None or terminal.project_id != project_id:
        raise LookupError("Terminal not found")

    return terminal


def close(terminal):
    """Ends the shell and everything it started, and forgets the terminal."""
    with guard:
        open_terminals.pop(terminal.id, None)

    terminal.shell.close()


def close_all(project_id=None):
    """Ends every terminal of one project, or every terminal there is when the server stops."""
    with guard:
        going = [terminal for terminal in open_terminals.values() if project_id is None or terminal.project_id == project_id]

    for terminal in going:
        close(terminal)
