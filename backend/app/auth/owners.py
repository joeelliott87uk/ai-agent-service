"""Who may see what. Every agent has one owner, and everything else (chats, runs, notes, files) belongs to an agent, so
checking the agent is checking the owner. When the check fails the answer is the same "not found" as for something that
does not exist, so nobody can tell which ids are real."""
from fastapi import HTTPException
from sqlalchemy import select, update

from app.persistence.models import Agent, Conversation, Message, Note, RunRecord, User, Workflow


def owns(agent, user):
    """With sign-in switched off there is no user, and everything is visible."""
    return user is None or (agent is not None and agent.owner_id == user.id)


def agent_for(db, agent_id, user):
    agent = db.get(Agent, agent_id)

    if agent is None or not owns(agent, user):
        raise HTTPException(status_code=404, detail="Agent not found")

    return agent


def conversation_for(db, conversation_id, user):
    conversation = db.get(Conversation, conversation_id)

    if conversation is None or not owns(db.get(Agent, conversation.agent_id), user):
        raise HTTPException(status_code=404, detail="Conversation not found")

    return conversation


def message_for(db, message_id, user):
    message = db.get(Message, message_id)
    conversation = db.get(Conversation, message.conversation_id) if message else None

    if message is None or not owns(db.get(Agent, conversation.agent_id), user):
        raise HTTPException(status_code=404, detail="Message not found")

    return message


def note_for(db, note_id, user):
    note = db.get(Note, note_id)

    if note is None or not owns(db.get(Agent, note.agent_id), user):
        raise HTTPException(status_code=404, detail="Note not found")

    return note


def run_for(db, run_id, user):
    record = db.get(RunRecord, run_id)

    if record is None or not owns(db.get(Agent, record.agent_id), user):
        raise HTTPException(status_code=404, detail="Run not found")

    return record


def workflow_for(db, workflow_id, user):
    workflow = db.get(Workflow, workflow_id)

    if workflow is None or not (user is None or workflow.owner_id == user.id):
        raise HTTPException(status_code=404, detail="Workflow not found")

    return workflow


def claim_unowned(db):
    """Agents made before accounts existed, or while sign-in was off, have no owner and would be invisible to everyone.
    They go to the oldest account, which is the person who set the service up."""
    first = db.scalar(select(User).order_by(User.created_at, User.username).limit(1))

    if first is None:
        return 0

    result = db.execute(update(Agent).where(Agent.owner_id.is_(None)).values(owner_id=first.id))
    db.commit()

    return result.rowcount


def guard(db, agent_id, user):
    """The same check for routes that never looked an agent up before and answer an unknown one with an empty reply."""
    if user is not None:
        agent_for(db, agent_id, user)