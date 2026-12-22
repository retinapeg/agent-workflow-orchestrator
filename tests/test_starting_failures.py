"""Projects that start with failing tests. Offline stand-ins only.

A request for a working project owns those failures. Progress has to be shown by the very
tests that failed: a missing, skipped or renamed test proves nothing.
"""

# ruff: noqa: F811 (shared fixtures are injected by name)
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_arena import build, cli, delivery, intent, project_intent, workflow
from agent_arena.errors import ArenaError
from agent_arena.events import EventLog
from agent_arena.verification import (
    SANDBOX_HELP,
    Observation,
    attempt_of,
    compare,
    remaining,
    snapshot,
    stalled,
)

from .test_flow import (  # noqa: F401
    PY,
    events,
    go,
    install_codex,
    no_prices,
    repo,
    sh,
)

pytestmark = pytest.mark.usefixtures("no_prices")
MAC = pytest.mark.skipif(sys.platform != "darwin", reason="baselines need the macOS sandbox")
FABLE, ASTRA = "claude:claude-fable-5-2", "codex:gpt-6.3-astra"
NAMES = [f"tests/test_maths.py::test_{number}" for number in range(6)]
ONE = "Make all the tests pass."
TEAM = "Use a team of agents to get this project working and tested."


def seen(
    *failing: str, passed: int, skipped: int = 0, passes: frozenset[str] | None = None
) -> Observation:
    counts = [f"{len(failing)} failed"] if failing else []
    counts += [f"{passed} passed"] + ([f"{skipped} skipped"] if skipped else [])
    lines = [f"FAILED {name} - NotImplementedError" for name in failing]
    tail = ", ".join(counts) + " in 0.10s"
    return Observation(
        "FAIL" if failing else "PASS",
        tail,
        "\n".join([*lines, tail]),
        passed,
        excluded=skipped,
        failed=len(failing),
        passes=passes,
    )


# ------------------------------------------------------------------ which failures count


@pytest.mark.parametrize(
    "text",
    [
        "Make all the tests pass.",
        "Fix the failing tests.",
        "Get the app working.",
        "Finish this project.",
        "Make it work",
        "sort out the broken tests please",
        "this is broken, fix it",
        "i want this finished by tomorrow",
        "get it to the point where i can demo it",
        "clean this up and make sure it runs",
        "the tests are red, make them green",
        "work through everything thats broken until its done",
        "can you just make it run",
        "implement the missing functions",
        "keep going until everything passes",
        "build whats left and test it",
        "use as many agents as you need and get this done",
        "sort this out overnight",
        "Use a team to get this app running and run the tests.",
        "Add a login page and make all the tests pass.",
        "The tests are failing. Fix them, it's fine to change the code.",
        "Make sure it all works.",
        "make sure the code works",
        "polish the app and make sure it runs",
        "fix the tests",
        "the build is broken, fix it",
        "the app won't start",
        "get my homework working",
        "write the missing code and test it",
        "replace all the stubs with working code",
        "update the code so it works",
        "remove all the bugs",
        "make the errors go away",
        "make a working version of this",
        "run the tests and fix whatever breaks",
    ],
)
def test_a_request_for_a_working_project_owns_the_failures_at_the_start(text: str) -> None:
    assert project_intent.failure_scope(text) == "all"


@pytest.mark.parametrize(
    "text",
    [
        "Fix the calculation in core.py.",
        "Fix the app in app.py.",
        "please finish the search feature",
        "fix the login",
        "fix the app icon",
        "fix the crash when I press save",
    ],
)
def test_one_repair_owns_only_the_failures_it_starts_to_clear(text: str) -> None:
    assert project_intent.failure_scope(text) == "related"


@pytest.mark.parametrize(
    "text",
    [
        "add a login page",
        "add a login page and make sure it works",
        "refactor the maths module",
        "wire the search into the app",
        "Rename the button to Save.",
        "Get this app working. Do not repair the old failures.",
        "Make it work but leave existing test failures alone.",
        "Add a login page. The failing tests are known, ignore them.",
        "Add a login page. Three tests are failing, don't touch them.",
        "The old tests are broken, leave them alone. Add a login page.",
        "Add a login page. Some tests fail already, that's fine.",
        "Add a status page that shows which checks are green.",
        "add a health check that passes when the database is up",
        "show a green tick when the tests pass",
        "write a script that checks the backups work",
        "make the site work offline",
        "make the app run faster",
        "make the game harder",
        "add a pause button to the game",
        "remove the errors page",
        "replace the missing icon on the about page",
    ],
)
def test_other_work_never_takes_on_old_failures(text: str) -> None:
    assert project_intent.failure_scope(text) == "none"


# --------------------------------------------------------------------- what counts as cleared


@pytest.mark.parametrize("fixed", [1, 4, 5])
def test_clearing_some_starting_failures_is_progress(fixed: int) -> None:
    before = seen(*NAMES, passed=10)
    after = seen(*NAMES[fixed:], passed=10 + fixed, passes=frozenset(NAMES[:fixed]))
    info = compare("pytest", after, "base", before, targeted=True)
    assert info["targeted_failure"] and "repair_blocked" not in info
    assert len(info["cleared"]) == fixed and len(info["existing"]) == 6 - fixed
    # The same result under an unrelated request is explained and never repaired.
    other = compare("pytest", after, "base", before)
    assert "already failed before this run" in other["repair_blocked"]
    assert "targeted_failure" not in other


def test_totals_must_account_for_every_cleared_failure() -> None:
    """Runs without a list of passes still have to add up."""
    before = seen(*NAMES[:2], passed=10)
    assert compare("pytest", seen(NAMES[0], passed=11), "base", before, targeted=True)["cleared"]
    gone = compare("pytest", seen(NAMES[0], passed=10), "base", before, targeted=True)
    assert gone["lost"] == [f"FAILED {NAMES[1]}"] and "cleared" not in gone
    assert gone["evidence_lost"] and gone["repair_blocked"]


@pytest.mark.parametrize(
    "after",
    [
        seen(NAMES[0], passed=10, passes=frozenset()),  # deleted, or no longer collected
        seen(NAMES[0], passed=11, passes=frozenset({"tests/test_maths.py::test_new"})),  # renamed
        seen(NAMES[0], passed=10, skipped=1, passes=frozenset()),  # skipped
        seen(passed=11, passes=frozenset({NAMES[0]})),  # a green suite without the other test
    ],
)
def test_a_missing_test_is_lost_evidence_never_progress(after: Observation) -> None:
    info = compare("pytest", after, "base", seen(*NAMES[:2], passed=10), targeted=True)
    assert info["lost"] == [f"FAILED {NAMES[1]}"]
    assert info["evidence_lost"] and "no longer" in info["repair_blocked"]
    assert "targeted_failure" not in info


@MAC
def test_the_sandbox_reports_which_tests_really_passed(tmp_path: Path) -> None:
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tmp_path / "test_app.py").write_text(
        "import pytest\n"
        "@pytest.mark.parametrize('n', [1, 2])\n"
        "def test_row(n): assert n == 1\n"
        "def test_skip(): pytest.skip('later')\n"
        "@pytest.fixture\n"
        "def late():\n    yield\n    raise RuntimeError\n"
        "def test_teardown(late): pass\n"
        "@pytest.mark.xfail\n"
        "def test_surprise(): pass\n"
    )
    check = build.CheckSpec("tests", (sys.executable, "-m", "pytest", "-q"))
    found = build._observe(check, tmp_path, build.ProcessRunner(), True, "", 30)
    assert found.passes == {"test_app.py", "test_app.py::test_row[1]"}, found.output
    # A project folder with settings of its own: names still match pytest's own summary.
    (tmp_path / "pytest.ini").unlink()
    (tmp_path / "part").mkdir()
    (tmp_path / "part/pytest.ini").write_text("[pytest]\n")
    (tmp_path / "test_app.py").rename(tmp_path / "part/test_app.py")
    nested = build.CheckSpec("tests", (*check.argv, "part"))
    found = build._observe(nested, tmp_path, build.ProcessRunner(), True, "", 30)
    assert found.passes == {"part/test_app.py", "part/test_app.py::test_row[1]"}, found.output
    assert "FAILED part/test_app.py::test_row[2]" in found.output


# ------------------------------------------------------------- what each runner really prints

PYTEST = (sys.executable, "-m", "pytest", "-q")
UNITTEST = (sys.executable, "-m", "unittest")
NODE = (shutil.which("node") or "", "--test")
INI = "[pytest]\npythonpath = .\n"


def rounds(
    repo: Path, argv: tuple[str, ...], *versions: dict[str, str]
) -> tuple[list[build.BuildCheck], dict[str, dict[str, Any]]]:
    """Judge each version of a project as a run does. The first one is where the run starts.

    A file without text is deleted.
    """

    def save(files: dict[str, str]) -> str:
        for name, text in files.items():
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text) if text else path.unlink()
        sh(repo, "add", "-A")
        sh(repo, "commit", "-qm", "next")
        return sh(repo, "rev-parse", "HEAD").strip()

    (repo / "tests/test_it.py").unlink()
    check, runner = build.CheckSpec("tests", argv), build.ProcessRunner()
    base = save(versions[0])
    with EventLog(repo.parent / "rounds.jsonl") as log:
        baseline = build.capture_baseline(
            [check], repo, base, runner, log, sandbox=True, timeout=30, task=ONE
        )
    assert baseline["tests"]["status"] == "FAIL" and not build.baseline_blocker(baseline)
    job = build.BuildJob(repo, "", ("scripted", "fixture"), (check,), baseline=baseline)
    seen: list[build.BuildCheck] = []
    attempts: dict[str, dict[str, Any]] = {}
    for number, files in enumerate(versions[1:], 1):
        revision = save(files)
        ((result, _),) = build.run_build_checks(
            job, repo, None, runner, number, revision=revision, base=base, before=attempts
        )
        record = {"status": result.status, "revision": revision, **result.evidence}
        attempts["tests"] = attempt_of(record)
        seen.append(result)
    return seen, attempts


def first(count: int) -> str:
    """A module in which only the first few answers are right."""
    return f"def f(i):\n    return i if i < {count} else -1\n"


def only(count: int) -> str:
    """A module in which only the first few functions exist."""
    return "".join(f"def f{n}():\n    return {n}\n" for n in range(count)) + "#\n"


LOOP = "for i in range(4):\n            with {}(i=i, name='a (b) c'):\n                "
UNIT = "import m, unittest\nclass T(unittest.TestCase):\n"
SUBTESTS = f"{UNIT}    def test_all(self):\n        {LOOP.format('self.subTest')}"
SUBTESTS += "self.assertEqual(m.f(i), i)\n    def test_old(self): pass\n"
CLASS = f"{UNIT}    @classmethod\n    def setUpClass(cls): m.start()\n"
CLASS += "".join(f"    def test_{n}(self): self.assertEqual(m.f({n}), {n})\n" for n in range(2))
READY = "def start():\n    pass\n"
IMPORTS = {f"tests/test_{n}.py": f"from m import f{n}\ndef test_x(): f{n}()\n" for n in range(4)}
EACH = "".join(f"def test_{n}(): assert m.f({n}) == {n}\n" for n in range(4))
MODULES = {
    f"test_{n}.py": f"from u{n} import go\n{UNIT}    def test_a(self): go()\n" for n in (0, 1)
}
SCRIPT = (
    "import test from 'node:test'\nimport assert from 'node:assert'\nimport { f } from './m.mjs'\n"
)
SCRIPT += "for (const i of [0, 1]) test('f' + i, () => assert.equal(f(i), i))\n"
# Every version after the first is closer to done than the one before it.
CLOSER: dict[str, tuple[tuple[str, ...], list[dict[str, str]]]] = {
    "unittest subtests": (
        UNITTEST,
        [{"test_m.py": SUBTESTS, "m.py": first(0)}, *({"m.py": first(n)} for n in (2, 3, 4))],
    ),
    "a unittest class that cannot start": (
        UNITTEST,
        [
            {
                "test_m.py": CLASS,
                "test_n.py": f"{UNIT}    def test_n(self): pass\n",
                "m.py": first(0) + READY.replace("pass", "raise ValueError"),
            },
            {"m.py": first(0) + READY.replace("pass", "raise KeyError")},
            *({"m.py": first(n) + READY} for n in (0, 1, 2)),
        ],
    ),
    "unittest modules that cannot be imported": (
        UNITTEST,
        [
            {**MODULES, "m.py": "#\n", "u0.py": "#\n", "u1.py": "#\n"},
            {"u0.py": "def go(): raise ValueError\n"},
            {"u1.py": "def go(): raise ValueError\n"},
            {"u0.py": "def go(): pass\n", "u1.py": "def go(): pass\n"},
        ],
    ),
    "pytest subtests": (
        PYTEST,
        [
            {
                "pytest.ini": INI,
                "m.py": first(0),
                "test_m.py": "import m\ndef test_all(subtests):\n        "
                + LOOP.format("subtests.test")
                + "assert m.f(i) == i\ndef test_old(): pass\n",
                "test_unit.py": SUBTESTS,
            },
            *({"m.py": first(n)} for n in (2, 3, 4)),
        ],
    ),
    "pytest files that cannot be loaded": (
        PYTEST,
        [{"pytest.ini": INI, "m.py": only(0), **IMPORTS}, *({"m.py": only(n)} for n in (1, 2, 4))],
    ),
    "pytest files that load and then fail": (
        PYTEST,
        [
            {"pytest.ini": INI, "m.py": only(0), **IMPORTS},
            {"m.py": only(3)},
            {"m.py": only(4).replace("return 3", "raise ValueError").replace("return 2", "1 / 0")},
            {"m.py": only(4).replace("return 3", "raise ValueError")},
            {"m.py": only(4)},
        ],
    ),
    "pytest stops at the first failure": (
        PYTEST,
        [
            {
                "pytest.ini": f"{INI}addopts = -x\n",
                "test_m.py": "import m\n" + EACH,
                "m.py": first(0),
            },
            *({"m.py": first(n)} for n in (1, 2, 3, 4)),
        ],
    ),
    "a node file that cannot be loaded": (
        NODE,
        [
            {"m.test.mjs": SCRIPT, "m.mjs": "export const other = 1\n"},
            {"m.mjs": "export const more = 1\n"},
            *({"m.mjs": f"export const f = i => i < {n} ? i : -1\n"} for n in (0, 1, 2)),
        ],
    ),
}


@MAC
@pytest.mark.parametrize("name", CLOSER)
def test_every_step_closer_earns_the_next_repair(name: str, repo: Path) -> None:
    argv, versions = CLOSER[name]
    if not argv[0]:
        pytest.skip("node is not installed")
    seen, attempts = rounds(repo, argv, *versions)
    told = [(one.detail, one.evidence.get("since_repair")) for one in seen]
    assert [one.status for one in seen] == ["FAIL"] * (len(seen) - 1) + ["PASS"], told
    assert not any(one.evidence.get("repair_blocked") for one in seen), told
    moves = [one.evidence["since_repair"] for one in seen[1:]]
    assert all(move["cleared"] and not move["broke"] for move in moves), told
    assert stalled(attempts) == ""


SKIPPED = "import pytest\npytestmark = pytest.mark.skip\ndef test_x(): pass\n"
# A green suite that no longer holds the work it started with.
GONE: dict[str, tuple[str, dict[str, str], str]] = {
    "a test with subtests is deleted": (
        "unittest subtests",
        {"test_m.py": f"{UNIT}    def test_old(self): pass\n", "m.py": first(4)},
        "1 test that failed at the start no longer runs (test_all (test_m.T.test_all))",
    ),
    "a class is deleted": (
        "a unittest class that cannot start",
        {"test_m.py": f"{UNIT}    pass\n"},
        "1 test that failed at the start no longer runs (setUpClass (test_m.T))",
    ),
    "a file is deleted": (
        "pytest files that cannot be loaded",
        # The other files hold more tests than there were errors, so the totals add up.
        {"m.py": only(4), "tests/test_3.py": "", "tests/test_0.py": EACH.replace("m.f", "int")},
        "1 test file that could not be loaded at the start no longer runs (tests/test_3.py)",
    ),
    "a file is skipped": (
        "pytest files that cannot be loaded",
        {"m.py": only(4), "tests/test_3.py": SKIPPED},
        "1 test file that could not be loaded at the start no longer runs (tests/test_3.py)",
    ),
}


@MAC
@pytest.mark.parametrize("name", GONE)
def test_a_green_suite_without_the_failing_tests_is_lost_evidence(name: str, repo: Path) -> None:
    start, files, words = GONE[name]
    argv, versions = CLOSER[start]
    (seen,), _ = rounds(repo, argv, versions[0], files)
    assert seen.status == "FAIL" and seen.evidence["evidence_lost"], seen.detail
    assert words in seen.evidence["repair_blocked"], seen.evidence["repair_blocked"]


@MAC
@pytest.mark.parametrize(
    "own",
    [
        "import pytest\nfrom m import f\npytestmark = pytest.mark.skipif(True, reason='key')\n"
        "def test_live(): assert f(1) == 1\n",
        "import pytest\nfrom m import f\npytest.skip('later', allow_module_level=True)\n",
        "from m import f\n# No test yet.\n",
    ],
    ids=["skips its tests", "skips itself", "holds no tests"],
)
def test_a_file_that_the_project_skips_itself_does_not_refuse_finished_work(
    own: str, repo: Path
) -> None:
    """One missing colon kept both files from loading. Nobody changed either of them."""
    start = {
        "pytest.ini": INI,
        "m.py": "def f(i)\n    return i\n",
        "tests/test_one.py": "from m import f\ndef test_one(): assert f(1) == 1\n",
        "tests/test_live.py": own,
    }
    (seen,), _ = rounds(repo, PYTEST, start, {"m.py": first(2)})
    assert seen.status == "PASS", seen.detail


SCRIPT_OF_ITS_OWN = """import m, time
wrong = [n for n in range(6) if m.f(n) != n]
for n in wrong:
    print("wrong answer for", n)
print("took", time.perf_counter(), "s")
raise SystemExit(bool(wrong))
"""


@MAC
def test_a_command_that_names_no_tests_earns_a_repair_when_its_output_changed(repo: Path) -> None:
    start = {"check.py": SCRIPT_OF_ITS_OWN, "m.py": first(0)}
    closer = [{"m.py": first(count)} for count in (2, 4, 6)]
    seen, attempts = rounds(repo, (PY, "check.py"), start, *closer)
    assert [one.status for one in seen] == ["FAIL", "FAIL", "PASS"]
    assert seen[1].evidence["since_repair"]["changed_output"] is True
    assert stalled(attempts) == ""


@MAC
def test_a_command_that_says_the_same_again_ends_the_repairs(repo: Path) -> None:
    start = {"check.py": SCRIPT_OF_ITS_OWN, "m.py": first(0)}
    again = {"m.py": first(2) + "# Another try.\n"}
    _, attempts = rounds(repo, (PY, "check.py"), start, {"m.py": first(2)}, again)
    assert stalled(attempts) == "the last repair did not change its output"
    assert remaining(attempts)[0] == "the tests check still fails"


@MAC
def test_a_run_that_stops_at_its_first_failure_loses_no_tests(repo: Path) -> None:
    """With -x a test that breaks early hides the one that failed at the start."""
    start = {
        "pytest.ini": f"{INI}addopts = -x\n",
        "m.py": "def a(): return 1\ndef b(): raise NotImplementedError\n",
        "tests/test_a.py": "import m\ndef test_a(): assert m.a() == 1\n",
        "tests/test_b.py": "import m\ndef test_b(): assert m.b() == 2\n",
    }
    done = {"m.py": "def a(): return 1\ndef b(): return 2\n"}
    broke = {"m.py": "def a(): return 0\ndef b(): return 2\n"}
    (first_try, last), _ = rounds(repo, PYTEST, start, broke, done)
    assert first_try.evidence["new"] == ["FAILED tests/test_a.py::test_a"], first_try.detail
    assert "repair_blocked" not in first_try.evidence and last.status == "PASS"


@MAC
def test_an_error_in_the_log_of_an_app_is_not_a_failing_test(repo: Path) -> None:
    start = {
        "pytest.ini": INI,
        "m.py": "import logging\nlog = logging.getLogger('app')\nDONE = 1\n"
        "def get(n):\n    if n < DONE:\n        return n\n    log.error('page %s failed', n)\n",
        "tests/test_m.py": "import m\n"
        + "".join(f"def test_{n}(): assert m.get({n}) == {n}\n" for n in range(4)),
    }
    better = {"m.py": start["m.py"].replace("DONE = 1", "DONE = 3")}
    (seen,), _ = rounds(repo, PYTEST, start, better)
    assert seen.evidence["starting"] == {"failed": 3, "cleared": 2}, seen.detail
    assert seen.evidence["existing"] == ["FAILED tests/test_m.py::test_3 - AssertionError"] or (
        seen.evidence["existing"][0].startswith("FAILED tests/test_m.py::test_3")
    )


@MAC
def test_a_repair_that_stops_a_suite_from_loading_or_passing_has_broken_it(repo: Path) -> None:
    argv, versions = CLOSER["pytest files that cannot be loaded"]
    _, attempts = rounds(repo, argv, versions[0], {"m.py": only(1)}, {"m.py": only(1) + "#\n"})
    left, _ = remaining(attempts)
    assert left == "3 test files still cannot be loaded (tests/test_1.py, tests/test_2.py, " + (
        "tests/test_3.py)"
    )
    assert stalled(attempts) == "the last repair fixed none of them"


@MAC
def test_a_repair_that_breaks_loading_names_the_file(repo: Path) -> None:
    failing = {"pytest.ini": INI, "m.py": first(0), "tests/test_m.py": "import m\n" + EACH}
    _, attempts = rounds(repo, PYTEST, failing, {"m.py": first(3)}, {"m.py": "def f(:\n"})
    assert stalled(attempts) == "the last repair broke 1 test file (tests/test_m.py)"


@MAC
def test_a_green_check_without_test_names_that_turns_red_ends_the_repairs(repo: Path) -> None:
    argv, versions = CLOSER["a node file that cannot be loaded"]
    if not argv[0]:
        pytest.skip("node is not installed")
    done = {"m.mjs": "export const f = i => i\n"}
    _, attempts = rounds(repo, argv, versions[0], done, {"m.mjs": "export const f = i => -i\n"})
    assert stalled(attempts) == "the last repair broke the tests check"


# ----------------------------------------------------------------------- whole runs


def project(repo: Path, count: int = 6) -> None:
    """One unfinished function per test. Each answer is its own number."""
    body = "".join(f"def f{n}():\n    raise NotImplementedError\n" for n in range(count))
    (repo / "maths.py").write_text(body)
    (repo / "extra.py").write_text("VALUE = 0\n")
    (repo / "tests/test_it.py").unlink()
    (repo / "tests/test_maths.py").write_text(
        "import maths\n"
        + "".join(f"def test_{n}():\n    assert maths.f{n}() == {n}\n" for n in range(count))
        + "def test_old():\n    assert True\n"
    )
    (repo / "pytest.ini").write_text("[pytest]\npythonpath = .\n")
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", "unfinished")


def crew(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    done: list[int],
    *,
    count: int = 6,
    file: str = "maths.py",
    extra: str = "",
) -> None:
    """Builders that have finished ``done[k]`` functions after their k-th turn on the work."""
    directory = install_codex(
        tmp_path,
        monkeypatch,
        f"""
import re, subprocess
log = subprocess.run(["git", "log", "--format=%s"], cwd=work, capture_output=True, text=True)
turn = len(re.findall(r"^team (?:flow: (?:build|repair)|build: round)", log.stdout, re.M))
done = {done!r}[min(turn, {len(done) - 1})]
if "Add a client" not in prompt.split("## Your part")[-1] or "## Your part" not in prompt:
    (work / "maths.py").write_text("".join(
        f"def f{{n}}():\\n    " + (f"return {{n}}" if n < done else "raise NotImplementedError")
        + "\\n" for n in range({count})) + f"# turn {{turn}}\\n")
{extra}
""",
    )
    script = directory / "claude"
    script.write_text(f"""#!{PY}
import sys, json
if "--help" in sys.argv:
    print("--model")
    sys.exit(0)
task = sys.stdin.read()
if "read-only recovery planner" in task:
    reply = {{"action": "repair", "reason": "unfinished functions remain",
             "task": "Finish the remaining functions", "files": [{file!r}]}}
elif "## Scope check" in task:
    reply = {{"approved": True, "scope_ok": True, "findings": []}}
else:
    reply = {{"parts": [{{"id": "maths", "task": "Finish the functions", "files": ["maths.py"]}}],
             "fixes": {{"tests": "maths.py"}}}}
print(json.dumps({{"type": "result", "result": json.dumps(reply), "is_error": False}}))
""")
    script.chmod(0o700)


def proposal(repo: Path, text: str) -> dict[str, Any]:
    found = intent.resolve(
        repo.parent,
        {
            "text": text,
            "conversational": True,
            "draft": {"repo": str(repo), "checks": [f"tests={PY} -m pytest -q"]},
            "models": ["claude:sonnet", ASTRA, FABLE],
        },
    )
    assert found["intent"] == "engineering", found
    return found


def steps(result: dict[str, Any]) -> list[str]:
    return [e["step"] for e in events(result) if e["kind"] == "agent_started"]


@MAC
@pytest.mark.parametrize("text", [ONE, TEAM])
def test_progress_leads_to_the_next_repair_until_the_project_works(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, text: str
) -> None:
    project(repo)
    crew(tmp_path, monkeypatch, [3, 5, 6])
    code, result = go(tmp_path, capsys, proposal(repo, text)["spec"])
    assert code == 0 and result["ok"], result["reason"]
    checks = [e for e in events(result) if e["kind"] == "check"]
    assert [e["status"] for e in checks] == ["FAIL", "FAIL", "PASS"]
    assert [len(e.get("existing", [])) for e in checks] == [3, 1, 0]
    assert steps(result).count("repair") == 2 and steps(result)[-1] == "review"
    delivery.accept(Path(result["run_dir"]), result["revision"], ["maths.py"])
    done = subprocess.run([PY, "-m", "pytest", "-q"], cwd=repo, capture_output=True, text=True)
    assert "7 passed" in done.stdout


@MAC
@pytest.mark.parametrize("text", [ONE, TEAM])
def test_a_repair_without_progress_stops_and_says_what_is_left(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, text: str
) -> None:
    project(repo)
    crew(tmp_path, monkeypatch, [4, 4, 6])
    code, result = go(tmp_path, capsys, proposal(repo, text)["spec"])
    assert code == 1 and steps(result).count("repair") == 1  # the third turn never happens
    assert "2 tests still fail" in result["reason"], result["reason"]
    assert "tests/test_maths.py::test_4" in result["reason"]
    assert "4 of the 6 tests that failed at the start now pass" in result["reason"]
    assert "original revision" not in result["reason"]


@MAC
@pytest.mark.parametrize("text", [ONE, TEAM])
def test_tests_that_the_sandbox_blocks_do_not_hold_back_the_others(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, text: str
) -> None:
    """Six tests can be repaired. The seventh writes to the home folder, which no repair may."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    project(repo)
    (repo / "tests/test_home.py").write_text(
        "from pathlib import Path\ndef test_home():\n    (Path.home() / '.notes-app').mkdir()\n"
    )
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", "more tests")
    crew(tmp_path, monkeypatch, [3, 5, 6, 6])
    code, result = go(tmp_path, capsys, proposal(repo, text)["spec"])
    # Two repairs clear the rest. The blocked test buys no third one and never counts as passed.
    assert code == 1 and steps(result).count("repair") == 2, result["reason"]
    blocked = "the check sandbox blocked access to ~/.notes-app (test_home)"
    assert f"{blocked}. {SANDBOX_HELP}" in result["reason"], result["reason"]
    checks = [e for e in events(result) if e["kind"] == "check"]
    assert [e.get("blocked_tests") for e in checks] == [["test_home"]] * 2 + [None]
    prompts = [e["task"] for e in events(result) if e["kind"] == "agent_started"]
    assert any('not the code. Leave them: ["test_home"]' in prompt for prompt in prompts)


@MAC
@pytest.mark.parametrize("text", [ONE, TEAM])
def test_a_suite_that_cannot_run_at_all_does_not_hold_back_another(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, text: str
) -> None:
    """The home suite needs a folder that the sandbox closes. The maths suite can be repaired."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    project(repo)
    (repo / "home").mkdir()
    (repo / "home/test_home.py").write_text(
        "from pathlib import Path\n(Path.home() / '.notes-app').mkdir()\ndef test_home(): pass\n"
    )
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", "a second suite")
    crew(tmp_path, monkeypatch, [3, 6, 6, 6])
    checks = [f"tests={PY} -m pytest -q tests", f"home={PY} -m pytest -q home"]
    body = {"text": text, "conversational": True, "models": [ASTRA, FABLE]}
    found = intent.resolve(repo.parent, {**body, "draft": {"repo": str(repo), "checks": checks}})
    code, result = go(tmp_path, capsys, found["spec"])
    # One repair clears the maths suite. The home suite buys no other and never passes.
    assert code == 1 and steps(result).count("repair") == 1, result["reason"]
    assert result["gates"] == {"tests": "pass", "home": "fail", "review": "not run"}
    assert "the check sandbox blocked access to ~/.notes-app" in result["reason"]
    prompts = [e["task"] for e in events(result) if e["kind"] == "agent_started"]
    assert any("This Mac cannot run home. Leave it" in prompt for prompt in prompts)


@MAC
def test_a_suite_that_cannot_run_stops_a_request_for_something_else(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    red = {"status": "FAIL", "blocked": "", "issue": "", "missing": None}
    shut = {**red, "blocked": "the check sandbox blocked access to ~/.notes-app"}
    assert "home blocked before building" in build.baseline_blocker({"maths": red, "home": shut})
    covered = {**red, "scope": "all"}
    assert not build.baseline_blocker({"maths": covered, "home": {**shut, "scope": "all"}})
    assert build.baseline_blocker({"home": {**shut, "scope": "all"}})


@MAC
@pytest.mark.parametrize("text", [ONE, TEAM])
def test_a_repair_that_changes_nothing_says_what_is_left(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, text: str
) -> None:
    project(repo)
    idle = 'if turn:\n    subprocess.run(["git", "checkout", "-q", "HEAD", "--", "."], cwd=work)'
    crew(tmp_path, monkeypatch, [4], extra=idle)
    code, result = go(tmp_path, capsys, proposal(repo, text)["spec"])
    assert code == 1 and steps(result).count("repair") == 1
    assert result["stop"]["what"] == (
        "The last repair changed nothing, so 2 tests still fail (tests/test_maths.py::test_4, "
        "tests/test_maths.py::test_5). 4 of the 6 tests that failed at the start now pass."
    )
    assert result["stop"]["next"] == "Open a new plan to try again, or finish the rest yourself."


@MAC
def test_one_repair_goes_on_when_its_test_file_loads_again(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """The file could not be loaded at the start, so none of its tests had a name yet."""
    project(repo)
    (repo / "maths.py").write_text("#\n")
    (repo / "tests/test_maths.py").write_text(
        "from maths import f5\nimport maths\n"
        + "".join(f"def test_{n}(): assert maths.f{n}() == {n}\n" for n in range(6))
    )
    sh(repo, "commit", "-qam", "unfinished")
    crew(tmp_path, monkeypatch, [4, 6])
    code, result = go(tmp_path, capsys, proposal(repo, "Finish the maths feature.")["spec"])
    assert code == 0 and steps(result).count("repair") == 1, result["reason"]


@MAC
def test_a_repair_that_breaks_something_else_is_not_progress(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    project(repo)
    (repo / "tests/test_extra.py").write_text(
        "import extra\ndef test_extra():\n    assert extra.VALUE == 0\n"
    )
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", "more tests")
    crew(
        tmp_path,
        monkeypatch,
        [3, 5, 6],
        file="extra.py",
        extra='if turn:\n    (work / "extra.py").write_text("VALUE = 1\\n")\n'
        '    subprocess.run(["git", "checkout", "-q", "HEAD", "--", "maths.py"], cwd=work)',
    )
    code, result = go(tmp_path, capsys, proposal(repo, ONE)["spec"])
    assert code == 1 and steps(result).count("repair") == 1
    assert "broke 1 test" in result["reason"], result["reason"]
    assert "tests/test_extra.py::test_extra" in result["reason"]


@MAC
def test_an_unrelated_request_says_the_failures_were_there_before(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    project(repo)
    crew(tmp_path, monkeypatch, [0], extra='(work / "page.py").write_text("PAGE = 1\\n")')
    code, result = go(tmp_path, capsys, proposal(repo, "Add a login page in page.py.")["spec"])
    assert code == 1 and "repair" not in steps(result)
    assert "already failed before this run" in result["reason"], result["reason"]
    prompt = next(e for e in events(result) if e["kind"] == "agent_started")["task"]
    assert "not repair instructions" in prompt


@MAC
def test_the_builder_and_reviewer_are_told_which_failures_are_theirs(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    project(repo)
    crew(tmp_path, monkeypatch, [3, 6])
    code, result = go(tmp_path, capsys, proposal(repo, ONE)["spec"])
    assert code == 0, result["reason"]
    prompts = {e["step"]: e["task"] for e in events(result) if e["kind"] == "agent_started"}
    for step in ("build", "recover", "repair", "review"):
        assert "part of this job" in prompts[step], step
        assert "not repair instructions" not in prompts[step], step
    assert "NotImplementedError" in prompts["repair"]


@MAC
def test_a_repair_may_reach_the_file_that_holds_the_remaining_failure(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """The first build never touched extra.py. The request still covers its failing test."""
    project(repo, 2)
    (repo / "tests/test_extra.py").write_text(
        "import extra\ndef test_extra():\n    assert extra.VALUE == 1\n"
    )
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", "more tests")
    crew(
        tmp_path,
        monkeypatch,
        [2],
        count=2,
        file="extra.py",
        extra='if "## One approved repair" in prompt:\n'
        '    (work / "extra.py").write_text("VALUE = 1\\n")\n'
        '    subprocess.run(["git", "checkout", "-q", "HEAD", "--", "maths.py"], cwd=work)',
    )
    code, result = go(tmp_path, capsys, proposal(repo, ONE)["spec"])
    assert code == 0, result["reason"]
    assert sh(repo, "show", result["revision"] + ":extra.py") == "VALUE = 1\n"


@MAC
def test_the_command_line_build_owns_the_same_failures(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    project(repo)
    crew(tmp_path, monkeypatch, [3, 5, 5, 6])
    command = ["build", ONE, "--repo", str(repo), "--agent", "codex", "--rounds", "4", "--json"]
    command += ["--check", f"tests={PY} -m pytest -q", "--out", str(tmp_path / "builds")]
    assert cli.main(command) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["rounds"] == 3, result["reason"]  # 3, then 5, then no progress
    assert "1 test still fails" in result["reason"], result["reason"]


@MAC
def test_files_that_cannot_be_loaded_are_repaired_step_by_step(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """pytest runs no test at all while one file cannot be loaded."""
    project(repo)
    (repo / "tests/test_maths.py").unlink()
    (repo / "maths.py").write_text("#\n")
    for number in range(4):
        (repo / f"tests/test_{number}.py").write_text(
            f"from maths import f{number}\ndef test_x(): assert f{number}() == {number}\n"
        )
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", "unfinished")
    only_done = "".join(["f'def f{n}(): return {n}", "\\n'"])
    write = f"(work / 'maths.py').write_text(''.join({only_done} for n in range(done)) + '#')"
    crew(tmp_path, monkeypatch, [1, 2, 3, 4], extra=write)
    code, result = go(tmp_path, capsys, proposal(repo, ONE)["spec"])
    assert code == 0 and steps(result).count("repair") == 3, result["reason"]


MISSING = "from shop.cart import total\ndef test_total():\n    assert total([1, 2]) == 3\n"


def shop(repo: Path, test: str = MISSING, **files: str) -> None:
    (repo / "tests/test_it.py").unlink()
    for name, text in {"tests/test_shop.py": test, "pytest.ini": INI, **files}.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", "unfinished")


@MAC
@pytest.mark.parametrize(
    ("text", "files", "starts"),
    [
        ("Finish this project.", {"shop/__init__.py": ""}, True),
        ("Create shop/cart.py with a total function.", {"shop/__init__.py": ""}, True),
        # Other work, a package that is not here at all, and one that is only out of reach.
        ("Add a login page.", {"shop/__init__.py": ""}, False),
        ("Finish this project.", {}, False),
        ("Finish this project.", {"lib/shop/cart.py": "total = sum\n"}, False),
    ],
)
def test_a_module_that_is_not_written_yet_is_work_and_not_a_broken_environment(
    text: str, files: dict[str, str], starts: bool, repo: Path
) -> None:
    shop(repo, **files)
    check, base = build.CheckSpec("tests", PYTEST), sh(repo, "rev-parse", "HEAD").strip()
    with EventLog(repo.parent / "baseline.jsonl") as log:
        records = build.capture_baseline(
            [check], repo, base, build.ProcessRunner(), log, sandbox=True, timeout=30, task=text
        )
    blocker = build.baseline_blocker(records)
    assert ("" if starts else "could not import shop") in blocker, blocker
    assert bool(blocker) is not starts, blocker


@MAC
def test_finishing_a_project_can_begin_with_a_module_that_is_missing(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    shop(repo, **{"shop/__init__.py": "", "maths.py": "#\n"})
    write = '(work / "shop/cart.py").write_text("total = sum\\n")'
    crew(tmp_path, monkeypatch, [1], extra=write)
    code, result = go(tmp_path, capsys, proposal(repo, "Finish this project.")["spec"])
    assert code == 0, result["reason"]
    assert sh(repo, "show", result["revision"] + ":shop/cart.py") == "total = sum\n"


def test_a_proposal_shows_the_repairs_and_the_failures_it_covers(
    repo: Path, offline_cli: None
) -> None:
    whole = proposal(repo, ONE)
    assert whole["spec"]["limits"]["cycles"] == 3
    assert whole["spec"]["limits"]["calls"] == 10  # plan, build, three guided repairs, two reviews
    assert "part of this job. Another repair starts only if" in whole["checked"]["failing_tests"]
    for fewer in (" No repairs.", " Allow one repair."):  # then there is no other repair to start
        note = proposal(repo, ONE + fewer)["checked"]["failing_tests"]
        assert note == "Tests that already fail are part of this job.", fewer
    checked = workflow.validate(whole["spec"])
    assert checked.bounds["tests>recover:fail"] == 3 and checked.bounds["review>recover:fail"] == 1
    other = proposal(repo, "Add a login page.")
    assert other["spec"]["limits"]["cycles"] == 1
    assert "not part of this job" in other["checked"]["failing_tests"]
    assert proposal(repo, ONE + " Allow one repair.")["spec"]["limits"]["cycles"] == 1
    team = proposal(repo, TEAM)["spec"]
    assert team["limits"]["calls"] == 11 and team["limits"]["cycles"] == 3
    # A smaller call limit leaves room for fewer repairs. The graph cannot exceed the limits.
    small = workflow.validate(proposal(repo, ONE + " Limit to 7 calls.")["spec"])
    assert small.bounds["tests>recover:fail"] == 2 and small.limits.cycles == 2
    edges = {edge["from"]: edge for edge in whole["spec"]["edges"] if edge["to"] == "recover"}
    edges["tests"]["max"] = 9
    assert workflow.validate(whole["spec"]).bounds["tests>recover:fail"] == 3
    edges["review"]["max"] = 2
    with pytest.raises(ArenaError):
        workflow.validate(whole["spec"])


def test_older_snapshots_without_totals_still_compare() -> None:
    record = snapshot("pytest", seen(*NAMES[:2], passed=10))
    for key in ("passed_tests", "excluded_tests", "failed_tests"):
        record.pop(key, None)
    after = seen(NAMES[0], passed=11, passes=frozenset({NAMES[1]}))
    assert compare("pytest", after, "base", record, targeted=True)["targeted_failure"]
