import asyncio
import os
import re
import shutil
import tarfile
import tempfile
from pathlib import Path
from urllib.parse import quote

import httpx

from app.tools.github_tools import API, TIMEOUT_SECONDS, check, check_repo, headers

MAX_DOWNLOAD_BYTES = 300_000_000
MAX_UNPACKED_BYTES = 1_000_000_000
MAX_ENTRIES = 50_000
REF = re.compile(r"^[A-Za-z0-9._/-]{0,200}$")


def unpack(archive, destination):
    """Unpacks only plain files and folders, dropping the leading folder GitHub adds. Links and special files are skipped."""
    total = 0
    count = 0

    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            parts = [part for part in Path(member.name).parts[1:] if part not in ("", ".")]

            if not parts or ".." in parts or Path(member.name).is_absolute() or not (member.isfile() or member.isdir()):
                continue

            target = destination.joinpath(*parts)
            count += 1

            if count > MAX_ENTRIES:
                raise ValueError(f"The repository has more than {MAX_ENTRIES} files, which is too many to download.")

            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue

            total += member.size

            if total > MAX_UNPACKED_BYTES:
                raise ValueError("The repository is too large to download (over 1 GB unpacked).")

            target.parent.mkdir(parents=True, exist_ok=True)

            with tar.extractfile(member) as source, open(target, "wb") as out:
                shutil.copyfileobj(source, out)

    return count, total


async def download_repo(destination, repo, ref="", client=None):
    """Fetches a repository's files into the destination folder using the GITHUB_TOKEN here on the server, so private repositories work
    and the token never reaches the sandbox. It brings the files only, with no git history."""
    repo = check_repo(repo)
    ref = (ref or "").strip()

    if not REF.match(ref) or ".." in ref:
        raise ValueError("That branch or tag name is not valid.")

    destination = Path(destination)

    if destination.exists() and any(destination.iterdir()):
        raise ValueError("That folder already has files in it. Pick a new folder name.")

    own = client is None
    client = client or httpx.AsyncClient(timeout=TIMEOUT_SECONDS * 3, follow_redirects=True)
    handle, name = tempfile.mkstemp(suffix=".tar.gz")
    os.close(handle)  # mkstemp leaves it open, and Windows will not let an open file be reused or deleted
    archive = Path(name)

    try:
        size = 0

        # The token is sent only to GitHub's API. httpx drops it when the download is redirected to another host.
        async with client.stream("GET", f"{API}/repos/{repo}/tarball/{quote(ref)}", headers=headers(), follow_redirects=True) as response:
            if response.status_code >= 400:
                await response.aread()
                check(response)

            with open(archive, "wb") as out:
                async for chunk in response.aiter_bytes():
                    size += len(chunk)

                    if size > MAX_DOWNLOAD_BYTES:
                        raise ValueError("The repository is too large to download (over 300 MB).")

                    out.write(chunk)

        destination.mkdir(parents=True, exist_ok=True)
        count, total = await asyncio.to_thread(unpack, archive, destination)
    except BaseException:
        shutil.rmtree(destination, ignore_errors=True)
        raise
    finally:
        try:
            archive.unlink(missing_ok=True)
        except OSError:
            pass  # a leftover temp file must never turn a finished download into an error

        if own:
            await client.aclose()

    return f"Downloaded {repo}{'@' + ref if ref else ''}: {count} entries, {total // 1024} KB. It has no git history. To track your own changes, run git init and commit in the sandbox."