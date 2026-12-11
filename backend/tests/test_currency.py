import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app.runtime import currency
from main import app


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setattr(currency, "RATE_FILE", tmp_path / "currency_rate.json")
    monkeypatch.delenv("DISPLAY_CURRENCY", raising=False)
    monkeypatch.delenv("CURRENCY_RATE", raising=False)


def test_costs_are_in_dollars_unless_another_currency_is_asked_for(monkeypatch):
    assert currency.current() == {"code": "USD", "rate": 1.0}

    monkeypatch.setenv("DISPLAY_CURRENCY", "not a currency")

    assert currency.current() == {"code": "USD", "rate": 1.0}


def test_a_fixed_rate_is_used_when_one_is_set(monkeypatch):
    monkeypatch.setenv("DISPLAY_CURRENCY", " gbp ")
    monkeypatch.setenv("CURRENCY_RATE", "0.75")

    assert currency.current() == {"code": "GBP", "rate": 0.75}
    assert not currency.refresh_needed()


def test_with_no_rate_to_hand_costs_stay_in_dollars_rather_than_being_converted_wrongly(monkeypatch):
    monkeypatch.setenv("DISPLAY_CURRENCY", "GBP")
    monkeypatch.setenv("CURRENCY_RATE", "nonsense")

    assert currency.current() == {"code": "USD", "rate": 1.0}

    currency.RATE_FILE.write_text(json.dumps({"code": "EUR", "rate": 0.9}), encoding="utf-8")  # a rate for another currency

    assert currency.current() == {"code": "USD", "rate": 1.0}

    currency.RATE_FILE.write_text("{broken", encoding="utf-8")

    assert currency.current() == {"code": "USD", "rate": 1.0}


def test_a_fetched_rate_is_saved_and_used(monkeypatch):
    monkeypatch.setenv("DISPLAY_CURRENCY", "GBP")
    asked = []

    async def fetch(wanted):
        asked.append(wanted)

        return {"amount": 1.0, "base": "USD", "date": "2026-12-10", "rates": {"GBP": 0.76848}}

    assert asyncio.run(currency.refresh_rate(fetch)) == 0.76848
    assert asked == ["GBP"] and currency.current() == {"code": "GBP", "rate": 0.76848}
    assert not currency.is_stale()


def test_a_failed_fetch_keeps_the_earlier_rate(monkeypatch):
    monkeypatch.setenv("DISPLAY_CURRENCY", "GBP")
    currency.RATE_FILE.write_text(json.dumps({"code": "GBP", "rate": 0.8}), encoding="utf-8")

    async def down(wanted):
        raise RuntimeError("offline")

    async def odd(wanted):
        return {"rates": {"GBP": 0}}

    assert asyncio.run(currency.refresh_rate(down)) is None and asyncio.run(currency.refresh_rate(odd)) is None
    assert currency.current() == {"code": "GBP", "rate": 0.8}


def test_the_rate_is_never_fetched_under_the_tests_or_for_dollars(monkeypatch):
    assert not currency.refresh_needed()

    monkeypatch.setenv("DISPLAY_CURRENCY", "GBP")

    assert not currency.refresh_needed()  # a test is running
    assert currency.is_stale()

    monkeypatch.delenv("PYTEST_CURRENT_TEST")

    assert currency.refresh_needed()


def test_the_route_serves_the_currency(monkeypatch):
    monkeypatch.setenv("DISPLAY_CURRENCY", "GBP")
    monkeypatch.setenv("CURRENCY_RATE", "0.75")

    assert TestClient(app).get("/currency").json() == {"code": "GBP", "rate": 0.75}
