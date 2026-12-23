"""An overnight run that a restart, crash or power cut interrupted goes on when the app starts.

Real local processes with a scripted answer and a check that waits once. No provider calls.
"""

from __future__ import annotations

import json
import os
import shlex
import signal
import subprocess
import sys
import time
from argparse import Namespace
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import pytest

from agent_arena import app, awake, detached, ending, flow, jobs, launch
from agent_arena.events import RUN, EventLog, being_written, read_events
from agent_arena.history import History
from agent_arena.runs import (
    ALIVE_FILE,
    EVENTS_FILE,
    request_pause,
    request_stop,
    sign_of_life,
    stopped_by_signal,
)

from .test_detached import checkpoint, request
from .test_flow import wait_for

NAME = "20261201T000000Z-flow-aaaaaa"
WAITS_ONCE = """
import pathlib, sys, time
marker = pathlib.Path(sys.argv[1])
if not marker.exists():
    marker.touch()
    time.sleep(60)
"""


class Run:
    """A supervised run in the middle of a check."""

    def __init__(self, root: Path, marker: Path) -> None:
        check = shlex.join([sys.executable, "-c", WAITS_ONCE, str(marker)])
        argv, log = launch.prepare(root, request(check))
        self.root, self.supervisor = root, launch.spawn(argv, log)
        wait_for("the check", marker.exists)
        (state,) = root.glob("*/state.json")
        self.folder = state.parent
        wait_for("its record of processes", (self.folder / flow.CHILDREN_FILE).exists)

    def power_cut(self) -> None:
        worker = detached._checkpoint(self.folder)["owner"]
        self.supervisor.kill()
        self.supervisor.wait()
        os.kill(worker, signal.SIGKILL)
        self.until_quiet()

    def until_quiet(self) -> None:
        wait_for("the worker to go", lambda: not being_written(self.folder / EVENTS_FILE))

    def ended(self) -> str:
        return str((detached._checkpoint(self.folder)["ended"] or {}).get("state"))

    def log(self, kind: str) -> list[dict[str, Any]]:
        return [e for e in read_events(self.folder / EVENTS_FILE) if e["kind"] == kind]


@pytest.fixture
def run(tmp_path: Path) -> Iterator[Run]:
    found = Run(tmp_path / "runs", tmp_path / "ready")
    yield found
    request_stop(found.folder)
    if found.supervisor.poll() is None:
        found.supervisor.wait(timeout=25)
    found.until_quiet()
    flow.Ledger(found.folder / flow.CHILDREN_FILE).stop_strays()


@pytest.fixture
def boot_at(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Make this Mac say when it started."""
    tool = tmp_path / "boot/sysctl"
    tool.parent.mkdir()
    monkeypatch.setenv("PATH", str(tool.parent), prepend=os.pathsep)

    def say(at: float) -> None:
        text = f"{{ sec = {int(at)}, usec = 0 }} Tue Dec  1 00:00:00 2026"
        tool.write_text(f"#!/bin/sh\necho '{text}'\n")
        tool.chmod(0o700)

    say(time.time() - 3600)
    return say


def test_a_run_goes_on_by_itself_after_a_power_cut_and_only_once(run: Run, boot_at: Any) -> None:
    run.power_cut()
    assert History(run.root).get(run.folder.name)["state"] == "interrupted"
    assert detached.carry_on(run.root) == [run.folder.name]
    detached.carry_on(run.root)  # a second window opens at the same moment
    wait_for("the end", lambda: run.ended() == "passed", 40)
    (resumed,) = run.log("run_resumed")
    assert (resumed["why"], resumed["automatic"]) == ("crash", 1)
    assert resumed["message"].startswith(
        "This run was cut off. It went on from its last checkpoint"
    )
    assert resumed["message"].endswith(" by itself (1 of at most 3 times).")
    assert len(run.log("agent_started")) == 1  # the answer was kept
    wait_for("its goodbye", lambda: sign_of_life(run.folder).get("over"))
    assert sign_of_life(run.folder)["resumes"] == 1
    assert detached.carry_on(run.root) == []


def test_the_signal_of_a_restart_is_not_his_stop(run: Run, boot_at: Any) -> None:
    run.supervisor.terminate()  # what the system does to every program on its way down
    assert run.supervisor.wait(timeout=25) == 3
    assert run.ended() == "stopped" and stopped_by_signal(run.folder)
    assert detached.carry_on(run.root) == []  # the Mac did not restart, so someone meant it
    boot_at(time.time() + 5)
    assert detached.carry_on(run.root) == [run.folder.name]
    wait_for("the end", lambda: run.ended() == "passed", 40)
    (resumed,) = run.log("run_resumed")
    assert resumed["why"] == "restart"
    assert resumed["message"].startswith("The Mac restarted during this run. It went on from")
    assert [e["state"] for e in run.log("run_finished")] == ["stopped", "passed"]


def test_his_own_stop_holds_after_a_restart(run: Run, boot_at: Any) -> None:
    request_stop(run.folder)
    assert run.supervisor.wait(timeout=25) == 3 and run.ended() == "stopped"
    boot_at(time.time() + 5)
    assert detached.carry_on(run.root) == []
    request_stop(run.folder, by_signal=True)
    assert not stopped_by_signal(run.folder)


@pytest.mark.parametrize(
    "case",
    ["he stopped it", "he paused it", "it ended", "no time is left", "three times already"]
    + ["it never had a supervisor", "its supervisor left", "its supervisor lives", "it works"],
)
def test_other_runs_are_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    spawned: list[list[str]] = []
    monkeypatch.setattr(launch, "spawn", lambda argv, log: spawned.append(argv))
    folder = tmp_path / NAME
    folder.mkdir()
    checkpoint(folder, 123)
    left = time.time() + 300
    detached._sign(folder, left, 2)
    assert detached.carry_on(tmp_path) == [NAME] and spawned[0][-1] == str(folder)
    with ExitStack() as held:
        if case == "he stopped it":
            request_stop(folder)
        elif case == "he paused it":
            request_pause(folder)
        elif case == "it ended":
            ended = {"state": "failed", "reason": "", "paused": False, "resume": {}}
            flow.write_checkpoint(folder, {**detached._checkpoint(folder), "ended": ended})
        elif case == "no time is left":
            detached._sign(folder, time.time() + 0.5, 0)
        elif case == "three times already":
            detached._sign(folder, left, 3)
        elif case == "it never had a supervisor":
            (folder / ALIVE_FILE).unlink()
        elif case == "its supervisor left":
            detached._sign(folder, left, 0, over=True)
        elif case == "its supervisor lives":
            held.enter_context(detached._sole(folder))
        else:
            held.enter_context(EventLog(folder / EVENTS_FILE))
        assert detached.carry_on(tmp_path) == [] and len(spawned) == 1
        if case not in ("it never had a supervisor", "it works", "it ended"):
            assert detached.main(["--adopt", str(folder)]) == 2  # nor if someone asks directly


def test_time_while_the_mac_was_off_does_not_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, yesterday = tmp_path / NAME, time.time() - 86400
    folder.mkdir()
    checkpoint(folder, 123)  # ten minutes in all, one second used at its last step
    flow.write_checkpoint(folder, {**detached._checkpoint(folder), "updated": yesterday - 100})
    # Its pid is not in the log. It was cut off as well, before its worker wrote a word.
    sign = {"pid": 1, "at": yesterday, "left": 240, "resumes": 1}
    (folder / ALIVE_FILE).write_text(json.dumps(sign))
    saved = detached._checkpoint(folder)
    assert ending.used(saved, sign) == 360 and ending.used(saved, {}) > 86400
    assert ending.ahead({**saved, "alive": sign})["same"] is False
    assert History(tmp_path).get(NAME)["resumable"] and not ending.unchanged(
        {**saved, "alive": sign_of_life(folder)}, None
    )
    taken: list[tuple[list[str], float, str]] = []
    monkeypatch.setattr(
        detached, "_supervise", lambda _, argv, deadline, why: taken.append((argv, deadline, why))
    )
    detached._adopt(folder)
    ((argv, deadline, why),) = taken
    assert deadline == pytest.approx(time.time() + 240, abs=3) and why == "restart"
    assert argv[:2] == ["--recover-owner", "123"]
    assert detached._checkpoint(folder)["spent"]["seconds"] == pytest.approx(360, abs=3)
    assert sign_of_life(folder)["resumes"] == 2


@pytest.mark.parametrize(("already", "workers"), [(0, 3), (1, 3), (2, 2), (3, 1)])
def test_its_supervisor_counts_the_same_three_times(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, already: int, workers: int
) -> None:
    launched: list[list[str]] = []

    class Lost:
        def __init__(self, args: list[str]) -> None:
            launched.append(args)
            self.pid = 100 + len(launched)

        def __enter__(self) -> Lost:
            return self

        def wait(self, timeout: float) -> int:
            checkpoint(tmp_path, self.pid)
            return -signal.SIGKILL

        def __exit__(self, *_: object) -> None:
            pass

    monkeypatch.setattr(detached.subprocess, "Popen", Lost)
    monkeypatch.setattr(awake.IdleSleepAssertion, "update", lambda _: None)
    monkeypatch.setattr(detached.time, "sleep", lambda _: None)
    detached._sign(tmp_path, time.time() + 600, already)
    assert detached.supervise(tmp_path, ["fresh.json"], time.time() + 600) == 3
    assert len(launched) == workers
    assert sign_of_life(tmp_path)["resumes"] == min(3, already + 2)


def test_time_asleep_does_not_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    now, waits, stopped = time.time(), [0.0], []
    began = now

    class Worker:
        pid = 123

        def __init__(self, args: list[str]) -> None:
            pass

        def __enter__(self) -> Worker:
            return self

        def wait(self, timeout: float) -> int:
            nonlocal now
            if stopped:
                return 3
            waits[0] += 1
            now += 7200 if waits[0] == 5 else timeout  # the lid was closed for two hours
            raise subprocess.TimeoutExpired("worker", timeout)

        def terminate(self) -> None:
            stopped.append(now - began)

        def __exit__(self, *_: object) -> None:
            pass

    monkeypatch.setattr(detached.subprocess, "Popen", Worker)
    monkeypatch.setattr(detached.time, "time", lambda: now)
    monkeypatch.setattr(awake.IdleSleepAssertion, "update", lambda _: None)
    assert detached.supervise(tmp_path, ["new.json"], began + 60) == 3
    assert stopped == [pytest.approx(7260, abs=2)]


@pytest.mark.parametrize("state", ["running", "interrupted", "failed"])
def test_the_queue_waits_for_a_run_that_went_on(tmp_path: Path, state: str) -> None:
    before = "2026-12-01T00:00:00+00:00"
    items = [{"id": "a", "mode": "flow", "state": state, "pid": 111, "started": before}]
    items.append({"id": "b", "mode": "flow", "state": "waiting", "pid": None, "started": None})
    (tmp_path / jobs.STORE).write_text(json.dumps({"held": False, "items": items}))
    (tmp_path / NAME).mkdir()
    with EventLog(tmp_path / NAME / EVENTS_FILE) as log:
        log.emit(RUN, "run_started", pid=111, mode="flow", task="Finish it")
        went_on = {"why": "crash", "automatic": 1, "message": "It went on."}
        log.emit(RUN, "run_resumed", pid=222, **went_on)
        history = History(tmp_path)
        assert history.get(NAME)["went_on"]["message"] == "It went on."
        assert jobs._take(tmp_path, history) == (None, True)
        assert jobs.snapshot(tmp_path, history)["items"][0]["state"] == "running"
        log.emit(RUN, "run_finished", state="passed", ok=True)
    assert jobs.snapshot(tmp_path, history)["items"][0]["state"] == "done"
    assert jobs._take(tmp_path, history)[0]["id"] == "b"


def test_both_ways_to_open_the_app_look_for_interrupted_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Page:
        server_address = ("127.0.0.1", 1)

        def serve_forever(self) -> None:
            pass

        def server_close(self) -> None:
            pass

    seen: list[Path] = []
    monkeypatch.setattr(detached, "carry_on", lambda root: seen.append(root) or [])
    monkeypatch.setattr(app.watch, "make_server", lambda root, port: Page())
    monkeypatch.setattr(app.registry, "discover", lambda root: None)
    monkeypatch.setattr(app, "_parent_holds_stdin", lambda: False)
    monkeypatch.setattr(app, "open_window", lambda url: None)
    monkeypatch.setattr(app, "is_ours", lambda port: False)
    root = tmp_path.resolve()
    assert app.serve(root, 0) == 0
    assert app.run(Namespace(root=str(root), install=False, serve=False, port=1)) == 0
    assert seen == [root, root]
