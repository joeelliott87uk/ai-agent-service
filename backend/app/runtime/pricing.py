import asyncio
import contextvars
import json
import logging
import os
import re
import time
from datetime import date
from pathlib import Path

import httpx

LOG = logging.getLogger("uvicorn.error")

BACKEND = Path(__file__).resolve().parents[2]
CACHE_FILE = BACKEND / "model_prices.json"  # the public price list, downloaded and trimmed. Safe to delete: it comes back
OVERRIDE_FILE = BACKEND / "prices.json"  # your own prices. They win over everything else. Optional
PRICE_LIST_URL = os.getenv(
    "PRICE_LIST_URL", "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json",
)
REFRESH_SECONDS = 24 * 60 * 60
RETRY_SECONDS = 6 * 60 * 60
PROVIDER_PREFIXES = ("openai/", "gemini/", "anthropic/", "xai/", "mistral/", "deepseek/")
DATED = re.compile(r"(-\d{4}-\d{2}-\d{2}|-\d{8}|-latest|-preview(-[\w.]+)?)$")

# Dollars per million tokens: new input, input that came from the provider's cache, and output (which includes thinking).
# This is only the last resort, for when the downloaded list is missing and has not yet been fetched.
BUILT_IN = {
    "gpt-6.2-astra": (8.00, 0.40, 40.00),
    "gpt-6.2-sol": (2.00, 0.10, 10.00),
    "gemini-3.8-flash": (0.75, 0.075, 3.75),
    "gemini-3.7-flash": (0.75, 0.075, 3.75),
}

# Prices that change on a known date. If the downloaded list has not caught up by then, the new price is used anyway.
PRICE_RISES = {
    "gemini-3.8-flash": (date(2027, 1, 1), (1.50, 0.15, 7.50)),
    "gemini-3.7-flash": (date(2027, 1, 1), (1.50, 0.15, 7.50)),
}

_files = {}  # path -> (modified time, contents), so a file is only read again when it changes


def read_json(path):
    try:
        stamp = path.stat().st_mtime
    except OSError:
        return {}

    cached = _files.get(path)

    if cached and cached[0] == stamp:
        return cached[1]

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        data = data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        LOG.warning("Could not read %s, so it is ignored.", path.name)
        data = {}

    _files[path] = (stamp, data)

    return data


def as_prices(value):
    """Three numbers, or a dict with input, cached and output, as a tuple. None if it is not usable.

    Some models charge more for a whole request once its input passes a size (Google and Anthropic both do past 200,000
    tokens). Such a price is seven numbers: the three, then the size in tokens, then the three that apply above it. As a
    dict it has "above": {"tokens": 200000, "input": .., "cached": .., "output": ..}."""
    try:
        if isinstance(value, dict):
            over = value.get("above")
            value = (value["input"], value.get("cached", value["input"]), value["output"])

            if isinstance(over, dict):
                value += (over["tokens"], over["input"], over.get("cached", over["input"]), over["output"])

        numbers = tuple(float(number) for number in value)
    except (KeyError, TypeError, ValueError):
        return None

    if len(numbers) not in (3, 7) or min(numbers) < 0:
        return None

    return numbers if len(numbers) == 3 or numbers[3] > 0 else numbers[:3]


ABOVE = re.compile(r"^input_cost_per_token_above_(\d+)k_tokens$")


def above(entry, prices):
    """The dearer prices a model charges for a large request, from the public list: (size in tokens, input, cached,
    output), each per million. None when it charges the same whatever the size."""
    sizes = sorted(int(found.group(1)) for found in map(ABOVE.match, entry) if found and isinstance(entry[found.group(0)], (int, float)))

    if not sizes:
        return None

    size = sizes[0]  # the first step up. A second step, which no listed model has today, would be priced at the first
    fresh = entry[f"input_cost_per_token_above_{size}k_tokens"] * 1e6
    cached = entry.get(f"cache_read_input_token_cost_above_{size}k_tokens")
    output = entry.get(f"output_cost_per_token_above_{size}k_tokens")
    ratio = fresh / prices[0] if prices[0] else 1

    return [
        size * 1000, round(fresh, 6),
        round(cached * 1e6 if isinstance(cached, (int, float)) else prices[1] * ratio, 6),
        round(output * 1e6 if isinstance(output, (int, float)) else prices[2], 6),
    ]


def trim(raw):
    """What is needed from the public list: for each chat model, its price per million tokens. Names that belong to a
    reseller, a region or a cloud are left out, so the figure is the maker's own price."""
    found = {}
    prefixed = {}

    for key, entry in raw.items():
        if not isinstance(entry, dict) or entry.get("mode") not in ("chat", "responses"):
            continue

        fresh, output = entry.get("input_cost_per_token"), entry.get("output_cost_per_token")

        if not isinstance(fresh, (int, float)) or not isinstance(output, (int, float)):
            continue

        cached = entry.get("cache_read_input_token_cost")
        prices = [round(fresh * 1e6, 6), round((cached if isinstance(cached, (int, float)) else fresh) * 1e6, 6), round(output * 1e6, 6)]
        prices += above(entry, prices) or []
        prefix = next((p for p in PROVIDER_PREFIXES if key.startswith(p)), None)

        if prefix:
            prefixed.setdefault(key[len(prefix):], prices)
        elif "/" not in key:
            found[key] = prices

    for name, prices in prefixed.items():
        found.setdefault(name, prices)

    return found


def find(table, model_id):
    """The entry for a model id. Exact first, then the same name without a date or 'latest' on the end, then the longest
    listed name it starts with, so a new dated version of a known model is still priced."""
    model_id = model_id or ""

    if model_id in table:
        return model_id

    plain = DATED.sub("", model_id)

    if plain in table:
        return plain

    return max((name for name in table if model_id.startswith(name + "-")), key=len, default=None)


ON_A_PLAN = "your-plan:"  # how a model is named when it is one of the owner's own tools, run on their plan with it


def lookup(model_id, today=None):
    """(prices, where they came from) for a model, or None if nobody has a price for it."""
    if str(model_id or "").startswith(ON_A_PLAN):
        return (0.0, 0.0, 0.0), "your own plan"  # a tool the owner is signed in to: each request is covered by their plan with it, and nothing is charged here

    today = today or date.today()
    mine = {name: as_prices(value) for name, value in read_json(OVERRIDE_FILE).items()}
    name = find({k: v for k, v in mine.items() if v}, model_id)

    if name:
        return mine[name], "prices.json"

    for source, table in (("the price list", read_json(CACHE_FILE)), ("the built-in table", BUILT_IN)):
        name = find(table, model_id)
        prices = as_prices(table.get(name)) if name else None

        if prices is None:
            continue

        rise = PRICE_RISES.get(name)

        if rise and today >= rise[0] and prices[0] < rise[1][0]:
            return rise[1], "the built-in table"

        return prices, source

    return None


def price_for(model_id, today=None):
    found = lookup(model_id, today)

    return found[0] if found else None


def fallback_price():
    """What to assume for a model nobody has a price for. High on purpose, so a spending limit errs towards stopping early."""
    return as_prices((os.getenv("DEFAULT_PRICE_PER_MILLION") or "8,0.8,40").split(",")) or (8.0, 0.8, 40.0)


def cost_of(prices, usage):
    """The dollars one model request cost, from the token counts the provider reported."""
    fresh, cached, output = prices[:3]

    if len(prices) == 7 and usage.get("input", 0) > prices[3]:  # a request this large is charged at the dearer price, all of it
        fresh, cached, output = prices[4:]

    cached_tokens = min(usage.get("cached", 0), usage.get("input", 0))
    new_tokens = usage.get("input", 0) - cached_tokens

    written = min(usage.get("written", 0), usage.get("input", 0) - cached_tokens)  # writing to a cache costs a quarter more than plain input

    return (new_tokens * fresh + written * fresh * 0.25 + cached_tokens * cached + usage.get("output", 0) * output) / 1_000_000


# What a tool's own paid request costs, in dollars each, kept here beside the model prices. An image is priced from its
# token counts when the image model has a token price, and at this flat price when it does not. A web search costs this
# fee on top of the tokens it used. To change one, put {"tools": {"image": 0.04}} in prices.json
TOOL_PRICES = {
    "image": 0.07,  # an image from a model nobody has a price for. High on purpose, like the model fallback, and marked as a guess
    "search": 0.01,
}

# What one image costs from a model that charges by the image, in dollars. The first is Sogni's published price, the
# second what the Google account was charged per image on 11 Dec 2026. To change or add one, put
# {"images": {"the-model-id": 0.05}} in prices.json
IMAGE_PRICES = {
    "seedream-5-0-pro-uncensored": 0.0675,
    "gemini-nano-banana-2.1": 0.06,
}


def image_price(model_id):
    """What one image from this model costs, when it is known. None when it is not."""
    mine = read_json(OVERRIDE_FILE).get("images")
    value = mine.get(model_id) if isinstance(mine, dict) else None

    if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
        return float(value)

    return IMAGE_PRICES.get(model_id)


def tool_price(kind):
    mine = read_json(OVERRIDE_FILE).get("tools")
    value = mine.get(kind) if isinstance(mine, dict) else None

    if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
        return float(value)

    return TOOL_PRICES.get(kind, 0.0)


# The run whose money is being counted. A tool that makes its own paid request (an image, a web search, and later voice
# and video) charges it here, so nothing an agent does is left off the bill
current_budget = contextvars.ContextVar("current_budget", default=None)


def usage_from(response):
    """Token counts from a provider's response, whichever of the usual shapes it has. None when it reports none."""
    usage = getattr(response, "usage", None)
    names = ("input_tokens", "output_tokens", None)

    if usage is None:
        usage, names = getattr(response, "usage_metadata", None), ("prompt_token_count", "candidates_token_count", "cached_content_token_count")

    if usage is None:
        return None

    def count(name):
        value = getattr(usage, name, 0) if name else 0

        return value if isinstance(value, int) and value > 0 else 0

    found = {"input": count(names[0]), "cached": count(names[2]), "output": count(names[1])}

    return found if found["input"] or found["output"] else None


def charge(kind, model_id, response=None, count=1):
    """Adds what one side request cost to the run in progress, and returns the dollars. An image is priced from its token
    counts when the image model has a price, and otherwise at a flat price per image. A web search is the model's tokens
    plus the provider's fee per search. Outside a run (a headshot made from the agent form) nothing is charged."""
    budget = current_budget.get()

    if budget is None:
        return 0.0

    usage = usage_from(response) if response is not None else None
    prices = price_for(model_id)
    guessed = False

    if kind == "image":
        known = image_price(model_id)

        if usage and prices:
            dollars = cost_of(prices, usage)
        elif known is not None:
            dollars = known * count
        else:
            dollars, guessed = tool_price("image") * count, True
    else:
        tokens = cost_of(prices or fallback_price(), usage) if usage else 0.0
        dollars, guessed = tokens + tool_price("search") * count, prices is None

    budget.add_extra(kind, dollars, guessed)

    return dollars


class Budget:
    """Adds up what a run costs as it goes, and says when it has spent its limit. With no limit it only measures.
    A model with no known price is costed at a high default, so a limit still works and is never silently skipped."""

    def __init__(self, model_id, limit=None):
        self.model_id = model_id
        found = lookup(model_id)
        self.estimated = found is None
        self.prices = fallback_price() if found is None else found[0]
        self.limit = limit
        self.ask_every = None  # the owner is asked before the job carries on each time it has spent this much more. None or 0 means never
        self.asked_at = 0.0  # what the job had spent when the owner last said carry on
        self.spent = 0.0
        self.carried = 0.0  # what the job had already spent before it was carried on. It counts towards the limit, and is billed on its own earlier lines
        self.amount = limit  # the budget as the owner set it. The limit moves on by this much each time a job that reached it is carried on
        self.requests = 0
        self.extras = {}  # what images, web searches and other side requests cost, by kind. It is part of spent
        self.extra_calls = 0
        self.on_spend = None  # called after every charge, so the bill can be saved as it grows and survives a crash

    def add(self, usage):
        if not usage:
            return

        self.spent += cost_of(self.prices, usage)
        self.requests += 1
        self.told(usage)

    def add_extra(self, kind, dollars, guessed=False):
        self.spent += dollars
        self.extras[kind] = self.extras.get(kind, 0.0) + dollars
        self.extra_calls += 1
        self.estimated = self.estimated or guessed
        self.told(None)

    def told(self, usage):
        if self.on_spend is not None:
            try:
                self.on_spend(usage)
            except Exception:
                LOG.exception("Could not save what a run has spent so far")

    @property
    def total(self):
        """Everything the job has spent, before and since it was last carried on."""
        return self.carried + self.spent

    def carry(self, earlier):
        """A job that is carried on keeps what it has spent. One that was stopped or cut off has only what was left of its
        budget. One that had reached its budget is given the same amount again, on top of what it has spent."""
        self.carried = max(float(earlier or 0), 0.0)

        if self.amount:
            self.limit = self.amount * (int(self.carried // self.amount) + 1)

    def exceeded(self):
        return self.limit is not None and self.total >= self.limit

    def check_due(self):
        """True when the job has spent another whole amount the owner asked to be consulted about."""
        return bool(self.ask_every) and self.spent >= self.asked_at + self.ask_every

    def check_passed(self):
        self.asked_at = self.spent

    def stop_text(self):
        return (
            f"Stopped: the job reached its budget of ${self.limit:g} (about ${self.total:.2f} spent{f', ${self.spent:.2f} of it since it was carried on' if self.carried else ''}). "
            "Nothing more is spent until you say so. Resume it to carry on with the same amount again. The amount is the job budget in the settings."
        )

    def report(self, name):
        if not self.requests:
            LOG.info(
                "%s cost not shown: %s did not report token counts, so a spending limit cannot work for it. The step and time limits still do.",
                name, self.model_id,
            )
        elif self.estimated:
            LOG.info(
                "%s cost roughly $%.2f over %d model calls (an estimate: no price is known for %s, so a high default was used. "
                "Put its price in prices.json.)", name, self.spent, self.requests, self.model_id,
            )
        else:
            LOG.info("%s cost about $%.2f over %d model calls", name, self.spent, self.requests)


# --- keeping the price list up to date ---


def refresh_enabled():
    """Off when told to be, and always off under the tests, which must never call out."""
    return os.getenv("PRICE_REFRESH", "on").strip().lower() not in ("off", "0", "false", "no") and "PYTEST_CURRENT_TEST" not in os.environ


def is_stale():
    try:
        return time.time() - CACHE_FILE.stat().st_mtime > REFRESH_SECONDS
    except OSError:
        return True


async def download_price_list():
    async with httpx.AsyncClient(timeout=60, follow_redirects=True) as http:
        response = await http.get(PRICE_LIST_URL)
        response.raise_for_status()

        return response.json()


async def refresh_prices(fetch=download_price_list):
    """Downloads the public price list and keeps the part that is needed. Returns how many models it holds, or None if
    it could not. A failure never removes what is already there."""
    try:
        table = trim(await fetch())

        if not table:
            raise ValueError("the price list had no usable prices")

        temporary = CACHE_FILE.with_suffix(".tmp")
        temporary.write_text(json.dumps(table), encoding="utf-8")
        os.replace(temporary, CACHE_FILE)
        _files.pop(CACHE_FILE, None)
    except Exception as error:
        LOG.warning("Could not update the model price list (%s). The earlier one, or the built-in table, is used.", error)

        return None

    return len(table)


async def price_refresh_loop():
    """Keeps the price list fresh, so prices for new models arrive without anyone editing code."""
    if not refresh_enabled():
        return

    while True:
        wait = REFRESH_SECONDS

        if is_stale():
            count = await refresh_prices()
            wait = REFRESH_SECONDS if count else RETRY_SECONDS

            if count:
                LOG.info("Model price list updated: %d models.", count)

        await asyncio.sleep(wait)
