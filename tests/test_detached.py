"""Overnight app launches, with real local processes and no provider calls."""

from __future__ import annotations

import json
import os
import shlex
import signal
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import pytest

from agent_arena import awake, detached, flow, launch
from agent_arena.errors import ArenaError
from agent_arena.events import RUN, EventLog, read_events
from agent_arena.history import History
from agent_arena.runs import EVENTS_FILE, request_pause, request_stop
from agent_arena.workflow import validate


def request(command: str = "true") -> dict[str, Any]:
    return {
        "mode": "flow",
        "text": "Six times seven?",
        "spec": {
            "overnight": True,
            "sandbox_checks": False,
            "nodes": [
                {"id": "answer", "kind": "agent", "model": "scripted", "script": ["42"]},
                {"id": "test", "kind": "verify", "command": command},
                {"id": "deliver", "kind": "deliver"},
            ],
            "edges": [
                {"from": "answer", "to": "test"},
                {"from": "test", "to": "deliver", "when": "pass"},
            ],
        },
    }


def test_only_opted_in_workflows_are_supervised(tmp_path: Path) -> None:
    body = request()
    spec = body["spec"]
    assert "agent_arena.detached" in launch.command(tmp_path, body, tmp_path / "request.md")
    spec["overnight"] = False
    assert "agent_arena.detached" not in launch.command(tmp_path, body, tmp_path / "request.md")
    spec["overnight"] = "false"
    with pytest.raises(ArenaError, match="overnight"):
        launch.prepare(tmp_path, body)
    assert not (tmp_path / launch.INBOX).exists()


def test_ordinary_failure_waits_for_explicit_resume_and_uses_its_new_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawn = launch.spawn
    with ExitStack() as children:

        def tracked(argv: list[str], log: Path) -> subprocess.Popen[bytes]:
            return children.enter_context(spawn(argv, log))

        monkeypatch.setattr(launch, "spawn", tracked)
        started = launch.start(tmp_path, request("false"), settle_seconds=15)
        assert started["exit"] == 1
        history = History(tmp_path)
        run = history.by_pid(started["pid"])
        assert run and run["outcome"] == "failed"
        folder = tmp_path / run["name"]
        again = launch.resume(tmp_path, folder, {"minutes": 180}, settle_seconds=15)
    assert again["pid"] != started["pid"]
    assert history.by_pid(again["pid"])["name"] == folder.name
    events = list(read_events(folder / EVENTS_FILE))
    assert [e["kind"] for e in events if e["kind"].startswith("run_")] == [
        "run_started",
        "run_finished",
        "run_resumed",
        "run_finished",
    ]
    saved = detached._checkpoint(folder)
    assert saved["owner"] != again["pid"]  # both launches had their own supervisor
    assert saved["spec"]["limits"]["minutes"] == 180
    assert saved["spent"]["calls"] == 1
    assert saved["ended"]["state"] == "failed"


@pytest.mark.parametrize("action", ["crash", "stop", "terminate"])
def test_real_worker_lost_during_a_check(tmp_path: Path, action: str) -> None:
    # The first check also exits on parent loss in test sandboxes where ps is
    # unavailable and the ledger cannot safely signal it. A replacement can pass.
    marker = tmp_path / "ready"
    can_identify = bool(flow._born(os.getpid()))
    script = """
import os, pathlib, signal, sys, time
p = pathlib.Path(sys.argv[1])
if not p.exists():
    owner = os.getppid()
    def stop(*args):
        p.with_suffix(".terminated").touch()
        sys.exit(0)
    signal.signal(signal.SIGTERM, stop)
    try:
        p.touch()
        end = time.monotonic() + 15
        while time.monotonic() < end and (sys.argv[2] == "wait" or os.getppid() == owner):
            time.sleep(0.02)
    finally:
        p.with_suffix(".ended").touch()
"""
    args = [sys.executable, "-c", script, str(marker), "wait" if can_identify else "parent"]
    body = request(shlex.join(args))
    argv, log = launch.prepare(tmp_path, body)
    supervisor = launch.spawn(argv, log)
    try:
        deadline = time.monotonic() + 10
        while not marker.is_file() and time.monotonic() < deadline and supervisor.poll() is None:
            time.sleep(0.02)
        assert marker.is_file(), launch.log_tail(log)
        run = History(tmp_path).by_pid(supervisor.pid)
        assert run and run["state"] == "running"
        folder = tmp_path / run["name"]
        worker = detached._checkpoint(folder)["owner"]
        assert worker != supervisor.pid and os.getpgid(worker) == supervisor.pid
        ledger = folder / flow.CHILDREN_FILE
        while not ledger.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        tracked = json.loads(ledger.read_text())
        assert len(tracked) == 1
        if can_identify:
            assert all(tracked.values())
        if action == "terminate":
            supervisor.terminate()
        else:
            if action == "stop":
                request_stop(folder)
            os.kill(worker, signal.SIGKILL)
        code = supervisor.wait(timeout=25)
    finally:
        if supervisor.poll() is None:
            supervisor.terminate()
            supervisor.wait(timeout=25)
        ended = marker.with_suffix(".ended")
        deadline = time.monotonic() + 16
        while marker.exists() and not ended.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
    events = list(read_events(folder / EVENTS_FILE))
    resumed = [e for e in events if e["kind"] == "run_resumed"]
    assert len(History(tmp_path).runs()) == 1
    assert sum(e["kind"] == "agent_started" for e in events) == 1
    if action == "crash":
        assert code == 0, launch.log_tail(log)
        assert [e["pid"] for e in resumed] == [supervisor.pid]
        assert events[-1]["state"] == "passed"
        assert detached._checkpoint(folder)["owner"] != worker
    else:
        assert code == 3 and not resumed
        assert (folder / "STOP").exists()
    assert ended.exists() and json.loads(ledger.read_text()) == {}
    if can_identify:
        assert marker.with_suffix(".terminated").exists()


def checkpoint(folder: Path, pid: int) -> None:
    data = {
        "owner": pid,
        "run": folder.name,
        "spec": {"overnight": True, "limits": {"minutes": 10}},
        "spent": {"seconds": 1.0},
        "ended": None,
        "walkers": {"": {"status": "running", "cursor": "test"}},
    }
    flow.write_checkpoint(folder, data)
    with EventLog(folder / EVENTS_FILE) as log:
        log.emit(RUN, "run_started", pid=os.getpid(), mode="flow")


@pytest.mark.parametrize(("remaining", "attempts"), [(600, 3), (0.5, 1), (0, 0)])
def test_repeated_worker_loss_is_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, remaining: float, attempts: int
) -> None:
    launched = []
    folder = tmp_path / "workflow"
    folder.mkdir()

    class Lost:
        def __init__(self, args):
            launched.append(args)
            self.pid = 100 + len(launched)

        def __enter__(self):
            return self

        def wait(self, timeout):
            checkpoint(folder, self.pid)
            return -signal.SIGKILL

        def __exit__(self, *_):
            pass

    monkeypatch.setattr(detached.subprocess, "Popen", Lost)
    monkeypatch.setattr(awake.IdleSleepAssertion, "update", lambda _: None)
    monkeypatch.setattr(detached.time, "sleep", lambda _: None)
    monkeypatch.setattr(detached.time, "time", lambda: 100.0)
    assert detached.supervise(folder, ["fresh.json"], 100 + remaining) == 3
    assert len(launched) == attempts
    for lost, argv in enumerate(launched[1:], start=101):
        assert "fresh.json" not in argv
        assert argv[argv.index("--resume") + 1] == str(folder)
        assert argv[argv.index("--recover-owner") + 1] == str(lost)
    if attempts:
        original = (folder / flow.STATE_FILE).read_bytes()
        assert json.loads(original)["spent"]["seconds"] == max(1.0, 600 - remaining)
        assert History(tmp_path).get(folder.name)["state"] == "interrupted"
        assert (folder / flow.STATE_FILE).read_bytes() == original


def test_never_resume_another_owner_or_replay_a_terminal_event(tmp_path: Path) -> None:
    deadline = time.time() + 600
    assert not detached._interrupted(tmp_path, 123, deadline)
    checkpoint(tmp_path, 123)
    assert not detached._interrupted(tmp_path, 456, deadline)
    assert not (tmp_path / flow.CHILDREN_FILE).exists()
    with flow._claimed(tmp_path), pytest.raises(ArenaError, match="another process"):
        detached._interrupted(tmp_path, 123, deadline)
    with EventLog(tmp_path / EVENTS_FILE) as log:
        log.emit(RUN, "step_finished", lane="", step="test", outcome="fail")
    assert not detached._interrupted(tmp_path, 123, deadline)
    with EventLog(tmp_path / EVENTS_FILE) as log:
        log.emit(RUN, "step_started", lane="", step="test")
        log.emit(RUN, "run_finished", state="passed", ok=True)
    assert not detached._interrupted(tmp_path, 123, deadline)


def test_a_pending_pause_prevents_supervised_replacement(tmp_path: Path) -> None:
    checkpoint(tmp_path, 123)
    request_pause(tmp_path)
    assert not detached._interrupted(tmp_path, 123, time.time() + 500)
    workflow = validate(launch.flow_spec(request()))
    with pytest.raises(ArenaError, match="automatic recovery refused"):
        flow.execute(
            workflow,
            tmp_path,
            repo=None,
            base="",
            saved=detached._checkpoint(tmp_path),
            recover_owner=123,
        )


def test_manual_and_automatic_resume_check_the_claim_before_writing_the_log(tmp_path: Path) -> None:
    checkpoint(tmp_path, 123)
    original = (tmp_path / EVENTS_FILE).read_bytes()
    saved = detached._checkpoint(tmp_path)
    workflow = validate(launch.flow_spec(request()))
    with pytest.raises(ArenaError, match="checkpoint changed"):
        flow.execute(workflow, tmp_path, repo=None, base="", saved={**saved, "owner": 456})
    with pytest.raises(ArenaError, match="ownership changed"):
        flow.execute(workflow, tmp_path, repo=None, base="", saved=saved, recover_owner=456)
    request_stop(tmp_path)  # someone stopped it during the retry delay
    with pytest.raises(ArenaError, match="run stopped"):
        flow.execute(workflow, tmp_path, repo=None, base="", saved=saved, recover_owner=123)
    assert (tmp_path / EVENTS_FILE).read_bytes() == original
    assert detached._checkpoint(tmp_path) == saved


def test_unconfirmed_shutdown_reaps_strays_without_a_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import MagicMock

    from agent_arena.process import ProcessTerminationError

    def fail(*args: Any, **kwargs: Any) -> None:
        raise ProcessTerminationError("unconfirmed")

    monkeypatch.setattr(flow, "run", fail)
    code = detached.main(["--worker", str(tmp_path), "flow.json"])
    assert code > 0 and code != detached.CRASH
    child = MagicMock(pid=123)
    child.__enter__.return_value = child
    child.wait.return_value = code
    launch = MagicMock(return_value=child)
    reap = MagicMock(return_value=True)  # ordinarily eligible for replacement
    monkeypatch.setattr(detached.subprocess, "Popen", launch)
    monkeypatch.setattr(detached, "_interrupted", reap)
    monkeypatch.setattr(awake.IdleSleepAssertion, "update", lambda _: None)
    deadline = time.time() + 60
    assert detached.supervise(tmp_path, ["flow.json"], deadline) == 2
    reap.assert_called_once_with(tmp_path, 123, deadline)
    launch.assert_called_once()


def test_deadline_stops_and_reaps_a_stuck_worker_then_releases_the_assertion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    actions = []
    now = 100.0

    class Stuck:
        pid = 123

        def __init__(self, args):
            actions.append("started")

        def __enter__(self):
            return self

        def wait(self, timeout=None):
            nonlocal now
            if timeout is not None:
                now += timeout
                raise subprocess.TimeoutExpired("worker", timeout)
            actions.append("reaped")
            return -signal.SIGKILL

        def terminate(self):
            actions.append("terminate")

        def kill(self):
            actions.append("kill")

        def __exit__(self, *_):
            pass

    monkeypatch.setattr(detached.subprocess, "Popen", Stuck)
    monkeypatch.setattr(detached.time, "time", lambda: now)
    monkeypatch.setattr(awake.IdleSleepAssertion, "update", lambda _: actions.append("awake"))
    monkeypatch.setattr(awake.IdleSleepAssertion, "release", lambda _: actions.append("release"))
    assert detached.supervise(tmp_path, ["new.json"], 100.5) == 3
    assert actions == ["started", "awake", "terminate", "kill", "reaped", "release"]


def test_idle_sleep_assertion_is_mac_only_and_released(monkeypatch: pytest.MonkeyPatch) -> None:
    observed = []

    class Child:
        def __init__(self, argv, **kwargs):
            observed.append(argv)

        def poll(self):
            return None

        def terminate(self):
            observed.append("terminated")

        def wait(self, timeout):
            observed.append("reaped")

    monkeypatch.setattr(awake.subprocess, "Popen", Child)
    monkeypatch.setattr(awake.sys, "platform", "linux")
    assertion = awake.IdleSleepAssertion()
    assertion.update()
    assert observed == []
    monkeypatch.setattr(awake.sys, "platform", "darwin")
    assertion.update()
    assertion.update()
    assertion.release()
    assertion.release()
    assert observed == [
        ["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())],
        "terminated",
        "reaped",
    ]
