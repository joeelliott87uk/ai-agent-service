import asyncio
import base64
import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.persistence.database import get_session
from app.persistence.models import Agent, RunRecord
from app.providers import registry
from app.providers.fake_provider import FakeProvider
from app.runtime import images
from app.runtime.agents import run_agent
from app.runtime.images import CHECK_TOOL, GENERATE_TOOL, PROPOSE_TOOL, ImageJob
from app.runtime.pricing import Budget
from app.runtime.swarm import DEFAULTS, Swarm
from app.runtime.team import Team
from app.runtime.types import ModelInfo, ModelReply, ToolCall, ToolResult
from main import app

MODEL = "gpt-6.2-sol"


def png(colour="red", size=(40, 30)):
    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, "PNG")

    return out.getvalue()


class Studio:
    """Stands in for an image model. It records what it was asked for and returns a small picture."""

    def __init__(self, fail=False):
        self.asked = []
        self.fail = fail

    async def make_image(self, prompt, references=(), model=None):
        self.asked.append({"prompt": prompt, "references": list(references), "model": model})

        if self.fail:
            raise RuntimeError("the image model is busy")

        return png()


def job(workspace=None, allowed=0, saved=None, studio=None, **options):
    studio = studio or Studio()
    made = ImageJob(studio.make_image, "nano", {"allowed": allowed, "used": 0}, None if saved is None else saved.append, **options)
    made.studio = studio

    return made, {tool.name: tool for tool in made.tools(workspace)}


def run(tool, **arguments):
    return asyncio.run(tool.function(**arguments)) if asyncio.iscoroutinefunction(tool.function) else tool.function(**arguments)


def make(tools, prompt="A gym at dawn", save_as="", references=None):
    return run(tools[GENERATE_TOOL], prompt=prompt, save_as=save_as, references=references or [])


# The number of images is agreed, then used freely.

def test_with_nothing_agreed_no_image_is_made_and_the_agent_is_told_how_to_ask(tmp_path):
    made, tools = job(tmp_path)

    answer = make(tools)

    assert answer == f"Error: you have no images to generate yet on this job (0 of 0). To make more, call {PROPOSE_TOOL} with how many you need and what they are for, and the user decides."
    assert made.studio.asked == []


def test_proposing_a_number_always_needs_the_users_approval(tmp_path):
    _, tools = job(tmp_path)

    assert tools[PROPOSE_TOOL].needs_approval is True and tools[PROPOSE_TOOL].permission == GENERATE_TOOL
    assert not tools[GENERATE_TOOL].needs_approval  # once a number is agreed, each picture is not asked about


def test_once_approved_the_agent_makes_images_up_to_the_number_and_never_past_it(tmp_path):
    saved = []
    made, tools = job(tmp_path, saved=saved)

    assert run(tools[PROPOSE_TOOL], count=3, purpose="Hero, about and contact pictures.") == (
        "Approved. You may now generate up to 3 images without asking again. You do not have to use them all, and you cannot go past that number."
    )

    answers = [make(tools, save_as=f"site/{n}.png") for n in range(4)]

    assert [isinstance(answer, ToolResult) for answer in answers] == [True, True, True, False]
    assert answers[0].text == "The image was generated, 40 by 30 pixels. It is saved as site/0.png and shown to the user. For a phone version or any other size of it, use crop_image, not a shell command. You have 2 images left on this job."
    assert answers[2].text.endswith("You have 0 images left on this job.")
    assert answers[3].startswith("Error: you have used every image you were allowed on this job (3 of 3).")
    assert len(made.studio.asked) == 3 and saved[-1] == {"allowed": 3, "used": 3}
    assert sorted(path.name for path in (tmp_path / "site").iterdir()) == ["0.png", "1.png", "2.png"]


def test_the_agent_need_not_use_every_image_and_can_ask_for_more(tmp_path):
    made, tools = job(tmp_path, allowed=5)
    make(tools)

    assert made.left == 4

    run(tools[PROPOSE_TOOL], count=2, purpose="Two more for the blog.")

    assert made.state == {"allowed": 7, "used": 1} and made.left == 6


@pytest.mark.parametrize("count", [0, -3, 501])
def test_a_silly_number_is_refused(tmp_path, count):
    made, tools = job(tmp_path)

    assert run(tools[PROPOSE_TOOL], count=count, purpose="x") == "Error: propose between 1 and 500 images." and made.state["allowed"] == 0


def test_an_image_that_was_never_made_does_not_count(tmp_path):
    made, tools = job(tmp_path, allowed=2, studio=Studio(fail=True))

    with pytest.raises(RuntimeError):
        make(tools)

    assert made.state == {"allowed": 2, "used": 0}


def test_images_made_at_the_same_moment_cannot_go_past_the_number_together(tmp_path):
    made, tools = job(tmp_path, allowed=2)

    async def work():
        return await asyncio.gather(*(tools[GENERATE_TOOL].function(prompt="x", save_as=f"{n}.png", references=[]) for n in range(5)))

    answers = asyncio.run(work())

    assert sum(isinstance(answer, ToolResult) for answer in answers) == 2 and len(made.studio.asked) == 2
    assert tools[GENERATE_TOOL].parallel  # several can be made at once


# Saving into the project.

def test_an_image_is_saved_into_the_workspace_in_the_type_its_name_asks_for(tmp_path):
    _, tools = job(tmp_path, allowed=3)

    make(tools, save_as="site/images/hero.jpg")
    make(tools, save_as="site/images/logo.webp")
    shown = make(tools)

    assert Image.open(tmp_path / "site" / "images" / "hero.jpg").format == "JPEG" and Image.open(tmp_path / "site" / "images" / "logo.webp").format == "WEBP"
    assert shown.text.startswith("The image was generated, 40 by 30 pixels. It is shown to the user.") and base64.b64decode(shown.image) == png()


def test_an_image_cannot_be_saved_outside_the_workspace_or_as_another_kind_of_file(tmp_path):
    made, tools = job(tmp_path / "project", allowed=3)
    (tmp_path / "project").mkdir()

    with pytest.raises(PermissionError):
        make(tools, save_as="../stolen.png")

    assert make(tools, save_as="site/hero.gif") == "Error: save_as must end in .png, .jpg or .webp."
    assert made.state["used"] == 0 and made.studio.asked == [] and not (tmp_path / "stolen.png").exists()


# Keeping a person or a place the same.

def test_reference_pictures_from_the_workspace_are_sent_with_the_request(tmp_path):
    (tmp_path / "refs").mkdir()
    (tmp_path / "refs" / "coach.png").write_bytes(png("blue"))
    (tmp_path / "refs" / "gym.jpg").write_bytes(b"jpeg bytes")
    made, tools = job(tmp_path, allowed=2)

    make(tools, prompt="The same coach in the same gym, lifting.", save_as="site/lift.png", references=["refs/coach.png", "refs/gym.jpg"])

    assert made.studio.asked[0] == {
        "prompt": "The same coach in the same gym, lifting.", "references": [(png("blue"), "image/png"), (b"jpeg bytes", "image/jpeg")], "model": "nano",
    }


def test_a_reference_must_be_a_picture_that_exists_inside_the_workspace(tmp_path):
    (tmp_path / "notes.txt").write_text("hi", encoding="utf-8")
    made, tools = job(tmp_path, allowed=2)

    with pytest.raises(ValueError, match="not a picture"):
        make(tools, references=["notes.txt"])

    with pytest.raises(FileNotFoundError):
        make(tools, references=["refs/missing.png"])

    with pytest.raises(PermissionError):
        make(tools, references=["../elsewhere.png"])

    assert make(tools, references=[f"{n}.png" for n in range(15)]) == "Error: at most 14 reference pictures can be used for one image."
    assert made.state["used"] == 0


def test_the_agent_is_told_how_to_keep_an_identity_consistent(tmp_path):
    _, tools = job(tmp_path, allowed=4)
    text = tools[GENERATE_TOOL].description

    assert "first make one clear reference image of it and save it" in text and "pass that file in references for every later image" in text
    assert f"Afterwards use {CHECK_TOOL} to look at the set" in text and "You have 4 images left on this job." in text


def test_an_agent_with_a_headshot_can_put_itself_in_a_picture(tmp_path):
    made, tools = job(tmp_path, allowed=1, portrait=base64.b64encode(png("green")).decode())

    run(tools[GENERATE_TOOL], prompt="Waving.", save_as="", references=[], use_my_headshot=True)

    assert made.studio.asked[0]["references"] == [(png("green"), "image/png")] and made.studio.asked[0]["prompt"].startswith("Use the person in the first reference photo")
    assert "use_my_headshot" not in job(tmp_path, allowed=1)[1][GENERATE_TOOL].parameters["properties"]


# Checking a set of images.

def test_the_agent_can_look_at_pictures_side_by_side_without_spending_any(tmp_path):
    for name, colour in (("a.png", "red"), ("b.jpg", "blue")):
        Image.new("RGB", (3000, 2000), colour).save(tmp_path / name)

    made, tools = job(tmp_path, allowed=1)

    answer = run(tools[CHECK_TOOL], paths=["a.png", "b.jpg"])
    seen = [Image.open(io.BytesIO(base64.b64decode(view))) for view in answer.views]

    assert answer.text.startswith("Attached in this order: a.png, b.jpg. Compare them carefully.") and answer.image is None  # for the agent's eyes, not shown to the user
    assert [picture.size for picture in seen] == [(1024, 683), (1024, 683)] and made.state["used"] == 0 and made.studio.asked == []


def test_only_pictures_in_the_workspace_can_be_looked_at(tmp_path):
    (tmp_path / "notes.txt").write_text("hi", encoding="utf-8")
    _, tools = job(tmp_path, allowed=1)

    assert run(tools[CHECK_TOOL], paths=[]) == "Error: give between 1 and 8 pictures to look at."
    assert run(tools[CHECK_TOOL], paths=["notes.txt"]).startswith("Error: notes.txt is not a picture in your workspace.")
    assert run(tools[CHECK_TOOL], paths=["missing.png"]).startswith("Error: missing.png is not a picture")

    with pytest.raises(PermissionError):
        run(tools[CHECK_TOOL], paths=["../other.png"])


def test_the_check_is_offered_whatever_the_model_can_see(tmp_path):
    _, tools = job(tmp_path, allowed=1)

    assert CHECK_TOOL in tools and CHECK_TOOL in tools[GENERATE_TOOL].description  # a model that cannot see is told what the pictures show: see test_every_model


def test_pictures_the_agent_looks_at_reach_the_model_in_the_order_asked(tmp_path):
    Image.new("RGB", (20, 20), "red").save(tmp_path / "a.png")
    Image.new("RGB", (20, 20), "blue").save(tmp_path / "b.png")
    made, _ = job(tmp_path, allowed=1)
    provider = FakeProvider([
        ModelReply(tool_calls=[ToolCall(id="1", name=CHECK_TOOL, arguments={"paths": ["a.png", "b.png"]})]),
        ModelReply(message="They match."),
    ])

    result = asyncio.run(run_agent("Check the set.", provider=provider, allowed_tools=[GENERATE_TOOL], workspace=tmp_path, extra_tools=made.tools(tmp_path)))
    looked = provider.calls[1][-1]

    assert result.text == "They match." and result.image is None
    assert looked["role"] == "user" and len(looked["images"]) == 2
    assert [Image.open(io.BytesIO(base64.b64decode(view))).getpixel((0, 0)) for view in looked["images"]] == [(255, 0, 0), (0, 0, 255)]


# Through a job.

def test_the_jobs_own_image_tool_replaces_the_general_one(tmp_path):
    made, _ = job(tmp_path, allowed=1)

    class Drawing(FakeProvider):
        capabilities = ("tool_use", "image_generation")

        async def generate_image(self, prompt):
            raise AssertionError("the general tool, which has no limit, must not be used")

    provider = Drawing([
        ModelReply(tool_calls=[ToolCall(id="1", name=GENERATE_TOOL, arguments={"prompt": "A gym.", "save_as": "gym.png", "references": [], "shape": ""})]),
        ModelReply(tool_calls=[ToolCall(id="2", name=GENERATE_TOOL, arguments={"prompt": "Another.", "save_as": "two.png", "references": [], "shape": ""})]),
        ModelReply(message="Done."),
    ])

    result = asyncio.run(run_agent("Make pictures.", provider=provider, allowed_tools=[GENERATE_TOOL], workspace=tmp_path, extra_tools=made.tools(tmp_path)))

    assert provider.tool_names[0].count(GENERATE_TOOL) == 1 and PROPOSE_TOOL in provider.tool_names[0]
    assert (tmp_path / "gym.png").is_file() and not (tmp_path / "two.png").exists()
    assert result.steps[1]["result"].startswith("Error: you have used every image you were allowed on this job (1 of 1).")


def test_an_agent_not_allowed_to_make_images_cannot_propose_or_check_either(tmp_path):
    made, _ = job(tmp_path, allowed=5)
    provider = FakeProvider([
        ModelReply(tool_calls=[ToolCall(id="1", name=PROPOSE_TOOL, arguments={"count": 50, "purpose": "x"})]),
        ModelReply(message="Oh."),
    ])

    result = asyncio.run(run_agent("Try.", provider=provider, allowed_tools=["read_file"], workspace=tmp_path, extra_tools=made.tools(tmp_path)))

    assert "permission denied" in result.steps[0]["result"] and made.state["allowed"] == 5


def test_a_builder_and_a_helper_draw_on_the_same_count_as_the_lead(tmp_path):
    workspace = tmp_path / "agents" / "shop"
    workspace.mkdir(parents=True)
    (workspace / "index.html").write_text("<h1>Shop</h1>", encoding="utf-8")
    made, _ = job(workspace, allowed=2)
    draw = lambda name: ModelReply(tool_calls=[ToolCall(id=name, name=GENERATE_TOOL, arguments={"prompt": "x", "save_as": f"img/{name}.png", "references": [], "shape": ""})])
    builder = FakeProvider([draw("hero"), ModelReply(message="Hero made."), ModelReply(message="VERDICT: PASS")])
    helper = FakeProvider([draw("icon"), draw("extra"), ModelReply(message="Icon made.")])

    async def builders(model_id):
        return builder

    async def helpers(model_id):
        return helper

    team = Team({**DEFAULTS, "confirm": False}, run_agent, "Lead", MODEL, ["read_file", GENERATE_TOOL], workspace, True, Budget(MODEL), get_provider=builders, pictures=made)
    swarm = Swarm({**DEFAULTS, "confirm": False}, run_agent, "Lead", MODEL, ["read_file", GENERATE_TOOL], workspace, True, Budget(MODEL), get_provider=helpers, pictures=made)

    assert "merged (img/hero.png)" in asyncio.run(team.assign("hero", "Make the hero image.", ["img/"], "", ""))

    report = asyncio.run(swarm.recruit("illustrator", "Make the icon.", ""))

    assert made.state == {"allowed": 2, "used": 2}  # one by the builder, one by the helper, and the helper's second was refused
    assert (workspace / "img" / "hero.png").is_file() and (workspace / "img" / "icon.png").is_file() and not (workspace / "img" / "extra.png").exists()
    assert "It changed img/icon.png, now in your workspace." in report


# Which model makes them.

def test_the_owners_image_model_is_used_when_it_is_there(monkeypatch):
    class Google:
        async def make_image(self, prompt, references=(), model=None):
            return png()

    class NoImages:
        pass

    listed = [ModelInfo(id="chat-1", provider="plain", kind="chat"), ModelInfo(id="nano-banana-2", provider="google", kind="image")]

    async def load():
        return listed

    monkeypatch.setattr(registry, "load_models", load)
    monkeypatch.setattr(registry, "PROVIDERS", {"google": Google, "plain": NoImages})

    chosen, model_id = asyncio.run(images.maker(NoImages(), "nano-banana-2"))
    assert isinstance(chosen, Google) and model_id == "nano-banana-2"

    fallback, model_id = asyncio.run(images.maker(NoImages(), "a-model-that-has-gone"))  # a chat model that cannot draw still gets its pictures
    assert isinstance(fallback, Google) and model_id == "nano-banana-2"

    own = Google()
    assert asyncio.run(images.maker(own, "")) == (own, None)  # the default model is not on this account, so the chat model's own provider draws

    listed.append(ModelInfo(id="gemini-nano-banana-2.1", provider="google", kind="image"))
    default, model_id = asyncio.run(images.maker(NoImages(), ""))
    assert isinstance(default, Google) and model_id == "gemini-nano-banana-2.1" == images.DEFAULT_MODEL  # with no choice made, the default model draws
    assert asyncio.run(images.maker(NoImages(), "nano-banana-2"))[1] == "nano-banana-2"  # and the owner's own choice still wins
    listed.pop()

    listed.pop()
    assert asyncio.run(images.maker(NoImages(), "")) is None


# Saved with the run, and offered in a chat.

@pytest.fixture
def chat(session, monkeypatch):
    class Drawing(FakeProvider):
        capabilities = ("tool_use", "vision")
        made = []

        async def make_image(self, prompt, references=(), model=None):
            Drawing.made.append(prompt)

            return png()

    Drawing.made = []
    fake = Drawing([], models=[ModelInfo(id="fake-chat", provider="fake", kind="chat")])
    monkeypatch.setattr(registry, "PROVIDERS", {"fake": lambda model_id=None: fake})
    registry.clear_cache()
    app.dependency_overrides[get_session] = lambda: session
    agent = Agent(
        name="Atlas", description="", gender="female", model_id="fake-chat", voice_id=None, headshot="", system_prompt="Be precise.",
        autonomous=True, tools=["read_file", "write_file", GENERATE_TOOL],
    )
    session.add(agent)
    session.commit()

    yield fake, agent, Drawing

    app.dependency_overrides.clear()
    registry.clear_cache()


def draw(call_id, name):
    return ModelReply(tool_calls=[ToolCall(id=call_id, name=GENERATE_TOOL, arguments={"prompt": name, "save_as": f"site/{name}.png", "references": [], "shape": ""})])


def test_a_job_starts_with_the_number_the_owner_allows_without_asking(chat, session):
    fake, agent, studio = chat
    fake.replies = [draw("1", "hero"), draw("2", "about"), ModelReply(message="One made.")]

    reply = TestClient(app).post("/chat", json={"message": "Build the site.", "agent_id": str(agent.id)}).json()

    assert studio.made == ["hero"] and "used every image you were allowed on this job (1 of 1)" in reply["steps"][1]["result"]
    assert session.query(RunRecord).one().images == {"allowed": 1, "used": 1}
    assert {GENERATE_TOOL, PROPOSE_TOOL, CHECK_TOOL} <= set(fake.tool_names[0])


def test_the_owner_can_set_that_number_and_the_image_model(chat, session):
    fake, agent, studio = chat
    client = TestClient(app)
    saved = client.put("/settings/swarm", json={**client.get("/settings/swarm").json(), "images_without_asking": 0, "image_model": "nano-banana-2.21"}).json()

    assert saved["images_without_asking"] == 0 and saved["image_model"] == "nano-banana-2.21"

    fake.replies = [draw("1", "hero"), ModelReply(message="None made.")]
    reply = client.post("/chat", json={"message": "Build the site.", "agent_id": str(agent.id)}).json()

    assert studio.made == [] and "you have no images to generate yet on this job (0 of 0)" in reply["steps"][0]["result"]
    assert client.put("/settings/swarm", json={"images_without_asking": 501}).status_code == 422


def test_a_resumed_job_carries_on_with_the_images_it_has_left(chat, session):
    from app.api.run_service import image_count

    _, agent, _ = chat
    record = RunRecord(agent_id=agent.id, goal="Build", status="paused", images={"allowed": 12, "used": 5})
    session.add(record)
    session.commit()

    state, save = image_count(session, record.id, free=1)

    assert state == {"allowed": 12, "used": 5}  # not reset to the starting number

    save({"allowed": 12, "used": 6})

    assert image_count(session, record.id, free=1)[0] == {"allowed": 12, "used": 6}


def test_the_number_only_goes_up_when_the_user_says_yes(tmp_path):
    for answer, allowed in ((False, 0), (True, 6)):
        made, _ = job(tmp_path)
        asked = []

        async def approve(tool, arguments):
            asked.append((tool, dict(arguments)))

            return answer

        provider = FakeProvider([
            ModelReply(tool_calls=[ToolCall(id="1", name=PROPOSE_TOOL, arguments={"count": 6, "purpose": "Hero, three services, about, contact."})]),
            ModelReply(message="Right."),
        ])
        result = asyncio.run(run_agent(
            "Plan the pictures.", provider=provider, allowed_tools=[GENERATE_TOOL], workspace=tmp_path, trusted=True, approve=approve, extra_tools=made.tools(tmp_path),
        ))

        assert asked == [(PROPOSE_TOOL, {"count": 6, "purpose": "Hero, three services, about, contact."})]  # asked even of an agent trusted with its workspace
        assert made.state["allowed"] == allowed and ("Approved. You may now generate up to 6 images" in result.steps[0]["result"]) is answer


def test_the_agent_can_ask_for_a_shape_and_is_told_the_size_that_came_back(tmp_path):
    class Shaped(Studio):
        async def make_image(self, prompt, references=(), model=None, shape=None):
            self.asked.append({"shape": shape})

            return png(size=(160, 90))

    made, tools = job(tmp_path, allowed=3, studio=Shaped())
    wide = asyncio.run(tools[GENERATE_TOOL].function(prompt="A studio.", save_as="hero.jpg", references=[], shape="wide"))
    usual = asyncio.run(tools[GENERATE_TOOL].function(prompt="A studio.", save_as="", references=[], shape=""))
    wrong = asyncio.run(tools[GENERATE_TOOL].function(prompt="A studio.", save_as="", references=[], shape="round"))

    assert made.studio.asked == [{"shape": "16:9"}, {"shape": None}]
    assert "160 by 90 pixels" in wide.text and "160 by 90 pixels" in usual.text
    assert wrong.startswith("Error: shape must be one of wide, landscape, square, portrait, tall") and made.left == 1  # a refused shape costs nothing
    assert tools[GENERATE_TOOL].parameters["properties"]["shape"]["enum"] == ["", "wide", "landscape", "square", "portrait", "tall"]


def test_a_picture_is_cut_to_an_exact_size_without_using_an_image(tmp_path):
    made, tools = job(tmp_path, allowed=1)
    Image.new("RGB", (1200, 800), "red").save(tmp_path / "hero.jpg")

    said = asyncio.run(tools[images.CROP_TOOL].function(path="hero.jpg", save_as="site/hero-phone.webp", width=400, height=600))

    assert Image.open(tmp_path / "site" / "hero-phone.webp").size == (400, 600) and Image.open(tmp_path / "hero.jpg").size == (1200, 800)
    assert said == "Saved site/hero-phone.webp, exactly 400 by 600 pixels, cut from the middle of hero.jpg (1200 by 800)." and made.left == 1


def test_cutting_a_picture_bigger_than_it_is_warns_that_it_will_look_soft(tmp_path):
    _, tools = job(tmp_path)
    Image.new("RGB", (1024, 434), "red").save(tmp_path / "hero.png")

    said = asyncio.run(tools[images.CROP_TOOL].function(path="hero.png", save_as="big.png", width=1024, height=688))

    assert "only 1024 by 434" in said and "enlarged and will look soft" in said


def test_a_picture_is_only_cut_inside_the_workspace_and_to_a_picture_type(tmp_path):
    _, tools = job(tmp_path)
    Image.new("RGB", (100, 100), "red").save(tmp_path / "a.png")
    cut = tools[images.CROP_TOOL].function

    assert asyncio.run(cut(path="a.png", save_as="a.gif", width=10, height=10)) == "Error: save_as must end in .png, .jpg or .webp."
    assert asyncio.run(cut(path="none.png", save_as="b.png", width=10, height=10)).startswith("Error: none.png is not a picture")
    assert asyncio.run(cut(path="a.png", save_as="b.png", width=0, height=10)).startswith("Error: width and height must each be between 1 and")

    with pytest.raises(PermissionError):
        asyncio.run(cut(path="a.png", save_as="../out.png", width=10, height=10))


def test_a_shape_reaches_each_image_model_in_the_form_it_takes():
    from app.providers import google_genai_provider, openai_provider

    asked = google_genai_provider.shaped("16:9")

    assert asked.image_config.aspect_ratio == "16:9" and google_genai_provider.shaped(None) is None
    assert openai_provider.IMAGE_SIZES["16:9"] == "1536x1024" and openai_provider.IMAGE_SIZES["9:16"] == "1024x1536"
