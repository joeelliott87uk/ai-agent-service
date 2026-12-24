"""A model's help inside the editor: a suggestion at the cursor and a selection rewritten, from whichever model the
owner chose, with what each cost written down."""
import pytest
from fastapi.testclient import TestClient

from app.persistence.database import get_session
from app.persistence.models import UsageEntry
from app.providers import registry
from app.providers.fake_provider import FakeProvider
from app.runtime import code_settings, folders, inline, projects
from app.runtime.types import ModelInfo, ModelReply
from app.tools import file_tools
from main import app

USED = {"input": 1000, "output": 100}


@pytest.fixture
def project(tmp_path, monkeypatch, session):
    place = tmp_path / "app" / "workspace"
    place.mkdir(parents=True)
    monkeypatch.setattr(file_tools, "WORKSPACE", place)
    monkeypatch.setattr(folders, "APP", place.parent)
    folder = tmp_path / "work" / "site"
    folder.mkdir(parents=True)

    return projects.open_folder(session, None, str(folder))


@pytest.fixture
def model(session, monkeypatch):
    fake = FakeProvider([], models=[ModelInfo(id="fake-chat", provider="fake", kind="chat")])
    monkeypatch.setattr(registry, "PROVIDERS", {"fake": lambda model_id=None: fake})
    registry.clear_cache()
    app.dependency_overrides[get_session] = lambda: session
    code_settings.save(session, None, {**code_settings.DEFAULTS, "assist_model": "fake-chat", "suggest": True})

    yield fake

    app.dependency_overrides.clear()
    registry.clear_cache()


def test_a_suggestion_is_what_the_chosen_model_would_write_next_and_its_cost_is_written_down(session, project, model):
    model.replies.append(ModelReply(message="return a + b", usage=USED))

    said = TestClient(app).post(f"/projects/{project.id}/suggest", json={"path": "src/sum.py", "before": "def add(a, b):\n    ", "after": "\n\nprint(add(1, 2))\n"})

    assert said.status_code == 200 and said.json() == {"text": "return a + b"}
    assert "def add(a, b):" in model.calls[0][0]["content"] and "print(add(1, 2))" in model.calls[0][0]["content"] and "src/sum.py" in model.calls[0][0]["content"]
    assert "only the text to insert" in model.systems[0]
    assert [(entry.context, entry.model_id) for entry in session.query(UsageEntry).all()] == [(inline.COMPLETION, "fake-chat")]


def test_a_suggestion_loses_its_fence_and_whatever_is_already_after_the_cursor(session, project, model):
    model.replies += [ModelReply(message="```python\nreturn a + b\n```"), ModelReply(message="a + b)\nprint(total)"), ModelReply(message="  \n")]
    client = TestClient(app)

    fenced = client.post(f"/projects/{project.id}/suggest", json={"path": "a.py", "before": "    ", "after": ""}).json()
    repeated = client.post(f"/projects/{project.id}/suggest", json={"path": "a.py", "before": "total = add(", "after": "\nprint(total)\n"}).json()
    nothing = client.post(f"/projects/{project.id}/suggest", json={"path": "a.py", "before": "x", "after": ""}).json()

    assert fenced == {"text": "return a + b"} and repeated == {"text": "a + b)\n"} and nothing == {"text": ""}


def test_only_what_is_near_the_cursor_is_sent(session, project, model):
    model.replies.append(ModelReply(message="x"))

    TestClient(app).post(f"/projects/{project.id}/suggest", json={"path": "a.py", "before": "FAR\n" + "near\n" * 2000, "after": "close\n" * 400 + "DISTANT"})

    assert "FAR" not in model.calls[0][0]["content"] and "DISTANT" not in model.calls[0][0]["content"] and "near" in model.calls[0][0]["content"]


def test_a_selection_is_rewritten_as_asked_and_keeps_the_line_end_it_had(session, project, model):
    model.replies.append(ModelReply(message="def add(a: int, b: int) -> int:\n    return a + b", usage=USED))

    said = TestClient(app).post(f"/projects/{project.id}/rewrite", json={"path": "sum.py", "before": "", "selected": "def add(a, b):\n    return a + b\n", "after": "", "instruction": "Add type hints"})

    assert said.json() == {"text": "def add(a: int, b: int) -> int:\n    return a + b\n"}
    assert "What to do: Add type hints" in model.calls[0][0]["content"] and "replaces the selection" in model.systems[0]
    assert session.query(UsageEntry).one().context == inline.EDIT


def test_nothing_is_changed_when_the_model_sends_nothing_back_or_too_much_is_selected(session, project, model):
    model.replies.append(ModelReply(message=""))
    client = TestClient(app)

    empty = client.post(f"/projects/{project.id}/rewrite", json={"path": "a.py", "selected": "x = 1\n", "instruction": "Rename x"})
    large = client.post(f"/projects/{project.id}/rewrite", json={"path": "a.py", "selected": "x" * (inline.MOST_SELECTED + 1), "instruction": "Rename x"})

    assert empty.status_code == 422 and "nothing was changed" in empty.json()["detail"]
    assert large.status_code == 422 and "Select less" in large.json()["detail"] and len(model.calls) == 1


def test_with_no_model_chosen_or_one_that_cannot_be_reached_nothing_is_asked_and_the_owner_is_told(session, project, model):
    client = TestClient(app)
    code_settings.save(session, None, {**code_settings.DEFAULTS})

    none = client.post(f"/projects/{project.id}/suggest", json={"path": "a.py", "before": "x"})

    code_settings.save(session, None, {**code_settings.DEFAULTS, "assist_model": "gone-model"})
    gone = client.post(f"/projects/{project.id}/suggest", json={"path": "a.py", "before": "x"})

    assert none.status_code == 422 and "Choose one in the editor's settings" in none.json()["detail"]
    assert gone.status_code == 422 and "gone-model is not a model this app can reach now" in gone.json()["detail"]
    assert model.calls == [] and session.query(UsageEntry).count() == 0


def test_a_model_that_fails_is_said_plainly_and_another_site_cannot_spend_the_owners_money(session, project, model):
    async def broken(messages, tools, system=None):
        raise RuntimeError("rate limited")

    model.complete = broken
    client = TestClient(app)

    failed = client.post(f"/projects/{project.id}/suggest", json={"path": "a.py", "before": "x"})
    elsewhere = client.post(f"/projects/{project.id}/suggest", json={"path": "a.py", "before": "x"}, headers={"origin": "https://elsewhere.example"})

    assert failed.status_code == 422 and failed.json()["detail"] == "fake-chat could not answer: rate limited"
    assert elsewhere.status_code == 403


def test_the_two_settings_are_kept_and_both_start_off(session, project, model):
    client = TestClient(app)

    assert code_settings.DEFAULTS["assist_model"] == "" and code_settings.DEFAULTS["suggest"] is False

    saved = client.put("/settings/code", json={**code_settings.DEFAULTS, "assist_model": "fake-chat", "suggest": True})

    assert saved.status_code == 200 and (saved.json()["assist_model"], saved.json()["suggest"]) == ("fake-chat", True)
