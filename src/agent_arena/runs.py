"""Where runs live on disk, and how a run is spoken to from outside its process.

A run is a directory holding ``events.jsonl``. Anything that wants to stop it (the watch page,
another terminal) creates an empty file called ``STOP`` in that directory. The running process
notices within a fraction of a second, cancels its agents and finishes the event log normally.
Checkpointed workflows also honour ``PAUSE`` between steps, leaving active steps to finish.

Anything else that is asked of a run while it works goes in its ``inbox.jsonl``, one JSON
object on each line::

    {"id": "9f2c1a7e", "time": "...", "kind": "note", "to": "b1", "value": "Use http.client."}

``kind`` is ``note`` (words for an agent), ``effort`` or ``model`` (a setting for a seat),
``reviewer`` (who reviews a seat's work), ``stop`` (stop that one seat) or ``edit`` (a change
to one step of a workflow, as JSON). ``to`` names a seat (``b1``, ``b2``, ...), ``all``, or for
an edit the step. Only the running process acts on the inbox, at the points
where it can: a build reads it before each round. What it did with each entry is written to
the event log as a ``note`` event carrying the entry's ``id`` in ``re``, so a reader can tell
"delivered" (in the inbox) from "read" (answered in the log).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .process import ProcessRunner, ProcessTerminationError


def runtime_defaults(source: Path, cwd: Path) -> tuple[Path, int]:
    """Keep a developer preview separate from the installed app and sibling worktrees.

    A Dock launch may start outside the checkout. An installed CLI can also run from
    a linked worktree. Prefer the source checkout, then the nearest working project.
    Never use a path from a project's gitfile as a destination for user data.
    """
    working = next((p for p in (cwd, *cwd.parents) if (p / ".git").exists()), cwd)
    for folder in (source, working):
        marker = folder / ".git"
        if marker.is_file() and not marker.is_symlink():
            with marker.open("rb") as fh:
                # A Git directory can contain a newline. Only the trailing newline is syntax.
                record = fh.read(8192).rstrip(b"\r\n")
            if not record.startswith(b"gitdir: "):
                continue
            admin = folder / os.fsdecode(record[8:])
            if admin.parent.name == "worktrees":
                # A standalone --separate-git-dir may also be under "worktrees".
                # Preserve isolation if a linked checkout's metadata is temporarily missing.
                if (admin / "HEAD").is_file() and not (admin / "commondir").is_file():
                    continue
                # The gitfile is stable across commits and replaced on a fresh checkout.
                identity = (
                    os.fsencode(folder.resolve()) + b"\0" + str(marker.stat().st_ino).encode()
                )
                key = hashlib.sha256(identity).hexdigest()[:24]
                return Path("~/.team/worktrees") / key / "runs", 0
    return Path("~/.team/runs"), 8765


DEFAULT_RUN_ROOT, DEFAULT_PORT = runtime_defaults(Path(__file__).resolve().parents[2], Path.cwd())
EVENTS_FILE = "events.jsonl"
STOP_FILE = "STOP"
PAUSE_FILE = "PAUSE"
CHARGER_FILE = "CHARGER"  # there while an overnight run waits for power and its clock stands still
FLOW_STATE_FILE = "state.json"
INBOX_FILE = "inbox.jsonl"
ALIVE_FILE = "alive.json"  # the last thing a supervisor knew about its overnight run
RESUMES = 3  # an overnight run goes on by itself at most this often in all
BY_SIGNAL = "signal\n"
INBOX_KINDS = ("note", "effort", "model", "reviewer", "stop", "edit")
POLL_SECONDS = 0.2


def new_run_dir(root: Path, label: str) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    run_dir = root.expanduser() / f"{stamp}-{label}-{secrets.token_hex(3)}"
    run_dir.mkdir(parents=True)
    return run_dir


def write_whole(path: Path, text: str) -> None:
    """Replace a small record. A power cut or a full disk leaves the old one or the new one.

    Without the sync the new name can reach the disk before the words do.
    """
    scratch = path.with_name(path.name + ".tmp")
    with scratch.open("w", encoding="utf-8") as file:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())
    os.replace(scratch, path)


def request_stop(run_dir: Path, *, by_signal: bool = False) -> None:
    """``by_signal``: the system ended the process, as a restart does. It never hides his stop."""
    if by_signal:
        with contextlib.suppress(FileExistsError), (run_dir / STOP_FILE).open("x") as stop:
            stop.write(BY_SIGNAL)
    else:
        (run_dir / STOP_FILE).write_text("", encoding="utf-8")


def stopped_by_signal(run_dir: Path) -> bool:
    try:
        return (run_dir / STOP_FILE).read_text(encoding="utf-8") == BY_SIGNAL
    except OSError:
        return False


def sign_of_life(run_dir: Path) -> dict[str, Any]:
    """What a supervisor last wrote: its ``pid``, when (``at``), the seconds ``left`` of the time
    ``limit`` and how often the run went on by itself (``resumes``). Empty for a run that never
    had one."""
    try:
        sign = json.loads((run_dir / ALIVE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    known = isinstance(sign, dict) and all(
        isinstance(sign.get(key), int | float) for key in ("pid", "at", "left", "resumes")
    )
    return sign if known else {}


def stop_requested(run_dir: Path) -> bool:
    return (run_dir / STOP_FILE).exists()


def request_pause(run_dir: Path) -> None:
    (run_dir / PAUSE_FILE).touch()


def pause_requested(run_dir: Path) -> bool:
    return (run_dir / PAUSE_FILE).exists()


def post(run_dir: Path, kind: str, to: str, value: str = "") -> dict[str, Any]:
    """Leave something in a run's inbox. Returns the entry as it was written."""
    if kind not in INBOX_KINDS:
        raise ValueError(f"unknown inbox kind: {kind}")
    entry = {
        "id": secrets.token_hex(4),
        "time": datetime.now(UTC).isoformat(timespec="milliseconds"),
        "kind": kind,
        "to": to,
        "value": value,
    }
    with (run_dir / INBOX_FILE).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def read_inbox(run_dir: Path) -> list[dict[str, Any]]:
    """Everything left for a run so far, oldest first. A half-written last line is skipped."""
    try:
        text = (run_dir / INBOX_FILE).read_text(encoding="utf-8")
    except OSError:
        return []
    entries = []
    for line in text.splitlines(keepends=True):
        if not line.endswith("\n"):
            break
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(entry, dict) and isinstance(entry.get("id"), str):
            entries.append(entry)
    return entries


class Inbox:
    """A running process's view of its inbox: each reader is handed each entry once.

    Something left for ``all`` reaches every reader, so what one has taken is kept apart from
    what another has.
    """

    def __init__(self, run_dir: Path) -> None:
        self.run_dir = run_dir
        self._taken: set[tuple[str, str]] = set()
        self._lock = threading.Lock()

    def take(
        self, wanted: Callable[[dict[str, Any]], bool], reader: str = ""
    ) -> list[dict[str, Any]]:
        """The entries ``wanted`` accepts that ``reader`` has not taken yet; now it has."""
        with self._lock:
            fresh = [
                entry
                for entry in read_inbox(self.run_dir)
                if (reader, entry["id"]) not in self._taken and wanted(entry)
            ]
            self._taken.update((reader, entry["id"]) for entry in fresh)
        return fresh

    def waiting(self, wanted: Callable[[dict[str, Any]], bool], reader: str = "") -> bool:
        """Is there something ``wanted`` accepts that ``reader`` has not taken yet?"""
        with self._lock:
            return any(
                (reader, entry["id"]) not in self._taken and wanted(entry)
                for entry in read_inbox(self.run_dir)
            )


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
