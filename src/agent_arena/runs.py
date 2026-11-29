"""Where runs live on disk, and how a run is asked to stop from outside its process.

A run is a directory holding ``events.jsonl``. Anything that wants to stop it (the watch page,
another terminal) creates an empty file called ``STOP`` in that directory. The running process
notices within a fraction of a second, cancels its agents and finishes the event log normally.
"""

from __future__ import annotations

import contextlib
import secrets
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

from .process import ProcessRunner, ProcessTerminationError

DEFAULT_RUN_ROOT = Path("~/.team/runs")
EVENTS_FILE = "events.jsonl"
STOP_FILE = "STOP"
POLL_SECONDS = 0.2


def new_run_dir(root: Path, label: str) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    run_dir = root.expanduser() / f"{stamp}-{label}-{secrets.token_hex(3)}"
    run_dir.mkdir(parents=True)
    return run_dir


def request_stop(run_dir: Path) -> None:
    (run_dir / STOP_FILE).touch()


def stop_requested(run_dir: Path) -> bool:
    return (run_dir / STOP_FILE).exists()


def cancel_now(cancel: threading.Event, runner: ProcessRunner) -> None:
    """Stop API agents at their next chunk and terminate every CLI agent's process group."""
    cancel.set()
    with contextlib.suppress(ProcessTerminationError):
        runner.cancel_all()


@contextlib.contextmanager
def stoppable(run_dir: Path, runner: ProcessRunner) -> Iterator[threading.Event]:
    """Yield a cancel event that is set, and ``runner`` cancelled, when ``STOP`` appears."""

    cancel = threading.Event()
    finished = threading.Event()

    def watch() -> None:
        while not finished.wait(POLL_SECONDS):
            if stop_requested(run_dir):
                cancel_now(cancel, runner)
                return

    watcher = threading.Thread(target=watch, name="stop-watcher", daemon=True)
    watcher.start()
    try:
        yield cancel
    finally:
        finished.set()
        watcher.join()
