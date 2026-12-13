"""Documents a user attaches to a message. Each is turned into plain text here, so any model on any provider can read it."""
import base64
import io
import re
import zipfile
from xml.etree import ElementTree

MAX_DOCUMENTS = 4
MAX_DOCUMENT_BYTES = 10_000_000
MAX_DOCUMENT_CHARS = MAX_DOCUMENT_BYTES * 4 // 3 + 4  # the same file as base64
MAX_TEXT_CHARS = 200_000  # how much of one document is passed on. A longer one is cut, and the model is told
WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
CUT = "\n\n[The document is longer than this. Only its first {kept:,} characters are here.]"


def plain_name(name):
    return re.sub(r'[<>"\r\n]', "", name).strip()[:200] or "document"


def from_pdf(data):
    try:
        from pypdf import PdfReader
    except ImportError:
        raise ValueError("Reading a PDF needs the pypdf package. Run pip install -r requirements.txt for the backend and start it again.")

    try:
        pages = [page.extract_text() or "" for page in PdfReader(io.BytesIO(data)).pages]
    except Exception:
        raise ValueError("That PDF could not be opened. It may be damaged or locked with a password.")

    return "\n\n".join(f"[Page {number}]\n{text.strip()}" for number, text in enumerate(pages, 1) if text.strip())


def from_word(data):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as packed:
            body = ElementTree.fromstring(packed.read("word/document.xml"))
    except Exception:
        raise ValueError("That Word file could not be opened. Only .docx files can be read, not the older .doc.")

    return "\n".join("".join(node.text or "" for node in paragraph.iter(f"{WORD}t")) for paragraph in body.iter(f"{WORD}p")).strip()


def from_text(data):
    try:
        return data.decode("utf-8-sig").strip()
    except UnicodeDecodeError:
        raise ValueError("That file is not something that can be read as text. Images, PDF, Word (.docx) and text files can be attached.")


def read_document(name, encoded):
    """The text of one attached document, given its name and its bytes as base64. Says plainly why when it cannot be read."""
    name = plain_name(name)

    try:
        data = base64.b64decode(encoded, validate=True)
    except ValueError:
        raise ValueError(f"{name} did not arrive whole. Attach it again.")

    if len(data) > MAX_DOCUMENT_BYTES:
        raise ValueError(f"{name} is larger than 10 MB.")

    kind = name.lower().rsplit(".", 1)[-1] if "." in name else ""

    try:
        text = from_pdf(data) if kind == "pdf" or data[:5] == b"%PDF-" else from_word(data) if kind == "docx" else from_text(data)
    except ValueError as error:
        raise ValueError(f"{name}: {error}")

    if not text:
        raise ValueError(f"{name} has no text in it that can be read. A scanned document is pictures of pages: attach those as images instead.")

    if len(text) > MAX_TEXT_CHARS:
        text = text[:MAX_TEXT_CHARS] + CUT.format(kept=MAX_TEXT_CHARS)

    return name, text


def attached(name, text):
    """A document as it is placed in the user's message, for the model to read and the page to show as a file."""
    return f'<attached name="{name}">\n{text}\n</attached>'
