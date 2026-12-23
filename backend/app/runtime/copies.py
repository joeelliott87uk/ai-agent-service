"""Working copies. A builder or a helper works in its own copy of the project, so nothing it does can touch the real
workspace until its work is brought back, and several can work at the same time. Bringing a copy's changes back is all
or nothing, and never overwrites a file that somebody else changed in the meantime."""
import hashlib
import re
import shutil
from difflib import SequenceMatcher
from pathlib import Path

from app.runtime import locks

LEFT_OUT = {".git", "node_modules", ".venv", "venv", "__pycache__", ".cache", ".pytest_cache", "dist", "build", ".next"}


def hashes(folder):
    """Every file under a folder with a fingerprint of what is in it, leaving out the folders that are only ever built."""
    found = {}

    for path in sorted(Path(folder).rglob("*")):
        relative = path.relative_to(folder)

        if path.is_file() and not LEFT_OUT.intersection(relative.parts):
            found[relative.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()

    return found


def base_of(copy):
    """Where a copy's starting point is kept, untouched, so that two people's changes to one file can be told apart later."""
    return Path(f"{copy}.base")


def make(workspace, copy, keep_base=False):
    """Copies a workspace, leaving out the folders that are only ever built. Returns the fingerprints of the copy as it starts.
    With keep_base a second, untouched copy is kept beside it, which a merge of both sides' changes needs."""
    shutil.copytree(workspace, copy, ignore=shutil.ignore_patterns(*LEFT_OUT))
    locks.put(copy, locks.of(workspace))  # what is locked in the project is locked in its copy, so nobody builds on a change that can never come back

    if keep_base:
        shutil.copytree(copy, base_of(copy))

    return hashes(copy)


def discard(copy):
    locks.drop(copy)
    shutil.rmtree(copy, True)
    shutil.rmtree(base_of(copy), True)


def lines_of(path):
    """A file as lines of text, or None when it is not there or is not text."""
    try:
        return Path(path).read_text(encoding="utf-8").splitlines(keepends=True)
    except (OSError, UnicodeDecodeError):
        return None


def merged_lines(base, ours, theirs):
    """Both sides' changes to one file put together, line by line. None when both changed the same lines in different
    ways, which no rule can settle."""
    ours_blocks = SequenceMatcher(None, base, ours, autojunk=False).get_matching_blocks()
    theirs_blocks = SequenceMatcher(None, base, theirs, autojunk=False).get_matching_blocks()
    same, i, j = [], 0, 0

    while i < len(ours_blocks) and j < len(theirs_blocks):  # the stretches of the original that neither side touched
        a_base, a_at, a_length = ours_blocks[i]
        b_base, b_at, b_length = theirs_blocks[j]
        start, end = max(a_base, b_base), min(a_base + a_length, b_base + b_length)

        if start < end:
            same.append((start, end, a_at + start - a_base, b_at + start - b_base))

        if a_base + a_length < b_base + b_length:
            i += 1
        else:
            j += 1

    same.append((len(base), len(base), len(ours), len(theirs)))
    out, at_base, at_ours, at_theirs = [], 0, 0, 0

    for start, end, ours_at, theirs_at in same:
        was, mine, yours = base[at_base:start], ours[at_ours:ours_at], theirs[at_theirs:theirs_at]

        if mine == yours or yours == was:
            out += mine
        elif mine == was:
            out += yours
        else:
            return None

        out += base[start:end]
        at_base, at_ours, at_theirs = end, ours_at + end - start, theirs_at + end - start

    return out


def merge_both(workspace, copy, before, whose="helper"):
    """Brings what changed in a copy into the real workspace when the workspace has moved on too, without losing either
    side's work. A file only one side changed is taken as it is. A file both changed is put together line by line. Where
    both changed the same lines, the workspace keeps its own and the copy's version is saved beside it for a person or
    the lead to fold in. Returns (the files brought in, the files put together from both, the versions saved beside)."""
    workspace, copy, base = Path(workspace), Path(copy), base_of(copy)
    after, now = hashes(copy), hashes(workspace)
    changed = sorted(path for path in set(before) | set(after) if before.get(path) != after.get(path))
    brought, combined, beside = [], [], []
    tag = re.sub(r"[^a-z0-9]+", "-", whose.lower()).strip("-") or "helper"

    for path in changed:
        target, theirs = workspace / path, copy / path

        if now.get(path) == after.get(path):  # both ended up with the same thing
            continue

        if locks.covering(workspace, path):  # locked by the owner: it stays exactly as it is here
            continue

        if now.get(path) == before.get(path):  # only the copy changed it
            if path in after:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(theirs, target)
            else:
                target.unlink(missing_ok=True)

            brought.append(path)
            continue

        if path not in after:  # the copy removed a file that has since been changed here: the changed file stays
            continue

        if path not in now:  # removed here, changed in the copy: the work is kept
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(theirs, target)
            brought.append(path)
            continue

        was, mine, yours = lines_of(base / path) if path in before else [], lines_of(target), lines_of(theirs)
        together = merged_lines(was, mine, yours) if None not in (was, mine, yours) else None

        if together is not None:
            target.write_text("".join(together), encoding="utf-8", newline="")
            combined.append(path)
        else:
            kept = target.with_name(f"{target.name}.{tag}-version")
            shutil.copy2(theirs, kept)
            beside.append((path, kept.relative_to(workspace).as_posix()))

    return brought, combined, beside


def merge_into(workspace, copy, before, allowed=None, during="the work was being done"):
    """Brings what changed in a copy into the real workspace, or refuses the whole of it.
    Returns (the files brought in, why not, the changed files that were not allowed)."""
    workspace, copy = Path(workspace), Path(copy)
    after = hashes(copy)
    changed = sorted(path for path in set(before) | set(after) if before.get(path) != after.get(path))
    outside = [path for path in changed if allowed is not None and not allowed(path)]

    if outside:
        return [], f"it changed files outside its claim ({', '.join(outside[:10])})", outside

    locked = [path for path in changed if locks.covering(workspace, path)]

    if locked:
        return [], f"it changed files the owner has locked, which nobody may change ({', '.join(locked[:10])})", locked

    now = hashes(workspace)
    moved = [path for path in changed if now.get(path) != before.get(path)]

    if moved:
        return [], f"these files were changed by someone else while {during} ({', '.join(moved[:10])})", []

    for path in changed:
        target = workspace / path

        if path in after:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(copy / path, target)
        else:
            target.unlink(missing_ok=True)

    return changed, None, []
