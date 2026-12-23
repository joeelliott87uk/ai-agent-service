"""The gates a phase must pass before it closes, beyond its own commands. A design critic looks at each page beside the
job's references and reads its copy against the ten complaints people make about AI-built sites. An independent
reviewer answers set questions on security. A handover check starts the finished product from a clean folder. Each
can keep a phase open, and what each found is kept where the user can read it. No gate here knows which model runs."""
import asyncio
import base64
import fnmatch
import logging
import re
import shutil
import uuid
from html import unescape
from pathlib import Path

from app.runtime import abilities, copies, pricing, vault
from app.runtime.capabilities import VISION
from app.runtime.pricing import Budget

LOG = logging.getLogger("uvicorn.error")

# The ten complaints in the market research, each as the question a critic answers about a page
COMPLAINTS = (
    (1, "It looks like every other AI-built site", "Could this page belong to any company? Does its layout, type and feel follow the references and the design basis, or the default look a model reaches for?"),
    (2, "The purple gradient", "Is there a purple-to-blue or indigo gradient, or gradient-filled text, that the references do not have?"),
    (3, "One font for everything", "Is one default face (Inter, Arial, the system font) used for headings and body alike, with no deliberate pairing or scale?"),
    (4, "Three feature boxes with icons", "Is there a row of three rounded, shadowed cards, each an icon over a title, standing in for real content?"),
    (5, "Emoji and sparkles as decoration", "Are emoji, sparkles, rockets or lightning bolts used in place of real icons or pictures?"),
    (6, "Generic copy with no voice", "Could the text describe any business? Does it name what this one does, for whom, in a voice of its own, without stock phrases?"),
    (7, "Made-up or wrong facts", "Does the copy state facts, figures, names, awards or testimonials that the user did not give and that are not marked as placeholders?"),
    (8, "Weak SEO underneath", "Does each page have its own title and description, one main heading, and text alternatives on its pictures?"),
    (9, "Accessibility that only looks fine", "Is the order of elements sensible, is focus visible, do controls have labels, is the contrast readable?"),
    (10, "Things that do not quite work", "Is anything visibly broken, cut off, overlapping, unloaded, or a control that plainly leads nowhere?"),
)

PAGE_TYPES = {".html", ".htm", ".css", ".scss", ".jsx", ".tsx", ".vue", ".svelte", ".astro"}
PICTURE_TYPES = {".png", ".jpg", ".jpeg", ".webp"}
MOST_FILES = 60
MOST_CHARS = 200_000
MOST_PAGES = 4
MOST_REFERENCES = 3
COPY_CHARS = 6000
HANDOVER_SECONDS = 600

STOCK_PHRASES = (
    "elevate your", "seamless", "unlock the power", "unlock your", "in today's fast-paced", "cutting-edge", "to the next level", "revolutionize", "revolutionise",
    "game-changer", "game changer", "look no further", "lorem ipsum", "supercharge", "unleash", "transform your", "one-stop shop", "state-of-the-art", "world-class",
)
PURPLE = re.compile(r"(purple|violet|indigo|#(?:6366f1|8b5cf6|a855f7|7c3aed|9333ea|6d28d9|818cf8|a78bfa|c084fc))", re.IGNORECASE)
GRADIENT = re.compile(r"(linear-gradient\([^;{}]*\)|\bbg-gradient-to-\w+[^\"'`]*)", re.IGNORECASE)
GRADIENT_TEXT = re.compile(r"background-clip\s*:\s*text|\bbg-clip-text\b", re.IGNORECASE)
EMOJI = re.compile("[\U0001F300-\U0001FAFF✨⚡⭐✅❌]")
FONT = re.compile(r"font-family\s*:\s*([^;}{]+)", re.IGNORECASE)
TAG = re.compile(r"<(script|style)\b.*?</\1>|<[^>]+>", re.IGNORECASE | re.DOTALL)
IMG = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
INPUT = re.compile(r"<(input|select|textarea)\b[^>]*>", re.IGNORECASE)
SECRETS = (
    ("an API key", re.compile(r"\b(sk|pk|rk)[-_](live|test|proj|ant)?[-_]?[A-Za-z0-9]{20,}")),
    ("an AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("a private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("a GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b")),
    ("a password written into the code", re.compile(r"""(?i)\b(password|passwd|secret|api_key|apikey|token)\b\s*[:=]\s*["'][^"'\s]{8,}["']""")),
)
HARMLESS = re.compile(r"(?i)(example|changeme|change-me|your[-_ ]|placeholder|xxxx|dummy|test|demo|<[^>]+>|\$\{|process\.env|os\.environ)")

QUESTIONS = (
    ("LOGIN", "Signing in: are passwords hashed with a slow hash, are sessions or tokens made and checked properly, do they expire, and is every page or route that needs a signed-in user refused without one?"),
    ("ACCESS", "Who can see whose data: can one user read or change another user's records by changing an id, a URL or a request body? Is ownership checked on the server for every read and write?"),
    ("INPUT", "Input checks: is everything from a user validated on the server? Is there SQL built from strings, HTML written unescaped, a file path or a URL taken from input, or an upload with no limit on type and size?"),
    ("SECRETS", "Secrets: is any key, password or token in the code, the client bundle, a committed settings file or a log? Are they read from the environment, with an example file that holds no real value?"),
    ("DEPENDENCIES", "Dependencies: are versions pinned or locked, is any package abandoned, known to be vulnerable or unnecessary for what it does, and is anything loaded from a CDN or a URL without a fixed version?"),
)
ANSWER = re.compile(r"^\W*(\d+|[A-Z]+)\W*[:.\-]\W*(OK|FINDING|NOTED)\b[\s:*.\-]*(.*)$", re.IGNORECASE)
VERDICT = re.compile(r"VERDICT:\s*(PASS|FAIL)", re.IGNORECASE)

HEAVY = {"node_modules", ".venv", "venv", "dist", "build", ".next", "__pycache__", ".pytest_cache", ".cache", "coverage", ".turbo", ".parcel-cache"}  # made by a build or an install, never handed over
JUNK = ("*.log", "*.tmp", "*.bak", "*.orig", "*.rej", "*.swp", "*-version", ".DS_Store", "Thumbs.db", "npm-debug.log*", "*.pyc", "screenshot*.png", "nohup.out", "*.sqlite-journal")
README = re.compile(r"^readme(\.(md|txt|rst))?$", re.IGNORECASE)
EXAMPLE_SETTINGS = re.compile(r"(^\.env\.(example|sample|template)$|^env\.(example|sample)$|\.(example|sample)\.(json|ya?ml|toml|ini|env|py|js|ts)$|^(config|settings)\.example)", re.IGNORECASE)
DEMO_DATA = re.compile(r"(seed|demo|fixture|sample[-_ ]?data)", re.IGNORECASE)

WAIVE = "close_with_findings"  # the card that asks the user whether a phase may close with findings still open

CRITIC = (
    "You are a design critic. You were not part of the work and owe it nothing. You are shown the references a job set out to follow, then the pages it "
    "built, and the words on those pages. Judge the pages as a paying client would, against the references and against the ten complaints below. Be strict and "
    "specific: name the page and the thing, and say what would fix it. Do not praise. A page that merely works is not a pass if it looks like a template.\n\n"
    "Answer every complaint on its own line, in order, in exactly one of these forms:\n"
    "3: OK\n3: FINDING: which page: what is wrong and what would fix it\n"
    "Then end with exactly one line: VERDICT: PASS or VERDICT: FAIL. Any finding means FAIL."
)
REVIEWER = (
    "You are an independent code and security reviewer. You did not write this code and you change no file. Read the project with the tools you have, "
    "starting from the files you are told changed, and answer each of the five questions below from what the code actually does, not from what its comments "
    "or README claim. Where a question does not apply (for example the project has no sign-in), say OK and why in a few words.\n\n"
    "You are reviewing one phase of work, not auditing the whole project. A FINDING is a problem in code this phase wrote or changed, or one this phase made "
    "reachable or worse. A problem that was already there before the phase, in code the phase did not touch, is NOTED: it is recorded for the user and does "
    "not hold the phase up. When you cannot tell which it is, it is NOTED. Do not go looking for more each time you are asked: check what changed.\n\n"
    "Answer every question on its own line, in exactly one of these forms:\n"
    "LOGIN: OK: why\nLOGIN: FINDING: path/to/file: what is wrong and what would fix it\nLOGIN: NOTED: path/to/file: what was already wrong, outside this phase\n"
    "A question with several problems gets several lines. Then end with exactly one line: VERDICT: PASS or VERDICT: FAIL. Any FINDING means FAIL. NOTED alone is a PASS."
)


def words_of(markup):
    """The words a visitor reads on a page, without its tags, scripts and styles."""
    return re.sub(r"\s+", " ", unescape(TAG.sub(" ", markup))).strip()


def marks(files):
    """The giveaways that can be found by reading the pages' own source, with no model: each a line saying where and what.
    files maps a path to its text."""
    found = []
    families = set()

    for path, text in files.items():
        kind = Path(path).suffix.lower()

        for gradient in GRADIENT.findall(text):
            if PURPLE.search(gradient):
                found.append(f"2: {path}: a purple or indigo gradient ({gradient.strip()[:60]}). Take the colours from the references instead.")
                break

        if GRADIENT_TEXT.search(text):
            found.append(f"2: {path}: gradient-filled text. Set the heading in one colour from the design basis.")

        families.update(re.sub(r"[\"']", "", family.split(",")[0]).strip().lower() for family in FONT.findall(text) if "inherit" not in family and "var(" not in family)
        visible = words_of(text) if kind in (".html", ".htm") else text

        if kind in (".html", ".htm", ".jsx", ".tsx", ".vue", ".svelte", ".astro"):
            used = sorted(set(EMOJI.findall(visible)))

            if used:
                found.append(f"5: {path}: emoji used as decoration ({' '.join(used[:6])}). Use real icons or pictures, or nothing.")

            stock = [phrase for phrase in STOCK_PHRASES if phrase in visible.lower()]

            if stock:
                found.append(f"6: {path}: stock phrases any business could use ({', '.join(stock[:5])}). Say what this business does, for whom, in its own voice.")

        if kind in (".html", ".htm") and "<html" in text.lower():
            lower = text.lower()

            if not re.search(r"<title>\s*\S", lower):
                found.append(f"8: {path}: no page title.")

            if 'name="description"' not in lower and "name='description'" not in lower:
                found.append(f"8: {path}: no meta description.")

            if len(re.findall(r"<h1\b", lower)) != 1:
                found.append(f"8: {path}: {len(re.findall(r'<h1', lower))} main headings (h1). A page has exactly one.")

            if not re.search(r"<html\b[^>]*\blang=", lower):
                found.append(f"9: {path}: the page does not say what language it is in (html lang).")

        if kind in (".html", ".htm", ".jsx", ".tsx", ".vue", ".svelte", ".astro"):
            bare = [tag for tag in IMG.findall(text) if not re.search(r"\balt\s*=", tag, re.IGNORECASE)]

            if bare:
                found.append(f"9: {path}: {len(bare)} picture{'s' if len(bare) != 1 else ''} with no text alternative (alt).")

            fields = [tag for tag in INPUT.findall(text) if not re.search(r"type\s*=\s*[\"']?(hidden|submit|button)", tag, re.IGNORECASE)]
            labelled = len(re.findall(r"<label\b|aria-label\s*=|aria-labelledby\s*=", text, re.IGNORECASE))

            if fields and labelled < len(fields):
                found.append(f"9: {path}: {len(fields)} form fields but only {labelled} labels. Every field needs a label a screen reader can read.")

        if re.search(r"outline\s*:\s*(none|0)\b", text, re.IGNORECASE) and not re.search(r":focus(-visible)?\b[^{]*\{[^}]*(outline|box-shadow|border)", text, re.IGNORECASE):
            found.append(f"9: {path}: the focus outline is removed and nothing replaces it, so a keyboard user cannot see where they are.")

    families.discard("")

    if len(families) == 1 and any(Path(path).suffix.lower() in (".css", ".scss", ".html", ".htm") for path in files):
        found.append(f"3: one font for everything ({next(iter(families))}). Pair a heading face with a body face, as the design basis says.")

    return found


def secrets_in(files, known=None):
    """Keys and passwords written into files, found by reading them. known maps a saved secret's name to its value."""
    found = []

    for path, text in files.items():
        for name, value in (known or {}).items():
            if value and len(value) >= 6 and value in text:
                found.append(f"SECRETS: {path}: the value of your saved secret {name} is written in this file. Read it from the environment instead.")

        if Path(path).name == ".env":
            found.append(f"SECRETS: {path}: a real settings file is in the project. Keep it out of what is handed over and ship an example file with no real values.")
            continue

        for what, pattern in SECRETS:
            hit = next((match.group(0) for match in pattern.finditer(text) if not HARMLESS.search(match.group(0))), None)

            if hit:
                found.append(f"SECRETS: {path}: {what} is written in this file ({hit[:12]}…). Read it from the environment instead.")

    return found


def noted(text, keys):
    """What a reviewer recorded as already wrong before the phase: worth the user knowing, and no reason to hold the phase up."""
    keys = [str(key).upper() for key in keys]
    found = []

    for line in (text or "").splitlines():
        match = ANSWER.match(line.strip())

        if match and match.group(1).upper() in keys and match.group(2).upper() == "NOTED":
            found.append(f"{match.group(1).upper()}: {match.group(3).strip() or 'no detail given'}")

    return found


def answers(text, keys):
    """What a critic or reviewer said, read from its lines: (the findings, the keys it never answered, whether it gave a verdict)."""
    findings, answered = [], set()
    keys = [str(key).upper() for key in keys]

    for line in (text or "").splitlines():
        match = ANSWER.match(line.strip())

        if not match or match.group(1).upper() not in keys:
            continue

        answered.add(match.group(1).upper())

        if match.group(2).upper() == "FINDING":
            findings.append(f"{match.group(1).upper()}: {match.group(3).strip() or 'no detail given'}")

    return findings, [key for key in keys if key not in answered], bool(VERDICT.search(text or ""))


def ignored(workspace):
    """The names and patterns the project's own .gitignore keeps out, read simply: enough to tell whether a built folder is meant to be left behind."""
    try:
        lines = (Path(workspace) / ".gitignore").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []

    return [line.strip().strip("/") for line in lines if line.strip() and not line.strip().startswith(("#", "!"))]


def is_ignored(relative, patterns):
    parts = Path(relative).parts

    return any(fnmatch.fnmatch(relative, pattern) or fnmatch.fnmatch(relative, f"{pattern}/*") or any(fnmatch.fnmatch(part, pattern) for part in parts) for pattern in patterns)


def handover_problems(workspace):
    """What stands between a project folder and handing it to someone else, found by looking at the folder: what is
    missing that they need, and what the build left behind that they do not."""
    workspace = Path(workspace)
    patterns = ignored(workspace)
    found, names, top = [], [], []

    for path in sorted(workspace.rglob("*")):
        relative = path.relative_to(workspace)

        if ".git" in relative.parts:
            continue

        inside_heavy = next((index for index, part in enumerate(relative.parts) if part in HEAVY), None)

        if inside_heavy is not None:
            if inside_heavy == len(relative.parts) - 1 and path.is_dir() and not is_ignored(relative.as_posix(), patterns):
                found.append(f"{relative.as_posix()}/ was left behind by the build and nothing keeps it out. Remove it, or name it in .gitignore so it is never handed over.")

            continue

        if path.is_file():
            names.append(relative.as_posix())

            if len(relative.parts) == 1:
                top.append(relative.name)

            if any(fnmatch.fnmatch(relative.name, pattern) for pattern in JUNK) and not is_ignored(relative.as_posix(), patterns):
                found.append(f"{relative.as_posix()} was left behind by the build. Remove it.")

            if relative.name == ".env" and not is_ignored(relative.as_posix(), patterns):
                found.append(f"{relative.as_posix()} holds real settings and nothing keeps it out of what is handed over. Name it in .gitignore.")

    if not any(README.match(name) for name in top):
        found.append("There is no README at the top of the project. Write one: what it is, the one command that starts it, the settings it needs, and how to sign in to the demo.")

    if not any(EXAMPLE_SETTINGS.search(Path(name).name) for name in names):
        found.append("There is no example settings file (for example .env.example) listing every setting the product reads, with safe example values.")

    if not any(DEMO_DATA.search(name) for name in names):
        found.append("There is no demo data: a seed script or fixture file that fills a new copy with something to look at, so it does not open empty.")

    return found


class Gates:
    """One job's quality gates. It is told what the agent looks at as it works, so the critic can be shown the same
    pages and the references they were built from, and it keeps what was found against each phase until it is fixed."""

    def __init__(
        self, run_agent, get_provider, model_id, settings, workspace, budget, snapshots=None, progress=None, stop=None, lead="", goal="",
        keep=None, start=None, stop_server=None, copies_folder=None,
    ):
        self.run_agent = run_agent
        self.get_provider = get_provider
        self.model_id = model_id
        self.settings = settings
        self.workspace = Path(workspace) if workspace else None
        self.budget = budget
        self.snapshots = snapshots
        self.progress = progress
        self.stop = stop
        self.lead = lead
        self.goal = goal  # what the user asked for, which is the only source of facts the copy may state
        self.keep = keep  # (title, content, items) -> kept where the user can read it
        self.start = start  # starts a server in a folder: dev_server.start
        self.stop_server = stop_server
        self.copies_folder = Path(copies_folder) if copies_folder else None
        self.shots = {}  # the public pages the agent has looked at, by address: the references, when the plan names them
        self.pages = {}  # its own pages it has looked at in the phase in hand, newest last
        self.since = None  # the workspace as it was when the phase in hand began
        self.open = {}  # what is still open against each phase, by phase name
        self.rounds = {}  # how many times each phase has been held up, by phase name
        self.approve = None  # asks the user, who alone may close a phase with a finding still open
        self.had_open = None  # says whether a phase already had findings kept against it, so a job carried on does not start the count again
        self.aside = {}  # what a reviewer noted as already wrong before each phase, by phase name: recorded, never blocking

    def saw(self, event):
        """Told of every look the agent takes. A public page may be a reference. One of its own is a page to judge."""
        if event.get("kind") != "look" or not event.get("image"):
            return

        arguments = event.get("arguments") or {}

        if event.get("name") == "screenshot":
            self.shots[str(arguments.get("url") or "").strip()] = event["image"]
        elif event.get("name") in ("screenshot_app", "use_app"):
            key = f"{arguments.get('server') or 'web'}{arguments.get('path') or '/'} at {arguments.get('width') or 'desktop'} width"
            self.pages.pop(key, None)
            self.pages[key] = event["image"]

    def phase_began(self):
        self.pages.clear()
        self.since = self.snapshots.tree() if self.snapshots is not None else None

    def say(self, text):
        if self.progress is not None:
            self.progress({"kind": "say", "text": text})

    def charge(self, model_id, usage):
        if self.budget is not None and usage:
            prices = pricing.price_for(model_id)
            self.budget.add_extra("review", pricing.cost_of(prices or pricing.fallback_price(), usage), prices is None)

    def model(self):
        """The model that judges. The owner's checker model when one is set, so a strong model can judge a cheap builder."""
        return (self.settings.get("checker_model") or "").strip() or self.model_id

    def changed(self, types=None, everything=False):
        """The text of the files the phase in hand changed, by path. Without snapshots, every such file in the project."""
        if self.workspace is None:
            return {}

        if self.snapshots is not None and not everything:
            paths = self.snapshots.changed_files(self.since, MOST_FILES * 4)
        else:
            paths = [path.relative_to(self.workspace).as_posix() for path in self.workspace.rglob("*") if path.is_file() and not copies.LEFT_OUT.intersection(path.relative_to(self.workspace).parts)]

        files = {}

        for path in paths:
            if types is not None and Path(path).suffix.lower() not in types:
                continue

            try:
                files[path] = (self.workspace / path).read_text(encoding="utf-8")[:MOST_CHARS]
            except (OSError, UnicodeDecodeError):
                continue

            if len(files) >= MOST_FILES:
                break

        return files

    def references(self, design):
        """The job's references as pictures: files of the user's or the agent's in the project, and public pages it looked at."""
        found = []

        for reference in (design or {}).get("references") or []:
            if reference in self.shots:
                found.append((reference, self.shots[reference]))
                continue

            file = (self.workspace / reference) if self.workspace is not None and "://" not in reference else None

            try:
                if file is not None and file.resolve().is_relative_to(self.workspace.resolve()) and file.suffix.lower() in PICTURE_TYPES and file.is_file():
                    found.append((reference, base64.b64encode(file.read_bytes()).decode()))
            except OSError:
                continue

        return found[:MOST_REFERENCES]

    async def judge(self, phase, plan):
        """Called when a phase is about to close. Returns None to let it close, or what must be fixed first."""
        if not (phase.get("look") or phase.get("review") or phase.get("handover_command")):
            return None

        open_now = []

        if phase.get("look"):
            open_now += [f"Design {finding}" for finding in await self.design(phase, plan)]

        if phase.get("review") and not open_now:  # one thing at a time: a page that fails the critic is going to change anyway
            open_now += [f"Review {finding}" for finding in await self.review(phase)]

        if phase.get("handover_command") and not open_now:
            open_now += [f"Handover: {finding}" for finding in await self.handover(phase)]

        # A phase that has already been held up once is the user's call from here on. They are shown what is still
        # open and may close the phase with it: the findings are then kept as notes for a job of their own, not lost
        held_before = self.rounds.get(phase["name"], 0) + (1 if self.had_open is not None and not self.rounds.get(phase["name"]) and self.had_open(f"Findings: {phase['name']}") else 0)

        if open_now and held_before >= 1 and self.approve is not None:
            if await self.approve(WAIVE, {"phase": phase["name"], "still_open": open_now}):
                earlier = self.aside.setdefault(phase["name"], [])
                earlier += [f"Left open by the user: {finding}" for finding in open_now if f"Left open by the user: {finding}" not in earlier]
                open_now = []

        self.rounds[phase["name"]] = self.rounds.get(phase["name"], 0) + (1 if open_now else 0)
        self.open[phase["name"]] = open_now
        self.kept(phase, open_now, self.aside.get(phase["name"], []))

        if not open_now:
            return None

        listed = "\n".join(f"- {finding}" for finding in open_now)

        return (
            f"Phase \"{phase['name']}\" is not complete: it has {len(open_now)} open finding{'s' if len(open_now) != 1 else ''}. Fix each one, look at the pages again "
            f"where they changed, and call complete_phase again. They are judged afresh each time.\n{listed}"
        )

    def kept(self, phase, findings, aside=()):
        if self.keep is None:
            return

        try:
            content = "Open findings. The phase closes when there are none." if findings else "No open findings. The phase passed its design, review and handover checks."

            if aside:  # already wrong before this phase, so not held against it, and not to be lost either
                content += "\n\n### Noted, outside this phase\n\nAlready there before this phase, in code it did not touch. Not holding it up. Worth a job of their own.\n\n" + "\n".join(f"- {item}" for item in aside)
            self.keep(f"Findings: {phase['name']}", content, [{"text": finding, "done": False} for finding in findings])
        except Exception:
            LOG.exception("Could not keep a phase's findings")

    async def design(self, phase, plan):
        """The design critic. First what the pages' own source gives away, which costs nothing. Then, when that is clean,
        a model that can see is shown the references and the pages and answers the ten complaints."""
        files = self.changed(PAGE_TYPES) or self.changed(PAGE_TYPES, everything=True)
        found = marks(files)

        if found:
            return found

        pages = list(self.pages.items())[-MOST_PAGES:]

        if not pages:
            return []  # the phase's own rule already refuses to close without a look

        design = getattr(plan, "design", None) or {}
        references = self.references(design)
        model_id = self.model()

        try:
            eyes = await self.get_provider(model_id)

            if not abilities.has(eyes, VISION):
                lent = await abilities.lender(VISION, "complete")

                if lent is None:
                    self.say("No model on the account can see pictures, so the design critic could not judge the pages.")

                    return []

                model_id, eyes = lent

            copy = "\n\n".join(f"[{path}]\n{words_of(text)[:COPY_CHARS // max(len(files), 1)]}" for path, text in files.items() if Path(path).suffix.lower() in (".html", ".htm", ".jsx", ".tsx", ".vue", ".svelte", ".astro"))[:COPY_CHARS]
            order = [f"Picture {number}: REFERENCE, {name}" for number, (name, _) in enumerate(references, 1)]
            order += [f"Picture {number}: PAGE BUILT, {name}" for number, (name, _) in enumerate(pages, len(references) + 1)]
            asked = "\n".join(f"{number}. {title}. {question}" for number, title, question in COMPLAINTS)
            facts = "\n".join(f"- {item}" for item in getattr(plan, "assumptions", None) or []) or "- none stated"
            message = (
                f"What the user asked for:\n{self.goal or '(not recorded)'}\n\nWhat was agreed with the user, which is all the copy may state as fact:\n{facts}\n\n"
                f"Design basis the job chose: {design.get('basis') or '(none named)'}\n\n"
                + ("" if references else "No reference pictures are available, so judge the pages on their own against the design basis.\n\n")
                + "\n".join(order) + f"\n\nThe words on the pages:\n{copy or '(none found)'}\n\nThe ten complaints:\n{asked}"
            )
            self.say(f"The design critic is looking at {len(pages)} page{'s' if len(pages) != 1 else ''} beside {len(references)} reference{'s' if len(references) != 1 else ''}")
            reply = await eyes.complete([{"role": "user", "content": message, "images": [picture for _, picture in references + pages]}], [], system=CRITIC)
            self.charge(model_id, reply.usage)
        except Exception as error:
            LOG.exception("The design critic could not run")
            self.say(f"The design critic could not run ({error}), so the pages were not judged.")

            return []

        findings, _, gave_verdict = answers(reply.message, [number for number, _, _ in COMPLAINTS])

        if not gave_verdict and not findings:
            self.say("The design critic gave no verdict, so the pages were not judged.")

        return findings

    async def review(self, phase):
        """The security review. Secrets written into files are found by reading them. Then an independent reviewer, with
        tools that only read, answers the five set questions. A question it leaves unanswered counts as open."""
        files = self.changed()
        found = secrets_in(files, vault.current.get())

        if found:
            return found

        model_id = self.model()
        child = Budget(model_id, float(self.settings.get("helper_budget_dollars") or 0) or None)
        token = pricing.current_budget.set(child)
        before = [finding for finding in self.open.get(phase["name"], []) if finding.startswith("Review ")]
        asked = "\n".join(f"{key}: {question}" for key, question in QUESTIONS)
        message = (
            f"The phase under review is \"{phase['name']}\": {phase['instructions']}\n\n"
            f"Files changed in it:\n{chr(10).join(f'- {path}' for path in list(files)[:MOST_FILES]) or '- (the whole project: read it)'}\n\n"
            + (f"Last time these were open. Check each is really fixed:\n{chr(10).join(f'- {finding}' for finding in before)}\n\n" if before else "")
            + f"The five questions:\n{asked}"
        )

        def told(event):
            if self.progress is not None:
                self.progress({**event, "worker": event.get("worker") or "The reviewer"})

        try:
            self.say("An independent reviewer is reading the code")
            provider = await self.get_provider(model_id)
            result = await self.run_agent(
                message, provider=provider, system=REVIEWER, allowed_tools=["read_file", "list_files", "search_files"], workspace=self.workspace,
                trusted=True, progress=told, stop=self.stop, max_steps=self.settings.get("helper_steps") or None, budget=child,
            )
        except Exception as error:
            LOG.exception("The reviewer could not run")

            return [f"REVIEW: the reviewer could not run ({error}). The phase stays open until the review has been done."]
        finally:
            pricing.current_budget.reset(token)

            if self.budget is not None:
                self.budget.add_extra("review", child.spent, child.estimated)

        findings, unanswered, _ = answers(result.text, [key for key, _ in QUESTIONS])
        earlier = self.aside.setdefault(phase["name"], [])
        earlier += [item for item in noted(result.text, [key for key, _ in QUESTIONS]) if item not in earlier]

        return findings + [f"{key}: the reviewer did not answer this question, so it is still open. Call complete_phase again to have it reviewed." for key in unanswered]

    async def handover(self, phase):
        """The handover check: what the folder lacks or carries that it should not, then the real test, which is a copy
        with nothing built in it, started with the one command and found listening."""
        if self.workspace is None:
            return []

        found = await asyncio.to_thread(handover_problems, self.workspace)

        if found or self.start is None:
            return found

        command, port = phase["handover_command"], int(phase.get("handover_port") or 0)
        copy = (self.copies_folder or self.workspace.parent / ".team") / f"{self.workspace.name}-handover-{uuid.uuid4().hex[:8]}"
        self.say(f"Starting the product from a clean folder with: {command}")

        try:
            await asyncio.to_thread(copies.make, self.workspace, copy)  # the copy has none of the folders an install or a build makes
            (copy / ".env").unlink(missing_ok=True)
            said = await self.start(copy, command, port, name="handover", wait=HANDOVER_SECONDS)

            if not str(said).startswith("The server handover is up"):
                return [f"From a clean folder, `{command}` did not bring the product up on port {port}. {str(said)[:1500]}"]
        except Exception as error:
            return [f"From a clean folder, `{command}` could not be started: {str(error)[:800]}"]
        finally:
            try:
                if self.stop_server is not None:
                    await self.stop_server(copy)
            except Exception:
                LOG.exception("Could not stop the handover check's server")

            await asyncio.to_thread(shutil.rmtree, copy, True)

        return []
