"""The panel beside the chat: what the agent's browser last showed, and the documents and checklists the agent writes for
the user. More kinds of thing can be shown there later, such as pages from a connected notes app."""
import time
from collections import deque

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.media.headshots import save_chat_image
from app.persistence.models import Agent, PanelDoc, now
from app.runtime.types import Tool

MOST_VIEWS = 12
MOST_DOCS = 100
MAX_TITLE_CHARS = 200
MAX_CONTENT_CHARS = 100_000
MOST_ITEMS = 200
MOST_LISTED = 15
MAX_ITEM_CHARS = 500
PICTURE_NOTE = "The picture is attached"
WRITE_TOOL = "write_doc"
READ_TOOL = "read_doc"

# Said to every agent in every chat. Without it an agent asked for "a doc" writes a file into the project, where the user has to go and find it
STANDING = (
    "A panel beside this chat shows the user documents and checklists you write with write_doc. When the user asks for a doc, a plan, a roadmap, notes, a "
    "summary of where things stand, or a checklist to tick off, write it there with write_doc: a list of things to tick goes in checklist, so the user can "
    "tick the lines themselves. Do not write it as a file in the project, and do not paste it into your reply as tick boxes, which cannot be ticked. "
    "Write a file in the project only when the user asks for a file, names one, or the document belongs with the code, such as a README. "
    "The user can type into those documents too, and start their own. What they write there is theirs: read it with read_doc and work from it, never write over it unread."
)

# What each agent's browser has shown lately, newest last. Kept in memory: it is a window onto the work, not a record of it
VIEWS = {}


def saw(agent_id, event):
    """Keeps a look the agent took at a page, so the user can see what the agent saw."""
    text = (event.get("text") or "").split(PICTURE_NOTE)[0].strip()
    arguments = event.get("arguments") or {}
    views = VIEWS.setdefault(agent_id, deque(maxlen=MOST_VIEWS))
    views.append({
        "tool": event.get("name"), "path": str(arguments.get("path") or arguments.get("url") or ""), "text": text,
        "image": save_chat_image(event["image"]), "at": time.time(),
    })


def views(agent_id):
    return list(VIEWS.get(agent_id, ()))


def described(doc):
    return {
        "id": str(doc.id), "title": doc.title, "kind": doc.kind, "content": doc.content, "items": list(doc.items or []), "held": bool(doc.held), "yours": bool(doc.yours),
        "shared": bool(doc.shared), "updated_at": doc.updated_at.isoformat(),
    }


def lent(session, agent_id):
    """The documents other agents of the same owner hold that the user has opened to all of their agents, newest first."""
    owner = session.scalar(select(Agent.owner_id).where(Agent.id == agent_id))
    same_owner = Agent.owner_id.is_(None) if owner is None else Agent.owner_id == owner

    return session.scalars(
        select(PanelDoc).join(Agent, Agent.id == PanelDoc.agent_id)
        .where(PanelDoc.shared.is_(True), PanelDoc.agent_id != agent_id, same_owner).order_by(PanelDoc.updated_at.desc())
    ).all()


def within_reach(session, agent_id):
    """Every document an agent can read and carry on: its own, then the ones shared with it."""
    own = session.scalars(select(PanelDoc).where(PanelDoc.agent_id == agent_id).order_by(PanelDoc.updated_at.desc())).all()

    return [*own, *lent(session, agent_id)]


def find(session, agent_id, title):
    """The document an agent means by a title: its own of that name, or else one shared with it."""
    return next((doc for doc in within_reach(session, agent_id) if doc.title == title), None)


def docs(session, agent_id):
    """What the panel lists for an agent. A document shared from another agent says whose it is."""
    names = dict(session.execute(select(Agent.id, Agent.name)).all())

    return [
        {**described(doc), **({"from": names.get(doc.agent_id, "another agent")} if doc.agent_id != agent_id else {})}
        for doc in within_reach(session, agent_id)
    ]


def share(session, doc, shared):
    """The user opens a document to all of their agents, or closes it again. The tool's own records of a job stay with the agent whose job it was."""
    if doc.held:
        raise ValueError("This one is the tool's own record of one agent's job, so it stays with that agent.")

    doc.shared = bool(shared)
    session.commit()

    return doc


def clean_items(checklist):
    items = []

    for item in checklist or []:
        text = str((item or {}).get("text") or "").strip()

        if text:
            items.append({"text": text[:MAX_ITEM_CHARS], "done": bool((item or {}).get("done"))})

    return items[:MOST_ITEMS]


HELD = "is kept by the tool itself, as the record of a job's plan or of a helper's report, so it cannot be written over. Write your own notes under another title."


def keep_plan(engine, agent_id, plan):
    """Writes a job's plan where the user can see it, and marks it as the tool's own. Called when a workflow comes into
    force and each time a phase closes or is reopened, so what the user reads is always where the work has got to."""
    with Session(engine) as session:
        doc = write(session, agent_id, plan["title"], plan["content"], plan["items"], held=True)

        return described(doc)


def keep_findings(engine, agent_id, title, content, items):
    """Keeps what the design critic, the reviewer and the handover check found against a phase, as a list the tool
    rewrites each time the phase is judged. Nothing on it is ticked by hand: a finding goes when it is fixed."""
    with Session(engine) as session:
        return described(write(session, agent_id, title[:MAX_TITLE_CHARS], content, items or None, held=True))


def has_open(engine, agent_id, title):
    """Whether a kept list of findings still has anything on it."""
    with Session(engine) as session:
        doc = session.scalar(select(PanelDoc).where(PanelDoc.agent_id == agent_id, PanelDoc.title == title[:MAX_TITLE_CHARS], PanelDoc.held.is_(True)))

        return bool(doc is not None and doc.items)


def keep_report(engine, agent_id, line):
    """Keeps a helper's whole report where the user can read it, during the job and after it. It is the tool's own
    record of what the helper said, so like a plan it cannot be written over."""
    facts = [
        f"**Role:** {line['role']}", f"**Model:** {line['model']}{', reasoning ' + line['reasoning'] if line.get('reasoning') else ''}",
        f"**Ended:** {line['state']} after {line['steps']} steps, costing ${line['dollars']:.4f}",
        *([f"**Files:** {', '.join(line['files'])}"] if line.get("files") else []),
    ]
    content = "\n\n".join(["  \n".join(facts), f"### Task\n\n{line['task']}", f"### Report\n\n{line['report'] or '(it gave no report)'}"])

    with Session(engine) as session:
        return described(write(session, agent_id, f"Report: {line['name']}"[:MAX_TITLE_CHARS], content[:MAX_CONTENT_CHARS], held=True))


CHANGED = "has been changed by the user since you last read it. Read it with read_doc, keep what they wrote, and then write it again with your changes."


def edit(session, doc, title, content, checklist):
    """The user rewrites a document themselves: its title, its text, its lines. It is marked as theirs until the agent
    has read it, so the agent cannot write over what they typed without having seen it."""
    if doc.held:
        raise ValueError("This one is kept by the tool itself, as the record of a job, so it cannot be edited by hand.")

    title = " ".join((title or "").split())[:MAX_TITLE_CHARS]
    items = clean_items(checklist)
    content = (content or "").strip()

    if not title:
        raise ValueError("Give the document a title.")

    if len(content) > MAX_CONTENT_CHARS:
        raise ValueError(f"The document is too long: the limit is {MAX_CONTENT_CHARS} characters.")

    taken = session.scalar(select(PanelDoc).where(PanelDoc.agent_id == doc.agent_id, PanelDoc.title == title, PanelDoc.id != doc.id))

    if taken is not None:
        raise ValueError(f'There is already a document called "{title}".')

    doc.title, doc.kind, doc.content, doc.items, doc.updated_at, doc.yours = title, ("checklist" if items else "doc"), content, items, now(), True
    session.commit()

    return doc


def start(session, agent_id, title, content, checklist):
    """The user starts a document of their own, for the agent to read and work from."""
    title = " ".join((title or "").split())[:MAX_TITLE_CHARS]

    if session.scalar(select(PanelDoc).where(PanelDoc.agent_id == agent_id, PanelDoc.title == title)) is not None:
        raise ValueError(f'There is already a document called "{title}".')

    doc = write(session, agent_id, title, content or " ", checklist)
    doc.content, doc.yours = (content or "").strip(), True
    session.commit()

    return doc


def changed_note(session, agent_id):
    """A note to go with the user's message naming the documents they have changed since the agent last read them, or
    nothing. It belongs to that one message: once the agent has read a document it is up to date and need not read it again."""
    titles = sorted(doc.title for doc in within_reach(session, agent_id) if doc.yours)

    if not titles:
        return ""

    listed = ", ".join(f'"{title}"' for title in titles)

    return (
        f"\n\n[From the app, not typed by the user: since you last read them the user has edited these panel documents themselves: {listed}. "
        "Read each one once with read_doc before you answer anything it bears on. Having read it you have what it says: do not read it again in this turn.]"
    )


def added(session, agent_id, title, content, checklist):
    """Adds to the end of a document that is already there: more text, more lines, or both. It is how an agent keeps one
    document going as the work moves on, without writing the whole of it again each time. What is there is not touched,
    so it is safe over the user's own edits. A title that is not there yet starts the document."""
    wanted = " ".join((title or "").split())[:MAX_TITLE_CHARS]
    doc = find(session, agent_id, wanted)

    if doc is None:
        return write(session, agent_id, title, content, checklist, by_agent=True)

    if doc.held:
        raise ValueError(f'"{wanted}" {HELD}')

    more, lines = (content or "").strip(), clean_items(checklist)

    if not more and not lines:
        raise ValueError("Give the text or the lines to add.")

    text = f"{doc.content}\n\n{more}".strip() if more else doc.content

    if len(text) > MAX_CONTENT_CHARS:
        raise ValueError(f"The document would be too long: the limit is {MAX_CONTENT_CHARS} characters. Write it again with write_doc, shorter, keeping what still matters.")

    items = [*(doc.items or []), *lines][:MOST_ITEMS]
    doc.content, doc.items, doc.kind, doc.updated_at = text, items, ("checklist" if items else "doc"), now()
    session.commit()

    return doc


def listed_note(session, agent_id):
    """A line for the agent's instructions naming the documents it already has, so it carries on in one of them and does
    not start another for each thing it finds. The records the tool keeps itself are left out: they are not its to write."""
    names = dict(session.execute(select(Agent.id, Agent.name)).all())
    titles = [
        f'"{doc.title}"' if doc.agent_id == agent_id else f'"{doc.title}" (shared with you, started by {names.get(doc.agent_id, "another agent")})'
        for doc in within_reach(session, agent_id) if not doc.held
    ]

    if not titles:
        return ""

    shown = ", ".join(titles[:MOST_LISTED])
    more = f" and {len(titles) - MOST_LISTED} older ones" if len(titles) > MOST_LISTED else ""

    return (
        f"\n\nDocuments already in the panel, newest first: {shown}{more}. Keep one document for each subject and carry on in it: to record progress, a finding "
        "or a decision, add to the one it belongs in with write_doc and add set to true. Start a new document only for a new subject, or when the user asks for one. "
        "Never put a date, a number or the word update in a title to make it new."
    )


def write(session, agent_id, title, content="", checklist=None, held=False, by_agent=False):
    """Writes a document, or a checklist when lines are given. One with the same title is replaced, so an agent keeps a
    plan or a list up to date by writing it again. A job's plan is held by the tool: only keep_plan can write it."""
    title = " ".join((title or "").split())[:MAX_TITLE_CHARS]
    items = clean_items(checklist)
    content = (content or "").strip()

    if not title:
        raise ValueError("Give the document a title.")

    if not content and not items:
        raise ValueError("Give the document some content, or the checklist some lines.")

    if len(content) > MAX_CONTENT_CHARS:
        raise ValueError(f"The document is too long: the limit is {MAX_CONTENT_CHARS} characters.")

    doc = find(session, agent_id, title) if by_agent else session.scalar(select(PanelDoc).where(PanelDoc.agent_id == agent_id, PanelDoc.title == title))

    if doc is not None and doc.held and not held:
        raise ValueError(f'"{title}" {HELD}')

    if doc is not None and doc.yours and by_agent:
        raise ValueError(f'"{title}" {CHANGED}')

    if doc is None:
        if len(docs(session, agent_id)) >= MOST_DOCS:
            raise ValueError(f"There are already {MOST_DOCS} documents. Write over one of them, by its title.")

        doc = PanelDoc(agent_id=agent_id, title=title)
        session.add(doc)

    doc.kind, doc.content, doc.items, doc.updated_at, doc.held = ("checklist" if items else "doc"), content, items, now(), bool(held)
    session.commit()

    return doc


def tick(session, doc, index, done):
    """The user ticks or unticks one line of a checklist."""
    if doc.held:
        raise ValueError("This is a job's plan. Its lines are ticked by the work itself, when each phase's checks pass.")

    items = [dict(item) for item in doc.items or []]

    if not 0 <= index < len(items):
        raise ValueError("That line is not on the checklist.")

    items[index]["done"] = bool(done)
    doc.items, doc.updated_at, doc.yours = items, now(), True
    session.commit()

    return doc


def as_text(doc):
    if doc.kind == "checklist":
        lines = "\n".join(f"[{'x' if item['done'] else ' '}] {item['text']}" for item in doc.items)

        return f"{doc.title} (a checklist)\n{lines}{chr(10) + chr(10) + doc.content if doc.content else ''}"

    return f"{doc.title}\n\n{doc.content}"


def tools(engine, agent_id):
    """The two tools an agent has for the panel: write a document or checklist the user can see, and read one back."""

    reads = {}  # when each document was last changed at the time this run read it, so a second read of the same thing is answered in a line

    def write_doc(title, content, checklist, add=False):
        with Session(engine) as session:
            doc = added(session, agent_id, title, content, checklist) if add else write(session, agent_id, title, content, checklist, by_agent=True)

            return f"\"{doc.title}\" is in the panel beside the chat as a {'checklist of ' + str(len(doc.items)) + ' lines' if doc.kind == 'checklist' else 'document'}, where the user can read it."

    def read_doc(title):
        with Session(engine) as session:
            wanted = " ".join((title or "").split())
            found = sorted(within_reach(session, agent_id), key=lambda doc: doc.title)

            if not wanted:
                return "Documents in the panel: " + (", ".join(f"{doc.title} ({doc.kind})" for doc in found) if found else "none yet.")

            doc = next((doc for doc in found if doc.title.lower() == wanted.lower()), None)

            if doc is None:
                raise ValueError(f"There is no document called {wanted}. In the panel now: {', '.join(doc.title for doc in found) or 'nothing'}.")

            text = as_text(doc)
            seen = reads.get(doc.id)
            reads[doc.id] = doc.updated_at

            if seen == doc.updated_at:  # nothing has changed, so the copy it already has is the document
                return f'"{doc.title}" has not changed since you read it a moment ago in this turn. Use what you already have: do not read it again.'

            if doc.yours:  # it has now seen what the user wrote, so it may build on it
                doc.yours = False
                session.commit()

            return text

    return [
        Tool(
            name=WRITE_TOOL,
            description=(
                "Write a document or a checklist for the user, shown in the panel beside the chat, where it stays for every chat with you. Keep one document for each "
                "subject and work from it: as the work goes on, add to it with add set to true, which costs only what you add. Do not start a new document for each update. Use it for anything the user "
                "will want to keep open and come back to: a plan, a spec, notes, a set of instructions, a list of what is done and what is left. "
                "For a document give its content as markdown and an empty checklist. For a checklist give its lines, each with whether it is done, and a short "
                "note as content or none. Writing with a title that is already there replaces that one, which is how you keep a plan or a checklist up to date as "
                "the work goes on. The user can edit any of these and tick lines themselves, and you are refused if you write over one they have changed and you have not read: "
                "read it back with read_doc first, and keep what they wrote."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "A short title. The same title again replaces what was there."},
                    "content": {"type": "string", "description": "The document, as markdown. For a checklist, a short note or empty."},
                    "checklist": {
                        "type": "array",
                        "description": "The lines of a checklist, in order. Empty for a document.",
                        "items": {
                            "type": "object",
                            "properties": {"text": {"type": "string", "description": "What the line says."}, "done": {"type": "boolean", "description": "Whether it is done."}},
                            "required": ["text", "done"],
                            "additionalProperties": False,
                        },
                    },
                    "add": {"type": "boolean", "description": "True to add this content and these lines to the end of the document that has this title, leaving what is there as it is. False to write the whole document, replacing what was there."},
                },
                "required": ["title", "content", "checklist", "add"],
                "additionalProperties": False,
            },
            function=write_doc,
        ),
        Tool(
            name=READ_TOOL,
            description="Read back a document or checklist from the panel beside the chat, as it is now, including lines the user has ticked. An empty title lists what is there.",
            parameters={
                "type": "object",
                "properties": {"title": {"type": "string", "description": "The title of the document, or empty to list them all."}},
                "required": ["title"],
                "additionalProperties": False,
            },
            function=read_doc,
        ),
    ]
