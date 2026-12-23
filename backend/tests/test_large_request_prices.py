"""Some models charge more for a whole request once its input passes a size. A long job spends most of its time above
that size, so a bill that ignores it reads low exactly when the money is biggest."""
import json

import pytest

from app.runtime import pricing
from app.runtime.pricing import Budget, as_prices, cost_of, trim

LISTED = {
    "big-model": {
        "mode": "chat", "input_cost_per_token": 2e-06, "output_cost_per_token": 12e-06, "cache_read_input_token_cost": 0.2e-06,
        "input_cost_per_token_above_200k_tokens": 4e-06, "output_cost_per_token_above_200k_tokens": 18e-06, "cache_read_input_token_cost_above_200k_tokens": 0.4e-06,
    },
    "flat-model": {"mode": "chat", "input_cost_per_token": 1e-06, "output_cost_per_token": 5e-06},
    "half-listed": {"mode": "chat", "input_cost_per_token": 3e-06, "output_cost_per_token": 15e-06, "cache_read_input_token_cost": 0.3e-06, "input_cost_per_token_above_128k_tokens": 6e-06},
}


def test_the_dearer_price_is_kept_from_the_public_list():
    table = trim(LISTED)

    assert table["big-model"] == [2.0, 0.2, 12.0, 200_000, 4.0, 0.4, 18.0]
    assert table["flat-model"] == [1.0, 1.0, 5.0]


def test_what_the_list_leaves_out_of_a_dearer_price_is_filled_in_sensibly():
    # The size is whatever the list says. Cached input goes up by as much as new input did, and output stays as it was
    assert trim(LISTED)["half-listed"] == [3.0, 0.3, 15.0, 128_000, 6.0, 0.6, 15.0]


def test_a_request_under_the_size_costs_what_it_always_did():
    prices = as_prices(trim(LISTED)["big-model"])
    usage = {"input": 200_000, "cached": 50_000, "output": 1_000}

    assert cost_of(prices, usage) == pytest.approx((150_000 * 2.0 + 50_000 * 0.2 + 1_000 * 12.0) / 1e6)
    assert cost_of(prices, usage) == cost_of(prices[:3], usage)


def test_a_request_over_the_size_is_charged_the_dearer_price_for_all_of_it():
    prices = as_prices(trim(LISTED)["big-model"])
    usage = {"input": 300_000, "cached": 250_000, "output": 2_000}

    assert cost_of(prices, usage) == pytest.approx((50_000 * 4.0 + 250_000 * 0.4 + 2_000 * 18.0) / 1e6)
    assert cost_of(prices, usage) > cost_of(prices[:3], usage) * 1.5  # what the bill used to leave out


def test_a_long_job_is_billed_request_by_request(tmp_path, monkeypatch):
    monkeypatch.setattr(pricing, "CACHE_FILE", tmp_path / "model_prices.json")
    monkeypatch.setattr(pricing, "OVERRIDE_FILE", tmp_path / "prices.json")
    (tmp_path / "model_prices.json").write_text(json.dumps(trim(LISTED)), encoding="utf-8")
    budget = Budget("big-model")

    budget.add({"input": 100_000, "cached": 0, "output": 0})  # early in the job, a small request
    budget.add({"input": 400_000, "cached": 0, "output": 0})  # later, with a long history behind it

    assert budget.spent == pytest.approx(100_000 * 2.0 / 1e6 + 400_000 * 4.0 / 1e6)


def test_your_own_price_can_have_a_dearer_step_too(tmp_path, monkeypatch):
    monkeypatch.setattr(pricing, "CACHE_FILE", tmp_path / "model_prices.json")
    monkeypatch.setattr(pricing, "OVERRIDE_FILE", tmp_path / "prices.json")
    (tmp_path / "prices.json").write_text(json.dumps({
        "mine": {"input": 1, "cached": 0.1, "output": 4, "above": {"tokens": 50_000, "input": 2, "output": 6}},
        "plain": [1, 0.1, 4],
    }), encoding="utf-8")

    assert pricing.price_for("mine") == (1.0, 0.1, 4.0, 50_000.0, 2.0, 2.0, 6.0)
    assert pricing.price_for("plain") == (1.0, 0.1, 4.0)


@pytest.mark.parametrize("value", [[1, 2], [1, 2, 3, 4], [1, 2, 3, 200_000, 4, 5], [1, 2, 3, 200_000, -4, 5, 6], {"input": 1, "output": 2, "above": {"input": 3}}])
def test_a_price_that_makes_no_sense_is_not_used(value):
    assert as_prices(value) is None


def test_a_dearer_step_at_no_size_at_all_is_just_the_plain_price():
    assert as_prices([1, 0.1, 4, 0, 2, 0.2, 6]) == (1.0, 0.1, 4.0)
