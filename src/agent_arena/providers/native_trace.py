"""Private, opt-in worker artifacts for just the inference process's native streams."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import threading
from pathlib import Path
from typing import Any

from ..control.redaction import redact
from ..models import ProcessResult

# Encoded JSON or diagnostic dumps can put a secret in an arbitrarily nested
# value. Omit the stream if it names a credential field or PEM private key.
_SENSITIVE_FIELD = re.compile(
    r"""(?ix)(?:\b(?:access[_-]?token|refresh[_-]?token|id[_-]?token|auth[_-]?token|token|api[_-]?key|"""
    r"""client[_-]?secret|secret|auth|password|passwd|authorization|cookie|session[_-]?token|"""
    r"""private[_-]?key|credentials?)\b[\\"'\s]*[:=]|-----BEGIN [^-]*PRIVATE KEY-----)"""
)
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


class NativeTrace:
    def __init__(self, directory: Path, byte_limit: int) -> None:
        if not directory.is_absolute() or directory.name in ("", ".", ".."):
            raise ValueError("worker trace directory must be absolute")
        parent_fd = os.open(directory.parent, _DIRECTORY)
        try:
            parent = os.fstat(parent_fd)
            if parent.st_uid != os.getuid() or stat.S_IMODE(parent.st_mode) != 0o700:
                raise ValueError("worker trace parent must be owned by this user with mode 0700")
            # Fail on redelivery or any existing entry. Keep the opened descriptor
            # for the lifetime of the attempt. Neither stream may replace a file.
            os.mkdir(directory.name, mode=0o700, dir_fd=parent_fd)
            self.directory_fd = os.open(directory.name, _DIRECTORY, dir_fd=parent_fd)
        finally:
            os.close(parent_fd)
        self.byte_limit = byte_limit
        self.counts = {"stdout": 0, "stderr": 0}
        self.hashes = {name: hashlib.sha256() for name in self.counts}
        self.prefix = {name: bytearray() for name in self.counts}
        self.lock = threading.Lock()

    def observe(self, name: str, data: bytes) -> None:
        with self.lock:
            self.counts[name] += len(data)
            self.hashes[name].update(data)
            self.prefix[name].extend(data[: max(0, self.byte_limit - len(self.prefix[name]))])

    def _write(self, name: str, data: bytes) -> None:
        fd = os.open(
            name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            mode=0o600,
            dir_fd=self.directory_fd,
        )
        with os.fdopen(fd, "wb") as target:
            target.write(data)
            target.flush()
            os.fsync(target.fileno())

    def _save(self, name: str, expected_bytes: int | None) -> dict[str, Any]:
        count = self.counts[name]
        info: dict[str, Any] = {
            "observed_bytes": count,
            "observed_sha256": self.hashes[name].hexdigest(),
            "stream_complete": expected_bytes is not None and expected_bytes == count,
            "stored_bytes": None,
            "stored_sha256": None,
            "state": "incomplete",
        }
        if not info["stream_complete"]:
            return info
        if count > self.byte_limit:
            info["state"] = "omitted_truncated"
            return info
        raw = bytes(self.prefix[name])
        try:
            text = raw.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            info["state"] = "omitted_non_utf8"
            return info
        if _SENSITIVE_FIELD.search(text):
            info["state"] = "omitted_sensitive"
            return info
        # Newlines stay intact. No text-mode filesystem I/O or replacement
        # decoder participates in the byte-exact assertion.
        safe = redact(text).encode("utf-8")
        self._write(name, safe)
        info.update(
            state="exact" if safe == raw else "redacted",
            stored_bytes=len(safe),
            stored_sha256=hashlib.sha256(safe).hexdigest(),
        )
        return info

    def finish(self, process: ProcessResult | None) -> str:
        """Write the manifest last. A directory without it is an unfinished capture."""
        try:
            with self.lock:
                streams = {
                    name: self._save(name, getattr(process, name + "_total_bytes", None))
                    for name in self.counts
                }
                states = {stream["state"] for stream in streams.values()}
                if states == {"exact"}:
                    status = "exact"
                elif states.issubset({"redacted", "exact"}):
                    status = "redacted"
                else:
                    status = "partial"
                manifest = {
                    "schema_version": 1,
                    "status": status,
                    "streams": streams,
                    "byte_limit_per_stream": self.byte_limit,
                }
                self._write("manifest.json", (json.dumps(manifest, indent=2) + "\n").encode())
                os.fsync(self.directory_fd)
                return status
        except OSError:
            return "failed"
        finally:
            os.close(self.directory_fd)
