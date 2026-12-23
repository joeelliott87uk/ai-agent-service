import asyncio
import json
import uuid
from types import SimpleNamespace

import pytest

from app.persistence.models import Agent
from app.providers.fake_provider import FakeProvider
from app.runtime import job_costs, pricing
from app.runtime.agents import run_agent
from app.runtime.loop import AgentResult
from app.runtime.pricing import Budget, charge, current_budget, usage_from
from app.runtime.types import ModelReply, Tool, ToolCall
from app.tools.image_tools import generate_image_tool

MODEL = "gpt-6.2-sol"  # a model the built-in table has a price for


@pytest.fixture
def own_prices(tmp_path, monkeypatch):
    """prices.json, the file a person puts their own prices in. Each test gets an empty one of its own."""
    path = tmp_path / "prices.json"
    monkeypatch.setattr(pricing, "OVERRIDE_FILE", path)

    def write(tools):
        path.write_text(json.dumps({"tools": tools}), encoding="utf-8")

    return write


@pytest.fixture(autouse=True)
def default_prices(own_prices):
    pass


@pytest.fixture
def budget():
    found = Budget(MODEL, limit=1.0)
    token = current_budget.set(found)

    yield found

    current_budget.reset(token)


def openai_shape(tokens_in, tokens_out):
    return SimpleNamespace(usage=SimpleNamespace(input_tokens=tokens_in, output_tokens=tokens_out))


def google_shape(tokens_in, tokens_out, cached=0):
    return SimpleNamespace(usage_metadata=SimpleNamespace(prompt_token_count=tokens_in, candidates_token_count=tokens_out, cached_content_token_count=cached))


def test_token_counts_are_read_from_either_providers_shape():
    assert usage_from(openai_shape(100, 20)) == {"input": 100, "cached": 0, "output": 20}
    assert usage_from(google_shape(100, 20, 30)) == {"input": 100, "cached": 30, "output": 20}
    assert usage_from(SimpleNamespace()) is None and usage_from(openai_shape(0, 0)) is None
    assert usage_from(SimpleNamespace(usage=SimpleNamespace(input_tokens=None, output_tokens="lots"))) is None


def test_an_image_with_no_token_price_is_charged_the_registrys_flat_price_and_marked_as_a_guess(budget, own_prices):
    assert pricing.TOOL_PRICES == {"image": 0.07, "search": 0.01}
    assert charge("image", "an-image-model-nobody-has-priced", openai_shape(50, 4000)) == 0.07
    assert budget.spent == 0.07 and budget.extras == {"image": 0.07} and budget.estimated and budget.extra_calls == 1

    own_prices({"image": 0.2})
    charge("image", "an-image-model-nobody-has-priced")

    assert budget.extras == {"image": pytest.approx(0.27)}


def test_a_tool_price_that_makes_no_sense_is_ignored(own_prices):
    own_prices({"image": "lots", "search": -1})

    assert pricing.tool_price("image") == 0.07 and pricing.tool_price("search") == 0.01 and pricing.tool_price("teleport") == 0.0

    own_prices({"search": 0, "image": True})

    assert pricing.tool_price("search") == 0.0 and pricing.tool_price("image") == 0.07


def test_an_image_from_a_priced_model_is_charged_by_its_tokens(budget):
    spent = charge("image", MODEL, openai_shape(1000, 5000))

    assert spent == pricing.cost_of(pricing.price_for(MODEL), {"input": 1000, "cached": 0, "output": 5000}) and not budget.estimated


def test_a_web_search_is_charged_its_tokens_and_a_fee_for_each_search(budget, own_prices):
    tokens = pricing.cost_of(pricing.price_for(MODEL), {"input": 2000, "cached": 0, "output": 300})

    assert charge("search", MODEL, google_shape(2000, 300)) == pytest.approx(tokens + 0.01)
    assert charge("search", MODEL, openai_shape(2000, 300), count=3) == pytest.approx(tokens + 0.03)
    assert charge("search", MODEL) == 0.01  # no token counts reported: the fee still applies

    own_prices({"search": 0})

    assert charge("search", MODEL, openai_shape(2000, 300)) == pytest.approx(tokens)
    assert budget.extra_calls == 4 and not budget.estimated


def test_nothing_is_charged_outside_a_run():
    assert current_budget.get() is None and charge("image", MODEL) == 0.0


def test_side_costs_count_towards_the_spending_cap(budget):
    assert not budget.exceeded()

    budget.add_extra("image", 1.0)

    assert budget.exceeded() and "$1" in budget.stop_text()


def test_an_image_made_by_an_agent_is_on_the_runs_bill_and_can_stop_it(own_prices):
    """Through the real loop: the image tool calls its provider, the provider charges the run, and the cap is honoured."""
    own_prices({"image": 0.5})

    async def generate(prompt):
        charge("image", "an-image-model-nobody-has-priced")

        return b"png"

    draw = ModelReply(tool_calls=[ToolCall(id="1", name="generate_image", arguments={"prompt": "a cat"})])
    provider = FakeProvider([draw, draw, draw, ModelReply(message="Three cats.")])
    budget = Budget(MODEL, limit=0.9)

    async def work():
        current_budget.set(budget)
        tools = [generate_image_tool(generate)]

        return await run_with(provider, tools, budget)

    result = asyncio.run(work())

    assert budget.extras == {"image": 1.0} and budget.spent == 1.0
    assert result.stopped_early and result.stop_reason == "budget" and len(result.steps) == 2


async def run_with(provider, tools, budget):
    from app.runtime.loop import run_loop

    return await run_loop(provider, [{"role": "user", "content": "Draw three cats."}], tools, budget=budget)


def test_a_tool_run_on_another_thread_still_charges_the_right_run():
    def slow_tool():
        return str(charge("image", "an-image-model-nobody-has-priced"))

    tool = Tool(name="paint", description="d", parameters={"type": "object", "properties": {}}, function=slow_tool)
    provider = FakeProvider([ModelReply(tool_calls=[ToolCall(id="1", name="paint", arguments={})]), ModelReply(message="ok")])
    budget = Budget(MODEL)

    async def work():
        current_budget.set(budget)

        return await run_with(provider, [tool], budget)

    result = asyncio.run(work())

    assert result.steps[0]["result"] == "0.07" and budget.extras == {"image": 0.07}


def test_the_reply_shows_side_costs_and_counts_them_even_when_the_model_reports_no_tokens(session):
    agent = Agent(name="A", description="", gender="female", model_id=MODEL, voice_id=None, headshot="", system_prompt="x")
    session.add(agent)
    session.commit()
    budget = Budget(MODEL)
    budget.add_extra("image", 0.05, guessed=True)
    budget.add_extra("search", 0.012)

    cost = job_costs.record(session, agent, uuid.uuid4(), AgentResult(text="done"), budget, 1, None)

    assert cost["dollars"] == 0.062 and cost["extras"] == {"image": 0.05, "search": 0.012} and cost["price_is_a_guess"] is True


def test_run_agent_leaves_the_budget_alone_when_nothing_extra_is_bought():
    budget = Budget(MODEL)

    async def work():
        current_budget.set(budget)

        return await run_agent("hi", provider=FakeProvider([ModelReply(message="hello", usage={"input": 10, "cached": 0, "output": 5})]), budget=budget)

    asyncio.run(work())

    assert budget.extras == {} and budget.extra_calls == 0 and budget.requests == 1


# Looking at an agent's headshot is a model request too.

def test_describing_a_headshot_is_charged_to_the_run():
    from app.runtime.agents import describe_appearance

    provider = FakeProvider([ModelReply(message="A woman with red hair.", usage={"input": 900, "cached": 0, "output": 40})])
    budget = Budget(MODEL)

    async def work():
        current_budget.set(budget)

        return await describe_appearance(provider, "base64-portrait")

    assert asyncio.run(work()) == "A woman with red hair."
    assert budget.requests == 1 and budget.spent == pricing.cost_of(pricing.price_for(MODEL), {"input": 900, "cached": 0, "output": 40})


def test_an_image_from_a_model_that_charges_by_the_image_is_charged_its_own_price(tmp_path, monkeypatch):
    monkeypatch.setattr(pricing, "OVERRIDE_FILE", tmp_path / "prices.json")
    budget = Budget("gpt-6.2-astra")
    held = pricing.current_budget.set(budget)

    try:
        assert charge("image", "seedream-5-0-pro-uncensored") == 0.0675 and not budget.estimated  # a known price is not a guess
        assert charge("image", "gemini-nano-banana-2.1", count=2) == 0.12

        (tmp_path / "prices.json").write_text('{"images": {"seedream-5-0-pro-uncensored": 0.05, "my-own-image-model": 0.01}}')
        pricing._files.clear()

        assert charge("image", "seedream-5-0-pro-uncensored") == 0.05 and charge("image", "my-own-image-model") == 0.01
        assert pricing.image_price("an-image-model-nobody-has-priced") is None
    finally:
        pricing.current_budget.reset(held)
        pricing._files.clear()
