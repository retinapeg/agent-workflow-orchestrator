"""What ends a night and what does not. Offline stand-ins only, as in ``test_night.py``."""

# ruff: noqa: F811 (shared fixtures are injected by name)
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agent_arena import delivery, flow, night, workflow

from .test_flow import events, go, no_prices, repo, resume, sh  # noqa: F401
from .test_night import DIRECT, GUIDED, calls, crew, notes, plan
from .test_power import recover
from .test_starting_failures import MAC, project

pytestmark = pytest.mark.usefixtures("no_prices")
# What a broken build does to the whole test run: it never ends, or pytest cannot start it.
HANGS = "import maths, time\nif hasattr(maths, 'BROKEN'):\n    time.sleep(60)\n"
STOPS = "import maths\nassert not hasattr(maths, 'BROKEN')\n"


def with_conftest(repo: Path, count: int, conftest: str) -> None:
    project(repo, count)
    (repo / "tests/conftest.py").write_text(conftest)
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", "conftest")


@MAC
@pytest.mark.parametrize("models", [GUIDED, DIRECT])
@pytest.mark.parametrize("conftest", [HANGS, STOPS], ids=["hangs", "cannot start"])
def test_a_first_build_that_breaks_the_whole_test_run_is_repaired(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    conftest: str,
    models: list[str],
) -> None:
    """The tests ran at the start, so the build did this and a repair can undo it."""
    monkeypatch.setitem(flow.TIMEOUTS, "check", 4)
    with_conftest(repo, 3, conftest)
    crew(tmp_path, monkeypatch, codex={"breaks": [1]})
    code, result = go(tmp_path, capsys, plan(repo, models=models))
    assert code == 0, result["reason"]
    # The repair of the broken run left one failure, which counts as progress.
    assert calls(tmp_path) == ["codex", "codex", "codex 2"] and notes(result) == []


@MAC
def test_a_test_run_that_stays_broken_gets_both_tools_and_ends(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    with_conftest(repo, 2, STOPS)
    broken = {"breaks": list(range(1, 99))}
    crew(tmp_path, monkeypatch, codex=broken, claude=broken)
    code, result = go(tmp_path, capsys, plan(repo, models=DIRECT))
    assert code == 1 and calls(tmp_path) == ["codex", "codex", "claude"], result["reason"]
    assert "tests check (Claude and Codex could not repair it)" in result["night"]["Left"]


@MAC
def test_a_repair_that_settles_an_objection_is_kept_when_the_reviewer_finds_another(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    project(repo, 2)
    found = [["maths.py:2 has no docstring"], ["maths.py:4 uses a magic number"]]
    crew(tmp_path, monkeypatch, codex={"pace": 2}, claude={"refuse": found})
    code, result = go(tmp_path, capsys, plan(repo))
    assert code == 0, result["reason"]
    assert calls(tmp_path) == ["codex"] * 3 and notes(result) == []
    told = [e["task"] for e in events(result) if e["kind"] == "agent_started" and "task" in e]
    asked = [task for task in told if "## Recorded failure" in task]
    assert "no docstring" in asked[0] and "magic number" in asked[1]


@MAC
def test_a_reviewer_who_always_finds_something_new_cannot_use_the_whole_night(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    project(repo, 2)
    words = ["unclear", "untested", "unused", "unsafe", "unsorted", "untyped", "unnamed"]
    fussy = {"pace": 2, "refuse": [[f"maths.py:2 is {word}"] for word in words]}
    crew(tmp_path, monkeypatch, codex=fussy, claude=fussy)
    monkeypatch.setattr(night, "GUESSES", 2)
    code, result = go(tmp_path, capsys, plan(repo))
    assert code == 1 and calls(tmp_path) == ["codex"] * 4 + ["claude"], result["reason"]
    # The last message names the objection to the version that was kept.
    assert "maths.py:2 is unused" in result["night"]["Left"]


@MAC
def test_a_build_that_ran_out_of_its_step_time_is_judged_by_the_checks(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setitem(flow.NIGHT_TIMEOUTS, "build", 4)
    project(repo, 4)
    crew(tmp_path, monkeypatch, codex={"pace": 2})
    tool = tmp_path / "bin/codex"  # it writes two functions and then goes on for ever
    text = tool.read_text()
    assert text.count('\nsay("done")\n') == 1
    slow = '\nif job == "build" and turn == 1:\n    time.sleep(60)\nsay("done")\n'
    tool.write_text(text.replace('\nsay("done")\n', slow))
    code, result = go(tmp_path, capsys, plan(repo))
    assert code == 0, result["reason"]
    assert calls(tmp_path) == ["codex", "codex 2"] and notes(result) == []
    checks = [e for e in events(result) if e["kind"] == "check"]
    assert [e["status"] for e in checks] == ["FAIL", "PASS"]
    assert "2 tests failed at the start and now pass" in checks[0]["detail"]
    said = [e["message"] for e in events(result) if e.get("what") == "partial"]
    assert said == ["The time for the build step ran out. The checks judge what it finished."]
    delivery.accept(Path(result["run_dir"]), result["revision"], ["maths.py"])


def cut_off(tmp_path: Path) -> None:
    """The first build writes what it can and then goes on until its step time is over."""
    tool = tmp_path / "bin/codex"
    text, end = tool.read_text(), '\nsay("done")\n'
    assert text.count(end) == 1
    slow = '\nif job == "build" and turn == 1:\n    time.sleep(60)'
    tool.write_text(text.replace(end, slow + end))


def seen_by_reviewers(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    evidence, told = flow.Engine._review_evidence, []

    def seen(*args: Any) -> str:
        told.append(str(evidence(*args)))
        return told[-1]

    monkeypatch.setattr(flow.Engine, "_review_evidence", seen)
    return told


@MAC
@pytest.mark.parametrize("reviewed", [True, False])
def test_a_build_that_ran_out_of_time_is_not_called_complete_without_a_review(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, reviewed: bool
) -> None:
    """The tests pass and miss the functions that it had no time for."""
    monkeypatch.setitem(flow.NIGHT_TIMEOUTS, "build", 4)
    project(repo, 4)
    (repo / "tests/test_maths.py").write_text(
        "import maths\n\n\ndef test_it():\n    assert maths\n"
    )
    sh(repo, "commit", "-qam", "the tests pass")
    crew(tmp_path, monkeypatch, codex={"pace": 2})
    cut_off(tmp_path)
    told = seen_by_reviewers(monkeypatch)
    text = "Finish the four functions in maths.py overnight." + " No review." * (not reviewed)
    code, result = go(tmp_path, capsys, plan(repo, text, DIRECT))
    assert code == 0, result["reason"]
    if reviewed:
        assert "The builder ran out of time before it had finished. Reject the change" in told[-1]
        assert result["night"]["Left"] == "Nothing."
    else:
        left = "The time for the build step ran out, and no step reviewed whether something is"
        assert result["night"]["Left"] == f"{left} missing."


@MAC
@pytest.mark.parametrize("models", [GUIDED, DIRECT], ids=["planner", "direct"])
@pytest.mark.parametrize("why", ["the reviewer misses them", "a test needs them"])
def test_a_repair_may_finish_files_that_a_cut_off_build_never_reached(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    why: str,
    models: list[str],
) -> None:
    """One file exists and one does not. Nobody has touched either of them yet."""
    monkeypatch.setitem(flow.NIGHT_TIMEOUTS, "build", 4)
    project(repo, 1)
    (repo / "words.py").write_text("def word():\n    raise NotImplementedError\n")
    test = "import maths\n\n\ndef test_it():\n    assert maths\n"
    if why == "a test needs them":
        test += "\n\ndef test_more():\n    import fresh, words\n    assert fresh and words.word()\n"
    (repo / "tests/test_maths.py").write_text(test)
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", "two more files")
    crew(tmp_path, monkeypatch)
    cut_off(tmp_path)
    changes = {
        '"files": [holds(focus)]': '"files": ["words.py", "fresh.py"]',
        "given = re.search(r'Files assigned": (
            'if job == "build" and turn > 1:\n'
            '    (work / "words.py").write_text("def word():\\n    return 1\\n")\n'
            '    (work / "fresh.py").write_text("NEW = 1\\n")\n'
            '    say("done")\n'
            "given = re.search(r'Files assigned"
        ),
        'wrong = rules["refuse"][turn - 1] if turn <= len(rules["refuse"]) else []': (
            'wrong = [] if (work / "fresh.py").exists() else ["words.py is not finished"]'
        ),
    }
    for name in ("codex", "claude"):
        tool = tmp_path / "bin" / name
        text = tool.read_text()
        for old, new in changes.items():
            assert text.count(old) == 1, old
            text = text.replace(old, new)
        tool.write_text(text)
    code, result = go(tmp_path, capsys, plan(repo, models=models))
    assert code == 0, result["reason"]
    assert notes(result) == []
    changed = sh(repo, "diff", "--name-only", f"main..{result['revision']}").split()
    assert changed == ["fresh.py", "maths.py", "words.py"]


@MAC
def test_a_review_without_a_verdict_is_asked_for_again_later(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(flow, "LIMIT_RETRY", 0.3)
    project(repo, 2)
    crew(tmp_path, monkeypatch, codex={"pace": 2}, claude={"down": {"review": [1, 2]}})
    code, result = go(tmp_path, capsys, plan(repo))
    assert code == 0, result["reason"]
    assert calls(tmp_path, "review") == ["claude"] * 3 and calls(tmp_path) == ["codex"]
    said = [e["message"] for e in events(result) if e.get("what") == "waiting"]
    assert len(said) == 1
    assert said[0].startswith("The review step gave no verdict. The work is saved. The next try is")


@MAC
def test_a_usage_limit_after_a_missing_verdict_is_waited_for_until_its_own_time(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """The wait for another verdict was no usage limit, so nothing has outlasted its time."""
    monkeypatch.setattr(flow, "LIMIT_RETRY", 0.3)
    monkeypatch.setattr(flow, "LIMIT_MARGIN", 0.0)
    project(repo, 2)
    refused = {"3": [None, "You've hit your usage limit. Try again in 0.1 seconds."]}
    silent = {"down": {"review": [1, 2]}, "limit": {"review": refused}}
    crew(tmp_path, monkeypatch, codex={"pace": 2}, claude=silent)
    code, result = go(tmp_path, capsys, plan(repo))
    assert code == 0, result["reason"]
    assert calls(tmp_path, "review") == ["claude"] * 4 and calls(tmp_path, "small") == []
    verdict, limit = (e for e in events(result) if e.get("what") == "waiting")
    assert verdict["warning"] == "verdict" and limit["warning"] == "quota"
    assert limit["message"].startswith("Claude's usage limit is reached. The work is saved.")


@MAC
def test_a_run_that_goes_on_after_a_crash_still_says_what_it_waits_for(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(flow, "LIMIT_RETRY", 1.0)
    project(repo, 2)
    crew(tmp_path, monkeypatch, codex={"pace": 2}, claude={"down": {"review": [1, 2]}})
    stand_by, crashed = flow.Engine._stand_by, []

    def cut(self: Any, *args: Any) -> bool:
        if self.waiting and not crashed:
            crashed.append(True)
            raise RuntimeError("power cut")
        return stand_by(self, *args)

    monkeypatch.setattr(flow.Engine, "_stand_by", cut)
    with pytest.raises(RuntimeError, match="power cut"):
        go(tmp_path, capsys, plan(repo))
    before, after = (
        e["message"] for e in events(recover(tmp_path, capsys)) if e.get("what") == "waiting"
    )
    assert before == after and before.startswith("The review step gave no verdict. The work is")


@MAC
def test_a_review_that_never_comes_ends_at_the_limit_and_resume_asks_for_it(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(flow, "LIMIT_RETRY", 0.1)
    project(repo, 2)
    crew(tmp_path, monkeypatch, codex={"pace": 2}, claude={"down": {"review": [1, 99]}})
    code, result = go(tmp_path, capsys, plan(repo), "--limit", "calls=9")
    assert code == 3 and result["state"] == "out of budget", result["reason"]
    assert "pass" not in [said for name, said in result["gates"].items() if "review" in name]
    crew(tmp_path, monkeypatch, codex={"pace": 2})
    monkeypatch.setattr(flow, "LIMIT_RETRY", 3600)  # Resume asks at once
    code, result = resume(tmp_path, capsys, result["run_dir"], "--limit", "calls=99")
    assert code == 0 and calls(tmp_path) == ["codex"], result["reason"]


@MAC
def test_a_reviewer_who_never_answers_is_not_asked_all_night(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(flow, "LIMIT_RETRY", 0.1)
    monkeypatch.setattr(flow, "LIMIT_REPEATS", 2)
    project(repo, 2)
    crew(tmp_path, monkeypatch, codex={"pace": 2}, claude={"down": {"review": [1, 99]}})
    code, result = go(tmp_path, capsys, plan(repo))
    assert code == 1 and result["state"] == "failed" and calls(tmp_path, "review") == ["claude"] * 4
    assert "gave no verdict that could be read, so nothing was approved" in result["reason"]


@MAC
@pytest.mark.parametrize("last", [2, 99])
def test_a_plan_that_no_tool_can_give_is_asked_for_again_a_few_times(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, last: int
) -> None:
    monkeypatch.setattr(flow, "LIMIT_RETRY", 0.1)
    monkeypatch.setattr(flow, "LIMIT_REPEATS", 2)
    project(repo, 2)
    down = {"pace": 2, "down": {"plan": [1, last]}}
    crew(tmp_path, monkeypatch, codex=down, claude=down)
    code, result = go(tmp_path, capsys, plan(repo))
    who = calls(tmp_path, "plan")
    assert who[0] == who[1] != who[2] == who[3], "each tool is tried twice"
    said = [e["message"] for e in events(result) if e.get("what") == "waiting"]
    assert len(said) == 1 and said[0].startswith("The plan step could not be done. The work is")
    if last == 2:
        assert code == 0 and who[4:] == who[:1], result["reason"]
    else:
        assert code == 1 and who[4:] == who[:4] and result["state"] == "failed", result["reason"]


# ---------------------------------------------------------------------- the rules by themselves


def test_only_a_check_that_ran_at_the_start_is_repaired_after_it_breaks() -> None:
    for why in night._CANNOT_RUN:
        stuck = {"status": "FAIL", "repair_blocked": why}
        assert night.left({"unit": stuck}) == []
        assert night.left({"unit": {**stuck, "ran_at_start": True}}) == ["the unit check"]
    refused = {"status": "FAIL", "repair_blocked": "sandbox", "ran_at_start": True}
    assert night.left({"unit": refused}) == []


@pytest.mark.parametrize(
    ("one", "other", "same"),
    [
        ("maths.py:2 has no docstring", "Line 7 of maths.py still lacks a docstring", True),
        ("The parser ignores empty lines.", "parser.py:12 ignores empty lines", True),
        ("No", "No", True),
        ("a.py:3 has no docstring", "b.py:3 has no docstring", False),
        ("There is no test for load", "There is no test for save", False),
        ("f1 has no error handling for no input", "f2 has no error handling for text", False),
        ("maths.py:2 is unclear", "maths.py:2 is untested", False),
        ("No", "Why", False),
    ],
)
def test_the_same_objection_is_told_from_another_one(one: str, other: str, same: bool) -> None:
    assert night._same(one, other) is night._same(other, one) is same


def test_a_settled_objection_counts_for_a_few_rounds_only() -> None:
    first = {"objections": ["maths.py:2 has no docstring", "The parser ignores empty lines."]}
    same = {"objections": ["Line 7 of maths.py still lacks a docstring", "empty lines: ignored"]}
    assert not night.answered(same, first)
    one_left = {"objections": ["Empty lines are ignored by the parser", "cache.py:1 never expires"]}
    assert night.answered(one_left, first), "the other one is settled"
    assert not night.answered({"objections": []}, first)
    assert not night.answered(one_left, {}), "a version from before this was recorded"
    for _ in range(night.GUESSES - 1):
        assert night.answered(one_left, first)
    assert not night.answered(one_left, first), "a reviewer can find something new for ever"


@MAC
@pytest.mark.parametrize("after", ["_commit", "_tell"], ids=["the commit", "the note"])
def test_a_crash_right_after_a_cut_off_build_keeps_what_the_run_knew(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, after: str
) -> None:
    """The commit is there and the last checkpoint is not. The build still ran out of time."""
    monkeypatch.setitem(flow.NIGHT_TIMEOUTS, "build", 4)
    project(repo, 4)
    (repo / "tests/test_maths.py").write_text(
        "import maths\n\n\ndef test_it():\n    assert maths\n"
    )
    sh(repo, "commit", "-qam", "the tests pass")
    crew(tmp_path, monkeypatch, codex={"pace": 2})
    cut_off(tmp_path)
    text = "Finish the four functions in maths.py overnight. No review."
    folder = tmp_path / "runs" / "night"
    folder.mkdir(parents=True)
    spec = workflow.validate(plan(repo, text, DIRECT))
    real, saved = getattr(flow.Engine, after), folder / flow.STATE_FILE
    kept: list[bytes] = []

    def interrupt(*args: Any, **facts: Any) -> Any:
        done = real(*args, **facts)
        if after == "_commit" or args[2] == "partial":
            kept.append(saved.read_bytes())
            raise RuntimeError("the power went out")
        return done

    monkeypatch.setattr(flow.Engine, after, interrupt)
    with pytest.raises(RuntimeError, match="the power went out"):
        flow.execute(spec, folder, repo=repo, base=sh(repo, "rev-parse", "HEAD").strip())
    monkeypatch.setattr(flow.Engine, after, real)
    saved.write_bytes(kept[0])  # what was on the disk at that moment
    code, result = resume(tmp_path, capsys, str(folder))
    assert code == 0, result["reason"]
    assert calls(tmp_path) == ["codex"], "nothing is built again"
    assert result["night"]["Left"].startswith("The time for the build step ran out")
    told = [e for e in events(result) if e["kind"] == "note" and e.get("what") == "partial"]
    assert len(told) == 1, "it is said once"
