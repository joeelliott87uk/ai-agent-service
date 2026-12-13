import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth.deps import current_user
from app.auth.owners import agent_for, note_for
from app.persistence.database import get_session
from app.persistence.notebook import MAX_NOTE_CHARS, Notebook, NotebookFull, clean

router = APIRouter()


class NoteIn(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_NOTE_CHARS)


def note_out(note):
    return {
        "id": note.id,
        "text": note.text,
        "source": note.source,
        "adult": bool(note.adult),
        "created_at": note.created_at.isoformat(),
    }


def find_agent(session, agent_id, user=None):
    return agent_for(session, agent_id, user)


def find_note(session, note_id, user=None):
    return note_for(session, note_id, user)


@router.get("/agents/{agent_id}/notes")
def list_notes(agent_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    find_agent(session, agent_id, user)

    return [note_out(note) for note in Notebook(session, agent_id).list(everything=True)]


@router.post("/agents/{agent_id}/notes", status_code=201)
def add_note(agent_id: uuid.UUID, request: NoteIn, session: Session = Depends(get_session), user=Depends(current_user)):
    agent = find_agent(session, agent_id, user)

    try:
        note, _ = Notebook(session, agent_id, adult=agent.adult).add(request.text, "user")  # a note written for an adult agent is kept with its adult ones
    except NotebookFull as error:
        raise HTTPException(status_code=409, detail=str(error))
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))

    return note_out(note)


@router.put("/notes/{note_id}")
def edit_note(note_id: int, request: NoteIn, session: Session = Depends(get_session), user=Depends(current_user)):
    note = find_note(session, note_id, user)

    try:
        note.text = clean(request.text)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))

    session.commit()

    return note_out(note)


@router.delete("/notes/{note_id}", status_code=204)
def delete_note(note_id: int, session: Session = Depends(get_session), user=Depends(current_user)):
    session.delete(find_note(session, note_id, user))
    session.commit()
