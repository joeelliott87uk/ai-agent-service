import tarfile
import tempfile
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.conversations import utc_iso
from app.auth.deps import current_user
from app.auth.owners import agent_for, guard, run_for
from app.persistence.database import get_session
from app.persistence.models import Agent, RunMessage, RunRecord
from app.runtime import folders, locks
from app.runtime.jobs import jobs
from app.runtime.runs import runs
from app.tools.workspace_tools import agent_workspace

router = APIRouter()

PREVIEW_CHARS = 120
BRANCH_TEXT = (
    "This is a new attempt, branched from an earlier point in a previous run. Everything above happened up to that point. "
    "Carry on from here, but do not repeat the approach that followed it."
)


def branch_folder(session, source, target_id):
    """The trusted folder a branch works in. The same agent stays where the first attempt worked. Another agent uses its own."""
    if target_id == source.agent_id:
        return source.folder

    workspace = folders.working_folder(session, target_id)

    return None if folders.own(target_id, workspace) else str(workspace)


class ForkRequest(BaseModel):
    from_step: int | None = None  # the step to branch from (see /steps); empty means the end of the run
    agent_id: uuid.UUID | None = None  # another agent to hand the branch to; empty means the same agent
    instruction: str = Field(default="", max_length=4_000)  # what to do differently
    restore_files: bool = True  # put the workspace's files back as they were at that step


def preview(data):
    text = data.get("content")

    return " ".join(text.split())[:PREVIEW_CHARS] if isinstance(text, str) else ""


def busy(agent_id):
    return jobs.running(agent_id) or runs.current(agent_id) is not None


def whole_steps(items):
    """The messages up to the point where every tool call has its result. A branch never starts in the middle of a call."""
    last = next((i for i in range(len(items) - 1, -1, -1) if items[i]["role"] == "assistant" and items[i].get("tool_calls")), None)

    if last is None:
        return items

    answered = {item.get("tool_call_id") for item in items[last + 1:] if item["role"] == "tool"}
    wanted = {call["id"] for call in items[last]["tool_calls"]}

    return items if wanted <= answered else items[:last]


def export_files(snaps, number, target):
    """Copies the files of a snapshot into another folder. Files of the same name are replaced, and nothing there is removed."""
    commit = next(item["commit"] for item in snaps.numbers() if item["number"] == number)
    target = Path(target)
    target.mkdir(parents=True, exist_ok=True)
    root = target.resolve()
    copied = 0

    with tempfile.TemporaryDirectory() as folder:
        archive = Path(folder, "files.tar")
        snaps.git("archive", "--format=tar", f"--output={archive}", commit)

        with tarfile.open(archive) as tar:
            for member in tar:
                destination = (root / member.name).resolve()

                if destination != root and not destination.is_relative_to(root):
                    continue

                if destination != root and (locks.covering(root, destination) or (member.isfile() and locks.holding(root, destination))):
                    continue  # locked by the owner of the folder it is going into: never replaced

                if member.isdir():
                    destination.mkdir(parents=True, exist_ok=True)
                elif member.isfile():
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.write_bytes(tar.extractfile(member).read())
                    copied += 1

    return copied


def start_state(snaps, cut):
    """The snapshot that holds the files as they were once step `cut` was done: the first one taken before a later step."""
    return next((item for item in snaps.numbers() if item["seq"] is not None and item["seq"] > cut), None)


@router.get("/agents/{agent_id}/runs")
def recent_runs(agent_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    """The agent's recent runs, newest first, so one can be picked to branch from."""
    guard(session, agent_id, user)
    records = session.scalars(
        select(RunRecord).where(RunRecord.agent_id == agent_id, RunRecord.status != "discarded").order_by(RunRecord.updated_at.desc()).limit(20)
    ).all()

    return [
        {"id": str(r.id), "goal": r.goal[:200], "status": r.status, "updated_at": utc_iso(r.updated_at)}
        for r in records
    ]


@router.get("/runs/{run_id}/steps")
def run_steps(run_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    """What happened in a run, step by step, so a point to branch from can be chosen."""
    run_for(session, run_id, user)

    rows = session.scalars(select(RunMessage).where(RunMessage.run_id == run_id).order_by(RunMessage.seq)).all()

    return [
        {
            "step": row.seq,
            "role": row.data["role"],
            "text": preview(row.data),
            "tools": [call["name"] for call in row.data.get("tool_calls") or []],
        }
        for row in rows
    ]


@router.post("/runs/{run_id}/fork", status_code=201)
def fork_run(run_id: uuid.UUID, request: ForkRequest, session: Session = Depends(get_session), user=Depends(current_user)):
    """Starts a new attempt from any step of a run. The new run is saved as paused and shows up as a card to resume, so it
    can be given to the same agent (to try another approach) or to another one. The original run is never changed."""
    source = run_for(session, run_id, user)

    if source.status == "discarded":
        raise HTTPException(status_code=409, detail="That run was discarded, so there is nothing to branch from.")

    rows = session.scalars(select(RunMessage).where(RunMessage.run_id == run_id).order_by(RunMessage.seq)).all()

    if not rows:
        raise HTTPException(status_code=409, detail="Nothing was saved for that run.")

    cut = len(rows) - 1 if request.from_step is None else request.from_step

    if not 0 <= cut < len(rows):
        raise HTTPException(status_code=422, detail=f"from_step must be from 0 to {len(rows) - 1}.")

    target_id = request.agent_id or source.agent_id
    target = agent_for(session, target_id, user)  # a branch can only be handed to an agent of the same owner
    original = session.get(Agent, source.agent_id)

    if original is not None and target.model_id != original.model_id:
        raise HTTPException(status_code=422, detail="A branch can only go to an agent that uses the same model, because the saved steps are specific to it.")

    if busy(target_id) or busy(source.agent_id):
        raise HTTPException(status_code=409, detail="That agent is busy. Wait for it to finish, or stop it, then branch.")

    kept = whole_steps([dict(row.data) for row in rows[: cut + 1]])
    files = None
    original_workspace = Path(source.folder) if source.folder else agent_workspace(source.agent_id)

    if request.restore_files and original_workspace.exists():
        snaps = folders.snapshots_for(source.agent_id, original_workspace, source.id)
        state = start_state(snaps, len(kept) - 1) if snaps.available() and snaps.git_dir.exists() else None

        if state is not None:
            if target_id == source.agent_id:
                done = snaps.revert(state["number"])
                files = f"Files put back as they were at that step ({done['restored']} restored, {done['removed']} removed). "\
                        f"The end of the first attempt is kept as checkpoint {done['safety']} of the original run."
            else:
                files = f"{export_files(snaps, state['number'], folders.working_folder(session, target_id))} files copied into the other agent's workspace."
        else:
            files = "No file changed after that step, so the files are as they were."

    instruction = request.instruction.strip()
    note = BRANCH_TEXT + (f" What to do differently: {instruction}" if instruction else "")
    goal = source.goal if not instruction else f"{source.goal}\n\n(New attempt: {instruction})"

    branch = RunRecord(
        agent_id=target_id, conversation_id=None, goal=goal, status="paused",
        reason=f"A new attempt, branched from step {cut} of an earlier run. Press Resume to start it.",
        saved_turn=False, folder=branch_folder(session, source, target_id),
    )
    session.add(branch)
    session.flush()

    for seq, data in enumerate([*kept, {"role": "user", "content": note}]):
        session.add(RunMessage(run_id=branch.id, seq=seq, data=data))

    session.commit()

    return {"run": str(branch.id), "agent_id": str(target_id), "from_step": cut, "steps_kept": len(kept), "files": files}
