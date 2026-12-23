import asyncio
import base64
import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.media import headshots
from app.persistence.database import get_session
from app.persistence.models import Agent, PanelDoc
from app.providers import registry
from app.providers.fake_provider import FakeProvider
from app.runtime import panel
from app.runtime.loop import run_loop
from app.runtime.types import ModelInfo, ModelReply, Tool, ToolCall, ToolResult
from main import app


def picture():
    out = io.BytesIO()
    Image.new("RGB", (40, 30), "teal").save(out, "PNG")

    return base64.b64encode(out.getvalue()).decode()


@pytest.fixture
def chat(session, monkeypatch, tmp_path):
    model = FakeProvider([], models=[ModelInfo(id="fake-chat", provider="fake", kind="chat")])
    monkeypatch.setattr(registry, "PROVIDERS", {"fake": lambda model_id=None: model})
    monkeypatch.setattr(headshots, "CHAT_IMAGE_DIR", tmp_path)
    monkeypatch.setattr(panel, "VIEWS", {})
    registry.clear_cache()
    app.dependency_overrides[get_session] = lambda: session
    agent = Agent(name="Atlas", description="", gender="female", model_id="fake-chat", voice_id=None, headshot="", system_prompt="Be precise.", tools=[])
    session.add(agent)
    session.commit()

    yield TestClient(app), agent, model, tmp_path

    app.dependency_overrides.clear()
    registry.clear_cache()


def says(model, *calls):
    model.replies = [*(ModelReply(tool_calls=[ToolCall(id=f"c{number}", name=name, arguments=arguments)]) for number, (name, arguments) in enumerate(calls)), ModelReply(message="Done.")]


def test_an_agent_writes_a_document_and_the_user_finds_it_in_the_panel(chat):
    client, agent, model, _ = chat
    says(model, ("write_doc", {"title": "Launch  plan", "content": "# Plan\n\nShip on Friday.", "checklist": [], "add": False}))
    reply = client.post("/chat", json={"message": "Write the plan", "agent_id": str(agent.id)}).json()
    shown = client.get(f"/agents/{agent.id}/panel").json()

    assert reply["steps"][0]["result"] == '"Launch plan" is in the panel beside the chat as a document, where the user can read it.'
    assert [(doc["title"], doc["kind"], doc["content"], doc["items"]) for doc in shown["docs"]] == [("Launch plan", "doc", "# Plan\n\nShip on Friday.", [])]


def test_a_checklist_is_kept_up_to_date_by_writing_it_again_and_the_user_can_tick_it(chat, session):
    client, agent, model, _ = chat
    lines = [{"text": "Write the pages", "done": True}, {"text": "Check them on a phone", "done": False}]
    says(model, ("write_doc", {"title": "To do", "content": "", "checklist": lines, "add": False}))
    client.post("/chat", json={"message": "List it", "agent_id": str(agent.id)})
    doc = client.get(f"/agents/{agent.id}/panel").json()["docs"][0]

    assert (doc["kind"], doc["items"]) == ("checklist", lines)

    ticked = client.patch(f"/panel/docs/{doc['id']}", json={"index": 1, "done": True})

    assert ticked.status_code == 200 and [item["done"] for item in ticked.json()["items"]] == [True, True]
    assert client.patch(f"/panel/docs/{doc['id']}", json={"index": 9, "done": True}).status_code == 422

    says(model, ("read_doc", {"title": "to do"}), ("read_doc", {"title": ""}), ("write_doc", {"title": "To do", "content": "All done.", "checklist": [*lines, {"text": "Ship", "done": False}], "add": False}))
    steps = client.post("/chat", json={"message": "Carry on", "agent_id": str(agent.id)}).json()["steps"]

    assert steps[0]["result"] == "To do (a checklist)\n[x] Write the pages\n[x] Check them on a phone"  # the agent sees what the user ticked
    assert steps[1]["result"] == "Documents in the panel: To do (checklist)"
    assert session.query(PanelDoc).count() == 1 and len(client.get(f"/agents/{agent.id}/panel").json()["docs"][0]["items"]) == 3  # replaced, not added beside


def test_a_document_can_be_deleted_and_a_bad_one_is_refused(chat):
    client, agent, model, _ = chat
    says(model, ("write_doc", {"title": "Notes", "content": "x", "checklist": [], "add": False}), ("write_doc", {"title": " ", "content": "x", "checklist": [], "add": False}), ("write_doc", {"title": "Empty", "content": "", "checklist": [], "add": False}), ("read_doc", {"title": "Missing"}))
    steps = client.post("/chat", json={"message": "go", "agent_id": str(agent.id)}).json()["steps"]
    doc = client.get(f"/agents/{agent.id}/panel").json()["docs"][0]

    assert [step["result"] for step in steps[1:]] == [
        "Error: Give the document a title.", "Error: Give the document some content, or the checklist some lines.",
        "Error: There is no document called Missing. In the panel now: Notes.",
    ]
    assert client.delete(f"/panel/docs/{doc['id']}").status_code == 204 and client.get(f"/agents/{agent.id}/panel").json()["docs"] == []
    assert client.delete(f"/panel/docs/{doc['id']}").status_code == 404


def test_what_the_agents_browser_saw_is_shown_newest_last_and_only_so_many(chat, monkeypatch):
    client, agent, model, folder = chat
    monkeypatch.setattr(panel, "MOST_VIEWS", 2)

    for place in ("/", "/login", "/account"):
        panel.saw(agent.id, {"name": "use_app", "arguments": {"path": place}, "image": picture(), "text": f"The page is now http://127.0.0.1:5000{place}. Title: App.\nSteps:\n1. click Sign in: done\nThe picture is attached for you to look at."})

    views = client.get(f"/agents/{agent.id}/panel").json()["views"]

    assert [view["path"] for view in views] == ["/login", "/account"] and views[-1]["tool"] == "use_app"
    assert views[-1]["text"] == "The page is now http://127.0.0.1:5000/account. Title: App.\nSteps:\n1. click Sign in: done"
    assert views[-1]["image"].startswith("/media/") and len(list(folder.iterdir())) == 3


def test_a_look_at_a_page_is_passed_on_as_it_happens_and_other_results_are_not():
    look = Tool(name="screenshot_app", description="Looks.", parameters={"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"], "additionalProperties": False}, function=lambda path: ToolResult(text=f"Screenshot of {path}.", image=picture(), look=True))
    plain = Tool(name="echo", description="Echoes.", parameters={"type": "object", "properties": {}, "required": [], "additionalProperties": False}, function=lambda: "hello")
    model = FakeProvider([ModelReply(tool_calls=[ToolCall(id="1", name="screenshot_app", arguments={"path": "/"})]), ModelReply(tool_calls=[ToolCall(id="2", name="echo", arguments={})]), ModelReply(message="Done.")])
    seen = []
    asyncio.run(run_loop(model, [{"role": "user", "content": "go"}], [look, plain], progress=seen.append))
    looks = [event for event in seen if event["kind"] == "look"]

    assert [(event["name"], event["arguments"], event["text"]) for event in looks] == [("screenshot_app", {"path": "/"}, "Screenshot of /.")] and looks[0]["image"]



def test_every_agent_is_told_that_a_doc_the_user_asks_for_goes_in_the_panel():
    from app.runtime import panel as side

    assert "When the user asks for a doc, a plan, a roadmap, notes" in side.STANDING and "write it there with write_doc" in side.STANDING
    assert "Do not write it as a file in the project" in side.STANDING and "only when the user asks for a file" in side.STANDING


# --- the user types into the documents too ---

def test_the_user_edits_a_document_and_the_agent_cannot_write_over_it_unread(chat):
    client, agent, model, _ = chat
    says(model, ("write_doc", {"title": "Plan", "content": "Ship on Friday.", "checklist": [], "add": False}))
    client.post("/chat", json={"message": "Write the plan", "agent_id": str(agent.id)})
    doc = client.get(f"/agents/{agent.id}/panel").json()["docs"][0]

    assert doc["yours"] is False

    saved = client.put(f"/panel/docs/{doc['id']}", json={"title": "Product plan", "content": "Ship on Monday. One interface, settings in a modal.", "items": [{"text": "Agree the core screen", "done": False}, {"text": "  "}]})

    assert saved.status_code == 200 and (saved.json()["title"], saved.json()["kind"], saved.json()["yours"]) == ("Product plan", "checklist", True)
    assert saved.json()["items"] == [{"text": "Agree the core screen", "done": False}]

    says(model, ("write_doc", {"title": "Product plan", "content": "Ship on Friday.", "checklist": [], "add": False}), ("read_doc", {"title": "Product plan"}), ("write_doc", {"title": "Product plan", "content": "Ship on Monday. One interface, settings in a modal. Build order agreed.", "checklist": [], "add": False}))
    reply = client.post("/chat", json={"message": "Update it", "agent_id": str(agent.id)}).json()

    assert 'since you last read them the user has edited these panel documents themselves: "Product plan".' in next(message["content"] for message in model.calls[-4] if message["role"] == "user" and message["content"].startswith("Update it"))  # told with the message, once
    assert "The user has edited" not in model.systems[-1] and "has edited these panel documents" not in model.systems[-1]  # and not as a standing instruction, which never goes away
    assert reply["steps"][0]["result"] == 'Error: "Product plan" has been changed by the user since you last read it. Read it with read_doc, keep what they wrote, and then write it again with your changes.'
    assert "Ship on Monday. One interface, settings in a modal." in reply["steps"][1]["result"] and "[ ] Agree the core screen" in reply["steps"][1]["result"]
    assert reply["steps"][2]["result"].startswith('"Product plan" is in the panel')  # having read it, it may build on it

    after = client.get(f"/agents/{agent.id}/panel").json()["docs"][0]

    assert after["yours"] is False and after["content"].endswith("Build order agreed.")

    says(model)
    client.post("/chat", json={"message": "Thanks", "agent_id": str(agent.id)})

    assert "has edited these panel documents" not in str(model.calls[-1][-1]["content"])


def test_the_user_starts_a_document_of_their_own_and_a_tick_counts_as_their_change(chat):
    client, agent, model, _ = chat
    made = client.post(f"/agents/{agent.id}/panel/docs", json={"title": "My notes", "content": "The sidebar will grow.", "items": []})

    assert made.status_code == 201 and (made.json()["title"], made.json()["yours"], made.json()["kind"]) == ("My notes", True, "doc")
    assert client.post(f"/agents/{agent.id}/panel/docs", json={"title": "My notes", "content": "x", "items": []}).json()["detail"] == 'There is already a document called "My notes".'
    assert client.post(f"/agents/{agent.id}/panel/docs", json={"title": " ", "content": "x", "items": []}).status_code == 422

    blank = client.post(f"/agents/{agent.id}/panel/docs", json={"title": "To do", "content": "", "items": [{"text": "Pick the orange", "done": False}]}).json()
    says(model, ("read_doc", {"title": "To do"}))
    client.post("/chat", json={"message": "Read it", "agent_id": str(agent.id)})
    ticked = client.patch(f"/panel/docs/{blank['id']}", json={"index": 0, "done": True}).json()

    assert ticked["yours"] is True  # read once, then changed again by the user


def test_a_document_the_tool_keeps_cannot_be_edited_by_hand_and_a_title_cannot_be_taken_twice(chat, session):
    client, agent, _, _ = chat
    panel.keep_plan(session.get_bind(), agent.id, {"title": "Plan: Ship", "content": "x", "items": [{"text": "1. Build", "done": False}]})
    other = client.post(f"/agents/{agent.id}/panel/docs", json={"title": "Notes", "content": "x", "items": []}).json()
    held = next(doc for doc in client.get(f"/agents/{agent.id}/panel").json()["docs"] if doc["held"])

    assert client.put(f"/panel/docs/{held['id']}", json={"title": "Plan: Ship", "content": "done, honest", "items": []}).json()["detail"].startswith("This one is kept by the tool itself")
    assert client.put(f"/panel/docs/{other['id']}", json={"title": "Plan: Ship", "content": "x", "items": []}).json()["detail"] == 'There is already a document called "Plan: Ship".'


def test_the_card_for_a_push_straight_to_main_says_so_and_a_push_for_review_does_not(chat, monkeypatch):
    from app.api import chat as chat_api
    from app.tools import sandbox_tools

    client, agent, model, _ = chat
    agent.tools = ["run_command"]
    asked = []

    async def answer(agent_id, tool, arguments, **asking):
        asked.append((tool, arguments))

        return True

    async def ran(command, network=False, **options):
        return "Exit code 0.\nok"

    monkeypatch.setattr(chat_api.approvals, "ask", answer)
    monkeypatch.setattr(sandbox_tools, "run_command", ran)
    says(model, ("run_command", {"command": "git push -u origin fix-nav", "network": True, "timeout_seconds": 0}), ("run_command", {"command": "git push origin fix-nav:main", "network": True, "timeout_seconds": 0}))
    client.post("/chat", json={"message": "Push it", "agent_id": str(agent.id)})

    assert [(tool, arguments.get("pushes_directly_to")) for tool, arguments in asked] == [("run_command", None), ("run_command", "main")]


# --- one document for each subject, carried on, not a new one for every update ---

def test_an_agent_adds_to_the_document_it_already_has_and_is_told_which_ones_there_are(chat, session):
    client, agent, model, _ = chat
    says(model, ("write_doc", {"title": "Luvio audit", "content": "Baseline: ae88caf.", "checklist": [{"text": "Trace TeamPanel", "done": False}], "add": False}))
    client.post("/chat", json={"message": "Start the audit", "agent_id": str(agent.id)})

    assert "Documents already in the panel" not in model.systems[-1]  # there were none yet

    says(model, ("write_doc", {"title": "Luvio audit", "content": "Update: 311 of 311 frontend tests pass.", "checklist": [{"text": "Run the backend tests", "done": False}], "add": True}))
    reply = client.post("/chat", json={"message": "Carry on", "agent_id": str(agent.id)}).json()
    docs = client.get(f"/agents/{agent.id}/panel").json()["docs"]

    assert 'Documents already in the panel, newest first: "Luvio audit". Keep one document for each subject and carry on in it' in model.systems[-1]
    assert reply["steps"][0]["result"].startswith('"Luvio audit" is in the panel') and len(docs) == 1  # still the one document
    assert docs[0]["content"] == "Baseline: ae88caf.\n\nUpdate: 311 of 311 frontend tests pass."
    assert [item["text"] for item in docs[0]["items"]] == ["Trace TeamPanel", "Run the backend tests"]

    client.put(f"/panel/docs/{docs[0]['id']}", json={"title": "Luvio audit", "content": "My own note.", "items": []})  # the user rewrites it
    says(model, ("write_doc", {"title": "Luvio audit", "content": "Backend: 40 pass.", "checklist": [], "add": True}), ("write_doc", {"title": "Fresh subject", "content": "x", "checklist": [], "add": True}), ("write_doc", {"title": "Luvio audit", "content": "", "checklist": [], "add": True}))
    reply = client.post("/chat", json={"message": "And the backend", "agent_id": str(agent.id)}).json()
    after = {doc["title"]: doc for doc in client.get(f"/agents/{agent.id}/panel").json()["docs"]}

    assert after["Luvio audit"]["content"] == "My own note.\n\nBackend: 40 pass."  # adding never writes over what the user typed
    assert after["Fresh subject"]["content"] == "x"  # a title that is not there yet starts the document
    assert reply["steps"][2]["result"] == "Error: Give the text or the lines to add."


def test_the_tools_own_records_are_not_offered_as_documents_to_carry_on_and_cannot_be_added_to(chat, session):
    client, agent, model, _ = chat
    panel.keep_plan(session.get_bind(), agent.id, {"title": "Plan: Ship", "content": "x", "items": [{"text": "1. Build", "done": False}]})

    assert panel.listed_note(session, agent.id) == ""

    says(model, ("write_doc", {"title": "Plan: Ship", "content": "Done, honest.", "checklist": [], "add": True}))
    reply = client.post("/chat", json={"message": "Tick it", "agent_id": str(agent.id)}).json()

    assert reply["steps"][0]["result"].startswith('Error: "Plan: Ship" is kept by the tool itself')


def test_a_second_read_of_an_unchanged_document_is_answered_in_a_line_not_with_the_whole_of_it_again(chat):
    client, agent, model, _ = chat
    made = client.post(f"/agents/{agent.id}/panel/docs", json={"title": "Tracker", "content": "", "items": [{"text": "Confirm scope", "done": True}]}).json()
    says(model, ("read_doc", {"title": "Tracker"}), ("read_doc", {"title": "Tracker"}), ("write_doc", {"title": "Tracker", "content": "", "checklist": [{"text": "Next step", "done": False}], "add": True}), ("read_doc", {"title": "Tracker"}))
    reply = client.post("/chat", json={"message": "Where are we?", "agent_id": str(agent.id)}).json()
    results = [step["result"] for step in reply["steps"]]

    assert "[x] Confirm scope" in results[0]
    assert results[1] == '"Tracker" has not changed since you read it a moment ago in this turn. Use what you already have: do not read it again.'
    assert "[ ] Next step" in results[3]  # it changed, so it is read in full again
    assert made["yours"] is True and client.get(f"/agents/{agent.id}/panel").json()["docs"][0]["yours"] is False


def test_what_the_user_writes_in_a_document_while_the_agent_works_reaches_it_at_its_next_step(chat):
    from app.runtime.runs import heard, runs

    client, agent, model, _ = chat
    made = client.post(f"/agents/{agent.id}/panel/docs", json={"title": "Tracker", "content": "x", "items": []}).json()

    assert runs.current(agent.id) is None  # nobody working, so nothing is queued and nothing breaks

    run = runs.start(agent.id)

    try:
        client.put(f"/panel/docs/{made['id']}", json={"title": "Tracker", "content": "Can you update? I feel like you're drifting.", "items": []})

        assert heard(run) == ['I have just written in the panel document "Tracker". Read it with read_doc now and act on what it says.']
    finally:
        runs.finish(agent.id, run)


# --- a document can be opened to all of the user's agents ---

def test_a_shared_document_can_be_read_and_carried_on_by_another_of_the_users_agents(chat, session):
    client, agent, model, _ = chat
    other = Agent(name="MacKenzie", description="", gender="female", model_id="fake-chat", voice_id=None, headshot="", system_prompt="Build.", tools=[], owner_id=agent.owner_id)
    session.add(other)
    session.commit()
    says(model, ("write_doc", {"title": "Product plan", "content": "One interface.", "checklist": [{"text": "Agree the core screen", "done": False}], "add": False}))
    client.post("/chat", json={"message": "Write the plan", "agent_id": str(agent.id)})
    doc = client.get(f"/agents/{agent.id}/panel").json()["docs"][0]

    assert doc["shared"] is False and client.get(f"/agents/{other.id}/panel").json()["docs"] == []  # private until the user shares it

    assert client.put(f"/panel/docs/{doc['id']}/share", json={"shared": True}).json()["shared"] is True
    seen = client.get(f"/agents/{other.id}/panel").json()["docs"]

    assert [(item["title"], item["from"], item["shared"]) for item in seen] == [("Product plan", agent.name, True)]
    assert "from" not in client.get(f"/agents/{agent.id}/panel").json()["docs"][0]

    says(model, ("read_doc", {"title": "Product plan"}), ("write_doc", {"title": "Product plan", "content": "Settings in a modal.", "checklist": [], "add": True}))
    reply = client.post("/chat", json={"message": "Carry on with the plan", "agent_id": str(other.id)}).json()

    assert f'"Product plan" (shared with you, started by {agent.name})' in model.systems[-1]  # the other agent is told it is there
    assert "One interface." in reply["steps"][0]["result"] and "[ ] Agree the core screen" in reply["steps"][0]["result"]

    both = [client.get(f"/agents/{who.id}/panel").json()["docs"] for who in (agent, other)]

    assert len(both[0]) == len(both[1]) == 1 and both[0][0]["id"] == both[1][0]["id"]  # one document, not a copy
    assert both[0][0]["content"] == "One interface.\n\nSettings in a modal."

    client.put(f"/panel/docs/{doc['id']}/share", json={"shared": False})

    assert client.get(f"/agents/{other.id}/panel").json()["docs"] == []  # closed again


def test_the_tools_own_records_cannot_be_shared(chat, session):
    client, agent, _, _ = chat
    panel.keep_plan(session.get_bind(), agent.id, {"title": "Plan: Ship", "content": "x", "items": [{"text": "1. Build", "done": False}]})
    held = client.get(f"/agents/{agent.id}/panel").json()["docs"][0]

    assert client.put(f"/panel/docs/{held['id']}/share", json={"shared": True}).json()["detail"].startswith("This one is the tool's own record of one agent's job")
