import asyncio
import functools
import logging
import os
import re
import shlex
import shutil
import subprocess
import threading
from pathlib import Path

from app.runtime import locks
from app.runtime.types import Tool

LOG = logging.getLogger("uvicorn.error")

MUTATING = {"write_file", "edit_file", "run_command", "download_repo", "rename_symbol", "git_branch"}  # tools that can change the workspace
LEFT_OUT = [".git/", "node_modules/", ".venv/", "venv/", "__pycache__/", ".cache/", ".pytest_cache/", ".next/"]
MAX_FILE_BYTES = 50_000_000  # a bigger file is left out of snapshots, so one huge download cannot fill the disk
GIT_SECONDS = 120
GC_EVERY = 25  # snapshots between tidy-ups of the store
MAX_LISTED_FILES = 60  # the most files an approval card lists for one phase
LISTED = 20
SUBJECT = re.compile(r"^seq=(\d+|-) \| (.*)$")
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", re.M)  # where a change begins on the new side, and how many lines it is there
END_OF_JOB = "the end of the job"  # the label of the snapshot taken when a run stops working, so what it changed has an end as well as a start
ABSENT = "0" * 40  # what git calls a file that is not there
BUSY = {}  # one lock for each store: an agent's step and the owner's review use the same store, and must not do so at once


def one_at_a_time(method):
    """Keeps two uses of one store apart. The same thread may come back in, since going back first saves the present."""
    @functools.wraps(method)
    def held(self, *args, **kwargs):
        with BUSY.setdefault(str(self.git_dir), threading.RLock()):
            return method(self, *args, **kwargs)

    return held


def locked_note(done):
    """A few words for the files a revert left alone because the owner has locked them."""
    count = done.get("locked", 0)

    return f", {count} locked file{'s' if count != 1 else ''} left as {'they are' if count != 1 else 'it is'}" if count else ""


def one_line(text, limit=80):
    return " ".join(str(text).split())[:limit] or "a step"


READ_ONLY_COMMANDS = {
    "ls", "dir", "cat", "head", "tail", "pwd", "echo", "printf", "wc", "du", "df", "tree", "stat", "file", "which", "type", "whoami",
    "grep", "egrep", "fgrep", "rg", "find", "diff", "cmp", "sort", "uniq", "cut", "tr", "date", "env", "printenv", "uname", "id",
    "hostname", "basename", "dirname", "realpath", "readlink", "nproc", "free", "ps", "true", "sleep", "md5sum", "sha256sum",
}
READ_ONLY_GIT = {"status", "log", "diff", "show", "rev-parse", "ls-files", "blame", "remote", "branch", "describe", "shortlog"}
VERSION_FLAGS = {"--version", "-v", "-V", "version"}
HARMLESS_REDIRECTS = re.compile(r"\d?>\s*/dev/null|\d>&\d")
SEPARATORS = re.compile(r"&&|\|\||[;|&\n]")
FIND_WRITES = {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"}


def segment_is_read_only(words):
    if not words:
        return True

    name = os.path.basename(words[0])
    rest = words[1:]

    if name == "git":
        return bool(rest) and rest[0] in READ_ONLY_GIT

    if name in ("python", "python3", "node", "npm", "pip", "pip3", "java", "go", "cargo", "rustc", "gcc", "tsc"):
        return len(rest) == 1 and rest[0] in VERSION_FLAGS

    if name not in READ_ONLY_COMMANDS:
        return False

    if name == "find" and any(word in FIND_WRITES for word in rest):
        return False

    if name == "sort" and any(word in ("-o", "--output") or word.startswith("--output=") for word in rest):
        return False

    return True


def read_only(command):
    """True when a shell command only looks and cannot change a file, such as ls, cat, grep or git status. This is deliberately
    cautious: anything with a redirect, a substitution or a command that is not on the list counts as a change, so the worst
    a wrong answer does is take one snapshot too many."""
    text = HARMLESS_REDIRECTS.sub(" ", str(command or ""))

    if not text.strip() or re.search(r"[<>`]|\$\(", text):
        return False

    for part in SEPARATORS.split(text):
        try:
            words = shlex.split(part)
        except ValueError:
            return False

        if not segment_is_read_only(words):
            return False

    return True


def describe(call):
    """What a snapshot is called: the step it was taken before."""
    arguments = call.arguments if isinstance(call.arguments, dict) else {}

    if call.name == "run_command":
        return f"run_command: {one_line(arguments.get('command', ''))}"

    if call.name in ("write_file", "edit_file"):
        return f"{call.name} {one_line(arguments.get('path', ''))}"

    if call.name == "download_repo":
        return f"download_repo {one_line(arguments.get('repo', ''))}"

    return call.name


def last_assistant(messages):
    for index in range(len(messages) - 1, -1, -1):
        if messages[index]["role"] == "assistant":
            return index

    return None


class Snapshots:
    """Saves the files in an agent's workspace before each step that can change them, so a bad edit can be rolled back.

    The snapshots live in a hidden git store beside the workspace, never inside it, so nothing the agent runs can reach them.
    Git keeps each distinct file once, so a long run costs little more than the files it actually changed. The agent's own
    git history, if the workspace holds a project, is not touched. Only files are saved: a pull request that was already
    opened, or a message already sent, cannot be taken back."""

    def __init__(self, workspace, run_id, store=None):
        self.workspace = Path(workspace).resolve()
        self.run_id = str(run_id)
        self.git_dir = Path(store) if store else self.workspace.parent / ".snapshots" / self.workspace.name  # a trusted folder's store is given, so nothing is put beside it
        self.prefix = f"refs/snapshots/{self.run_id}"
        self.count = None  # the number of the newest snapshot of this run
        self.last = None  # and its commit

    # --- running git ---

    def git(self, *args, stdin=None, check=True):
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update({
            "GIT_AUTHOR_NAME": "snapshots", "GIT_AUTHOR_EMAIL": "snapshots@localhost",
            "GIT_COMMITTER_NAME": "snapshots", "GIT_COMMITTER_EMAIL": "snapshots@localhost",
            "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0",
        })
        command = [
            "git", "--literal-pathspecs", f"--git-dir={self.git_dir}", f"--work-tree={self.workspace}",
            "-c", "core.autocrlf=false", "-c", "core.safecrlf=false", "-c", "core.quotepath=false",
            "-c", "core.longpaths=true", "-c", "core.fsmonitor=false", "-c", "safe.directory=*", "-c", "gc.auto=0",
            *args,
        ]
        done = subprocess.run(command, input=stdin, capture_output=True, cwd=self.workspace, env=env, timeout=GIT_SECONDS)

        if check and done.returncode != 0:
            raise RuntimeError(f"git {args[0]} failed: {done.stderr.decode('utf-8', 'replace').strip()[:300]}")

        return done

    def text(self, *args, **options):
        return self.git(*args, **options).stdout.decode("utf-8", "replace").strip()

    def available(self):
        return shutil.which("git") is not None

    def ensure(self):
        if (self.git_dir / "HEAD").exists():
            return

        self.git_dir.mkdir(parents=True, exist_ok=True)
        self.git("init", "--quiet")
        (self.git_dir / "info").mkdir(exist_ok=True)

    def keep_out(self):
        """Writes the list of things to leave out: bulky folders, and any file that is very large."""
        lines = list(LEFT_OUT)

        for folder, dirs, names in os.walk(self.workspace):
            dirs[:] = [d for d in dirs if f"{d}/" not in LEFT_OUT]

            for name in names:
                path = Path(folder, name)

                try:
                    big = path.is_file() and not path.is_symlink() and path.stat().st_size > MAX_FILE_BYTES
                except OSError:
                    continue

                if big:
                    shown = path.relative_to(self.workspace).as_posix()
                    lines.append("/" + re.sub(r"([*?\[\]\\!#])", r"\\\1", shown))

        (self.git_dir / "info" / "exclude").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # --- the saved snapshots ---

    def numbers(self, every_run=False):
        """Snapshots, oldest first: number, commit, tree, time and what each was taken before. By default only this run's;
        with every_run, those of all this agent's runs, which is what the agent sees, since each chat is a run of its own.
        Numbers are never reused within an agent's workspace."""
        out = self.text(
            "for-each-ref", "--format=%(refname)%09%(objectname)%09%(tree)%09%(committerdate:unix)%09%(contents:subject)",
            "refs/snapshots/" if every_run else self.prefix + "/", check=False,
        )
        found = []

        for line in out.splitlines():
            ref, commit, tree, when, subject = (line.split("\t") + ["", "", "", "", ""])[:5]
            matched = SUBJECT.match(subject)
            found.append({
                "number": int(ref.rsplit("/", 1)[-1]), "run": ref.split("/")[2], "commit": commit, "tree": tree, "time": int(when or 0),
                "seq": None if not matched or matched.group(1) == "-" else int(matched.group(1)),
                "label": matched.group(2) if matched else subject,
            })

        return sorted(found, key=lambda item: item["number"])

    @one_at_a_time
    def take(self, label, seq=None):
        """Saves the workspace as it is now. Returns the snapshot's number, or None if it could not be saved.
        A failure here is logged and never stops the run."""
        try:
            if not self.available():
                return None

            self.ensure()
            self.keep_out()
            self.git("add", "-A", "--ignore-errors", check=False)
            tree = self.text("write-tree")

            if self.count is None:
                known = self.numbers(every_run=True)
                own = [item for item in known if item["run"] == self.run_id]
                self.count = known[-1]["number"] if known else 0
                self.last = own[-1]["commit"] if own else None

            subject = f"seq={'-' if seq is None else seq} | {one_line(label)}"
            parent = ["-p", self.last] if self.last else []
            commit = self.text("commit-tree", tree, *parent, "-m", subject)
            self.count += 1
            self.git("update-ref", f"{self.prefix}/{self.count:06d}", commit)
            self.last = commit

            if self.count % GC_EVERY == 0:
                self.git("gc", "--auto", "--quiet", check=False)

            return self.count
        except Exception:
            LOG.exception("Could not save a workspace snapshot")
            return None

    @one_at_a_time
    def tree(self):
        """The workspace as it is at this moment, as a name that changed_files can measure from. None when it cannot be taken."""
        try:
            if not self.available():
                return None

            self.ensure()
            self.keep_out()
            self.git("add", "-A", "--ignore-errors", check=False)

            return self.text("write-tree")
        except Exception:
            LOG.exception("Could not read the state of a workspace")
            return None

    def changed_files(self, since=None, limit=MAX_LISTED_FILES):
        """The files this run has made or changed, for showing the user what a phase produced. Counted from since (a name from
        tree) or, without one, from before the run's first change. Deleted files and the bulky folders snapshots leave out are not listed."""
        try:
            if not self.available():
                return []

            if since is None:
                own = self.numbers()

                if not own:
                    return []

                since = own[0]["commit"]

            now = self.tree()

            if now is None:
                return []

            names = self.text("diff", "--name-only", "--diff-filter=AM", "-z", since, now).split("\0")

            return [name for name in names if name][:limit]
        except Exception:
            LOG.exception("Could not list what a run has changed")
            return []

    @one_at_a_time
    def changed_lines(self):
        """How many lines this run has added and removed so far, counted against the workspace as it was before the run's
        first change. 0 when the run has changed nothing, and None when it cannot be worked out (git is missing, say)."""
        try:
            if not self.available():
                return None

            own = self.numbers()

            if not own:
                return 0

            self.keep_out()
            self.git("add", "-A", "--ignore-errors", check=False)
            total = 0

            for line in self.text("diff", "--numstat", own[0]["commit"], self.text("write-tree")).splitlines():
                added, removed = line.split("\t")[:2]
                total += (int(added) if added.isdigit() else 0) + (int(removed) if removed.isdigit() else 0)  # a binary file shows as "-"

            return total
        except Exception:
            LOG.exception("Could not measure how much a run has changed")
            return None

    def between(self, old, new):
        """What differs between two saved states, by path: what each side holds of that file, or None where it has none.
        The two are names git gives a file's contents, so the same name means the same contents."""
        raw = self.git("diff", "--raw", "-z", "--no-renames", "--no-abbrev", old, new).stdout.decode("utf-8", "replace").split("\0")
        found = {}

        for at in range(0, len(raw) - 1, 2):
            before, after = raw[at].split()[2:4]
            found[raw[at + 1]] = (None if before == ABSENT else before, None if after == ABSENT else after)

        return found

    def line_counts(self, old, new):
        """Lines added and removed between two saved states, by path. A file that is not text has None for both."""
        raw = self.git("diff", "--numstat", "-z", "--no-renames", old, new).stdout.decode("utf-8", "replace").split("\0")
        found = {}

        for line in raw:
            added, removed, path = (line.split("\t", 2) + ["", ""])[:3]

            if path:
                found[path] = (int(added), int(removed)) if added.isdigit() and removed.isdigit() else (None, None)

        return found

    def changed_ranges(self, old, new, path):
        """Where one file differs between two saved states, as the new side has it: the runs of lines that were added or
        changed, each as (first, last), and the lines after which something was taken out."""
        text = self.git("diff", "-U0", "--no-renames", "--no-color", old, new, "--", path).stdout.decode("utf-8", "replace")
        added, removed_after = [], []

        for at in HUNK.finditer(text):
            first, count = int(at.group(1)), int(at.group(2)) if at.group(2) is not None else 1

            if count:
                added.append((first, first + count - 1))
            else:
                removed_after.append(first)

        return added, removed_after

    def size(self, name):
        return int(self.text("cat-file", "-s", name))

    def contents(self, name):
        return self.git("cat-file", "blob", name).stdout

    async def before(self, call, messages):
        """Called just before each tool runs: saves the workspace first if the tool can change it."""
        if call.name in MUTATING and not (call.name == "run_command" and read_only(getattr(call, "arguments", {}).get("command"))):
            await asyncio.to_thread(self.take, describe(call), last_assistant(messages))

    @one_at_a_time
    def revert(self, number, only=None, locked_too=False):
        """Puts the workspace's files back as they were at a snapshot. Files made since are removed, changed files are
        restored. A snapshot of the present is taken first, so the revert can itself be undone. With only, a set of
        paths, nothing but those files is put back. Locked files are left alone, except with locked_too, which is for undoing a
        change to a locked file that should never have been made."""
        known = {item["number"]: item for item in self.numbers(every_run=True)}

        if number not in known:
            have = ", ".join(str(n) for n in list(known)[-10:]) or "none yet"

            raise ValueError(f"There is no checkpoint {number}. Recent ones: {have}.")

        target = known[number]
        safety = self.take(f"before reverting to checkpoint {number}")

        if safety is None:
            raise RuntimeError("Could not save the present state first, so nothing was changed.")

        now = next(item for item in self.numbers(every_run=True) if item["number"] == safety)
        raw = self.git("diff-tree", "-r", "-z", "--no-renames", "--name-status", now["tree"], target["tree"]).stdout.decode("utf-8", "replace")
        parts = raw.split("\0")
        changes = [(parts[i], parts[i + 1]) for i in range(0, len(parts) - 1, 2)]
        changes = [(status, path) for status, path in changes if only is None or path in only]
        kept = [] if locked_too else [path for _, path in changes if locks.covering(self.workspace, path)]  # locked by the owner: going back never touches these
        changes = [(status, path) for status, path in changes if path not in kept]
        removed = [path for status, path in changes if status in ("D", "T")]
        restored = [path for status, path in changes if status in ("A", "M", "T")]

        for path in removed:
            self.delete(path)

        if restored:
            self.git(
                "checkout", target["commit"], "--pathspec-from-file=-", "--pathspec-file-nul",
                stdin="\0".join(restored).encode("utf-8") + b"\0",
            )

        return {"restored": len(restored), "removed": len(removed), "safety": safety, **({"locked": len(kept)} if kept else {})}

    def delete(self, relative):
        path = self.workspace / relative

        if not path.parent.resolve().is_relative_to(self.workspace):
            return

        try:
            if path.is_symlink() or path.is_file():
                path.unlink()
        except OSError:
            LOG.warning("Could not remove %s while reverting", relative)
            return

        folder = path.parent

        while folder != self.workspace and folder.is_relative_to(self.workspace):
            try:
                folder.rmdir()
            except OSError:
                break

            folder = folder.parent

    @one_at_a_time
    def forget(self):
        """Drops this run's snapshots once the run is gone. The files they held are cleared at the next tidy-up."""
        refs = self.text("for-each-ref", "--format=%(refname)", self.prefix + "/", check=False).split()

        for ref in refs:
            self.git("update-ref", "-d", ref, check=False)

        if refs:
            self.git("gc", "--prune=now", "--quiet", check=False)

        return len(refs)

    # --- tools for the model ---

    def listing(self, limit=0):
        known = self.numbers(every_run=True)

        if not known:
            return "No checkpoints yet. One is saved automatically before each step that changes your files."

        shown = known[-(limit or LISTED):]
        lines = [
            f"checkpoint {item['number']}: before {item['label']}" + ("" if item["run"] == self.run_id else " (an earlier run)")
            for item in shown
        ]
        older = len(known) - len(shown)

        return "\n".join(([f"[{older} older checkpoints not shown]"] if older else []) + lines)

    def tools(self, ask):
        def revert(number):
            done = self.revert(number)

            return (
                f"Your files are back as they were at checkpoint {number}: {done['restored']} restored, {done['removed']} removed{locked_note(done)}. "
                f"The state just before this revert is checkpoint {done['safety']}, in case you want to undo it. "
                "Your notes and the conversation are unchanged, and anything outside your workspace (a pull request, a message) is not undone."
            )

        return [
            Tool(
                name="list_checkpoints",
                description=(
                    "List the checkpoints of your workspace, including those from earlier chats and jobs. One is saved automatically before every step that can change your files "
                    "(writing, editing, running a command, downloading a repo), named after that step. A checkpoint holds the files as they were just BEFORE that step ran, "
                    "so to undo a step, revert to the checkpoint named after it."
                ),
                parameters={
                    "type": "object",
                    "properties": {"limit": {"type": "integer", "description": f"How many of the newest to show, or 0 for {LISTED}."}},
                    "required": ["limit"],
                    "additionalProperties": False,
                },
                function=lambda limit: self.listing(limit),
                permission="read_file",
            ),
            Tool(
                name="revert_to_checkpoint",
                description=(
                    "Put the files in your workspace back as they were at a checkpoint, for example when an edit or a command made things worse. "
                    "Files made since are removed and changed files are restored, except bulky folders such as node_modules and .venv, which are never saved. "
                    "The present state is saved first, so a revert can be undone. Your conversation is not rewound and nothing outside the workspace is undone."
                ),
                parameters={
                    "type": "object",
                    "properties": {"number": {"type": "integer", "description": "The checkpoint number from list_checkpoints."}},
                    "required": ["number"],
                    "additionalProperties": False,
                },
                function=revert,
                needs_approval=ask,
                permission="write_file",
            ),
        ]
