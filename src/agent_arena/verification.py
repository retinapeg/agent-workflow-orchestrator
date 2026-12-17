"""Conservative diagnostics for repository checks. Only candidate evidence can pass a gate."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Observation:
    status: str
    detail: str
    output: str
    passed: int = 0
    blocked: str = ""
    connections: int | None = None
    truncated: bool = False


def _failed_tests(tool: str, check: Observation) -> dict[str, str] | None:
    """Compare complete node lists only. Totals, truncated tails and errors during
    collection do not identify which tests regressed. An error and an assertion in
    the same test are different outcomes.
    """
    if check.status == "PASS":
        return {}
    if check.truncated or not tool or check.blocked:
        return None
    text = re.sub(r"\x1b\[[0-9;]*m", "", check.output).strip()
    tail = text.rpartition("\n")[2].strip("= ")
    if tool == "pytest":
        if not re.fullmatch(r".+ in [\d.]+s(?: \([\d:]+\))?", tail):
            return None
        count = sum(int(n) for n in re.findall(r"\b(\d{1,9}) (?:failed|errors?)\b", tail))
        lines = re.findall(r"^(FAILED|ERROR) (.+)$", text, re.M)
        failures = {}
        for kind, failure in lines:
            name, _, diagnostic = failure.partition(" - ")
            failures[f"{kind} {name}"] = diagnostic
        # pytest also uses ' - ' inside parameter IDs. Never compare a cut-off ID.
        if any(
            "::" not in item or item.endswith("...") or item.count("[") != item.count("]")
            for item in failures
        ):
            return None
    else:
        if not tail.startswith("FAILED ("):
            return None
        count = sum(int(n) for n in re.findall(r"(?:failures|errors)=(\d{1,9})", tail))
        lines = re.findall(r"^(FAIL|ERROR): (.+)$", text, re.M)
        failures = {f"{kind} {s}": "" for kind, s in lines}
    return failures if count and count == len(lines) == len(failures) else None


def environment_issue(output: str) -> str:
    """Require concrete OS diagnostics, not a word like PermissionError in a test."""
    if re.search(r"(?m)^(?:sandbox-exec:|.*: No module named (?:pytest|unittest)$)", output):
        return "test runner could not start"
    if re.search(r"(?:PermissionError|OSError): \[Errno (?:1|13)\] ", output):
        if re.search(r"\.(?:bind|listen|connect)\(|socketserver\.py:", output):
            return "socket access was denied"
        return "access was denied"
    if re.search(r"OSError: \[Errno (?:48|98)\] Address already in use", output):
        return "the port is already in use"
    if re.search(r"OSError: \[Errno (?:24|28)\] (?:Too many open files|No space left)", output):
        return "a host resource was exhausted"
    return ""


def _missing_import(output: str) -> tuple[str, str] | None:
    paths = re.findall(r"^ERROR ([^:\n]+?\.py)(?: - .*)?$", output, re.M)
    modules = set(re.findall(r"ModuleNotFoundError: No module named '([^'\n]+)'", output))
    return (paths[0], modules.pop()) if len(paths) == len(modules) == 1 else None


def snapshot(tool: str, check: Observation) -> dict[str, Any]:
    """Keep the original evidence across retries and recovery, without storing test logs."""
    failures = _failed_tests(tool, check)
    return {
        "status": check.status,
        "detail": check.detail,
        "blocked": check.blocked,
        "issue": environment_issue(check.output) if check.status == "FAIL" else "",
        "failures": failures,
        "missing": list(_missing_import(check.output) or ()) if not check.truncated else [],
    }


def compare(
    tool: str, current: Observation, base: str, original: Observation | dict[str, Any] | None
) -> dict[str, Any]:
    """Explain baseline overlap without blessing red tests or claiming causation."""
    info: dict[str, Any] = {}
    blocked = current.blocked
    issue = environment_issue(current.output) if current.status == "FAIL" else ""
    if issue in {"test runner could not start", "a host resource was exhausted"}:
        blocked = blocked or issue
    if issue:
        info["environment"] = issue
    if isinstance(original, Observation):
        original = snapshot(tool, original)
    if original is not None:
        info["baseline"] = {
            "revision": base,
            "status": "UNKNOWN" if original["blocked"] else original["status"],
            "detail": original["detail"],
            **({"blocked": original["blocked"]} if original["blocked"] else {}),
        }
        before, after = original["failures"], _failed_tests(tool, current)
        shared = False
        if original["blocked"]:
            summary = f"the baseline was unavailable ({original['blocked']})"
            if current.status == "FAIL":
                blocked = blocked or summary
        elif before is not None and after is not None:
            common = before.keys() & after.keys()
            changed = {k for k in common if before[k] and after[k] and before[k] != after[k]}
            same = common - changed
            new, gone = after.keys() - before.keys(), before.keys() - after.keys()
            shared = bool(same)
            parts = []
            for key, group, description in (
                ("existing", same, "failed on both revisions"),
                ("changed", changed, "failed with different diagnostics"),
                ("new", new, "failed only on the candidate"),
                ("cleared", gone, "failed only on the baseline"),
            ):
                if group:
                    noun = "test" if len(group) == 1 else "tests"
                    parts.append(f"{len(group)} {noun} {description}")
                    info[key] = [name[:240] for name in sorted(group)[:20]]
            summary = ", ".join(parts) or "both passed"
            if current.status == "FAIL" and same and not new and not changed:
                blocked = blocked or "the same tests already fail on the original revision"
        elif original["status"] == "PASS":
            summary = "baseline passed, candidate failed"
        elif current.status == "PASS":
            summary = "baseline failed, candidate passed"
        else:
            summary = "baseline failed, exact test overlap unknown"
            if current.status == "FAIL" and not current.truncated:
                missing = _missing_import(current.output)
                if missing and list(missing) == original["missing"]:
                    blocked = f"both revisions could not import {missing[1]} during collection"
                if issue and issue == original["issue"]:
                    blocked = "access to the test environment needs investigation"
        info["comparison"] = f"Against {base[:8]} · {summary}"
        if shared and issue and issue == original["issue"]:
            blocked = f"{issue} on both revisions"
    if blocked:
        info["repair_blocked"] = blocked
    return info
