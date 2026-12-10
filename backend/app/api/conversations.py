import uuid
from datetime import timezone

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.media.headshots import chat_image_urls, remove_chat_images
from app.auth.deps import current_user
from app.auth.owners import agent_for, conversation_for
from app.persistence.database import get_session
from app.persistence.models import Conversation

router = APIRouter()

LIST_LIMIT = 50


def utc_iso(moment):
    """A time as text that says it is UTC. The database gives back times without a zone, which a browser would read as its own."""
    if moment is None:
        return None

    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).isoformat()


def find_conversation(session, conversation_id, user=None):
    return conversation_for(session, conversation_id, user)


@router.get("/agents/{agent_id}/conversations")
def list_conversations(agent_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    agent_for(session, agent_id, user)

    found = session.scalars(
        select(Conversation)
        .where(Conversation.agent_id == agent_id)
        .order_by(Conversation.updated_at.desc())
        .limit(LIST_LIMIT)
    )

    return [
        {"id": str(item.id), "title": item.title, "updated_at": item.updated_at.isoformat()}
        for item in found
    ]


@router.get("/conversations/{conversation_id}")
def get_conversation(conversation_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    conversation = find_conversation(session, conversation_id, user)

    return {
        "id": str(conversation.id),
        "title": conversation.title,
        "messages": [
            {
                "id": message.id,
                "role": message.role,
                "content": message.content,
                "image": message.image,
                "images": [attachment.url for attachment in message.attachments],
                "created_at": utc_iso(message.created_at),
                "feedback": message.feedback,
            }
            for message in conversation.messages
        ],
    }


@router.delete("/conversations/{conversation_id}", status_code=204)
def delete_conversation(conversation_id: uuid.UUID, session: Session = Depends(get_session), user=Depends(current_user)):
    conversation = find_conversation(session, conversation_id, user)
    images = chat_image_urls(conversation.messages)

    session.delete(conversation)
    session.commit()

    remove_chat_images(images)