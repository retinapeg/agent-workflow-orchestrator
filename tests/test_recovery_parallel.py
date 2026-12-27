"""Queue handover during an overnight recovery, using real logs and locks."""

from pathlib import Path

import pytest

from agent_arena import detached, jobs
from agent_arena.events import RUN, EventLog
from agent_arena.history import History
from agent_arena.runs import EVENTS_FILE

from .test_detached import request


@pytest.fixture
def queued(tmp_path: Path) -> Path:
    first = jobs.add(tmp_path, request())
    jobs.add(tmp_path, request())
    item, busy = jobs._take(tmp_path, History(tmp_path))
    assert item and not busy
    jobs._update(tmp_path, first["id"], pid=111)
    folder = tmp_path / "first"
    with EventLog(folder / EVENTS_FILE) as log:
        log.emit(RUN, "run_started", mode="flow", pid=111)
    return folder


@pytest.mark.parametrize("observed_interruption", [False, True])
def test_queue_waits_between_supervised_workers(queued: Path, observed_interruption: bool) -> None:
    root = queued.parent
    history = History(root)
    if observed_interruption:
        assert jobs.snapshot(root, history)["items"][0]["state"] == "interrupted"
    with detached._sole(queued):
        # The old worker is gone. Its replacement hasn't opened the event log yet.
        assert jobs._take(root, history) == (None, True)
        first, second = jobs.snapshot(root)["items"]
        assert (first["state"], second["state"]) == ("running", "waiting")
        with EventLog(queued / EVENTS_FILE) as log:
            log.emit(RUN, "run_resumed", pid=222)
            log.emit(RUN, "run_finished", state="passed", ok=True)
    item, busy = jobs._take(root, history)
    assert item and item["id"] == second["id"] and not busy
    assert jobs.snapshot(root, history)["items"][0]["state"] == "done"


def test_queue_follows_known_run_when_a_later_process_reuses_its_pid(queued: Path) -> None:
    root = queued.parent
    history = History(root)
    assert jobs.snapshot(root, history)["items"][0]["run"] == queued.name
    with EventLog(root / "second" / EVENTS_FILE) as other:
        other.emit(RUN, "run_started", mode="flow", pid=111)
        other.emit(RUN, "run_finished", state="passed", ok=True)
    with EventLog(queued / EVENTS_FILE) as log:
        log.emit(RUN, "run_resumed", pid=222)
        assert jobs._take(root, history) == (None, True)
        first = jobs.snapshot(root, history)["items"][0]
        assert (first["run"], first["state"]) == (queued.name, "running")


def test_snapshot_keeps_an_orphaned_live_run_without_a_cached_history(queued: Path) -> None:
    root = queued.parent
    with EventLog(queued / EVENTS_FILE) as log:
        log.emit(RUN, "run_resumed", pid=222)
        first = jobs.snapshot(root)["items"][0]
        assert (first["run"], first["state"]) == (queued.name, "running")
        jobs.clear(root)
        assert jobs._take(root, History(root)) == (None, True)


def test_recovery_can_finish_between_two_queue_snapshots(queued: Path) -> None:
    root = queued.parent
    history = History(root)
    assert jobs.snapshot(root, history)["items"][0]["state"] == "interrupted"
    with EventLog(queued / EVENTS_FILE) as log:
        log.emit(RUN, "run_resumed", pid=222)
        ended = log.emit(RUN, "run_finished", state="passed", ok=True)
    first = jobs.snapshot(root, history)["items"][0]
    assert (first["state"], first["note"], first["finished"]) == ("done", None, ended["time"])
