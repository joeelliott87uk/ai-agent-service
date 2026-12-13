import base64
import io
import zipfile

import pytest
from fastapi.testclient import TestClient

from app.media import documents
from app.media.documents import read_document
from app.persistence.database import get_session
from app.persistence.models import Agent, Conversation, Message
from app.providers import registry
from app.providers.fake_provider import FakeProvider
from app.runtime.types import ModelInfo, ModelReply
from main import app


def packed(data):
    return base64.b64encode(data).decode()


def pdf(*pages):
    """A small real PDF with one line of text on each page."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []

    for line in pages:
        stream = f"BT /F1 12 Tf 72 720 Td ({line}) Tj ET"
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents {len(objects)} 0 R >>")
        kids.append(f"{len(objects)} 0 R")

    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, starts = b"%PDF-1.4\n", []

    for number, body in enumerate(objects, 1):
        starts.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode()

    table = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode() + b"".join(f"{start:010d} 00000 n \n".encode() for start in starts)

    return out + f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{table}\n%%EOF\n".encode()


def word(*paragraphs):
    space = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = "".join(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in paragraphs)
    out = io.BytesIO()

    with zipfile.ZipFile(out, "w") as file:
        file.writestr("word/document.xml", f'<?xml version="1.0"?><w:document xmlns:w="{space}"><w:body>{body}</w:body></w:document>')

    return out.getvalue()


def test_a_pdf_is_read_page_by_page():
    assert read_document("plan.pdf", packed(pdf("Opening hours are nine to five", "Closed on Sundays"))) == ("plan.pdf", "[Page 1]\nOpening hours are nine to five\n\n[Page 2]\nClosed on Sundays")


def test_a_word_file_and_a_text_file_are_read():
    assert read_document("notes.docx", packed(word("First point", "Second point"))) == ("notes.docx", "First point\nSecond point")
    assert read_document("data.csv", packed("name,age\nAda,36\n".encode())) == ("data.csv", "name,age\nAda,36")


def test_a_long_document_is_cut_and_says_so(monkeypatch):
    monkeypatch.setattr(documents, "MAX_TEXT_CHARS", 10)

    assert read_document("long.txt", packed(b"abcdefghijklmnop"))[1] == "abcdefghij\n\n[The document is longer than this. Only its first 10 characters are here.]"


@pytest.mark.parametrize("name, data, words", [
    ("photo.bin", bytes(range(256)), "photo.bin: That file is not something that can be read as text"),
    ("old.docx", b"not a zip", "old.docx: That Word file could not be opened"),
    ("broken.pdf", b"%PDF-1.4 nothing here", "broken.pdf: That PDF could not be opened"),
    ("empty.txt", b"   ", "empty.txt has no text in it that can be read"),
    ("scan.pdf", pdf(""), "scan.pdf has no text in it that can be read. A scanned document"),
])
def test_a_document_that_cannot_be_read_says_why(name, data, words):
    with pytest.raises(ValueError, match=words):
        read_document(name, packed(data))


def test_a_document_that_is_too_large_or_did_not_arrive_whole_is_refused(monkeypatch):
    monkeypatch.setattr(documents, "MAX_DOCUMENT_BYTES", 4)

    with pytest.raises(ValueError, match="big.txt is larger than 10 MB"):
        read_document("big.txt", packed(b"12345"))

    with pytest.raises(ValueError, match="x.txt did not arrive whole"):
        read_document("x.txt", "!!!")


@pytest.fixture
def chat(session, monkeypatch):
    model = FakeProvider([ModelReply(message="It opens at nine."), ModelReply(message="Sundays.")], models=[ModelInfo(id="fake-chat", provider="fake", kind="chat")])
    monkeypatch.setattr(registry, "PROVIDERS", {"fake": lambda model_id=None: model})
    registry.clear_cache()
    app.dependency_overrides[get_session] = lambda: session
    agent = Agent(name="Atlas", description="", gender="female", model_id="fake-chat", voice_id=None, headshot="", system_prompt="Be precise.")
    session.add(agent)
    session.commit()

    yield TestClient(app), agent, model

    app.dependency_overrides.clear()
    registry.clear_cache()


def test_an_attached_document_reaches_the_model_and_stays_in_the_chat(chat, session):
    client, agent, model = chat
    sent = {"message": "When does it open?", "agent_id": str(agent.id), "documents": [{"name": 'the "plan".pdf', "data": packed(pdf("Opening hours are nine to five"))}]}
    first = client.post("/chat", json=sent)
    block = '<attached name="the plan.pdf">\n[Page 1]\nOpening hours are nine to five\n</attached>'

    assert first.status_code == 200 and first.json()["response"] == "It opens at nine."
    assert model.calls[0][-1]["content"] == f"When does it open?\n\n{block}"
    assert session.query(Message).filter_by(role="user").one().content == f"When does it open?\n\n{block}"
    assert session.query(Conversation).one().title == "When does it open?"

    client.post("/chat", json={"message": "And when is it closed?", "agent_id": str(agent.id), "conversation_id": first.json()["conversation_id"]})

    assert block in model.calls[1][0]["content"]  # the document is still there for the next question


def test_a_document_alone_is_enough_to_send(chat):
    client, agent, model = chat

    assert client.post("/chat", json={"message": "", "agent_id": str(agent.id), "documents": [{"name": "a.txt", "data": packed(b"hello")}]}).status_code == 200
    assert model.calls[0][-1]["content"] == 'Please take a look at the attached document.\n\n<attached name="a.txt">\nhello\n</attached>'


def test_a_document_that_cannot_be_read_stops_the_message_with_the_reason(chat):
    client, agent, model = chat
    refused = client.post("/chat", json={"message": "Read this", "agent_id": str(agent.id), "documents": [{"name": "scan.pdf", "data": packed(pdf(""))}]})

    assert refused.status_code == 422 and refused.json()["detail"].startswith("scan.pdf has no text in it") and model.calls == []
    assert client.post("/chat", json={"message": "x", "agent_id": str(agent.id), "documents": [{"name": "a.txt", "data": "eA=="}] * 5}).status_code == 422
