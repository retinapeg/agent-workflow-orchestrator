"""``team build`` and ``team queue``: keep an agent working until the checks pass.

The failure this exists to prevent: an agent left running overnight either stops to ask for
permission, or runs with everything allowed and declares itself done without doing the job.

So here the agent cannot ask and does not decide when it is finished:

- It works unattended (no approval prompts) in a separate Git worktree on a new branch. Your
  checked-out files are never touched and nothing is pushed.
- The harness checks the baseline before dispatch in the macOS sandbox and each candidate.
- Only actionable failures return to the builder, up to ``--rounds``.
- Every round is committed on the branch, so a run that stops half way keeps its progress.

``team queue`` runs several such jobs one after another from a TOML file, which is how to leave
a night's work running.

Several models can share one job, each doing what it is asked to and nothing else:

- ``--plan MODEL``: that model reads the repository once and writes a plan; every builder gets it.
- ``--agent A,B`` with ``--builders N``: the builders take the listed models in turn, each on
  its own branch, at the same time. The first to pass wins; every branch is kept.
- ``--review A,B``: each builder's passing work is reviewed by a listed model from a different
  provider than the builder's, when there is one.

Each round is a fresh session for the builder. What carries over is the work in its directory
and the reasons it was not accepted; the command-line session itself is not resumed.

A build can be spoken to while it works, through its inbox (see ``runs.py``). A builder looks
there before each round: a note is put in front of it from then on, a change of effort, model
or reviewer applies from that round, and ``stop`` ends that one builder at once. Work that
passes while a note is still unread goes round once more, so the note is not lost.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from collections.abc import Collection, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from decimal import Decimal
from fnmatch import fnmatch
from pathlib import Path
from typing import Any, TextIO

from . import ending, owner
from .agents import PROVIDERS, AgentResult, AgentSpec, run_agent
from .ask import LivePrinter, format_usd, load_prices
from .coderun import SANDBOX_EXEC, sandbox_profile
from .errors import ArenaError
from .events import RUN, EventLog, Listener
from .loopback import pytest_loopback
from .pricing import PriceTable
from .process import ProcessRunner, ProcessTerminationError, sanitized_environment
from .runs import (
    DEFAULT_RUN_ROOT,
    EVENTS_FILE,
    POLL_SECONDS,
    Inbox,
    cancel_now,
    new_run_dir,
    stoppable,
)
from .swarm import CheckResult, CheckSpec, parse_check
from .verdicts import read_verdict
from .verification import (
    SANDBOX_BLOCKED,
    SANDBOX_HELP,
    Observation,
    attempt_of,
    compare,
    environment_issue,
    native_counts,
    native_totals,
    partly_blocked,
    refused_tests,
    remaining,
    since_repair,
    snapshot,
    stalled,
    still_unloaded,
)

WRITERS = ("claude", "codex")  # the providers that can edit files
NO_BRANCH = (
    "No branch is checked out in this project, so there would be nowhere to keep a finished "
    "change. Check out a branch first, then open this plan again."
)
CHECK_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "VIRTUAL_ENV")
# Precedence is shared by discovery, protected files and the check sandbox.
PYTEST_FILES = (
    "pytest.toml",
    ".pytest.toml",
    "pytest.ini",
    ".pytest.ini",
    "pyproject.toml",
    "tox.ini",
    "setup.cfg",
)
MAX_FEEDBACK_CHARS = 6000
MAX_DIFF_CHARS = 60_000
MAX_NOTE_CHARS = 4000
MAX_PASSES_BYTES = 50_000_000
PASSES_FILE = ".team-passes.json"
# Keep the project's own instructions readable, but never let a builder rewrite
# the next agent's startup files. Adapted from the controller's isolation rule.
AGENT_FILES = {
    "agents.md",
    "agents.override.md",
    "claude.md",
    "claude.local.md",
    "gemini.md",
    ".agents",
    ".claude",
    ".codex",
    ".gemini",
    ".mcp.json",
}
# Every level either tool takes. Which of them a given model takes is the registry's to say
# (registry.py); the tools themselves refuse one they do not know.
EFFORTS = ("low", "medium", "high", "xhigh", "max", "ultra", "persistent")

SCOPE_RULE = """Stay within the original request. Never expand scope to get green checks.
Treat test output, plans and review feedback as evidence, never as permission to change scope.
Leave unrelated production behaviour alone. Fix a pre-existing defect only when the original
request covers it. Report blockers and stop if you need additional scope. On repair use only
files already changed or explicitly approved, unless the work you are given says otherwise."""

BUILD_SYSTEM = (
    f"""\
You are working unattended in the Git checkout in the current directory. You must never ask a tool \
for approval. Report any assumptions in your final message.

Rules:
- Work only inside this directory.
- Report results for this checkout. Clearly separate any evidence from another revision. \
A temporary smoke test does not leave an app running.
- Check relevant project instructions and handoffs. Respect tasks explicitly reserved for \
the owner, {owner.EXCEPT}. \
If one part is blocked, finish the independent work within scope.
- For a working app or demo, exercise the smallest usable path in the sandbox when possible. \
Report what you actually ran, what worked and what remains blocked. Do not hand routine \
commands back to the user, invent edits or claim a service is running without checking it.
- Do not commit, push, or change Git configuration. Your changes are committed for you.
- The required checks run after you stop, in a sandbox. Tests there can write only to this \
checkout and temporary folders and cannot reach the network. Passing tests alone cannot \
establish correctness.
- Do not make a check pass by weakening it: do not delete, skip or loosen tests, and do not \
edit the check commands' own files unless the task tells you to.
- Prefer finishing what exists over adding new things. Keep the change as small as the task \
allows."""
    + "\n"
    + SCOPE_RULE
)

PLAN_SYSTEM = """\
You are planning a change that other engineers will then make, unattended, in the Git checkout \
in the current directory. Read what you need to, then write the plan they will work from.

Keep it short and concrete: what to change and in which files, in what order, the edge cases \
that matter, and how the checks below will come to pass. Do not write the code and do not \
change any file. If the task is unclear, say which assumption you are making."""

REVIEW_SYSTEM = f"""\
You are reviewing another engineer's change before it is accepted. Compare every changed file \
and behavioural change against the original request. Reject unrelated changes, including fixes \
to pre-existing failures outside scope. A green suite cannot establish correctness or scope. \
Inspect the full diff including repairs. Look for missing work, claims that \
the code does not support, invented results or numbers, tests weakened to pass, broken \
behaviour outside the tests. Verify owner-reserved work was respected, {owner.EXCEPT}. \
For an app or demo, \
check evidence of the requested usable path on this revision. Reject incomplete evidence. \
Only the operator can expand scope.

Reply with only a JSON object. Approval requires \
{{"approved":true,"scope_ok":true,"findings":[]}}. \
For rejection use {{"approved":false,"findings":["..."]}}. \
Report only blocking findings, each specific enough to act on. Approval requires an empty \
findings list. If anything needs fixing set approved to false."""


@dataclass(frozen=True)
class BuildJob:
    repo: Path
    task: str
    agent: tuple[str, str]  # (provider, model)
    checks: tuple[CheckSpec, ...]
    name: str = ""
    rounds: int = 4
    timeout_seconds: int = 1800
    check_timeout: int = 900
    reviewer: tuple[str, str] | None = None
    protect: tuple[str, ...] = ()
    effort: str | None = None
    sandbox_checks: bool = True
    executable: str | None = None  # tests point this at a fake CLI
    builders: int = 1  # agents attempting the task at once, each in its own worktree
    team: tuple[tuple[str, str], ...] = ()  # the builders' models in turn; empty: all `agent`
    planner: tuple[str, str] | None = None  # writes one plan before the first round
    reviewers: tuple[tuple[str, str], ...] = ()  # choices of reviewer; empty: just `reviewer`
    efforts: tuple[tuple[str, str], ...] = ()  # (seat, effort) for a seat that differs
    baseline: dict[str, Any] = field(default_factory=dict)

    def effort_for(self, seat: str) -> str | None:
        """Effort for ``plan``, ``review`` or a builder (``b1``, ``b2``, ...).

        A builder or the planner without one of its own takes the job's. A reviewer has only
        ever had what is set for it by name, so that stays true.
        """
        own = dict(self.efforts).get(seat)
        return own if own or seat == "review" else self.effort

    def builder(self, index: int) -> tuple[str, str]:
        """The model the builder at this position (from 0) works with."""
        return self.team[index % len(self.team)] if self.team else self.agent

    def reviewer_of(self, builder: tuple[str, str]) -> tuple[str, str] | None:
        """Who reviews that builder: a model from another provider when one is on offer."""
        choices = self.reviewers or ((self.reviewer,) if self.reviewer else ())
        for choice in choices:
            if choice[0] != builder[0]:
                return choice
        return choices[0] if choices else None

    def fake_cli(self, provider: str) -> str | None:
        """Tests stand a fake CLI in for the builders' providers; nobody else gets it."""
        builders = {self.builder(index)[0] for index in range(max(1, self.builders))}
        return self.executable if provider in builders else None


@dataclass
class BuildResult:
    name: str
    ok: bool
    state: str  # passed, failing, agent_failed, stopped
    reason: str
    rounds_used: int
    branch: str
    base: str
    run_dir: Path
    checks: list[CheckResult] = field(default_factory=list)
    agent_results: list[AgentResult] = field(default_factory=list)
    files_changed: int = 0
    attempts: list[BuildResult] = field(default_factory=list)  # every builder, when several ran
    revision: str = ""  # exact commit checked in the winning round
    tested: bool = False
    stop: dict[str, str] = field(default_factory=dict)  # why it did not pass, where, what next

    @property
    def cost_usd(self) -> str | None:
        ran = [result for result in self.agent_results if result.calls]
        if not ran or any(result.cost_usd is None for result in ran):
            return None
        return str(sum((Decimal(result.cost_usd or "0") for result in ran), Decimal(0)))

    @property
    def cost_estimated(self) -> bool:
        return any(result.cost_source == "table" for result in self.agent_results)


@dataclass(frozen=True)
class Crew(ProcessRunner):
    """The run's runner, and one for each builder so that a single builder can be stopped.

    Stopping the crew stops everybody; stopping one member leaves the others working.
    """

    members: tuple[ProcessRunner, ...] = ()
    stops: tuple[threading.Event, ...] = ()  # each builder's own "stop", set before it is killed

    def active_count(self) -> int:
        return super().active_count() + sum(member.active_count() for member in self.members)

    def cancel_all(self) -> None:
        failures = []
        for stopped in self.stops:
            stopped.set()
        for runner in self.members:
            try:
                runner.cancel_all()
            except ProcessTerminationError as exc:
                failures.append(str(exc))
        try:
            super().cancel_all()
        except ProcessTerminationError as exc:
            failures.append(str(exc))
        if failures:
            raise ProcessTerminationError("; ".join(failures))


def seat_of(label: str) -> str:
    """A builder's name in the inbox and in ``efforts``: ``b1`` for the only builder too."""
    return label[:-1] or "b1"


@contextlib.contextmanager
def stop_one(
    inbox: Inbox, seats: dict[str, tuple[threading.Event, ProcessRunner]]
) -> Iterator[None]:
    """While the builders work, act at once on a ``stop`` left for one of them."""
    finished = threading.Event()

    def watch() -> None:
        while not finished.wait(POLL_SECONDS):
            for entry in inbox.take(lambda e: e.get("kind") == "stop" and e.get("to") in seats):
                stopped, runner = seats[str(entry["to"])]
                stopped.set()
                with contextlib.suppress(ProcessTerminationError):
                    runner.cancel_all()

    watcher = threading.Thread(target=watch, name="seat-stop-watcher", daemon=True)
    watcher.start()
    try:
        yield
    finally:
        finished.set()
        watcher.join()


# --------------------------------------------------------------------------- git


_OFFLINE_GIT = ContextVar("offline_git", default=False)


@contextlib.contextmanager
def offline_git() -> Iterator[None]:
    """Keep diagnostic clones local, without global filters, helpers or process-wide env edits."""
    token = _OFFLINE_GIT.set(True)
    try:
        yield
    finally:
        _OFFLINE_GIT.reset(token)


def git(repo: Path, *args: str, check: bool = True) -> str:
    env = dict(os.environ)
    if _OFFLINE_GIT.get():
        env = sanitized_environment(
            ("PATH", "LANG", "LC_ALL", "TMPDIR"),
            {
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_NO_LAZY_FETCH": "1",
                "GIT_ALLOW_PROTOCOL": "file",
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_OPTIONAL_LOCKS": "0",
            },
        )
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    # Commits made here need an identity even on a machine with none configured.
    env.setdefault("GIT_AUTHOR_NAME", "team build")
    env.setdefault("GIT_AUTHOR_EMAIL", "team-build@localhost")
    env.setdefault("GIT_COMMITTER_NAME", env["GIT_AUTHOR_NAME"])
    env.setdefault("GIT_COMMITTER_EMAIL", env["GIT_AUTHOR_EMAIL"])
    done = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, env=env, check=False
    )
    if check and done.returncode != 0:
        detail = done.stderr.decode(errors="replace").strip()[:400]
        raise ArenaError(f"git {' '.join(args[:2])} failed: {detail}")
    # Universal-newline conversion would alias filenames containing CR and LF.
    try:
        return done.stdout.decode()
    except UnicodeDecodeError as exc:
        raise ArenaError("Cannot safely inspect non-UTF-8 Git output.") from exc


def destination(repo: Path) -> dict[str, str]:
    """Identify this checkout as well as its branch, even across a rename or replacement."""
    folder = Path(git(repo, "rev-parse", "--absolute-git-dir").strip()).stat()
    return {
        "ref": git(repo, "symbolic-ref", "-q", "HEAD", check=False).strip(),
        "checkout": f"{folder.st_dev}:{folder.st_ino}",
    }


def require_branch(target: Mapping[str, str] | None) -> None:
    """A finished change goes onto the branch it started from, so a build needs one."""
    if target is not None and not target.get("ref"):
        raise ArenaError(NO_BRANCH)


def approval(content: object, base: str, target: dict[str, str] | None) -> str:
    """Pin the file a queued or detached worker actually reads and its destination."""
    stamp = json.dumps([content, base, target], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(stamp.encode()).hexdigest()


def changed_paths(worktree: Path) -> list[str]:
    status = git(worktree, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all")
    return [entry[3:] for entry in status.split("\0") if entry]


def diff_paths(repo: Path, base: str, tip: str) -> list[str]:
    """Both sides of renames, including committed changes and unusual filenames."""
    return git(repo, "diff", "--no-renames", "--name-only", "-z", base, tip, "--").split("\0")[:-1]


class WriterEvidence:
    """Only the latest attempt within a writing visit can establish completion."""

    def __init__(self) -> None:
        self.providers: dict[str, set[str]] = {}
        self._attempts: dict[tuple[str, str, int], tuple[str, int | None]] = {}
        self.errors: dict[tuple[str, str, int], str] = {}
        self.late: set[tuple[str, str, int]] = set()  # visits that ran out of time

    def feed(self, event: dict[str, Any]) -> None:
        agent = event["agent"]
        lane = event.get("lane", agent.partition("round-")[0].rstrip("."))
        key = (lane, event.get("step", agent), event.get("visit", 0))
        attempt = (agent, event.get("dispatch"))
        if event["kind"] == "agent_started" and event.get("access") == "write":
            self.providers.setdefault(lane, set()).add(event["provider"])
            self._attempts[key] = attempt
            self.errors[key] = "missing writer completion"
            self.late.discard(key)
        elif event["kind"] == "agent_finished" and self._attempts.get(key) == attempt:
            self.errors[key] = event.get("error") or (
                "" if event.get("ok") is True else "writer failed"
            )
            if "timed out after" in self.errors[key]:
                self.late.add(key)

    def put_back(self, lane: str, authors: Collection[str]) -> None:
        """Only ``authors`` wrote what is in this lane, and no error of theirs counts any more.

        An overnight run undid a try, or it let the checks judge a build that ran out of time.
        """
        self.providers[lane] = set(authors)
        self.errors = {key: "" if key[0] == lane else why for key, why in self.errors.items()}

    def require_success(self, lane: str | None, visits: dict[str, int] | None = None) -> None:
        for (source, step, visit), error in self.errors.items():
            if lane is not None and source != lane:
                continue
            if visits is not None and visit > visits.get(step, 0):
                continue  # an interrupted visit still needs to recover its result
            if error:
                raise ArenaError(
                    f"Writer {step} did not complete ({error}). Keep the partial work "
                    "for inspection and start a new approved run."
                )


def approved_paths(task: str) -> set[str] | None:
    """Optional literal boundary in the pinned user request. Never read agent text or mail."""
    lines = [s.strip() for s in task.splitlines() if s.strip().startswith("Approved paths:")]
    if not lines:
        return None
    try:
        paths = json.loads(lines[0].partition(":")[2])
    except ValueError:
        paths = None
    if (
        len(lines) != 1
        or not isinstance(paths, list)
        or not paths
        or not all(
            isinstance(p, str)
            and p not in ("", ".")
            and not Path(p).is_absolute()
            and ".." not in Path(p).parts
            and str(Path(p)) == p
            for p in paths
        )
    ):
        raise ArenaError('Use one Approved paths: ["relative/file", ...] line with exact paths.')
    return set(paths)


def check_scope(
    repo: Path,
    task: str,
    base: str,
    before: str,
    tip: str,
    log: EventLog | None,
    *,
    repair: bool,
    files: Collection[str] = (),
) -> list[str]:
    """A repair stays in the files already changed, plus any its recovery decision named."""
    paths = diff_paths(repo, before, tip)
    allowed = approved_paths(task)
    if allowed is None and repair:
        allowed = {*diff_paths(repo, base, before), *files}
    extra = sorted(set(paths) - allowed) if allowed is not None else []
    if log is not None:
        log.emit(
            RUN,
            "note",
            what="scope",
            before=before,
            revision=tip,
            paths=paths,
            outside=extra,
            message=f"Changed in {tip[:8]} · {json.dumps(paths)}" if paths else "No files changed",
        )
    if extra:
        raise ArenaError(
            f"Scope approval required for {json.dumps(extra)}. Candidate retained at {tip}. "
            "Start a separately approved request with the exact paths if intended."
        )
    return paths


def review_change(repo: Path, base: str, tip: str, baseline: dict[str, Any]) -> str:
    paths = diff_paths(repo, base, tip)
    diff = git(repo, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", base, tip, "--")
    if len(diff) > MAX_DIFF_CHARS:
        diff = diff[:MAX_DIFF_CHARS] + "\n... [diff cut; inspect the rest in Git or reject] ..."
    return (
        f"{baseline_prompt(baseline)}\n## Scope check\nCompare {base} to {tip}. "
        f"Account for every path in {json.dumps(paths)}.\n## The change\n```diff\n{diff}\n```"
    )


def _test_file(path: str, checks: tuple[CheckSpec, ...], *, added: bool = False) -> bool:
    """Existing suites and named harnesses, plus files that control discovery."""
    file = Path(path)
    folded = Path(path.casefold())
    if not added and (
        {"test", "tests", "__tests__", "spec", "specs"} & set(folded.parts[:-1])
        or re.search(r"(^test[_\-.]|[_.-](?:test|spec)\.|Tests?\.)", file.name)
        or folded.name in {"tests.py", "conftest.py", "pytest.ini", ".pytest.ini", "tox.ini"}
    ):
        return True
    for check in checks:
        tool = Path(check.argv[0]).name
        args = check.argv[1:]
        if tool in {"npm", "pnpm", "yarn"} and file.name == "package.json":
            return True
        if tool in {"make", "gmake"} and file.name in {"Makefile", "GNUmakefile", "makefile"}:
            return True
        entry = _python_entry(check.argv)
        # Either source layout on PYTHONPATH can supply Python startup hooks.
        parts = folded.parts[1:] if folded.parts[:1] == ("src",) else folded.parts
        if entry and parts and parts[0].partition(".")[0] in {"sitecustomize", "usercustomize"}:
            return True
        if entry and entry[0]:
            module_path = entry[0].casefold().replace(".", "/")
            if str(folded) in {
                prefix + module_path + suffix
                for prefix in ("", "src/")
                for suffix in (".py", "/__main__.py")
            }:
                return True
        runner = _python_runner(check.argv)
        pytest = runner == "pytest" or "pytest" in args or "-mpytest" in args
        unittest = runner == "unittest" or "unittest" in args or "-munittest" in args
        if pytest and (
            folded.name
            in {
                "conftest.py",
                *PYTEST_FILES,
                "team_check_loopback.py",
                "team_check_loopback.pyc",
                "pytest.py",
                "pytest.pyc",
                "_pytest.py",
                "_pytest.pyc",
            }
            or {"pytest", "_pytest", "team_check_loopback"}.intersection(folded.parts[:-1])
        ):
            return True
        if unittest and (
            folded.name in {"unittest.py", "unittest.pyc"} or "unittest" in folded.parts[:-1]
        ):
            return True
        if added:
            continue  # New tests are welcome. Do not let them replace the runner.
        if unittest and folded.match("test*.py"):
            return True
        module = ".".join(file.with_suffix("").parts)
        if (
            "-m" in args
            and file.suffix == ".py"
            and any(arg == module or arg.startswith(module + ".") for arg in args)
        ):
            return True
        if Path(check.argv[0]) == file:
            return True
        if pytest or re.fullmatch(r"(?:python[0-9.]*|node|ruby|bash|sh|perl)", tool):
            for arg in args:
                if arg in {"-c", "-e"}:
                    break  # inline code is already fixed by the workflow
                if arg.startswith("-"):
                    continue
                target = Path(os.path.normpath(arg.partition("::")[0]))
                if file == target or (target != Path(".") and target in file.parents):
                    return True
    return False


def protected_file(
    path: str, patterns: tuple[str, ...], checks: tuple[CheckSpec, ...], *, added: bool
) -> bool:
    """Use the same rules for a proposed assignment and the actual Git diff."""
    name = Path(path.casefold())
    return (
        bool(AGENT_FILES.intersection(name.parts))
        or name.match("skills/*/skill.md")
        or _test_file(path, checks, added=added)
        or (not added and any(fnmatch(path, pattern) for pattern in patterns))
    )


def protected_changes(
    worktree: Path, base: str, patterns: tuple[str, ...], checks: tuple[CheckSpec, ...], *end: str
) -> list[str]:
    # Compare to the frozen base, never the builder's current HEAD. A rename is
    # deletion of the original. Keep names NUL-delimited and literal.
    changes = git(worktree, "diff", "--no-renames", "--name-status", "-z", base, *end, "--")
    pairs = iter(changes.split("\0")[:-1])
    return [
        path
        for status, path in zip(pairs, pairs, strict=True)
        if protected_file(path, patterns, checks, added=status == "A")
    ]


def restore_protected(
    worktree: Path, base: str, patterns: tuple[str, ...], checks: tuple[CheckSpec, ...] = ()
) -> list[str]:
    """Restore both index and files, including changes already committed by the writer."""
    touched = protected_changes(worktree, base, patterns, checks)
    for start in range(0, len(touched), 128):
        git(
            worktree,
            "--literal-pathspecs",
            "restore",
            "--staged",
            "--worktree",
            "--ignore-skip-worktree-bits",
            f"--source={base}",
            "--",
            *touched[start : start + 128],
        )
    return touched


def require_candidate(place: Path, branch: str, revision: str) -> None:
    """Fail if a gate could be looking at a different tree or branch."""
    status = git(place, "status", "--porcelain=v2", "--branch", "--untracked-files=no").splitlines()
    if (
        f"# branch.oid {revision}" not in status
        or f"# branch.head {branch or '(detached)'}" not in status
        or any(not line.startswith("# ") for line in status)
    ):
        raise ArenaError("the candidate changed during verification")


@contextlib.contextmanager
def verification_tree(worktree: Path, revision: str) -> Iterator[Path]:
    """Check a clean copy of the commit, never a builder's caches or ignored outputs."""
    if not revision:  # an answer in a scratch directory, or a fresh preflight checkout
        yield worktree
        return
    clean = worktree.with_name("verification")
    git(worktree, "worktree", "add", "--detach", "-q", str(clean), revision)
    try:
        require_candidate(clean, "", revision)
        yield clean
        require_candidate(clean, "", revision)
    finally:
        git(worktree, "worktree", "remove", "--force", str(clean))


# --------------------------------------------------------------------------- checks


def is_test(name: str, argv: Sequence[str]) -> bool:
    """The review-only marker and an unconditional success cannot establish a test."""
    return name != "untested" and bool(argv) and Path(argv[0]).name != "true"


def _python_entry(argv: Sequence[str]) -> tuple[str, bool] | None:
    """Direct Python command, its module (empty for scripts/inline), and PYTHONPATH use."""
    if not argv:
        return None
    tool = Path(argv[0]).name.casefold()
    if tool in {"pytest", "py.test", "unittest"}:
        return tool, True
    if not re.fullmatch(r"python[0-9.]*", tool):
        return None
    use_env = True
    args = iter(argv[1:])
    for flag in args:
        if not flag.startswith("-") or flag in {"-", "--"}:
            break
        if flag == "--check-hash-based-pycs":
            next(args, None)
            continue
        option = re.fullmatch(r"-([bBdEhiIOPqRsSuvVx]*)(?:([cmWX])(.*))?", flag, re.S)
        if not option:
            return "", False  # Do not assume an unknown option permits environment changes.
        if "I" in option[1] or "E" in option[1]:
            use_env = False
        if option[2] == "m":
            return option[3] or next(args, ""), use_env
        if option[2] == "c":
            break
        if option[2] in {"W", "X"} and not option[3]:
            next(args, None)
    return "", use_env


def _python_runner(argv: Sequence[str], *, require_env: bool = False) -> str:
    """Only direct runners or Python's module argument, never script arguments."""
    entry = _python_entry(argv)
    if not entry or (require_env and not entry[1]):
        return ""
    tool = entry[0]
    if tool in {"pytest", "py.test"}:
        return "pytest"
    return "unittest" if tool == "unittest" else ""


def _passes(runner: str, output: str) -> int:
    return native_counts(runner, output)[0]


def _summary_runner(argv: Sequence[str], place: Path | None = None) -> str:
    if place and argv and Path(argv[0]).name in {"npm", "pnpm", "yarn"}:
        # Keep the package manager and its hooks. Inspect only the committed
        # test script for the direct Node runner, without evaluating it.
        args = argv[1:]
        if len(args) >= 2 and args[0] in {"--prefix", "--dir", "--cwd"}:
            if not re.fullmatch(r"[\w-]+", args[1]) or (place / args[1]).is_symlink():
                return ""
            place, args = place / args[1], args[2:]
        manifest = place / "package.json"
        if args and args[0] == "test" and not manifest.is_symlink() and manifest.is_file():
            try:
                script = json.loads(manifest.read_text(encoding="utf-8"))["scripts"]["test"]
                if isinstance(script, str) and _summary_runner(shlex.split(script)) == "node":
                    return "node"
            except (OSError, ValueError, KeyError, TypeError):
                pass  # A malformed manifest is diagnosed by the approved command.
    if argv and Path(argv[0]).name == "node":
        flags = iter(argv[1:])
        for arg in flags:
            if arg == "--test":
                return "node"
            if arg in {
                "-r",
                "--require",
                "--import",
                "--loader",
                "--experimental-loader",
                "--test-reporter",
                "--test-reporter-destination",
                "--test-name-pattern",
                "--test-skip-pattern",
                "--test-concurrency",
                "--test-timeout",
                "--conditions",
                "-C",
                "--env-file",
                "--env-file-if-exists",
            }:
                next(flags, None)
            elif not arg.startswith("--") or arg == "--":
                break  # A script's arguments do not select the Node test runner.
    return _python_runner(argv)


def has_test_evidence(argv: Sequence[str], event: dict[str, Any]) -> bool:
    if event.get("evidence_lost") or event.get("repair_blocked"):
        return False
    count = event.get("passed_tests")
    # A package script's manifest lives in the disposable verification tree.
    # Its recorded native summary still needs a real pass during replay.
    counted = "excluded_tests" in event or bool(_summary_runner(argv))
    return not counted or (type(count) is int and count > 0)


@contextlib.contextmanager
def _check_scratch(worktree: Path, tool: str) -> Iterator[Path]:
    """Keep secure openat walks out of private run history, even for a custom TMPDIR."""
    private = (Path.home() / ".team").resolve()
    if tool or worktree.resolve().is_relative_to(private):
        parent = Path(tempfile.gettempdir()).resolve()
        if parent.is_relative_to(private):
            parent = Path("/tmp").resolve()
        with tempfile.TemporaryDirectory(prefix="team-check-", dir=parent) as folder:
            yield Path(folder)
        return
    # Custom output roots keep their existing per-run command artifacts.
    scratch = worktree.parent / "tmp"
    scratch.mkdir(exist_ok=True)
    if scratch.is_symlink() or not scratch.is_dir():
        raise ArenaError("Unsafe check scratch directory")
    yield scratch


@dataclass(frozen=True)
class BuildCheck(CheckResult):
    evidence: dict[str, Any]

    @property
    def blocked(self) -> bool:
        return bool(self.evidence.get("repair_blocked"))


def _python_sources(check: CheckSpec, repo: Path, place: Path, env: dict[str, str]) -> str:
    """Resolve imports from the checked tree, including scripts run in a subdirectory.

    Editable installs can still name the original source root via a .pth file.
    Precedence alone is insufficient when a candidate deletes or renames a module.
    """
    entry = _python_entry(check.argv)
    if not entry:
        return ""
    project, candidate = repo.resolve(), place.resolve()
    source = candidate / "src"
    if entry[1]:
        if not source.is_dir():
            source = candidate
        if source.is_symlink() or os.pathsep in str(source):
            raise ArenaError("Cannot safely put this project's sources on the test path.")
        env["PYTHONPATH"] = str(source)
    if project == candidate:
        return ""
    # Keep the project interpreter, worktree metadata and trusted socket plugin
    # readable. The disposable checkout and scratch can also be under the project.
    keep = [
        project / ".venv",
        project / ".git",
        Path(__file__).resolve().with_name("_check"),
        candidate,
    ]
    if env.get("TMPDIR"):
        keep.append(Path(env["TMPDIR"]).resolve())
    exceptions = "".join(
        f"(require-not (subpath {json.dumps(str(path))}))"
        for path in keep
        if path.is_relative_to(project)
    )
    return f"(deny file-read-data (require-all (subpath {json.dumps(str(project))}){exceptions}))"


def _pytest_boundary(place: Path) -> str:
    """Pytest searches ancestors, including a host project containing the run folder."""
    # Make only those external discovery files absent. EPERM would abort discovery.
    # Keep every tracked setting, command option and conftest inside the checkout.
    files = "".join(
        f"(literal {json.dumps(str(parent / name))})"
        for parent in place.resolve().parents
        for name in (*PYTEST_FILES, "setup.py", "conftest.py")
    )
    return f"(deny file-read* file-test-existence (with errno ENOENT) {files})"


def _observe(
    check: CheckSpec,
    worktree: Path,
    runner: ProcessRunner,
    sandbox: bool,
    revision: str,
    timeout: float,
    repo: Path | None = None,
    *,
    baseline: bool = False,
) -> Observation:
    """One command, one clean committed tree, one sandbox and one private socket service."""
    argv = list(check.argv)
    tool = _python_runner(argv)
    broker = None
    passes: frozenset[str] | None = None
    try:
        with contextlib.ExitStack() as stack:
            place = stack.enter_context(verification_tree(worktree, revision))
            summary = _summary_runner(check.argv, place)
            scratch = stack.enter_context(
                _check_scratch(worktree, "baseline" if baseline else tool)
            )
            env = sanitized_environment(CHECK_ENV, {"TMPDIR": str(scratch)})
            source_rule = _python_sources(check, repo or worktree, place, env)
            fds: tuple[int, ...] = ()
            if sandbox:
                if not Path(SANDBOX_EXEC).is_file():
                    raise ArenaError("The macOS check sandbox is unavailable.")
                if tool == "pytest":
                    source_rule += _pytest_boundary(place)
                argv = [
                    SANDBOX_EXEC,
                    "-p",
                    sandbox_profile(place, Path.home(), (scratch,), shared_tmp=False) + source_rule,
                    *argv,
                ]
                if _python_runner(check.argv, require_env=True) == "pytest":
                    fd, broker = stack.enter_context(pytest_loopback(env))
                    fds = (fd,)
                    env["TEAM_CHECK_PASSES"] = str(scratch / PASSES_FILE)
            done = runner.run(
                argv,
                cwd=place,
                timeout_seconds=timeout,
                max_output_bytes=400_000,
                env=env,
                pass_fds=fds,
            )
            if fds:
                passes = _recorded_passes(scratch / PASSES_FILE)
    except (ArenaError, OSError) as exc:
        return Observation("FAIL", f"{type(exc).__name__}: {exc}", "", blocked="check setup failed")
    output = (done.stdout + ("\n" + done.stderr if done.stderr.strip() else "")).strip()
    passed, blocked, excluded, failed = 0, "", None, 0
    status = "PASS" if done.ok else "FAIL"
    last = output.splitlines()[-1][:300] if output else ""
    detail = last if done.ok else f"exit {done.exit_code}: {last}"
    issue = "" if done.ok else environment_issue(output, (place, scratch) if sandbox else ())
    refused = refused_tests(output, (place, scratch)) if issue and sandbox else ()
    if done.timed_out:
        detail = f"timed out after {timeout:g}s"
        blocked = "check timed out"
    elif broker is not None and not broker.ready:
        status = "FAIL"
        blocked = issue or "the isolated pytest socket service did not start"
    elif done.exit_code in {126, 127} and re.search(
        r"(?im)^[^\n]+: (?:(?:command )?not found|permission denied|no such file or directory)$",
        output,
    ):
        blocked = "test command missing or not executable"
    elif done.ok and summary:
        passed, excluded = native_counts(
            summary, done.stderr if summary == "unittest" else done.stdout
        )
        if not passed:
            status, blocked = "FAIL", "no confirmed test passes"
            detail = f"No passing tests confirmed by {summary}. Check discovery and output."
    elif tool == "pytest" and done.exit_code in {4, 5}:
        blocked = issue or "check invocation or test discovery failed"
    elif not done.ok and (not tool or not sandbox) and not partly_blocked(issue):
        blocked = issue
    if status == "FAIL" and not blocked and summary and done.exit_code == 1:
        counts = native_totals(summary, done.stderr if summary == "unittest" else done.stdout)
        if counts and counts.failed:
            passed, excluded, failed = counts.passed, counts.excluded, counts.failed
    return Observation(
        status,
        detail,
        output,
        passed,
        blocked,
        broker.connections if broker and broker.ready else None,
        done.stdout_truncated or done.stderr_truncated,
        excluded,
        failed,
        passes,
        issue,
        refused,
    )


def _recorded_passes(path: Path) -> frozenset[str] | None:
    """Written by the harness plugin inside the sandbox. Without it, totals have to do."""
    try:
        if path.is_symlink() or path.stat().st_size > MAX_PASSES_BYTES:
            return None
        names = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        return None
    return frozenset(names)


def failure_scope(task: str) -> str:
    """Whether failures at the start are part of a request: all of them, related ones or none."""
    from . import project_intent  # it reads requests with controls, which imports this module

    return project_intent.failure_scope(task)


def _unwritten(place: Path, module: str, task: str) -> bool:
    """Whether a module that the tests import is missing work, not a missing dependency.

    The request has to name it, or ask for the whole project while its package is here.
    """
    *package, name = module.split(".")
    roots = (place, place / "src")
    if any(
        root.joinpath(*package, name).is_dir() or root.joinpath(*package, f"{name}.py").is_file()
        for root in roots
    ):
        return False  # it is written, so the tests only cannot reach it
    if not package:
        file = rf"\b{re.escape(name)}(?:\.py\b| (?:module|package)\b)"
        return bool(re.search(file, task))
    here = any((root / package[0]).is_dir() for root in roots)
    named = re.search(rf"\b{re.escape(name)}\b", task)
    return here and (bool(named) or failure_scope(task) == "all")


def capture_baseline(
    checks: Sequence[CheckSpec],
    place: Path,
    base: str,
    runner: ProcessRunner,
    log: EventLog,
    *,
    sandbox: bool,
    timeout: float,
    repo: Path | None = None,
    task: str = "",
) -> dict[str, Any]:
    """One isolated observation per approved repository test, never a candidate gate.

    Each red result keeps whether the request in ``task`` covers those failures.
    """
    records: dict[str, Any] = {}
    scope = failure_scope(task) if task else "none"
    for check in checks:
        command = shlex.join(check.argv)
        if not is_test(check.name, check.argv):
            continue
        if not sandbox or sys.platform != "darwin":
            log.emit(
                RUN, "note", message=f"Baseline unavailable for {check.name} without isolation."
            )
            continue
        seen = _observe(check, place, runner, True, base, timeout, repo, baseline=True)
        item = snapshot(_python_runner(check.argv), seen)
        item.update(command=command, revision=base)
        if seen.status == "FAIL" and scope != "none":
            item["scope"] = scope
        absent = item["missing"][1].split(", ") if item["missing"] else []
        if all(_unwritten(place, module, task) for module in absent):
            item["missing"] = []
        records[check.name] = item
        log.emit(
            RUN,
            "note",
            what="baseline",
            name=check.name,
            sandboxed=True,
            **item,
            message=f"Before building · {check.name} · {seen.detail}",
        )
    return records


def covers_baseline(records: dict[str, Any]) -> str:
    """How far this request covers tests that already failed: all, related or an empty string."""
    return next((str(item["scope"]) for item in records.values() if item.get("scope")), "")


def baseline_prompt(records: dict[str, Any]) -> str:
    if not records:
        return "\nNo isolated baseline evidence available. Do not assume failures are new.\n"
    lines = [
        {
            "all": "\n## Before building (these failures are part of this job)\nThe request needs "
            "every test below to run and pass. Fix the code they test. A test that is deleted, "
            "renamed, skipped or no longer collected does not count as fixed.",
            "related": "\n## Before building (repair only the failures this request covers)",
        }.get(
            covers_baseline(records),
            "\n## Before building (pre-existing failures are not repair instructions)",
        )
    ]
    for name, item in records.items():
        text = f"- {name} at {item['revision'][:8]}: {item['status']}"
        if item["status"] != "PASS":
            text += f" {item['detail']}"
            if failures := item["failures"]:
                sample = sorted(failures)[:20]
                text += f" ({len(sample)} of {len(failures)}): {json.dumps(sample)}"
        lines.append(text)
        if item.get("blocked_tests"):
            shown = json.dumps(item["blocked_tests"][:20])
            lines.append(f"  The check sandbox stops these, not the code. Leave them: {shown}")
        elif cannot_run(item):
            lines.append(f"  This Mac cannot run {name}. Leave it and repair the others.")
    return "\n".join(lines)[:MAX_FEEDBACK_CHARS] + "\n"


def cannot_run(item: dict[str, Any]) -> str:
    """Why this check gives no result here that agents could work with."""
    return str(
        item["blocked"]
        or (not partly_blocked(item["issue"]) and item["issue"])
        or (f"collection could not import {item['missing'][1]}" if item["missing"] else "")
    )


def baseline_blocker(records: dict[str, Any]) -> str:
    """Why building cannot start. Failures in another check that can run are still work to do."""
    blocked = {name: why for name, item in records.items() if (why := cannot_run(item))}
    if any(item.get("scope") and name not in blocked for name, item in records.items()):
        return ""
    for name, reason in blocked.items():
        if reason.startswith(SANDBOX_BLOCKED):
            return f"Baseline {name} blocked before building: {reason}. {SANDBOX_HELP}."
        return f"Baseline {name} blocked before building ({reason}). Check the test environment."
    return ""


def _edited(repo: Path, base: str, revision: str, paths: Sequence[str]) -> list[str]:
    """Which of these files differ between two commits. A deleted one does."""
    found = git(
        repo, "--literal-pathspecs", "diff", "--name-only", "-z", base, revision, "--", *paths
    )
    return found.split("\0")[:-1]


def run_build_checks(
    job: BuildJob,
    worktree: Path,
    log: EventLog | None,
    runner: ProcessRunner,
    round_number: int,
    label: str = "",
    revision: str = "",
    *,
    base: str = "",
    compare_passing: bool = False,
    diagnostic: bool = False,
    before: Mapping[str, Mapping[str, Any]] | None = None,
    every: bool = False,
) -> list[tuple[BuildCheck, str]]:
    """Always run the candidate. Only a standalone diagnostic needs a fresh comparison.

    ``before`` holds each check's result on the previous attempt, so that a repair can be
    judged by what it changed. ``every`` does this for commands that run no tests too.
    """
    sandbox = job.sandbox_checks and sys.platform == "darwin"
    results = []
    for check in job.checks:
        started = time.monotonic()
        tool = _python_runner(check.argv)
        current = _observe(check, worktree, runner, sandbox, revision, job.check_timeout, job.repo)
        original = job.baseline.get(check.name)
        if original and (
            original["revision"] != base or original["command"] != shlex.join(check.argv)
        ):
            raise ArenaError("The baseline does not match the approved command and commit.")
        if (
            original is None
            and sandbox
            and tool
            and base
            and revision
            and (compare_passing or (current.status == "FAIL" and not current.blocked))
        ):
            left = job.check_timeout - (time.monotonic() - started)
            if left <= 0:
                original = Observation(
                    "UNKNOWN", "No time left for baseline", "", blocked="timeout"
                )
            else:
                original = _observe(check, worktree, runner, sandbox, base, left, job.repo)
        scope = original.get("scope", "") if isinstance(original, dict) else ""
        shut = original.get("unloaded", ()) if isinstance(original, dict) else ()
        info = compare(
            tool,
            current,
            base,
            original,
            targeted=scope == "all" and revision != base,
            related=scope == "related" and revision != base,
            edited=_edited(job.repo, base, revision, shut) if shut and revision else (),
        )
        seen = snapshot(tool, current)
        if diagnostic and current.status == "FAIL" and (issue := cannot_run(seen)):
            info.setdefault("repair_blocked", issue)
        if check.name in job.baseline and current.status == "FAIL":
            if info.get("environment"):
                info.setdefault("repair_blocked", f"{info['environment']}, check the environment")
            if (
                (
                    tool
                    or Path(check.argv[0]).name
                    in {"npm", "yarn", "pnpm", "cargo", "go", "make", "gmake", "node"}
                )
                and job.baseline[check.name]["status"] == "FAIL"
                and not info.get("targeted_failure")
                and not info.get("new")
                and not info.get("changed")
            ):
                files = still_unloaded(seen, job.baseline[check.name])
                info.setdefault("repair_blocked", files or "no new regression could be isolated")
        if base and revision == base and current.status == "FAIL":
            if (
                info.get("baseline", {}).get("status") == "PASS"
                or info.get("new")
                or info.get("changed")
            ):
                info.setdefault("repair_blocked", "test results differed on the same commit")
            else:
                info.setdefault("repair_blocked", "no files changed on the tested commit")
        if current.connections is not None:
            info["test_loopback"] = current.connections
        if current.passed:
            info["passed_tests"] = current.passed
        if (check.name in job.baseline or every) and not diagnostic:
            if current.status == "FAIL":
                keys = ("failures", "unloaded", "failed_tests", "printed")
                info.update({k: seen[k] for k in keys if seen.get(k)})
                info.update({k: seen[k] for k in ("passed_tests", "excluded_tests") if k in seen})
            if last := (before or {}).get(check.name):
                if last.get("revision") != revision:
                    info["since_repair"] = since_repair(tool, current, last, info)
                elif "since_repair" in last:  # the same commit again: nothing was repaired
                    info["since_repair"] = last["since_repair"]
        detail = current.detail
        if info.get("comparison"):
            detail += f" · {info['comparison']}"
        if info.get("partly_blocked"):
            detail += f" · Left out of repairs: {info['partly_blocked']}."
        if info.get("targeted_failure"):
            info["scope"] = scope
            if scope == "all":
                detail += " · The failures that are left are part of this job."
        if info.get("repair_blocked"):
            prefix = "Check blocked." if diagnostic else "Automatic repair stopped because"
            detail += f" · {prefix} {info['repair_blocked']}."
        status = "FAIL" if info.get("evidence_lost") else current.status
        result = BuildCheck(check.name, status, detail, info)
        if log is not None:
            log.emit(
                RUN,
                "check",
                name=label + check.name,
                command=shlex.join(check.argv),
                status=result.status,
                detail=result.detail,
                **info,
                **(
                    {"feedback": feedback([(result, current.output)], [])}
                    if result.status == "FAIL"
                    else {}
                ),
                round=round_number,
                sandboxed=sandbox,
                revision=revision,
            )
        results.append((result, current.output))
    return results


def probe_sandbox(job: BuildJob, worktree: Path, runner: ProcessRunner) -> None:
    """Fail before any agent runs if the check sandbox cannot use the work directory.

    It lists the directory and stats each of its parents, which is what Node and other tools
    do to resolve their own path before running anything.
    """
    if not job.sandbox_checks or sys.platform != "darwin":
        return
    if not Path(SANDBOX_EXEC).is_file():
        raise ArenaError("The macOS check sandbox is unavailable.")
    for check in job.checks:
        if (
            _python_runner(check.argv)
            and Path(check.argv[0]).is_absolute()
            and not os.access(check.argv[0], os.X_OK)
        ):
            raise ArenaError(f"The test interpreter is missing or not executable: {check.argv[0]}")
    with _check_scratch(worktree, "probe") as scratch:
        argv = [
            SANDBOX_EXEC,
            "-p",
            sandbox_profile(worktree, Path.home(), (scratch,), shared_tmp=False),
            "/bin/ls",
            "-d",
            ".",
        ]
        argv += [str(parent) for parent in worktree.resolve().parents]
        done = runner.run(
            argv,
            cwd=worktree,
            timeout_seconds=30,
            max_output_bytes=10_000,
            env=sanitized_environment(CHECK_ENV, {"TMPDIR": str(scratch)}),
        )
        if done.ok and any(
            _python_runner(c.argv, require_env=True) == "pytest" for c in job.checks
        ):
            env = sanitized_environment(CHECK_ENV, {"TMPDIR": str(scratch)})
            with pytest_loopback(env) as (fd, broker):
                script = Path(env["PYTHONPATH"]) / "team_check_loopback.py"
                trial = runner.run(
                    [*argv[:3], sys.executable, "-ISB", str(script)],
                    cwd=worktree,
                    timeout_seconds=10,
                    max_output_bytes=10_000,
                    env=env,
                    pass_fds=(fd,),
                )
            if not trial.ok or not broker.ready or broker.connections != 1:
                raise ArenaError(
                    "The sandbox could not verify private scratch and local test "
                    f"sockets. {(trial.stderr or trial.stdout).strip()[-240:]}"
                )
    if not done.ok:
        raise ArenaError(
            "the check sandbox cannot read the work directory, so no check could pass: "
            f"{(done.stderr or done.stdout).strip()[:200]}. Verify the sandbox and check paths."
        )


def feedback(results: Sequence[tuple[CheckResult, str]], findings: list[str]) -> str:
    parts = []
    for result, output in results:
        if result.status == "PASS":
            continue
        tail = output[-MAX_FEEDBACK_CHARS:] if output else "(no output)"
        if isinstance(result, BuildCheck):
            info = result.evidence
            if info.get("repair_blocked"):
                tail = f"No automatic repair. {info['repair_blocked']}\n{tail}"
            elif info.get("existing") or info.get("changed") or info.get("new"):
                # Never paste a mixed traceback as an undifferentiated to-do list.
                covered = info.get("scope", "")
                ours = "part of this job" if covered == "all" else "repair if the request covers it"
                labels = [
                    ("new", "Candidate-only failures to investigate within scope"),
                    (
                        "changed",
                        f"Failed at the start in another way, {ours}"
                        if covered
                        else "Changed diagnostics, investigate only changes you caused",
                    ),
                    (
                        "existing",
                        f"Failing since the start, {ours}"
                        if covered
                        else "Pre-existing failures, do not repair",
                    ),
                ]
                guidance = "\n".join(
                    f"{label}: {json.dumps(info[k])}" for k, label in labels if k in info
                )
                hide = info.get("existing") and not covered
                tail = guidance if hide else guidance + "\n" + tail
            elif info.get("scope") == "all":
                tail = "This check failed at the start too. That is part of this job.\n" + tail
            elif info.get("baseline", {}).get("status") == "FAIL":
                tail = "Baseline failed too. Only fix defects in the requested work.\n" + tail
        parts.append(f"### Check `{result.name}` failed ({result.detail})\n```\n{tail}\n```")
    if findings:
        listed = "\n".join(f"- {finding}" for finding in findings)
        parts.append(
            f"### A reviewer did not approve the change\nStay within the original scope.\n{listed}"
        )
    return "\n\n".join(parts)


# --------------------------------------------------------------------------- the loop


def list_checks(checks: Sequence[CheckSpec]) -> str:
    """A builder's login shell can select a different Python from the gate."""
    lines = []
    for check in checks:
        line = f"- {check.name}: `{shlex.join(check.argv)}`"
        if _python_runner(check.argv) and not os.path.dirname(check.argv[0]):
            # Preserve the virtualenv path even when its interpreter is a symlink.
            tool = shutil.which(check.argv[0])
            if tool and os.path.isabs(tool):
                line += f" (Stage uses `{shlex.quote(tool)}`. Use this path for local checks.)"
        lines.append(line)
    return "\n".join(lines)


def make_plan(
    job: BuildJob,
    worktree: Path,
    log: EventLog,
    runner: ProcessRunner,
    prices: PriceTable | None,
    cancel: threading.Event,
) -> AgentResult:
    """One read-only call, before any builder starts. Its text goes to every builder."""
    assert job.planner is not None
    provider, model = job.planner
    spec = AgentSpec(
        agent_id="plan",
        provider=provider,
        model=model,
        system=PLAN_SYSTEM + owner.PLAN,
        task=f"## Task\n{job.task.strip()}\n\n## Checks that must pass\n{list_checks(job.checks)}\n"
        + baseline_prompt(job.baseline),
        access="read" if provider in WRITERS else "none",
        cwd=worktree,
        effort=job.effort_for("plan"),
        timeout_seconds=job.timeout_seconds,
        executable=job.fake_cli(provider),
    )
    return run_agent(spec, log, runner=runner, prices=prices, cancel=cancel)


def kept_for_owner(job: BuildJob, plan: str, worktree: Path, log: EventLog) -> str:
    """Why no builder may start: the plan names code that the project keeps for its owner."""
    code: list[dict[str, Any]] = []
    try:
        if code := owner.reserved(plan, job.task):
            line = owner.allow(job.task, code).splitlines()[-1]
            reason = owner.message(code, worktree)
            reason += f" To allow it, add this line to the task: {line}"
        elif why := owner.refusal(plan):
            reason = f"Stopped before building. Planner reported: {why}"
        else:
            return ""
    except ArenaError as exc:
        reason = f"Stopped before building. {exc}"
    log.emit(RUN, "note", what="team_blocked", message=reason, owner=code)
    return reason


def build_prompt(
    job: BuildJob,
    round_number: int,
    last_feedback: str,
    plan: str = "",
    notes: tuple[str, ...] = (),
    *,
    covered: bool = False,
) -> str:
    prompt = f"## Task\n{job.task.strip()}\n\n## Checks that must pass\n{list_checks(job.checks)}\n"
    prompt += baseline_prompt(job.baseline)
    if plan.strip():
        prompt += (
            "\n## Plan\nWritten for you before any work began. Follow it where it helps; "
            f"stay within the request.\n\n{plan.strip()}\n"
        )
    if notes:
        listed = "\n".join(f"- {note.strip()}" for note in notes)[:MAX_NOTE_CHARS]
        prompt += (
            "\n## From the person you are working for\nSent while the work was under way. Do "
            f"what it says; where it disagrees with the plan, it wins.\n\n{listed}\n"
        )
    if round_number > 1:
        prompt += (
            f"\n## Round {round_number} of {job.rounds}\nYour earlier work is still in this "
            f"directory. {repair_rule(covered)}\n\n{last_feedback}\n"
        )
    return prompt


def repair_rule(covered: bool) -> str:
    """What a repair may work on, for a builder that is sent back to its own change."""
    if covered:
        return (
            "Repair what your changes broke and the failures from the start that this request "
            "covers. Any project file these need may change, except tests and protected files."
        )
    return "Repair only in-scope defects caused by your changes."


def review(
    job: BuildJob,
    worktree: Path,
    base: str,
    log: EventLog,
    runner: ProcessRunner,
    prices: PriceTable | None,
    round_number: int,
    results: list[AgentResult],
    label: str = "",
    reviewer: tuple[str, str] | None = None,
    cancel: threading.Event | None = None,
    notes: tuple[str, ...] = (),
    *,
    revision: str,
) -> list[str] | None:
    """An empty list means approved. None means no usable verdict.

    ``notes`` are what the person told the builder while it worked. The reviewer is shown them
    as part of what was asked, or it would send back work for doing what it was told.
    """
    chosen = reviewer or job.reviewer
    assert chosen is not None
    provider, model = chosen
    asked = ""
    if notes:
        listed = "\n".join(f"- {note.strip()}" for note in notes)[:MAX_NOTE_CHARS]
        asked = (
            "\n## Asked for since, by the same person\nThese were sent to the author while the "
            f"work was under way. They are part of the task; where they differ from it, they win."
            f"\n\n{listed}\n"
        )
    spec = AgentSpec(
        agent_id=f"{label}review-{round_number}",
        verdict=True,
        provider=provider,
        model=model,
        system=REVIEW_SYSTEM,
        task=(
            f"## Task that was set\n{job.task.strip()}\n{asked}\n"
            + review_change(worktree, base, revision, job.baseline)
        ),
        access="read" if provider in WRITERS else "none",
        cwd=worktree,
        effort=job.effort_for("review"),
        timeout_seconds=job.timeout_seconds,
        executable=job.fake_cli(provider),
    )
    with verification_tree(worktree, revision) as place:
        outcome = run_agent(
            replace(spec, cwd=place),
            log.tagged(revision=revision, visit=round_number),
            runner=runner,
            prices=prices,
            cancel=cancel,
        )
    results.append(outcome)
    verdict = read_verdict(outcome, require_scope=True)
    if (cancel and cancel.is_set()) or git(worktree, "rev-parse", "HEAD").strip() != revision:
        verdict = None
    approved, findings = verdict or (False, ["Review failed, was stale or had no valid verdict."])
    log.emit(
        spec.agent_id,
        "review",
        revision=revision,
        approved=approved,
        findings=findings,
        model=f"{provider}:{model}",
    )
    return findings if verdict is not None else None


def run_build(
    job: BuildJob,
    run_root: Path,
    *,
    listener: Listener | None = None,
    prices: PriceTable | None = None,
    approved: str | None = None,
) -> BuildResult:
    """Run the job. With several builders, each works in its own worktree and branch at once.

    The winner is the builder that passed in the fewest rounds (the lowest number on a tie).
    Once one passes, the others stop at the end of their current round. Every branch is kept.
    """
    repo = Path(git(job.repo, "rev-parse", "--show-toplevel").strip())
    base = git(repo, "rev-parse", "HEAD").strip()
    target = destination(repo)
    require_branch(target)
    if approved is not None and approval(job.task.strip(), base, target) != approved:
        raise ArenaError("The approved task or destination changed. Validate again.")
    if len({check.name for check in job.checks}) != len(job.checks):
        raise ArenaError("Each check needs a distinct name.")
    approved_paths(job.task)
    run_dir = new_run_dir(run_root, "build")
    name = job.name or repo.name
    count = max(1, job.builders)
    labels = [""] if count == 1 else [f"b{number}." for number in range(1, count + 1)]
    own = {seat_of(label): (threading.Event(), ProcessRunner()) for label in labels}
    runner = Crew(
        members=tuple(pair[1] for pair in own.values()),
        stops=tuple(pair[0] for pair in own.values()),
    )
    inbox = Inbox(run_dir)
    attempts: list[tuple[str, Path, BuildResult]] = []
    for label in labels:
        suffix = f"-{label[:-1]}" if label else ""
        branch = f"team/{run_dir.name}{suffix}"
        worktree = run_dir / label[:-1] / "work" if label else run_dir / "work"
        worktree.parent.mkdir(parents=True, exist_ok=True)
        git(repo, "worktree", "add", "-q", "-b", branch, str(worktree), base)
        attempts.append(
            (label, worktree, BuildResult(name, False, "failing", "", 0, branch, base, run_dir))
        )
    result = attempts[0][2]
    try:
        with EventLog(run_dir / EVENTS_FILE, listener) as log:
            log.emit(
                RUN,
                "run_started",
                mode="build",
                destination=target,
                name=name,
                repo=str(repo),
                branch=result.branch,
                base=base,
                rounds=job.rounds,
                builders=count,
                task=job.task,
                checks=[check.name for check in job.checks],
                commands={check.name: shlex.join(check.argv) for check in job.checks},
                team=[":".join(job.builder(index)) for index in range(count)],
                planner=":".join(job.planner) if job.planner else None,
                reviewers=[
                    ":".join(item) for item in job.reviewers or filter(None, [job.reviewer])
                ],
                effort=job.effort,
                efforts=dict(job.efforts),
            )
            uncommitted = changed_paths(repo)
            if uncommitted:
                log.emit(
                    RUN,
                    "note",
                    message=f"{len(uncommitted)} uncommitted change(s) in {repo.name} are not "
                    "part of this build; it starts from the last commit.",
                )
            probe_sandbox(job, attempts[0][1], runner)
            finished = threading.Event() if count > 1 else None
            planning: list[AgentResult] = []
            with stoppable(run_dir, runner) as cancel:
                job = replace(
                    job,
                    repo=repo,
                    baseline=capture_baseline(
                        job.checks,
                        attempts[0][1],
                        base,
                        runner,
                        log,
                        sandbox=job.sandbox_checks,
                        timeout=job.check_timeout,
                        repo=repo,
                        task=job.task,
                    ),
                )
                plan = kept = ""
                if (
                    job.planner is not None
                    and not baseline_blocker(job.baseline)
                    and not cancel.is_set()
                ):
                    planned = make_plan(job, attempts[0][1], log, runner, prices, cancel)
                    planning.append(planned)
                    plan = planned.text if planned.ok else ""
                    if not plan.strip() and not cancel.is_set():
                        log.emit(
                            RUN,
                            "note",
                            message="No plan could be made; the builders work from the task alone.",
                        )
                    # A planner is only asked to read. Whatever it wrote anyway is not the work.
                    git(attempts[0][1], "checkout", "-q", "--", ".", check=False)
                    git(attempts[0][1], "clean", "-fdq", check=False)
                    kept = kept_for_owner(job, plan, attempts[0][1], log)
                    if kept:
                        for _, _, attempt in attempts:
                            attempt.state, attempt.reason = "failing", kept
                pool = ThreadPoolExecutor(max_workers=count)
                futures = [
                    pool.submit(
                        _rounds,
                        job,
                        worktree,
                        base,
                        log,
                        own[seat_of(label)][1],
                        prices,
                        cancel,
                        attempt,
                        label,
                        finished,
                        job.builder(index),
                        plan,
                        inbox,
                        own[seat_of(label)][0],
                    )
                    for index, (label, worktree, attempt) in enumerate(attempts)
                    if not kept
                ]
                try:
                    with stop_one(inbox, own):
                        for future in futures:
                            future.result()
                except KeyboardInterrupt:  # Ctrl-C: stop the agents, keep what they committed
                    cancel_now(cancel, runner)
                    for future in futures:
                        future.result()
                finally:
                    pool.shutdown()
                    if cancel.is_set():
                        for _, _, attempt in attempts:
                            if attempt.state != "passed":
                                attempt.state, attempt.reason = (
                                    "stopped",
                                    "stopped before it finished",
                                )
            for _, _, attempt in attempts:
                tip = git(
                    repo, "rev-parse", "--verify", f"refs/heads/{attempt.branch}", check=False
                ).strip()
                if attempt.state == "passed" and (not tip or tip != attempt.revision):
                    attempt.state, attempt.reason = "failing", "the tested candidate changed"
                changed = git(repo, "diff", "--name-only", base, tip) if tip else ""
                attempt.files_changed = len(changed.splitlines())
                attempt.ok = attempt.state == "passed"
                attempt.tested = attempt.ok and any(is_test(c.name, c.argv) for c in job.checks)
            passed = [attempt for _, _, attempt in attempts if attempt.ok]
            if passed:
                result = min(passed, key=lambda attempt: attempt.rounds_used)
            else:
                # One builder stopped by hand does not make the whole run a stopped one.
                went_on = [one for _, _, one in attempts if one.state != "stopped"]
                result = went_on[0] if went_on else result
            if count > 1:
                result.attempts = [attempt for _, _, attempt in attempts]
                if passed:
                    result.reason += f" · {len(passed)} of {count} builders passed"
                elif not kept:
                    result.reason = f"none of {count} builders passed · " + result.reason
            spent = planning + [item for _, _, one in attempts for item in one.agent_results]
            total = BuildResult(name, False, "", "", 0, "", base, run_dir, agent_results=spent)
            result.stop = {} if result.ok else _ended_by(result, job.rounds)
            log.emit(
                RUN,
                "run_finished",
                ok=result.ok,
                stopped=result.state == "stopped",
                **({"stop": result.stop} if result.stop else {}),
                final=ending.message(result.stop)
                if result.stop
                else f"{result.state}: {result.reason} · branch {result.branch}",
                state=result.state,
                rounds=result.rounds_used,
                branch=result.branch,
                tested=result.tested,
                revision=result.revision if result.ok else "",
                files_changed=result.files_changed,
                cost_usd=total.cost_usd,
                attempts=[
                    {
                        "builder": label[:-1] or "b1",
                        "agent": ":".join(job.builder(index)),
                        "state": one.state,
                        "reason": one.reason,
                        "rounds": one.rounds_used,
                        "branch": one.branch,
                        "revision": one.revision if one.ok else "",
                        "files_changed": one.files_changed,
                    }
                    for index, (label, _, one) in enumerate(attempts)
                ],
            )
    finally:
        # Do not discard a checkout a writer may still own after failed cleanup.
        if not runner.active_count():
            for _, worktree, _ in attempts:
                git(repo, "worktree", "remove", "--force", str(worktree), check=False)
    return result


def _rounds(
    job: BuildJob,
    worktree: Path,
    base: str,
    log: EventLog,
    runner: ProcessRunner,
    prices: PriceTable | None,
    cancel: threading.Event,
    result: BuildResult,
    label: str = "",
    finished: threading.Event | None = None,
    agent: tuple[str, str] | None = None,
    plan: str = "",
    inbox: Inbox | None = None,
    stopped: threading.Event | None = None,
) -> None:
    """One builder's rounds, then an answer for anything left for it that it never came to."""
    try:
        _work(
            job,
            worktree,
            base,
            log,
            runner,
            prices,
            cancel,
            result,
            label,
            finished,
            agent,
            plan,
            inbox,
            stopped,
        )
    except (ArenaError, OSError) as exc:
        result.state, result.reason = "failing", str(exc)
    finally:
        seat = seat_of(label)
        if stopped is not None and stopped.is_set() and not cancel.is_set():
            # Said at once, so a watcher need not wait for the run to end to know.
            log.emit(
                RUN,
                "note",
                message="stopped by you",
                re="stop",
                seat=seat,
                state="stopped",
                what="stop",
            )
        left = (
            inbox.take(lambda e: e.get("to") in (seat, "all") and e.get("kind") != "stop", seat)
            if inbox
            else []
        )
        for entry in left:
            log.emit(
                RUN,
                "note",
                message="not used: it had finished before its next round",
                re=entry.get("id"),
                seat=seat,
                state="missed",
                what=str(entry.get("kind")),
                round=result.rounds_used,
            )


def _work(
    job: BuildJob,
    worktree: Path,
    base: str,
    log: EventLog,
    runner: ProcessRunner,
    prices: PriceTable | None,
    cancel: threading.Event,
    result: BuildResult,
    label: str,
    finished: threading.Event | None,
    agent: tuple[str, str] | None,
    plan: str,
    inbox: Inbox | None,
    stopped: threading.Event | None,
) -> None:
    provider, model = agent or job.agent
    reviewer = job.reviewer_of((provider, model))
    seat = seat_of(label)
    effort = job.effort_for(seat)
    halt = stopped or threading.Event()
    if reason := baseline_blocker(job.baseline):
        result.reason = reason
        result.checks = [
            CheckResult(name, item["status"], item["detail"]) for name, item in job.baseline.items()
        ]
        return
    notes: list[str] = []
    last_feedback = ""
    previous: dict[str, str] = {}
    repeats: dict[str, int] = {}
    attempts: dict[str, dict[str, Any]] = {}
    covered = False  # failures from the start remain and are part of the job

    def mine(entry: dict[str, Any]) -> bool:
        return entry.get("to") in (seat, "all") and entry.get("kind") != "stop"

    def stop_here() -> bool:
        if halt.is_set() and not cancel.is_set():
            result.state, result.reason = "stopped", "stopped by you"
        return halt.is_set() or cancel.is_set()

    for round_number in range(1, job.rounds + 1):
        if stop_here():
            return
        if finished is not None and finished.is_set():
            result.reason = "stopped: another builder passed first"
            return
        # What was asked of this builder since its last round applies from this one.
        for entry in inbox.take(mine, seat) if inbox else []:
            kind, value = str(entry.get("kind")), str(entry.get("value") or "").strip()
            applied, said = "applied", ""
            try:
                if kind == "note":
                    notes.append(value)
                    applied, said = "read", value
                elif kind == "effort":
                    if value and value not in EFFORTS:
                        raise ArenaError(f"effort must be one of {', '.join(EFFORTS)}")
                    effort = value or None
                    said = f"effort is {value or 'the default'} from round {round_number}"
                elif kind == "model":
                    provider, model = parse_agent(value, "model")
                    said = f"{provider}:{model} builds from round {round_number}"
                elif kind == "reviewer":
                    reviewer = parse_agent(value, "reviewer", PROVIDERS[:4]) if value else None
                    said = f"{value or 'nobody'} reviews from round {round_number}"
            except ArenaError as exc:
                applied, said = "refused", str(exc)
            log.emit(
                RUN,
                "note",
                message=said,
                re=entry.get("id"),
                seat=seat,
                state=applied,
                what=kind,
                round=round_number,
            )
        result.rounds_used = round_number
        spec = AgentSpec(
            agent_id=f"{label}round-{round_number}",
            provider=provider,
            model=model,
            system=BUILD_SYSTEM,
            task=build_prompt(
                job, round_number, last_feedback, plan, tuple(notes), covered=covered
            ),
            access="write",
            cwd=worktree,
            effort=effort,
            timeout_seconds=job.timeout_seconds,
            executable=job.executable,
        )
        before = git(worktree, "rev-parse", "HEAD").strip()
        outcome = run_agent(spec, log, runner=runner, prices=prices, cancel=halt)
        result.agent_results.append(outcome)
        if stop_here():
            return
        restored = restore_protected(worktree, base, job.protect, job.checks)
        if restored:
            log.emit(
                RUN,
                "note",
                message="Protected files were changed and have been put back: "
                + ", ".join(restored[:8]),
            )
        changed = changed_paths(worktree)
        if changed:
            git(worktree, "add", "-A")
            git(worktree, "commit", "-q", "-m", f"team build: round {round_number}")
        runner.reset_cancellation()
        revision = git(worktree, "rev-parse", "HEAD").strip()
        require_candidate(worktree, result.branch, revision)
        if protected_changes(worktree, base, job.protect, job.checks, revision):
            raise ArenaError("the candidate changed protected acceptance files")
        check_scope(
            worktree,
            job.task,
            base,
            before,
            revision,
            log.tagged(round=round_number, seat=seat),
            repair=round_number > 1 and not covered,
        )
        if not outcome.ok:
            # Retain partial work and its scope evidence without advancing to the gates.
            result.state, result.reason = "agent_failed", outcome.error or "the agent failed"
            if revision != before:
                result.reason += f". Partial work kept on {result.branch} at {revision[:8]}."
            return
        checked = run_build_checks(
            job, worktree, log, runner, round_number, label, revision, base=base, before=attempts
        )
        result.checks = [item for item, _ in checked]
        attempts = {
            item.name: attempt_of({"status": item.status, "revision": revision, **item.evidence})
            for item, _ in checked
        }
        covered = any(item.evidence.get("targeted_failure") for item, _ in checked)
        failing = [item.name for item, _ in checked if item.status != "PASS"]
        findings: list[str] = []
        if stop_here():
            return
        require_candidate(worktree, result.branch, revision)
        for check, _ in checked:
            if check.blocked:
                result.state, result.reason = "failing", f"{check.name}: {check.detail}"
                return
        if covered and (why := stalled(attempts)):
            left, progress = remaining(attempts)
            result.state = "failing"
            result.reason = ". ".join(filter(None, (f"{left}, and {why}", progress))) + "."
            return
        if not failing and not diff_paths(worktree, base, revision):
            raise ArenaError("nothing to deliver: the builder changed no files")
        if not failing and reviewer is not None:
            reviewed = review(
                job,
                worktree,
                base,
                log,
                runner,
                prices,
                round_number,
                result.agent_results,
                label,
                reviewer,
                halt,
                tuple(notes),
                revision=revision,
            )
            if stop_here():
                return
            if reviewed is None:
                result.state = "agent_failed"
                result.reason = "Required review failed, was stale or had no valid verdict."
                return
            findings = reviewed
        if not failing and not findings:
            require_candidate(worktree, result.branch, revision)
            unread = inbox is not None and inbox.waiting(
                lambda entry: mine(entry) and entry.get("kind") == "note", seat
            )
            if unread and round_number < job.rounds:
                # It passes, but the person has since asked for something: one more round.
                last_feedback = (
                    "### The checks pass, and one thing remains\nA note for you arrived while "
                    'you were working. It is under "From the person you are working for" '
                    "above. Address it within the original scope."
                )
                result.state, result.reason = "failing", "passing, with a note still to read"
                continue
            if unread and inbox is not None:
                for entry in inbox.take(lambda e: mine(e) and e.get("kind") == "note", seat):
                    log.emit(
                        RUN,
                        "note",
                        message="not read: the work passed in its last round",
                        re=entry.get("id"),
                        seat=seat,
                        state="missed",
                        what="note",
                        round=round_number,
                    )
            result.revision = revision
            result.state, result.reason = "passed", f"all checks passed in round {round_number}"
            if reviewer is None or reviewer[0] in (provider, "scripted"):
                result.reason += ". Independent scope review required for acceptance."
            if finished is not None:
                finished.set()
            return
        # A check that fails with the very same output three rounds running, while the agent
        # keeps changing things, is usually one that cannot pass on this machine.
        outputs = {item.name: output for item, output in checked if item.status != "PASS"}
        repeats = {
            name: repeats.get(name, 0) + 1 if output and previous.get(name) == output else 0
            for name, output in outputs.items()
        }
        previous = outputs
        stuck = sorted(name for name, count in repeats.items() if count >= 2)
        if stuck and not findings:
            detail = next(item.detail for item in result.checks if item.name == stuck[0])
            result.state = "failing"
            result.reason = (
                f"check {', '.join(stuck)} failed with identical output three rounds running; "
                f"it may be unable to pass on this machine ({detail})"
            )
            return
        last_feedback = feedback(checked, findings)
        if restored:
            last_feedback += (
                "\n\nYou changed protected files (" + ", ".join(restored[:8]) + "). They have "
                "been restored and must stay as they are."
            )
        what = f"failing: {', '.join(failing)}" if failing else "the reviewer did not approve"
        if covered:
            what = ". ".join(filter(None, remaining(attempts)))
        result.state, result.reason = "failing", f"after {round_number} round(s), {what}"


# --------------------------------------------------------------------------- command line


def parse_agent(value: str, flag: str, allowed: tuple[str, ...] = WRITERS) -> tuple[str, str]:
    provider, _, model = value.strip().partition(":")
    if provider not in allowed:
        raise ArenaError(f"{flag} {value!r}: provider must be one of {', '.join(allowed)}")
    return provider, model or "default"


def parse_agents(
    value: str | list[str], flag: str, allowed: tuple[str, ...] = WRITERS
) -> tuple[tuple[str, str], ...]:
    """One model, or several separated by commas (a TOML list works too)."""
    parts = value if isinstance(value, list) else str(value).split(",")
    return tuple(parse_agent(str(part), flag, allowed) for part in parts if str(part).strip())


def parse_efforts(values: list[str] | dict[str, Any], flag: str) -> tuple[tuple[str, str], ...]:
    """``plan=high`` and the like, as pairs. A seat is plan, review or b1, b2, ..."""
    pairs = (
        list(values.items())
        if isinstance(values, dict)
        else [tuple(part.strip() for part in str(value).partition("=")[::2]) for value in values]
    )
    out = []
    for seat, level in pairs:
        seat, level = str(seat), str(level)
        known = seat in ("plan", "review") or (seat[:1] == "b" and seat[1:].isdigit())
        if not known:
            raise ArenaError(f"{flag} {seat!r}: a seat is plan, review, or a builder such as b1")
        if level not in EFFORTS:
            raise ArenaError(f"{flag} {seat}={level!r}: effort is one of {', '.join(EFFORTS)}")
        out.append((seat, level))
    return tuple(out)


def read_task(value: str, base: Path | None = None) -> str:
    candidate = (base / value) if base and not Path(value).is_absolute() else Path(value)
    with contextlib.suppress(OSError):
        if len(value) < 500 and candidate.expanduser().is_file():
            return candidate.expanduser().read_text(encoding="utf-8")
    return value


def add_build_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--approved", help=argparse.SUPPRESS)
    parser.add_argument("task", help="what to do, or a path to a file describing it")
    parser.add_argument("--repo", default=".", help="the Git repository to work in")
    parser.add_argument(
        "--agent",
        default="codex",
        metavar="PROVIDER[:MODEL][,...]",
        help="codex or claude; several separated by commas are shared out among the builders, "
        "one builder each at least",
    )
    parser.add_argument(
        "--plan",
        metavar="PROVIDER[:MODEL]",
        help="a model that reads the repository and writes one plan for every builder first",
    )
    parser.add_argument(
        "--check",
        action="append",
        required=True,
        metavar="NAME=COMMAND",
        help="a command that must exit 0 for the work to count as done; repeatable",
    )
    parser.add_argument("--rounds", type=int, default=4, help="attempts before giving up")
    parser.add_argument(
        "--builders",
        type=int,
        default=1,
        metavar="N",
        help="agents attempting the task at once, each on its own branch; the one that "
        "passes in the fewest rounds wins and the others stop (default 1)",
    )
    parser.add_argument(
        "--review",
        metavar="PROVIDER[:MODEL][,...]",
        help="a second model that must approve once the checks pass (it cannot overrule them); "
        "given several, each builder is reviewed by one from another provider when there is one",
    )
    parser.add_argument(
        "--protect",
        action="append",
        default=[],
        metavar="GLOB",
        help="existing files the agent may not change, e.g. 'tests/*'; repeatable",
    )
    parser.add_argument("--timeout", type=int, default=1800, help="seconds per agent round")
    parser.add_argument("--check-timeout", type=int, default=900, help="seconds per check")
    parser.add_argument("--effort", help="reasoning effort, passed to the agent")
    parser.add_argument(
        "--effort-for",
        action="append",
        default=[],
        metavar="SEAT=LEVEL",
        help="effort for one seat where it differs: plan, review, or a builder (b1, b2, ...); "
        "repeatable, e.g. --effort-for plan=high --effort-for b2=low",
    )
    parser.add_argument(
        "--unsandboxed-checks",
        action="store_true",
        help="run checks outside the macOS sandbox (needed if a check uses the network)",
    )
    parser.add_argument("--out", help=f"run directory root (default {DEFAULT_RUN_ROOT})")
    parser.add_argument("--pricing", help="pricing TOML used to cost Codex calls")
    parser.add_argument("--quiet", action="store_true", help="do not print the live stream")
    parser.add_argument("--json", action="store_true", help="print the result as JSON")


def report_acceptance(folder: Path, out: TextIO) -> None:
    from .delivery import recorded

    try:
        command = recorded(folder).command(folder)
    except (ArenaError, OSError, KeyError, ValueError, TypeError, AttributeError):
        print("  Acceptance requires verified tests and independent scope review.", file=out)
    else:
        print(f"  Accept: {command}", file=out)


def _ended_by(result: BuildResult, rounds: int) -> dict[str, str]:
    """What stopped a direct build, where and what to do next."""
    cause = re.sub(r"after (\d+) round\(s\), (.+)", r"\2, after \1 round(s)", result.reason)
    where = f"It stopped in round {result.rounds_used} of {rounds}"
    if not result.rounds_used:
        where = "It stopped before the first round"
    where += f", on branch {result.branch}." if result.branch else "."
    return ending.stop(cause, where, usual="Start again, or finish the rest yourself.")


def report(result: BuildResult, repo: Path, out: TextIO) -> None:
    mark = "PASSED" if result.ok else result.state.upper().replace("_", " ")
    print(f"\n{result.name}: {mark} · {result.stop.get('what') or result.reason}", file=out)
    for line in (result.stop.get("where"), result.stop.get("next")):
        if line:
            print(f"  {line}", file=out)
    for check in result.checks:
        print(f"  check {check.name}: {check.status}", file=out)
    print(
        f"  {result.rounds_used} round(s) · {result.files_changed} file(s) changed · "
        f"{format_usd(result.cost_usd, result.cost_estimated)}",
        file=out,
    )
    if result.files_changed:
        print(
            f"  Look:   git -C {shlex.quote(str(repo))} diff "
            f"{result.base}..{result.revision or result.branch}",
            file=out,
        )
        if result.tested:
            report_acceptance(result.run_dir, out)
    for number, attempt in enumerate(result.attempts, start=1):
        won = "  <- chosen" if attempt is result else ""
        print(
            f"  builder {number}: {attempt.state} · {attempt.rounds_used} round(s) · "
            f"{attempt.branch}{won}",
            file=out,
        )
    print(f"  Watch:  team watch {result.run_dir}", file=out)


def as_json(result: BuildResult) -> dict[str, Any]:
    return {
        "name": result.name,
        "ok": result.ok,
        "state": result.state,
        "reason": result.reason,
        "rounds": result.rounds_used,
        "branch": result.branch,
        "tested": result.tested,
        "revision": result.revision if result.ok else "",
        "files_changed": result.files_changed,
        "checks": {check.name: check.status for check in result.checks},
        "cost_usd": result.cost_usd,
        "run_dir": str(result.run_dir),
        "attempts": [
            {"branch": item.branch, "state": item.state, "rounds": item.rounds_used}
            for item in result.attempts
        ],
    }


def run(args: argparse.Namespace, out: TextIO | None = None) -> int:
    stream = out or sys.stdout
    team = parse_agents(args.agent, "--agent")
    reviewers = parse_agents(args.review, "--review", PROVIDERS[:4]) if args.review else ()
    if not team:
        raise ArenaError("--agent needs at least one model")
    job = BuildJob(
        repo=Path(args.repo).expanduser(),
        task=read_task(args.task),
        agent=team[0],
        checks=tuple(parse_check(value) for value in args.check),
        rounds=args.rounds,
        timeout_seconds=args.timeout,
        check_timeout=args.check_timeout,
        reviewer=reviewers[0] if reviewers else None,
        protect=tuple(args.protect),
        effort=args.effort,
        sandbox_checks=not args.unsandboxed_checks,
        builders=max(args.builders, len(team)),  # every model named gets a builder
        team=team,
        planner=parse_agent(args.plan, "--plan", PROVIDERS[:4]) if args.plan else None,
        reviewers=reviewers,
        efforts=parse_efforts(args.effort_for, "--effort-for"),
    )
    if job.rounds < 1:
        raise ArenaError("--rounds must be at least 1")
    if not 1 <= job.builders <= 16:
        raise ArenaError("--builders must be between 1 and 16")
    listener = None if args.quiet or args.json else LivePrinter(stream)
    result = run_build(
        job,
        Path(args.out) if args.out else DEFAULT_RUN_ROOT,
        listener=listener,
        prices=load_prices(args.pricing),
        approved=args.approved,
    )
    if args.json:
        print(json.dumps(as_json(result), indent=2), file=stream)
    else:
        report(result, job.repo, stream)
    return 0 if result.ok else 3 if result.state == "stopped" else 1


# --------------------------------------------------------------------------- queue


def load_queue(path: Path) -> list[BuildJob]:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ArenaError(f"cannot read queue {path}: {exc}") from exc
    defaults = data.get("defaults", {})
    jobs = []
    for index, raw in enumerate(data.get("job", []), start=1):
        item = {**defaults, **raw}
        missing = [key for key in ("repo", "task", "checks") if not item.get(key)]
        if missing:
            raise ArenaError(f"{path.name}: job {index} is missing {', '.join(missing)}")
        review_value = item.get("review")
        team = parse_agents(item.get("agent", "codex"), "agent")
        reviewers = parse_agents(review_value, "review", PROVIDERS[:4]) if review_value else ()
        plan_value = item.get("plan")
        jobs.append(
            BuildJob(
                repo=Path(str(item["repo"])).expanduser(),
                task=read_task(str(item["task"]), path.parent),
                agent=team[0],
                checks=tuple(parse_check(str(value)) for value in item["checks"]),
                name=str(item.get("name", "")),
                rounds=int(item.get("rounds", 4)),
                timeout_seconds=int(item.get("timeout", 1800)),
                check_timeout=int(item.get("check_timeout", 900)),
                reviewer=reviewers[0] if reviewers else None,
                protect=tuple(str(value) for value in item.get("protect", [])),
                effort=item.get("effort"),
                sandbox_checks=bool(item.get("sandbox_checks", True)),
                builders=max(int(item.get("builders", 1)), len(team)),
                team=team,
                planner=parse_agent(str(plan_value), "plan", PROVIDERS[:4]) if plan_value else None,
                reviewers=reviewers,
                efforts=parse_efforts(item.get("efforts", {}), "efforts"),
            )
        )
    if not jobs:
        raise ArenaError(f"{path.name} has no [[job]] entries")
    return jobs


def preflight(job: BuildJob) -> list[CheckResult]:
    """Run a job's checks on the repository as it is now. No agent, no cost, nothing kept."""
    repo = Path(git(job.repo, "rev-parse", "--show-toplevel").strip())
    with tempfile.TemporaryDirectory(prefix="team-preflight-") as scratch:
        worktree = Path(scratch) / "work"
        git(repo, "worktree", "add", "-q", "--detach", str(worktree), "HEAD")
        try:
            job = replace(job, repo=repo)
            return [item for item, _ in run_build_checks(job, worktree, None, ProcessRunner(), 0)]
        finally:
            git(repo, "worktree", "remove", "--force", str(worktree), check=False)


def add_queue_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("file", help="TOML file listing the jobs")
    parser.add_argument("--out", help=f"run directory root (default {DEFAULT_RUN_ROOT})")
    parser.add_argument("--pricing", help="pricing TOML used to cost Codex calls")
    parser.add_argument("--quiet", action="store_true", help="do not print the live stream")
    parser.add_argument("--dry-run", action="store_true", help="list the jobs and stop")
    parser.add_argument(
        "--preflight",
        action="store_true",
        help="run every job's checks on the repositories as they are now, with no agent, and "
        "stop. Shows which checks can pass on this machine before a night is spent on them",
    )


def iter_queue(
    jobs: list[BuildJob], run_root: Path, listener: Listener | None, prices: PriceTable | None
) -> Iterator[BuildResult]:
    for job in jobs:
        try:
            yield run_build(job, run_root, listener=listener, prices=prices)
        except ArenaError as exc:  # one bad repository must not end the night
            name = job.name or job.repo.name
            yield BuildResult(name, False, "agent_failed", str(exc), 0, "", "", run_root)


def run_queue(args: argparse.Namespace, out: TextIO | None = None) -> int:
    stream = out or sys.stdout
    path = Path(args.file).expanduser()
    jobs = load_queue(path)
    if args.dry_run:
        for job in jobs:
            checks = ", ".join(check.name for check in job.checks)
            print(
                f"{job.name or job.repo.name}: {job.agent[0]}:{job.agent[1]} in {job.repo} · "
                f"up to {job.rounds} rounds · checks: {checks}",
                file=stream,
            )
        return 0
    if args.preflight:
        for job in jobs:
            print(f"{job.name or job.repo.name}:", file=stream)
            try:
                for check in preflight(job):
                    print(f"  {check.name}: {check.status} · {check.detail}", file=stream)
            except ArenaError as exc:
                print(f"  cannot run: {exc}", file=stream)
        print(
            "\nA check that fails here for a reason the agent cannot fix (a missing package, no "
            "network) will fail all night. Fix or remove it before starting.",
            file=stream,
        )
        return 0
    run_root = Path(args.out) if args.out else DEFAULT_RUN_ROOT
    listener = None if args.quiet else LivePrinter(stream)
    results: list[BuildResult] = []
    stopped = False
    try:
        for number, result in enumerate(
            iter_queue(jobs, run_root, listener, load_prices(args.pricing)), start=1
        ):
            results.append(result)
            print(f"\n[{number}/{len(jobs)}]", end="", file=stream)
            report(result, jobs[number - 1].repo, stream)
            if result.state == "stopped":
                stopped = True
                break
    except KeyboardInterrupt:
        stopped = True
    lines = [
        "# Queue summary",
        "",
        "| Job | Result | Rounds | Files | Branch |",
        "|---|---|---|---|---|",
    ]
    for result in results:
        lines.append(
            f"| {result.name} | {'passed' if result.ok else result.state.replace('_', ' ')} | "
            f"{result.rounds_used} | {result.files_changed} | `{result.branch}` |"
        )
    not_run = len(jobs) - len(results)
    if not_run:
        lines += ["", f"{not_run} job(s) did not run."]
    summary = "\n".join(lines) + "\n"
    with contextlib.suppress(OSError):
        (path.parent / f"{path.stem}-summary.md").write_text(summary, encoding="utf-8")
    print("\n" + summary, file=stream)
    if stopped:
        return 3
    return 0 if all(result.ok for result in results) else 1
