"""An overnight run that a restart, crash or power cut interrupted goes on when the app starts.

Real local processes with a scripted answer and a check that waits once. No provider calls.
"""

# ruff: noqa: F811 (shared fixtures are injected by name)
from __future__ import annotations

import errno
import json
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
from argparse import Namespace
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import pytest

from agent_arena import app, awake, detached, ending, flow, jobs, launch
from agent_arena.errors import ArenaError
from agent_arena.events import RUN, EventLog, being_written, read_events
from agent_arena.history import History
from agent_arena.runs import (
    ALIVE_FILE,
    CHARGER_FILE,
    EVENTS_FILE,
    pause_requested,
    request_pause,
    request_stop,
    sign_of_life,
    stopped_by_signal,
)

from .test_detached import checkpoint, request
from .test_flow import go, no_prices, only_run, repo, wait_for  # noqa: F401
from .test_night import DIRECT, GUIDED, calls, crew, notes, plan
from .test_power import recover
from .test_starting_failures import MAC, project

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
        assert self.supervisor.poll() is None and worker != self.supervisor.pid
        assert os.getpgid(worker) == self.supervisor.pid
        assert being_written(self.folder / EVENTS_FILE)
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


def test_a_check_that_the_shutdown_killed_first_did_not_fail(run: Run, boot_at: Any) -> None:
    """Every program gets the same signal, in no fixed order."""
    worker = detached._checkpoint(run.folder)["owner"]
    for pid in json.loads((run.folder / flow.CHILDREN_FILE).read_text()):
        os.kill(int(pid), signal.SIGTERM)
    time.sleep(0.05)
    os.kill(worker, signal.SIGTERM)
    run.supervisor.terminate()
    assert run.supervisor.wait(timeout=25) == 3 and run.ended() == "stopped"
    boot_at(time.time() + 5)
    assert detached.carry_on(run.root) == [run.folder.name]
    wait_for("the end", lambda: run.ended() == "passed", 40)


class PowerCut(Exception):
    """Nothing after this point is written any more."""


def cut(engine: flow.Engine) -> bool:
    raise PowerCut


def test_a_killed_check_is_no_failure_even_if_the_power_goes_before_the_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    script = (
        "import os, pathlib, sys\npathlib.Path(sys.argv[1]).exists() or os.kill(os.getpid(), 15)"
    )
    spec = request(shlex.join([sys.executable, "-c", script, str(tmp_path / "up")]))["spec"]
    with monkeypatch.context() as patched, pytest.raises(PowerCut):
        patched.setattr(flow.Engine, "_going_down", cut)
        go(tmp_path, capsys, {**spec, "task": "Six times seven?"})
    capsys.readouterr()
    (tmp_path / "up").touch()
    result = recover(tmp_path, capsys)
    log = list(read_events(Path(result["run_dir"]) / EVENTS_FILE))
    assert [e["status"] for e in log if e["kind"] == "check"] == ["FAIL", "PASS"]


@MAC
def test_a_killed_builder_is_called_again_even_if_the_power_goes_before_the_checkpoint(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, no_prices: None
) -> None:
    project(repo, 3)
    crew(tmp_path, monkeypatch)
    cut_builder(tmp_path, "agent")
    with monkeypatch.context() as patched, pytest.raises(PowerCut):

        def cut_here(engine: flow.Engine) -> bool:
            patched.setattr(flow.Engine, "_settle", lambda *_: None)
            raise PowerCut

        patched.setattr(flow.Engine, "_going_down", cut_here)
        go(tmp_path, capsys, plan(repo, models=DIRECT))
    capsys.readouterr()
    result = recover(tmp_path, capsys)
    assert calls(tmp_path) == ["codex", "codex 1", "codex 1", "codex 2"]
    assert notes(result) == []


def cut_builder(tmp_path: Path, first: str) -> None:
    """The builder's second turn is killed half way. The worker hears of it first, or later."""
    cut = f"""if job == "build" and turn == 2 and not (box / "down.txt").exists():
    (work / "maths.py").write_text("def half(\\n")
    if {first == "worker"}:
        for run in (box.parent / "runs").glob("*-flow-*"):
            (run / "STOP").write_text("signal\\n")
    (box / "down.txt").touch()
    os.kill(os.getpid(), 15)
"""
    tool = tmp_path / "bin/codex"
    text, here = tool.read_text(), 'if job == "small":\n'
    assert text.count(here) == 1
    tool.write_text(text.replace(here, cut + here))


@MAC
@pytest.mark.parametrize("models", [GUIDED, DIRECT])
@pytest.mark.parametrize("first", ["agent", "worker"])
def test_a_builder_that_the_shutdown_killed_is_called_again(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    no_prices: None,
    boot_at: Any,
    models: list[str],
    first: str,
) -> None:
    project(repo, 3)
    crew(tmp_path, monkeypatch)
    monkeypatch.setattr(flow, "SAME_SIGNAL", 10.0)  # this Mac can be busy with other tests
    cut_builder(tmp_path, first)

    def later() -> None:
        wait_for("the shutdown", (tmp_path / "bin/down.txt").exists)
        time.sleep(0.1)
        request_stop(only_run(tmp_path), by_signal=True)

    helper = threading.Thread(target=later)
    helper.start()
    code, result = go(tmp_path, capsys, plan(repo, models=models))
    helper.join()
    assert code == 3 and result["state"] == "stopped", result["reason"]
    folder = Path(result["run_dir"])
    detached._sign(folder, time.time() + 600, 0, over=True)
    boot_at(time.time() + 5)
    monkeypatch.setattr(detached, "_supervise", lambda *_, **__: 0)
    assert detached._adopt(folder) == 0
    capsys.readouterr()
    result = recover(tmp_path, capsys)
    assert calls(tmp_path) == ["codex", "codex 1", "codex 1", "codex 2"]
    assert notes(result) == []  # it was no failure, so nobody took over and nothing was undone


@MAC
def test_a_shutdown_during_the_first_tests_leaves_no_false_starting_point(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, no_prices: None
) -> None:
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "tests/test_slow.py").write_text("import time\ndef test_slow():\n    time.sleep(3)\n")
    project(repo, 3)
    crew(tmp_path, monkeypatch)
    monkeypatch.setattr(flow, "SAME_SIGNAL", 10.0)

    def shut_down() -> None:
        wait_for("the run", lambda: list((tmp_path / "runs").glob("*-flow-*/events.jsonl")))
        run = only_run(tmp_path)
        children = run / flow.CHILDREN_FILE
        wait_for("the tests", lambda: children.is_file() and json.loads(children.read_text()))
        time.sleep(0.5)
        for pid in json.loads(children.read_text()):
            os.kill(int(pid), signal.SIGTERM)
        time.sleep(0.1)
        request_stop(run, by_signal=True)

    helper = threading.Thread(target=shut_down)
    helper.start()
    code, result = go(tmp_path, capsys, plan(repo, models=DIRECT))
    helper.join()
    assert code == 3 and result["state"] == "stopped", result["reason"]
    assert "baseline" not in detached._checkpoint(Path(result["run_dir"]))["context"]


def test_a_run_that_he_paused_stays_paused_when_the_mac_restarts(run: Run, boot_at: Any) -> None:
    request_pause(run.folder)  # the check goes on, and then the Mac shuts down
    run.supervisor.terminate()
    assert run.supervisor.wait(timeout=25) == 3 and run.ended() == "stopped"
    boot_at(time.time() + 5)
    assert detached.carry_on(run.root) == [] and pause_requested(run.folder)
    started = launch.resume(run.root, run.folder, None, settle_seconds=15)  # his own click counts
    wait_for("the end", lambda: run.ended() == "passed", 40)
    assert started["pid"] and not pause_requested(run.folder)


def test_a_takeover_that_was_cut_off_itself_is_taken_over(
    run: Run, boot_at: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def power_cut(*_: Any, **__: Any) -> int:
        raise PowerCut

    run.supervisor.terminate()
    assert run.supervisor.wait(timeout=25) == 3
    boot_at(time.time() + 5)
    with monkeypatch.context() as patched, pytest.raises(PowerCut):
        patched.setattr(detached, "_supervise", power_cut)
        detached._adopt(run.folder)
    assert run.ended() == "None" and run.log("run_resumed") == []
    assert detached.carry_on(run.root) == [run.folder.name]
    wait_for("the end", lambda: run.ended() == "passed", 40)
    assert [e["automatic"] for e in run.log("run_resumed")] == [2]


@pytest.mark.parametrize("first", ["supervisor", "worker"])
def test_a_shutdown_leaves_its_mark_even_if_the_worker_was_too_young(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    class Young:
        """It died before it could say anything."""

        pid = 123

        def __init__(self, args: list[str]) -> None:
            pass

        def __enter__(self) -> Young:
            return self

        def wait(self, timeout: float) -> int:
            if timeout == 15 or first == "worker":
                return -signal.SIGTERM
            signal.raise_signal(signal.SIGTERM)
            raise subprocess.TimeoutExpired("worker", timeout)

        def terminate(self) -> None:
            pass

        def __exit__(self, *_: object) -> None:
            pass

    folder = tmp_path / NAME
    folder.mkdir()
    checkpoint(folder, 123)
    monkeypatch.setattr(detached.subprocess, "Popen", Young)
    monkeypatch.setattr(awake.IdleSleepAssertion, "update", lambda _: None)
    assert detached.supervise(folder, ["new.json"], time.time() + 600) == 3
    assert stopped_by_signal(folder) and sign_of_life(folder)["over"]
    monkeypatch.setattr(launch, "spawn", lambda argv, log: None)
    monkeypatch.setattr(detached, "booted", lambda: time.time() + 5)
    assert detached.carry_on(tmp_path) == [NAME]


@pytest.mark.parametrize(("ago", "holds"), [(60, False), (700, True)])
def test_a_run_that_someone_ended_with_kill_stays_ended_once_that_is_clear(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ago: int, holds: bool
) -> None:
    """The window starts its server again during a shutdown, so a young signal proves nothing."""
    folder = tmp_path / NAME
    folder.mkdir()
    checkpoint(folder, 123)
    ended = {"state": "stopped", "reason": "", "paused": False, "resume": {}}
    flow.write_checkpoint(folder, {**detached._checkpoint(folder), "ended": ended})
    request_stop(folder, by_signal=True)
    sign = {"pid": 1, "at": time.time() - ago, "left": 240, "resumes": 0, "over": True}
    (folder / ALIVE_FILE).write_text(json.dumps(sign))
    monkeypatch.setattr(launch, "spawn", lambda argv, log: None)
    monkeypatch.setattr(detached, "booted", lambda: time.time() - 3600)
    assert detached.carry_on(tmp_path) == []
    assert stopped_by_signal(folder) != holds
    monkeypatch.setattr(detached, "booted", lambda: time.time() + 5)  # days later
    assert detached.carry_on(tmp_path) == ([] if holds else [NAME])


def test_a_run_that_finished_as_the_mac_went_down_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / NAME
    folder.mkdir()
    checkpoint(folder, 123)
    ended = {"state": "passed", "reason": "", "paused": False, "resume": {}}
    flow.write_checkpoint(folder, {**detached._checkpoint(folder), "ended": ended})
    request_stop(folder, by_signal=True)
    detached._sign(folder, time.time() + 300, 0, over=True)
    monkeypatch.setattr(launch, "spawn", lambda argv, log: pytest.fail("it has finished"))
    monkeypatch.setattr(detached, "booted", lambda: time.time() + 5)
    assert detached.carry_on(tmp_path) == []


@pytest.mark.parametrize("why", ["", "restart", "crash"])
@pytest.mark.parametrize(
    ("first", "reason", "second", "after"),
    [
        ("broke", "codex usage limit reached until Fri 06:00", "running", ["", "restart", "crash"]),
        ("broke", "codex usage limit reached until Fri 06:00", "stopped", ["restart"]),
        ("broke", "codex usage limit reached until Fri 06:00", "parked", []),
        ("broke", "the limit of 240 agent calls was reached", "running", []),
        ("failed", "build: boom", "running", []),
        ("stopped", "stopped by you", "running", []),
    ],
)
def test_a_part_whose_tool_is_away_does_not_hold_up_the_other_after_a_crash(
    tmp_path: Path, first: str, reason: str, second: str, after: list[str], why: str
) -> None:
    checkpoint(tmp_path, 123)
    saved = detached._checkpoint(tmp_path)
    saved["walkers"] = {
        "": {"status": "waiting", "cursor": "build"},
        "b1": {"status": first, "cursor": "build", "reason": reason},
        "b2": {"status": second, "cursor": "test", "reason": ""},
    }
    flow.write_checkpoint(tmp_path, saved)
    with EventLog(tmp_path / EVENTS_FILE) as log:
        outcome = "error" if first == "failed" else "stopped"
        log.emit(RUN, "step_finished", lane="b1", step="build", outcome=outcome)
    assert detached._interrupted(tmp_path, 123, time.time() + 600, why) is (why in after)


@pytest.mark.parametrize("why", ["", "restart", "crash"])
@pytest.mark.parametrize(
    ("first", "second", "steps", "goes_on"),
    [
        ("failed", "running", "merge repair", True),
        ("failed", "parked", "merge repair", True),
        ("failed", "running", "merge", False),  # the merge needs every part then
        ("failed", "failed", "merge repair", False),
        ("merged", "merged", "merge repair", True),  # a repair of the merged work was under way
        ("failed", "running", "", True),  # rivals: one that passes is enough
        ("failed", "parked", "", True),
        ("failed", "failed", "", False),
    ],
)
def test_a_part_that_neither_tool_could_build_does_not_end_the_night_after_a_crash(
    tmp_path: Path, first: str, second: str, steps: str, goes_on: bool, why: str
) -> None:
    checkpoint(tmp_path, 123)
    saved = detached._checkpoint(tmp_path)
    kinds = {"build": "build", "merge": "merge", "repair": "build"}
    saved["spec"]["nodes"] = [{"id": n, "kind": kinds[n]} for n in ["build", *steps.split()]]
    saved["result"] = {"merged": first == "merged"}
    saved["walkers"] = {
        "": {"status": "waiting", "cursor": "build"},
        "b1": {"status": first, "cursor": "build", "reason": "build: boom"},
        "b2": {"status": second, "cursor": "merge", "reason": ""},
    }
    if first == "merged":
        saved["walkers"]["m"] = {"status": "running", "cursor": "repair"}
    flow.write_checkpoint(tmp_path, saved)
    with EventLog(tmp_path / EVENTS_FILE) as log:
        log.emit(RUN, "step_finished", lane="b1", step="build", outcome="error")
    assert detached._interrupted(tmp_path, 123, time.time() + 600, why) is goes_on


@pytest.mark.parametrize("lane", ["b1", flow.TRUNK], ids=["a builder", "the planner"])
def test_a_run_goes_on_after_a_crash_if_the_other_tool_was_about_to_try(
    tmp_path: Path, lane: str
) -> None:
    checkpoint(tmp_path, 123)
    saved = detached._checkpoint(tmp_path)
    walker = {"status": "running", "cursor": "build"}
    tried, aside = {"tried": [{"by": "codex"}]}, {"aside": {"tests": "a failure that was left"}}
    for night, goes_on in ((tried, True), (aside, True), ({}, False)):
        saved["walkers"] = {lane: {**walker, "night": night}}
        flow.write_checkpoint(tmp_path, saved)
        with EventLog(tmp_path / EVENTS_FILE) as log:
            log.emit(RUN, "step_finished", lane=lane, step="build", outcome="error")
        assert detached._interrupted(tmp_path, 123, time.time() + 600, "crash") is goes_on


def test_a_blank_process_record_does_not_hold_up_a_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a power cut leaves one, and no process survives that."""
    ledger, synced = flow.Ledger(tmp_path / flow.CHILDREN_FILE), []
    for blank in ("", "\n", "\0" * 40):
        ledger.path.write_text(blank)
        assert ledger.stop_strays() == 0
    ledger.path.write_text("{")
    with pytest.raises(ArenaError, match="process ledger"):
        ledger.stop_strays()
    monkeypatch.setattr(os, "fsync", synced.append)
    ledger.add(os.getpid())
    assert len(synced) == 1 and str(os.getpid()) in ledger.path.read_text()


def test_a_power_cut_leaves_the_old_record_or_the_new_one_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The words are on the disk before the file gets its name. A full disk changes nothing."""
    order: list[tuple[str, int]] = []
    sync, replace = os.fsync, os.replace

    def synced(handle: int) -> None:
        order.append(("sync", os.fstat(handle).st_size))
        sync(handle)

    def replaced(scratch: Path, path: Path) -> None:
        order.append(("replace", scratch.stat().st_size))
        replace(scratch, path)

    monkeypatch.setattr(os, "fsync", synced)
    monkeypatch.setattr(os, "replace", replaced)
    checkpoint(tmp_path, 123)
    detached._sign(tmp_path, time.time() + 600, 1)
    sizes = [(tmp_path / name).stat().st_size for name in (flow.STATE_FILE, ALIVE_FILE)]
    assert order == [(what, size) for size in sizes for what in ("sync", "replace")]
    saved, sign = detached._checkpoint(tmp_path), sign_of_life(tmp_path)

    def full(handle: int) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, "fsync", full)
    with pytest.raises(OSError, match="No space"):
        flow.write_checkpoint(tmp_path, {**saved, "owner": 456})
    detached._sign(tmp_path, time.time() + 5, 2)  # it never ends the work
    assert detached._checkpoint(tmp_path) == saved and sign_of_life(tmp_path) == sign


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
    taken: list[tuple[list[str], float, str, dict[str, float]]] = []
    monkeypatch.setattr(
        detached,
        "_supervise",
        lambda _, argv, deadline, why, **more: taken.append((argv, deadline, why, more)),
    )
    monkeypatch.setattr(detached, "booted", lambda: time.time() - 3600)  # it was off all day
    detached._adopt(folder)
    ((argv, deadline, why, more),) = taken
    assert more == {"limit": 600, "grace": detached.GRACE}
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


@pytest.mark.parametrize("rests", [False, True])
def test_the_worker_ends_at_its_own_limit_before_the_supervisor_steps_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rests: bool
) -> None:
    """Its last words then name the time limit. A wait for the charger never shortens that."""
    began = now = time.time()
    looks, stopped = [0], []

    class Worker:
        pid = 123

        def __init__(self, args: list[str]) -> None:
            pass

        def __enter__(self) -> Worker:
            return self

        def wait(self, timeout: float) -> int:
            nonlocal now
            looks[0] += 1
            if rests and looks[0] == 3:
                (tmp_path / CHARGER_FILE).touch()
            if rests and looks[0] == 6:
                (tmp_path / CHARGER_FILE).unlink()
            if now >= began + 60 + (4 if rests else 0) + 5:
                return 3
            now += timeout
            raise subprocess.TimeoutExpired("worker", timeout)

        def terminate(self) -> None:
            stopped.append(now - began)

        def __exit__(self, *_: object) -> None:
            pass

    monkeypatch.setattr(detached.subprocess, "Popen", Worker)
    monkeypatch.setattr(detached.time, "time", lambda: now)
    monkeypatch.setattr(awake.IdleSleepAssertion, "update", lambda _: None)
    code = detached.supervise(tmp_path, ["new.json"], began + 60, limit=60, grace=6)
    assert code == 3 and stopped == []
    sign = sign_of_life(tmp_path)
    assert sign["limit"] == 60 and sign["left"] == pytest.approx(-5, abs=0.1)


def test_the_app_starts_a_supervisor_with_the_limit_and_some_grace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    given: list[dict[str, float]] = []
    monkeypatch.setattr(detached, "supervise", lambda *_, **more: given.append(more) or 0)
    body = request()
    body["spec"]["limits"] = {"minutes": 95}
    argv, _ = launch.prepare(tmp_path, body)
    assert detached.main(argv[argv.index("agent_arena.detached") + 1 :]) == 0
    assert given == [{"limit": 95 * 60, "grace": detached.GRACE}]


def test_a_higher_limit_does_not_give_back_time_that_was_used(tmp_path: Path) -> None:
    saved = {
        "ended": None,
        "updated": time.time() - 9000,
        "spent": {"seconds": 300 * 60},
        "spec": {"limits": {"minutes": 480}},
    }
    before = {"pid": 1, "at": time.time(), "left": 60 * 60, "resumes": 3}
    assert ending.used(saved, before) == 420 * 60
    # He resumes with 600 minutes. Its supervisor signs before the worker reads the checkpoint.
    after = {**before, "left": 180 * 60, "limit": 600 * 60}
    assert ending.used(saved, after) == 420 * 60
    # The power goes before that worker has written the new limit.
    folder = tmp_path / NAME
    folder.mkdir()
    checkpoint(folder, 123)  # its limit is 10 minutes
    detached._sign(folder, time.time() + 300, 0, limit=1200)
    assert detached._interrupted(folder, 123, time.time() + 300, "crash")
    assert detached._checkpoint(folder)["spent"]["seconds"] == pytest.approx(900, abs=2)


@pytest.mark.parametrize("state", ["running", "interrupted", "failed", "stopped"])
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


def test_every_way_to_open_the_app_looks_for_interrupted_runs(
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
    probes: list[tuple[int, Path]] = []

    def occupied(port: int, root: Path) -> bool:
        probes.append((port, root))
        return False

    monkeypatch.setattr(app, "is_ours", occupied)
    root = tmp_path.resolve()
    assert app.serve(root, 0) == 0
    assert app.run(Namespace(root=str(root), install=False, serve=False, port=1)) == 0
    assert app.watch.run(Namespace(root=str(root), run=None, port=1, no_open=True)) == 0
    assert probes == [(1, root)]
    assert seen == [root] * 3


def test_the_page_opens_even_if_no_run_can_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    folder = tmp_path / NAME
    folder.mkdir()
    checkpoint(folder, 123)
    detached._sign(folder, time.time() + 300, 0)
    (folder / flow.STATE_FILE).write_text("")  # what a power cut can leave of a file
    assert detached.carry_on(tmp_path) == []
    assert f"{NAME} could not go on by itself" in capsys.readouterr().err

    def refuse(*_: Any) -> Any:
        raise PermissionError("no")

    monkeypatch.setattr(Path, "glob", refuse)
    assert detached.carry_on(tmp_path) == []
