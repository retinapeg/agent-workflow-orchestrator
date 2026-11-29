"""One append-only event log per run: everything every agent does, in order.

Each line of ``events.jsonl`` is one JSON object::

    {"seq": 7, "time": "2026-11-29T15:02:11.482+00:00", "agent": "w2", "kind": "text", ...}

``seq`` increases by one per event across the whole run, so a reader can resume from the last
number it saw. Anything that wants to watch a run (a terminal, a web page, a test) reads this
file; nothing else is the source of truth for what happened.

Event kinds
-----------
``run_started``      run-level settings
``agent_started``    provider, model, parent, system and task as sent
``text``             a chunk of the agent's answer, in the order it arrived
``tool``             the agent used a tool (name and a short detail)
``error``            something went wrong inside the agent
``note``             something the orchestrator did that is worth knowing (not a failure)
``code``             Python the agent asked to run, and what it printed
``check``            a deterministic check's name, status (PASS, FAIL, UNKNOWN) and detail
``agent_finished``   ok, final text, per-call usage, cost, duration
``run_finished``     run-level totals
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

RUN = "run"  # the ``agent`` value on run-level events

KINDS = frozenset(
    {
        "run_started",
        "agent_started",
        "text",
        "tool",
        "error",
        "note",
        "code",
        "check",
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
        self._seq = 0
        path.parent.mkdir(parents=True, exist_ok=True)
        self._handle = path.open("a", encoding="utf-8")

    def emit(self, agent: str, kind: str, **data: Any) -> dict[str, Any]:
        if kind not in KINDS:
            raise ValueError(f"unknown event kind: {kind}")
        with self._lock:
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

    def close(self) -> None:
        with self._lock:
            self._handle.close()

    def __enter__(self) -> EventLog:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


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
