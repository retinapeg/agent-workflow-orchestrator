"""The page's queue: runs lined up to start one after another.

``team queue FILE.toml`` runs a fixed list of builds from a file. This is the same idea for the
page, where the list changes while it runs: each item is exactly what **New run** would have
started (an ask, a swarm or a build), kept in ``_queue.json`` under the run root.

One worker process (``team worker``) takes the first waiting item, runs it as its ordinary
command, waits for it to end and takes the next. The worker is a process of its own, so the
queue carries on when the page or the application is closed. There is never more than one: a
worker holds a lock on ``_queue.worker`` for as long as it lives, which is also how the page
knows whether one is running.

Stopping a queued run from the page holds the queue (``team queue`` stops on a stopped job
too), so pressing Stop never just starts the next item. A run that fails does not hold it:
one bad job must not end the night. On macOS the worker runs under ``caffeinate -i``, so the
Mac does not fall asleep part way through.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import secrets
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import detached, flow, launch
from .errors import ArenaError
from .events import RUN, being_written, read_events
from .history import History
from .runs import DEFAULT_RUN_ROOT, EVENTS_FILE, stopped_by_signal, write_whole

STORE = "_queue.json"
EDIT_LOCK = "_queue.lock"  # held briefly around each read-change-write of the store
WORKER_LOCK = "_queue.worker"  # held by the worker for as long as it lives
WORKER_LOG = "queue-worker.log"  # in the inbox, beside the launch logs
WAITING, RUNNING = "waiting", "running"
ENDED = ("done", "unverified", "failed", "stopped", "interrupted")
TITLE_CHARS = 140
CUT_SHORT = "the queue's worker stopped before this run ended"
PATIENCE_SECONDS = 3.0  # how long a new worker waits for one that is just leaving
POLL_SECONDS = 2.0  # how often a worker looks again while a run from before is still going


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _load(root: Path) -> dict[str, Any]:
    try:
        data = json.loads((root / STORE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"held": False, "items": []}
    except ValueError as exc:
        raise ArenaError("Cannot read the queue. Its hold and jobs are unchanged.") from exc
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("held"), bool)
        or not isinstance(data.get("items"), list)
        or any(not isinstance(item, dict) or not item.get("id") for item in data["items"])
    ):
        raise ArenaError("Invalid queue. Its hold and jobs are unchanged.")
    return data


@contextlib.contextmanager
def _editing(root: Path) -> Iterator[dict[str, Any]]:
    """The queue, locked against every other writer; saved on the way out if it changed."""
    root.mkdir(parents=True, exist_ok=True)
    if any((root / name).is_symlink() for name in (EDIT_LOCK, STORE, STORE + ".tmp")):
        raise ArenaError("cannot use a linked queue file")
    with (root / EDIT_LOCK).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = _load(root)
        before = json.dumps(data, sort_keys=True)
        yield data
        if json.dumps(data, sort_keys=True) != before:
            write_whole(root / STORE, json.dumps(data, indent=2) + "\n")


def _find(data: dict[str, Any], item_id: str) -> dict[str, Any]:
    items: list[dict[str, Any]] = data["items"]
    for item in items:
        if item["id"] == item_id:
            return item
    raise ArenaError("that queue item is no longer there")


def _original_run(history: History, item: dict[str, Any]) -> dict[str, Any] | None:
    """A queued command starts a new run. A later start or resume may reuse its PID."""
    if item.get("run"):
        return history.get(item["run"])
    if not isinstance(item.get("pid"), int):
        return None
    for run in sorted(history.runs(), key=lambda r: (r["started"] or "", r["name"])):
        started = run["started"]
        if not started or started < (item.get("started") or "") or run["mode"] != item["mode"]:
            continue
        if item.get("finished") and started > item["finished"]:
            break
        folder = history.root / run["name"]
        if folder.is_symlink() or (folder / EVENTS_FILE).is_symlink():
            continue
        start = next(read_events(folder / EVENTS_FILE), {})
        if (
            start.get("agent") == RUN
            and start.get("kind") == "run_started"
            and start.get("pid") == item["pid"]
        ):
            return run
    return None


def _settle(data: dict[str, Any], history: History, worker: bool) -> set[str]:
    """Refresh the queue and return the items awaiting automatic recovery by Stage.

    While a worker lives, a running item is its business. With no worker, the item's run
    decides: still going (the run outlived the worker), ended in its own way, or cut short.
    """
    pending: set[str] = set()
    for item in data["items"]:
        if item["state"] not in (RUNNING, "interrupted", "failed", "stopped"):
            continue
        run = _original_run(history, item)
        if run is not None:
            item["run"] = run["name"]
            folder = history.root / run["name"]
            # Between overnight workers the log is quiet but the supervisor owns the run.
            if run["state"] == RUNNING or being_written(folder / detached.SUPERVISOR_LOCK):
                item.update(state=RUNNING, finished=None, note=None)
                continue
            if run["state"] in ("interrupted", "stopped") and run["mode"] == "flow":
                boot = detached.booted() if stopped_by_signal(folder) else 0.0
                if detached._cut_off(folder, boot):
                    pending.add(item["id"])
            # Recovery can finish between polls, even with the same outcome as before.
            if run["finished"] and (not worker or item["state"] != RUNNING):
                item.update(state=run["state"], finished=run["finished"], note=None)
                continue
        if item["state"] != RUNNING or worker:
            continue
        # A detached command can outlive the queue worker before its first log record.
        if run is None and item.get("born") and flow._born(item["pid"]) == item["born"]:
            continue
        item.update(state="interrupted", finished=_now(), note=CUT_SHORT)
    return pending


# --------------------------------------------------------------------------- what the page asks


def snapshot(root: Path, history: History | None = None) -> dict[str, Any]:
    """The queue as it stands, tidied: an item whose worker died is no longer called running."""
    with _editing(root) as data:
        worker = being_written(root / WORKER_LOCK)
        _settle(data, history or History(root), worker)
        return {**data, "worker": worker}


def add(root: Path, body: dict[str, Any]) -> dict[str, Any]:
    """Line a run up. It is checked now, with the same rules as starting it at once."""
    text = launch.check(root, body)
    if body.get("mode") == "flow" and "research" in body["spec"]:
        raise ArenaError("Start a Research session directly from Research mode.")
    if body.get("mode") in ("flow", "build") and "revision" not in body:
        from .intent import bind_proposal

        body = bind_proposal({"request": body})["request"]
    item = {
        "id": secrets.token_hex(4),
        "mode": str(body.get("mode")),
        "title": next((line.strip() for line in text.splitlines() if line.strip()), "")[
            :TITLE_CHARS
        ],
        "body": body,
        "state": WAITING,
        "added": _now(),
        "started": None,
        "finished": None,
        "pid": None,
        "run": None,
        "note": None,
    }
    with _editing(root) as data:
        data["items"].append(item)
    return item


def remove(root: Path, item_id: str) -> None:
    with _editing(root) as data:
        item = _find(data, item_id)
        pending = _settle(data, History(root), being_written(root / WORKER_LOCK))
        if item["state"] == RUNNING or item_id in pending:
            raise ArenaError("that run has started; stop it from its own page")
        data["items"].remove(item)


def move(root: Path, item_id: str, steps: int) -> None:
    """Move a waiting item earlier (negative) or later among the waiting items."""
    with _editing(root) as data:
        item = _find(data, item_id)
        waiting = [index for index, other in enumerate(data["items"]) if other["state"] == WAITING]
        if item["state"] != WAITING or not waiting:
            return
        place = waiting.index(data["items"].index(item))
        target = max(0, min(len(waiting) - 1, place + steps))
        here, there = waiting[place], waiting[target]
        data["items"][here], data["items"][there] = data["items"][there], data["items"][here]


def hold(root: Path, held: bool) -> None:
    """Held: nothing new starts. The run already going is not touched."""
    with _editing(root) as data:
        data["held"] = held


def hold_for_pause(root: Path, run: dict[str, Any]) -> None:
    """Hold the owning queue before a pause or his Stop, even if either worker is gone."""
    if not (root / STORE).is_file():
        return
    with _editing(root) as data:
        # The run may have resumed under a new PID since the page last polled the queue.
        pending = _settle(data, History(root), being_written(root / WORKER_LOCK))
        if any(
            i.get("run") == run["name"] and (i["state"] == RUNNING or i["id"] in pending)
            for i in data["items"]
        ):
            data["held"] = True


def clear(root: Path) -> None:
    """Forget the items that have ended. Their runs stay in the run list."""
    with _editing(root) as data:
        pending = _settle(data, History(root), being_written(root / WORKER_LOCK))
        data["items"] = [
            item for item in data["items"] if item["state"] not in ENDED or item["id"] in pending
        ]


def ensure_worker(root: Path, *, recovered: str = "") -> bool:
    """Start a worker, unless there is nothing for one to do or one is in the middle of a run."""
    if recovered and not (root / STORE).is_file():
        return False
    state = snapshot(root)
    if recovered and not any(i.get("run") == recovered for i in state["items"]):
        return False
    states = {item["state"] for item in state["items"]}
    if state["held"] or WAITING not in states:
        return False
    if state["worker"] and RUNNING in states:
        return False  # it comes back for the waiting items when its run ends
    # A worker with no run may be about to leave; a new one waits a moment for its place.
    command = [sys.executable, "-m", "agent_arena", "worker", "--root", str(root)]
    awake = shutil.which("caffeinate")
    if awake:  # macOS: do not let the Mac fall asleep while the queue is being worked
        command = [awake, "-i", *command]
    inbox = root / launch.INBOX
    inbox.mkdir(parents=True, exist_ok=True)
    with (inbox / WORKER_LOG).open("ab") as log:
        subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            cwd=Path.home(),
            start_new_session=True,  # the queue outlives the page and the application
        )
    return True


# --------------------------------------------------------------------------- the worker


def _take(root: Path, history: History) -> tuple[dict[str, Any] | None, bool]:
    """Mark the first waiting item as running and return it.

    Returns ``(None, True)`` while a run started by an earlier worker is still going (the queue
    runs one at a time, so this worker waits for it), and ``(None, False)`` when there is
    nothing to do.
    """
    with _editing(root) as data:
        pending = _settle(data, history, worker=False)  # any running item is not ours
        if any(item["state"] == RUNNING for item in data["items"]):
            return None, True
        if data["held"] or pending:  # Stage will wake this queue once it has recovered the run.
            return None, False
        for item in data["items"]:
            if item["state"] == WAITING:
                item.update(state=RUNNING, started=_now())
                return dict(item), False
    return None, False


def _update(root: Path, item_id: str, **changes: Any) -> None:
    with _editing(root) as data, contextlib.suppress(ArenaError):  # removed meanwhile: fine
        _find(data, item_id).update(changes)


def _run(root: Path, item: dict[str, Any], history: History) -> None:
    try:
        argv, log_path = launch.prepare(root, item["body"])
        process = launch.spawn(argv, log_path)
    except (ArenaError, OSError) as exc:  # e.g. the project folder has gone since it was queued
        _update(root, item["id"], state="failed", finished=_now(), note=str(exc))
        return
    _update(root, item["id"], pid=process.pid, born=flow._born(process.pid))
    process.wait()
    with _editing(root) as data:
        current = _find(data, item["id"])
        run = _original_run(history, current)
        if run is None:
            state, note = "failed", launch.log_tail(log_path) or "the run did not start"
        else:
            current["run"] = run["name"]
            if run["state"] in ("done", "unverified", "failed", "stopped"):
                state, note = run["state"], None
            else:
                state, note = "failed", "the run ended without finishing its log"
        current.update(state=state, finished=_now(), note=note)
        if state == "stopped":
            data["held"] = True


def work(root: Path, patience: float = PATIENCE_SECONDS) -> int:
    """Run waiting items one at a time until none is left or the queue is held."""
    root.mkdir(parents=True, exist_ok=True)
    with (root / WORKER_LOCK).open("a") as lock:
        deadline = time.monotonic() + patience
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    return 0  # another worker has the queue, and it is staying
                time.sleep(0.1)
        history = History(root)
        while True:
            item, busy = _take(root, history)
            if busy:
                time.sleep(POLL_SECONDS)
                continue
            if item is None:
                return 0
            try:
                _run(root, item, history)
            except Exception as exc:  # noqa: BLE001 - one bad job must not end the night
                _update(root, item["id"], state="failed", finished=_now(), note=repr(exc))


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--root", help=f"where runs are kept (default {DEFAULT_RUN_ROOT})")


def run(args: argparse.Namespace) -> int:
    return work(Path(args.root or DEFAULT_RUN_ROOT).expanduser().resolve())
