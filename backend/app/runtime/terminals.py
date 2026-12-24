"""The owner's own terminals in Code. Each one is a real shell on this computer, started in a project's folder and
joined to a pseudo terminal, so everything that works in a terminal works here: colours, prompts, programs that draw the
whole screen.

A terminal belongs to the server, not to the page. It carries on while its panel is closed or the page is reloaded, and
the last of what it printed is kept so the page can show it again when it comes back.

A shell cannot outlive the server, but what was open can be put back. Every few seconds the open shells of each project
are noted in a file with the last of what each printed, and the next time that project's terminals are asked for after
a restart, a new shell is started for each with the old text above it. Closing a terminal or a project forgets it.

A terminal can also be started to run one command and nothing else, which is how a project's servers are run. That
kind is kept after its command ends, so what it printed last can still be read.

These are for the owner. Agents never reach them: an agent's commands go through its own tools, which are held to the
project's locks and limits."""
import base64
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
import uuid
from pathlib import Path

from dotenv import dotenv_values

WINDOWS = os.name == "nt"
MOST = 8  # terminals open at once in one project
KEPT_BYTES = 512_000  # how much of what a terminal printed is kept for a page that comes back to it
READ_BYTES = 65_536
MOST_INPUT = 100_000  # characters taken in one go, which covers a large paste
MOST_COLS, MOST_ROWS = 500, 200
NOTED_BYTES = 200_000  # how much of that is noted on disk, to be shown again after the server restarts
NOTE_SECONDS = 5  # how often what is open is noted
RESTORED = "\r\n\x1b[2m[the server restarted: what is above is from before, and this is a new shell]\x1b[0m\r\n"
EXTRA = "TERMINAL_SHELLS"  # more shells, set by the owner: "Name=command with arguments; Other name=command"

open_terminals = {}  # id -> Terminal
guard = threading.Lock()
noting = {"thread": None, "stopped": False, "last": {}}  # the one thread that notes what is open, and what it last wrote for each project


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


# So the page can tell one command from the next, a shell is asked to say three things each time it shows its prompt:
# the command that just ran, how it ended, and that a prompt starts here. It says them in the way terminals already
# agree on, which draws nothing. A shell that is not asked simply says nothing, and works as it always does.
POWERSHELL_MARKS = r"""
$global:__codeShown = $function:prompt
$global:__codeLast = $null
function global:prompt {
    $ok = $?
    $code = $global:LASTEXITCODE
    $e = [char]27
    $b = [char]7
    $said = ''
    $last = Get-History -Count 1
    if ($null -eq $global:__codeLast) {
        if ($last) { $global:__codeLast = $last.Id } else { $global:__codeLast = 0 }
    } elseif ($last -and $last.Id -ne $global:__codeLast) {
        $global:__codeLast = $last.Id
        if ($ok) { $ended = 0 } elseif ($code) { $ended = $code } else { $ended = 1 }
        $text = $last.CommandLine.Replace('\', '\\').Replace("`r", '').Replace("`n", '\n').Replace([string][char]7, '').Replace([string][char]27, '')
        $said = "$e]633;E;$text$b$e]133;D;$ended$b"
    }
    $global:LASTEXITCODE = $code
    $said + "$e]133;A$b" + (& $global:__codeShown)
}
"""
BASH_MARKS = r"""
[ -f ~/.bashrc ] && . ~/.bashrc
__code_mark() {
    local ended=$? now text
    now=$(HISTTIMEFORMAT= history 1 | awk '{print $1}')
    if [ -z "${__code_last+set}" ]; then
        __code_last=$now
    elif [ -n "$now" ] && [ "$now" != "$__code_last" ]; then
        __code_last=$now
        text=$(HISTTIMEFORMAT= history 1 | sed -e 's/^ *[0-9]* *//' -e 's/[\\]/&&/g' | tr -d '\007\033' | awk 'NR>1{printf "%s","\\n"}{printf "%s",$0}')
        printf '\033]633;E;%s\007\033]133;D;%s\007' "$text" "$ended"
    fi
    printf '\033]133;A\007'
}
PROMPT_COMMAND="__code_mark${PROMPT_COMMAND:+;$PROMPT_COMMAND}"
"""
COMMAND_SAID = re.compile(r"\x1b\]633;E;[^\x07]*\x07")  # a command a shell said it ran, which is not said again when its text is shown after a restart


def with_marks(command):
    """The command that starts a shell, changed so the shell marks its prompts, for the shells that can be asked to.
    Nothing of the owner's own set-up is touched: theirs is loaded first and the marks are added for this one shell."""
    program = Path(command[0]).name.lower().removesuffix(".exe")

    if program in ("pwsh", "powershell"):
        return [*command, "-NoExit", "-EncodedCommand", base64.b64encode(POWERSHELL_MARKS.encode("utf-16-le")).decode()]

    if program == "bash":
        from app.tools import file_tools

        marks = file_tools.WORKSPACE / "terminals" / "bash-marks.sh"
        marks.parent.mkdir(parents=True, exist_ok=True)
        marks.write_text(BASH_MARKS, encoding="utf-8", newline="\n")

        return [command[0], "--rcfile", str(marks), *[word for word in command[1:] if word != "--login"]]

    return command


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


# What a terminal is not given of this service's own settings. DATABASE_URL is where the service keeps its own data: a
# project that reads the same name would write into it. The GitHub ones are the token this service uses for its own
# work on GitHub, which is usually cut down to a few repositories: git and gh take such a token over the owner's own
# sign-in, so with it in a terminal the owner could do less than they can anywhere else, such as not make a repository.
# A project that sets any of these in its own .env still gets its own.
NOT_PASSED_ON = {"DATABASE_URL", "GITHUB_TOKEN", "GH_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"}
PROJECT_FILE = ".env"  # a project's own settings, which its terminals are given the way an editor gives them


def held_back(environment, names):
    """An environment without the settings named, whatever case they are written in: Windows does not tell cases apart."""
    gone = {name.upper() for name in names}

    return {name: value for name, value in environment.items() if name.upper() not in gone}


def clean_environment(*places):
    """What a shell is started with: everything the server has, keys for the model providers included, since this is
    the owner's own computer and their own terminal. The one thing held back is the address of this service's database.
    On top of that come the project's own settings from its .env file, the nearest folder last, so a project's database
    is the project's."""
    environment = {name: value for name, value in os.environ.items() if name not in NOT_PASSED_ON}

    for place in places:
        try:
            environment.update({name: value for name, value in dotenv_values(Path(place) / PROJECT_FILE).items() if value is not None})
        except OSError:
            pass

    if not WINDOWS:
        environment.update(TERM="xterm-256color", COLORTERM="truecolor")

    return environment


class PosixShell:
    """A shell on a pseudo terminal, on Linux and macOS."""

    def __init__(self, command, folder, cols, rows, environment):
        import pty

        self.inside, outside = pty.openpty()
        self.resize(cols, rows)
        self.process = subprocess.Popen(
            command, cwd=folder, env=environment, stdin=outside, stdout=outside, stderr=outside, close_fds=True,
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

    def __init__(self, command, folder, cols, rows, environment):
        try:
            from winpty import PtyProcess
        except ImportError:
            raise Refused("The terminal needs the pywinpty package, which is not installed yet. Run start.bat restart.")

        self.process = PtyProcess.spawn(command, cwd=folder, env=environment, dimensions=(rows, cols))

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
    def __init__(self, project_id, number, name, command, folder, cols, rows, kept=False, environment=None, before=b""):
        self.id = uuid.uuid4().hex
        self.project_id = project_id
        self.number = number
        self.name = name
        self.is_kept = kept  # it stays, with what it printed, after its command has ended
        self.kept = bytearray(before)  # what the shell this one stands in for had printed, when it is put back after a restart
        self.begins = 0  # how many bytes were printed before the first one still kept
        self.shown_upto = len(before)  # how far some page has already been sent what it printed. A page that comes back is sent that part again, as old
        self.ended = False
        self.code = None
        self.lock = threading.Lock()
        self.shell = (WindowsShell if WINDOWS else PosixShell)(command, folder, cols, rows, environment or clean_environment())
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


def notes():
    """Where what is open is noted: with the app's own files, never in a project."""
    from app.tools import file_tools

    return file_tools.WORKSPACE / "terminals"


def note_once():
    """Writes down the open shells of each project that has any, and forgets a project that has none left."""
    with guard:
        mine = {}

        for terminal in open_terminals.values():
            if not terminal.is_kept and not terminal.ended:
                mine.setdefault(str(terminal.project_id), []).append(terminal)

    place = notes()

    for project_id, found in mine.items():
        noted = json.dumps([{"name": terminal.name, "number": terminal.number, "text": COMMAND_SAID.sub("", terminal.text()[-NOTED_BYTES:])} for terminal in sorted(found, key=lambda terminal: terminal.number)])

        if noting["last"].get(project_id) != noted:
            place.mkdir(parents=True, exist_ok=True)
            (place / f"{project_id}.json").write_text(noted, encoding="utf-8")
            noting["last"][project_id] = noted

    for project_id in [project_id for project_id in noting["last"] if project_id not in mine]:
        forget_noted(project_id)


def forget_noted(project_id):
    noting["last"].pop(str(project_id), None)
    (notes() / f"{project_id}.json").unlink(missing_ok=True)


def keep_noting():
    """Starts the thread that notes what is open, once."""
    def run():
        while not noting["stopped"]:
            time.sleep(NOTE_SECONDS)

            try:
                if not noting["stopped"]:
                    note_once()
            except OSError:
                pass  # a full disk or a locked file: tried again at the next pass

    if noting["thread"] is None or not noting["thread"].is_alive():
        noting["stopped"] = False
        noting["thread"] = threading.Thread(target=run, daemon=True, name="terminal-notes")
        noting["thread"].start()


def restore(project):
    """Puts back the shells a project had open when the server last stopped: a new shell for each, of the same kind,
    with what the old one had printed above it. Does nothing when the project has terminals open or nothing was noted."""
    file = notes() / f"{project.id}.json"

    with guard:
        if any(terminal.project_id == project.id for terminal in open_terminals.values()) or str(project.id) in noting["last"]:
            return

    try:
        noted = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return

    file.unlink(missing_ok=True)
    found = shells()

    for was in noted if isinstance(noted, list) else []:
        try:
            start(project, was.get("name") if was.get("name") in found else None, before=(str(was.get("text", "")) + RESTORED).encode("utf-8"))
        except (Refused, AttributeError):
            continue


def start(project, shell=None, cols=80, rows=24, run=None, inside="", name=None, before=b"", settings=None, without=()):
    """Starts a shell in the project's folder. shell is one of the names from shells(), or None for the first of them.
    With run, it runs that one command instead, in the folder `inside` the project, under the name given, and is kept
    after the command ends. settings are set for what it runs, over what it would be started with anyway, and the
    settings named in without are held back from it, wherever they came from."""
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
        command = with_marks(found[name])
    else:
        command = one_command(run)

    with guard:
        mine = [terminal for terminal in open_terminals.values() if terminal.project_id == project.id and not terminal.ended]

        if len(mine) >= MOST:
            raise Refused(f"{MOST} terminals are open in this project already. Close one first.")

        number = max((terminal.number for terminal in mine), default=0) + 1

        try:
            terminal = Terminal(project.id, number, name, command, str(folder), cols, rows, kept=run is not None, environment=held_back({**clean_environment(project.path, folder), **(settings or {})}, without), before=before)
        except OSError as error:
            raise Refused(f"{name} could not be started: {error}")

        open_terminals[terminal.id] = terminal

    keep_noting()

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

    if not noting["stopped"]:
        try:
            note_once()  # so one that was closed on purpose is not put back if the server stops before the next pass
        except OSError:
            pass


def close_all(project_id=None):
    """Ends every terminal of one project, which is then forgotten, or every terminal there is when the server stops,
    which are noted one last time so they can be put back."""
    if project_id is None:
        noting["stopped"] = True

        try:
            note_once()
        except OSError:
            pass
    else:
        forget_noted(project_id)

    with guard:
        going = [terminal for terminal in open_terminals.values() if project_id is None or terminal.project_id == project_id]

    for terminal in going:
        close(terminal)
