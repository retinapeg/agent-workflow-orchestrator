from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from agent_arena.events import EventLog, being_written
from agent_arena.history import History
from agent_arena.runs import EVENTS_FILE


def call(model: str, read: int, written: int, **more: Any) -> dict[str, Any]:
    return {"provider": "codex_cli", "model": model, "input": read, "output": written, **more}


def finish(log: EventLog, agent: str, calls: list[dict[str, Any]], cost: str | None) -> None:
    log.emit(
        agent,
        "agent_finished",
        ok=True,
        text=f"{agent} says hello",
        calls=calls,
        cost_usd=cost,
        cost_source="table" if cost else None,
        duration_seconds=2.5,
    )


def test_a_build_is_summarised_from_its_log(tmp_path: Path) -> None:
    name = "20261201T100000Z-build-abc123"
    with EventLog(tmp_path / name / EVENTS_FILE) as log:
        log.emit(
            "run",
            "run_started",
            mode="build",
            name="night-job",
            repo="/work/shop",
            branch=f"team/{name}",
            base="a" * 40,
            task="## Task\nMake the importer keep quoted newlines.\nMore detail.",
        )
        log.emit("round-1", "agent_started", provider="codex", model="gpt-x", task="t")
        finish(log, "round-1", [call("gpt-x", 100, 10), call("gpt-x", 50, 5)], "0.10")
        log.emit("review-1", "agent_started", provider="claude", model="sonnet", task="t")
        # Cached tokens reported apart from `input` are still tokens the model read.
        cached = {"provider": "claude_cli", "cache_read": 30, "cache_write": 7}
        finish(log, "review-1", [call("sonnet-5", 2, 9, **cached)], None)
        log.emit("run", "check", name="tests", status="FAIL", detail="1 failed")
        log.emit("run", "check", name="tests", status="PASS", detail="")
        log.emit(
            "run",
            "run_finished",
            ok=False,
            stopped=False,
            final="failing: the reviewer did not approve",
            branch=f"team/{name}-b2",
            files_changed=3,
        )
    (tmp_path / "_inbox").mkdir()  # not a run: no event log

    [run] = History(tmp_path).runs()

    assert (run["name"], run["mode"], run["state"], run["ok"]) == (name, "build", "failed", False)
    assert run["title"] == "Task"  # heading marks are dropped; the first line with words wins
    assert run["project"] == {"name": "night-job", "path": "/work/shop"}
    assert run["branch"] == f"team/{name}-b2" and run["base"] == "a" * 40
    assert run["checks"] == {"tests": "PASS"}  # the last word on each check
    assert (run["agents"], run["calls"]) == (2, 3)
    assert (run["input_tokens"], run["output_tokens"]) == (150 + 2 + 30 + 7, 24)
    assert run["models"] == ["codex:gpt-x", "claude:sonnet"]
    # One agent's cost is known and one is not: the known part is shown, never as the whole.
    assert (run["cost_usd"], run["cost_estimated"], run["cost_unknown"]) == ("0.10", True, 1)
    assert run["agent_seconds"] == 5.0 and run["pid"] == os.getpid()
    usage = {row["model"]: row for row in run["usage"]}
    assert usage["gpt-x"] == {
        "provider": "codex_cli",
        "model": "gpt-x",
        "calls": 2,
        "input": 150,
        "output": 15,
        "cost_usd": "0.10",
        "unpriced": 0,
    }
    assert usage["sonnet-5"]["cost_usd"] is None and usage["sonnet-5"]["unpriced"] == 1


def test_an_agent_called_again_adds_up_and_one_unknown_call_makes_it_unknown(
    tmp_path: Path,
) -> None:
    with EventLog(tmp_path / "20261201T100000Z-swarm-aaaaaa" / EVENTS_FILE) as log:
        tree = [
            {"id": "lead", "role": "lead", "provider": "claude", "model": "sonnet"},
            {"id": "lead:plan", "role": "plan", "provider": "claude", "model": "sonnet"},
        ]
        log.emit("run", "run_started", mode="swarm", question="How many?", tree=tree)
        finish(log, "lead:plan", [call("m", 1, 1)], "0.01")
        finish(log, "lead", [call("m", 1, 1)], "0.02")
        finish(log, "lead", [call("m", 1, 1)], "0.03")  # it ran code and was called again
        log.emit("run", "run_finished", ok=True, stopped=False, final="42")
    with EventLog(tmp_path / "20261201T110000Z-swarm-bbbbbb" / EVENTS_FILE) as log:
        log.emit("run", "run_started", mode="swarm", question="And now?")
        finish(log, "lead", [call("m", 1, 1)], "0.02")
        finish(log, "lead", [call("m", 1, 1)], None)
        log.emit("run", "run_finished", ok=True, stopped=True)

    newer, older = History(tmp_path).runs()  # newest first

    assert (older["cost_usd"], older["cost_unknown"]) == ("0.06", 0)
    assert older["agents"] == 1  # a plan is a step, not an agent
    assert (older["state"], older["final"], older["title"]) == ("done", "42", "How many?")
    assert (newer["cost_usd"], newer["cost_unknown"], newer["state"]) == (None, 1, "stopped")


def test_later_calls_read_only_what_was_appended(tmp_path: Path) -> None:
    path = tmp_path / "20261201T100000Z-ask-aaaaaa" / EVENTS_FILE
    history = History(tmp_path)
    with EventLog(path) as log:
        log.emit("run", "run_started", mode="ask")
        log.emit("a", "agent_started", provider="scripted", model="", task="What is 2 + 2?")
        assert history.runs()[0]["calls"] == 0
        with path.open("a") as raw:
            raw.write('{"agent": "a", "kind": "agent_fin')  # half a line: wait for the rest
        assert history.runs()[0]["title"] == "What is 2 + 2?"
        with path.open("a") as raw:
            raw.write('ished", "ok": true, "calls": [{"input": 5, "output": 1}]}\n')
        assert history.runs()[0]["calls"] == 1
    assert history.get("20261201T100000Z-ask-aaaaaa")["input_tokens"] == 5
    assert history.get("no-such-run") is None


def test_a_run_counts_as_running_only_while_its_writer_lives(tmp_path: Path) -> None:
    path = tmp_path / "20261201T100000Z-ask-aaaaaa" / EVENTS_FILE
    history = History(tmp_path)
    log = EventLog(path)
    log.emit("run", "run_started", mode="ask")
    assert being_written(path) and history.runs()[0]["state"] == "running"
    log.close()  # the process went away without finishing its log
    assert not being_written(path) and history.runs()[0]["state"] == "interrupted"
    with EventLog(path) as again:
        again.emit("run", "run_finished", ok=True, stopped=False)
        assert history.runs()[0]["state"] == "done"  # finished, even with the log still open
    assert not being_written(tmp_path / "missing")


def test_by_pid_finds_the_run_a_process_wrote(tmp_path: Path) -> None:
    with EventLog(tmp_path / "20261201T100000Z-ask-aaaaaa" / EVENTS_FILE) as log:
        started = log.emit("run", "run_started", mode="ask")
    history = History(tmp_path)
    assert history.by_pid(os.getpid())["name"] == "20261201T100000Z-ask-aaaaaa"
    assert history.by_pid(os.getpid(), started["time"]) is not None
    assert history.by_pid(os.getpid(), "2999-01-01T00:00:00+00:00") is None  # a reused number
    assert history.by_pid(1) is None


def test_a_writer_that_lost_the_lock_to_a_reader_takes_it_at_its_next_event(tmp_path: Path) -> None:
    """Asking "is it alive?" holds the lock for an instant; that must not hide a live run."""
    import fcntl

    path = tmp_path / "20261201T100000Z-ask-aaaaaa" / EVENTS_FILE
    path.parent.mkdir()
    path.touch()
    with path.open("rb") as reader:
        fcntl.flock(reader, fcntl.LOCK_SH)  # a reader is mid-question as the run starts
        log = EventLog(path)
    assert not being_written(path)  # the writer's first attempt lost
    log.emit("run", "run_started", mode="ask")
    assert being_written(path) and History(tmp_path).runs()[0]["state"] == "running"
    log.close()
