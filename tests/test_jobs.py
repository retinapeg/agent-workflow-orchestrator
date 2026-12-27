from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from agent_arena import jobs
from agent_arena.errors import ArenaError
from agent_arena.history import History

ASK = {"mode": "ask", "agents": "scripted"}


def titles(root: Path) -> list[str]:
    return [item["title"] for item in jobs.snapshot(root)["items"]]


def test_worker_runs_waiting_items_in_order_and_records_their_runs(tmp_path: Path) -> None:
    first = jobs.add(tmp_path, {**ASK, "text": "first question\nwith a second line"})
    jobs.add(tmp_path, {**ASK, "text": "second question"})
    assert first["title"] == "first question" and first["state"] == "waiting"

    assert jobs.work(tmp_path) == 0

    state = jobs.snapshot(tmp_path, History(tmp_path))
    one, two = state["items"]
    assert (one["state"], two["state"], state["worker"]) == ("done", "done", False)
    assert one["finished"] <= two["started"]  # one after another, never together
    runs = {run["name"]: run for run in History(tmp_path).runs()}
    assert runs[one["run"]]["title"] == "first question"
    assert runs[two["run"]]["title"] == "second question" and one["run"] != two["run"]


def test_a_held_queue_starts_nothing_until_it_is_released(tmp_path: Path) -> None:
    jobs.hold(tmp_path, True)
    jobs.add(tmp_path, {**ASK, "text": "wait for me"})
    assert jobs.ensure_worker(tmp_path) is False
    assert jobs.work(tmp_path) == 0
    assert jobs.snapshot(tmp_path)["items"][0]["state"] == "waiting"
    jobs.hold(tmp_path, False)
    assert jobs.work(tmp_path) == 0
    assert jobs.snapshot(tmp_path)["items"][0]["state"] == "done"


def test_waiting_items_can_be_reordered_and_removed(tmp_path: Path) -> None:
    jobs.hold(tmp_path, True)
    a, b, c = (jobs.add(tmp_path, {**ASK, "text": text})["id"] for text in "abc")
    jobs.move(tmp_path, c, -1)
    assert titles(tmp_path) == ["a", "c", "b"]
    jobs.move(tmp_path, a, -1)  # already first: stays
    jobs.move(tmp_path, a, 1)
    assert titles(tmp_path) == ["c", "a", "b"]
    jobs.remove(tmp_path, a)
    assert titles(tmp_path) == ["c", "b"]
    with pytest.raises(ArenaError, match="no longer there"):
        jobs.remove(tmp_path, a)
    jobs.clear(tmp_path)  # only clears what has ended
    assert titles(tmp_path) == ["c", "b"] and b in json.dumps(jobs.snapshot(tmp_path))


def test_add_refuses_what_could_not_be_started(tmp_path: Path) -> None:
    build = {"mode": "build", "text": "t", "repo": str(tmp_path / "gone"), "checks": "a=b"}
    for body, words in [
        ({**ASK, "text": " "}, "say what"),
        ({"mode": "ask", "text": "q", "agents": "claude"}, "provider:model"),
        (build, "not found"),
    ]:
        with pytest.raises(ArenaError, match=words):
            jobs.add(tmp_path, body)
    assert jobs.snapshot(tmp_path)["items"] == []


def test_an_item_left_running_by_a_dead_worker_is_called_interrupted(tmp_path: Path) -> None:
    jobs.hold(tmp_path, True)
    item = jobs.add(tmp_path, {**ASK, "text": "cut short"})
    store = tmp_path / jobs.STORE
    data = json.loads(store.read_text())
    data["items"][0].update(state="running", pid=999_999, started="2026-12-01T10:00:00+00:00")
    store.write_text(json.dumps(data))

    [seen] = jobs.snapshot(tmp_path, History(tmp_path))["items"]

    assert (seen["id"], seen["state"]) == (item["id"], "interrupted")
    assert "worker stopped" in seen["note"]
    with pytest.raises(ArenaError, match="no longer there"):
        jobs.remove(tmp_path, "nonsense")
    jobs.clear(tmp_path)
    assert jobs.snapshot(tmp_path)["items"] == []


def test_a_stopped_run_holds_the_queue_and_a_failed_one_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_arena.events import EventLog
    from agent_arena.runs import EVENTS_FILE

    pids = iter((4242, 4243, 4244))
    for text in ("one", "two", "three"):
        jobs.add(tmp_path, {**ASK, "text": text})

    def run_next(outcome: dict[str, Any] | None) -> dict[str, Any]:
        class FakeProcess:
            pid = next(pids)

            def wait(self) -> int:
                if outcome:
                    with EventLog(tmp_path / outcome["name"] / EVENTS_FILE) as log:
                        log.emit("run", "run_started", mode="ask", pid=self.pid)
                        log.emit(
                            "run", "run_finished", ok=False, stopped=outcome["state"] == "stopped"
                        )
                return 3

        monkeypatch.setattr(jobs.launch, "spawn", lambda argv, log: FakeProcess())
        item, busy = jobs._take(tmp_path, History(tmp_path))
        assert item is not None and not busy
        jobs._run(tmp_path, item, History(tmp_path))
        result = next(i for i in jobs.snapshot(tmp_path)["items"] if i["id"] == item["id"])
        assert result["pid"] == FakeProcess.pid
        return result

    failed = run_next({"name": "r1", "state": "failed"})
    assert (failed["state"], failed["run"]) == ("failed", "r1")
    assert jobs.snapshot(tmp_path)["held"] is False  # one bad job must not end the night
    missing = run_next(None)  # the command never made a run at all
    assert missing["state"] == "failed" and missing["note"]
    stopped = run_next({"name": "r3", "state": "stopped"})
    assert stopped["state"] == "stopped" and jobs.snapshot(tmp_path)["held"] is True


def test_ensure_worker_starts_a_worker_that_empties_the_queue(tmp_path: Path) -> None:
    assert jobs.ensure_worker(tmp_path) is False  # nothing to do
    jobs.add(tmp_path, {**ASK, "text": "in the background"})
    assert jobs.ensure_worker(tmp_path) is True
    deadline = time.monotonic() + 30
    state = jobs.snapshot(tmp_path)
    while time.monotonic() < deadline and (state["worker"] or state["items"][0]["state"] != "done"):
        time.sleep(0.1)
        state = jobs.snapshot(tmp_path, History(tmp_path))
    assert state["items"][0]["state"] == "done" and state["items"][0]["run"]
    assert state["worker"] is False


def test_a_new_worker_waits_for_a_run_an_earlier_worker_left_going(tmp_path: Path) -> None:
    """The queue runs one at a time, even across a worker that died mid-run."""
    import os

    from agent_arena.events import EventLog
    from agent_arena.runs import EVENTS_FILE

    jobs.hold(tmp_path, True)
    jobs.add(tmp_path, {**ASK, "text": "started by the old worker"})
    jobs.add(tmp_path, {**ASK, "text": "next in line"})
    jobs.hold(tmp_path, False)
    log = EventLog(tmp_path / "20261201T100000Z-ask-aaaaaa" / EVENTS_FILE)
    started = log.emit("run", "run_started", mode="ask")  # still being written: it is alive
    store = tmp_path / jobs.STORE
    data = json.loads(store.read_text())
    data["items"][0].update(state="running", pid=os.getpid(), started=started["time"])
    store.write_text(json.dumps(data))
    history = History(tmp_path)

    assert jobs._take(tmp_path, history) == (None, True)  # wait: do not start a second run
    assert [i["state"] for i in jobs.snapshot(tmp_path, history)["items"]] == ["running", "waiting"]

    log.emit("run", "run_finished", ok=True, stopped=False)
    log.close()
    item, busy = jobs._take(tmp_path, history)
    assert item is not None and item["title"] == "next in line" and not busy
    first = jobs.snapshot(tmp_path, history)["items"][0]
    assert (first["state"], first["run"]) == ("done", "20261201T100000Z-ask-aaaaaa")


def test_a_worker_takes_over_from_one_that_is_leaving_but_not_from_one_at_work(
    tmp_path: Path,
) -> None:
    import fcntl
    import threading

    jobs.add(tmp_path, {**ASK, "text": "added just as the old worker left"})
    with (tmp_path / jobs.WORKER_LOCK).open("a") as other:
        fcntl.flock(other, fcntl.LOCK_EX)  # another worker has the queue
        assert jobs.work(tmp_path, patience=0.3) == 0
        assert jobs.snapshot(tmp_path)["items"][0]["state"] == "waiting"  # left to that worker
        threading.Timer(0.4, fcntl.flock, [other, fcntl.LOCK_UN]).start()  # ...which now leaves
        assert jobs.work(tmp_path, patience=5) == 0
    assert jobs.snapshot(tmp_path)["items"][0]["state"] == "done"


def test_a_job_that_cannot_even_be_spawned_fails_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = {"n": 0}
    real = jobs.launch.spawn

    def flaky(argv: list[str], log: Path) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("no such interpreter")
        return real(argv, log)

    monkeypatch.setattr(jobs.launch, "spawn", flaky)
    jobs.add(tmp_path, {**ASK, "text": "cannot start"})
    jobs.add(tmp_path, {**ASK, "text": "runs anyway"})
    assert jobs.work(tmp_path) == 0
    one, two = jobs.snapshot(tmp_path)["items"]
    assert (one["state"], two["state"]) == ("failed", "done") and "interpreter" in one["note"]
