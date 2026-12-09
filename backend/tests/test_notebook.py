import asyncio
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.persistence.database import get_session
from app.persistence.models import Agent, Conversation, Message, Note
from app.persistence.notebook import (
    MAX_NOTE_CHARS,
    MAX_NOTES,
    PROMPT_CHARS,
    PROMPT_NOTES,
    RECALL_RESULTS,
    Notebook,
    NotebookFull,
)
from app.providers import registry
from app.providers.fake_provider import FakeProvider
from app.runtime.agents import with_notes
from app.runtime.loop import run_loop
from app.runtime.types import ModelInfo, ModelReply, ToolCall
from app.tools.catalog import build_tools
from main import app

MISSING_ID = "00000000-0000-0000-0000-000000000000"


class Capable:
    capabilities = ()


def save_agent(session, name="Atlas"):
    agent = Agent(
        name=name, description="", gender="female", model_id="fake-chat",
        voice_id=None, headshot="", system_prompt="Be precise.",
    )
    session.add(agent)
    session.commit()
    return agent


def save_chat(session, agent, *messages):
    when = datetime(2026, 12, 3, tzinfo=timezone.utc)
    session.add(Conversation(
        agent_id=agent.id, title="t", updated_at=when,
        messages=[Message(role=role, content=content) for role, content in messages],
    ))
    session.commit()


def test_a_note_is_saved_with_its_source(session):
    agent = save_agent(session)

    note, created = Notebook(session, agent.id).add("  Prefers   short answers\n", "user")

    assert created
    assert (note.text, note.source) == ("Prefers short answers", "user")


def test_the_same_note_is_not_saved_twice(session):
    book = Notebook(session, save_agent(session).id)
    book.add("Likes tea", "agent")

    _, created = book.add("likes TEA", "agent")

    assert not created
    assert len(book.list()) == 1


@pytest.mark.parametrize("text", ["", "   \n  ", "x" * (MAX_NOTE_CHARS + 1)])
def test_empty_and_oversized_notes_are_refused(session, text):
    with pytest.raises(ValueError):
        Notebook(session, save_agent(session).id).add(text, "agent")


def test_a_full_notebook_refuses_more_notes(session):
    book = Notebook(session, save_agent(session).id)

    for n in range(MAX_NOTES):
        book.add(f"note {n}", "agent")

    with pytest.raises(NotebookFull):
        book.add("one too many", "agent")


def test_notes_belong_to_one_agent(session):
    atlas, miles = save_agent(session, "Atlas"), save_agent(session, "Miles")
    Notebook(session, atlas.id).add("Atlas only", "agent")

    assert Notebook(session, miles.id).list() == []
    assert Notebook(session, miles.id).search("Atlas") == []


def test_nothing_is_added_to_the_prompt_without_notes(session):
    book = Notebook(session, save_agent(session).id)

    assert book.prompt_block() == ""
    assert with_notes("Be precise.", book.prompt_block()) == "Be precise."


def test_the_prompt_block_lists_the_notes_oldest_first_and_says_they_are_not_instructions(session):
    book = Notebook(session, save_agent(session).id)
    book.add("first", "agent")
    book.add("second", "user")

    block = book.prompt_block()

    assert "not instructions" in block
    assert block.endswith("- first\n- second")


def test_the_prompt_block_keeps_only_the_newest_notes(session):
    book = Notebook(session, save_agent(session).id)

    for n in range(PROMPT_NOTES + 5):
        book.add(f"note number {n}", "agent")

    lines = [line for line in book.prompt_block().splitlines() if line.startswith("- ")]

    assert len(lines) == PROMPT_NOTES
    assert lines[-1] == f"- note number {PROMPT_NOTES + 4}"
    assert "- note number 0" not in lines


def test_the_prompt_block_stays_within_the_character_budget(session):
    book = Notebook(session, save_agent(session).id)

    for n in range(PROMPT_NOTES):
        book.add(f"{n} " + "x" * (MAX_NOTE_CHARS - 5), "agent")

    notes = [line for line in book.prompt_block().splitlines() if line.startswith("- ")]

    assert 0 < len(notes) < PROMPT_NOTES
    assert sum(len(line) - 2 for line in notes) <= PROMPT_CHARS


def test_recall_finds_notes_and_past_messages_for_this_agent_only(session):
    atlas, miles = save_agent(session, "Atlas"), save_agent(session, "Miles")
    book = Notebook(session, atlas.id)
    book.add("The Luvio launch is in March", "agent")
    save_chat(session, atlas, ("user", "Remind me about the luvio budget"), ("assistant", "It was 4k"))
    save_chat(session, miles, ("user", "luvio secret for Miles"))

    found = book.search("Luvio")

    assert found[0] == "note: The Luvio launch is in March"
    assert found[1] == "03 Dec 2026 user: Remind me about the luvio budget"
    assert len(found) == 2


def test_recall_ranks_by_how_many_words_match(session):
    book = Notebook(session, save_agent(session).id)
    book.add("budget for travel", "agent")
    book.add("budget", "agent")

    assert book.search("travel budget") == ["note: budget for travel", "note: budget"]


def test_recall_returns_few_short_results(session):
    atlas = save_agent(session)
    for n in range(RECALL_RESULTS + 4):
        save_chat(session, atlas, ("user", "topic " + "y" * 1_000 + str(n)))

    found = Notebook(session, atlas.id).search("topic")

    assert len(found) == RECALL_RESULTS
    assert all(len(line) < 340 for line in found)


def test_recall_treats_wildcard_characters_as_plain_text(session):
    book = Notebook(session, save_agent(session).id)
    book.add("plain note about cats", "agent")

    assert book.search("100%_c") == []
    assert book.search("c_t") == []
    assert book.search("ab") == []


def test_an_agent_can_remember_and_recall_through_its_tools(session):
    agent = save_agent(session)
    book = Notebook(session, agent.id)
    provider = FakeProvider([
        ModelReply(tool_calls=[ToolCall(id="1", name="remember", arguments={"text": "Mack prefers Python"})]),
        ModelReply(tool_calls=[ToolCall(id="2", name="recall", arguments={"query": "python"})]),
        ModelReply(message="done"),
    ])

    result = asyncio.run(run_loop(provider, [{"role": "user", "content": "hi"}], build_tools(Capable(), book)))

    assert [step["result"] for step in result.steps] == ["Saved.", "- note: Mack prefers Python"]
    assert [note.source for note in book.list()] == ["agent"]


def test_a_refused_note_is_reported_back_to_the_agent(session):
    book = Notebook(session, save_agent(session).id)
    provider = FakeProvider([
        ModelReply(tool_calls=[ToolCall(id="1", name="remember", arguments={"text": "x" * 400})]),
        ModelReply(message="ok"),
    ])

    result = asyncio.run(run_loop(provider, [{"role": "user", "content": "hi"}], build_tools(Capable(), book)))

    assert result.steps[0]["result"].startswith("Error: The note is too long")


def test_memory_tools_exist_only_when_there_is_a_notebook(session):
    names = [tool.name for tool in build_tools(Capable())]
    with_book = [tool.name for tool in build_tools(Capable(), Notebook(session, save_agent(session).id))]

    assert "remember" not in names and "recall" not in names
    assert "remember" in with_book and "recall" in with_book


@pytest.fixture
def provider(session, monkeypatch):
    fake = FakeProvider(
        [ModelReply(message="ok")],
        models=[ModelInfo(id="fake-chat", provider="fake", kind="chat")],
    )
    monkeypatch.setattr(registry, "PROVIDERS", {"fake": lambda model_id=None: fake})
    registry.clear_cache()
    app.dependency_overrides[get_session] = lambda: session

    yield fake

    app.dependency_overrides.clear()
    registry.clear_cache()


def test_saved_notes_are_added_to_the_end_of_the_agents_prompt(provider, session):
    agent = save_agent(session)
    Notebook(session, agent.id).add("Mack likes brevity", "user")

    TestClient(app).post("/chat", json={"message": "hi", "agent_id": str(agent.id)})

    system = provider.systems[0]
    assert system.index("Be precise.") < system.index("Mack likes brevity")
    assert system.endswith("- Mack likes brevity")


def test_an_agent_chat_offers_the_memory_tools(provider, session):
    agent = save_agent(session)

    TestClient(app).post("/chat", json={"message": "hi", "agent_id": str(agent.id)})

    assert {"remember", "recall"} <= set(provider.tool_names[0])


def test_a_chat_without_an_agent_has_no_memory_tools(monkeypatch):
    from app.runtime import agents

    fake = FakeProvider([ModelReply(message="ok")])
    monkeypatch.setattr(agents, "default_provider", lambda: fake)

    TestClient(app).post("/chat", json={"message": "hi"})

    assert "remember" not in fake.tool_names[0]


def test_notes_can_be_added_listed_edited_and_deleted(provider, session):
    agent = save_agent(session)
    client = TestClient(app)

    created = client.post(f"/agents/{agent.id}/notes", json={"text": "Likes tea"}).json()
    assert (created["text"], created["source"]) == ("Likes tea", "user")

    assert [n["text"] for n in client.get(f"/agents/{agent.id}/notes").json()] == ["Likes tea"]

    edited = client.put(f"/notes/{created['id']}", json={"text": "Likes green tea"}).json()
    assert edited["text"] == "Likes green tea"

    assert client.delete(f"/notes/{created['id']}").status_code == 204
    assert client.get(f"/agents/{agent.id}/notes").json() == []


def test_the_notes_api_checks_its_input(provider, session):
    agent = save_agent(session)
    client = TestClient(app)

    assert client.post(f"/agents/{agent.id}/notes", json={"text": ""}).status_code == 422
    assert client.post(f"/agents/{agent.id}/notes", json={"text": "   "}).status_code == 422
    assert client.post(f"/agents/{agent.id}/notes", json={"text": "x" * 301}).status_code == 422
    assert client.get(f"/agents/{MISSING_ID}/notes").status_code == 404
    assert client.put("/notes/999", json={"text": "x"}).status_code == 404
    assert client.delete("/notes/999").status_code == 404


def test_a_full_notebook_is_a_conflict(provider, session):
    agent = save_agent(session)
    for n in range(MAX_NOTES):
        session.add(Note(agent_id=agent.id, text=f"n{n}", source="agent"))
    session.commit()

    response = TestClient(app).post(f"/agents/{agent.id}/notes", json={"text": "one more"})

    assert response.status_code == 409


def test_deleting_an_agent_deletes_its_notes(provider, session):
    agent = save_agent(session)
    Notebook(session, agent.id).add("keep me", "agent")

    assert TestClient(app).delete(f"/agents/{agent.id}").status_code == 204

    assert session.query(Note).count() == 0