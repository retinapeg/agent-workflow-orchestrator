"""Conservative diagnostics for repository checks. Only candidate evidence can pass a gate."""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

SANDBOX_BLOCKED = "the check sandbox blocked access to "
SANDBOX_HELP = (
    "Point the blocked tests at a temporary folder or a local stand-in, "
    "or leave them out of the test command, then start again"
)
# How each runner lists a failing subtest, and a test file that it could not load.
_SUBTEST = {
    "pytest": re.compile(r"(?P<kind>SUBFAILED)(?P<label>.*[\])]) (?P<test>\S.*)"),
    "unittest": re.compile(r"(?P<kind>FAIL|ERROR) (?P<test>\S+ \([^()]*\))(?: (?P<label>.+))"),
}
_UNLOADED = {
    "pytest": r"^ERROR ([^:]+?\.py)(?: - .+)?$",
    "unittest": r"^ERROR: (\S+) \(unittest\.loader\._FailedTest",
    "node": r"^✖ (\S+\.[cm]?[jt]sx?) \([\d.]+ms\)$",
}
# A class or module that could not start hides its tests. It is not a test itself.
_FIXTURE = re.compile(r"(?:setUp|tearDown)(?:Class|Module) \(")
# Where each runner starts its report on one failing test, with that test's name.
_REPORTS = (
    r"(?m)^_+ (?!_ )(?:ERROR (?:at \w+ of|collecting) )?(.+?) _+$",  # pytest
    r"(?m)^={70}\n(?:ERROR|FAIL): (\S+).*$",  # unittest
    r"(?m)^✖ (.+?) \([\d.]+ms\)$",  # node
)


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
    # Tests that passed and files that loaded, named as in pytest's summary. None if not recorded.
    passes: frozenset[str] | None = None
    issue: str = ""  # what the environment refused, when that is why the check failed
    refused: tuple[str, ...] = ()  # the tests that needed what was refused


@dataclass(frozen=True)
class TestTotals:
    passed: int
    excluded: int
    failed: int


def _listed_failures(tool: str, text: str) -> list[tuple[str, str]]:
    """Each failure that a runner lists, as 'KIND test' with its diagnostic.

    A subtest is part of a test. Its label joins the kind, so that the test keeps one name.
    """
    if tool == "pytest":  # above this heading, "ERROR    app:web.py:9 ..." is the app's own log
        text = re.split(r"(?m)^=+ short test summary info =+$", text)[-1]
    rows = []
    listed = (
        r"^(?:FAIL|ERROR): .+$" if tool == "unittest" else r"^(?:FAILED |ERROR |SUBFAILED\W).+$"
    )
    for line in re.findall(listed, text, re.M):
        if tool == "unittest":
            failure, diagnostic = line.replace(": ", " ", 1), ""
        else:
            failure, _, diagnostic = line.partition(" - ")
        if part := _SUBTEST[tool].fullmatch(failure):
            label = re.sub(r"\s", "\u00a0", part["label"])
            failure = f"{part['kind']}{label} {part['test']}"
        rows.append((failure, diagnostic))
    return rows


def _test(failure: str) -> str:
    return failure.partition(" ")[2]


def native_totals(runner: str, output: str) -> TestTotals | None:
    """Read complete runner summaries, including a red baseline's executed tests.

    A test counts once, however many of its subtests fail.
    """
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
        rows = _listed_failures(runner, text)
        if failed and failed == len(rows):
            tests = {_test(failure) for failure, _ in rows}
            passed += failed - sum(not _FIXTURE.match(test) for test in tests)
            failed = len(tests)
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
            r"(\d{1,9}) (passed|failed|errors?|skipped|xfailed|xpassed|deselected|warnings?|"
            r"subtests \w+|reruns?)",
            item,
        )
        if not outcome:
            return None
        if outcome[2] == "passed":
            passed += int(outcome[1])
        elif outcome[2] in {"skipped", "deselected"}:
            skipped += int(outcome[1])
        elif outcome[2] in {"failed", "error", "errors"}:
            failed += int(outcome[1])
    rows = _listed_failures(runner, text)
    if failed == len(rows):
        parts = [_test(failure) for failure, _ in rows if failure.startswith("SUBFAILED")]
        # pytest can call a test passed although one of its subtests failed.
        hidden = set(parts) - {_test(f) for f, _ in rows if not f.startswith("SUBFAILED")}
        passed, failed = passed - len(hidden), failed - len(parts) + len(hidden)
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
        # pytest also uses ' - ' inside parameter IDs. Never compare a cut-off ID.
        if any(
            "::" not in item or item.endswith("...") or item.count("[") != item.count("]")
            for item, _ in _listed_failures(tool, text)
        ):
            return None
    else:
        if not tail.startswith("FAILED (") or re.search(
            r"^ImportError: Failed to import test module: ", text, re.M
        ):
            return None
        count = sum(int(n) for n in re.findall(r"(?:failures|errors)=(\d{1,9})", tail))
    rows = _listed_failures(tool, text)
    failures = dict(rows)
    if not count or not count == len(rows) == len(failures):
        return None
    # The subtests that failed are listed themselves. Their test adds nothing to that.
    return {k: v for k, v in failures.items() if not re.match(r"contains \d+ failed subtest", v)}


def _unloaded(tool: str, check: Observation) -> frozenset[str]:
    """Test files that the runner could not even load. They hide the tests inside them."""
    if check.status == "PASS" or check.truncated or check.blocked:
        return frozenset()
    text = re.sub(r"\x1b\[[0-9;]*m", "", check.output)
    return frozenset(re.findall(_UNLOADED[tool or "node"], text, re.M))


def _listed(names: Sequence[str]) -> str:
    shown = [*names[:2], f"{len(names) - 2} more"][: min(len(names), 3)]
    return " and ".join(part for part in (", ".join(shown[:-1]), shown[-1]) if part)


# Lines that show what a test compared, not what stopped it.
_COMPARED = re.compile(
    r"(?:E\s+)?[-+?] |E\s+assert |\s*[-+] |\s*(?:expected|actual): |.*AssertionError"
)


def _refused(evidence: str, allowed: Sequence[Path], code: int = 1) -> str:
    """What one failing test was refused, or nothing when its own code failed.

    The sandbox refuses a path outside `allowed`, a program, a socket call or a name lookup.
    An error that Python code raised by hand proves nothing. A closed file has code 13.
    """
    statement = ""
    for line in evidence.splitlines():
        if re.match(r'>|  File "|\S+:\d+: in ', line):
            statement = ""
        statement += line + "\n"
        by_hand = re.search(r"\braise (?!child_exception_type\b)", statement)
        if code != 1:
            closed = re.match(rf"(?:E\s+)?PermissionError: \[Errno {code}\] .*'([^']+)'", line)
            if closed and not by_hand and (place := _outside(closed[1], allowed)):
                return place
            continue
        # A test can play a lost network itself. Node's own lookup fails inside node:dns.
        if not by_hand and (
            re.match(r"(?:E\s+)?socket\.gaierror: |.*\b(?:listen|connect) EPERM\b", line)
            or "Could not resolve host" in line
            or ("getaddrinfo ENOTFOUND" in line and "node:dns" in evidence)
        ):
            return "the network"
        if not by_hand and re.match(
            r"(?:E\s+)?\S*OperationalError: .*(?:unable to open|readonly) database", line
        ):  # SQLite never names the file
            for path in re.findall(r"""['"](?:sqlite:///)?(/[^'"\s]+)['"]""", evidence):
                if place := _outside(path, allowed):
                    return place
        error = re.match(r"(?:E\s+)?(?:PermissionError|OSError): \[Errno 1\] ", line)
        if not error and (
            _COMPARED.match(line)
            or not re.search(r": Operation not permitted$|\bEPERM: operation not permitted, ", line)
        ):
            continue
        paths = [p for p in re.split(r"\s*['\":]+\s*", line) if p.startswith(("/", "../"))]
        if error and not paths:
            if "team_check_loopback.py" in evidence or re.search(
                r"\.(?:bind|connect|listen|sendto|sendmsg)\(|bind on address", statement
            ):
                return "the network"
            if "child_exception_type" in statement and (name := re.search(r"'([^']+)'$", line)):
                return f"the program {name[1]}"
        elif not (error and by_hand):
            for path in reversed(paths if error else paths[-1:]):
                if place := _outside(path, allowed):
                    return place
    return ""


def _outside(path: str, allowed: Sequence[Path]) -> str:
    """The path as he would write it, or nothing when a check may use it."""
    full = Path(os.path.realpath(allowed[0] / path))
    if any(full.is_relative_to(folder.resolve()) for folder in allowed):
        return ""
    home = str(Path.home())
    return "~" + path[len(home) :] if path.startswith(home + "/") else path


def _refusals(
    output: str, allowed: Sequence[Path], code: int = 1
) -> tuple[dict[str, list[str]], int]:
    """Judge each failing test by the error that ended it, never by a log it printed.

    Returns what was refused with the tests that needed it, and how many tests failed otherwise.
    """
    text = re.sub(r"\x1b\[[0-9;]*m", "", output).rpartition("\n✖ failing tests:\n")[2]
    parts: list[str] = next(
        (found for report in _REPORTS if len(found := re.split(report, text)) > 1), ["", "", text]
    )
    blocked: dict[str, list[str]] = {}
    others = 0
    for name, body in zip(parts[1::2], parts[2::2], strict=True):
        own, *printed = re.split(r"(?m)^(?:-+ Captured .+|Std(?:out|err):|={3,}.*)$", body)
        if name and "CalledProcessError" not in own:
            printed = []
        if place := _refused("\n".join([own, *printed]), allowed, code):
            blocked.setdefault(place, []).append(name)
        elif own.strip():
            others += 1
    return blocked, others


def environment_issue(output: str, allowed: Sequence[Path] = ()) -> str:
    """Require concrete OS diagnostics, not a word like PermissionError in a test.

    `allowed` holds the folders a sandboxed check may write to, its own checkout first.
    """
    if re.search(r"(?m)^(?:sandbox-exec:|.*: No module named (?:pytest|unittest)$)", output):
        return "test runner could not start"
    for code, issue in ((1, SANDBOX_BLOCKED), (13, "access was denied to ")):
        refused, others = _refusals(output, allowed, code) if allowed else ({}, 0)
        if refused:
            places = [f"{p} ({_listed(names)})" if names[0] else p for p, names in refused.items()]
            rest = f", while {others} other test{'s' * (others > 1)} failed for another reason"
            return issue + _listed(places) + (rest if others else "")
    # Without a traceback (`--tb=no`) nothing tells a refusal from a defect, so stop as before.
    judged = allowed and re.search(r"(?m)^(?:E  |\s*Traceback )", output)
    if not judged and re.search(r"(?:PermissionError|OSError): \[Errno (?:1|13)\] ", output):
        if re.search(r"\.(?:bind|listen|connect)\(|socketserver\.py:", output):
            return "socket access was denied"
        return "access was denied"
    if re.search(r"OSError: \[Errno (?:48|98)\] Address already in use", output):
        return "the port is already in use"
    if re.search(r"OSError: \[Errno (?:24|28)\] (?:Too many open files|No space left)", output):
        return "a host resource was exhausted"
    return ""


def refused_tests(output: str, allowed: Sequence[Path]) -> tuple[str, ...]:
    """The failing tests that needed something which the sandbox or the system refused."""
    for code in (1, 13):
        blocked, _ = _refusals(output, allowed, code)
        if names := [name for names in blocked.values() for name in names if name]:
            return tuple(names)
    return ()


def partly_blocked(issue: str) -> bool:
    """Whether other tests failed by themselves. A repair can still make those pass."""
    return issue.endswith(" failed for another reason")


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


def _totals(tool: str, check: Observation) -> TestTotals | None:
    if check.excluded is not None:
        return TestTotals(check.passed, check.excluded, check.failed)
    return None if check.truncated else native_totals(tool, check.output)


def recorded_totals(record: Mapping[str, Any]) -> TestTotals | None:
    passed, excluded = record.get("passed_tests"), record.get("excluded_tests")
    failed = record.get("failed_tests", 0)
    if type(passed) is not int or type(excluded) is not int or type(failed) is not int:
        return None
    return TestTotals(passed, excluded, failed)


def named(tests: Collection[str], limit: int = 3) -> str:
    """Name a few tests in a sentence. Outcome labels are for comparison only."""
    names = sorted({test.partition(" ")[2] or test for test in tests})
    more = f" and {len(names) - limit} more" if len(names) > limit else ""
    return ", ".join(names[:limit]) + more


def counted(
    tests: Collection[str] | int, one: str = "", several: str = "", *, what: str = "test"
) -> str:
    """'1 test still fails', '5 tests still fail'."""
    count = tests if isinstance(tests, int) else len({t.partition(" ")[2] or t for t in tests})
    return f"{count} {what}{'' if count == 1 else 's'}" + (
        f" {one if count == 1 else several or one}" if one else ""
    )


def _old(related: bool) -> str:
    if related:
        return "This change made none of them pass"
    return "Fixing old failures is not part of this request"


def still_unloaded(now: Mapping[str, Any], start: Mapping[str, Any]) -> str:
    """Why test files that could not be loaded at the start, and still cannot, end a run."""
    files = [f"ERROR {f}" for f in now.get("unloaded", ()) if f in start.get("unloaded", ())]
    if not files:
        return ""
    return (
        f"{counted(files, 'that still cannot be loaded', what='test file')} already failed "
        f"before this run ({named(files)}). {_old(start.get('scope') == 'related')}"
    )


def _runs(file: str, passes: Collection[str], edited: Collection[str]) -> bool:
    """Whether a test file runs again. It may skip its own tests, unless someone changed it."""
    return (file in passes and file not in edited) or any(
        name.startswith(f"{file}::") for name in passes
    )


def _absent(names: Collection[str], what: str, why: str) -> str:
    run = "runs" if len({_test(name) for name in names}) == 1 else "run"
    return (
        f"{counted(names, what=what)} that {why} no longer {run} ({named(names)}). "
        "A missing test does not count as fixed"
    )


@dataclass(frozen=True)
class Shift:
    """How the failing tests moved between two runs of the same command."""

    same: frozenset[str]
    changed: frozenset[str]
    new: frozenset[str]
    cleared: frozenset[str]
    lost: frozenset[str]
    eased: frozenset[str]  # of a test that still fails, but in fewer ways than before


def _shift(
    before: dict[str, str],
    after: dict[str, str],
    prior: TestTotals | None,
    now: TestTotals | None,
    passes: frozenset[str] | None,
) -> Shift:
    """A failure is cleared only if that same test ran again and passed.

    Deleting, renaming, skipping or no longer collecting it loses the evidence instead.
    Without a list of passes, the totals have to account for every failure that is gone.
    Without totals either, nothing shows that a test is missing.
    """
    common = before.keys() & after.keys()
    changed = {k for k in common if before[k] and after[k] and before[k] != after[k]}
    failed_before, failing = {_test(k) for k in before}, {_test(k) for k in after}
    # An error and an assertion in the same test are different outcomes, not two tests.
    changed |= {k for k in after.keys() - common if _test(k) in failed_before}
    new = {k for k in after if _test(k) not in failed_before}
    gone = {k for k in before if _test(k) not in failing}
    worse = {_test(k) for k in after.keys() - common}
    eased = {k for k in before.keys() - common if _test(k) in failing - worse}
    lost: set[str] = set()
    if passes is not None:
        lost = {k for k in gone if _test(k) not in passes}
    elif prior and now:
        ran = now.passed + len({_test(k) for k in new})
        if ran < prior.passed + len({_test(k) for k in gone}) or now.excluded > prior.excluded:
            lost = gone
    groups = (common - changed, changed, new, gone - lost, lost, eased)
    return Shift(*(frozenset(group) for group in groups))


def _opened(
    tool: str,
    current: Observation,
    before: Mapping[str, Any],
    was: TestTotals | None,
    now: TestTotals | None,
) -> set[str]:
    """Test files that could not be loaded before and can be now."""
    opened = set(before.get("unloaded", ())) - _unloaded(tool, current)
    if current.passes is not None:
        return opened & current.passes
    # Without that list, fewer tests can mean that the file is gone.
    ran = was and now and now.passed + now.failed >= was.passed + was.failed
    return opened if ran else set()


# What a command prints anew each time, whether or not anything changed.
_EVERY_TIME = re.compile(
    r"\x1b\[[0-9;]*m|\b0x[0-9a-fA-F]+|(?:/private)?/(?:var/folders|tmp)/\S+"
    r"|\b\d{1,4}[-/]\d\d[-/]\d\d\b|\b\d\d?:\d\d(?::\d\d)?(?:[.,]\d+)?\b|\bduration_ms [\d.]+"
    r"|\b\d+(?:\.\d+)?\s?(?:ms|µs|us|ns|s|secs?|seconds?)\b"
)


def _printed(check: Observation) -> str:
    """A short mark of what a failing command said, to tell whether a repair changed it."""
    text = " ".join(_EVERY_TIME.sub("", check.output).split())
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _cleared_by_totals(prior: TestTotals | None, now: TestTotals | None) -> int:
    """How many failures the counts show as passing. A smaller suite shows none."""
    if not prior or not now or now.excluded > prior.excluded:
        return 0
    fixed = prior.failed - now.failed
    return fixed if fixed > 0 and now.passed >= prior.passed + fixed else 0


def since_repair(
    tool: str, current: Observation, before: Mapping[str, Any], info: Mapping[str, Any]
) -> dict[str, Any]:
    """What one repair changed in one check, against the attempt before it.

    ``info`` is the comparison with the original revision. It decides when the previous
    attempt named no tests, for example because it could not be collected.
    """
    old, new = before.get("failures"), _failed_tests(tool, current)
    was, now = recorded_totals(before), _totals(tool, current)
    cleared, passing = 0, 0
    broke: Collection[str] = []
    lost: Collection[str] = []
    if new is not None and old is not None:
        move = _shift(old, new, was, now, current.passes)
        cleared, broke, lost = len(move.cleared) + len(move.eased), move.new, move.lost
        passing = len({_test(k) for k in move.cleared if not _FIXTURE.match(_test(k))})
    elif new is not None and any(info.get(key) for key in ("existing", "changed", "cleared")):
        cleared = len(info.get("cleared", []))
        broke, lost = info.get("new", []), info.get("lost", [])
    else:
        cleared = _cleared_by_totals(was, now)
    if was and now and now.passed >= was.passed + passing:
        broke = []  # every test that passed still does: these failures were hidden before
    shut, still = set(before.get("unloaded", ())), _unloaded(tool, current)
    opened = _opened(tool, current, before, was, now)
    if current.status == "PASS" and before.get("status") == "FAIL":
        cleared = max(cleared, 1)  # a command that names no tests can still turn green
    moved: dict[str, Any] = {
        "cleared": max(cleared, len(opened)),
        "broke": sorted(broke)[:20],
        "lost": [] if _stopped_early(current) else sorted(lost)[:20],
    }
    if current.status == "FAIL" and before.get("printed") and new is None and not (now or still):
        # Nothing names or counts the tests here. A repair that changed what the command says
        # may be progress, and the approved number of repairs still ends it.
        moved["changed_output"] = _printed(current) != before["printed"]
    if closed := sorted(still - shut):
        moved["unloaded"] = closed[:20]
    elif new is None and before.get("status") == "PASS" and current.status == "FAIL":
        moved["red"] = True
    return moved


def _stopped_early(check: Observation) -> bool:
    """With -x or --maxfail the other tests did not run. They are not missing."""
    return bool(re.search(r"(?m)^!+ (?:\S+ )?stopping after \d+ failures? !+$", check.output))


def attempt_of(check: Mapping[str, Any]) -> dict[str, Any]:
    """What the next attempt is compared with, from a check result or its logged event."""
    keys = "status revision failures unloaded failed_tests passed_tests excluded_tests starting"
    keys += " since_repair repair_blocked printed evidence_lost cleared blocked_tests environment"
    record = {key: check[key] for key in keys.split() if key in check}
    if check["status"] == "PASS":
        record["failures"] = {}
    if record.get("repair_blocked"):
        record["ran_at_start"] = check.get("baseline", {}).get("status") in ("PASS", "FAIL")
    return record


def stalled(attempts: Mapping[str, Mapping[str, Any]]) -> str:
    """Why another repair must not start. Empty after progress, or before any repair.

    Progress is that some failing tests now pass and nothing new broke.
    """
    moves = [one["since_repair"] for one in attempts.values() if "since_repair" in one]
    if broke := [test for move in moves for test in move["broke"]]:
        return f"the last repair broke {counted(broke)} ({named(broke)})"
    if files := [f"ERROR {file}" for move in moves for file in move.get("unloaded", [])]:
        return f"the last repair broke {counted(files, what='test file')} ({named(files)})"
    if red := [name for name, one in attempts.items() if one.get("since_repair", {}).get("red")]:
        return f"the last repair broke the {' and '.join(red)} check{'s' * (len(red) > 1)}"
    if lost := [test for move in moves for test in move["lost"]]:
        return f"after the last repair {counted(lost)} no longer ran ({named(lost)})"
    if moves and not any(move["cleared"] or move.get("changed_output") for move in moves):
        if all("changed_output" in move for move in moves):
            return "the last repair did not change its output"
        return "the last repair fixed none of them"
    return ""


def remaining(attempts: Mapping[str, Mapping[str, Any]]) -> tuple[str, str]:
    """What still fails, and how far the failures from the start have come."""
    tests: set[str] = set()
    files: set[str] = set()
    unnamed, other = 0, []
    for name, one in attempts.items():
        if one["status"] == "PASS":
            continue
        if one.get("failures"):
            tests |= {_test(failure) for failure in one["failures"]}
        elif one.get("unloaded"):
            files |= {f"ERROR {file}" for file in one["unloaded"]}
        elif one.get("failed_tests"):
            unnamed += one["failed_tests"]
        else:
            other.append(name)
    left = []
    if tests or unnamed:
        left.append(counted(len(tests) + unnamed, "still fails", "still fail"))
    if tests:
        left[-1] += f" ({named({'FAILED ' + test for test in tests})})"
    if files:
        left.append(
            counted(files, "still cannot be loaded", what="test file") + f" ({named(files)})"
        )
    if len(other) == 1:
        left.append(f"the {other[0]} check still fails")
    elif other:
        left.append(f"the {', '.join(other[:-1])} and {other[-1]} checks still fail")
    starts = [one["starting"] for one in attempts.values() if "starting" in one]
    failed, cleared = (sum(one[key] for one in starts) for key in ("failed", "cleared"))
    progress = ""
    if failed > 1:
        progress = f"{cleared or 'None'} of the {failed} tests that failed at the start now pass"
    return " and ".join(left), progress


def snapshot(tool: str, check: Observation) -> dict[str, Any]:
    """Keep the original evidence across retries and recovery, without storing test logs."""
    failures = _failed_tests(tool, check)
    counts = _totals(tool, check)
    return {
        "status": check.status,
        "detail": check.detail,
        "blocked": check.blocked,
        "issue": check.issue,
        "failures": failures,
        **({"unloaded": sorted(files)[:200]} if (files := _unloaded(tool, check)) else {}),
        **(
            {"printed": _printed(check)}
            if check.status == "FAIL" and failures is None and not (counts or files)
            else {}
        ),
        **({"failed_tests": counts.failed} if counts and counts.failed else {}),
        **({"passed_tests": counts.passed, "excluded_tests": counts.excluded} if counts else {}),
        **({"blocked_tests": sorted(check.refused)} if partly_blocked(check.issue) else {}),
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
    related: bool = False,
    edited: Collection[str] = (),
) -> dict[str, Any]:
    """Explain baseline overlap without blessing red tests or claiming causation.

    ``targeted`` means the approved request covers the failures at the start. Then what is
    left of them is work to finish, and one that vanished instead of passing is lost evidence.
    ``related`` requests repair one thing. They cover those failures once some of them pass.
    ``edited`` names the test files that could not be loaded and were changed since the start.
    """
    info: dict[str, Any] = {}
    if current.excluded is not None:
        info["excluded_tests"] = current.excluded
    blocked = current.blocked
    issue = current.issue
    if partly_blocked(issue):
        # The tests that can run are still worth repairing. The check itself stays red.
        info["partly_blocked"], info["blocked_tests"] = issue, sorted(current.refused)
        issue = ""
    if issue in {
        "test runner could not start",
        "a host resource was exhausted",
    } or issue.startswith(SANDBOX_BLOCKED):
        blocked = blocked or issue
    if issue:
        info["environment"] = issue
    if isinstance(original, Observation):
        original = snapshot(tool, original)
    if original is not None and partly_blocked(original["issue"]):
        original = {**original, "issue": ""}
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
        # A file that could not be loaded counts as one failure. Judge it by its name instead.
        shut = original.get("unloaded", ()) if current.passes is not None else ()
        absent = [f for f in shut if not _runs(f, current.passes or (), edited)]
        running = len(shut) - len(absent)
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
            and current.passed < prior_passes + prior_failures - running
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
            move = _shift(
                before,
                after,
                recorded_totals(original),
                _totals(tool, current),
                current.passes,
            )
            if _stopped_early(current):
                move = replace(move, lost=frozenset())
            shared = bool(move.same)
            if before:
                info["starting"] = {
                    "failed": len({test.partition(" ")[2] for test in before}),
                    "cleared": len({test.partition(" ")[2] for test in move.cleared}),
                }
            covered = targeted or (
                related
                and bool(move.lost if current.status == "PASS" else move.cleared and not move.new)
            )
            parts = []
            for key, group, description in (
                ("existing", move.same, "failed on both revisions"),
                ("changed", move.changed, "failed with different diagnostics"),
                ("new", move.new, "failed only on the candidate"),
                ("cleared", move.cleared, "failed at the start and now pass"),
                ("lost", move.lost, "failed at the start and did not run again"),
            ):
                if group:
                    noun = "test" if len(group) == 1 else "tests"
                    parts.append(f"{len(group)} {noun} {description}")
                    info[key] = [name[:240] for name in sorted(group)[:20]]
            summary = ", ".join(parts) or "both passed"
            if covered and move.lost:
                info["evidence_lost"] = True
                blocked = blocked or _absent(move.lost, "test", "failed at the start")
            elif current.status == "FAIL" and covered and (move.same or move.changed):
                if not (blocked or issue or original["issue"]):
                    info["targeted_failure"] = True
            elif current.status == "FAIL" and move.same and not move.new and not move.changed:
                blocked = blocked or (
                    f"{counted(move.same, 'that still fails', 'that still fail')} already failed "
                    f"before this run ({named(move.same)}). {_old(related)}"
                )
        elif original["status"] == "PASS":
            summary = "baseline passed, candidate failed"
        elif current.status == "PASS":
            summary = "baseline failed, candidate passed"
            was, now = recorded_totals(original), _totals(tool, current)
            if was and was.failed:
                info["starting"] = {"failed": was.failed, "cleared": was.failed}
            if absent and (targeted or related):
                info["evidence_lost"] = True
                why = "could not be loaded at the start"
                blocked = blocked or _absent([f"ERROR {f}" for f in absent], "test file", why)
            elif targeted and was and now and now.passed < was.passed + was.failed - running:
                info["evidence_lost"] = True
                blocked = blocked or (
                    f"{was.passed + was.failed} tests ran at the start and only {now.passed} pass "
                    "now. A missing test does not count as fixed"
                )
        else:
            summary = "baseline failed, exact test overlap unknown"
            was, now = recorded_totals(original), _totals(tool, current)
            cleared = _cleared_by_totals(was, now)
            if was and now and was.failed and now.failed:
                summary += f", {was.failed} failed before and {now.failed} fail now"
                if not original.get("unloaded"):  # those are files, and tests are still hidden
                    info["starting"] = {"failed": was.failed, "cleared": cleared}
            fixed = cleared or _opened(tool, current, original, was, now)
            if (targeted or related and fixed) and not (blocked or issue or original["issue"]):
                info["targeted_failure"] = True
            if current.status == "FAIL" and not current.truncated:
                missing = _missing_import(current.output)
                if missing and list(missing) == original["missing"]:
                    blocked = f"both revisions could not import {missing[1]} during collection"
                if issue and issue == original["issue"]:
                    blocked = blocked or "access to the test environment needs investigation"
        info["comparison"] = f"Against {base[:8]} · {summary}"
        if shared and issue and issue == original["issue"] and issue != blocked:
            blocked = f"{issue} on both revisions"
    if blocked:
        help = f". {SANDBOX_HELP}" if blocked.startswith(SANDBOX_BLOCKED) else ""
        info["repair_blocked"] = blocked + help
        info.pop("targeted_failure", None)
    return info
