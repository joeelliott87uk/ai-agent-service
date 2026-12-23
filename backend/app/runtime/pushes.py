"""Tells a push that changes what is live from one that only offers work for review. A push to a branch of its own is
how an agent puts work up for a pull request, and is treated like any other command that uses the internet. A push
straight to the repository's main branch has no review in front of it, so the user is asked every time and told so."""
import re
import shlex
from pathlib import Path

SEPARATORS = re.compile(r"&&|\|\||[;|\n]")
MAIN_NAMES = {"main", "master"}
TAKES_A_VALUE = {"-o", "--push-option", "--receive-pack", "--exec", "--repo", "--recurse-submodules", "--signed", "--force-with-lease", "--force-if-includes"}
EVERYTHING = {"--all", "--mirror", "--branches"}


def ref_in(workspace, name):
    try:
        return (Path(workspace) / ".git" / name).read_text(encoding="utf-8").strip()
    except (OSError, TypeError):
        return ""


def current_branch(workspace):
    """The branch a repository is on, read from the repository itself. Empty when it cannot be told."""
    head = ref_in(workspace, "HEAD")

    return head.removeprefix("ref: refs/heads/") if head.startswith("ref: refs/heads/") else ""


def main_branches(workspace):
    """The branches of a repository that are served or released from: the one its remote calls the default, and the usual names."""
    default = ref_in(workspace, "refs/remotes/origin/HEAD").removeprefix("ref: refs/remotes/origin/")

    return MAIN_NAMES | ({default} if default else set())


def direct_push(command, workspace):
    """The branch a command pushes straight to when that is a main branch, or when it cannot be told which branch it is.
    None for a command with no push in it, and for a push to a branch of its own."""
    moved = False  # whether the command has gone somewhere else first, so the workspace's own branch is not the one pushed
    mains = main_branches(workspace)

    for part in SEPARATORS.split(command or ""):
        try:
            words = shlex.split(part)
        except ValueError:
            words = part.split()

        if words[:1] == ["cd"]:
            moved = True

        if "git" not in words or "push" not in words[words.index("git"):]:
            continue

        before = words[words.index("git") + 1:words.index("push", words.index("git"))]
        after = words[words.index("push", words.index("git")) + 1:]
        elsewhere = moved or "-C" in before or any(word.startswith("--git-dir") for word in before)
        here = "" if elsewhere else current_branch(workspace)
        named, skip = [], False

        for word in after:
            if skip:
                skip = False
            elif word in EVERYTHING:
                return "every branch"
            elif word in TAKES_A_VALUE:
                skip = True
            elif not word.startswith("-"):
                named.append(word)

        targets = [(ref.split(":")[-1].lstrip("+").removeprefix("refs/heads/")) for ref in named[1:]] or [here]

        for target in targets:
            target = here if target in ("HEAD", "@") else target

            if not target:
                return "the branch it is on, which could not be told"

            if target in mains:
                return target

    return None
