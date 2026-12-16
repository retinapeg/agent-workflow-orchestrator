"""One append-only event log per run: everything every agent does, in order.

Each line of ``events.jsonl`` is one JSON object::

    {"seq": 7, "time": "2026-11-29T15:02:11.482+00:00", "agent": "w2", "kind": "text", ...}

``seq`` increases by one per event across the whole run, so a reader can resume from the last
number it saw. A run that is carried on later (``team flow --resume``) goes on from the last
number in its log. Anything that wants to watch a run (a terminal, a web page, a test) reads this
file; nothing else is the source of truth for what happened.

Event kinds
-----------
``run_started``      run-level settings
``run_resumed``      a run that had stopped is being carried on, by a new process
``step_started``     a workflow began one of its steps (``step``, ``lane``, ``visit``)
``step_finished``    how that step came out, and which step follows
``agent_started``    provider, model, parent, system and task as sent
``text``             a chunk of the agent's answer, in the order it arrived
``tool``             the agent used a tool (name and a short detail)
``error``            something went wrong inside the agent
``note``             something the orchestrator did that is worth knowing (not a failure)
``code``             Python the agent asked to run, and what it printed
``check``            a deterministic check's name, status (PASS, FAIL, UNKNOWN) and detail
``review``           a build's validated verdict on a specific commit
``agent_finished``   ok, final text, per-call usage, cost, duration
``run_finished``     run-level totals

Is a run still going?
---------------------
The writer holds a lock on the log for as long as its process lives, and the operating system
drops that lock if the process dies. ``being_written`` asks for the same lock, so a run that
crashed or was killed never looks alive. ``run_started`` also records the writer's ``pid``.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

RUN = "run"  # the ``agent`` value on run-level events

KINDS = frozenset(
    {
        "run_started",
        "run_resumed",
        "step_started",
        "step_finished",
        "agent_started",
        "text",
        "tool",
        "error",
        "note",
        "code",
        "check",
        "review",
        "agent_finished",
        "run_finished",
    }
)

Listener = Callable[[dict[str, Any]], None]


class EventLog:
    """Thread-safe writer. Many agents on many threads share one instance."""

    def __init__(self, path: Path, listener: Listener | None = None) -> None:
        self.path = path
        self._listener = listener
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)
        # A log that is already there is being carried on: its numbering continues, and a last
        # line cut short by a kill is closed off so the next event starts on a line of its own.
        self._seq = last_seq(path)
        cut_short = _ends_mid_line(path)
        self._handle = path.open("a", encoding="utf-8")
        if cut_short:
            self._handle.write("\n")
            self._handle.flush()
        self._held = False
        self._hold()

    def _hold(self) -> None:
        """Take the lock that says this run is alive: see "Is a run still going?" above.

        A reader asking that question holds the lock for an instant, so one attempt can lose
        to it; ``emit`` tries again until the lock is ours.
        """
        with contextlib.suppress(OSError):
            fcntl.flock(self._handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._held = True

    def emit(self, agent: str, kind: str, **data: Any) -> dict[str, Any]:
        if kind not in KINDS:
            raise ValueError(f"unknown event kind: {kind}")
        if kind == "run_started":
            data.setdefault("pid", os.getpid())
        with self._lock:
            if not self._held:
                self._hold()
            self._seq += 1
            event = {
                "seq": self._seq,
                "time": datetime.now(UTC).isoformat(timespec="milliseconds"),
                "agent": agent,
                "kind": kind,
                **data,
            }
            self._handle.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")
            self._handle.flush()
            # Called under the lock so listeners see events in seq order.
            if self._listener is not None:
                self._listener(event)
        return event

    def tagged(self, **tags: Any) -> EventLog:
        """A view of this log that adds ``tags`` to every event written through it.

        A workflow hands one to each of its steps, so everything an agent does inside a step
        says which step, lane and visit it belongs to.
        """
        return _Tagged(self, tags)

    def close(self) -> None:
        with self._lock:
            self._handle.close()

    def __enter__(self) -> EventLog:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


class _Tagged(EventLog):
    """See ``EventLog.tagged``. It owns nothing: the log it was made from does the writing."""

    def __init__(self, base: EventLog, tags: dict[str, Any]) -> None:
        self.path = base.path
        self._base = base
        self._tags = tags

    def emit(self, agent: str, kind: str, **data: Any) -> dict[str, Any]:
        return self._base.emit(agent, kind, **{**self._tags, **data})

    def tagged(self, **tags: Any) -> EventLog:
        return _Tagged(self._base, {**self._tags, **tags})

    def close(self) -> None:
        return


def being_written(path: Path) -> bool:
    """Is a live process still writing this log? False for a finished or a dead run."""
    try:
        with path.open("rb") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return True  # the writer has it
            return False  # we got it, so nobody is writing; closing the file gives it back
    except OSError:
        return False


def last_seq(path: Path) -> int:
    """The highest ``seq`` in a log; 0 for one that is empty or not there."""
    numbers = (event.get("seq") for event in read_events(path))
    return max((seq for seq in numbers if isinstance(seq, int)), default=0)


def _ends_mid_line(path: Path) -> bool:
    """Does the file hold something and not end with a newline (its writer was killed)?"""
    try:
        with path.open("rb") as handle:
            if handle.seek(0, os.SEEK_END) == 0:
                return False
            handle.seek(-1, os.SEEK_END)
            return handle.read(1) != b"\n"
    except OSError:
        return False


def read_events(path: Path, after: int = 0) -> Iterator[dict[str, Any]]:
    """Events with ``seq`` greater than ``after``. A half-written last line is skipped."""
    if not path.is_file():
        return
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if not line.endswith("\n"):
                return
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict) and event.get("seq", 0) > after:
                yield event
