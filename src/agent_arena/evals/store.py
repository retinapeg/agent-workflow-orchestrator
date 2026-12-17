"""Local evaluation batches. One worker owns the budget, even while waiting for idle."""

from __future__ import annotations

import fcntl
import hmac
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .. import runs
from ..errors import ArenaError
from ..events import being_written
from ..pricing import ENV_VAR
from . import live, plans, report
from .isolation import SYSTEM_PATH

OPEN = ("starting", "waiting", "running")
LEASE = "_evals/worker.lock"
RECORD = "batch.json"
INVALID_RECORD = (ValueError, KeyError, IndexError, TypeError, OSError, ArenaError, ArithmeticError)


def _path(root: Path, mode: str, key: str) -> Path:
    if mode not in plans.MODES or not re.fullmatch("[0-9a-f]{20}", key):
        raise ArenaError("Invalid evaluation identifier.")
    return root / "_evals" / mode / key


def save(folder: Path, data: dict[str, Any]) -> None:
    path = folder / (RECORD + ".tmp")
    with path.open("w", encoding="utf-8") as handle:
        os.fchmod(handle.fileno(), 0o600)
        json.dump(data, handle, separators=(",", ":"), allow_nan=False)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(path, folder / RECORD)


def _read(folder: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((folder / RECORD).read_text())
    if (
        data["plan"]["id"] != folder.name
        or data["plan"]["mode"] != folder.parent.name
        or plans.digest(data["plan"]) != data.get("plan_hash")
    ):
        raise ArenaError("Evaluation record does not match its location.")
    return data


def _active(root: Path, key: str) -> bool:
    lease = root / LEASE
    return being_written(lease) and lease.read_text().strip() == key


def _history(root: Path, mode: str) -> list[Path]:
    if mode not in plans.MODES:
        raise ArenaError("Choose offline or live evaluations.")
    files = (root / "_evals" / mode).glob("*/" + RECORD)
    return [p.parent for p in sorted(files, key=lambda p: p.stat().st_mtime_ns, reverse=True)]


def snapshot(root: Path, mode: str = "offline", selected: str = "") -> dict[str, Any]:
    history: list[dict[str, Any]] = []
    current = None
    if selected:
        _path(root, mode, selected)
    invalid = 0
    for folder in _history(root, mode):
        if len(history) >= 30 and (not selected or current):
            break
        try:
            data = _read(folder)
            if data["state"] in OPEN:
                if not _active(root, folder.name):
                    data["state"] = "interrupted"
                    data["reason"] = (
                        "Worker lost. Any pending charge remains unknown. No auto-retry."
                    )
                    for row in data["trials"]:
                        if row["status"] == "running":
                            row["status"] = "interrupted"
                elif runs.stop_requested(folder):
                    data["stopping"] = True
            stats = report.summary(data)
        except INVALID_RECORD:
            invalid += 1
            continue
        history.append(stats)
        if folder.name == selected or (not selected and not current):
            current = {**data, "stats": stats}
    if selected and not current:
        raise ArenaError("Evaluation not found.")
    return {
        "mode": mode,
        "history": history,
        "batch": current,
        "invalid": invalid,
        "busy": being_written(root / LEASE),
        "defaults": plans.DEFAULTS,
        "gemini": {"available": False, "reason": "Future adapter"},
    }


def stop(root: Path, mode: str, key: str) -> None:
    folder = _path(root, mode, key)
    if not _active(root, key) or _read(folder)["state"] not in OPEN:
        raise ArenaError("Evaluation is no longer active.")
    runs.request_stop(folder)


def _progress(root: Path, mode: str) -> tuple[int, dict[str, Any] | None]:
    """Keep the seed of a panel blocked before spending. A pending debit counts."""
    index = 0
    unstarted: dict[int, dict[str, Any]] = {}
    for folder in _history(root, mode):
        try:
            data = _read(folder)
            plan = data["plan"]
            start = int(plan["rotation"])
            if (
                data.get("state") in (*OPEN, "environment", "interrupted")
                and isinstance(data.get("trials"), list)
                and all(
                    isinstance(row, dict)
                    and row.get("status") in ("environment", "running", "interrupted")
                    and row.get("dispatches") == []
                    for row in data["trials"]
                )
            ):
                if mode == "live":
                    unstarted.setdefault(start, plan)
            else:
                index = max(index, start + int(plan["rounds"]))
        except INVALID_RECORD:
            # Preserve the unreadable record. It cannot provide approval evidence.
            continue
    return index, unstarted.get(index)


def _rotation(root: Path, mode: str) -> int:
    return _progress(root, mode)[0]


def _proof(root: Path, plan: dict[str, Any]) -> None:
    for folder in _history(root, "offline"):
        try:
            proof = _read(folder)
            if proof["state"] != "completed" or proof["plan"]["harness"] != plan["harness"]:
                continue
            stats = report.summary(proof)
            if (
                stats["n"] * 3 == stats["planned"] == len(proof["trials"]) > 0
                and not stats["usage"]["unpriced"]
                and stats["usage"]["input"] is not None
                and stats["usage"]["output"] is not None
            ):
                return
        except INVALID_RECORD:
            continue
    raise ArenaError("Complete an offline comparison on this revision before a live trial.")


def preview_live(root: Path, options: dict[str, Any]) -> dict[str, Any]:
    plan = plans.prepare(options, "live", *_progress(root, "live"))
    _proof(root, plan)
    pending = root / "_evals" / "proposals"
    pending.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (pending / plan["id"]).open("x") as handle:
        os.fchmod(handle.fileno(), 0o600)
        json.dump(plan, handle)
    return {
        "plan": plan,
        "approval": plans.digest(plan),
        "warning": "Live billing as selected for each client. Single use within 15 minutes. "
        "USD is an API-equivalent stop threshold. A running CLI can exceed it.",
    }


def approve_live(root: Path, key: str, approval: str) -> str:
    _path(root, "live", key)
    path = root / "_evals" / "proposals" / key
    plan = json.loads(path.read_text())
    if (
        plan["id"] != key
        or plan["mode"] != "live"
        or not re.fullmatch("[0-9a-f]{64}", approval)
        or not hmac.compare_digest(approval, plans.digest(plan))
        or not 0 <= time.time() - plan["created"] < 900
        or time.time() >= plan["expires"]
    ):
        raise ArenaError("The explicit live approval is missing, stale or does not match.")
    live.validate_billing(plan.get("billing"))
    _proof(root, plan)
    plans.verify(plan)
    return _launch(root, plan, approval)


def start_offline(root: Path, options: dict[str, Any]) -> str:
    return _launch(root, plans.prepare(options, "offline", *_progress(root, "offline")), "")


def _launch(root: Path, plan: dict[str, Any], approval: str) -> str:
    root = root.resolve()
    mode = plan["mode"]
    key = str(plan["id"])
    folder = _path(root, mode, key)
    folder.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with (root / LEASE).open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ArenaError("Another evaluation is already active.") from exc
        rotation, previous = _progress(root, mode)
        if (
            folder.exists()
            or plan["rotation"] != rotation
            or plan.get("previous_plan") != (plans.digest(previous) if previous else None)
        ):
            raise ArenaError("Plan already consumed or rotation changed.")
        if mode == "live" and not hmac.compare_digest(approval, plans.digest(plan)):
            raise ArenaError("Explicit live approval required.")
        keys = live.selected_keys(plan["billing"]) if mode == "live" else {}
        folder.mkdir(mode=0o700)
        lock.truncate(0)
        lock.write(key)
        lock.flush()
        data = {
            "plan": plan,
            "plan_hash": plans.digest(plan),
            "state": "starting",
            "reason": "",
            "trials": [],
            "interventions": 0,
        }
        save(folder, data)
        # Start with no provider keys, CLI state overrides, PYTHONPATH, Git hooks or user
        # config. Only the child worker can read the selected keys from stdin.
        env = {
            "HOME": str(Path.home()),
            "PATH": SYSTEM_PATH,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_ALLOW_PROTOCOL": "file",
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "LANG": "en_US.UTF-8",
            "EVAL_PLAN": plans.digest(plan),
        }
        if "TMPDIR" in os.environ:
            env["TMPDIR"] = os.environ["TMPDIR"]
        if mode == "live":
            env["PATH"] = os.environ["PATH"]
            env["EVAL_LIVE_APPROVAL"] = approval
            if os.environ.get(ENV_VAR):
                env[ENV_VAR] = str(Path(os.environ[ENV_VAR]).expanduser().resolve())
        # The inherited descriptor keeps the exclusive lock without a launch race.
        try:
            with live.pipe(json.dumps(keys).encode() if keys else b"") as source:
                subprocess.Popen(
                    [
                        sys.executable,
                        "-I",
                        "-m",
                        "agent_arena.evals.worker",
                        str(folder),
                        str(lock.fileno()),
                    ],
                    cwd=folder,
                    env=env,
                    stdin=source,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                    pass_fds=(lock.fileno(),),
                )
        except OSError:
            data.update(state="environment", reason="Worker launch failed.", ended=time.time())
            save(folder, data)
            raise
    return key
