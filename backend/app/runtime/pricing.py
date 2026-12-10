import asyncio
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
    """Three numbers, or a dict with input, cached and output, as a tuple. None if it is not usable."""
    try:
        if isinstance(value, dict):
            value = (value["input"], value.get("cached", value["input"]), value["output"])

        fresh, cached, output = (float(number) for number in value)
    except (KeyError, TypeError, ValueError):
        return None

    return (fresh, cached, output) if min(fresh, cached, output) >= 0 else None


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


def lookup(model_id, today=None):
    """(prices, where they came from) for a model, or None if nobody has a price for it."""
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
    fresh, cached, output = prices
    cached_tokens = min(usage.get("cached", 0), usage.get("input", 0))
    new_tokens = usage.get("input", 0) - cached_tokens

    written = min(usage.get("written", 0), usage.get("input", 0) - cached_tokens)  # writing to a cache costs a quarter more than plain input

    return (new_tokens * fresh + written * fresh * 0.25 + cached_tokens * cached + usage.get("output", 0) * output) / 1_000_000


class Budget:
    """Adds up what a run costs as it goes, and says when it has spent its limit. With no limit it only measures.
    A model with no known price is costed at a high default, so a limit still works and is never silently skipped."""

    def __init__(self, model_id, limit=None):
        self.model_id = model_id
        found = lookup(model_id)
        self.estimated = found is None
        self.prices = fallback_price() if found is None else found[0]
        self.limit = limit
        self.spent = 0.0
        self.requests = 0

    def add(self, usage):
        if not usage:
            return

        self.spent += cost_of(self.prices, usage)
        self.requests += 1

    def exceeded(self):
        return self.limit is not None and self.spent >= self.limit

    def stop_text(self):
        return (
            f"Stopped: the run reached its spending limit of ${self.limit:g} (about ${self.spent:.2f} spent). "
            "Resume it to carry on with a fresh limit, or raise JOB_BUDGET_DOLLARS in .env."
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