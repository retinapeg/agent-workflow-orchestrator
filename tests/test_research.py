"""No inference. Exercise real dispatch, accounting, interruption and observer boundaries."""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from agent_arena import flow, intent, jobs, launch, research, runs, watch, workflow, workflows
from agent_arena.errors import ArenaError
from agent_arena.events import read_events

pytestmark = pytest.mark.usefixtures("offline_cli")

SETTINGS = {"models": ["claude:haiku"] * 2, "rounds": 2, "minutes": 5, "usd": "1.00"}


def test_preview_and_exact_boundaries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(flow.sys, "platform", "darwin")
    request = research.preview(tmp_path, SETTINGS)["request"]
    assert launch.check(tmp_path, request) == research.TITLE
    assert not (tmp_path / launch.INBOX).exists()
    spec = request["spec"]
    assert spec["limits"]["calls"] == 4 and spec["limits"]["retries"] == 0
    assert spec == workflow.validate(spec).spec
    with pytest.raises(ArenaError, match="Research mode"):
        jobs.add(tmp_path, request)
    with pytest.raises(ArenaError, match="Research mode"):
        workflows.check(spec)
    unknown = research.spec({**SETTINGS, "models": ["claude:claude-not-in-catalogue"] * 2})
    forged = intent.bind_proposal(
        {"request": {"mode": "flow", "text": unknown["task"], "spec": unknown}}
    )
    with pytest.raises(ArenaError, match="unavailable"):
        launch.check(tmp_path, forged["request"])
    for extra in (
        {"text": "goal"},
        {"revision": ""},
        {"repo": str(tmp_path)},
        {"spec": research.spec({**SETTINGS, "rounds": 3})},
    ):
        with pytest.raises(ArenaError):
            launch.check(tmp_path, {**request, **extra})
    for override in (
        {"context": "all"},
        {"repo": "here"},
        {"task": "do work"},
        {"nodes": [{**spec["nodes"][0], "access": "write"}, *spec["nodes"][1:]]},
        {"edges": []},
        {"limits": {**spec["limits"], "calls": 99}},
    ):
        with pytest.raises(ArenaError, match="Research"):
            workflow.validate({**spec, **override})


@pytest.mark.parametrize(
    "settings",
    [
        {"models": ["claude:haiku"]},
        {"models": ["claude:haiku"] * 5},
        {"models": ["codex:foo", "claude:haiku"]},
        {"models": ["anthropic:foo"] * 2},
        {"models": ["claude:--tools"] * 2},
        {"rounds": 0},
        {"rounds": True},
        {"rounds": 9},
        {"minutes": 61},
        {"minutes": 1.5},
        {"usd": "0"},
        {"usd": "NaN"},
        {"usd": "1e10"},
        {"billing": "api"},
        {"task": "something"},
        {"repo": "."},
    ],
)
def test_no_tasks_or_open_ended_runs(settings: dict[str, Any]) -> None:
    with pytest.raises(ArenaError):
        research.spec({**SETTINGS, **settings})


@pytest.mark.parametrize(
    "bad",
    [
        'before {"note":"maybe"}',
        '{"note":"1","note":"2"}',
        '{"note":"ok","from":"p2"}',
        '{"thoughts":"x"}',
        '{"message":[]}',
        "null",
        '{"note":"\\uD800"}',
        json.dumps({"message": "x" * 601}),
    ],
)
def test_only_explicit_bounded_entries(bad: str) -> None:
    with pytest.raises(ValueError):
        research.publish(bad)


@pytest.fixture
def turns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    # A process per turn, including a deliberately sensitive partial response.
    fake = tmp_path / "participant.py"
    fake.write_text("""
import json, os, sys
args = sys.argv
assert args[args.index('--tools') + 1] == ''
assert args[args.index('--max-turns') + 1] == '1'
assert args[args.index('--mcp-config') + 1] == '{"mcpServers":{}}'
assert '--system-prompt' in args and '--no-session-persistence' in args
assert '--strict-mcp-config' in args
assert 'ANTHROPIC_API_KEY' not in os.environ
entry = json.loads(sys.stdin.read())
open("input.json","w").write(json.dumps(entry))
turn = json.load(open("turn.json"))
if turn.get("extra"):
    print(json.dumps(turn["extra"]))
print(json.dumps(dict(type="system",subtype="init",tools=turn.get("tools", []),mcp_servers=[])))
print(json.dumps(dict(type="stream_event",event=dict(type="content_block_delta",
    delta={"type":"text_delta","text":"sensitive-fragment"}))))
print(json.dumps(dict(type="assistant",message=dict(id="test",model="reported-model",
    usage=dict(input_tokens=5,output_tokens=2),content=[dict(type="text",text="sensitive-partial")]))))
print(json.dumps(dict(type="result",subtype="success",is_error=False,
    result=turn.get("raw",json.dumps(turn.get("entry",{}))),total_cost_usd=turn.get("cost",0.01))))
""")
    scripts: list[dict[str, Any]] = []

    @contextmanager
    def fixture() -> Iterator[research.Channel]:
        place = tmp_path / f"turn-{len(list(tmp_path.glob('turn-*')))}"
        place.mkdir()
        (place / "turn.json").write_text(json.dumps(scripts.pop(0)))
        yield research.Channel([sys.executable, str(fake)], {"HOME": str(place)}, place)

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sensitive-test-secret")
    monkeypatch.setattr(research, "channel", fixture)
    return scripts


def run(folder: Path, **more: Any) -> dict[str, Any]:
    return flow.execute(
        workflow.validate(research.spec(SETTINGS)), folder, repo=None, base="", **more
    )


def test_idle_group_notepads_pause_and_reopen(tmp_path: Path, turns: list[dict[str, Any]]) -> None:
    folder = tmp_path / "run"
    folder.mkdir()
    turns.extend(
        [
            {"entry": {"note": "p1 only", "message": "hi sensitive-test-secret"}},
            {"entry": {"message": "hello"}},
            {"entry": {"note": "p1 again"}},
            {"entry": {}},
        ]
    )

    def pause(event: dict[str, Any]) -> None:
        if event["kind"] == "agent_finished" and event["participant"] == "p2":
            runs.request_pause(folder)

    first = run(folder, listener=pause)
    assert first["paused"] and first["calls"] == 2 and first["resumable"]
    saved = json.loads((folder / flow.STATE_FILE).read_text())
    with pytest.raises(ArenaError, match="observation"):
        watch.tell_flow(folder, {"value": "new assignment"})
    with pytest.raises(ArenaError, match="original limits"):
        launch.resume(tmp_path, folder, {"calls": 80})
    second = run(folder, saved=saved)
    assert second["state"] == "unverified" and not second["resumable"]
    assert second["calls"] == 4 and second["cost_usd"] == "0.04"
    assert "4 turns · 2 notes · 2 group messages · 1 quiet" in second["final"]
    inputs = [json.loads((tmp_path / f"turn-{i}/input.json").read_text()) for i in range(4)]
    assert [i["you"] for i in inputs] == ["p1", "p2"] * 2
    assert inputs[0]["group"] == [] and "task" not in inputs[0]
    assert inputs[1]["your_notepad"] == inputs[3]["your_notepad"] == []
    assert inputs[1]["group"][0]["from"] == "p1"
    assert "sensitive" not in str(inputs)
    assert inputs[2]["your_notepad"] == [{"round": 1, "note": "p1 only"}]
    assert inputs[2]["group"][-1] == {"round": 1, "from": "p2", "message": "hello"}
    events = list(read_events(folder / "events.jsonl"))
    assert [e["turn"] for e in events if e["kind"] == "agent_finished"] == [1, 1, 2, 2]
    assert all(not e["task"] and not e["system"] for e in events if e["kind"] == "agent_started")
    assert not any(e["kind"] in ("text", "tool") for e in events)
    assert "sensitive" not in str(events) + (folder / flow.STATE_FILE).read_text()
    assert not turns


@pytest.mark.parametrize(
    ("turn", "state"),
    [
        ({"raw": "sensitive input"}, "failed"),
        ({"tools": ["Bash"]}, "failed"),
        (
            {"extra": {"type": "stream_event", "event": {"content_block": {"type": "tool_use"}}}},
            "failed",
        ),
        ({"extra": {"type": "assistant", "message": {"id": "second"}}}, "failed"),
        ({"extra": {"type": "assistant", "parent_tool_use_id": "blocked"}}, "failed"),
        ({"extra": {"type": "system", "permission_denials": ["Read"]}}, "failed"),
        ({"extra": {"type": "system", "num_turns": 2}}, "failed"),
        ({"cost": None}, "out of budget"),
        ({"cost": 1.00}, "out of budget"),
    ],
)
def test_stop_on_invalid_reply_or_spend(
    tmp_path: Path, turns: list[dict[str, Any]], turn: dict[str, Any], state: str
) -> None:
    turns.append(turn)
    result = run(tmp_path)
    assert result["calls"] == 1 and result["state"] == state
    assert "sensitive" not in (tmp_path / "events.jsonl").read_text()
    assert not result["resumable"]


def test_subscription_failure_does_not_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sensitive-test-secret")
    result = run(tmp_path)
    assert result["state"] == "failed" and result["calls"] == 0
    assert "keychain" in result["reason"]
    assert "sensitive" not in (tmp_path / "events.jsonl").read_text()


@pytest.mark.parametrize("pause", [True, False])
def test_control_arrives_during_authentication(
    tmp_path: Path, turns: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch, pause: bool
) -> None:
    original = research.channel

    @contextmanager
    def interrupt() -> Iterator[research.Channel]:
        with original() as ch:
            (runs.request_pause if pause else runs.request_stop)(tmp_path)
            yield ch

    monkeypatch.setattr(research, "channel", interrupt)
    turns.append({})
    end = run(tmp_path)
    assert end["state"] == "stopped" and end["calls"] == 0
    assert end["paused"] is pause and end["resumable"] is pause
    monkeypatch.setattr(research, "channel", original)
    saved = json.loads((tmp_path / flow.STATE_FILE).read_text())
    if pause:
        turns.extend([{}] * 4)
        assert run(tmp_path, saved=saved)["calls"] == 4
        assert not turns
    else:
        with pytest.raises(ArenaError, match="ended"):
            run(tmp_path, saved=saved)


def test_interrupted_final_reply_needs_no_new_signin(
    tmp_path: Path, turns: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    turns.extend([{}, {}, {}, {"entry": {"note": "last"}}])
    route = flow.Engine._route

    def crash(
        self: flow.Engine, w: flow.Walker, node: workflow.Node, *args: Any, **kw: Any
    ) -> None:
        if node.id == "p2_t2":
            raise RuntimeError("simulated crash after settlement")
        route(self, w, node, *args, **kw)

    monkeypatch.setattr(flow.Engine, "_route", crash)
    with pytest.raises(RuntimeError, match="simulated"):
        run(tmp_path)
    monkeypatch.setattr(flow.Engine, "_route", route)
    monkeypatch.setattr(research, "channel", lambda: pytest.fail("unexpected preflight"))
    saved = json.loads((tmp_path / flow.STATE_FILE).read_text())
    result = run(tmp_path, saved=saved)
    assert result["calls"] == 4 and "1 note ·" in result["final"]
    assert (
        len([e for e in read_events(tmp_path / "events.jsonl") if e["kind"] == "agent_finished"])
        == 4
    )


@pytest.mark.parametrize("stop,cost", [(True, 0.01), (False, 1), (False, 1.2)])
def test_stop_and_spend_take_priority_over_pause(
    tmp_path: Path, turns: list[dict[str, Any]], stop: bool, cost: float
) -> None:
    turns.append({"cost": cost})

    def pause(event: dict[str, Any]) -> None:
        if event["kind"] == "agent_finished":
            runs.request_pause(tmp_path)
            if stop:
                runs.request_stop(tmp_path)

    result = run(tmp_path, listener=pause)
    assert result["state"] == ("stopped" if stop else "out of budget")
    assert result["calls"] == 1 and not result["resumable"] and not result["paused"]


def test_quota_does_not_suggest_impossible_resume(
    tmp_path: Path, turns: list[dict[str, Any]]
) -> None:
    turns.append({"extra": {"type": "error", "error": "usage limit"}})
    result = run(tmp_path)
    assert "Start a new session" in result["reason"] and not result["resumable"]
