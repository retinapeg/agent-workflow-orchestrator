"""Identify the code loaded at startup. Adapted from desktop-swarm 9a10da8."""

import contextlib
import hashlib
import os
import subprocess
from pathlib import Path
from typing import Any


def implementation_stamp() -> dict[str, Any]:
    package = Path(__file__).resolve().parent
    source = hashlib.sha256()
    for path in sorted(package.rglob("*.py")):
        source.update(str(path.relative_to(package)).encode() + b"\0" + path.read_bytes() + b"\0")
    root = package.parent.parent
    revision, dirty = "", None

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "--no-optional-locks", *args],
            cwd=root,
            timeout=3,
            env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()

    if (root / ".git").exists():
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            revision = git("rev-parse", "--verify", "HEAD")
            dirty = bool(git("status", "--porcelain", "--", "src/agent_arena"))
    return {
        "commit": revision[:8] or "Revision unknown",
        "revision": revision,
        "dirty": dirty,
        "python_source_sha256": source.hexdigest(),
    }
