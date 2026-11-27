import hashlib
import json
import os
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from agent_arena.control import swarm_runtime as runtime
from agent_arena.control import swarm_transport as transport
from agent_arena.control.swarm import GraphLedger
from agent_arena.process import ProcessRunner, ProcessTerminationError


@pytest.fixture(autouse=True)
def isolated_worker_slots(tmp_path, monkeypatch):
    monkeypatch.setenv("TMPDIR", str(tmp_path))


# Instrument only the scripted inference inside each real guardian. Each child
# announces its PID and waits until the test releases the agents or cancels them.
def slow_provider(directory):
    return f"""
import json, os, sys, time
from pathlib import Path
request = json.load(sys.stdin)
root = Path({str(directory)!r})
(root / str(os.getpid())).write_text(str(os.getppid()))
end = time.monotonic() + 12
while time.monotonic() < end:
    if (root / 'release').exists() or (root / request['role']).exists():
        break
    time.sleep(.02)
print(json.dumps(dict(answer='42' if request['round'] else '41', evidence=[], proposals=[])))
"""


def instrument(directory):
    # Used in one external coordinator too, to exercise the real SIGINT handler.
    script = slow_provider(directory)
    return f"""
import sys
from agent_arena.process import ProcessRunner
from agent_arena.control import swarm_transport as wire
real = ProcessRunner.run
def launch(self, argv, **kwargs):
    if list(argv) == [sys.executable, '-P', '-m', wire.MODULE]:
        prelude = "from agent_arena.providers import swarm_cli; swarm_cli._OFFLINE="
        prelude += repr({script!r})
        prelude += "; from agent_arena.control.swarm_transport import worker_stdio"
        prelude += "; raise SystemExit(worker_stdio())"
        argv = [sys.executable, '-P', '-c', prelude]
    return real(self, argv, **kwargs)
"""


@pytest.fixture
def blocked_children(tmp_path, monkeypatch):
    location = tmp_path / "children"
    location.mkdir()
    bindings = {}
    exec(instrument(location), bindings)
    monkeypatch.setattr(ProcessRunner, "run", bindings["launch"])
    return location


def wait_for_pids(location, count):
    end = time.monotonic() + 6
    while time.monotonic() < end:
        pids = [int(p.name) for p in location.iterdir() if p.name.isdecimal()]
        if len(pids) == count:
            return pids
        time.sleep(0.025)
    pytest.fail(f"expected {count} simultaneous test-provider processes")


def graph(ledger, count=1, **kw):
    return ledger.submit(
        "What is 40 + 1?",
        [("offline", "independent_solver")] * count,
        answer_sha256=hashlib.sha256(b"41").hexdigest(),
        timeout=12,
        time_limit=20,
        **kw,
    )["id"]


def test_real_guardians_overlap_pause_drains_and_resume_does_not_repeat(tmp_path, blocked_children):
    ledger = GraphLedger(tmp_path / "state")
    ident = graph(ledger, 2)
    with ThreadPoolExecutor(1) as host:
        future = host.submit(runtime.run_graph, ledger, ident)
        try:
            pids = wait_for_pids(blocked_children, 2)
            assert all(os.kill(pid, 0) is None for pid in pids)
            ledger.control(ident, "pause")
            with pytest.raises((ValueError, RuntimeError)):
                runtime.run_graph(ledger, ident, resume=True)
            assert ledger.get(ident)["state"] == "paused"
        finally:
            (blocked_children / "release").touch()
        paused = future.result(timeout=8)
    assert paused["state"] == "paused"
    assert paused["calls"] == 2
    assert [n["state"] for n in paused["nodes"]] == ["done", "done", "pending"]
    result = runtime.run_graph(ledger, ident, resume=True)
    assert result["state"] == "verified"
    assert result["calls"] == 3
    assert [n["attempts"] for n in result["nodes"]] == [1, 1, 1]


@pytest.mark.parametrize("action", ["emergency", "cancel"])
def test_stop_terminates_owned_provider_groups(tmp_path, blocked_children, action):
    ledger = GraphLedger(tmp_path / "state")
    ident = graph(ledger)
    with ThreadPoolExecutor(1) as host:
        future = host.submit(runtime.run_graph, ledger, ident)
        try:
            pids = wait_for_pids(blocked_children, 1)
            if action == "emergency":
                ledger.emergency(True)
            else:
                ledger.control(ident, "cancel", "t1")
            result = future.result(timeout=8)
        finally:
            (blocked_children / "release").touch()
    assert result["state"] == ("stopped" if action == "emergency" else "cancelled")
    assert "cleanup_unconfirmed" not in result
    for pid in pids:
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
    assert result["calls"] == 1


def coordinator(location, home, ident):
    code = (
        instrument(location)
        + """
import json
from pathlib import Path
from agent_arena.control.swarm import GraphLedger
from agent_arena.control.swarm_runtime import run_graph
ProcessRunner.run = launch
print(json.dumps(run_graph(GraphLedger(Path(sys.argv[1])), sys.argv[2])))
"""
    )
    return subprocess.Popen(
        [sys.executable, "-c", code, str(home), ident],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def test_sigint_parks_graph_and_terminates_child(tmp_path):
    ledger = GraphLedger(tmp_path / "state")
    location = tmp_path / "providers"
    location.mkdir()
    ident = graph(ledger)
    with coordinator(location, tmp_path / "state", ident) as proc:
        try:
            (pid,) = wait_for_pids(location, 1)
            proc.send_signal(signal.SIGINT)
            output, errors = proc.communicate(timeout=8)
            assert proc.returncode == 0, errors
        finally:
            (location / "release").touch()
            if proc.poll() is None:
                proc.kill()
    assert json.loads(output)["state"] == "paused"
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    resumed = runtime.run_graph(ledger, ident, resume=True)
    assert resumed["state"] == "verified"
    assert resumed["calls"] == 2


def test_retain_unconfirmed_lease_and_block_other_run(tmp_path, monkeypatch):
    ledger = GraphLedger(tmp_path / "state")
    first, second = graph(ledger), graph(ledger)

    def unknown(*a, **kw):
        raise ProcessTerminationError("unconfirmed test group")

    monkeypatch.setattr(transport, "dispatch_local", unknown)
    result = runtime.run_graph(ledger, first)
    assert result["state"] == "paused"
    assert result["cleanup_unconfirmed"] == [result["nodes"][0]["attempt_id"]]
    assert ledger.get(first)["cleanup_unconfirmed"] == result["cleanup_unconfirmed"]
    assert any(row["kind"] == "swarm.cleanup_unconfirmed" for row in ledger.events(first))
    with pytest.raises(ValueError, match="outstanding worker lease"):
        runtime.run_graph(ledger, second)
    assert ledger.get(second)["calls"] == 0


def test_missed_heartbeat_cancels_silent_worker_with_bounded_budget(
    tmp_path, blocked_children, monkeypatch
):
    monkeypatch.setattr(runtime, "HEARTBEAT_GRACE", 0.4)
    monkeypatch.setattr(runtime, "CONTROL_INTERVAL", 0.1)
    ledger = GraphLedger(tmp_path / "state")
    ident = graph(ledger, max_agents=1)
    with ThreadPoolExecutor(1) as host:
        future = host.submit(runtime.run_graph, ledger, ident)
        try:
            (pid,) = wait_for_pids(blocked_children, 1)
            result = future.result(timeout=5)
        finally:
            (blocked_children / "release").touch()
    assert result["state"] == "failed" and result["calls"] == 1
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def hard_crash_trial(directory, *, advance_lease):
    """Crash the foreground owner with one committed sibling and one executing child."""
    home = directory / "state"
    ledger = GraphLedger(home)
    location = directory / "children"
    location.mkdir()
    (location / "independent_solver").touch()
    ident = ledger.submit(
        "Return 41.",
        [("offline", "independent_solver"), ("offline", "researcher")],
        parallel=1,
        timeout=8,
        time_limit=100,
        max_rounds=0,
        answer_sha256=hashlib.sha256(b"41").hexdigest(),
    )["id"]
    with coordinator(location, home, ident) as proc:
        try:
            pids = wait_for_pids(location, 2)
            before = ledger.get(ident)
            assert [n["state"] for n in before["nodes"]] == ["done", "running", "pending"]
            original = before["nodes"][0]["attempt_id"]
            interrupted = before["nodes"][1]["attempt_id"]
            active = []
            for pid in pids:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    continue
                active.append((pid, int((location / str(pid)).read_text())))
            assert len(active) == 1
            child, guardian = active[0]
            os.kill(guardian, 0)
            crash_at = time.time()
            proc.kill()
            assert proc.wait(timeout=5) == -signal.SIGKILL
            end = time.monotonic() + 7
            for owned in (child, guardian):
                while time.monotonic() < end:
                    try:
                        os.kill(owned, 0)
                    except ProcessLookupError:
                        break
                    time.sleep(0.025)
                else:
                    raise AssertionError("owned process survived coordinator crash")
            stopped_at = time.time()
        finally:
            (location / "release").touch()
            if proc.poll() is None:
                proc.kill()
    with ledger.transaction() as db:
        until = db.execute(
            "SELECT exclusive_until FROM swarm_attempts WHERE id=?", (interrupted,)
        ).fetchone()[0]
        assert until > time.time()
        if advance_lease:
            db.execute(
                "UPDATE swarm_attempts SET exclusive_until=? WHERE id=?",
                (time.time() - 1, interrupted),
            )
    resumed_at = time.time()
    graph_after = runtime.run_graph(ledger, ident)
    with ledger.transaction() as db:
        attempts = [
            dict(r)
            for r in db.execute(
                "SELECT id,task,start,end,result FROM swarm_attempts WHERE run=? ORDER BY start",
                (ident,),
            )
        ]
    assert graph_after["state"] == "verified"
    assert [n["attempts"] for n in graph_after["nodes"]] == [1, 2, 1]
    assert graph_after["nodes"][0]["attempt_id"] == original
    assert json.loads(attempts[1]["result"])["error"] == "lease_expired"
    assert advance_lease or attempts[2]["start"] >= until
    return {
        "run": ident,
        "fixture": "scripted-v1, two independent jobs and one join, parallel=1",
        "coordinator": "local",
        "signal": "SIGKILL",
        "lease_time_advanced": advance_lease,
        "coordinator_pid": proc.pid,
        "guardian_pid": guardian,
        "provider_pid": child,
        "coordinator_killed_at": crash_at,
        "guardian_and_child_confirmed_gone_at": stopped_at,
        "restart_at": resumed_at,
        "original_lease_expiry": until,
        "retry_claimed_at": attempts[2]["start"],
        "graph_state": graph_after["state"],
        "original_completed_attempt": original,
        "interrupted_attempt": interrupted,
        "final_attempts_per_node": [n["attempts"] for n in graph_after["nodes"]],
        "verification": graph_after["verification"],
        "attempts": [{**r, "result": json.loads(r["result"])} for r in attempts],
    }


def test_hard_coordinator_crash_recovers_without_repeating_completed_branch(tmp_path):
    receipt = hard_crash_trial(tmp_path, advance_lease=True)
    assert receipt["lease_time_advanced"]
    assert len(receipt["attempts"]) == 4
