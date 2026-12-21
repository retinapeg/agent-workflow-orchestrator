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
    excluded: int | None = None
    failed: int = 0


@dataclass(frozen=True)
class TestTotals:
    passed: int
    excluded: int
    failed: int


def native_totals(runner: str, output: str) -> TestTotals | None:
    """Read complete runner summaries, including a red baseline's executed tests."""
    text = re.sub(r"\x1b\[[0-9;]*m", "", output).strip()
    if runner == "node":
        # A package script may chain several Node invocations. Every suite
        # must contribute a real execution. Do not let an empty one disappear.
        counts = re.findall(
            r"^(?:ℹ|#) tests (\d{1,9})\n(?:ℹ|#) suites \d+\n(?:ℹ|#) pass (\d{1,9})\n"
            r"(?:ℹ|#) fail (\d{1,9})\n(?:ℹ|#) cancelled (\d{1,9})\n(?:ℹ|#) skipped (\d{1,9})\n"
            r"(?:ℹ|#) todo (\d{1,9})\n(?:ℹ|#) duration_ms [\d.]+$",
            text,
            re.M,
        )
        if not counts or len(counts) != len(re.findall(r"^(?:ℹ|#) tests \d+$", text, re.M)):
            return None
        passed = skipped = failed = 0
        for row in counts:
            total, ok, red, cancelled, omit, todo = map(int, row)
            if cancelled or total != ok + red + omit + todo or (len(counts) > 1 and ok + red == 0):
                return None
            passed += ok
            skipped += omit
            failed += red
        return TestTotals(passed, skipped, failed)
    if runner == "unittest":
        match = re.search(
            r"^Ran (\d{1,9}) tests? in [\d.]+s\s+(OK|FAILED)(?: \(([^)]*)\))?\Z", text, re.M
        )
        if not match:
            return None
        passed, skipped, failed = int(match[1]), 0, 0
        for item in match[3].split(", ") if match[3] else []:
            count = re.fullmatch(r"(skipped|expected failures|failures|errors)=(\d{1,9})", item)
            if not count:
                return None
            passed -= int(count[2])
            if count[1] == "skipped":
                skipped += int(count[2])
            elif count[1] in {"failures", "errors"}:
                failed += int(count[2])
        if passed < 0 or bool(failed) != (match[2] == "FAILED"):
            return None
        return TestTotals(passed, skipped, failed)
    if runner != "pytest":
        return None
    tail = text.rpartition("\n")[2].strip("= ")
    summary = re.fullmatch(r"(.+) in [\d.]+s(?: \([\d:]+\))?", tail)
    if not summary:
        return None
    passed = skipped = failed = 0
    for item in summary[1].split(", "):
        outcome = re.fullmatch(
            r"(\d{1,9}) (passed|failed|errors?|skipped|xfailed|xpassed|deselected|warnings?)", item
        )
        if not outcome:
            return None
        if outcome[2] == "passed":
            passed += int(outcome[1])
        elif outcome[2] in {"skipped", "deselected"}:
            skipped += int(outcome[1])
        elif outcome[2] in {"failed", "error", "errors"}:
            failed += int(outcome[1])
    return TestTotals(passed, skipped, failed)


def native_counts(runner: str, output: str) -> tuple[int, int | None]:
    """Only a summary without failures can confirm positive gate evidence."""
    counts = native_totals(runner, output)
    return (counts.passed, counts.excluded) if counts and not counts.failed else (0, None)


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
        if not tail.startswith("FAILED (") or re.search(
            r"^ImportError: Failed to import test module: ", text, re.M
        ):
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
    """Pair missing dependencies with collection errors, never unrelated test failures."""
    missing: set[tuple[str, str]] = set()
    path = ""
    for line in re.sub(r"\x1b\[[0-9;]*m", "", output).splitlines():
        if header := re.match(r"^_+ ERROR collecting (.+?\.py) _+$", line):
            path = header[1]
        elif failure := re.match(r"^ImportError: Failed to import test module: (.+)$", line):
            path = failure[1]
        elif summary := re.match(r"^ERROR ([^:]+?\.py) - (.+)$", line):
            path, line = summary.groups()
        elif line.startswith(("===", "___", "ERROR", "FAIL")):
            path = ""
        if path and (
            exc := re.match(r"(?:E\s+)?ModuleNotFoundError: No module named '([^']+)'", line)
        ):
            missing.add((path, exc[1]))
            path = ""
    if not missing:
        return None
    modules = sorted({module for _, module in missing})
    # Retain the original single-dependency snapshot shape for saved runs.
    keys = [path if len(modules) == 1 else f"{path}: {name}" for path, name in sorted(missing)]
    return "\n".join(keys), ", ".join(modules)


def snapshot(tool: str, check: Observation) -> dict[str, Any]:
    """Keep the original evidence across retries and recovery, without storing test logs."""
    failures = _failed_tests(tool, check)
    return {
        "status": check.status,
        "detail": check.detail,
        "blocked": check.blocked,
        "issue": environment_issue(check.output) if check.status == "FAIL" else "",
        "failures": failures,
        **({"failed_tests": check.failed} if check.failed else {}),
        **(
            {"passed_tests": check.passed, "excluded_tests": check.excluded}
            if check.excluded is not None
            else {}
        ),
        "missing": list(_missing_import(check.output) or ())
        if check.status == "FAIL" and not check.truncated
        else [],
    }


def compare(
    tool: str,
    current: Observation,
    base: str,
    original: Observation | dict[str, Any] | None,
    *,
    targeted: bool = False,
) -> dict[str, Any]:
    """Explain baseline overlap without blessing red tests or claiming causation."""
    info: dict[str, Any] = {}
    if current.excluded is not None:
        info["excluded_tests"] = current.excluded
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
            **{
                k: original[k]
                for k in ("passed_tests", "excluded_tests", "failed_tests")
                if k in original
            },
            **({"blocked": original["blocked"]} if original["blocked"] else {}),
        }
        prior_passes, prior_exclusions = (
            original.get("passed_tests"),
            original.get("excluded_tests"),
        )
        prior_failures = original.get("failed_tests", 0)
        before, after = original["failures"], _failed_tests(tool, current)
        shared = False
        if original["blocked"]:
            summary = f"the baseline was unavailable ({original['blocked']})"
            if current.status == "FAIL":
                blocked = blocked or summary
        elif (
            current.status == "PASS"
            and type(prior_failures) is int
            and type(prior_passes) is int
            and type(prior_exclusions) is int
            and current.excluded is not None
            and current.passed < prior_passes + prior_failures
            and current.excluded > prior_exclusions
        ):
            # Regrouping cases or adding an optional test alone is inconclusive.
            # Report the lost evidence without guessing which test or code caused it.
            summary = (
                f"unverified · previously {prior_passes} passed and {prior_failures} failed, "
                f"now {current.passed} passed, "
                f"skipped or deselected rose from {prior_exclusions} to {current.excluded}"
            )
            info["evidence_lost"] = True
            blocked = "fewer tests ran and more were skipped or deselected. Check test discovery"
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
                if targeted and not (
                    gone or blocked or issue or original["issue"] or current.truncated
                ):
                    info["targeted_failure"] = True
                else:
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
