"""Billing-bound CLI authentication. Status checks never issue inference requests."""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import pwd
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..coderun import SANDBOX_EXEC
from ..errors import ArenaError
from ..process import ProcessResult, ProcessRunner
from ..replies import unique_fields
from .isolation import EnvironmentFailure, environment, profile

CLIENTS = ("claude", "codex")
MODES = ("subscription", "api")
KEYS = {"claude": "ANTHROPIC_API_KEY", "codex": "OPENAI_API_KEY"}


def validate_billing(billing: Any) -> None:
    if (
        not isinstance(billing, dict)
        or set(billing) != set(CLIENTS)
        or any(mode not in MODES for mode in billing.values())
    ):
        raise ArenaError(
            "Choose --billing subscription or api, or set --claude-billing and --codex-billing."
        )


def selected_keys(billing: dict[str, str]) -> dict[str, str]:
    """Only read explicitly selected API keys. Never substitute a login or another variable."""
    validate_billing(billing)
    selected = {}
    for name in CLIENTS:
        if billing[name] == "api":
            key = os.environ.get(KEYS[name], "")
            if re.fullmatch(r"[A-Za-z0-9._-]{12,512}", key):
                selected[name] = key
    return selected


@contextmanager
def pipe(data: bytes) -> Iterator[int]:
    """One short message, closed before returning. No secret in argv or a named file."""
    if not data:
        yield subprocess.DEVNULL
        return
    if len(data) > 4096:
        raise EnvironmentFailure("Invalid evaluation credential length.")
    read, write = os.pipe()
    try:
        with os.fdopen(write, "wb") as f:
            f.write(data)
        yield read
    finally:
        os.close(read)


def _binary(name: str) -> tuple[Path, str]:
    path = shutil.which(name) if name in CLIENTS else None
    if not path:
        raise EnvironmentFailure(f"Install {name} or add it to PATH.")
    try:
        executable = Path(path).resolve(strict=True)
        with executable.open("rb") as binary:
            return executable, hashlib.file_digest(binary, "sha256").hexdigest()
    except OSError:
        raise EnvironmentFailure(
            f"Cannot read the {name} executable. Check its permissions."
        ) from None


def binaries(names: tuple[str, ...] = CLIENTS) -> dict[str, str]:
    """Preview fingerprints only. Never invoke either CLI here."""
    return {name: _binary(name)[1] for name in names}


def _check_api(name: str, key: str) -> None:
    """First-party metadata only, no redirects, proxies, request bodies or raw diagnostics."""
    vendor = "Anthropic" if name == "claude" else "OpenAI"
    if name == "claude":
        host, path = "api.anthropic.com", "/v1/models?limit=1"
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    else:
        host, path = "api.openai.com", "/v1/models"
        headers = {"Authorization": "Bearer " + key}
    conn = http.client.HTTPSConnection(host, timeout=8)
    try:
        conn.request("GET", path, headers=headers)
        response = conn.getresponse()
        if response.status in (401, 403):
            raise EnvironmentFailure(
                f"{vendor} rejected model listing. Check {KEYS[name]} and its project permissions."
            )
        if response.status != 200:
            raise EnvironmentFailure(
                f"{vendor} models returned HTTP {response.status}. Check service availability."
            )
        body = json.loads(response.read(1_000_000))
        if not isinstance(body, dict) or not isinstance(body.get("data"), list):
            raise ValueError
    except (OSError, ValueError, http.client.HTTPException):
        raise EnvironmentFailure(
            f"Could not verify {vendor} API access. Check TLS, connectivity and service status."
        ) from None
    finally:
        conn.close()


def _current_login(expiry: object) -> bool:
    """Some clients still report the subscription tier after a time-limited login ends."""
    if expiry is None:
        return True  # older clients and sign-ins without a time limit
    now = datetime.now(UTC)
    if type(expiry) is int:
        millis = expiry if expiry >= 10**11 else expiry * 1000
        return now.timestamp() * 1000 < millis <= 253402300799999  # end of year 9999
    if isinstance(expiry, str):
        try:
            end = datetime.fromisoformat(expiry)
            return end.tzinfo is not None and now < end
        except ValueError:
            return False
    return False


def _subscription_status(name: str, stdout: str, stderr: str) -> bool:
    if name == "codex":
        return (stdout + stderr).strip() == "Logged in using ChatGPT"
    status = _claude_status(stdout)
    return (
        name == "claude"
        and status.get("authMethod") == "claude.ai"
        and not status.get("apiKeySource")
        and _current_login(status.get("loginExpiresAt"))
        and status.get("subscriptionType") in ("pro", "max", "team", "enterprise")
    )


def _claude_status(stdout: str, *, logged_in: bool = True) -> dict[str, Any]:
    try:
        status: Any = json.loads(stdout, object_pairs_hook=unique_fields)
    except (ValueError, RecursionError):
        return {}
    if (
        isinstance(status, dict)
        and status.get("loggedIn") is logged_in
        and status.get("apiProvider") == "firstParty"
    ):
        return status
    return {}


@dataclass(frozen=True)
class Client:
    name: str
    billing: str
    executable: Path
    home: Path
    reads: tuple[Path, ...]
    key: str = field(repr=False)

    @contextmanager
    def channel(
        self, *, status: bool
    ) -> Iterator[tuple[dict[str, str], list[str], tuple[int, ...]]]:
        """Only the selected native client receives a credential, never Git or the grader."""
        env = environment(self.home)
        user = pwd.getpwuid(os.getuid()).pw_name
        env.update(USER=user, LOGNAME=user, TMPDIR=str(self.home / "tmp"))
        if self.name == "claude":
            # --settings otherwise tries to create /tmp/claude-<uid>, outside this sandbox.
            env["CLAUDE_CODE_TMPDIR"] = env["TMPDIR"]
            env["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"] = "1"
            if self.billing == "api":
                env["CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST"] = "1"
                with pipe(self.key.encode()) as fd:
                    env["CLAUDE_CODE_API_KEY_FILE_DESCRIPTOR"] = str(fd)
                    yield env, [], (fd,)
            else:
                yield env, [], ()
            return

        # Keep Codex helpers outside TMPDIR and prevent Keychain or user configuration
        # from supplying an alternate account.
        env["CODEX_HOME"] = str(self.home / ".codex")
        method = "chatgpt" if self.billing == "subscription" else "api"
        config = [
            "-c",
            'cli_auth_credentials_store="file"',
            "-c",
            f'forced_login_method="{method}"',
        ]
        if self.billing == "api":
            if status:
                # login status reads file credentials. exec accepts a per-invocation key.
                link = self.home / ".codex/auth.json"
                with pipe(json.dumps({"OPENAI_API_KEY": self.key}).encode()) as fd:
                    link.symlink_to(f"/dev/fd/{fd}")
                    try:
                        yield env, config, (fd,)
                    finally:
                        link.unlink()
                return
            # No inheritance to Codex tools. Rebuild their environment from safe values.
            shell = ",".join(f"{k}={json.dumps(v)}" for k, v in env.items() if k != "CODEX_HOME")
            config += [
                "-c",
                'shell_environment_policy.inherit="none"',
                "-c",
                f"shell_environment_policy.set={{{shell}}}",
            ]
            env["CODEX_API_KEY"] = self.key
        yield env, config, ()

    def _local_status(self) -> ProcessResult:
        args = ["auth", "status", "--json"] if self.name == "claude" else ["login", "status"]
        # The same disposable home, grants and executable will be used at dispatch.
        # Even the client's own transport is unavailable to the local login command.
        rules = profile(self.home, self.home, live_reads=self.reads) + "(deny network*)"
        with self.channel(status=True) as (env, options, fds):
            result = ProcessRunner().run(
                [SANDBOX_EXEC, "-p", rules, str(self.executable), *options, *args],
                cwd=self.home,
                env=env,
                timeout_seconds=10,
                max_output_bytes=16_384,
                pass_fds=fds,
            )
        if result.timed_out:
            raise EnvironmentFailure(f"{self.name} status timed out. Check its local sign-in.")
        if result.stdout_truncated or result.stderr_truncated:
            raise EnvironmentFailure(f"{self.name} status output too large. Check the client.")
        if result.stderr.startswith("sandbox-exec:"):
            raise EnvironmentFailure(
                f"{self.name} status sandbox failed. Check macOS sandbox access."
            )
        return result

    def check(self, guard: Callable[[], None] | None = None) -> str:
        settings = self.home / ".claude.json"
        cold = self.name == "claude" and self.billing == "subscription" and not settings.exists()
        result = self._local_status()
        # On first use Claude Code can report logged out while initialising an empty
        # home. Confirm once in that same sandbox, still without network or inference.
        if cold and result.exit_code == 1 and settings.is_file() and not settings.is_symlink():
            first = _claude_status(result.stdout, logged_in=False)
            if (
                first
                and not first.get("apiKeySource")
                and first.get("authMethod") in ("none", None)
            ):
                if guard:
                    guard()
                result = self._local_status()
        out, err = result.stdout, result.stderr
        if self.billing == "subscription":
            if not result.ok or not _subscription_status(self.name, out, err):
                if self.name == "claude":
                    raise EnvironmentFailure(
                        "Claude subscription unverified. Unlock the login keychain and check "
                        "claude auth status. If signed out or expired, use claude auth login."
                    )
                raise EnvironmentFailure(
                    "Codex subscription unverified. Check codex login status for a ChatGPT sign-in."
                )
            if self.name == "claude":
                return (
                    "Claude Code verified a "
                    + str(_claude_status(out)["subscriptionType"]).title()
                    + " subscription."
                )
            return "Codex verified a ChatGPT sign-in."
        if self.name == "claude":
            status = _claude_status(out)
            ok = (
                status.get("authMethod") == "api_key"
                and status.get("apiKeySource") == KEYS[self.name]
                and not status.get("subscriptionType")
            )
        else:
            # Never expose even the masked key that Codex prints.
            lines = (out + err).strip().splitlines()
            ok = (
                bool(lines)
                and lines[0].startswith("API key configured - ")
                and lines[1:] in ([], ["Authentication is checked when you send a request."])
            )
        if not result.ok or not ok:
            raise EnvironmentFailure(
                f"{self.name} did not confirm API billing. Check the client and {KEYS[self.name]}."
            )
        return "API key selected."


def authenticate(
    name: str,
    home: Path,
    *,
    expected: dict[str, str],
    billing: dict[str, str],
    keys: dict[str, str],
    verify_api: bool = False,
    guard: Callable[[], None] | None = None,
) -> tuple[Client, str]:
    validate_billing(billing)
    executable, fingerprint = _binary(name)
    if expected.get(name) != fingerprint:
        raise EnvironmentFailure(f"{name} executable changed. Preview a fresh plan.")
    mode = billing[name]
    key = keys.get(name, "") if mode == "api" else ""
    if mode == "api" and not key:
        raise EnvironmentFailure(
            f"Set {KEYS[name]} securely for {name} API billing. No fallback was used."
        )
    reads: tuple[Path, ...] = (executable,)
    try:
        (home / "tmp").mkdir(mode=0o700)
        if name == "codex":
            (home / ".codex").mkdir(mode=0o700)
        if mode == "subscription":
            relative = Path(
                "Library/Keychains/login.keychain-db" if name == "claude" else ".codex/auth.json"
            )
            source = Path.home() / relative
            if not source.is_file() or source.resolve() != source:
                raise EnvironmentFailure(
                    "No macOS login keychain. Unlock it and check claude auth status."
                    if name == "claude"
                    else "A local Codex subscription sign-in is required. Check codex login status."
                )
            target = home / relative
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            target.symlink_to(source)
            reads += (source,)
        client = Client(name, mode, executable, home, reads, key)
        if guard:
            guard()
        message = client.check(guard)
        if mode == "api" and verify_api:
            if guard:
                guard()
            _check_api(name, key)
            message = "API key verified by the provider's model listing."
        return client, message
    except (OSError, ValueError, RuntimeError):
        raise EnvironmentFailure(
            f"{name} authentication setup failed. Check file permissions and the installed client."
        ) from None


def preflight(
    billing: dict[str, str],
    keys: dict[str, str],
    expected: dict[str, str] | None = None,
    guard: Callable[[], None] | None = None,
) -> dict[str, Any]:
    validate_billing(billing)
    results = {}
    for name in CLIENTS:
        if guard:
            guard()
        try:
            pinned = expected if expected is not None else {name: _binary(name)[1]}
            with tempfile.TemporaryDirectory() as tmp:
                _, message = authenticate(
                    name,
                    Path(tmp).resolve(),
                    expected=pinned,
                    billing=billing,
                    keys=keys,
                    verify_api=True,
                    guard=guard,
                )
            ok = True
        except EnvironmentFailure as exc:
            message, ok = str(exc), False
        except (OSError, ValueError):
            message, ok = f"Cannot prepare the {name} login check. Check temporary storage.", False
        results[name] = {"billing": billing[name], "ok": ok, "message": message}
    return {
        "ok": all(r["ok"] for r in results.values()),
        "inference_calls": 0,
        "providers": results,
    }
