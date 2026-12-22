"""Overnight, a run waits for a tool that takes no calls. Offline stand-ins only."""

# ruff: noqa: F811 (shared fixtures are injected by name)
from __future__ import annotations

import argparse
import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from agent_arena import flow
from agent_arena.events import read_events
from agent_arena.history import Summary
from agent_arena.runs import request_pause, request_stop

from .test_flow import events, go, no_prices, only_run, repo, resume, wait_for  # noqa: F401
from .test_night import DIRECT, GUIDED, calls, crew, notes, plan
from .test_starting_failures import MAC, project

pytestmark = [pytest.mark.usefixtures("no_prices"), MAC]
SOON = "You've hit your usage limit. Upgrade to Pro or try again in 1 second."
NO_TIME = "You've hit your limit"


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(flow, "LIMIT_MARGIN", 0.0)


def told(result: dict[str, Any], *what: str) -> list[dict[str, Any]]:
    what = what or ("waiting", "waited")
    return [e for e in events(result) if e["kind"] == "note" and e.get("what") in what]


def seen(tmp_path: Path) -> str:
    """What the stand-ins noticed: unfinished files to go on with, or a key they must not get."""
    path = tmp_path / "bin/seen.txt"
    return path.read_text() if path.exists() else ""


@pytest.mark.parametrize("models", [GUIDED, DIRECT])
def test_a_refused_builder_goes_on_from_its_unfinished_files_after_the_reset(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, models: list[str]
) -> None:
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "CODEX_API_KEY"):
        monkeypatch.setenv(key, "not-for-the-tools")
    project(repo)
    crew(tmp_path, monkeypatch, codex={"pace": 3, "limit": {"build": {"2": [None, SOON]}}})
    began = time.time()
    code, result = go(tmp_path, capsys, plan(repo, models=models))
    assert code == 0, result["reason"]
    waiting, over = told(result)
    assert waiting["provider"] == over["provider"] == "codex"
    assert (
        "Codex's usage limit is reached. The work is saved. The next try is at"
        in (waiting["message"])
    )
    assert flow.allowance.resets(f"resets {waiting['until']}", began) >= int(began)
    # The same call of the same step is made again. No try is lost and nothing else is asked.
    writers = [
        (e["agent"], e["model"], e["visit"])
        for e in events(result)
        if e["kind"] == "agent_started" and e.get("step") in ("build", "repair")
    ]
    assert len(writers) == 3 and writers[1] == writers[2]
    assert seen(tmp_path) == "codex went on\n"
    assert calls(tmp_path, "small") == [] and notes(result) == []


def test_a_reviewer_is_asked_again_at_the_time_that_claude_gives(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    project(repo)
    limit = {"review": {"1": [1, NO_TIME]}}
    crew(tmp_path, monkeypatch, codex={"pace": 6}, claude={"limit": limit})
    code, result = go(tmp_path, capsys, plan(repo, models=DIRECT))
    assert code == 0, result["reason"]
    assert [e["what"] for e in told(result)] == ["waiting", "waited"]
    assert calls(tmp_path, "review") == ["claude", "claude"]
    assert calls(tmp_path, "small") == []


def test_without_a_reset_time_one_small_call_is_tried_every_20_minutes(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    assert flow.LIMIT_RETRY == 20 * 60
    monkeypatch.setattr(flow, "LIMIT_RETRY", 0.3)
    project(repo)
    limit = {job: {"1": [None, NO_TIME]} for job in ("review", "small")}
    crew(tmp_path, monkeypatch, codex={"pace": 6}, claude={"limit": limit})
    code, result = go(tmp_path, capsys, plan(repo, models=DIRECT))
    assert code == 0, result["reason"]
    assert [e["what"] for e in told(result)] == ["waiting", "waiting", "waited"]
    assert "It did not say until when" in told(result)[0]["message"]
    started = [e for e in events(result) if e["kind"] == "agent_started"]
    small = [e for e in started if e["task"] == flow.SMALL_CALL]
    review = next(e for e in started if e.get("step") == "review")
    assert calls(tmp_path, "small") == ["claude", "claude"] and len(small) == 2
    assert {(e["provider"], e["model"], e["access"]) for e in small} == {
        (review["provider"], review["model"], "none")
    }
    assert result["calls"] == len(started)  # small calls and refused ones count as well


@pytest.mark.parametrize("how", ["stop", "pause"])
def test_stop_and_pause_end_a_wait_at_once_and_resume_goes_on(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, how: str
) -> None:
    project(repo)
    crew(tmp_path, monkeypatch, codex={"pace": 6, "limit": {"build": {"1": [None, NO_TIME]}}})

    def act() -> None:
        run = only_run(tmp_path)
        log = run / "events.jsonl"
        wait_for("the wait", lambda: any(e.get("what") == "waiting" for e in read_events(log)))
        {"stop": request_stop, "pause": request_pause}[how](run)

    helper = threading.Thread(target=act)
    helper.start()
    code, result = go(tmp_path, capsys, plan(repo, models=DIRECT))
    helper.join()
    assert code == 3 and result["paused"] == (how == "pause"), result["reason"]
    assert result["seconds"] < 60 and result["resumable"]
    code, result = resume(tmp_path, capsys, result["run_dir"])
    assert code == 0, result["reason"]
    assert calls(tmp_path) == ["codex", "codex"] and seen(tmp_path) == "codex went on\n"


def test_a_worker_lost_during_a_wait_is_replaced_and_keeps_to_the_same_time(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """The checkpoint holds the wait and the unfinished files. The new checkout starts empty."""
    project(repo)
    crew(tmp_path, monkeypatch, codex={"pace": 6, "limit": {"build": {"1": [None, SOON]}}})
    stand_by, crashed = flow.Engine._stand_by, []

    def cut(self: Any, *args: Any) -> None:
        if self.waiting and not crashed:
            crashed.append(True)
            raise RuntimeError("power cut")
        stand_by(self, *args)

    monkeypatch.setattr(flow.Engine, "_stand_by", cut)
    with pytest.raises(RuntimeError, match="power cut"):
        go(tmp_path, capsys, plan(repo, models=DIRECT))
    (state,) = (tmp_path / "runs").glob("*/state.json")
    saved = json.loads(state.read_text())
    assert saved["waiting"]["codex"]["resets"] and len(saved["partial"]) == 1
    parser = argparse.ArgumentParser()
    flow.add_arguments(parser)
    args = parser.parse_args(["--resume", str(state.parent), "--out", str(tmp_path / "runs")])
    args.json = True
    assert flow.run(args, recover_owner=saved["owner"]) == 0
    result = json.loads(capsys.readouterr().out)
    waiting = told(result, "waiting")
    assert len(waiting) == 2 and waiting[0]["until"] == waiting[1]["until"]
    again = [e for e in events(result) if e["kind"] == "agent_started" and e["step"] == "build"][1]
    assert again["time"] >= waiting[0]["until"][:19]
    assert seen(tmp_path) == "codex went on\n"


def test_a_reset_after_the_time_limit_ends_the_run_and_names_the_day(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    project(repo)
    late = "You've hit your usage limit. Try again in 3 days."
    crew(tmp_path, monkeypatch, codex={"pace": 6, "limit": {"build": {"1": [None, late]}}})
    code, result = go(tmp_path, capsys, plan(repo, models=DIRECT))
    assert code == 3 and result["state"] == "out of budget" and not told(result)
    day = flow.allowance.clock(time.time() + 3 * 86400, time.time())[:9]
    assert f"codex usage limit reached until {day}" in result["reason"]
    assert result["stop"]["what"].endswith("after this run's time limit.")
    assert result["stop"]["next"] == "Resume after the allowance resets." and result["resumable"]
    code, result = resume(tmp_path, capsys, result["run_dir"])
    assert code == 0 and seen(tmp_path) == "codex went on\n", result["reason"]


def test_the_time_limit_ends_a_wait(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(flow.Engine, "_elapsed", lambda self: 1e6 if self.waiting else 1.0)
    project(repo)
    crew(tmp_path, monkeypatch, codex={"limit": {"build": {"1": [None, NO_TIME]}}})
    code, result = go(tmp_path, capsys, plan(repo, models=DIRECT))
    assert code == 3 and result["state"] == "out of budget"
    assert result["stop"]["what"] == (
        "The limit of 480 minutes was reached while it waited for Codex."
    )
    assert result["stop"]["next"].startswith("Raise that limit to at least")


def test_a_call_that_is_refused_although_small_calls_pass_counts_as_a_failed_try(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(flow, "LIMIT_RETRY", 0.1)
    monkeypatch.setattr(flow, "LIMIT_REPEATS", 2)
    project(repo)
    always = {str(turn): [None, NO_TIME] for turn in range(1, 30)}
    crew(tmp_path, monkeypatch, codex={"limit": {"build": always}}, claude={"pace": 6})
    code, result = go(tmp_path, capsys, plan(repo, models=DIRECT))
    assert code == 0, result["reason"]
    who = calls(tmp_path)
    assert who[-1] == "claude" and set(who[:-1]) == {"codex"} and len(who) <= 5


def test_an_outage_is_waited_for_in_the_same_way(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(flow, "LIMIT_RETRY", 0.2)
    project(repo)
    down = "stream disconnected before completion"
    crew(tmp_path, monkeypatch, codex={"pace": 6, "limit": {"build": {"1": [None, down]}}})
    code, result = go(tmp_path, capsys, plan(repo, models=DIRECT))
    assert code == 0 and calls(tmp_path) == ["codex", "codex"], result["reason"]
    assert told(result, "waiting")[0]["message"].startswith("Codex is out of reach. The work is")


def test_the_run_list_shows_until_when_a_run_waits() -> None:
    summary = Summary("20261201T000000Z-flow-aaaaaa")
    note = {"agent": "run", "kind": "note", "message": "Codex's usage limit is reached."}
    until = "2026-12-01T03:00:00+00:00"
    summary.feed({"agent": "run", "kind": "run_started", "mode": "flow", "pid": 1})
    assert summary.as_dict(live=True, modified=0)["waiting"] is None
    summary.feed({**note, "what": "waiting", "until": until})
    assert summary.as_dict(live=True, modified=0)["waiting"]["until"] == until
    assert summary.as_dict(live=False, modified=0)["waiting"] is None
    summary.feed({**note, "what": "waited"})
    assert summary.as_dict(live=True, modified=0)["waiting"] is None
