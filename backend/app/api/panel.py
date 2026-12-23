import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.auth.deps import current_user
from app.auth.owners import guard
from app.persistence.database import get_session
from app.persistence.models import PanelDoc
from app.runtime import panel
from app.runtime.runs import hear, runs

router = APIRouter()


def tell_if_working(doc):
    """What the user writes in a document while the agent is working reaches it at its next step, the same way a message
    said to it does. Otherwise it would not know until the user next wrote in the chat."""
    run = runs.current(doc.agent_id)

    if run is not None:
        hear(run, f'I have just written in the panel document "{doc.title}". Read it with read_doc now and act on what it says.')


class Line(BaseModel):
    text: str
    done: bool = False


class Written(BaseModel):
    title: str
    content: str = ""
    items: list[Line] = []


class Tick(BaseModel):
    index: int
    done: bool


@router.get("/agents/{agent_id}/panel")
def show_panel(agent_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    """Everything the panel beside the chat shows for one agent: what its browser saw lately, and its documents and checklists."""
    guard(session, agent_id, user)

    return {"views": panel.views(agent_id), "docs": panel.docs(session, agent_id)}


def owned_doc(session, doc_id, user):
    doc = session.get(PanelDoc, doc_id)

    if doc is None:
        raise HTTPException(status_code=404, detail="That document is no longer there.")

    guard(session, doc.agent_id, user)

    return doc


@router.patch("/panel/docs/{doc_id}")
def tick_line(doc_id: uuid.UUID, body: Tick, session: Session = Depends(get_session), user=Depends(current_user)):
    try:
        return panel.described(panel.tick(session, owned_doc(session, doc_id, user), body.index, body.done))
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))


@router.put("/panel/docs/{doc_id}")
def edit_doc(doc_id: uuid.UUID, body: Written, session: Session = Depends(get_session), user=Depends(current_user)):
    """The user types into a document: its title, its text and its lines are saved as they left them."""
    try:
        doc = panel.edit(session, owned_doc(session, doc_id, user), body.title, body.content, [line.model_dump() for line in body.items])
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))

    tell_if_working(doc)

    return panel.described(doc)


@router.post("/agents/{agent_id}/panel/docs", status_code=201)
def start_doc(agent_id: uuid.UUID, body: Written, session: Session = Depends(get_session), user=Depends(current_user)):
    """The user starts a document of their own in an agent's panel."""
    guard(session, agent_id, user)

    try:
        doc = panel.start(session, agent_id, body.title, body.content, [line.model_dump() for line in body.items])
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))

    tell_if_working(doc)

    return panel.described(doc)


class Shared(BaseModel):
    shared: bool


@router.put("/panel/docs/{doc_id}/share")
def share_doc(doc_id: uuid.UUID, body: Shared, session: Session = Depends(get_session), user=Depends(current_user)):
    """The user opens a document to all of their agents, or closes it again."""
    try:
        return panel.described(panel.share(session, owned_doc(session, doc_id, user), body.shared))
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))


@router.delete("/panel/docs/{doc_id}", status_code=204)
def delete_doc(doc_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    session.delete(owned_doc(session, doc_id, user))
    session.commit()
