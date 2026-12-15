"""Keep a working Mac out of idle sleep without keeping its display on."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import time


class IdleSleepAssertion:
    """One assertion, released by macOS even if the supervisor itself dies."""

    def __init__(self) -> None:
        self.child: subprocess.Popen[bytes] | None = None
        self.retry_at = 0.0

    def update(self) -> None:
        if sys.platform != "darwin" or time.monotonic() < self.retry_at:
            return
        if self.child is not None:
            if self.child.poll() is None:
                return
            self.child = None
            logging.getLogger(__name__).warning("Mac idle-sleep assertion exited early")
            self.retry_at = time.monotonic() + 60
            return
        try:
            self.child = subprocess.Popen(
                ["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            logging.getLogger(__name__).warning("Cannot prevent Mac idle sleep: %s", exc)
            self.retry_at = time.monotonic() + 60

    def release(self) -> None:
        child, self.child = self.child, None
        if child is None or child.poll() is not None:
            return
        child.terminate()
        try:
            child.wait(timeout=2)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=2)
