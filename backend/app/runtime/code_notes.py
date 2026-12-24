"""What an agent is given, and can do, when it works beside the owner in a project.

Pointing: with a message the owner can point at things, the way they would to a person at their shoulder: a file, a
folder, lines they have selected, what their terminal last printed, or their own changes that are not committed yet.
Each is checked against the project and told to the agent with the message.

Comments: asked to review the owner's code, an agent leaves its comments on the lines they are about. They show there in
the editor until the owner resolves them. Nothing in a file is changed by a comment.
"""

import subprocess
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.persistence.models import CodeComment, Project, now
from app.runtime import checks, terminals
from app.runtime.servers import DRAWING
from app.runtime.types import Tool

MOST_POINTED = 12
SELECTION_CHARS = 20_000
TERMINAL_LINES = 80  # how much of a terminal an agent is shown: the end of it, where the last command and what it printed are
CHANGES_CHARS = 40_000  # how much of the owner's uncommitted changes an agent is given
COMMENT_CHARS = 2000
MOST_COMMENTS = 200  # open comments kept for a project. More than this is a review nobody could read

POINTED_NOTE = "With this message the user points at the following. It is what the message is about, so look at it before you answer:"


def project_at(session, workspace):
    """The project whose folder an agent is working in, when it is one."""
    return session.scalar(select(Project).where(Project.path == str(workspace)))


def inside(workspace, path):
    """A path in the project as the project names it, or None when it is not in the project or not there."""
    try:
        top = Path(workspace).resolve()
        found = (top / (path or "")).resolve()

        return found.relative_to(top).as_posix() if found.exists() and found.is_relative_to(top) and found != top else None
    except (OSError, ValueError):
        return None


def own_changes(workspace):
    """What the owner has changed and not committed, as Git tells it."""
    def git(*words):
        return subprocess.run(["git", "-C", str(workspace), *words], capture_output=True, timeout=20).stdout.decode("utf-8", "replace")

    try:
        if git("rev-parse", "--is-inside-work-tree").strip() != "true":
            return None

        changed = git("diff", "HEAD", "--no-color") or git("diff", "--no-color")  # a project with no commit yet has no HEAD to compare with
        new = [line[3:] for line in git("status", "--porcelain").splitlines() if line.startswith("??")]
    except (OSError, subprocess.SubprocessError):
        return None

    told = changed[:CHANGES_CHARS] + ("\n… the rest is not shown" if len(changed) > CHANGES_CHARS else "")

    if new:
        told += "\nNew files that Git does not follow yet, which you can read: " + ", ".join(new[:50])

    return told.strip()


def pointed_note(session, workspace, pointed):
    """What the agent is told about the things the owner pointed at. Each is looked up here, in the project the agent is
    working in, and anything that is not really there is left out: nothing is taken on trust from the page."""
    project = project_at(session, workspace)
    told = []

    for item in (pointed or [])[:MOST_POINTED]:
        path = inside(workspace, item.path) if item.path else None

        if item.kind in ("file", "folder") and path:
            real = (Path(workspace) / path).is_dir()
            told.append(f"- the folder {path}, and what is in it" if real else f"- the file {path}")
        elif item.kind == "selection" and path and item.text and item.first and item.last:
            lines = f"line {item.first}" if item.first == item.last else f"lines {item.first} to {item.last}"
            told.append(f"- {lines} of {path}, which they selected:\n{item.text[:SELECTION_CHARS]}")
        elif item.kind == "terminal" and project is not None and item.terminal:
            try:
                terminal = terminals.find(project.id, item.terminal)
            except LookupError:
                continue

            if item.text and item.text.strip():  # a part of it they selected and sent, and not its end
                told.append(f"- this, which they selected in their terminal \"{terminal.name}\":\n{item.text[:SELECTION_CHARS]}")
                continue

            lines = [line.rstrip() for line in DRAWING.sub("", terminal.text()).replace("\r", "").split("\n") if line.strip()]
            told.append(f"- the end of what their terminal \"{terminal.name}\" printed:\n" + "\n".join(lines[-TERMINAL_LINES:]))
        elif item.kind == "changes":
            changed = own_changes(workspace)

            if changed is None:
                told.append("- their own changes, but this project is not kept in Git, so there is no record of what they changed. Ask which files they mean.")
            else:
                told.append(f"- their own changes that are not committed yet:\n{changed or 'There are none: nothing has changed since the last commit.'}")

    return f"{POINTED_NOTE}\n" + "\n".join(told) if told else ""


def comments(session, project):
    """The comments on the project's code that the owner has not resolved, in the order of the files and lines they are on."""
    rows = session.scalars(
        select(CodeComment).where(CodeComment.project_id == project.id, CodeComment.resolved.is_(False), CodeComment.deleted_at.is_(None))
        .order_by(CodeComment.path, CodeComment.line, CodeComment.created_at)
    ).all()

    return [shown(row) for row in rows]


def shown(row):
    return {"id": str(row.id), "path": row.path, "line": row.line, "end_line": row.end_line, "text": row.text, "author": row.author, "created_at": row.created_at.isoformat()}


def add(session, project, path, line, end_line, text, author, run_id=None):
    """Leaves a comment on lines of a file. Refused with a reason the agent can act on when the lines are not there."""
    workspace = Path(project.path)
    known = inside(workspace, path)
    text = (text or "").strip()

    if known is None or not (workspace / known).is_file():
        return None, f"{path} is not a file in this project."

    try:
        length = len((workspace / known).read_text(encoding="utf-8", errors="replace").splitlines())
    except OSError:
        return None, f"{path} could not be read."

    line, end_line = int(line), int(end_line or line)

    if not 1 <= line <= end_line <= max(length, 1):
        return None, f"{path} has {length} lines, so lines {line} to {end_line} are not in it."

    if not text:
        return None, "A comment needs something to say."

    if len(comments(session, project)) >= MOST_COMMENTS:
        return None, f"There are already {MOST_COMMENTS} open comments on this project. Say the rest in your reply."

    row = CodeComment(project_id=project.id, path=known, line=line, end_line=end_line, text=text[:COMMENT_CHARS], author=author, run_id=run_id)
    session.add(row)
    session.commit()

    return row, None


def settle(session, project, comment_id, remove=False):
    """Resolves a comment, or removes it. A removed one is marked as removed and kept, so the removal can be shared too."""
    row = session.get(CodeComment, comment_id)

    if row is None or row.project_id != project.id or row.deleted_at is not None:
        raise LookupError("Comment not found")

    if remove:
        row.deleted_at = now()
    else:
        row.resolved = True

    row.updated_at = now()
    session.commit()


def tools(engine, project_id, author, run_id):
    """What an agent can do in a project besides change its files: comment on lines, and run the project's tests."""

    def comment_on_code(path, line, comment, end_line=None):
        with Session(engine) as own:
            project = own.get(Project, project_id)

            if project is None:
                return "Error: the project is no longer open."

            row, problem = add(own, project, path, line, end_line, comment, author, run_id)

            return f"Error: {problem}" if problem else f"Your comment is on {row.path}, line {row.line}{'' if row.end_line == row.line else f' to {row.end_line}'}. The user sees it there in their editor."

    def run_project_tests():
        with Session(engine) as own:
            project = own.get(Project, project_id)

            return checks.run_and_wait(project) if project is not None else "Error: the project is no longer open."

    return [
        Tool(
            name="comment_on_code",
            description=(
                "Leave a comment on a line, or a run of lines, of a file in the user's project. Use it when the user asks you to review their code: "
                "one comment for each thing worth saying, on the lines it is about, saying what is wrong or could be better and why. "
                "The comment is shown on those lines in their editor. It changes nothing in the file. Say only what is worth their time: no praise, and nothing a linter would say."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "The file, as a path inside the project."},
                    "line": {"type": "integer", "minimum": 1, "description": "The line the comment is about, or the first of them."},
                    "end_line": {"type": "integer", "minimum": 1, "description": "The last line, when it is about more than one."},
                    "comment": {"type": "string", "description": "What you have to say about those lines."},
                },
                "required": ["path", "line", "comment"],
            },
            function=comment_on_code,
            permission="read_file",  # an agent that may read the code may say what it thinks of it
        ),
        Tool(
            name="run_project_tests",
            description=(
                "Run the project's own tests and get back how they ended and the end of what they printed. They run on the user's computer, in a terminal the user can read, so the user is asked first, "
                "and the result shows beside your changes when the user reviews them. Use it after you change code, before you say the work is done."
            ),
            parameters={"type": "object", "properties": {}},
            function=run_project_tests,
            timeout=checks.WAIT_SECONDS + 30,
            permission="run_command",  # it runs a command of the project's, so it goes with being allowed to run commands
            needs_approval=True,  # the tests run on the owner's computer, not in the agent's sandbox, and may be code the agent has just written: the owner says yes first
        ),
    ]
