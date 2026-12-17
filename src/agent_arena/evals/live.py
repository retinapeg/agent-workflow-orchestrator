"""Local subscription clients. Reached only by a one-use, explicitly approved live plan."""

from __future__ import annotations

import hashlib
import json
import os
import pwd
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from ..coderun import SANDBOX_EXEC
from ..errors import ArenaError
from .isolation import EnvironmentFailure, environment, profile


def binaries() -> dict[str, str]:
    """Freeze executable identities without invoking either CLI, even for --version."""
    result = {}
    for name in ("claude", "codex"):
        path = shutil.which(name)
        if not path:
            raise ArenaError(f"{name} is unavailable.")
        with Path(path).resolve().open("rb") as binary:
            result[name] = hashlib.file_digest(binary, "sha256").hexdigest()
    return result


def _client(
    name: str, home: Path, fingerprint: str
) -> tuple[str, dict[str, str], tuple[Path, ...]]:
    path = shutil.which(name)
    if name not in {"claude", "codex"} or not path:
        raise EnvironmentFailure("Required subscription client not found.")
    executable = Path(path).resolve()
    with executable.open("rb") as binary:
        if hashlib.file_digest(binary, "sha256").hexdigest() != fingerprint:
            raise EnvironmentFailure("Subscription executable changed before dispatch.")
    reads: tuple[Path, ...] = (executable,)
    user = pwd.getpwuid(os.getuid()).pw_name
    extras = {"USER": user, "LOGNAME": user}
    if name == "codex":
        # No shared config, sessions, memories or logs. The only existing file
        # visible to the client is its own read-only subscription credential.
        auth = Path.home() / ".codex" / "auth.json"
        if not auth.is_file() or auth.is_symlink():
            raise EnvironmentFailure("A local Codex subscription sign-in is required.")
        local = home / ".codex"
        local.mkdir(mode=0o700)
        (local / "auth.json").symlink_to(auth)
        extras["CODEX_HOME"] = str(local)
        reads = (*reads, auth)
    return str(executable), extras, reads


def check_login(name: str, expected: dict[str, str]) -> None:
    """Check the actual account in the same isolated environment, never inherit keys."""
    args = ["auth", "status", "--json"] if name == "claude" else ["login", "status"]
    with tempfile.TemporaryDirectory() as empty:
        base = Path(empty).resolve()
        check = base / "login"
        check.mkdir()
        exe, extras, reads = _client(name, check, expected[name])
        rules = profile(base, check, live_reads=reads)
        result = subprocess.run(
            [SANDBOX_EXEC, "-p", rules, exe, *args],
            cwd=empty,
            env={**environment(check), **extras},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
            text=True,
        )
    if result.returncode or not _subscription_status(name, result.stdout, result.stderr):
        raise EnvironmentFailure(f"Cannot verify a subscription login for {name}.")


def subscription(
    name: str, home: Path, *, expected: dict[str, str]
) -> tuple[str, dict[str, str], tuple[Path, ...]]:
    check_login(name, expected)
    return _client(name, home, expected[name])


def _subscription_status(name: str, stdout: str, stderr: str) -> bool:
    if name == "codex":
        return (stdout + stderr).strip() == "Logged in using ChatGPT"
    try:
        status: Any = json.loads(stdout)
    except ValueError:
        return False
    return (
        name == "claude"
        and isinstance(status, dict)
        and status.get("loggedIn") is True
        and status.get("authMethod") == "claude.ai"
        and not status.get("apiKeySource")
        and status.get("subscriptionType") in ("pro", "max", "team", "enterprise")
    )
