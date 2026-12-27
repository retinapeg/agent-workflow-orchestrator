"""Queue handover during an overnight recovery, using real logs and locks."""

import os
import threading
import time
from pathlib import Path

import pytest

from agent_arena import detached, flow, jobs, watch
from agent_arena.errors import ArenaError
from agent_arena.events import RUN, EventLog
from agent_arena.history import History
from agent_arena.runs import EVENTS_FILE

from .test_detached import checkpoint, request
from .test_flow import wait_for
from .test_restart import Run
from .test_watch import PAGE, post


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


@pytest.mark.parametrize("already_seen", [True, False])
def test_queue_follows_original_run_when_a_later_process_reuses_its_pid(
    queued: Path, already_seen: bool
) -> None:
    root = queued.parent
    history = History(root)
    if already_seen:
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


def test_repeated_failure_shows_the_last_finish(queued: Path) -> None:
    with EventLog(queued / EVENTS_FILE) as log:
        log.emit(RUN, "run_finished", state="failed", ok=False)
    first = jobs.snapshot(queued.parent)["items"][0]
    assert first["state"] == "failed"
    time.sleep(0.003)  # event times have millisecond precision
    with EventLog(queued / EVENTS_FILE) as log:
        log.emit(RUN, "run_resumed", pid=222)
        ended = log.emit(RUN, "run_finished", state="failed", ok=False)
    assert jobs.snapshot(queued.parent)["items"][0]["finished"] == ended["time"]


@pytest.mark.parametrize("already_seen", [True, False])
def test_worker_exit_keeps_the_original_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, already_seen: bool
) -> None:
    jobs.add(tmp_path, request())

    class Process:
        pid = os.getpid()

        def wait(self) -> int:
            with EventLog(tmp_path / "first" / EVENTS_FILE) as log:
                log.emit(RUN, "run_started", mode="flow", pid=self.pid)
                if already_seen:
                    assert jobs.snapshot(tmp_path)["items"][0]["run"] == "first"
                log.emit(RUN, "run_finished", state="failed", ok=False)
            with EventLog(tmp_path / "second" / EVENTS_FILE) as log:
                log.emit(RUN, "run_started", mode="flow", pid=self.pid)
                log.emit(RUN, "run_finished", state="passed", ok=True)
            return 1

    monkeypatch.setattr(jobs.launch, "spawn", lambda *_: Process())
    assert jobs.work(tmp_path) == 0
    (first,) = jobs.snapshot(tmp_path)["items"]
    assert (first["run"], first["state"]) == ("first", "failed")


@pytest.mark.parametrize("reused", [False, True])
def test_a_worker_lost_before_the_first_log_record(tmp_path: Path, reused: bool) -> None:
    item = jobs.add(tmp_path, request())
    jobs.add(tmp_path, request())
    history = History(tmp_path)
    jobs._take(tmp_path, history)
    pid = os.getpid()  # a known live process, never signalled
    born = flow._born(pid)
    assert born
    jobs._update(tmp_path, item["id"], pid=pid, born="an older process" if reused else born)
    next_item, busy = jobs._take(tmp_path, history)
    assert busy is not reused and bool(next_item) is reused


@pytest.mark.parametrize("held", [False, True])
def test_recovered_queue_continues_once_unless_held(tmp_path: Path, held: bool) -> None:
    root = tmp_path / "runs"
    item = jobs.add(root, request())
    jobs.add(root, {"mode": "ask", "agents": "scripted", "text": "next"})
    jobs._take(root, History(root))
    run = Run(root, tmp_path / "ready")
    try:
        jobs._update(root, item["id"], pid=run.supervisor.pid)
        jobs.hold(root, held)
        run.power_cut()
        # A replacement queue worker looks before Stage's supervisor has taken the lock.
        assert jobs._take(root, History(root))[0] is None
        assert detached.carry_on(root) == [run.folder.name]
        detached.carry_on(root)
        wait_for("the replacement supervisor", lambda: run.ended() == "passed", 40)
        wait_for(
            "the supervisor to leave",
            lambda: not detached.being_written(run.folder / detached.SUPERVISOR_LOCK),
        )
        assert len(run.log("run_resumed")) == len(run.log("agent_started")) == 1
        if held:
            queue = jobs.snapshot(root)
            assert queue["held"] and not queue["worker"]
            assert queue["items"][1]["state"] == "waiting"
            jobs.hold(root, False)
            assert jobs.ensure_worker(root)

        def finished() -> bool:
            queue = jobs.snapshot(root)
            return not queue["worker"] and queue["items"][1]["state"] == "done"

        wait_for("the second item once the queue is free", finished)
        first, second = jobs.snapshot(root)["items"]
        assert first["state"] == "done" and first["finished"] <= second["started"]
        assert len(History(root).runs()) == 2
        assert detached._checkpoint(run.folder)["spent"]["calls"] == 1
    finally:
        if run.supervisor.poll() is None:
            detached.request_stop(run.folder)
            run.supervisor.wait(timeout=25)
        run.until_quiet()
        flow.Ledger(run.folder / flow.CHILDREN_FILE).stop_strays()


@pytest.mark.parametrize("action", ["pause", "stop"])
@pytest.mark.parametrize("saw_interruption", [True, False])
def test_stage_holds_the_resumed_queue_before_its_next_poll(
    queued: Path, action: str, saw_interruption: bool
) -> None:
    root = queued.parent
    if saw_interruption:
        assert jobs.snapshot(root)["items"][0]["state"] == "interrupted"
    flow.write_checkpoint(queued, {"run": queued.name, "spec": request()["spec"]})
    with EventLog(queued / EVENTS_FILE) as log, watch.make_server(root, 0) as server:
        log.emit(RUN, "run_resumed", pid=222, can_pause=True)
        server.timeout = 5
        thread = threading.Thread(target=server.handle_request)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}/api/{action}?run={queued.name}"
        assert post(url, {}, PAGE)[0] == 200
        thread.join(timeout=6)
        assert not thread.is_alive() and (queued / action.upper()).exists()
        log.emit(RUN, "run_finished", state="stopped", stopped=True, paused=action == "pause")
    assert jobs.snapshot(root)["held"]
    assert jobs._take(root, History(root)) == (None, False)
    jobs.hold(root, False)
    item, busy = jobs._take(root, History(root))
    assert item and not busy and item["id"] == jobs.snapshot(root)["items"][1]["id"]


@pytest.mark.parametrize("action", ["clear", "remove"])
def test_a_stale_queue_edit_cannot_drop_a_resumed_run(queued: Path, action: str) -> None:
    root = queued.parent
    first = jobs.snapshot(root)["items"][0]
    assert first["state"] == "interrupted"
    with EventLog(queued / EVENTS_FILE) as log:
        log.emit(RUN, "run_resumed", pid=222)
        if action == "clear":
            jobs.clear(root)
        else:
            with pytest.raises(ArenaError, match="has started"):
                jobs.remove(root, first["id"])
        assert jobs._take(root, History(root)) == (None, True)
        assert [i["state"] for i in jobs.snapshot(root)["items"]] == ["running", "waiting"]


def test_stop_holds_a_queued_question_after_worker_loss(tmp_path: Path) -> None:
    first = jobs.add(tmp_path, {"mode": "ask", "agents": "scripted", "text": "one"})
    jobs.add(tmp_path, request())
    history = History(tmp_path)
    jobs._take(tmp_path, history)
    jobs._update(tmp_path, first["id"], pid=111)
    with EventLog(tmp_path / "question" / EVENTS_FILE) as log:
        log.emit(RUN, "run_started", mode="ask", pid=111)
        jobs.hold_for_pause(tmp_path, history.get("question"))
        log.emit(RUN, "run_finished", stopped=True)
    assert jobs._take(tmp_path, history) == (None, False)
    assert jobs.snapshot(tmp_path)["held"]


def test_an_unreadable_hold_is_not_discarded_on_add(tmp_path: Path) -> None:
    store = tmp_path / jobs.STORE
    partial = '{"held": true, "items": ['
    store.write_text(partial)
    with pytest.raises(ArenaError, match="queue"):
        jobs.add(tmp_path, request())
    assert store.read_text() == partial


def test_a_linked_queue_cannot_be_dispatched(tmp_path: Path) -> None:
    ours, other = tmp_path / "ours", tmp_path / "other"
    ours.mkdir()
    jobs.add(other, request())
    (ours / jobs.STORE).symlink_to(other / jobs.STORE)
    with pytest.raises((ArenaError, OSError)):
        jobs.work(ours)
    assert (ours / jobs.STORE).is_symlink()
    assert jobs.snapshot(other)["items"][0]["state"] == "waiting"
    assert not History(ours).runs()


def test_stage_cannot_adopt_or_stop_a_neighbour_through_a_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ours, other = tmp_path / "ours", tmp_path / "other/run"
    ours.mkdir()
    other.mkdir(parents=True)
    checkpoint(other, 123)
    detached._sign(other, time.time() + 300, 0)
    (ours / other.name).symlink_to(other, target_is_directory=True)
    monkeypatch.setattr(detached.launch, "spawn", lambda *_: pytest.fail("wrong worktree"))
    assert detached.carry_on(ours) == []
    with pytest.raises(ArenaError, match="no such run"):
        watch.resolve_run(ours, other.name)
    assert not (other / "STOP").exists()
