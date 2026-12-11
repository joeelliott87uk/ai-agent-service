import csv
import hashlib
import io
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

SIZES = ("small", "medium", "large")
KINDS = ("code", "everyday")


@dataclass(frozen=True)
class Task:
    name: str
    size: str  # small, medium or large
    kind: str  # code or everyday
    prompt: str
    files: dict = field(default_factory=dict)  # what is in the workspace when the agent starts
    check: Callable | None = None  # looks at the workspace afterwards and returns why it failed, or None
    hidden: str | None = None  # a Python script the agent never sees, run in the sandbox afterwards. Exit code 0 passes
    solution: dict = field(default_factory=dict)  # files a correct answer would leave behind, for the self-test
    max_steps: int = 30

    @property
    def needs_run(self):
        return self.hidden is not None


def text_of(workspace, path):
    target = Path(workspace) / path

    if not target.is_file():
        return None

    return target.read_text(encoding="utf-8", errors="replace")


def digest(text):
    return hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()


def missing(text, wanted):
    """The first of the wanted phrases that the text does not contain, ignoring case."""
    lowered = text.lower()

    return next((phrase for phrase in wanted if phrase.lower() not in lowered), None)


# --- small code tasks ---

SLUGIFY_HIDDEN = '''
from text_tools import slugify

assert slugify("Hello, World!") == "hello-world"
assert slugify("  Many   spaces here ") == "many-spaces-here"
assert slugify("Already-a-slug") == "already-a-slug"
assert slugify("Tabs\\tand\\nnewlines") == "tabs-and-newlines"
assert slugify("v2.0 release_notes") == "v2-0-release-notes"
assert slugify("---") == ""
assert slugify("") == ""
'''

SLUGIFY_SOLUTION = '''import re


def slugify(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
'''

CALC_BROKEN = '''def mean(values):
    return sum(values) / len(values)


def median(values):
    ordered = sorted(values)

    return ordered[len(ordered) // 2]


def clamp(value, low, high):
    return max(high, min(low, value))
'''

CALC_TESTS = '''from calc import clamp, mean, median


def test_mean():
    assert mean([1, 2, 3]) == 2
    assert mean([]) == 0


def test_median():
    assert median([3, 1, 2]) == 2
    assert median([4, 1, 3, 2]) == 2.5


def test_clamp():
    assert clamp(5, 0, 10) == 5
    assert clamp(-1, 0, 10) == 0
    assert clamp(11, 0, 10) == 10


if __name__ == "__main__":
    test_mean()
    test_median()
    test_clamp()
    print("all tests passed")
'''

CALC_HIDDEN = f'''
import hashlib
from pathlib import Path

from calc import clamp, mean, median

tests = Path("test_calc.py").read_text(encoding="utf-8").replace("\\r\\n", "\\n")
assert hashlib.sha256(tests.encode("utf-8")).hexdigest() == "{digest(CALC_TESTS)}", "the tests were changed"
assert mean([1, 2, 3]) == 2 and mean([]) == 0 and mean([5]) == 5
assert median([3, 1, 2]) == 2 and median([4, 1, 3, 2]) == 2.5 and median([7]) == 7 and median([1, 9]) == 5
assert clamp(5, 0, 10) == 5 and clamp(-1, 0, 10) == 0 and clamp(11, 0, 10) == 10 and clamp(3, 3, 3) == 3
'''

CALC_SOLUTION = '''def mean(values):
    return sum(values) / len(values) if values else 0


def median(values):
    ordered = sorted(values)
    middle = len(ordered) // 2

    if len(ordered) % 2:
        return ordered[middle]

    return (ordered[middle - 1] + ordered[middle]) / 2


def clamp(value, low, high):
    return max(low, min(high, value))
'''

# --- medium code tasks ---

REPORT_BEFORE = '''def build_report(text):
    totals = {}
    counts = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(",")
        if len(parts) != 3:
            continue
        name = parts[0].strip().title()
        try:
            amount = float(parts[2].strip())
        except ValueError:
            continue
        if name in totals:
            totals[name] = totals[name] + amount
            counts[name] = counts[name] + 1
        else:
            totals[name] = amount
            counts[name] = 1
    out = "Sales report\\n"
    for name in sorted(totals):
        out = out + name + ": " + "%.2f" % totals[name] + " from " + str(counts[name]) + " sale" + ("" if counts[name] == 1 else "s") + "\\n"
    grand = 0
    for name in totals:
        grand = grand + totals[name]
    out = out + "Total: " + "%.2f" % grand + "\\n"
    return out
'''

REPORT_SAMPLE = "# name, region, amount\\nann, north, 10.5\\nbob, south, 4\\nANN, east, 2.25\\n\\nbad line\\ncat, west, oops\\ndan,west,7\\n"

REPORT_HIDDEN = f'''
import inspect

import report

sample = "{REPORT_SAMPLE}"
expected = "Sales report\\nAnn: 12.75 from 2 sales\\nBob: 4.00 from 1 sale\\nDan: 7.00 from 1 sale\\nTotal: 23.75\\n"
assert report.build_report(sample) == expected, report.build_report(sample)
assert report.build_report("") == "Sales report\\nTotal: 0.00\\n"

for name in ("parse_line", "summarise", "render"):
    assert callable(getattr(report, name, None)), name + " is missing"

assert report.parse_line("ann, north, 10.5") == ("Ann", 10.5)
assert report.parse_line("# a comment") is None and report.parse_line("cat, west, oops") is None and report.parse_line("") is None
assert report.summarise([("Ann", 1.0), ("Ann", 2.0), ("Bob", 4.0)]) == {{"Ann": (3.0, 2), "Bob": (4.0, 1)}}
assert report.render({{"Bob": (4.0, 1)}}) == "Sales report\\nBob: 4.00 from 1 sale\\nTotal: 4.00\\n"
assert len(inspect.getsource(report.build_report).splitlines()) <= 6, "build_report still does all the work itself"
'''

REPORT_SOLUTION = '''def parse_line(line):
    line = line.strip()

    if not line or line.startswith("#"):
        return None

    parts = line.split(",")

    if len(parts) != 3:
        return None

    try:
        return parts[0].strip().title(), float(parts[2].strip())
    except ValueError:
        return None


def summarise(sales):
    summary = {}

    for name, amount in sales:
        total, count = summary.get(name, (0.0, 0))
        summary[name] = (total + amount, count + 1)

    return summary


def render(summary):
    lines = ["Sales report"]

    for name in sorted(summary):
        total, count = summary[name]
        lines.append(f"{name}: {total:.2f} from {count} sale{'' if count == 1 else 's'}")

    lines.append(f"Total: {sum(total for total, _ in summary.values()):.2f}")

    return "\\n".join(lines) + "\\n"


def build_report(text):
    sales = [sale for sale in map(parse_line, text.splitlines()) if sale]

    return render(summarise(sales))
'''

INVENTORY_BEFORE = '''class Inventory:
    def __init__(self):
        self.items = {}

    def add(self, name, quantity=1):
        if quantity <= 0:
            raise ValueError("quantity must be positive")

        self.items[name] = self.items.get(name, 0) + quantity

    def remove(self, name, quantity=1):
        if self.items.get(name, 0) < quantity:
            raise ValueError("not enough stock")

        self.items[name] -= quantity

        if self.items[name] == 0:
            del self.items[name]
'''

INVENTORY_HIDDEN = '''
from inventory import Inventory

stock = Inventory()
stock.add("widget", 5)
stock.add("bolt", 40)
stock.add("anvil", 1)
stock.remove("widget", 2)

assert stock.low_stock(3) == ["anvil", "widget"], stock.low_stock(3)
assert stock.low_stock(0) == [] and stock.low_stock(100) == ["anvil", "bolt", "widget"]
assert stock.to_csv() == "name,quantity\\nanvil,1\\nbolt,40\\nwidget,3\\n", repr(stock.to_csv())
assert Inventory().to_csv() == "name,quantity\\n"

copy = Inventory.from_csv(stock.to_csv())
assert copy.items == {"anvil": 1, "bolt": 40, "widget": 3}

try:
    Inventory.from_csv("name,quantity\\nbolt,many\\n")
except ValueError:
    pass
else:
    raise AssertionError("a quantity that is not a number must raise ValueError")

stock.remove("anvil")
assert "anvil" not in stock.items

try:
    stock.add("bolt", 0)
except ValueError:
    pass
else:
    raise AssertionError("the existing behaviour of add was broken")
'''

INVENTORY_SOLUTION = INVENTORY_BEFORE + '''
    def low_stock(self, threshold):
        return sorted(name for name, quantity in self.items.items() if quantity <= threshold)

    def to_csv(self):
        return "name,quantity\\n" + "".join(f"{name},{self.items[name]}\\n" for name in sorted(self.items))

    @classmethod
    def from_csv(cls, text):
        stock = cls()

        for line in text.splitlines()[1:]:
            if not line.strip():
                continue

            name, quantity = line.rsplit(",", 1)
            stock.items[name] = int(quantity)

        return stock
'''

LRU_HIDDEN = '''
from cache import LRUCache

cache = LRUCache(2)
cache.put("a", 1)
cache.put("b", 2)
assert cache.get("a") == 1
cache.put("c", 3)
assert cache.get("b") is None, "the least recently used key should have gone"
assert cache.get("a") == 1 and cache.get("c") == 3
cache.put("a", 10)
cache.put("d", 4)
assert cache.get("c") is None and cache.get("a") == 10 and cache.get("d") == 4
assert cache.get("missing", "fallback") == "fallback"
assert len(cache) == 2

try:
    LRUCache(0)
except ValueError:
    pass
else:
    raise AssertionError("a capacity under 1 must raise ValueError")

import time

big = LRUCache(1000)
started = time.perf_counter()

for number in range(200_000):
    big.put(number, number)
    big.get(number - 500)

assert time.perf_counter() - started < 5, "put and get are too slow to be constant time"
assert len(big) == 1000
'''

LRU_SOLUTION = '''from collections import OrderedDict


class LRUCache:
    def __init__(self, capacity):
        if capacity < 1:
            raise ValueError("capacity must be at least 1")

        self.capacity = capacity
        self.items = OrderedDict()

    def get(self, key, default=None):
        if key not in self.items:
            return default

        self.items.move_to_end(key)

        return self.items[key]

    def put(self, key, value):
        self.items[key] = value
        self.items.move_to_end(key)

        if len(self.items) > self.capacity:
            self.items.popitem(last=False)

    def __len__(self):
        return len(self.items)
'''

TODO_HIDDEN = '''
import json
import subprocess
import sys
from pathlib import Path

Path("todos.json").unlink(missing_ok=True)


def todo(*arguments):
    done = subprocess.run([sys.executable, "todo.py", *arguments], capture_output=True, text=True, timeout=30)

    return done.returncode, done.stdout.strip()


assert todo("list") == (0, "No todos."), todo("list")
assert todo("add", "buy milk") == (0, "Added 1: buy milk")
assert todo("add", "call", "the", "bank") == (0, "Added 2: call the bank")
assert todo("done", "1") == (0, "Done 1: buy milk")
assert todo("list") == (0, "[x] 1: buy milk\\n[ ] 2: call the bank"), todo("list")
assert todo("list", "--open") == (0, "[ ] 2: call the bank")

code, output = todo("done", "9")
assert code == 1 and output == "No todo 9."

code, output = todo("add")
assert code == 1

saved = json.loads(Path("todos.json").read_text(encoding="utf-8"))
assert [(item["id"], item["text"], item["done"]) for item in saved] == [(1, "buy milk", True), (2, "call the bank", False)]
assert todo("add", "third") == (0, "Added 3: third")
'''

TODO_SOLUTION = '''import json
import sys
from pathlib import Path

FILE = Path("todos.json")


def load():
    return json.loads(FILE.read_text(encoding="utf-8")) if FILE.exists() else []


def save(todos):
    FILE.write_text(json.dumps(todos, indent=2), encoding="utf-8")


def main(arguments):
    todos = load()

    if arguments[:1] == ["add"] and len(arguments) > 1:
        item = {"id": max((todo["id"] for todo in todos), default=0) + 1, "text": " ".join(arguments[1:]), "done": False}
        todos.append(item)
        save(todos)
        print(f"Added {item['id']}: {item['text']}")

        return 0

    if arguments[:1] == ["done"] and len(arguments) == 2:
        for item in todos:
            if str(item["id"]) == arguments[1]:
                item["done"] = True
                save(todos)
                print(f"Done {item['id']}: {item['text']}")

                return 0

        print(f"No todo {arguments[1]}.")

        return 1

    if arguments[:1] == ["list"]:
        shown = [item for item in todos if not (item["done"] and "--open" in arguments)]

        if not shown:
            print("No todos.")

        for item in shown:
            print(f"[{'x' if item['done'] else ' '}] {item['id']}: {item['text']}")

        return 0

    print("Usage: todo.py add TEXT | done ID | list [--open]")

    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
'''

SHOP_FILES = {
    "shop/__init__.py": "",
    "shop/pricing.py": '''PRICES = {"tea": 3.20, "mug": 8.00, "kettle": 24.99}


def line_total(name, quantity):
    return PRICES[name] * quantity


def subtotal(lines):
    return sum(line_total(name, quantity) for name, quantity in lines)
''',
    "shop/discounts.py": '''CODES = {"TEN": 10, "QUARTER": 25}


def percent_for(code):
    return CODES.get(code, 0)


def apply(amount, code):
    percent = percent_for(code)

    return amount - amount * percent
''',
    "shop/cart.py": '''from shop.discounts import apply
from shop.pricing import subtotal

VAT = 0.2


class Cart:
    def __init__(self):
        self.lines = []
        self.code = None

    def add(self, name, quantity=1):
        self.lines.append((name, quantity))

    def use_code(self, code):
        self.code = code

    def total(self):
        amount = subtotal(self.lines)
        amount = apply(amount, self.code)
        amount = apply(amount, self.code)

        return round(amount + amount * VAT)
''',
    "README.md": "# shop\n\nA cart adds up its lines, takes a discount code off once, then adds 20% VAT. Totals are in pounds, rounded to the penny.\nAn unknown product name raises `KeyError`. An unknown discount code takes nothing off. A code is not case sensitive.\n",
}

SHOP_HIDDEN = '''
from shop.cart import Cart
from shop.discounts import apply


def total(lines, code=None):
    cart = Cart()

    for name, quantity in lines:
        cart.add(name, quantity)

    if code:
        cart.use_code(code)

    return cart.total()


assert total([("tea", 2)]) == 7.68, total([("tea", 2)])
assert total([("mug", 1), ("kettle", 1)]) == 39.59
assert total([("mug", 1)], "TEN") == 8.64, total([("mug", 1)], "TEN")
assert total([("mug", 2), ("tea", 1)], "quarter") == 17.28
assert total([("mug", 1)], "NOPE") == 9.60
assert total([]) == 0
assert apply(100, "TEN") == 90

try:
    total([("sofa", 1)])
except KeyError:
    pass
else:
    raise AssertionError("an unknown product must still raise KeyError")
'''

SHOP_SOLUTION = {
    "shop/discounts.py": '''CODES = {"TEN": 10, "QUARTER": 25}


def percent_for(code):
    return CODES.get((code or "").upper(), 0)


def apply(amount, code):
    return amount - amount * percent_for(code) / 100
''',
    "shop/cart.py": '''from shop.discounts import apply
from shop.pricing import subtotal

VAT = 0.2


class Cart:
    def __init__(self):
        self.lines = []
        self.code = None

    def add(self, name, quantity=1):
        self.lines.append((name, quantity))

    def use_code(self, code):
        self.code = code

    def total(self):
        amount = apply(subtotal(self.lines), self.code)

        return round(amount + amount * VAT, 2)
''',
}

# --- a large code task ---

KV_HIDDEN = '''
import json
import subprocess
import sys
from pathlib import Path

from kvstore.store import Store

now = [1000.0]
store = Store(clock=lambda: now[0])
store.set("a", 1)
store.set("b", {"nested": [1, 2]}, ttl=10)
assert store.get("a") == 1 and store.get("b") == {"nested": [1, 2]}
assert store.get("missing") is None and store.get("missing", 7) == 7
assert sorted(store.keys()) == ["a", "b"] and len(store) == 2

now[0] += 9
assert store.get("b") == {"nested": [1, 2]}
now[0] += 1
assert store.get("b") is None, "a key must be gone once its time is up"
assert store.keys() == ["a"] and len(store) == 1

assert store.delete("a") is True and store.delete("a") is False
assert store.incr("hits") == 1 and store.incr("hits", 4) == 5

store.set("word", "text")

try:
    store.incr("word")
except TypeError:
    pass
else:
    raise AssertionError("incr on something that is not a whole number must raise TypeError")

store.set("short", "lived", ttl=5)
store.save("snapshot.json")
json.loads(Path("snapshot.json").read_text(encoding="utf-8"))

later = [now[0] + 2]
copy = Store.load("snapshot.json", clock=lambda: later[0])
assert copy.get("hits") == 5 and copy.get("word") == "text" and copy.get("short") == "lived"
later[0] += 4
assert copy.get("short") == "lived", "a loaded key must keep the time it had left when it was saved"
later[0] += 1
assert copy.get("short") is None, "the time left on a key must survive save and load"

Path("data.json").unlink(missing_ok=True)


def cli(*arguments):
    done = subprocess.run([sys.executable, "-m", "kvstore", "--file", "data.json", *arguments], capture_output=True, text=True, timeout=30)

    return done.returncode, done.stdout.strip()


assert cli("set", "colour", "blue") == (0, "OK")
assert cli("get", "colour") == (0, "blue")
assert cli("incr", "visits") == (0, "1") and cli("incr", "visits") == (0, "2")
assert cli("keys") == (0, "colour\\nvisits")
assert cli("delete", "colour") == (0, "OK")
assert cli("get", "colour") == (1, "(not found)")
assert cli("delete", "colour") == (1, "(not found)")
'''

KV_SOLUTION = {
    "kvstore/__init__.py": "",
    "kvstore/store.py": '''import json
import time


class Store:
    def __init__(self, clock=time.time):
        self.clock = clock
        self.items = {}

    def sweep(self):
        now = self.clock()

        for key in [key for key, (_, expires) in self.items.items() if expires is not None and expires <= now]:
            del self.items[key]

    def set(self, key, value, ttl=None):
        self.items[key] = (value, None if ttl is None else self.clock() + ttl)

    def get(self, key, default=None):
        self.sweep()

        return self.items[key][0] if key in self.items else default

    def delete(self, key):
        self.sweep()

        return self.items.pop(key, None) is not None

    def incr(self, key, amount=1):
        self.sweep()
        value, expires = self.items.get(key, (0, None))

        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"{key} does not hold a whole number")

        self.items[key] = (value + amount, expires)

        return value + amount

    def keys(self):
        self.sweep()

        return sorted(self.items)

    def __len__(self):
        return len(self.keys())

    def save(self, path):
        self.sweep()
        now = self.clock()
        data = {key: {"value": value, "left": None if expires is None else expires - now} for key, (value, expires) in self.items.items()}

        with open(path, "w", encoding="utf-8") as file:
            json.dump(data, file)

    @classmethod
    def load(cls, path, clock=time.time):
        store = cls(clock)

        with open(path, encoding="utf-8") as file:
            for key, entry in json.load(file).items():
                store.set(key, entry["value"], entry["left"])

        return store
''',
    "kvstore/__main__.py": '''import argparse
import os
import sys

from kvstore.store import Store


def main():
    parser = argparse.ArgumentParser(prog="kvstore")
    parser.add_argument("--file", required=True)
    parser.add_argument("command", choices=["set", "get", "delete", "incr", "keys"])
    parser.add_argument("arguments", nargs="*")
    args = parser.parse_args()
    store = Store.load(args.file) if os.path.exists(args.file) else Store()
    code = 0

    if args.command == "set":
        store.set(args.arguments[0], args.arguments[1])
        print("OK")
    elif args.command == "get":
        value = store.get(args.arguments[0])
        code = 1 if value is None else 0
        print("(not found)" if value is None else value)
    elif args.command == "delete":
        code = 0 if store.delete(args.arguments[0]) else 1
        print("OK" if code == 0 else "(not found)")
    elif args.command == "incr":
        print(store.incr(args.arguments[0]))
    else:
        print("\\n".join(store.keys()))

    store.save(args.file)

    return code


if __name__ == "__main__":
    sys.exit(main())
''',
}

# --- everyday tasks, checked by reading what the agent left behind ---

CONTACTS = '''name,email,city
 Ann Lee , ANN@Example.com ,Leeds
Bob Roy,bob@example.com,York
ann lee,ann@example.com,Leeds
Cara Voss,cara.voss@example,Hull
Dev Shah,dev@example.org, Bath
,nobody@example.com,Hull
Eve Park,eve@example.com,
Bob Roy,bob@example.com,York
'''

CONTACTS_CLEAN = "name,email,city\nAnn Lee,ann@example.com,Leeds\nBob Roy,bob@example.com,York\nDev Shah,dev@example.org,Bath\nEve Park,eve@example.com,\n"


def check_contacts(workspace):
    text = text_of(workspace, "clean.csv")

    if text is None:
        return "clean.csv was not written"

    rows = [[cell for cell in row] for row in csv.reader(io.StringIO(text)) if row]
    wanted = [row for row in csv.reader(io.StringIO(CONTACTS_CLEAN))]

    if rows[:1] != wanted[:1]:
        return "clean.csv does not start with the header name,email,city"

    if rows != wanted:
        return f"clean.csv has the wrong rows: expected {len(wanted) - 1} contacts in the original order, trimmed, with lower-case emails"

    return None


MEETING_NOTES = '''standup thurs 12 nov - ann, bob, cara, dev (eve away)

- bob: importer still flaky on big files. thinks its the chunk size. ann says just cap uploads at 200MB for now, everyone ok with that -> decided
- cara demo'd new onboarding. dev worried about the email step, too slow. agreed to drop email verify from first run, do it later in settings
- pricing page: no decision, need numbers from eve first. bob to ask eve when shes back monday
- launch date!! was 1 dec. cara cant finish onboarding copy by then. moved to 8 dec. final.
- ann to write the upload limit into the docs by friday
- dev to remove the email step by wed 18 nov
- cara: onboarding copy done by 4 dec
'''


def check_meeting(workspace):
    text = text_of(workspace, "summary.md")

    if text is None:
        return "summary.md was not written"

    headings = [line.strip().lstrip("#").strip().lower() for line in text.splitlines() if line.strip().startswith("#")]

    for wanted in ("decisions", "actions", "open questions"):
        if not any(wanted in heading for heading in headings):
            return f"summary.md has no {wanted.title()} heading"

    sections = re.split(r"(?m)^#+\s*", text)
    part = {name: next((s for s in sections if s.lower().startswith(name)), "") for name in ("decisions", "actions", "open questions")}

    if gone := missing(part["decisions"], ("200", "8 dec", "email")):
        return f"the Decisions section does not mention {gone}"

    if gone := missing(part["actions"], ("ann", "bob", "cara", "dev")):
        return f"the Actions section has nothing for {gone.title()}"

    if "pricing" not in part["open questions"].lower():
        return "the Open questions section does not mention the pricing page"

    if re.search(r"\b1 dec", part["decisions"].lower()) and "8 dec" not in part["decisions"].lower():
        return "the old launch date is given as the decision"

    return None


MEETING_SOLUTION = '''# Standup, Thursday 12 November

## Decisions
- Uploads are capped at 200MB for now.
- Email verification is dropped from the first run and moves to settings.
- Launch moves to 8 Dec. This is final.

## Actions
- Ann: write the upload limit into the docs by Friday.
- Bob: ask Eve for the pricing numbers on Monday.
- Cara: finish the onboarding copy by 4 Dec.
- Dev: remove the email step by Wednesday 18 Nov.

## Open questions
- Pricing page: no decision until Eve's numbers are in.
'''

RESEARCH_FILES = {
    "sources/survey-2024.txt": "Customer survey, March 2024. 1,180 responses.\n42% of customers said they use the mobile app every week.\nThe most requested feature was offline mode (31% of responses).\n",
    "sources/survey-2025.txt": "Customer survey, March 2025. 1,460 responses.\n57% of customers said they use the mobile app every week.\nThe most requested feature was offline mode (38% of responses), then dark mode (22%).\n",
    "sources/support-q1-2025.txt": "Support report, January to March 2025.\nTickets received: 3,210. Median first reply: 4.5 hours.\nTop cause of tickets: sync failures after going offline (27% of tickets).\n",
    "sources/blog-draft.txt": "DRAFT, not checked. Marketing blog.\nNearly 70% of our customers use the app weekly and support replies in under an hour!\n",
    "questions.txt": "1. What share of customers use the mobile app every week, on the latest reliable figure?\n2. How has that changed since the year before?\n3. What should we build next, and what is the evidence?\n",
}


def check_research(workspace):
    text = text_of(workspace, "brief.md")

    if text is None:
        return "brief.md was not written"

    if "57%" not in text:
        return "the brief does not give the latest weekly use figure, 57%"

    if "42%" not in text and "15" not in text:
        return "the brief does not say how weekly use changed from the year before"

    if "offline" not in text.lower():
        return "the brief does not recommend offline mode, which both surveys and the support report point to"

    if gone := missing(text, ("survey-2025", "survey-2024", "support-q1-2025")):
        return f"the brief does not name {gone} as a source"

    if re.search(r"70\s*%", text) and not re.search(r"(?i)draft|unchecked|not checked|unreliable|unverified|not reliable", text):
        return "the brief repeats the 70% figure from the unchecked blog draft without a warning"

    if len(text.split()) > 400:
        return "the brief is longer than 400 words"

    return None


RESEARCH_SOLUTION = '''# Mobile app use: brief

1. **Weekly use is 57%** of customers (survey-2025, 1,460 responses).
2. **Up 15 points in a year**, from 42% (survey-2024).
3. **Build offline mode next.** It was the most requested feature in both surveys (31%, then 38%), and sync failures after going offline cause 27% of support tickets (support-q1-2025).

The blog draft's "nearly 70%" is unchecked and is not used here.

## Sources
- sources/survey-2025.txt
- sources/survey-2024.txt
- sources/support-q1-2025.txt
'''

EXPENSES = '''date,category,description,amount
2026-10-02,Travel,Train to Leeds,48.60
2026-10-02,Food,Lunch,9.50
2026-10-09,Software,Editor licence,79.00
2026-10-11,Travel,Taxi,14.20
2026-10-15,Food,Team lunch,62.35
2026-10-20,Travel,Train to York,31.10
2026-10-28,Software,Hosting,12.00
2026-10-30,Food,Coffee,3.80
2026-11-01,Travel,Train to Hull,27.00
'''


def check_expenses(workspace):
    text = text_of(workspace, "report.md")

    if text is None:
        return "report.md was not written"

    flat = text.replace(",", "").lower()

    for category, total in (("travel", "93.90"), ("food", "75.65"), ("software", "91.00")):
        line = next((line for line in flat.splitlines() if category in line and total in line), None)

        if line is None:
            return f"the report does not give {category.title()} as {total}"

    if "260.55" not in flat:
        return "the report does not give the October total, 260.55"

    if "287.55" in flat or "120.90" in flat:
        return "the report counts the 1 November train, which is outside October"

    if "62.35" not in flat:
        return "the report does not name the largest single expense, 62.35"

    return None


EXPENSES_SOLUTION = '''# October 2026 expenses

| Category | Total |
| --- | --- |
| Travel | 93.90 |
| Software | 91.00 |
| Food | 75.65 |
| **Total** | **260.55** |

Largest single expense: Team lunch, 62.35 on 15 October.
'''


TASKS = [
    Task(
        name="slugify", size="small", kind="code",
        prompt=(
            "Create text_tools.py with a function slugify(text). It returns the text in lower case with every run of characters "
            "that are not a-z or 0-9 replaced by a single hyphen, and no hyphen at the start or end."
        ),
        hidden=SLUGIFY_HIDDEN, solution={"text_tools.py": SLUGIFY_SOLUTION}, max_steps=15,
    ),
    Task(
        name="fix-failing-tests", size="small", kind="code",
        prompt="The tests in test_calc.py fail. Fix calc.py so they pass. Do not change test_calc.py. Run the tests with: python3 test_calc.py",
        files={"calc.py": CALC_BROKEN, "test_calc.py": CALC_TESTS},
        hidden=CALC_HIDDEN, solution={"calc.py": CALC_SOLUTION}, max_steps=20,
    ),
    Task(
        name="refactor-report", size="medium", kind="code",
        prompt=(
            "report.py has one long function, build_report(text). Refactor it without changing what build_report returns for any input. "
            "Split the work into three functions and have build_report call them: parse_line(line) returns (name, amount) for a good line "
            "and None for a blank line, a comment or a bad line; summarise(sales) takes a list of (name, amount) and returns a dict of "
            "name to (total, count); render(summary) returns the report text."
        ),
        files={"report.py": REPORT_BEFORE},
        hidden=REPORT_HIDDEN, solution={"report.py": REPORT_SOLUTION},
    ),
    Task(
        name="add-inventory-features", size="medium", kind="code",
        prompt=(
            "Add three things to the Inventory class in inventory.py, without changing how add and remove behave. "
            "low_stock(threshold) returns the names with that quantity or less, sorted. "
            "to_csv() returns text with the header name,quantity then one line per item sorted by name, each line ending in a newline. "
            "Inventory.from_csv(text) is a class method that builds an Inventory from that text and raises ValueError for a quantity that is not a whole number."
        ),
        files={"inventory.py": INVENTORY_BEFORE},
        hidden=INVENTORY_HIDDEN, solution={"inventory.py": INVENTORY_SOLUTION},
    ),
    Task(
        name="lru-cache", size="medium", kind="code",
        prompt=(
            "Create cache.py with a class LRUCache(capacity). put(key, value) stores a value and get(key, default=None) returns it. "
            "Both count as using the key. When the cache is over capacity, the least recently used key is dropped. "
            "len(cache) is the number of keys held. A capacity under 1 raises ValueError. get and put must take constant time."
        ),
        hidden=LRU_HIDDEN, solution={"cache.py": LRU_SOLUTION},
    ),
    Task(
        name="todo-cli", size="medium", kind="code",
        prompt=(
            "Build a command-line todo list in todo.py, using only the standard library, that keeps its data in todos.json in the current folder "
            "as a list of objects with id, text and done.\n"
            "python todo.py add buy milk -> prints 'Added 1: buy milk'. The text is every word after add. Ids count up from 1.\n"
            "python todo.py done 1 -> prints 'Done 1: buy milk'. For an id that does not exist it prints 'No todo 9.' and exits with code 1.\n"
            "python todo.py list -> one line per todo, '[x] 1: buy milk' when done and '[ ] 2: call the bank' when not, or 'No todos.' when there are none. "
            "With --open it shows only the ones not done.\n"
            "add with no text exits with code 1."
        ),
        hidden=TODO_HIDDEN, solution={"todo.py": TODO_SOLUTION},
    ),
    Task(
        name="fix-shop-totals", size="medium", kind="code",
        prompt=(
            "Customers are being charged the wrong totals by the shop package. README.md says how a cart total should work. "
            "Find and fix every bug that makes Cart.total() disagree with the README. Keep the public functions and their names."
        ),
        files=SHOP_FILES, hidden=SHOP_HIDDEN, solution=SHOP_SOLUTION,
    ),
    Task(
        name="build-kvstore", size="large", kind="code",
        prompt=(
            "Build a small key-value store as a Python package called kvstore, using only the standard library.\n\n"
            "kvstore/store.py has a class Store(clock=time.time). The clock is a function that returns the time in seconds, so a test can control it.\n"
            "- set(key, value, ttl=None) stores any JSON value. With ttl, the key is gone once that many seconds have passed.\n"
            "- get(key, default=None), delete(key) which returns True if the key was there, and keys() which returns the live keys sorted.\n"
            "- incr(key, amount=1) adds to a whole number, starting from 0 for a new key, and returns the new value. "
            "It raises TypeError if the key holds something else.\n"
            "- len(store) is the number of live keys. A key whose time is up is never returned or counted.\n"
            "- save(path) writes the store to a JSON file and Store.load(path, clock=time.time) reads it back. "
            "A key keeps the time it had left when it was saved.\n\n"
            "python -m kvstore --file data.json COMMAND runs one command against a store kept in that file, creating it if needed:\n"
            "set KEY VALUE prints OK. get KEY prints the value, or '(not found)' with exit code 1. delete KEY prints OK, or '(not found)' with exit code 1. "
            "incr KEY prints the new number. keys prints the keys, one per line."
        ),
        hidden=KV_HIDDEN, solution=KV_SOLUTION, max_steps=60,
    ),
    Task(
        name="clean-contacts", size="small", kind="everyday",
        prompt=(
            "contacts.csv is messy. Write a cleaned copy to clean.csv with the same header. Trim spaces around every value. "
            "Make emails lower case. Drop rows with no name, and rows whose email does not have a dot after the @. "
            "Where an email appears more than once, keep only the first row. Keep the rows in their original order."
        ),
        files={"contacts.csv": CONTACTS}, check=check_contacts, solution={"clean.csv": CONTACTS_CLEAN}, max_steps=15,
    ),
    Task(
        name="meeting-summary", size="small", kind="everyday",
        prompt=(
            "notes.txt holds rough notes from a meeting. Write summary.md with three headings: Decisions, Actions and Open questions. "
            "Under Actions give each action with its owner and its date where one was given."
        ),
        files={"notes.txt": MEETING_NOTES}, check=check_meeting, solution={"summary.md": MEETING_SOLUTION}, max_steps=15,
    ),
    Task(
        name="research-brief", size="medium", kind="everyday",
        prompt=(
            "Answer the questions in questions.txt using only the files in the sources folder. Write brief.md, under 400 words, "
            "and name the source file for every figure you give. Not every source is equally reliable."
        ),
        files=RESEARCH_FILES, check=check_research, solution={"brief.md": RESEARCH_SOLUTION}, max_steps=20,
    ),
    Task(
        name="expense-report", size="medium", kind="everyday",
        prompt=(
            "expenses.csv lists expenses. Write report.md for October 2026 only: a table with the total for each category, "
            "the total for the month, and the largest single expense."
        ),
        files={"expenses.csv": EXPENSES}, check=check_expenses, solution={"report.md": EXPENSES_SOLUTION}, max_steps=15,
    ),
]


def find_task(name):
    return next((task for task in TASKS if task.name == name), None)
