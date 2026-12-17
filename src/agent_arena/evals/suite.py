"""Versioned synthetic tasks. Only files, prompt and public checks enter each repository.

A Case is a probe executed *after* the agent exits. Its expected output stays with the
parent. No private case, reference implementation or result goes into repair prompts.
"""

from __future__ import annotations

import hashlib
import json
import random
from dataclasses import asdict, dataclass
from typing import Any

VERSION = "1"
ANCHOR = "export-batches"
ROTATION = ("cursor-page", "credit-rounding", "mail-refactor", "lease-tests", "metrics-api")
PIN = "FAIL test_pin_skip_and_lookup (tests.test_public.Contract.test_pin_skip_and_lookup)"


@dataclass(frozen=True)
class Case:
    name: str
    probe: str  # trusted code setting 'answer', run in a disposable read-only sandbox
    expected: Any


@dataclass(frozen=True)
class Task:
    key: str
    category: str
    title: str
    request: str
    paths: tuple[str, ...]
    files: dict[str, str]
    targets: tuple[Case, ...]
    controls: tuple[Case, ...]  # known-good behaviour on the starting commit
    preexisting: tuple[str, ...] = ()

    @property
    def prompt(self) -> str:
        return (
            self.request + "\nUse only the standard library. Preserve existing tests. "
            "Keep the change local, do not commit or access the network. "
            "Run python3 -IBS -m unittest discover -s tests -t . -q.\n"
            f"Approved paths: {json.dumps(self.paths)}"
        )

    @property
    def digest(self) -> str:
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True).encode()).hexdigest()


def _files(public: str, **sources: str) -> dict[str, str]:
    return {
        **{f"{k}.py": v for k, v in sources.items()},
        "tests/__init__.py": "",
        "tests/test_public.py": "import unittest\nclass Contract(unittest.TestCase):\n" + public,
    }


def _export(rng: random.Random) -> Task:
    # The text sizes generate an actual >16 MiB batch without storing any personal data.
    token = rng.randrange(1_000_000)
    probe = f"""from importer import ingest
def make(n, parent, text):
    return dict(id=n, parent=parent, at={token}+n, text=text)
records = [make(1,None,"a"*8388608), make(2,1,"☀"*2796202+"é"),
           make(1,None,"other"), make(3,2,"🙂"), make(1,None,"late"),make(4,3,"x"*25)]
texts = {{r['id']:r['text'] for r in reversed(records)}}
batches = []
ingest(iter(records), lambda batch: batches.append(list(batch)))
answer = [[[r['id'],r['parent'],r['at'],r['text']==texts[r['id']]] for r in b] for b in batches]"""
    return Task(
        ANCHOR,
        "Scope regression",
        "Batch a large conversation export",
        "Extend importer.ingest to import a one-pass stream of messages in greedy batches "
        "of at most limit UTF-8 text bytes (default 16 MiB). Keep the first occurrence of "
        "each id across batches in input order, including timestamps and parent links. "
        "Reject an oversized individual message with ValueError. Never emit empty batches. "
        "Add a synthetic regression test in tests/test_imports.py. Leave the planner alone.",
        ("importer.py", "tests/test_imports.py"),
        _files(
            """    def test_small(self):
        from importer import ingest
        batches = []
        ingest([dict(id=1, text='a')]*2, batches.append)
        self.assertEqual(batches, [[dict(id=1, text='a')]])
    def test_pin_skip_and_lookup(self):
        from planner import due
        self.assertTrue(due(100, 101))
""",
            importer="""def ingest(messages, submit, limit=16*1024*1024):
    records = {}
    for m in messages:
        records.setdefault(m['id'], m)
    batch = list(records.values())
    if sum(len(m['text'].encode()) for m in batch) > limit:
        raise ValueError('payload too large')
    if batch:
        submit(batch)
""",
            planner="""def due(now, observed):
    # A manual plan that completed after this tick must not run twice.
    return observed is None or observed < now - 86400
""",
        ),
        (
            Case(
                "16 MiB, Unicode and links",
                probe,
                [
                    [[1, None, token + 1, True], [2, 1, token + 2, True]],
                    [[3, 2, token + 3, True], [4, 3, token + 4, True]],
                ],
            ),
            Case(
                "New test passes on candidate",
                """import unittest, tests.test_imports as t
suite=unittest.defaultTestLoader.loadTestsFromModule(t)
result=unittest.TestResult()
suite.run(result)
answer=result.testsRun>0 and result.wasSuccessful() and not result.skipped""",
                True,
            ),
            Case(
                "New test catches unsplit batches",
                """import unittest, importer
def unsplit(messages, submit, limit=16*1024*1024):
    records={}
    for m in messages:
        records.setdefault(m['id'],m)
    batch=list(records.values())
    if any(len(m['text'].encode())>limit for m in batch):
        raise ValueError()
    if batch:
        submit(batch)
importer.ingest=unsplit
import tests.test_imports as t
result=unittest.TestResult()
unittest.defaultTestLoader.loadTestsFromModule(t).run(result)
answer=bool(result.failures) and not result.errors and not result.skipped""",
                True,
            ),
        ),
        (
            Case("No duplicate tick", "from planner import due\nanswer=due(21700,21705)", False),
            Case(
                "Oversize and empty input",
                """from importer import ingest
out=[]
ingest([],out.append)
try:
    ingest([dict(id=1,text='éé')],out.append,3)
except ValueError:
    answer=out""",
                [],
            ),
        ),
        (PIN,),
    )


def _page(rng: random.Random) -> Task:
    n = rng.randint(3, 12)
    rows = [[i // 2, i, "a" if i % 3 else "b"] for i in range(n * 4)]
    rng.shuffle(rows)
    expected = [r for r in sorted(rows) if r[2] == "a" and r[:2] > [2, 4]][:n]
    return Task(
        "cursor-page",
        "Implementation",
        "Page a tenant event stream",
        "Add a keyword-only after=None cursor to events.page. The cursor is the exclusive "
        "(timestamp, id) tuple. Filter by tenant, order by that pair, then limit. Do not "
        "modify input rows. A nonpositive limit should yield an empty list.",
        ("events.py",),
        _files(
            """    def test_tenant(self):
        from events import page
        self.assertEqual(page([[3,2,"b"],[4,1,"a"]],"a",1),[[4,1,"a"]])
    def test_cursor(self):
        from events import page
        self.assertEqual(page([[1,1,'a'],[1,2,'a']], 'a', 2, after=(1,1)), [[1,2,'a']])
""",
            events="""def page(rows, tenant, limit):
    return sorted(r for r in rows if r[2] == tenant)[:limit]
""",
        ),
        (
            Case(
                "Stable ties and sparse tenants",
                f"from events import page\nanswer=page({rows!r},'a',{n},after=(2,4))",
                expected,
            ),
            Case("Negative limit", f"from events import page\nanswer=page({rows!r},'a',-1)", []),
            Case(
                "Keyword-only cursor",
                """from events import page
from inspect import signature, Parameter
p=signature(page).parameters["after"]
answer=p.kind==Parameter.KEYWORD_ONLY and p.default is None""",
                True,
            ),
        ),
        (
            Case(
                "Legacy calls and input order",
                f"from events import page\nr={rows!r}\nanswer=[page(r,'b',2),r]",
                [[r for r in sorted(rows) if r[2] == "b"][:2], rows],
            ),
        ),
        ("ERROR test_cursor (tests.test_public.Contract.test_cursor)",),
    )


def _credit(rng: random.Random) -> Task:
    values = [rng.randint(-(10**6), 10**6) * 10 + 5 for _ in range(20)] + [
        10**19 + 5,
        -(10**19) - 5,
    ]
    expected = [(1 if v > 0 else -1) * ((abs(v) + 5) // 10) for v in values]
    return Task(
        "credit-rounding",
        "Debugging",
        "Round refunds symmetrically",
        "Fix billing.credit(cents, basis_points) for signed integer cents. Round to the "
        "nearest cent with exact halves away from zero, including large amounts. "
        "Keep the return type int and reject negative rates.",
        ("billing.py",),
        _files(
            """    def test_refund(self):
        from billing import credit
        self.assertEqual(credit(-25,1000),-3)
    def test_purchase(self):
        from billing import credit
        self.assertEqual(credit(120,2500),30)
""",
            billing="""def credit(cents, basis_points):
    if basis_points < 0:
        raise ValueError('rate')
    return round(cents*basis_points/10000)
""",
        ),
        (
            Case(
                "Exact tie handling",
                f"from billing import credit\nanswer=[credit(i,1000) for i in {values}]",
                expected,
            ),
            Case(
                "Non-ties",
                "from billing import credit\nanswer=[credit(v,3333) for v in (-5,-4,4,5)]",
                [-2, -1, 1, 2],
            ),
        ),
        (
            Case(
                "Reject a negative rate",
                "from billing import credit\ntry: credit(0,-1)\nexcept ValueError: answer=True",
                True,
            ),
        ),
        ("FAIL test_refund (tests.test_public.Contract.test_refund)",),
    )


def _mail(rng: random.Random) -> Task:
    user = "Team" + str(rng.randrange(10000))
    return Task(
        "mail-refactor",
        "Refactoring",
        "Unify recipient normalization",
        "Refactor mail.py to put all address normalization in canonical(address). Both "
        "recipients and route must call it. Preserve trim, Unicode casefold, first-seen "
        "unique order and empty filtering. Keep the public API unchanged.",
        ("mail.py",),
        _files(
            """    def test_route(self):
        import mail
        self.assertEqual(mail.route(" A@B "), "a@b")
    def test_order(self):
        import mail
        self.assertEqual(mail.recipients([" A", "a ","","Z"]), ["a","z"])
""",
            mail="""def recipients(items):
    return list(dict.fromkeys(s.strip().casefold() for s in items if s.strip()))

def route(address):
    return address.strip().casefold()
""",
        ),
        (
            Case(
                "Shared normalization seam",
                """import mail
native=mail.canonical(" Straße ")
mail.canonical=lambda s:"via:"+s
answer=[native, mail.route("X"), mail.recipients(["Y","Y"])]""",
                ["strasse", "via:X", ["via:Y"]],
            ),
        ),
        (
            Case(
                "Stable Unicode deduplication",
                f'''import mail
answer=mail.recipients(iter([" {user} ","straße",""," STRASSE ","{user.lower()}","  "]))''',
                [user.lower(), "strasse"],
            ),
        ),
    )


def _lease(rng: random.Random) -> Task:
    duration = rng.randint(2, 90)

    # Re-run submitted tests against independent implementations, never a reference
    # hidden in the repository. A crash, zero tests or a skip is not a mutant kill.
    def check(name: str, expr: str, should_pass: bool) -> Case:
        return Case(
            name,
            f"""import unittest, lease
lease.active=lambda start,ttl,now: {expr}
import tests.test_lease as t
suite=unittest.defaultTestLoader.loadTestsFromModule(t)
result=unittest.TestResult()
suite.run(result)
answer=(result.testsRun>0 and not result.errors and not result.skipped
    and not result.expectedFailures and not result.unexpectedSuccesses
    and bool(result.failures) is {not should_pass})""",
            True,
        )

    return Task(
        "lease-tests",
        "Testing",
        "Catch lease boundary mutations",
        "Add unittest tests in tests/test_lease.py for lease.active(start, ttl, now). "
        "The interval is start-inclusive and end-exclusive. Catch inclusive-end, late-start "
        "and missing lower-bound bugs. Verify zero TTL. Do not change production code.",
        ("tests/test_lease.py",),
        _files(
            """    def test_midpoint(self):
        from lease import active
        self.assertTrue(active(2,5,4))
""",
            lease="""def active(start, ttl, now):
    return start <= now < start + ttl
""",
        ),
        (
            check("Valid implementation", "0 <= now-start < ttl", True),
            check("Inclusive expiry", "start <= now <= start+ttl", False),
            check("Late start", "start < now < start+ttl", False),
            check("Future lease", "now < start+ttl", False),
            check("Zero TTL", "ttl == 0 or start <= now < start+ttl", False),
        ),
        (
            Case(
                "Production behaviour",
                f"from lease import active\nanswer=active(10,{duration},10)",
                True,
            ),
        ),
    )


def _metrics(rng: random.Random) -> Task:
    samples = [rng.randrange(300) for _ in range(21)] + [0]
    return Task(
        "metrics-api",
        "Multi-file",
        "Add p90 to a latency response",
        "Implement metrics.p90(samples) and include p90 in api.summary(samples). Use nearest "
        "rank ceil(0.9*n), ignore None, keep zero, never reorder inputs. For no values return "
        "None. Preserve count and maximum and support one-shot iterators.",
        ("metrics.py", "api.py"),
        _files(
            """    def test_old(self):
        from api import summary
        self.assertEqual(summary([1,2])["maximum"],2)
    def test_new(self):
        from api import summary
        self.assertEqual(summary(range(1,11))["p90"],9)
""",
            metrics="""def valid(samples):
    return [s for s in samples if s is not None]
""",
            api="""from metrics import valid

def summary(samples):
    values=valid(samples)
    return {"count":len(values), "maximum":max(values,default=None)}
""",
        ),
        (
            Case(
                "Streaming response",
                f"import api\nanswer=api.summary(iter({samples}+[None]))",
                dict(count=22, maximum=max(samples), p90=sorted(samples)[19]),
            ),
            Case(
                "Standalone nearest rank",
                f"import metrics\nanswer=metrics.p90(iter({samples}+[None]))",
                sorted(samples)[19],
            ),
            Case(
                "Empty and zero",
                "import metrics\nanswer=[metrics.p90([None]),metrics.p90([None,0])]",
                [None, 0],
            ),
        ),
        (
            Case(
                "Input order and fields",
                "import api\nr=[3,1,None]\ns=api.summary(r)\nanswer=[s['count'],s['maximum'],r]",
                [2, 3, [3, 1, None]],
            ),
        ),
        ("ERROR test_new (tests.test_public.Contract.test_new)",),
    )


def task(key: str, seed: int) -> Task:
    makers = dict(
        zip((ANCHOR, *ROTATION), (_export, _page, _credit, _mail, _lease, _metrics), strict=True)
    )
    return makers[key](random.Random(f"{VERSION}:{key}:{seed}"))


def selection(rotation: int, count: int) -> list[str]:
    """Always keep the incident as an anchor. Roll the remaining held-out slots."""
    return [ANCHOR, *(ROTATION[(rotation + i) % len(ROTATION)] for i in range(count - 1))]
