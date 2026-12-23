"""Live updates. The page used to ask every second or so what an agent was doing and whether it was waiting for a yes or
a no. Here the server tells it instead, over one connection that stays open: each change is sent as it happens, so a
step shows the moment it starts and an approval card the moment it is asked for.

It is plain server-sent events, which every browser reads with EventSource and which need nothing installed. What is
sent is exactly what /activity, /approvals and /job answer, so the page draws it the same way and can fall back to
asking when the connection drops."""
import asyncio
import json
import threading
import time
import uuid

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.auth.deps import current_user
from app.auth.owners import guard
from app.persistence.database import get_session
from app.runtime.approvals import approvals
from app.runtime.jobs import jobs
from app.runtime.runs import runs

router = APIRouter()

LOOK_SECONDS = 0.1  # how often the server looks for a change to send. Looking is a few dictionary reads, never a database query
BEAT_SECONDS = 1  # while a run is going its clocks move, so the page is sent the time at least this often
IDLE_BEAT_SECONDS = 15  # with nothing running, often enough that nothing between here and the page closes a quiet connection
IDLE = {"running": False, "steps": 0, "tool": None, "detail": None, "seconds": 0, "events": []}
CLOCKS = {"seconds", "step_seconds", "asked", "retry_in", "waiting_seconds"}  # numbers that only count time, which are not news on their own


leaving = threading.Event()  # set once the server has been told to stop


def end_streams_when_the_server_stops():
    """A server that is stopping waits for every open connection to finish, and a stream never finishes by itself, so one
    page left open would keep the server from stopping or reloading. The server is watched for being told to stop, and
    every stream then ends at its next look. The page reconnects by itself once the server is back."""
    try:
        from uvicorn.server import Server
    except ImportError:  # run under something else: the streams then end when that server cuts them off
        return

    if getattr(Server.handle_exit, "ends_streams", False):
        return

    told_to_stop = Server.handle_exit

    def handle_exit(self, *args, **kwargs):
        leaving.set()

        return told_to_stop(self, *args, **kwargs)

    handle_exit.ends_streams = True
    Server.handle_exit = handle_exit


end_streams_when_the_server_stops()


def state(agent_id):
    """Everything the page shows about an agent at work, as of now."""
    run = runs.current(agent_id)
    job = jobs.snapshot(agent_id)

    return {
        "activity": run.snapshot() if run else dict(IDLE),
        "approvals": approvals.pending(agent_id),
        "job": {key: job.get(key) for key in ("status", "job_id") if key in job},
    }


def without_clocks(value):
    """The same thing with the running clocks taken out, so two looks can be compared for a real change."""
    if isinstance(value, dict):
        return {key: without_clocks(item) for key, item in value.items() if key not in CLOCKS}

    if isinstance(value, list):
        return [without_clocks(item) for item in value]

    return value


async def follow(agent_id, gone, look=LOOK_SECONDS, clock=time.monotonic):
    """Yields one message for the page each time something changes, and at a steady beat in between. gone is asked before
    each look and ends the stream once the page has left."""
    last, sent = None, None

    while not leaving.is_set() and not await gone():
        now = state(agent_id)
        news = without_clocks(now)
        beat = BEAT_SECONDS if now["activity"].get("running") else IDLE_BEAT_SECONDS

        if news != last or sent is None or clock() - sent >= beat:
            yield f"data: {json.dumps(now, separators=(',', ':'))}\n\n"
            last, sent = news, clock()

        await asyncio.sleep(look)


# Async on purpose: what it reads lives on the event loop.
@router.get("/agents/{agent_id}/stream")
async def stream(agent_id: uuid.UUID, request: Request, session: Session = Depends(get_session), user=Depends(current_user)):
    """What this agent is doing, sent as it changes. Only its owner can listen."""
    guard(session, agent_id, user)

    return StreamingResponse(
        follow(agent_id, request.is_disconnected), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},  # nothing on the way may hold messages back to send them together
    )
