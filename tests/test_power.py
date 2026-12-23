"""Overnight, a run waits for the charger. No test reads this Mac's own battery."""

# ruff: noqa: F811 (shared fixtures are injected by name)
from __future__ import annotations

import argparse
import json
import subprocess
import threading
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_arena import awake, detached, flow, launch, power, watch
from agent_arena.events import read_events
from agent_arena.power import Power
from agent_arena.runs import CHARGER_FILE, request_pause, request_stop

from .test_detached import request
from .test_flow import events, go, no_prices, only_run, repo, resume, wait_for  # noqa: F401
from .test_night import DIRECT, calls, crew, plan
from .test_starting_failures import MAC, project

pytestmark = pytest.mark.usefixtures("no_prices")
SOURCE = power.source  # before the suite's own stand-in replaces it
BATTERY = " -InternalBattery-0 (id=7209059)\t{}; present: true\n"


class Mac:
    """A power source that a test can change while a run works."""

    def __init__(self) -> None:
        self.now = Power(True, 100)

    def __call__(self) -> Power:
        return self.now


@pytest.fixture
def mac(monkeypatch: pytest.MonkeyPatch) -> Mac:
    found = Mac()
    monkeypatch.setattr(power, "source", found)
    monkeypatch.setattr(flow, "CHARGER_POLL", 0.02)
    return found


def meanwhile(tmp_path: Path, act: Callable[[Path], None]) -> threading.Thread:
    """Do something to the run once it says that it waits."""

    def watch_it() -> None:
        wait_for("the run", lambda: list((tmp_path / "runs").glob("*/events.jsonl")))
        run = only_run(tmp_path)
        wait_for("the wait", lambda: any(told(list(read_events(run / "events.jsonl")))))
        wait_for("the clock to stop", (run / CHARGER_FILE).exists)
        act(run)

    helper = threading.Thread(target=watch_it)
    helper.start()
    return helper


def told(log: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e for e in log if e["kind"] == "note" and e.get("what") in ("waiting", "waited")]


def recover(tmp_path: Path, capsys: Any) -> dict[str, Any]:
    """What a supervisor does after its worker was lost."""
    (state,) = (tmp_path / "runs").glob("*/state.json")
    saved = json.loads(state.read_text())
    parser = argparse.ArgumentParser()
    flow.add_arguments(parser)
    args = parser.parse_args(["--resume", str(state.parent), "--out", str(tmp_path / "runs")])
    args.json = True
    assert flow.run(args, recover_owner=saved["owner"]) == 0
    result: dict[str, Any] = json.loads(capsys.readouterr().out)
    return result


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        (f"Now drawing from 'AC Power'\n{BATTERY.format('54%; charging; 1:20')}", Power(True, 54)),
        (f"Now drawing from 'AC Power'\n{BATTERY.format('100%; charged')}", Power(True, 100)),
        (f"Now drawing from 'Battery Power'\n{BATTERY.format('9%; discharging')}", Power(False, 9)),
        ("Now drawing from 'Battery Power'\n", Power(False, None)),
        ("Now drawing from 'UPS Power'\n -UPS\t80%; discharging\n", Power(False, 80)),
        ("Now drawing from 'AC Power'\n", Power(True, None)),  # a desktop
        ("", Power(True, None)),
    ],
)
def test_what_pmset_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, said: str, expected: Power
) -> None:
    tool = tmp_path / "pmset"
    (tmp_path / "said.txt").write_text(said)
    tool.write_text('#!/bin/sh\n[ "$*" = "-g batt" ] && cat "${0%/*}/said.txt"\n')
    tool.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    assert SOURCE() == expected
    assert expected.low == (not expected.plugged and expected.percent == 9)
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))
    assert SOURCE() == Power(True)  # another system has no pmset


@MAC
def test_start_waits_for_the_charger_and_that_time_does_not_count(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, mac: Mac
) -> None:
    project(repo)
    crew(tmp_path, monkeypatch, codex={"pace": 6})
    spec = plan(repo, models=DIRECT)
    mac.now = Power(False, 60)

    def plug_in(run: Path) -> None:
        time.sleep(2)
        begun = [e["kind"] for e in read_events(run / "events.jsonl")]
        assert not {"step_started", "agent_started", "check"} & set(begun)
        mac.now = Power(True, 60)

    helper, began = meanwhile(tmp_path, plug_in), time.monotonic()
    code, result = go(tmp_path, capsys, spec)
    took = time.monotonic() - began
    helper.join()
    assert code == 0, result["reason"]
    assert [e["message"] for e in told(events(result))] == [
        "This Mac is on battery at 60%. The run starts when the charger is in.",
        "The charger is in. The run goes on.",
    ]
    assert result["seconds"] < took - 1.9
    assert not (Path(result["run_dir"]) / CHARGER_FILE).exists()


@MAC
def test_the_supervisors_clock_stops_as_soon_as_the_wait_begins(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, mac: Mac
) -> None:
    project(repo)
    crew(tmp_path, monkeypatch)
    spec = plan(repo, models=DIRECT)
    monkeypatch.setattr(flow, "CHARGER_POLL", 30.0)  # it must not take a first look to stop it
    mac.now = Power(False, 60)
    helper, began = meanwhile(tmp_path, request_stop), time.monotonic()
    code, _ = go(tmp_path, capsys, spec)
    helper.join()
    assert code == 3 and time.monotonic() - began < 20


@MAC
def test_started_on_battery_it_finishes_the_step_at_20_percent_and_then_waits(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, mac: Mac
) -> None:
    project(repo)
    crew(tmp_path, monkeypatch, codex={"pace": 6})
    log, plugged = tmp_path / "bin/calls.jsonl", threading.Event()
    monkeypatch.setattr(
        power,
        "source",
        lambda: Power(plugged.is_set(), 20 if log.exists() and "build" in log.read_text() else 60),
    )
    at_rest: list[tuple[str, str]] = []

    def plug_in(run: Path) -> None:
        steps = [e for e in read_events(run / "events.jsonl") if e["kind"].startswith("step_")]
        at_rest.append((steps[-1]["kind"], steps[-1]["step"]))
        at_rest.append((json.loads((run / "state.json").read_text())["charger"], ""))
        plugged.set()

    helper = meanwhile(tmp_path, plug_in)
    code, result = go(tmp_path, capsys, plan(repo, models=DIRECT), "--on-battery")
    helper.join()
    assert code == 0, result["reason"]
    assert at_rest == [("step_finished", "build"), ("needed", "")]
    assert [e["message"] for e in told(events(result))] == [
        "This Mac is on battery at 20%. The work is saved. The run goes on when the charger is in.",
        "The charger is in. The run goes on.",
    ]
    assert calls(tmp_path) == ["codex"]  # nothing was done twice


@MAC
def test_a_run_started_on_a_low_battery_by_choice_does_not_wait(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, mac: Mac
) -> None:
    project(repo)
    crew(tmp_path, monkeypatch, codex={"pace": 6})
    mac.now = Power(False, 15)
    code, result = go(tmp_path, capsys, plan(repo, models=DIRECT), "--on-battery")
    assert code == 0 and not told(events(result)), result["reason"]


@MAC
@pytest.mark.parametrize("how", ["stop", "pause"])
def test_stop_and_pause_end_the_wait_and_resume_goes_on(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, mac: Mac, how: str
) -> None:
    project(repo)
    crew(tmp_path, monkeypatch, codex={"pace": 6})
    mac.now = Power(False, 60)
    helper = meanwhile(tmp_path, {"stop": request_stop, "pause": request_pause}[how])
    code, result = go(tmp_path, capsys, plan(repo, models=DIRECT))
    helper.join()
    assert code == 3 and result["paused"] == (how == "pause") and result["calls"] == 0
    assert not (Path(result["run_dir"]) / CHARGER_FILE).exists()
    code, result = resume(tmp_path, capsys, result["run_dir"])  # he is there and asked for it
    assert code == 0 and len(told(events(result))) == 1, result["reason"]


@MAC
def test_a_worker_lost_while_it_waits_is_replaced_and_still_waits(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, mac: Mac
) -> None:
    project(repo)
    crew(tmp_path, monkeypatch, codex={"pace": 6})
    spec, rest, crashed = plan(repo, models=DIRECT), flow.Engine._rest, []
    mac.now = Power(False, 60)

    def cut(self: Any) -> None:
        rest(self)
        if not crashed:
            crashed.append(True)
            raise RuntimeError("power cut")

    monkeypatch.setattr(flow.Engine, "_rest", cut)
    with pytest.raises(RuntimeError, match="power cut"):
        go(tmp_path, capsys, spec)
    assert (only_run(tmp_path) / CHARGER_FILE).exists()

    def plug_in() -> None:
        path = only_run(tmp_path) / "events.jsonl"
        wait_for("the second wait", lambda: len(told(list(read_events(path)))) == 2)
        assert not (tmp_path / "bin/calls.jsonl").exists()
        mac.now = Power(True, 60)

    helper = threading.Thread(target=plug_in)
    helper.start()
    result = recover(tmp_path, capsys)
    helper.join()
    assert [e["what"] for e in told(events(result))] == ["waiting", "waiting", "waited"]


def test_by_day_nothing_looks_at_the_battery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    def never() -> Power:
        raise AssertionError("a run by day read the power source")

    monkeypatch.setattr(power, "source", never)
    spec = {**request()["spec"], "overnight": False, "task": "Six times seven?"}
    code, result = go(tmp_path, capsys, spec)
    assert code == 0, result["reason"]


def test_the_supervisors_clock_stands_still_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now, marker, stopped = 100.0, tmp_path / CHARGER_FILE, []
    marker.touch()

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
            now += timeout
            if now > 1000:
                marker.unlink(missing_ok=True)  # the charger is in after a quarter of an hour
            raise subprocess.TimeoutExpired("worker", timeout)

        def terminate(self) -> None:
            stopped.append(now)

        def __exit__(self, *_: object) -> None:
            pass

    monkeypatch.setattr(detached.subprocess, "Popen", Worker)
    monkeypatch.setattr(detached.time, "time", lambda: now)
    monkeypatch.setattr(awake.IdleSleepAssertion, "update", lambda _: None)
    assert detached.supervise(tmp_path, ["new.json"], 160.0) == 3
    assert stopped == [pytest.approx(1060, abs=2)]  # the whole minute that was left


def test_the_page_starts_it_without_the_charger_only_when_he_says_so(tmp_path: Path) -> None:
    def argv(**more: Any) -> list[str]:
        return launch.command(tmp_path, {**request(), **more}, tmp_path / "request.md")

    assert "--on-battery" not in argv()
    assert "--on-battery" not in argv(on_battery="yes")
    assert "--on-battery" in argv(on_battery=True)
    by_day = {**request()["spec"], "overnight": False}
    assert "--on-battery" not in argv(on_battery=True, spec=by_day)


def test_the_page_follows_the_power_source(tmp_path: Path, mac: Mac) -> None:
    mac.now = Power(False, 60)
    server = watch.make_server(tmp_path, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/api/runs"
        with urllib.request.urlopen(url, timeout=10) as reply:
            assert json.load(reply)["power"] == {"plugged": False, "percent": 60}
    finally:
        server.shutdown()
        server.server_close()
