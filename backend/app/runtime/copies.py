"""Working copies. A builder or a helper works in its own copy of the project, so nothing it does can touch the real
workspace until its work is brought back, and several can work at the same time. Bringing a copy's changes back is all
or nothing, and never overwrites a file that somebody else changed in the meantime."""
import hashlib
import shutil
from pathlib import Path

LEFT_OUT = {".git", "node_modules", ".venv", "venv", "__pycache__", ".cache", ".pytest_cache", "dist", "build", ".next"}


def hashes(folder):
    """Every file under a folder with a fingerprint of what is in it, leaving out the folders that are only ever built."""
    found = {}

    for path in sorted(Path(folder).rglob("*")):
        relative = path.relative_to(folder)

        if path.is_file() and not LEFT_OUT.intersection(relative.parts):
            found[relative.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()

    return found


def make(workspace, copy):
    """Copies a workspace, leaving out the folders that are only ever built. Returns the fingerprints of the copy as it starts."""
    shutil.copytree(workspace, copy, ignore=shutil.ignore_patterns(*LEFT_OUT))

    return hashes(copy)


def merge_into(workspace, copy, before, allowed=None, during="the work was being done"):
    """Brings what changed in a copy into the real workspace, or refuses the whole of it.
    Returns (the files brought in, why not, the changed files that were not allowed)."""
    workspace, copy = Path(workspace), Path(copy)
    after = hashes(copy)
    changed = sorted(path for path in set(before) | set(after) if before.get(path) != after.get(path))
    outside = [path for path in changed if allowed is not None and not allowed(path)]

    if outside:
        return [], f"it changed files outside its claim ({', '.join(outside[:10])})", outside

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
