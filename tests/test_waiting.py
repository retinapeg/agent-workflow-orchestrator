"""Overnight, a run waits for a tool that takes no calls. Offline stand-ins only."""

# ruff: noqa: F811 (shared fixtures are injected by name)
from __future__ import annotations

import argparse
import json
import threading
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_arena import allowance, flow
from agent_arena.events import read_events
from agent_arena.history import Summary
from agent_arena.runs import request_pause, request_stop

from .test_flow import PY, events, go, no_prices, only_run, repo, resume, wait_for  # noqa: F401
from .test_night import DIRECT, GUIDED, calls, crew, notes, plan
from .test_night_split import BETWEEN, SPLIT, two_files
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


def shown(result: dict[str, Any]) -> list[tuple[dict[str, Any], dict[str, str] | None]]:
    """Every event of a run, with the wait that the run list shows after it."""
    summary, found = Summary("20261201T000000Z-flow-aaaaaa"), []
    for event in events(result):
        summary.feed(event)
        found.append((event, summary.waiting))
    return found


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


def test_a_tool_that_was_given_up_on_is_no_longer_waited_for(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """Claude takes the step over. The Codex review after it asks for itself, at once."""
    monkeypatch.setattr(flow, "LIMIT_RETRY", 0.1)
    monkeypatch.setattr(flow, "LIMIT_REPEATS", 2)
    project(repo)
    always = {str(turn): [None, NO_TIME] for turn in range(1, 30)}
    crew(tmp_path, monkeypatch, codex={"limit": {"build": always}}, claude={"pace": 6})
    code, result = go(tmp_path, capsys, plan(repo, models=DIRECT))
    assert code == 0, result["reason"]
    waits = [e["what"] for e in told(result)]
    assert waits == ["waiting", "waited"] * (len(waits) // 2), "every wait that began is over"
    gave_up = next(e["seq"] for e in events(result) if e.get("what") == "second_try")
    assert [wait for event, wait in shown(result) if event["seq"] >= gave_up and wait] == []
    assert max(e["seq"] for e in told(result)) < gave_up
    assert calls(tmp_path, "review") == ["codex"]
    small = [e["seq"] for e in events(result) if e.get("task") == flow.SMALL_CALL]
    assert max(small) < gave_up, "the review needed no small call first"
    state = json.loads((Path(result["run_dir"]) / "state.json").read_text())
    assert state["waiting"] == {}


def test_a_limit_that_ends_the_other_tools_work_names_no_wait(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(flow, "LIMIT_RETRY", 0.1)
    monkeypatch.setattr(flow, "LIMIT_REPEATS", 2)
    # The time is up as soon as Codex has been given up on, so before Claude's try.
    monkeypatch.setattr(flow.Engine, "_elapsed", lambda self: 1e6 if self._down else 1.0)
    project(repo)
    always = {str(turn): [None, NO_TIME] for turn in range(1, 30)}
    crew(tmp_path, monkeypatch, codex={"limit": {"build": always}}, claude={"pace": 6})
    code, result = go(tmp_path, capsys, plan(repo, models=DIRECT))
    assert code == 3 and result["state"] == "out of budget"
    assert result["stop"]["what"] == "The limit of 480 minutes was reached."


def test_a_run_in_which_another_step_works_is_not_shown_as_waiting(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """Two attempts at once. Claude builds and tests while Codex is away."""
    project(repo)
    limit = {"build": {"1": [None, SOON]}}
    crew(tmp_path, monkeypatch, codex={"pace": 6, "limit": limit}, claude={"pace": 6})
    ask, stand_by = flow.run_agent, flow.Engine._stand_by

    def noted(**facts: Any) -> bool:
        log = read_events(only_run(tmp_path) / "events.jsonl")
        return any(facts.items() <= event.items() for event in log)

    def after_the_refusal(spec: Any, *args: Any, **more: Any) -> Any:
        if spec.provider == "claude":
            wait_for("the wait", lambda: noted(what="waiting"))
        return ask(spec, *args, **more)

    def until_the_other_is_done(self: Any, w: Any, spec: Any) -> None:
        if self.waiting.get(spec.provider):
            over = {"kind": "step_finished", "step": "tests", "lane": "b2"}
            wait_for("the other attempt", lambda: noted(**over))
        stand_by(self, w, spec)

    monkeypatch.setattr(flow, "run_agent", after_the_refusal)
    monkeypatch.setattr(flow.Engine, "_stand_by", until_the_other_is_done)
    spec = {
        "task": "Get this project working overnight.",
        "repo": str(repo),
        "overnight": True,
        "nodes": [
            {
                "id": "build",
                "kind": "build",
                "model": DIRECT[1],
                "models": DIRECT[::-1],
                "takes": 2,
            },
            {"id": "tests", "kind": "check", "command": f"{PY} -m pytest -q"},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [
            {"from": "build", "to": "tests"},
            {"from": "tests", "to": "deliver", "when": "pass"},
            {"from": "tests", "to": "build", "when": "fail"},
        ],
    }
    _, result = go(tmp_path, capsys, spec)
    assert result["winner"] == "b2", result["reason"]
    after = {(e["kind"], e.get("lane"), e.get("step")): wait for e, wait in shown(result)}
    assert after["agent_started", "b2", "build"] is None, "Claude works"
    assert after["step_started", "b2", "tests"] is None, "the tests run, without an agent"
    left = after["step_finished", "b2", "tests"]
    assert left and "Codex" in left["message"], "only the attempt that waits is left"
    assert shown(result)[-1][1] is None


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


def listed() -> Any:
    """Tells the run list about one event, and says until when the run waits by then."""
    summary = Summary("20261201T000000Z-flow-aaaaaa")

    def tell(kind: str = "note", agent: str = "run", **facts: Any) -> Any:
        summary.feed({"agent": agent, "kind": kind, "message": "", **facts})
        wait = summary.as_dict(live=True, modified=0)["waiting"]
        return wait and (wait["until"] or wait["for"])

    tell("run_started", mode="flow", pid=1)
    return tell


def test_each_wait_ends_on_its_own() -> None:
    tell = listed()
    early, late = "2026-12-01T03:00:00+00:00", "2026-12-01T05:00:00+00:00"
    assert tell(what="waiting", provider="codex", until=late) == late
    assert tell(what="waiting", provider="claude", until=early) == early, "the next try"
    assert tell(what="waited", provider="claude") == late, "Codex is still away"
    assert tell(what="waiting", warning="power") == "power", "the one that he can end"
    assert tell(what="waited", provider="codex") == "power"
    assert tell(what="waited") is None


def test_the_run_list_shows_a_wait_only_while_nothing_works() -> None:
    tell = listed()
    until = "2026-12-01T03:00:00+00:00"
    assert tell(what="waiting", provider="codex", until=until) == until
    claude = {"agent": "b2.build-1", "provider": "claude", "lane": "b2", "dispatch": 2}
    assert tell("step_started", step="build", lane="b2", model="claude:sonnet") == until
    assert tell("agent_started", step="build", **claude) is None
    assert tell("agent_finished", step="build", ok=True, calls=[], **claude) == until
    assert tell("step_finished", step="build", lane="b2", type="build") == until
    assert tell("step_started", step="tests", lane="b2", model="") is None, "tests need no agent"
    assert tell("step_finished", step="tests", lane="b2", type="check") == until
    # The small call only asks whether the wait is over.
    small = {"agent": "b1.build-1.ready3", "provider": "codex", "lane": "b1", "dispatch": 3}
    assert tell("agent_started", **small) == until
    # A new process cannot finish what a lost one had begun.
    assert tell("agent_started", step="build", **{**claude, "dispatch": 4}) is None
    assert tell("run_resumed", pid=2) is None
    assert tell(what="waiting", provider="codex", until=until) == until
    assert tell("run_finished", state="stopped", ok=False) is None


# ------------------------------------------------------- limits that do not end when they say

EARLY = "You've hit your usage limit. Upgrade to Pro or try again in 0.1 seconds."
LATE = "You've hit your usage limit. Try again in 3 days."
RIVALS = "Get this project working and tested overnight. Use two competing builders, "
RIVALS += "one Codex and one Claude."
JOBS = ("build", "review", "plan", "recover", "small")


def first(turns: int, words: str, seconds: float | None = None) -> dict[str, Any]:
    return {str(turn): [seconds, words] for turn in range(1, turns + 1)}


def test_a_limit_that_outlasts_its_reset_time_is_waited_for_with_small_calls(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """Refusals count as a failed try only right after a small call has passed."""
    monkeypatch.setattr(flow, "LIMIT_RETRY", 0.4)
    monkeypatch.setattr(flow, "LIMIT_REPEATS", 2)
    project(repo)
    limit = {"build": first(2, EARLY), "small": first(3, EARLY)}
    crew(tmp_path, monkeypatch, codex={"pace": 6, "limit": limit})
    code, result = go(tmp_path, capsys, plan(repo, models=DIRECT))
    assert code == 0, result["reason"]
    assert calls(tmp_path) == ["codex"] * 3 and notes(result) == [], "Claude never takes over"
    assert calls(tmp_path, "small") == ["codex"] * 4
    waits = [e["message"] for e in told(result, "waiting")]
    assert len(waits) == 5 and "still refuses" not in waits[0]
    assert "still refuses calls after the time that it gave. The work is saved." in waits[1]


def test_a_reviewer_that_is_refused_after_the_reset_time_does_not_end_the_night(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    for name, seconds in {"LIMIT_RETRY": 0.3, "LIMIT_PASSED": 0.1}.items():
        monkeypatch.setattr(flow, name, seconds)
    monkeypatch.setattr(flow, "LIMIT_REPEATS", 2)
    project(repo)
    limit = {"review": first(2, NO_TIME, -60), "small": first(2, NO_TIME, -60)}
    crew(tmp_path, monkeypatch, codex={"pace": 6}, claude={"limit": limit})
    code, result = go(tmp_path, capsys, plan(repo, models=DIRECT))
    assert code == 0, result["reason"]
    assert calls(tmp_path, "review") == ["claude"] * 3
    assert calls(tmp_path, "small") == ["claude"] * 3, "two of them find the limit still on"


def test_a_review_that_only_small_calls_get_through_is_waited_for_all_the_same(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """The other tool cannot review its own work, so giving up would end the night."""
    monkeypatch.setattr(flow, "LIMIT_RETRY", 0.1)
    monkeypatch.setattr(flow, "LIMIT_REPEATS", 2)
    project(repo)
    crew(tmp_path, monkeypatch, codex={"pace": 6}, claude={"limit": {"review": first(5, NO_TIME)}})
    code, result = go(tmp_path, capsys, plan(repo, models=DIRECT))
    assert code == 0, result["reason"]
    assert calls(tmp_path, "review") == ["claude"] * 6 and calls(tmp_path) == ["codex"]


def test_a_reset_after_the_time_limit_stops_only_the_part_that_needs_the_tool(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """Claude's attempt goes on with its repairs until only a review by Codex is left."""
    project(repo, 3)
    crew(tmp_path, monkeypatch, codex={"pace": 3, "limit": {j: first(9, LATE) for j in JOBS}})
    code, result = go(tmp_path, capsys, plan(repo, RIVALS, DIRECT))
    assert code == 3 and result["state"] == "out of budget", result["reason"]
    assert calls(tmp_path).count("codex") == 1
    assert len([who for who in calls(tmp_path) if who.startswith("claude")]) == 3
    checks = [e["status"] for e in events(result) if e["kind"] == "check"]
    assert checks[-1] == "PASS", checks
    assert "codex usage limit reached until" in result["reason"]
    assert result["stop"]["next"] == "Resume after the allowance resets." and result["resumable"]
    box = tmp_path / "bin/crew.json"
    rules = json.loads(box.read_text())
    rules["codex"]["limit"] = {}
    box.write_text(json.dumps(rules))  # three days later
    code, result = resume(tmp_path, capsys, result["run_dir"])
    assert code == 0, result["reason"]


def attempts(repo: Path, **more: Any) -> dict[str, Any]:
    """Codex and Claude try the same job, without a review."""
    build = {"id": "build", "kind": "build", "model": DIRECT[1], "models": DIRECT[::-1]}
    return {
        "task": "Get this project working overnight.",
        "repo": str(repo),
        "overnight": True,
        "nodes": [
            {**build, "takes": 2, **more},
            {"id": "tests", "kind": "check", "command": f"{PY} -m pytest -q"},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [
            {"from": "build", "to": "tests"},
            {"from": "tests", "to": "deliver", "when": "pass"},
            {"from": "tests", "to": "build", "when": "fail"},
        ],
    }


@pytest.mark.parametrize("words", [LATE, "You've hit your usage limit. Try again in 40 seconds."])
def test_an_attempt_without_its_tool_never_holds_back_the_one_that_won(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, words: str
) -> None:
    project(repo, 2)
    crew(tmp_path, monkeypatch, codex={"limit": {"build": first(9, words)}}, claude={"pace": 2})
    began = time.monotonic()
    code, result = go(tmp_path, capsys, attempts(repo))
    assert result["winner"] == "b2" and time.monotonic() - began < 25, result["reason"]
    lanes = {lane["lane"]: lane for lane in result["lanes"]}
    if words == LATE:
        assert lanes["b1"]["state"] == "broke", lanes
    else:
        assert lanes["b1"]["state"] == "lost", lanes
        assert lanes["b1"]["reason"] == "stopped: another take got there first"


def test_a_run_whose_attempts_all_lost_their_tool_ends_with_the_limit(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    project(repo, 2)
    gone = {"limit": {"build": first(9, LATE)}}
    crew(tmp_path, monkeypatch, codex=gone, claude=gone)
    code, result = go(tmp_path, capsys, attempts(repo))
    assert code == 3 and result["state"] == "out of budget", result["reason"]
    assert "usage limit reached until" in result["reason"] and result["resumable"]
    saved = json.loads((Path(result["run_dir"]) / "state.json").read_text())
    assert "usage limit reached until" in saved["spent"]["quota_pause"]


def test_a_small_call_that_learns_of_a_late_reset_ends_the_run_at_once(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(flow, "LIMIT_RETRY", 0.2)
    project(repo)
    limit = {"build": first(1, NO_TIME), "small": first(9, LATE)}
    crew(tmp_path, monkeypatch, codex={"limit": limit})
    code, result = go(tmp_path, capsys, plan(repo, models=DIRECT))
    assert code == 3 and result["state"] == "out of budget", result["reason"]
    assert calls(tmp_path) == ["codex"] and calls(tmp_path, "small") == ["codex"]
    assert result["stop"]["what"].startswith("Codex usage limit reached until ")
    assert result["stop"]["what"].endswith("after this run's time limit."), result["stop"]
    assert result["stop"]["next"] == "Resume after the allowance resets." and result["resumable"]
    state = json.loads((Path(result["run_dir"]) / "state.json").read_text())
    assert state["waiting"] == {}


def test_a_part_whose_tool_is_away_for_too_long_leaves_the_other_part_its_work(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    two_files(repo, 1)
    crew(tmp_path, monkeypatch, codex={"limit": {"build": first(9, LATE)}})
    code, result = go(tmp_path, capsys, plan(repo, BETWEEN, DIRECT))
    assert code == 3 and result["state"] == "out of budget", result["reason"]
    assert sorted(calls(tmp_path)) == ["claude", "codex"]
    assert sorted(lane["state"] for lane in result["lanes"]) == ["broke", "parked"]
    assert result["stop"]["what"].startswith("Codex usage limit reached until ")
    box = tmp_path / "bin/crew.json"
    rules = json.loads(box.read_text())
    rules["codex"]["limit"] = {}
    box.write_text(json.dumps(rules))
    code, result = resume(tmp_path, capsys, result["run_dir"])
    assert code == 0, result["reason"]
    assert calls(tmp_path).count("claude") == 1, "the finished part is not built again"


def test_the_other_tool_plans_if_only_small_calls_get_through(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(flow, "LIMIT_RETRY", 0.1)
    monkeypatch.setattr(flow, "LIMIT_REPEATS", 2)
    two_files(repo, 1)
    spec = plan(repo, SPLIT, DIRECT)
    planner = next(node["model"] for node in spec["nodes"] if node["kind"] == "plan")
    own = planner.partition(":")[0]
    crew(tmp_path, monkeypatch, **{own: {"limit": {"plan": first(9, NO_TIME)}}})
    code, result = go(tmp_path, capsys, spec)
    assert code == 0, result["reason"]
    *refused, last = calls(tmp_path, "plan")
    assert set(refused) == {own} and last != own


def test_a_later_limit_names_the_attempt_that_it_stopped(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """The first attempt stopped by itself long before, because Codex was away."""
    project(repo, 3)
    crew(tmp_path, monkeypatch, codex={"limit": {"build": first(9, LATE)}})

    def elapsed(engine: flow.Engine) -> float:
        second = engine.walkers.get("b2")
        return 1e6 if second and second.builds >= 2 else 1.0

    monkeypatch.setattr(flow.Engine, "_elapsed", elapsed)
    code, result = go(tmp_path, capsys, attempts(repo))
    assert code == 3 and "minutes was reached" in result["reason"], result["reason"]
    assert "of attempt 2" in result["stop"]["where"], result["stop"]
    told_so = [e["message"] for e in events(result) if e.get("warning") == "quota"]
    assert told_so[0].endswith("Attempt 1 stops here. The rest goes on."), told_so


@pytest.mark.parametrize("says", ["codex", "claude", "claude on Tuesday"])
def test_a_clock_time_that_a_tool_repeats_is_the_old_one(
    monkeypatch: pytest.MonkeyPatch, says: str
) -> None:
    """At 03:20 "resets 3am" is not about tomorrow, so a small call asks again."""
    three = datetime(2026, 1, 6, 3).timestamp()  # a Tuesday
    limits = SimpleNamespace(minutes=480)
    engine: Any = SimpleNamespace(waiting={}, _overdue={}, _broke="", _elapsed=lambda: 3600.0)
    engine.flow, engine._tell_wait = SimpleNamespace(limits=limits), lambda provider: None

    def refused(at: float, until: str = "3") -> dict[str, Any]:
        monkeypatch.setattr(flow.time, "time", lambda: at)
        words = f"You've hit your usage limit. Try again at {until}:00 AM."
        if says != "codex":  # its own words are turned into a date before they get here
            day = "Tue " if "Tuesday" in says else ""
            resets = allowance.resets(f"You've hit your limit · resets {day}{until}am", at)
            assert resets
            words = f"Claude Code reported usage limit reached, resets {allowance.iso(resets)}"
        claim = {"provider": "codex", "model": "m"}
        assert flow.Engine._wait_for(engine, claim, words) == "", "the night is not over"
        found: dict[str, Any] = engine.waiting["codex"]
        return found

    assert refused(three - 7200)["next"] == three + flow.LIMIT_MARGIN
    engine._overdue["codex", "m"] = three
    for minutes in (0, 20, 40):
        now = three + 60 * minutes + 5
        wait = refused(now)
        assert wait["next"] == now + flow.LIMIT_RETRY and wait["still"] == three
    engine._overdue.clear()  # after a crash only the checkpoint still knows it
    assert refused(three + 3600)["next"] == three + 3600 + flow.LIMIT_RETRY
    wait = refused(three + 4000, "8")  # a new time is waited for as usual
    assert wait["next"] == three + 5 * 3600 + flow.LIMIT_MARGIN and "still" not in wait
