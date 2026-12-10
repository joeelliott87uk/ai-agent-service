import asyncio
import base64
import os
import re
from urllib.parse import quote

import httpx

from app.tools.github_tools import BRANCH_PREFIX, MAX_BRANCH_TRIES, TIMEOUT_SECONDS, branch_name, check_path, check_repo, send

MAX_FILES = 300
MAX_FILE_BYTES = 5_000_000
MAX_TOTAL_BYTES = 30_000_000
UPLOADS_AT_ONCE = 6
SAFE_BRANCH = re.compile(rf"^{BRANCH_PREFIX}[a-z0-9][a-z0-9-]{{0,60}}$")


def target_branch(wanted):
    """The branch to use: a name the agent was told earlier (agent/...) as it is, anything else tidied and prefixed."""
    wanted = (wanted or "").strip()

    return wanted if SAFE_BRANCH.match(wanted) else branch_name(wanted)


def check_changes(files, deleted):
    cleaned = {check_path(path): data for path, data in files.items()}
    gone = [check_path(path) for path in deleted]

    if "" in cleaned or "" in gone:
        raise ValueError("Every file needs a path.")

    if not cleaned and not gone:
        raise ValueError("Include at least one file to change or delete.")

    if len(cleaned) + len(gone) > MAX_FILES:
        raise ValueError(f"A pull request can change at most {MAX_FILES} files.")

    if set(cleaned) & set(gone):
        raise ValueError("A file cannot be both changed and deleted.")

    for path, data in cleaned.items():
        if len(data) > MAX_FILE_BYTES:
            raise ValueError(f"{path} is too large: the limit is {MAX_FILE_BYTES} bytes per file.")

    if sum(len(data) for data in cleaned.values()) > MAX_TOTAL_BYTES:
        raise ValueError(f"The files are too large together: the limit is {MAX_TOTAL_BYTES} bytes.")

    return cleaned, gone


async def publish_changes(repo, title, body, branch, files, deleted=(), update=False, client=None):
    """One commit with every change (files given as bytes, so images work too), then a pull request.
    It never touches the default branch and never merges."""
    repo = check_repo(repo)
    files, deleted = check_changes(files, deleted)

    if not os.environ.get("GITHUB_TOKEN", "").strip():
        raise RuntimeError("Opening a pull request needs a GITHUB_TOKEN with write access in the .env file.")

    if not (title or "").strip():
        raise ValueError("The pull request needs a title.")

    if client is None:
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as own:
            return await publish_changes(repo, title, body, branch, files, deleted, update, own)

    name = target_branch(branch)
    _, info = await send("GET", f"/repos/{repo}", client)
    base = info["default_branch"]

    if update:
        status, ref = await send("GET", f"/repos/{repo}/git/ref/heads/{quote(name)}", client, allow=(404,))

        if status == 404:
            raise ValueError(f"There is no branch {name} to add to. Leave add_to_existing off to start a new one.")
    else:
        _, ref = await send("GET", f"/repos/{repo}/git/ref/heads/{quote(base)}", client)

    parent = ref["object"]["sha"]
    _, parent_commit = await send("GET", f"/repos/{repo}/git/commits/{parent}", client)
    gate = asyncio.Semaphore(UPLOADS_AT_ONCE)

    async def upload(path, data):
        async with gate:
            _, blob = await send("POST", f"/repos/{repo}/git/blobs", client, body={"content": base64.b64encode(data).decode(), "encoding": "base64"})

        return {"path": path, "mode": "100755" if path.endswith(".sh") else "100644", "type": "blob", "sha": blob["sha"]}

    entries = await asyncio.gather(*(upload(path, data) for path, data in files.items()))
    entries += [{"path": path, "mode": "100644", "type": "blob", "sha": None} for path in deleted]

    _, tree = await send("POST", f"/repos/{repo}/git/trees", client, body={"base_tree": parent_commit["tree"]["sha"], "tree": entries})
    message = title.strip() + (f"\n\n{body.strip()[:2000]}" if (body or "").strip() else "")
    _, commit = await send("POST", f"/repos/{repo}/git/commits", client, body={"message": message, "tree": tree["sha"], "parents": [parent]})

    if update:
        await send("PATCH", f"/repos/{repo}/git/refs/heads/{quote(name)}", client, body={"sha": commit["sha"], "force": False})
    else:
        for attempt in range(1, MAX_BRANCH_TRIES + 1):
            name = branch_name(branch, attempt)
            status, _ = await send("POST", f"/repos/{repo}/git/refs", client, body={"ref": f"refs/heads/{name}", "sha": commit["sha"]}, allow=(422,))

            if status != 422:
                break
        else:
            raise RuntimeError("Could not find a free branch name. Try a different branch name.")

    count = f"{len(files)} changed or new and {len(deleted)} deleted" if deleted else f"{len(files)} changed or new"

    if update:
        _, open_ones = await send("GET", f"/repos/{repo}/pulls", client, params={"head": f"{repo.split('/')[0]}:{name}", "state": "open"})

        if open_ones:
            return f"Added a commit ({count} files) to pull request #{open_ones[0]['number']}: {open_ones[0]['html_url']} on branch {name}. It is not merged."

    _, pull = await send("POST", f"/repos/{repo}/pulls", client, body={"title": title.strip(), "body": body or "", "head": name, "base": base})

    return f"Opened pull request #{pull['number']}: {pull['html_url']} from branch {name} into {base} ({count} files, one commit). It is not merged: the owner decides whether it goes in."