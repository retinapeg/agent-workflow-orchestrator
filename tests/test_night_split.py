"""Overnight, shared-out work is repaired once it is merged, for as long as that helps.

The two command-line tools are stand-ins: no model is called.
"""

# ruff: noqa: F811 (shared fixtures are injected by name)
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agent_arena import delivery, flow
from agent_arena.runs import request_pause

from .test_flow import events, go, no_prices, repo, resume, sh, wait_for  # noqa: F401
from .test_night import DIRECT, GUIDED, calls, crew, notes, plan
from .test_starting_failures import MAC, project

pytestmark = [pytest.mark.usefixtures("no_prices"), MAC]
SPLIT = "Have Claude and Codex split the work and get this project working overnight"
BETWEEN = "Split the work between Claude and Codex and get this project working overnight."
TEAM = "Use a team of agents to get this project working overnight."


def two_files(repo: Path, count: int) -> None:
    """As much again to finish in a second file, so that two builders can share the work."""
    project(repo, count)
    more = range(count, 2 * count)
    (repo / "words.py").write_text(
        "".join(f"def f{n}():\n    raise NotImplementedError\n" for n in more)
    )
    (repo / "tests/test_words.py").write_text(
        "import words\n"
        + "".join(f"def test_{n}():\n    assert words.f{n}() == {n}\n" for n in more)
    )
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", "a second file")


def repairs(tmp_path: Path) -> list[str]:
    """Who worked on which failure after the two builders had finished their parts."""
    return calls(tmp_path)[2:]


@pytest.mark.parametrize(
    ("text", "models", "who"),
    [
        (SPLIT, GUIDED, "codex"),
        (SPLIT, DIRECT, "codex"),
        (SPLIT, ["codex:gpt-5"], "codex"),
        (TEAM, DIRECT, "codex"),
        (BETWEEN, GUIDED, "claude"),
    ],
)
def test_the_merged_work_is_repaired_for_as_long_as_that_helps(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    text: str,
    models: list[str],
    who: str,
) -> None:
    two_files(repo, 3)
    crew(tmp_path, monkeypatch)
    code, result = go(tmp_path, capsys, plan(repo, text, models))
    assert code == 0, result["reason"]
    # Each builder finishes one function of its own part. Four repairs finish the others.
    assert repairs(tmp_path) == [f"{who} {n}" for n in (1, 2, 4, 5)]
    assert result["winner"] == "m" and notes(result) == []
    assert "All 6 tests that failed at the start now pass" in result["night"]["Works now"]
    assert result["night"]["Left"] == "Nothing."


@pytest.mark.parametrize(
    ("text", "models", "usual", "other"),
    [
        (SPLIT, GUIDED, "codex", "claude"),
        (SPLIT, DIRECT, "codex", "claude"),
        (BETWEEN, DIRECT, "claude", "codex"),
    ],
)
def test_the_other_tool_gets_one_try(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    text: str,
    models: list[str],
    usual: str,
    other: str,
) -> None:
    two_files(repo, 2)
    crew(tmp_path, monkeypatch, **{usual: {"cannot": ["1"]}})
    code, result = go(tmp_path, capsys, plan(repo, text, models))
    assert code == 0, result["reason"]
    assert repairs(tmp_path) == [f"{usual} 1", f"{other} 1", f"{usual} 3"]
    assert notes(result) == ["second_try", "put_back"]
    # Both tools wrote part of it, so both have to approve it.
    assert sorted(calls(tmp_path, "review")) == ["claude", "codex"]
    assert result["independent"] == {"m.review": True}
    changed = ["maths.py", "words.py"]
    delivery.accept(Path(result["run_dir"]), result["revision"], changed)


@pytest.mark.parametrize("models", [GUIDED, DIRECT])
def test_a_failure_that_neither_can_repair_does_not_end_the_night(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    models: list[str],
) -> None:
    two_files(repo, 2)
    crew(tmp_path, monkeypatch, codex={"cannot": ["1"]}, claude={"cannot": ["1"]})
    code, result = go(tmp_path, capsys, plan(repo, SPLIT, models))
    assert code == 1 and result["state"] == "failed"
    tried = ["codex 1", "claude 1"]
    assert repairs(tmp_path) == [*tried, "codex 3", *tried]
    assert notes(result) == ["second_try", "put_back", "set_aside", "put_back"] * 2
    morning = result["night"]
    assert morning["Works now"] == "3 of the 4 tests that failed at the start now pass."
    assert morning["Left"] == "tests/test_maths.py::test_1 (Claude and Codex could not repair it)."
    branch = next(word for word in morning["Branch"].split() if word.startswith("team/"))
    merged = [sh(repo, "show", f"{branch}:{name}") for name in ("maths.py", "words.py")]
    assert [text.count("NotImplementedError") for text in merged] == [1, 0]


def fail_in_the_first_part(tmp_path: Path) -> None:
    """Neither tool can build maths.py as a part. Later both can repair it."""
    given = "given = re.search(r'Files assigned to you: \\[\"(.+?)\"', prompt)\n"
    fails = (
        'if job == "build" and given and given.group(1) == "maths.py" and not focus:\n'
        '    say("", "the service is not available")\n'
    )
    for name in ("codex", "claude"):
        tool = tmp_path / "bin" / name
        assert tool.read_text().count(given) == 1
        tool.write_text(tool.read_text().replace(given, given + fails))


@pytest.mark.parametrize("models", [GUIDED, DIRECT])
def test_a_part_that_neither_tool_can_build_is_finished_after_the_merge(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    models: list[str],
) -> None:
    two_files(repo, 1)
    crew(tmp_path, monkeypatch)
    fail_in_the_first_part(tmp_path)
    code, result = go(tmp_path, capsys, plan(repo, SPLIT, models))
    assert code == 0, result["reason"]
    assert result["winner"] == "m" and "set_aside" in notes(result)
    assert calls(tmp_path)[-1].endswith(" 0"), "the missing part is repaired by its test"
    delivery.accept(Path(result["run_dir"]), result["revision"], ["maths.py", "words.py"])


def test_resume_finishes_merged_work_without_a_failed_part(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    two_files(repo, 2)
    crew(tmp_path, monkeypatch)
    fail_in_the_first_part(tmp_path)
    _, result = go(tmp_path, capsys, plan(repo, SPLIT, DIRECT), "--limit", "calls=8")
    assert result["state"] == "out of budget" and "set_aside" in notes(result), result["reason"]
    code, result = resume(tmp_path, capsys, result["run_dir"], "--limit", "calls=99")
    assert code == 0, result["reason"]
    delivery.accept(Path(result["run_dir"]), result["revision"], ["maths.py", "words.py"])


def test_a_failed_part_does_not_end_a_night_that_he_pauses_while_another_one_works(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """Neither tool can build the first part. The merge would go on without it, so Resume can."""
    two_files(repo, 1)
    crew(tmp_path, monkeypatch)
    fail_in_the_first_part(tmp_path)
    dispatch, cut = flow.Engine._dispatch, []

    def after_the_first(engine: Any, walker: Any, *rest: Any) -> Any:
        if walker.lane == "b2" and not cut:
            wait_for("the first part", lambda: engine.walkers["b1"].status == "failed")
            cut.append(True)
            request_pause(engine.run_dir)
        return dispatch(engine, walker, *rest)

    monkeypatch.setattr(flow.Engine, "_dispatch", after_the_first)
    code, result = go(tmp_path, capsys, plan(repo, SPLIT, DIRECT))
    assert code == 3 and result["paused"] and result["resumable"], result["reason"]
    code, result = resume(tmp_path, capsys, result["run_dir"])
    assert code == 0, result["reason"]
    assert result["winner"] == "m" and "set_aside" in notes(result)
    delivery.accept(Path(result["run_dir"]), result["revision"], ["maths.py", "words.py"])


@pytest.mark.parametrize("reviewed", [True, False])
def test_a_part_that_nobody_finished_is_named_even_if_no_test_misses_it(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, reviewed: bool
) -> None:
    two_files(repo, 1)
    sh(repo, "rm", "-q", "tests/test_maths.py")
    sh(repo, "commit", "-qm", "no test covers the first file")
    crew(tmp_path, monkeypatch)
    fail_in_the_first_part(tmp_path)
    evidence, told = flow.Engine._review_evidence, []

    def seen(*args: Any) -> str:
        told.append(evidence(*args))
        return str(told[-1])

    monkeypatch.setattr(flow.Engine, "_review_evidence", seen)
    code, result = go(tmp_path, capsys, plan(repo, SPLIT + ". No review." * (not reviewed), DIRECT))
    assert code == 0 and "set_aside" in notes(result), result["reason"]
    if reviewed:  # whoever approves it has read that
        assert '"note": "Neither tool could finish this part. Build: ' in told[-1], told
        assert result["night"]["Left"] == "Nothing."
    else:
        assert not told and "maths could not be finished" in result["night"]["Left"]


def test_nothing_is_merged_if_no_part_could_be_built(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    two_files(repo, 1)
    down = {"down": {"build": [1, 99]}}
    crew(tmp_path, monkeypatch, codex=down, claude=down)
    code, result = go(tmp_path, capsys, plan(repo, SPLIT, DIRECT))
    assert code == 1 and "merge needs every take" in result["reason"]


def test_a_refused_merge_goes_to_a_repair_and_back_through_the_checks(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    two_files(repo, 2)
    crew(tmp_path, monkeypatch, codex={"pace": 2}, claude={"refuse": [["maths.py:2 is unclear"]]})
    code, result = go(tmp_path, capsys, plan(repo, SPLIT, DIRECT))
    assert code == 0, result["reason"]
    assert repairs(tmp_path) == ["codex"] and len(calls(tmp_path, "review")) == 2
    checks = [e for e in events(result) if e["kind"] == "check" and e.get("lane") == "m"]
    assert len(checks) == 2 and checks[1]["revision"] == result["revision"]


def test_a_number_of_repairs_that_he_names_holds(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    two_files(repo, 3)
    crew(tmp_path, monkeypatch)
    code, result = go(tmp_path, capsys, plan(repo, f"{SPLIT}. At most 2 repairs.", DIRECT))
    assert code == 1 and repairs(tmp_path) == ["codex 1", "codex 2"]
    assert "4 of the 6 tests" in result["night"]["Works now"]


def test_resume_goes_on_with_the_merged_work_after_a_limit(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    two_files(repo, 3)
    crew(tmp_path, monkeypatch)
    _, result = go(tmp_path, capsys, plan(repo, SPLIT, DIRECT), "--limit", "calls=5")
    assert result["state"] == "out of budget" and repairs(tmp_path) == ["codex 1", "codex 2"]
    code, result = resume(tmp_path, capsys, result["run_dir"], "--limit", "calls=99")
    assert code == 0, result["reason"]
    assert repairs(tmp_path) == [f"codex {n}" for n in (1, 2, 4, 5)]


@pytest.mark.parametrize("models", [GUIDED, DIRECT], ids=["planner", "direct"])
def test_a_repair_may_touch_the_part_that_neither_tool_could_build(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    models: list[str],
) -> None:
    """No test misses that part and nobody has touched its file. Only the reviewer notices."""
    two_files(repo, 1)
    sh(repo, "rm", "-q", "tests/test_maths.py")
    sh(repo, "commit", "-qm", "no test covers the first file")
    crew(tmp_path, monkeypatch)
    fail_in_the_first_part(tmp_path)
    old = 'wrong = rules["refuse"][turn - 1] if turn <= len(rules["refuse"]) else []'
    left = '"NotImplementedError" in (work / "maths.py").read_text()'
    for name in ("codex", "claude"):
        tool = tmp_path / "bin" / name
        assert tool.read_text().count(old) == 1
        new = f'wrong = ["maths.py is not finished"] if {left} else []'
        tool.write_text(tool.read_text().replace(old, new))
    code, result = go(tmp_path, capsys, plan(repo, SPLIT, models))
    assert code == 0, result["reason"]
    assert result["winner"] == "m" and result["night"]["Left"] == "Nothing."
    delivery.accept(Path(result["run_dir"]), result["revision"], ["maths.py", "words.py"])
