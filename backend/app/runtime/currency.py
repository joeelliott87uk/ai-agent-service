"""The currency costs are shown in. Model prices are in US dollars, so every cost is kept in dollars and only converted
for display. Set DISPLAY_CURRENCY in .env (for example GBP). The exchange rate is fetched once a day from a public
source, or fixed with CURRENCY_RATE. With no rate to hand, costs are shown in dollars rather than converted wrongly."""
import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path

import httpx

LOG = logging.getLogger("uvicorn.error")

BACKEND = Path(__file__).resolve().parents[2]
RATE_FILE = BACKEND / "currency_rate.json"  # the last rate fetched. Safe to delete: it comes back
RATE_URL = os.getenv("CURRENCY_RATE_URL", "https://api.frankfurter.dev/v1/latest")
REFRESH_SECONDS = 24 * 60 * 60
RETRY_SECONDS = 60 * 60
DOLLARS = {"code": "USD", "rate": 1.0}


def code():
    wanted = (os.getenv("DISPLAY_CURRENCY") or "USD").strip().upper()

    return wanted if re.fullmatch(r"[A-Z]{3}", wanted) else "USD"


def fixed_rate():
    try:
        rate = float(os.getenv("CURRENCY_RATE") or 0)
    except ValueError:
        return None

    return rate if rate > 0 else None


def saved_rate(wanted):
    try:
        data = json.loads(RATE_FILE.read_text(encoding="utf-8"))
        rate = float(data["rate"])
    except (OSError, ValueError, KeyError, TypeError):
        return None

    return rate if data.get("code") == wanted and rate > 0 else None


def current():
    """The currency to show costs in and how many of it one dollar buys."""
    wanted = code()

    if wanted == "USD":
        return dict(DOLLARS)

    rate = fixed_rate() or saved_rate(wanted)

    return {"code": wanted, "rate": rate} if rate else dict(DOLLARS)


async def download_rate(wanted):
    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as http:
        response = await http.get(RATE_URL, params={"from": "USD", "to": wanted})
        response.raise_for_status()

        return response.json()


async def refresh_rate(fetch=download_rate):
    """Fetches today's rate and saves it. Returns the rate, or None if it could not. A failure keeps the earlier rate."""
    wanted = code()

    try:
        rate = float((await fetch(wanted))["rates"][wanted])

        if rate <= 0:
            raise ValueError("the rate was not a positive number")

        temporary = RATE_FILE.with_suffix(".tmp")
        temporary.write_text(json.dumps({"code": wanted, "rate": rate}), encoding="utf-8")
        os.replace(temporary, RATE_FILE)
    except Exception as error:
        LOG.warning("Could not update the %s exchange rate (%s). The earlier rate is used, or dollars if there is none.", wanted, error)

        return None

    return rate


def refresh_needed():
    """Only when another currency is wanted and its rate is not fixed. Never under the tests, which must not call out."""
    return code() != "USD" and fixed_rate() is None and "PYTEST_CURRENT_TEST" not in os.environ


def is_stale():
    try:
        return saved_rate(code()) is None or time.time() - RATE_FILE.stat().st_mtime > REFRESH_SECONDS
    except OSError:
        return True


async def currency_refresh_loop():
    if not refresh_needed():
        return

    while True:
        wait = REFRESH_SECONDS

        if is_stale():
            wait = REFRESH_SECONDS if await refresh_rate() else RETRY_SECONDS

        await asyncio.sleep(wait)
