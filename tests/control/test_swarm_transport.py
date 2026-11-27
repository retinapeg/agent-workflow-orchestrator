import contextlib
import hashlib
import io
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_arena.control import swarm_transport as wire
from agent_arena.process import ProcessRunner


@pytest.fixture(autouse=True)
def isolated_worker_slots(tmp_path, monkeypatch):
    monkeypatch.setenv("TMPDIR", str(tmp_path))


def arguments(**changes):
    return (
        dict(
            attempt_id="attempt-52",
            lease="generation-3",
            provider="offline",
            model=None,
            prompt='{"round":0}',
            timeout=10,
        )
        | changes
    )


def request(**changes):
    return dict(v=1, op="run", deadline=time.time() + 10, **arguments()) | changes


def test_local_real_process_and_capabilities(monkeypatch):
    monkeypatch.setenv("PATH", "/nonexistent")  # doctor must never run the owner's CLIs in tests
    beats = []
    result = wire.dispatch_local(
        **arguments(), runner=ProcessRunner(), on_heartbeat=lambda: beats.append(1)
    )
    assert result["status"] == "completed"
    assert json.loads(result["text"])["answer"] == "41"
    assert result["usage"]["total_tokens"] is None
    assert result["trace"]["events"] == ["fixture"]
    with pytest.raises(ValueError, match="trace"):
        wire._validated_result({**result, "trace": {**result["trace"], "raw_stdout": "private"}})
    assert beats
    report = wire.probe_worker()
    assert report["providers"]["offline"] == {
        "available": True,
        "authentication": "offline",
        "version": "scripted-v1",
        "error": None,
    }
    assert report["capacity"] == 3
    assert report["free_disk_bytes"] > 0
    assert report["providers"]["claude"]["available"] is False
    assert str(Path.home()) not in json.dumps(report)


@pytest.mark.parametrize("host", ["-oStrictHostKeyChecking=no", "air;touch /tmp/pwn", "user@air"])
def test_reject_unsafe_host_before_process_start(host):
    with pytest.raises(ValueError, match="host"):
        wire.dispatch_remote(host, **arguments(), runner=None)


def test_ssh_loopback_shim_never_receives_secrets_or_job_in_argv(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sensitive-test-value")
    monkeypatch.setenv("PATH", "/nonexistent")
    calls = []

    class Shim:
        def run(self, argv, **kw):
            calls.append(argv)
            assert "ANTHROPIC_API_KEY" not in kw["env"]
            assert "-oStrictHostKeyChecking=yes" in argv and "-oForwardAgent=no" in argv
            assert argv[-3:] == ["--", "research-air", "agent-arena swarm worker-stdio"]
            assert "generation-3" not in " ".join(argv)
            return ProcessRunner().run([sys.executable, "-P", "-m", wire.MODULE], **kw)

    result = wire.dispatch_remote("research-air", **arguments(), runner=Shim())
    assert result["status"] == "completed"
    assert len(calls) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"argv": ["sh"]},
        {"timeout": True},
        {"timeout": 601},
        {"lease": "../other"},
        {"provider": "new"},
        {"prompt": "Bearer sk-example123456789012345"},
        {"prompt": "x" * (wire.MAX_TEXT + 1)},
        {"deadline": float("inf")},
    ],
)
def test_invalid_job_never_enters_adapter(change, monkeypatch):
    monkeypatch.setattr(
        "agent_arena.providers.swarm_cli.run_task",
        lambda *a, **kw: pytest.fail("adapter should not start"),
    )
    sink = io.BytesIO()
    assert wire.worker_stdio(io.BytesIO((json.dumps(request(**change)) + "\n").encode()), sink) == 2
    assert sink.getvalue() == b""


def test_expired_job_after_sleep_is_reported_without_spending(monkeypatch):
    monkeypatch.setattr(
        "agent_arena.providers.swarm_cli.run_task",
        lambda *a, **kw: pytest.fail("adapter should not start"),
    )
    sink = io.BytesIO()
    job = request(deadline=time.time() - 5)
    assert wire.worker_stdio(io.BytesIO(wire._wire(job)), sink) == 0
    frame = json.loads(sink.getvalue())
    assert frame["binding"] == wire._binding(job)
    assert frame["result"]["error"] == "timeout"


@pytest.mark.parametrize("problem", ["old_lease", "other_input", "truncated", "twice", "bad_usage"])
def test_reject_stale_invalid_or_duplicate_result(monkeypatch, problem):
    def invoke(host, job, runner, timeout, observer):
        frame = dict(
            v=1, event="result", binding=wire._binding(job), result=wire._fail(None, "timeout")
        )
        if problem == "old_lease":
            frame["binding"]["lease"] = "old"
        elif problem == "other_input":
            frame["binding"]["input_sha256"] = "0" * 64
        elif problem == "bad_usage":
            frame["result"]["usage"]["total_tokens"] = True
        chunk = wire._wire(frame)
        observer("stdout", chunk if problem != "truncated" else chunk[:-1])
        if problem == "twice":
            observer("stdout", chunk)
        return SimpleNamespace(timed_out=False, exit_code=0, stdout_truncated=False)

    monkeypatch.setattr(wire, "_invoke", invoke)
    assert wire.dispatch_local(**arguments(), runner=None)["error"] == "protocol_error"


def test_worker_enforces_machine_capacity_and_excludes_free_slot_metadata(tmp_path, monkeypatch):
    monkeypatch.setattr(wire, "_slot_dir", lambda: tmp_path)
    with contextlib.ExitStack() as slots:
        for i in range(3):
            assert slots.enter_context(wire._slot(request(attempt_id=str(i))))
        assert not slots.enter_context(wire._slot(request()))
        assert [item["attempt_id"] for item in wire._active()] == ["0", "1", "2"]
    assert not wire._active()


# The slow provider below is test-owned. Its real OS group and the guardian use
# the production lifecycle path without an inference call or external machine.
SLOW_WORKER = """
import sys, time
from pathlib import Path
from agent_arena.control.swarm_transport import _fail, worker_stdio
from agent_arena.providers import swarm_cli
def slow(provider, model, prompt, *, runner, workspace, timeout_seconds):
    runner.run([sys.executable, '-c', 'import time; time.sleep(60)'],
        cwd=workspace, timeout_seconds=60, max_output_bytes=1024,
        on_start=lambda pid: Path(sys.argv[1]).write_text(str(pid)))
    return _fail(model, "cancelled")
swarm_cli.run_task = slow
raise SystemExit(worker_stdio())
"""


@pytest.mark.parametrize("interruption", ["channel_closed", "termination_signal"])
def test_disconnected_guardian_terminates_owned_provider(tmp_path, interruption):
    pid_file = tmp_path / "child"
    with subprocess.Popen(
        [sys.executable, "-c", SLOW_WORKER, str(pid_file)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    ) as guardian:
        child = None
        try:
            guardian.stdin.write(wire._wire(request()))
            guardian.stdin.close()
            guardian.stdin = None
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline and not pid_file.exists():
                time.sleep(0.01)
            child = int(pid_file.read_text())
            if interruption == "channel_closed":
                guardian.stdout.close()
            else:
                guardian.send_signal(signal.SIGTERM)
            status = guardian.wait(timeout=6)
            if interruption == "termination_signal":
                assert status == 0
                last = json.loads(guardian.stdout.read().splitlines()[-1])
                assert last["result"]["error"] == "cancelled"
            else:
                assert status != 0
            with pytest.raises(ProcessLookupError):
                os.kill(child, 0)
            child = None  # confirmed gone; never signal a recycled PID
        finally:
            if guardian.poll() is None:
                guardian.kill()
            if child is not None:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(child, signal.SIGKILL)


def test_launch_admission_flags_stay_on_their_own_machine(monkeypatch):
    monkeypatch.setenv("ARENA_CODEX_OVERAGE_DISABLED", "1")
    monkeypatch.setenv("ARENA_CLAUDE_OVERAGE_DISABLED", "unknown")
    monkeypatch.setenv("ARENA_SWARM_TRACE_DIR", "/worker/private-location")

    class Capture:
        def run(self, argv, **kwargs):
            return kwargs["env"]

    local = wire._invoke(None, {"v": 1, "op": "probe"}, Capture(), 5)
    remote = wire._invoke("air", {"v": 1, "op": "probe"}, Capture(), 5)
    assert local["ARENA_CODEX_OVERAGE_DISABLED"] == "1"
    assert "ARENA_CLAUDE_OVERAGE_DISABLED" not in local
    assert local["ARENA_SWARM_TRACE_DIR"] == "/worker/private-location"
    assert not any(k.startswith("ARENA_") for k in remote)


def test_optional_accounting_fields_are_bounded_and_preserved():
    value = wire._fail(None, "unavailable")
    assert "cached_input_tokens" not in wire._validated_result(value)["usage"]
    value["usage"].update(cached_input_tokens=63, cache_write_tokens=None, reasoning_tokens=42)
    assert wire._validated_result(value)["usage"] == value["usage"]
    value["usage"]["reasoning_tokens"] = -1
    with pytest.raises(ValueError, match="token count"):
        wire._validated_result(value)


def test_native_trace_stays_in_private_local_attempt_directory(tmp_path, monkeypatch):
    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("ARENA_SWARM_TRACE_DIR", str(root))
    result = wire.dispatch_local(**arguments(), runner=ProcessRunner())
    assert result["status"] == "completed" and result["trace"]["local_retention"] == "exact"
    assert str(root) not in json.dumps(result)
    attempt = root / arguments()["attempt_id"]
    manifest = json.loads((attempt / "manifest.json").read_bytes())
    assert manifest["status"] == "exact"
    for stream in ("stdout", "stderr"):
        path = attempt / stream
        assert path.stat().st_mode & 0o777 == 0o600
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        assert manifest["streams"][stream]["stored_sha256"] == digest


def test_invalid_trace_destination_fails_before_dispatch(monkeypatch):
    monkeypatch.setenv("ARENA_SWARM_TRACE_DIR", "relative-path")
    result = wire.dispatch_local(**arguments(), runner=ProcessRunner())
    assert result["error"] == "trace_unavailable"
