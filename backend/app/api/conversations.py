import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.media.headshots import chat_image_urls, remove_chat_images
from app.persistence.database import get_session
from app.persistence.models import Agent, Conversation

router = APIRouter()

LIST_LIMIT = 50


def find_conversation(session, conversation_id):
    conversation = session.get(Conversation, conversation_id)

    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    return conversation


@router.get("/agents/{agent_id}/conversations")
def list_conversations(agent_id: uuid.UUID, session: Session = Depends(get_session)):
    if session.get(Agent, agent_id) is None:
        raise HTTPException(status_code=404, detail="Agent not found")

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
def get_conversation(conversation_id: uuid.UUID, session: Session = Depends(get_session)):
    conversation = find_conversation(session, conversation_id)

    return {
        "id": str(conversation.id),
        "title": conversation.title,
        "messages": [
            {
                "role": message.role,
                "content": message.content,
                "image": message.image,
                "images": [attachment.url for attachment in message.attachments],
            }
            for message in conversation.messages
        ],
    }


@router.delete("/conversations/{conversation_id}", status_code=204)
def delete_conversation(conversation_id: uuid.UUID, session: Session = Depends(get_session)):
    conversation = find_conversation(session, conversation_id)
    images = chat_image_urls(conversation.messages)

    session.delete(conversation)
    session.commit()

    remove_chat_images(images)