import asyncio
import base64

import pytest
from fastapi.testclient import TestClient

from app.persistence.database import get_session
from app.persistence.models import Agent
from app.providers.fake_provider import FakeProvider
from app.runtime import images as job_images
from app.runtime import quality, vault
from app.runtime.agents import run_agent
from app.runtime.approvals import approvals
from app.runtime.capabilities import VISION
from app.runtime.pricing import Budget
from app.runtime.quality import COMPLAINTS, QUESTIONS, Gates, answers, handover_problems, marks, secrets_in
from app.runtime.swarm import DEFAULTS
from app.runtime.types import ModelReply, ToolCall
from app.runtime.workflows import WorkflowRun, checked, design_of, proposal_tool
from main import app

MODEL = "gpt-6.2-sol"
USAGE = {"input": 1000, "cached": 0, "output": 100}
PNG = base64.b64encode(b"\x89PNG not really").decode()
GOOD_PAGE = (
    '<!doctype html><html lang="en"><head><title>Rowan Mews Joinery</title><meta name="description" content="Fitted oak kitchens in Leith."></head>'
    '<body><h1>Fitted oak kitchens, made in Leith</h1><img src="bench.jpg" alt="A joiner planing an oak worktop"><form><label for="e">Email</label><input id="e" type="email"></form></body></html>'
)
SLOP_PAGE = (
    "<html><head><style>h1 { background: linear-gradient(90deg, #6366f1, #3b82f6); -webkit-background-clip: text; background-clip: text } "
    "body { font-family: Inter, sans-serif } a { outline: none }</style></head>"
    "<body><h1>Elevate your business</h1><h1>🚀 Seamless solutions</h1><img src=a.png><input type=text></body></html>"
)
PAGE = {"name": "Build", "instructions": "Build the pages.", "gate": "none", "command": None, "checks": [], "look": True, "review": False, "handover_command": None, "handover_port": None}


class Seeing(FakeProvider):
    capabilities = frozenset({VISION})


def all_ok(keys):
    return "\n".join(f"{key}: OK" for key in keys) + "\nVERDICT: PASS"


def gates(tmp_path, provider, kept=None, **more):
    async def get(model_id):
        return provider

    return Gates(
        run_agent, get, MODEL, {**DEFAULTS}, tmp_path, Budget(MODEL), goal="A site for Rowan Mews Joinery in Leith.",
        keep=(lambda title, content, items: kept.append((title, content, items))) if kept is not None else None, **more,
    )


def looked(tool="screenshot_app", **arguments):
    return {"kind": "look", "name": tool, "arguments": arguments, "text": "", "image": PNG}


# --- the giveaways found by reading a page's own source ---

def test_a_page_with_the_usual_giveaways_is_caught_without_asking_any_model():
    found = marks({"index.html": SLOP_PAGE})
    numbers = sorted({int(line.split(":")[0]) for line in found})

    assert numbers == [2, 3, 5, 6, 8, 9]
    assert any("a purple or indigo gradient" in line for line in found) and any("gradient-filled text" in line for line in found)
    assert any("one font for everything (inter)" in line for line in found) and any("emoji used as decoration (🚀)" in line for line in found)
    assert any("stock phrases any business could use (elevate your, seamless)" in line for line in found)
    assert any("no page title" in line for line in found) and any("2 main headings" in line for line in found) and any("no text alternative" in line for line in found)
    assert any("1 form fields but only 0 labels" in line for line in found) and any("focus outline is removed" in line for line in found)


def test_a_careful_page_has_nothing_against_it():
    assert marks({"index.html": GOOD_PAGE, "site.css": "h1 { font-family: 'Fraunces', serif } body { font-family: 'Public Sans', sans-serif } a:focus-visible { outline: 2px solid }"}) == []


def test_a_gradient_from_the_references_own_colours_is_not_the_purple_one():
    assert marks({"site.css": "header { background: linear-gradient(180deg, #1f2a24, #f2e9dc) } h1 { font-family: Fraunces } p { font-family: Karla }"}) == []


# --- what a critic or a reviewer said ---

def test_answers_are_read_line_by_line_and_a_question_left_out_is_noticed():
    said = "1: OK\n2. FINDING: home: a purple gradient behind the hero. Use the oak brown.\n**6: FINDING:** home: copy could be anyone's\nVERDICT: FAIL"

    assert answers(said, [1, 2, 6, 7]) == (["2: home: a purple gradient behind the hero. Use the oak brown.", "6: home: copy could be anyone's"], ["7"], True)
    assert answers("LOGIN: OK: no sign-in\nACCESS: FINDING: api/orders.py: any user can read any order", ["LOGIN", "ACCESS"]) == (["ACCESS: api/orders.py: any user can read any order"], [], False)
    assert answers("I think it looks great!", [1]) == ([], ["1"], False)


# --- a job that makes pages starts from a design basis ---

def test_a_job_that_makes_pages_is_refused_without_a_design_basis():
    phases = checked("Site", "", [{**PAGE, "command": ""}])[0]["phases"]

    assert design_of({"basis": "", "references": []}, phases)[1].startswith("this job makes pages, so it must start from a design system or a proven component kit")
    assert design_of({"basis": " shadcn/ui, Fraunces over Karla ", "references": ["https://example.com", " "]}, phases) == ({"basis": "shadcn/ui, Fraunces over Karla", "references": ["https://example.com"]}, None)
    assert design_of(None, [{**PAGE, "look": False}]) == (None, None)

    adopted = []
    tool = proposal_tool(lambda definition: adopted.append(definition) or WorkflowRun(definition))
    refused = tool.function("Site", "", [{**PAGE, "command": ""}], 0, [], {"basis": "", "references": []})

    assert refused.startswith("Error: this job makes pages") and adopted == []

    tool.function("Site", "", [{**PAGE, "command": ""}], 0, [], {"basis": "Pico, with the joiner's own oak photographs", "references": ["assets/yours/bench.jpg"]})

    assert adopted[0]["design"] == {"basis": "Pico, with the joiner's own oak photographs", "references": ["assets/yours/bench.jpg"]}


def test_the_design_basis_and_references_are_kept_in_view_for_the_whole_job():
    run = WorkflowRun({"name": "Site", "phases": [PAGE], "design": {"basis": "Pico, oak and cream", "references": ["https://rowanmews.example"]}})

    assert "Design basis for every page: Pico, oak and cream\nReferences it follows: https://rowanmews.example" in run.system_block()
    assert "a row of three icon boxes" in run.system_block()
    assert "**Design basis:** Pico, oak and cream" in run.plan()["content"] and "**References:** https://rowanmews.example" in run.plan()["content"]
    assert "the design critic finds nothing against them" in run.plan()["content"]


# --- the design critic ---

def test_the_critic_is_shown_the_references_then_the_pages_and_its_findings_keep_the_phase_open(tmp_path):
    (tmp_path / "index.html").write_text(GOOD_PAGE, encoding="utf-8")
    (tmp_path / "bench.png").write_bytes(b"\x89PNG the joiner's own")
    critic = Seeing([
        ModelReply(message="1: FINDING: /index.html: the layout is the stock hero-and-cards template, nothing like the reference. Use its two-column spread.\n" + "\n".join(f"{n}: OK" for n in range(2, 11)) + "\nVERDICT: FAIL", usage=dict(USAGE)),
        ModelReply(message=all_ok(range(1, 11)), usage=dict(USAGE)),
    ])
    kept = []
    judge = gates(tmp_path, critic, kept)
    judge.saw(looked("screenshot", url="https://rowanmews.example"))
    judge.saw(looked(server="web", path="/index.html", width=390))
    run = WorkflowRun({"name": "Site", "phases": [PAGE, {**PAGE, "name": "Report", "look": False}], "assumptions": ["Rowan Mews is a real joiner in Leith."], "design": {"basis": "Pico, oak and cream", "references": ["https://rowanmews.example", "bench.png"]}})
    run.judge = judge.judge
    run.note_look()

    said = asyncio.run(run.complete("Build", "Built."))

    assert said.startswith('Phase "Build" is not complete: it has 1 open finding.') and "- Design 1: /index.html: the layout is the stock hero-and-cards template" in said and run.phase == 0

    sent = critic.calls[0][0]

    assert len(sent["images"]) == 3 and "Picture 1: REFERENCE, https://rowanmews.example\nPicture 2: REFERENCE, bench.png\nPicture 3: PAGE BUILT, web/index.html at 390 width" in sent["content"]
    assert "Rowan Mews is a real joiner in Leith." in sent["content"] and "Fitted oak kitchens, made in Leith" in sent["content"] and "7. Made-up or wrong facts." in sent["content"]
    assert critic.systems[0].startswith("You are a design critic.") and judge.budget.extras["review"] > 0
    assert kept[-1][0] == "Findings: Build" and [item["done"] for item in kept[-1][2]] == [False]

    assert asyncio.run(run.complete("Build", "Fixed.")).startswith('Phase "Build" is complete.') and run.phase == 1
    assert kept[-1] == ("Findings: Build", "No open findings. The phase passed its design, review and handover checks.", [])


def test_giveaways_in_the_source_fail_the_phase_before_any_model_is_paid_for(tmp_path):
    (tmp_path / "index.html").write_text(SLOP_PAGE, encoding="utf-8")
    critic = Seeing([])
    judge = gates(tmp_path, critic)
    judge.saw(looked(server="web", path="/"))

    said = asyncio.run(judge.judge(PAGE, WorkflowRun({"name": "Site", "phases": [PAGE]})))

    assert "- Design 2: index.html: a purple or indigo gradient" in said and "- Design 5: index.html: emoji used as decoration" in said and critic.calls == []


def test_a_critic_that_cannot_run_does_not_trap_the_job(tmp_path):
    (tmp_path / "index.html").write_text(GOOD_PAGE, encoding="utf-8")

    class Broken(Seeing):
        async def complete(self, messages, tools, system=None):
            raise RuntimeError("the model is down")

    said = []
    judge = gates(tmp_path, Broken([]), progress=lambda event: said.append(event["text"]))
    judge.saw(looked(server="web", path="/"))

    assert asyncio.run(judge.judge(PAGE, WorkflowRun({"name": "Site", "phases": [PAGE]}))) is None
    assert said[-1] == "The design critic could not run (the model is down), so the pages were not judged."


# --- the security review ---

REVIEWED = {**PAGE, "name": "Accounts", "instructions": "Add sign-in.", "look": False, "review": True}


def test_a_secret_written_into_a_file_is_found_by_reading_it():
    files = {
        "app.py": 'STRIPE = "sk_live_4eC39HqLyjWDarjtT1zdp7dc"\nTOKEN = os.environ["TOKEN"]\npassword = "your-password-here"\n',
        "db.py": 'conn = connect(password="hunter2hunter2")',
        ".env": "KEY=1",
        "notes.md": "Use the mail key abc-REAL-VALUE-123 here.",
    }
    found = secrets_in(files, {"MAIL_KEY": "abc-REAL-VALUE-123"})

    assert [line.split(":")[1].strip() for line in found] == ["app.py", "db.py", ".env", "notes.md"]
    assert "an API key is written in this file (sk_live_4eC3…)" in found[0] and "a password written into the code" in found[1]
    assert "a real settings file is in the project" in found[2] and "the value of your saved secret MAIL_KEY" in found[3]
    assert secrets_in({"settings.py": 'API_KEY = os.environ["API_KEY"]\nSECRET = "changeme-example"'}) == []


def test_the_reviewer_answers_the_set_questions_and_an_open_finding_keeps_the_phase_open(tmp_path):
    (tmp_path / "api.py").write_text("def order(id):\n    return db.get(id)\n", encoding="utf-8")
    keys = [key for key, _ in QUESTIONS]
    reviewer = FakeProvider([
        ModelReply(tool_calls=[ToolCall(id="r", name="read_file", arguments={"path": "api.py"})], usage=dict(USAGE)),
        ModelReply(message="LOGIN: OK: no sign-in yet\nACCESS: FINDING: api.py: order() returns any order to any caller. Check the owner.\nINPUT: OK\nSECRETS: OK\nVERDICT: FAIL", usage=dict(USAGE)),
        ModelReply(message=all_ok(keys), usage=dict(USAGE)),
    ])
    kept, feed = [], []
    judge = gates(tmp_path, reviewer, kept, progress=feed.append)
    run = WorkflowRun({"name": "Shop", "phases": [REVIEWED, {**PAGE, "name": "Report", "look": False}]})
    run.judge = judge.judge

    said = asyncio.run(run.complete("Accounts", "Done."))

    assert keys == ["LOGIN", "ACCESS", "INPUT", "SECRETS", "DEPENDENCIES"]
    assert "it has 2 open findings" in said and "- Review ACCESS: api.py: order() returns any order to any caller. Check the owner." in said
    assert "- Review DEPENDENCIES: the reviewer did not answer this question, so it is still open." in said and run.phase == 0
    assert reviewer.systems[0].startswith("You are an independent code and security reviewer.") and reviewer.tool_names[0] == ["read_file", "list_files", "search_files"]  # it can read, and nothing else
    assert "Who can see whose data" in reviewer.calls[0][0]["content"] and "- api.py" in reviewer.calls[0][0]["content"]
    assert any(event.get("worker") == "The reviewer" and event.get("name") == "read_file" for event in feed)  # its steps go under its own name
    assert judge.budget.extras["review"] > 0 and len(kept[-1][2]) == 2

    assert asyncio.run(run.complete("Accounts", "Fixed.")).startswith('Phase "Accounts" is complete.')
    assert "Last time these were open. Check each is really fixed:\n- Review ACCESS: api.py" in reviewer.calls[2][0]["content"]


def test_a_secret_in_the_code_fails_the_review_without_a_reviewer(tmp_path):
    (tmp_path / "app.py").write_text('KEY = "sk_live_4eC39HqLyjWDarjtT1zdp7dc"\n', encoding="utf-8")
    reviewer = FakeProvider([])
    token = vault.current.set({})

    try:
        said = asyncio.run(gates(tmp_path, reviewer).judge(REVIEWED, WorkflowRun({"name": "Shop", "phases": [REVIEWED]})))
    finally:
        vault.current.reset(token)

    assert "- Review SECRETS: app.py: an API key is written in this file" in said and reviewer.calls == []


# --- handover ---

HANDED = {**PAGE, "name": "Hand over", "look": False, "handover_command": "pip install -r requirements.txt && python app.py", "handover_port": 8000}


def product(folder):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "README.md").write_text("# Shop\n\nRun: pip install -r requirements.txt && python app.py\n")
    (folder / ".env.example").write_text("SECRET_KEY=change-me\n")
    (folder / "seed.py").write_text("print('seeded')\n")
    (folder / "app.py").write_text("print('up')\n")
    (folder / ".gitignore").write_text("node_modules\n.venv/\n__pycache__\n.env\n*.log\n")

    return folder


def test_a_folder_ready_to_hand_over_has_nothing_against_it_and_a_built_one_is_told_what_to_clear(tmp_path):
    shop = product(tmp_path / "shop")
    (shop / "node_modules").mkdir()  # ignored, so it is never handed over
    (shop / ".env").write_text("SECRET_KEY=real")
    (shop / "server.log").write_text("x")

    assert handover_problems(shop) == []

    rough = tmp_path / "rough"
    rough.mkdir()
    (rough / "app.py").write_text("x")
    (rough / "dist").mkdir()
    (rough / "debug.log").write_text("x")
    (rough / "app.py.mackenzie-s-fixer-version").write_text("x")
    (rough / ".env").write_text("SECRET_KEY=real")
    found = handover_problems(rough)

    assert [line.split(" ")[0] for line in found[:4]] == [".env", "app.py.mackenzie-s-fixer-version", "debug.log", "dist/"]
    assert "There is no README at the top of the project." in found[4] and "There is no example settings file" in found[5] and "There is no demo data" in found[6]


def test_the_handover_check_starts_the_product_from_a_clean_copy_with_the_one_command(tmp_path):
    shop = product(tmp_path / "agents" / "shop")
    (shop / "node_modules").mkdir()
    (shop / "node_modules" / "left-pad.js").write_text("x")
    (shop / ".env").write_text("SECRET_KEY=real")
    started, stopped = [], []

    async def start(folder, command, port, name="web", wait=0):
        started.append((sorted(path.name for path in folder.iterdir()), command, port, name, wait))

        return f"The server {name} is up on port {port} inside the sandbox."

    async def stop(folder):
        stopped.append(folder)

    judge = gates(shop, FakeProvider([]), start=start, stop_server=stop)

    assert asyncio.run(judge.judge(HANDED, WorkflowRun({"name": "Shop", "phases": [HANDED]}))) is None
    assert started == [([".env.example", ".gitignore", "README.md", "app.py", "seed.py"], "pip install -r requirements.txt && python app.py", 8000, "handover", quality.HANDOVER_SECONDS)]  # nothing installed, nothing built, no real settings
    assert len(stopped) == 1 and not stopped[0].exists() and (shop / "node_modules" / "left-pad.js").exists()  # the copy is gone and the project is untouched

    async def fails(folder, command, port, name="web", wait=0):
        return "The server stopped before it was ready. Its output:\nModuleNotFoundError: No module named 'flask'"

    said = asyncio.run(gates(shop, FakeProvider([]), start=fails, stop_server=stop).judge(HANDED, WorkflowRun({"name": "Shop", "phases": [HANDED]})))

    assert "- Handover: From a clean folder, `pip install -r requirements.txt && python app.py` did not bring the product up on port 8000." in said and "No module named 'flask'" in said


def test_a_handover_command_needs_the_port_the_product_listens_on():
    assert checked("Shop", "", [{**HANDED, "command": "", "handover_port": 0}])[1] == "phase 1 has a handover command but no port between 1 and 65535 that the product listens on"
    assert checked("Shop", "", [{**HANDED, "command": ""}])[0]["phases"][0]["handover_port"] == 8000


def test_the_ten_complaints_are_the_ten_in_the_market_research():
    assert [title for _, title, _ in COMPLAINTS] == [
        "It looks like every other AI-built site", "The purple gradient", "One font for everything", "Three feature boxes with icons", "Emoji and sparkles as decoration",
        "Generic copy with no voice", "Made-up or wrong facts", "Weak SEO underneath", "Accessibility that only looks fine", "Things that do not quite work",
    ]


# --- the user's own photographs and logo, dropped onto the image card ---

@pytest.fixture
def card(session, tmp_path, monkeypatch):
    from app.runtime import folders

    app.dependency_overrides[get_session] = lambda: session
    agent = Agent(name="Atlas", description="", gender="female", model_id="fake-chat", voice_id=None, headshot="", system_prompt="x")
    session.add(agent)
    session.commit()
    monkeypatch.setattr(folders, "working_folder", lambda session, agent_id: tmp_path)
    job_images.GIVEN.clear()

    yield TestClient(app), agent, tmp_path

    app.dependency_overrides.clear()
    approvals.items.clear()
    job_images.GIVEN.clear()


def test_pictures_dropped_on_the_image_card_are_saved_into_the_project_and_the_job_is_told(card):
    client, agent, folder = card

    async def work():
        asking = asyncio.create_task(approvals.ask(agent.id, "propose_images", {"count": 2, "purpose": "A hero."}))
        await asyncio.sleep(0)
        waiting = approvals.pending(agent.id)[0]["id"]
        logo = base64.b64encode(b"<svg/>").decode()
        photo = "data:image/jpeg;base64," + base64.b64encode(b"jpeg bytes").decode()
        given = await asyncio.to_thread(client.post, f"/approvals/{waiting}/pictures", json={"files": [{"name": "Our Logo!.svg", "data": logo}, {"name": "bench.JPG", "data": photo}]})
        wrong = await asyncio.to_thread(client.post, f"/approvals/{waiting}/pictures", json={"files": [{"name": "notes.exe", "data": logo}]})
        approvals.decide(waiting, True)

        return given, wrong, await asking

    given, wrong, approved = asyncio.run(work())

    assert given.json() == {"saved": ["assets/yours/Our-Logo.svg", "assets/yours/bench.jpg"]} and approved is True
    assert (folder / "assets" / "yours" / "Our-Logo.svg").read_bytes() == b"<svg/>" and (folder / "assets" / "yours" / "bench.jpg").read_bytes() == b"jpeg bytes"
    assert wrong.status_code == 422 and "notes.exe is not a picture" in wrong.json()["detail"]

    job = job_images.ImageJob(None)
    job.given = lambda: job_images.GIVEN.pop(agent.id, [])
    told = job.propose(2, "A hero.")

    assert "The user also gave you 2 pictures of their own to use: assets/yours/Our-Logo.svg, assets/yours/bench.jpg." in told and "a logo is used as it is, never redrawn" in told
    assert "The user also gave you" not in job.propose(1, "One more.")  # told once


def test_pictures_cannot_be_dropped_on_a_card_that_is_not_the_image_card(card):
    client, agent, _ = card

    assert client.post("/approvals/nothing/pictures", json={"files": [{"name": "a.png", "data": "eA=="}]}).status_code == 404


def test_a_problem_that_was_there_before_the_phase_is_noted_for_the_user_and_does_not_hold_the_phase_up(tmp_path):
    (tmp_path / "api.py").write_text("def order(id):\n    return db.get(id)\n", encoding="utf-8")
    reviewer = FakeProvider([ModelReply(
        message="LOGIN: OK\nACCESS: NOTED: workers.py: a caption worker can submit another worker's share. Already so before this phase.\nINPUT: OK\nSECRETS: OK\nDEPENDENCIES: OK\nVERDICT: PASS",
        usage=dict(USAGE),
    )])
    kept = []
    judge = gates(tmp_path, reviewer, kept)
    run = WorkflowRun({"name": "Retire", "phases": [REVIEWED, {**PAGE, "name": "Report", "look": False}]})
    run.judge = judge.judge

    assert asyncio.run(run.complete("Accounts", "Removed.")).startswith('Phase "Accounts" is complete.')  # not held up
    assert kept[-1][2] == [] and "### Noted, outside this phase" in kept[-1][1]
    assert "- ACCESS: workers.py: a caption worker can submit another worker's share." in kept[-1][1]  # and not lost
    assert "A problem that was already there before the phase, in code the phase did not touch, is NOTED" in reviewer.systems[0]
    assert quality.noted("ACCESS: NOTED: a.py: old\nACCESS: FINDING: b.py: new", ["ACCESS"]) == ["ACCESS: a.py: old"]
    assert answers("ACCESS: NOTED: a.py: old\nVERDICT: PASS", ["ACCESS"]) == ([], [], True)


def test_after_a_phase_has_been_held_up_once_the_user_may_close_it_with_what_is_still_open(tmp_path):
    (tmp_path / "api.py").write_text("def order(id):\n    return db.get(id)\n", encoding="utf-8")
    finding = "LOGIN: OK\nACCESS: FINDING: api.py: any caller can read any order\nINPUT: OK\nSECRETS: OK\nDEPENDENCIES: OK\nVERDICT: FAIL"
    reviewer = FakeProvider([ModelReply(message=finding, usage=dict(USAGE)), ModelReply(message=finding, usage=dict(USAGE)), ModelReply(message=finding, usage=dict(USAGE))])
    kept, asked, answers_given = [], [], [False, True]

    async def approve(tool, arguments, **more):
        asked.append((tool, arguments))

        return answers_given.pop(0)

    judge = gates(tmp_path, reviewer, kept)
    judge.approve = approve
    run = WorkflowRun({"name": "Retire", "phases": [REVIEWED, {**PAGE, "name": "Report", "look": False}]})
    run.judge = judge.judge

    assert "it has 1 open finding" in asyncio.run(run.complete("Accounts", "x")) and asked == []  # the first time it is simply held up
    assert "it has 1 open finding" in asyncio.run(run.complete("Accounts", "x"))  # asked, and the user said no: fix it
    assert asked[0] == ("close_with_findings", {"phase": "Accounts", "still_open": ["Review ACCESS: api.py: any caller can read any order"]})
    assert asyncio.run(run.complete("Accounts", "x")).startswith('Phase "Accounts" is complete.')  # asked again, and the user let it go
    assert kept[-1][2] == [] and "- Left open by the user: Review ACCESS: api.py: any caller can read any order" in kept[-1][1]  # kept as a note, not lost


def test_a_job_carried_on_remembers_that_the_phase_was_already_held_up(tmp_path):
    (tmp_path / "api.py").write_text("x = 1\n", encoding="utf-8")
    reviewer = FakeProvider([ModelReply(message="LOGIN: FINDING: api.py: no sign-in\nACCESS: OK\nINPUT: OK\nSECRETS: OK\nDEPENDENCIES: OK\nVERDICT: FAIL", usage=dict(USAGE))])
    asked = []

    async def approve(tool, arguments, **more):
        asked.append(tool)

        return True

    judge = gates(tmp_path, reviewer)
    judge.approve, judge.had_open = approve, lambda title: title == "Findings: Accounts"

    assert asyncio.run(judge.judge(REVIEWED, WorkflowRun({"name": "Retire", "phases": [REVIEWED]}))) is None and asked == ["close_with_findings"]
