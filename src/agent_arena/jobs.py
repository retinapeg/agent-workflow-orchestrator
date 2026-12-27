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
import os
import secrets
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import launch
from .detached import SUPERVISOR_LOCK
from .errors import ArenaError
from .events import being_written
from .history import History
from .runs import DEFAULT_RUN_ROOT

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
    except (OSError, json.JSONDecodeError):
        data = {}
    items = data.get("items") if isinstance(data, dict) else None
    return {
        "held": bool(isinstance(data, dict) and data.get("held")),
        "items": [item for item in items or [] if isinstance(item, dict) and item.get("id")],
    }


@contextlib.contextmanager
def _editing(root: Path) -> Iterator[dict[str, Any]]:
    """The queue, locked against every other writer; saved on the way out if it changed."""
    root.mkdir(parents=True, exist_ok=True)
    with (root / EDIT_LOCK).open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = _load(root)
        before = json.dumps(data, sort_keys=True)
        yield data
        if json.dumps(data, sort_keys=True) != before:
            scratch = root / (STORE + ".tmp")
            scratch.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            os.replace(scratch, root / STORE)  # readers see the old queue or the new, never half


def _find(data: dict[str, Any], item_id: str) -> dict[str, Any]:
    items: list[dict[str, Any]] = data["items"]
    for item in items:
        if item["id"] == item_id:
            return item
    raise ArenaError("that queue item is no longer there")


def _settle(data: dict[str, Any], history: History, worker: bool) -> None:
    """Give each item marked running its true state.

    While a worker lives, a running item is its business. With no worker, the item's run
    decides: still going (the run outlived the worker), ended in its own way, or cut short.
    """
    for item in data["items"]:
        if item["state"] not in (RUNNING, "interrupted", "failed", "stopped"):
            continue
        run = None
        if item.get("run"):  # a later process can reuse the original PID
            run = history.get(item["run"])
        elif isinstance(item.get("pid"), int):
            run = history.by_pid(item["pid"], item.get("started"))
        # Between overnight workers the log is quiet but the supervisor owns the run.
        if run is not None and (
            run["state"] == RUNNING or being_written(history.root / run["name"] / SUPERVISOR_LOCK)
        ):
            item.update(run=run["name"], state=RUNNING, finished=None, note=None)
            continue
        if item["state"] != RUNNING:
            # A known run may have resumed and finished between two looks at the queue.
            if run and item.get("run") and run["finished"] and run["state"] != item["state"]:
                item.update(state=run["state"], finished=run["finished"], note=None)
            continue
        if run is not None:
            item["run"] = run["name"]
        if worker:
            continue
        ended = run["state"] if run is not None and run["state"] in ENDED else "interrupted"
        item.update(state=ended, finished=_now())
        if ended == "interrupted":
            item["note"] = CUT_SHORT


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
        if item["state"] == RUNNING:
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
        for item in data["items"]:
            if item["state"] != RUNNING or item["mode"] != "flow":
                continue
            # The worker records the PID first. A later snapshot fills in the run name.
            if item.get("run") == run["name"] or (
                not item.get("run")
                and run.get("pid") is not None
                and item.get("pid") == run["pid"]
                and (run.get("started") or "") >= (item.get("started") or "")
            ):
                data["held"] = True


def clear(root: Path) -> None:
    """Forget the items that have ended. Their runs stay in the run list."""
    with _editing(root) as data:
        data["items"] = [item for item in data["items"] if item["state"] not in ENDED]


def ensure_worker(root: Path) -> bool:
    """Start a worker, unless there is nothing for one to do or one is in the middle of a run."""
    state = snapshot(root)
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
        _settle(data, history, worker=False)  # anything still marked running is not ours
        if any(item["state"] == RUNNING for item in data["items"]):
            return None, True
        if data["held"]:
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
    _update(root, item["id"], pid=process.pid)
    process.wait()
    run = history.by_pid(process.pid, item["started"])
    if run is None:
        state, note = "failed", launch.log_tail(log_path) or "the run did not start"
    elif run["state"] in ("done", "unverified", "failed", "stopped"):
        state, note = run["state"], None
    else:
        state, note = "failed", "the run ended without finishing its log"
    _update(
        root,
        item["id"],
        state=state,
        finished=_now(),
        run=run["name"] if run else None,
        note=note,
    )
    if state == "stopped":
        hold(root, True)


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
