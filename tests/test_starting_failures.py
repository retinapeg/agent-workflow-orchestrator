"""Projects that start with failing tests. Offline stand-ins only.

A request for a working project owns those failures. Progress has to be shown by the very
tests that failed: a missing, skipped or renamed test proves nothing.
"""

# ruff: noqa: F811 (shared fixtures are injected by name)
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_arena import build, cli, delivery, intent, project_intent, workflow
from agent_arena.errors import ArenaError
from agent_arena.verification import Observation, compare, snapshot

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
    assert found.passes == {"test_app.py::test_row[1]"}, found.output
    # A project folder with settings of its own: names still match pytest's own summary.
    (tmp_path / "pytest.ini").unlink()
    (tmp_path / "part").mkdir()
    (tmp_path / "part/pytest.ini").write_text("[pytest]\n")
    (tmp_path / "test_app.py").rename(tmp_path / "part/test_app.py")
    nested = build.CheckSpec("tests", (*check.argv, "part"))
    found = build._observe(nested, tmp_path, build.ProcessRunner(), True, "", 30)
    assert found.passes == {"part/test_app.py::test_row[1]"}, found.output
    assert "FAILED part/test_app.py::test_row[2]" in found.output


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


ONE = "Make all the tests pass."
TEAM = "Use a team of agents to get this project working and tested."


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


def test_a_proposal_shows_the_repairs_and_the_failures_it_covers(
    repo: Path, offline_cli: None
) -> None:
    whole = proposal(repo, ONE)
    assert whole["spec"]["limits"]["cycles"] == 3
    assert whole["spec"]["limits"]["calls"] == 10  # plan, build, three guided repairs, two reviews
    assert "are part of this job" in whole["checked"]["failing_tests"]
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
