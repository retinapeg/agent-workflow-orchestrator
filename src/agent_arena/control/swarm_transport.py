"""One bounded, tool-free task per local process or host-verified SSH connection."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import math
import os
import re
import select
import shutil
import signal
import stat
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, BinaryIO, cast

from agent_arena.process import ProcessRunner, ProcessTerminationError, sanitized_environment
from agent_arena.providers.swarm_cli import PROVIDERS, TRACE_EVENTS

from .redaction import redact as _redact

redact = cast(Callable[[str], str], _redact)

CAPACITY = 3
MAX_TIMEOUT = 600
MAX_FRAME = 256 * 1024
MAX_TEXT = 48 * 1024
HEARTBEAT = 2
MODULE = "agent_arena.control.swarm_transport"
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,252}")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,95}")
_USAGE = ("input_tokens", "output_tokens", "total_tokens")
_EXTRA_USAGE = ("cached_input_tokens", "cache_write_tokens", "reasoning_tokens")
_COST = ("cash_cost_usd", "api_equivalent_cost_usd", "cli_reported_cost_usd")


def _wire(obj: object) -> bytes:
    data = json.dumps(obj, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
    if len(data) + 1 > MAX_FRAME:
        raise ValueError("worker frame too large")
    return data + b"\n"


def _parse(data: bytes) -> dict[str, Any]:
    if not data or len(data) > MAX_FRAME:
        raise ValueError("invalid worker frame size")

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate worker field")
        return result

    obj = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
    if not isinstance(obj, dict):
        raise ValueError("invalid worker frame")
    return obj


def _fail(model: str | None, error: str, seconds: float = 0.0) -> dict[str, Any]:
    return dict(
        status="failed",
        requested_model=model,
        model=None,
        version=None,
        text="",
        usage=dict.fromkeys(_USAGE),
        error=error,
        duration_seconds=seconds,
        **dict.fromkeys(_COST),
    )


def _job(request: dict[str, Any]) -> dict[str, Any]:
    keys = {"v", "op", "attempt_id", "lease", "provider", "model", "prompt", "timeout", "deadline"}
    if set(request) != keys or type(request["v"]) is not int or request["v"] != 1:
        raise ValueError("invalid job envelope")
    if request["op"] != "run" or request["provider"] not in PROVIDERS:
        raise ValueError("unsupported operation or provider")
    for key in ("attempt_id", "lease"):
        if not isinstance(request[key], str) or not _ID.fullmatch(request[key]):
            raise ValueError("invalid job identity")
    model = request["model"]
    if model is not None and (not isinstance(model, str) or not _MODEL.fullmatch(model)):
        raise ValueError("invalid model identifier")
    prompt = request["prompt"]
    if not isinstance(prompt, str) or not 0 < len(prompt.encode()) <= MAX_TEXT:
        raise ValueError("invalid prompt size")
    if redact(prompt) != prompt:
        raise ValueError("prompt contains a credential-like value")
    if type(request["timeout"]) is not int or not 1 <= request["timeout"] <= MAX_TIMEOUT:
        raise ValueError("invalid timeout")
    deadline = request["deadline"]
    if type(deadline) not in (int, float) or not 0 < deadline < 2**40:
        raise ValueError("invalid deadline")
    return request


def _binding(job: dict[str, Any]) -> dict[str, Any]:
    encoded = json.dumps(job, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    return {
        "attempt_id": job["attempt_id"],
        "lease": job["lease"],
        "input_sha256": hashlib.sha256(encoded).hexdigest(),
    }


def _validate_trace(trace: Any) -> dict[str, Any]:
    # Only counts, bounded event labels and digests may leave the worker.
    keys = {
        "filtered",
        "events",
        "stdout_bytes",
        "stderr_bytes",
        "stdout_truncated",
        "stderr_truncated",
        "stdout_capture_sha256",
        "stderr_capture_sha256",
    }
    if (
        not isinstance(trace, dict)
        or set(trace) - {"local_retention"} != keys
        or trace["filtered"] is not True
    ):
        raise ValueError("invalid filtered trace")
    if "local_retention" in trace and trace["local_retention"] not in (
        "exact",
        "redacted",
        "partial",
        "failed",
    ):
        raise ValueError("invalid local retention status")
    for prefix in ("stdout", "stderr"):
        count, digest = trace[prefix + "_bytes"], trace[prefix + "_capture_sha256"]
        if type(count) is not int or not 0 <= count < 2**63:
            raise ValueError("invalid trace byte count")
        if type(trace[prefix + "_truncated"]) is not bool:
            raise ValueError("invalid trace truncation flag")
        if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
            raise ValueError("invalid trace digest")
    events = trace["events"]
    if (
        not isinstance(events, list)
        or len(events) > 64
        or any(not isinstance(event, str) or event not in TRACE_EVENTS for event in events)
    ):
        raise ValueError("invalid trace event")
    return trace


def _validated_result(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or value.get("status") not in ("completed", "failed"):
        raise ValueError("invalid worker status")
    text = value.get("text")
    if not isinstance(text, str) or len(text.encode()) > MAX_TEXT:
        raise ValueError("invalid worker text")
    error = value.get("error")
    if (error is None) != (value["status"] == "completed") or (
        error is not None
        and (not isinstance(error, str) or not re.fullmatch("[a-z_]{1,64}", error))
    ):
        raise ValueError("invalid worker failure category")
    seconds = value.get("duration_seconds", -1)
    if type(seconds) not in (int, float) or not 0 <= seconds < 2**40:
        raise ValueError("invalid worker duration")
    usage = value.get("usage")
    if not isinstance(usage, dict) or not set(_USAGE).issubset(usage):
        raise ValueError("missing worker usage")
    out = dict(
        status=value["status"], text=redact(text), usage={}, error=error, duration_seconds=seconds
    )
    for key in (*_USAGE, *_EXTRA_USAGE):
        if key not in usage:
            continue
        count = usage[key]
        if count is not None and (type(count) is not int or not 0 <= count < 2**63):
            raise ValueError("invalid token count")
        out["usage"][key] = count
    for key in ("model", "requested_model", "version"):
        label = value.get(key)
        if label is not None and (
            not isinstance(label, str) or len(label) > 160 or not label.isprintable()
        ):
            raise ValueError("invalid provider label")
        out[key] = redact(label) if label else None
    if "trace" in value:
        out["trace"] = _validate_trace(value["trace"])
    for key in _COST:
        amount = value.get(key)
        if amount is not None and (type(amount) not in (int, float) or not 0 <= amount < 1e9):
            raise ValueError("invalid cost")
        out[key] = amount
    return out


def _ssh(host: str) -> list[str]:
    if not isinstance(host, str) or not _HOST.fullmatch(host):
        raise ValueError("provide a private SSH host name or configured alias")
    return [
        "/usr/bin/ssh",
        "-T",
        "-oBatchMode=yes",
        "-oStrictHostKeyChecking=yes",
        "-oUpdateHostKeys=no",
        "-oForwardAgent=no",
        "-oForwardX11=no",
        "-oClearAllForwardings=yes",
        "-oPermitLocalCommand=no",
        "-oControlPath=none",
        "-oConnectTimeout=8",
        "-oServerAliveInterval=5",
        "-oServerAliveCountMax=2",
        "--",
        host,
        "agent-arena swarm worker-stdio",
    ]


def _invoke(
    host: str | None,
    request: dict[str, Any],
    runner: ProcessRunner,
    timeout: int,
    observer: Callable[[str, bytes], None] | None = None,
) -> Any:
    env = sanitized_environment(("PATH", "HOME", "USER", "TMPDIR", "LANG"))
    if host is None:
        argv = [sys.executable, "-P", "-m", MODULE]
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
        if "ARENA_SWARM_TRACE_DIR" in os.environ:
            env["ARENA_SWARM_TRACE_DIR"] = os.environ["ARENA_SWARM_TRACE_DIR"]
        for provider in ("CODEX", "CLAUDE"):
            flag = f"ARENA_{provider}_OVERAGE_DISABLED"
            if os.environ.get(flag) == "1":
                env[flag] = "1"
    else:
        argv = _ssh(host)
        # ssh can consult the local agent. Agent forwarding is disabled.
        if os.environ.get("SSH_AUTH_SOCK"):
            env["SSH_AUTH_SOCK"] = os.environ["SSH_AUTH_SOCK"]
    return runner.run(
        argv,
        cwd=Path(tempfile.gettempdir()),
        env=env,
        stdin_text=_wire(request).decode(),
        timeout_seconds=timeout,
        max_output_bytes=MAX_FRAME + 256 * 1024,
        on_output=observer,
    )


def _dispatch(
    host: str | None,
    *,
    attempt_id: str,
    lease: str,
    provider: str,
    model: str | None,
    prompt: str,
    timeout: int,
    runner: ProcessRunner,
    on_heartbeat: Callable[[], None] | None = None,
) -> dict[str, Any]:
    started = time.monotonic()
    job = _job(
        dict(
            v=1,
            op="run",
            attempt_id=attempt_id,
            lease=lease,
            provider=provider,
            model=model,
            prompt=prompt,
            timeout=timeout,
            deadline=time.time() + timeout,
        )
    )
    binding = _binding(job)
    pending = bytearray()
    result = None
    malformed = False

    def observe(channel: str, chunk: bytes) -> None:
        nonlocal result, malformed
        if channel != "stdout" or malformed:
            return
        pending.extend(chunk)
        try:
            while (end := pending.find(b"\n")) >= 0:
                frame = _parse(bytes(pending[:end]))
                del pending[: end + 1]
                if frame.get("v") != 1 or frame.get("binding") != binding or result is not None:
                    raise ValueError("mismatched or duplicate worker response")
                if frame.get("event") == "heartbeat" and set(frame) == {"v", "event", "binding"}:
                    if on_heartbeat is not None:
                        on_heartbeat()
                elif frame.get("event") == "result" and set(frame) == {
                    "v",
                    "event",
                    "binding",
                    "result",
                }:
                    result = _validated_result(frame["result"])
                else:
                    raise ValueError("invalid worker event")
            if len(pending) > MAX_FRAME:
                raise ValueError("worker frame too large")
        except (ValueError, TypeError, RecursionError):
            malformed = True

    try:
        proc = _invoke(host, job, runner, timeout + 35, observe)
    except InterruptedError:
        if not malformed and not pending and result is not None:
            return {**result, "worker_confirmed": True}
        if runner.termination_evidence():
            raise ProcessTerminationError(
                "worker stopped without a bound cleanup receipt"
            ) from None
        # Cancellation before spawn has no process group to reconcile.
        return _fail(model, "cancelled", time.monotonic() - started)
    except OSError:
        return _fail(model, "transport_unavailable", time.monotonic() - started)
    if proc.timed_out:
        return _fail(model, "timeout", time.monotonic() - started)
    if proc.exit_code:
        return _fail(model, "transport_unavailable", time.monotonic() - started)
    if malformed or pending or result is None or proc.stdout_truncated:
        return _fail(model, "protocol_error", time.monotonic() - started)
    return {**result, "worker_confirmed": True}


def dispatch_remote(host: str, **job: Any) -> dict[str, Any]:
    """Dispatch an already leased attempt to the registered private SSH host."""
    return _dispatch(host, **job)


def dispatch_local(**job: Any) -> dict[str, Any]:
    """Execute the identical protocol with a local guardian."""
    return _dispatch(None, **job)


def _slot_dir() -> Path:
    root = Path(tempfile.gettempdir()) / f"agent-arena-swarm-{os.getuid()}"
    root.mkdir(mode=0o700, exist_ok=True)
    meta = root.lstat()
    if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
        raise ValueError("worker slot directory ownership is invalid")
    return root


@contextlib.contextmanager
def _slot(job: dict[str, Any]) -> Iterator[bool]:
    for index in range(CAPACITY):
        path = _slot_dir() / f"slot-{index}"
        with path.open("a+b") as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            stream.seek(0)
            stream.truncate()
            stream.write(_wire({k: job[k] for k in ("attempt_id", "provider")}))
            stream.flush()
            yield True
            return
    yield False


def _active() -> list[dict[str, Any]]:
    active = []
    for path in sorted(_slot_dir().glob("slot-*")):
        with path.open("rb") as stream:
            try:
                fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                try:
                    meta = _parse(stream.readline(1024))
                    active.append({k: meta[k] for k in ("attempt_id", "provider")})
                except (KeyError, ValueError):
                    active.append({"attempt_id": None, "provider": None})
    return active


def local_capabilities(names: tuple[str, ...] = PROVIDERS) -> dict[str, Any]:
    from agent_arena.providers.swarm_cli import probe

    providers = {}
    for provider in names:
        row = probe(provider)
        providers[provider] = {
            k: row[k] for k in ("available", "authentication", "version", "error")
        }
    try:
        import psutil  # type: ignore[import-untyped]

        available = psutil.virtual_memory().available
    except (ImportError, OSError, RuntimeError):
        available = None
    return dict(
        capacity=CAPACITY,
        logical_cpus=os.cpu_count(),
        available_memory_bytes=available,
        free_disk_bytes=shutil.disk_usage(tempfile.gettempdir()).free,
        active_tasks=_active(),
        providers=providers,
    )


def probe_worker(host: str | None = None, *, runner: ProcessRunner | None = None) -> dict[str, Any]:
    """Probe the fixed worker entrypoint. Only public capability fields cross the wire."""
    proc = _invoke(host, {"v": 1, "op": "probe"}, runner or ProcessRunner(), 60)
    if not proc.ok or proc.stdout_truncated:
        raise ValueError("worker probe failed: check private SSH, host key and remote command PATH")
    frame = _parse(proc.stdout.encode())
    if set(frame) != {"v", "event", "report"} or frame["v"] != 1 or frame["event"] != "report":
        raise ValueError("invalid worker capability report")
    report = frame["report"]
    keys = {
        "capacity",
        "logical_cpus",
        "available_memory_bytes",
        "free_disk_bytes",
        "active_tasks",
        "providers",
    }
    if not isinstance(report, dict) or set(report) != keys:
        raise ValueError("unexpected worker capability fields")
    if type(report["capacity"]) is not int or not 1 <= report["capacity"] <= CAPACITY:
        raise ValueError("invalid worker capacity")
    for key in ("logical_cpus", "available_memory_bytes", "free_disk_bytes"):
        number = report[key]
        if number is not None and (type(number) is not int or not 0 <= number < 2**63):
            raise ValueError("invalid worker resources")
    active = report["active_tasks"]
    if not isinstance(active, list) or len(active) > CAPACITY:
        raise ValueError("invalid worker task report")
    for task in active:
        if (
            not isinstance(task, dict)
            or set(task) != {"attempt_id", "provider"}
            or task["provider"] not in (*PROVIDERS, None)
            or (
                task["attempt_id"] is not None
                and (
                    not isinstance(task["attempt_id"], str) or not _ID.fullmatch(task["attempt_id"])
                )
            )
        ):
            raise ValueError("invalid worker task identity")
    if not isinstance(report["providers"], dict) or set(report["providers"]) != set(PROVIDERS):
        raise ValueError("invalid worker providers")
    for row in report["providers"].values():
        if not isinstance(row, dict) or set(row) != {
            "available",
            "authentication",
            "version",
            "error",
        }:
            raise ValueError("invalid provider report")
        if type(row["available"]) is not bool or row["authentication"] not in (
            "offline",
            "subscription",
            "unavailable",
            "unverified",
        ):
            raise ValueError("invalid provider availability")
        if row["error"] not in (
            None,
            "unavailable",
            "subscription_unverified",
            "subscription_unsupported",
            "overage_unverified",
        ):
            raise ValueError("invalid provider readiness reason")
        label = row["version"]
        if label is not None and (
            not isinstance(label, str)
            or len(label) > 160
            or not label.isprintable()
            or redact(label) != label
        ):
            raise ValueError("invalid version")
    return report


def _read_request(source: BinaryIO) -> dict[str, Any]:
    # Bound an idle or partially written SSH request before any provider starts.
    if source is sys.stdin.buffer:
        data = bytearray()
        end = time.monotonic() + 10
        while len(data) <= MAX_FRAME and not data.endswith(b"\n"):
            remaining = end - time.monotonic()
            if remaining <= 0 or not select.select([source], [], [], remaining)[0]:
                raise ValueError("worker request timed out")
            chunk = os.read(source.fileno(), min(16_384, MAX_FRAME + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
        raw = bytes(data)
    else:
        raw = source.readline(MAX_FRAME + 1)
    if not raw.endswith(b"\n"):
        raise ValueError("unterminated request")
    return _parse(raw)


def worker_stdio(source: BinaryIO | None = None, sink: BinaryIO | None = None) -> int:
    """The fixed worker entrypoint. It never opens the coordinator database."""
    from agent_arena.providers.swarm_cli import run_task

    source = source if source is not None else sys.stdin.buffer
    sink = sink if sink is not None else sys.stdout.buffer

    def emit(frame: dict[str, Any]) -> None:
        sink.write(_wire({"v": 1, **frame}))
        sink.flush()

    try:
        request = _read_request(source)
        if request == {"v": 1, "op": "probe"} and type(request["v"]) is int:
            emit(dict(event="report", report=local_capabilities()))
            return 0
        job = _job(request)
        binding = _binding(job)
        runner = ProcessRunner(termination_grace_seconds=2)
        stopped = threading.Event()
        wake = threading.Event()
        lost = threading.Event()
        expired = threading.Event()
        ttl = min(job["timeout"], job["deadline"] - time.time())
        end = time.monotonic() + ttl

        def heartbeat() -> None:
            emit(dict(event="heartbeat", binding=binding))

        def watch() -> None:
            while not stopped.is_set():
                wake.wait(max(0, min(HEARTBEAT, end - time.monotonic())))
                if stopped.is_set():
                    return
                if lost.is_set():
                    runner.cancel_all()
                    return
                if time.monotonic() >= end or time.time() >= job["deadline"]:
                    expired.set()
                else:
                    try:
                        heartbeat()
                        continue
                    except OSError:
                        lost.set()
                runner.cancel_all()
                return

        def terminate(signum: int, *_: object) -> None:
            # The monitor waits for process registration before terminating the
            # group, including a signal arriving in the middle of child spawn.
            lost.set()
            wake.set()

        with contextlib.ExitStack() as cleanup:
            if threading.current_thread() is threading.main_thread():
                for sig in (signal.SIGHUP, signal.SIGTERM):
                    previous = signal.signal(sig, terminate)
                    cleanup.callback(signal.signal, sig, previous)
            cleanup.callback(runner.cancel_all)
            trace_root = os.environ.get("ARENA_SWARM_TRACE_DIR")
            if ttl <= 0:
                result = _fail(job["model"], "timeout")
            elif trace_root is not None and not Path(trace_root).is_absolute():
                result = _fail(job["model"], "trace_unavailable")
            else:
                heartbeat()
                monitor = threading.Thread(target=watch, daemon=True)
                with _slot(job) as acquired:
                    if not acquired:
                        result = _fail(job["model"], "capacity")
                    else:
                        monitor.start()
                        try:
                            with tempfile.TemporaryDirectory(prefix="swarm-job-") as workspace:
                                trace_options = {}
                                if trace_root is not None:
                                    trace_options["trace_dir"] = (
                                        Path(trace_root) / job["attempt_id"]
                                    )
                                result = run_task(
                                    job["provider"],
                                    job["model"],
                                    job["prompt"],
                                    runner=runner,
                                    workspace=Path(workspace),
                                    timeout_seconds=max(1, math.ceil(ttl)),
                                    **trace_options,
                                )
                        except InterruptedError:
                            result = _fail(job["model"], "cancelled")
                        finally:
                            stopped.set()
                            wake.set()
                            monitor.join()
                if lost.is_set():
                    # Send a bound cancellation receipt only after the owned CLI
                    # groups have stopped. A broken SSH channel cannot carry it.
                    runner.cancel_all()
                    result.update(status="failed", text="", error="cancelled")
                elif expired.is_set() or time.time() >= job["deadline"]:
                    result.update(status="failed", text="", error="timeout")
                elif (
                    isinstance(result.get("text"), str) and len(result["text"].encode()) > MAX_TEXT
                ):
                    result.update(status="failed", text="", error="output_limit")
            emit(dict(event="result", binding=binding, result=_validated_result(result)))
        return 0
    except (ValueError, TypeError, RecursionError, KeyError, OSError):
        return 2


if __name__ == "__main__":
    raise SystemExit(worker_stdio())
