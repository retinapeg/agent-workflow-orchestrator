"""Short peer notes for one split build. Never feed these into the operator inbox."""

from __future__ import annotations

import fcntl
import json
import os
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .context import redact
from .errors import ArenaError
from .replies import unique_fields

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


def _records(
    lines: Iterable[bytes],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], set[int]]:
    """Legacy message IDs count sends only. Each can have one later receipt from its peer."""
    messages: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []
    retrieved: set[int] = set()
    for line in lines:
        row = json.loads(line, object_pairs_hook=unique_fields)
        if not line.endswith(b"\n") or not isinstance(row, dict):
            raise ValueError
        if row.keys() == {"read", "by"}:
            n = row["read"]
            if type(n) is not int or not 1 <= n <= len(messages) or n in retrieved:
                raise ValueError
            original = messages[n - 1]
            if row["by"] != original["to"]:
                raise ValueError
            retrieved.add(n)
            events.append({"id": n, "from": original["from"], "to": original["to"]})
            continue
        if (
            len(messages) >= MAX_MESSAGES
            or row.keys() != {"id", "from", "to", "message"}
            or type(row["id"]) is not int
            or row["id"] != len(messages) + 1
            or row["from"] not in _LANES
            or row["to"] not in _LANES
            or row["from"] == row["to"]
        ):
            raise ValueError
        row["message"] = _message(row["message"])
        messages.append(row)
        events.append(row)
    return messages, events, retrieved


def _exchange(
    run_dir: Path,
    outgoing: dict[str, Any] | None = None,
    *,
    reader: Mailbox | None = None,
    after: int = 0,
) -> list[dict[str, Any]]:
    """Check quotas and record sends or first retrievals under one cross-process lock."""
    write = outgoing is not None or reader is not None
    flags = os.O_RDWR | os.O_APPEND if write else os.O_RDONLY
    flags |= os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        # Anchor the file lookup to this run. O_NOFOLLOW on the file alone still
        # follows a run directory redirected to another team's mailbox.
        directory = os.open(run_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            # On macOS concurrent openat(O_CREAT) can return ENOENT for a
            # losing creator. Create exclusively, then open the winner's file.
            create = os.O_CREAT | os.O_EXCL if outgoing else 0
            fd = os.open(_FILE, flags | create, 0o600, dir_fd=directory)
        except FileExistsError:
            fd = os.open(_FILE, flags, dir_fd=directory)
        finally:
            os.close(directory)
        with os.fdopen(fd, "a+b" if write else "rb") as file:
            fcntl.flock(file, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
            info = os.fstat(file.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_size > (MAX_MESSAGES * 2048)
            ):
                raise ValueError
            file.seek(0)
            rows, events, retrieved = _records(file)
            if reader:
                page = [
                    row
                    for row in rows[after:]
                    if row["to"] == reader.lane and row["from"] in reader.peers
                ][:PER_BUILDER]
                for row in page:
                    if row["id"] not in retrieved:
                        receipt = {"read": row["id"], "by": reader.lane}
                        file.write(json.dumps(receipt).encode() + b"\n")
                file.flush()
                return page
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
            return events
    except (OSError, ValueError, RecursionError) as exc:
        if isinstance(exc, FileNotFoundError) and not outgoing:
            return []
        raise ArenaError("Team messages are unavailable for this run.") from exc


def transcript(run_dir: Path) -> list[dict[str, Any]]:
    """Message-only view. Inspecting the log never marks anything as retrieved."""
    return [row for row in journal(run_dir) if "message" in row]


def journal(run_dir: Path) -> list[dict[str, Any]]:
    """Sends and receipts in append order. Receipts omit the message body."""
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
        return _exchange(self.run_dir, reader=self, after=after)
