import json
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[3]
RUNS_FILE = BACKEND / "bench_runs.jsonl"  # one line per benchmark run, added to and never rewritten
BASELINE_FILE = BACKEND / "bench_baseline.json"  # the results to beat, saved on purpose with the baseline command


def load_runs(path=None):
    """Every recorded run, oldest first. A line that cannot be read is skipped, so one bad line never loses the rest."""
    path = Path(path or RUNS_FILE)

    if not path.is_file():
        return []

    runs = []

    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue

        if isinstance(record, dict) and "task" in record and "model" in record:
            runs.append(record)

    return runs


def save_run(record, path=None):
    path = Path(path or RUNS_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)

    with open(path, "a", encoding="utf-8", newline="\n") as file:
        file.write(json.dumps(record) + "\n")


def load_baseline(path=None):
    path = Path(path or BASELINE_FILE)

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}

    return data if isinstance(data, dict) else {}


def save_baseline(baseline, path=None):
    Path(path or BASELINE_FILE).write_text(json.dumps(baseline, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def solo(history):
    """The runs made by one agent working alone. The tables, the estimates and the suggestion are about these."""
    return [run for run in history if run.get("mode") != "team"]


def team(history):
    """The runs made with a lead, builders and a checker."""
    return [run for run in history if run.get("mode") == "team"]
