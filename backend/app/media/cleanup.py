import time
from pathlib import Path

from sqlalchemy import select

from app.media import headshots
from app.persistence.models import Agent

ORPHAN_GRACE_SECONDS = 3600


def remove_orphan_headshots(session, grace_seconds=ORPHAN_GRACE_SECONDS):
    """Delete headshot files that no agent uses, such as previews that were never saved.

    Files younger than the grace period are kept, because a preview may still be waiting to be saved.
    """
    used = {
        Path(url).name
        for url in session.scalars(select(Agent.headshot))
        if url.startswith(headshots.URL_PREFIX)
    }
    now = time.time()
    removed = 0

    for path in headshots.HEADSHOT_DIR.glob("*.png"):
        if path.name in used or now - path.stat().st_mtime < grace_seconds:
            continue

        path.unlink(missing_ok=True)
        removed += 1

    return removed