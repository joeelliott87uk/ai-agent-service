import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.persistence.database import get_session
from app.persistence.models import Agent, Note
from app.persistence.notebook import MAX_NOTE_CHARS, Notebook, NotebookFull, clean

router = APIRouter()


class NoteIn(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_NOTE_CHARS)


def note_out(note):
    return {
        "id": note.id,
        "text": note.text,
        "source": note.source,
        "created_at": note.created_at.isoformat(),
    }


def find_agent(session, agent_id):
    agent = session.get(Agent, agent_id)

    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found")

    return agent


def find_note(session, note_id):
    note = session.get(Note, note_id)

    if note is None:
        raise HTTPException(status_code=404, detail="Note not found")

    return note


@router.get("/agents/{agent_id}/notes")
def list_notes(agent_id: uuid.UUID, session: Session = Depends(get_session)):
    find_agent(session, agent_id)

    return [note_out(note) for note in Notebook(session, agent_id).list()]


@router.post("/agents/{agent_id}/notes", status_code=201)
def add_note(agent_id: uuid.UUID, request: NoteIn, session: Session = Depends(get_session)):
    find_agent(session, agent_id)

    try:
        note, _ = Notebook(session, agent_id).add(request.text, "user")
    except NotebookFull as error:
        raise HTTPException(status_code=409, detail=str(error))
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))

    return note_out(note)


@router.put("/notes/{note_id}")
def edit_note(note_id: int, request: NoteIn, session: Session = Depends(get_session)):
    note = find_note(session, note_id)

    try:
        note.text = clean(request.text)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))

    session.commit()

    return note_out(note)


@router.delete("/notes/{note_id}", status_code=204)
def delete_note(note_id: int, session: Session = Depends(get_session)):
    session.delete(find_note(session, note_id))
    session.commit()