from typing import Literal

from fastapi import APIRouter

from app.evaluation.bench import report, store
from app.evaluation.bench.estimate import estimate
from app.evaluation.bench.suggest import suggest

router = APIRouter()

Size = Literal["small", "medium", "large"]
Kind = Literal["code", "everyday"]


@router.get("/bench/table")
def bench_table():
    """The comparison table, one row per model and reasoning level, from the benchmark runs recorded on this machine."""
    return report.summary(store.load_runs())


@router.get("/bench/suggest")
def bench_suggest(size: Size = "medium", kind: Kind | None = None):
    """The model to use for a job of this size, with what the suggestion rests on and what the job is likely to cost on it."""
    history = store.load_runs()
    found = suggest(history, size, kind)

    if found["pick"]:
        found["estimate"] = estimate(history, found["pick"]["model"], size, kind, level=found["pick"]["reasoning"])

    return found


@router.get("/bench/estimate")
def bench_estimate(model: str, size: Size = "medium", kind: Kind | None = None):
    return estimate(store.load_runs(), model, size, kind)
