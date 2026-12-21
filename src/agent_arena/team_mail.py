"""Short peer notes for one split build. Never feed these into the operator inbox."""

from __future__ import annotations

import fcntl
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .context import redact
from .errors import ArenaError

MAX_CHARS = 480
PER_BUILDER = 8
_LANES = tuple(f"b{i}" for i in range(1, 17))
MAX_MESSAGES = len(_LANES) * PER_BUILDER
_FILE = "team-mail.jsonl"


def _message(value: object) -> str:
    if (
        not isinstance(value, str)
        or len(value) > MAX_CHARS
        or not value.isprintable()
        or not value.strip()
    ):
        raise ArenaError(f"Send one printable line of 1–{MAX_CHARS} characters.")
    return redact(value.strip())[:MAX_CHARS]


def _exchange(run_dir: Path, outgoing: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Check the sender's quota and append under the same cross-process lock."""
    flags = os.O_RDWR | os.O_APPEND | os.O_CREAT if outgoing else os.O_RDONLY
    try:
        fd = os.open(run_dir / _FILE, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        with os.fdopen(fd, "a+b" if outgoing else "rb") as file:
            fcntl.flock(file, fcntl.LOCK_EX if outgoing else fcntl.LOCK_SH)
            info = os.fstat(file.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size > (MAX_MESSAGES * 2048)
            ):
                raise ValueError
            file.seek(0)
            rows = []
            for number, line in enumerate(file, 1):
                row = json.loads(line)
                if (
                    number > MAX_MESSAGES
                    or not line.endswith(b"\n")
                    or not isinstance(row, dict)
                    or row.keys() != {"id", "from", "to", "message"}
                    or type(row["id"]) is not int
                    or row["id"] != number
                    or row["from"] not in _LANES
                    or row["to"] not in _LANES
                    or row["from"] == row["to"]
                ):
                    raise ValueError
                row["message"] = _message(row["message"])
                rows.append(row)
            if outgoing:
                if (
                    len(rows) >= MAX_MESSAGES
                    or sum(r["from"] == outgoing["from"] for r in rows) >= PER_BUILDER
                ):
                    raise ArenaError("The team message limit has been reached.")
                outgoing["id"] = len(rows) + 1
                file.write(json.dumps(outgoing, ensure_ascii=False).encode() + b"\n")
                file.flush()
                rows.append(outgoing)
            return rows
    except (OSError, ValueError, RecursionError) as exc:
        if isinstance(exc, FileNotFoundError) and not outgoing:
            return []
        raise ArenaError("Team messages are unavailable for this run.") from exc


def transcript(run_dir: Path) -> list[dict[str, Any]]:
    """Read-only, bounded copy for the run timeline."""
    return _exchange(run_dir)


@dataclass(frozen=True)
class Mailbox:
    """Only Stage supplies the directory, sender and permitted peers."""

    run_dir: Path
    lane: str
    peers: tuple[str, ...]

    def __post_init__(self) -> None:
        if (
            self.lane not in _LANES
            or not self.peers
            or any(peer not in _LANES or peer == self.lane for peer in self.peers)
        ):
            raise ArenaError("Team messages require a builder and its peers.")

    def send(self, to: str, message: str) -> int:
        if to not in self.peers:
            raise ArenaError("Send only to another builder in this team.")
        row = {"from": self.lane, "to": to, "message": _message(message)}
        return len(_exchange(self.run_dir, row))

    def read(self, after: int = 0) -> list[dict[str, Any]]:
        if type(after) is not int or not 0 <= after <= MAX_MESSAGES:
            raise ArenaError("after must be a nonnegative team message id.")
        return [
            row
            for row in transcript(self.run_dir)[after:]
            if row["to"] == self.lane and row["from"] in self.peers
        ][:PER_BUILDER]
