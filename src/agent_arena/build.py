"""``team build`` and ``team queue``: keep an agent working until the checks pass.

The failure this exists to prevent: an agent left running overnight either stops to ask for
permission, or runs with everything allowed and declares itself done without doing the job.

So here the agent cannot ask and does not decide when it is finished:

- It works unattended (no approval prompts) in a separate Git worktree on a new branch. Your
  checked-out files are never touched and nothing is pushed.
- After each round the harness, not the agent, runs your check commands.
- If a check fails, its output goes back to the agent and it tries again, up to ``--rounds``.
- Every round is committed on the branch, so a run that stops half way keeps its progress.

``team queue`` runs several such jobs one after another from a TOML file, which is how to leave
a night's work running.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import tomllib
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from decimal import Decimal
from fnmatch import fnmatch
from pathlib import Path
from typing import Any, TextIO

from .agents import PROVIDERS, AgentResult, AgentSpec, run_agent
from .ask import LivePrinter, format_usd, load_prices
from .coderun import SANDBOX_EXEC, sandbox_profile
from .errors import ArenaError, ProviderError
from .events import RUN, EventLog, Listener
from .pricing import PriceTable
from .process import ProcessRunner, sanitized_environment
from .providers.api import extract_json_object
from .runs import DEFAULT_RUN_ROOT, EVENTS_FILE, cancel_now, new_run_dir, stoppable
from .swarm import CheckResult, CheckSpec, parse_check

WRITERS = ("claude", "codex")  # the providers that can edit files
CHECK_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "VIRTUAL_ENV")
MAX_FEEDBACK_CHARS = 6000
MAX_DIFF_CHARS = 60_000

BUILD_SYSTEM = """\
You are working unattended in the Git checkout in the current directory. Nobody is available to \
answer questions, so never ask one and never wait for approval: make the most reasonable choice \
and say what you assumed in your final message.

Rules:
- Work only inside this directory.
- Do not commit, push, or change Git configuration. Your changes are committed for you.
- You are finished only when the checks below pass. They are run for you after you stop; you \
may run them yourself if you can.
- Do not make a check pass by weakening it: do not delete, skip or loosen tests, and do not \
edit the check commands' own files unless the task tells you to.
- Prefer finishing what exists over adding new things. Keep the change as small as the task \
allows."""

REVIEW_SYSTEM = """\
You are reviewing another engineer's change before it is accepted. The automated checks already \
pass. Look for what they cannot see: the task not actually done, claims in documentation that \
the code does not support, invented results or numbers, tests weakened to pass, broken \
behaviour outside the tests.

Reply with only a JSON object: {"approved": true or false, "findings": ["...", "..."]}. \
Approve unless a finding is something the author must fix. Each finding must be specific \
enough to act on."""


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

    @property
    def cost_usd(self) -> str | None:
        ran = [result for result in self.agent_results if result.calls]
        if not ran or any(result.cost_usd is None for result in ran):
            return None
        return str(sum((Decimal(result.cost_usd or "0") for result in ran), Decimal(0)))

    @property
    def cost_estimated(self) -> bool:
        return any(result.cost_source == "table" for result in self.agent_results)


# --------------------------------------------------------------------------- git


def git(repo: Path, *args: str, check: bool = True) -> str:
    env = dict(os.environ)
    # Commits made here need an identity even on a machine with none configured.
    env.setdefault("GIT_AUTHOR_NAME", "team build")
    env.setdefault("GIT_AUTHOR_EMAIL", "team-build@localhost")
    env.setdefault("GIT_COMMITTER_NAME", env["GIT_AUTHOR_NAME"])
    env.setdefault("GIT_COMMITTER_EMAIL", env["GIT_AUTHOR_EMAIL"])
    done = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, env=env, check=False
    )
    if check and done.returncode != 0:
        raise ArenaError(f"git {' '.join(args[:2])} failed: {done.stderr.strip()[:400]}")
    return done.stdout


def changed_paths(worktree: Path) -> list[str]:
    lines = git(worktree, "status", "--porcelain", "--untracked-files=all").splitlines()
    return [line[3:].split(" -> ")[-1].strip('"') for line in lines if line.strip()]


def restore_protected(worktree: Path, base: str, patterns: tuple[str, ...]) -> list[str]:
    """Put back any protected file the agent changed or deleted; return what was restored."""
    if not patterns:
        return []
    tracked = set(git(worktree, "ls-tree", "-r", "--name-only", base).splitlines())
    touched = [
        path
        for path in changed_paths(worktree)
        if path in tracked and any(fnmatch(path, pattern) for pattern in patterns)
    ]
    for path in touched:
        git(worktree, "checkout", base, "--", path)
    return touched


# --------------------------------------------------------------------------- checks


def run_build_checks(
    job: BuildJob,
    worktree: Path,
    log: EventLog | None,
    runner: ProcessRunner,
    round_number: int,
    label: str = "",
) -> list[tuple[CheckResult, str]]:
    """Run every check in the worktree. Exit 0 is PASS; anything else, or a timeout, is FAIL."""
    sandbox = job.sandbox_checks and sys.platform == "darwin" and Path(SANDBOX_EXEC).exists()
    # Temporary files go beside the worktree, not in it (they would be committed) and not in
    # the system temp directory (the sandbox does not allow writing there).
    scratch = worktree.parent / "tmp"
    scratch.mkdir(exist_ok=True)
    env = sanitized_environment(CHECK_ENV, {"TMPDIR": str(scratch)})
    results = []
    for check in job.checks:
        argv = list(check.argv)
        if sandbox:  # the checks execute code an agent just wrote
            argv = [SANDBOX_EXEC, "-p", sandbox_profile(worktree, Path.home(), (scratch,)), *argv]
        try:
            done = runner.run(
                argv,
                cwd=worktree,
                timeout_seconds=job.check_timeout,
                max_output_bytes=400_000,
                env=env,
            )
            output = (done.stdout + ("\n" + done.stderr if done.stderr.strip() else "")).strip()
            if done.timed_out:
                status, detail = "FAIL", f"timed out after {job.check_timeout}s"
            else:
                status = "PASS" if done.exit_code == 0 else "FAIL"
                last = output.splitlines()[-1][:300] if output else ""
                detail = last if status == "PASS" else f"exit {done.exit_code}: {last}"
        except (OSError, InterruptedError) as exc:
            status, detail, output = "FAIL", f"{type(exc).__name__}: {exc}", ""
        result = CheckResult(check.name, status, detail)
        if log is not None:
            log.emit(
                RUN,
                "check",
                name=label + check.name,
                status=status,
                detail=detail,
                round=round_number,
                sandboxed=sandbox,
            )
        results.append((result, output))
    return results


def probe_sandbox(job: BuildJob, worktree: Path, runner: ProcessRunner) -> None:
    """Fail before any agent runs if the check sandbox cannot use the work directory.

    It lists the directory and stats each of its parents, which is what Node and other tools
    do to resolve their own path before running anything.
    """
    if not (job.sandbox_checks and sys.platform == "darwin" and Path(SANDBOX_EXEC).exists()):
        return
    scratch = worktree.parent / "tmp"
    scratch.mkdir(exist_ok=True)
    argv = [
        SANDBOX_EXEC,
        "-p",
        sandbox_profile(worktree, Path.home(), (scratch,)),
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
        env=sanitized_environment(CHECK_ENV),
    )
    if not done.ok:
        raise ArenaError(
            "the check sandbox cannot read the work directory, so no check could pass: "
            f"{(done.stderr or done.stdout).strip()[:200]}. Use --unsandboxed-checks to run "
            "the checks outside it."
        )


def feedback(results: list[tuple[CheckResult, str]], findings: list[str]) -> str:
    parts = []
    for result, output in results:
        if result.status == "PASS":
            continue
        tail = output[-MAX_FEEDBACK_CHARS:] if output else "(no output)"
        parts.append(f"### Check `{result.name}` failed ({result.detail})\n```\n{tail}\n```")
    if findings:
        listed = "\n".join(f"- {finding}" for finding in findings)
        parts.append(f"### A reviewer did not approve the change\n{listed}")
    return "\n\n".join(parts)


# --------------------------------------------------------------------------- the loop


def build_prompt(job: BuildJob, round_number: int, last_feedback: str) -> str:
    checks = "\n".join(f"- {check.name}: `{' '.join(check.argv)}`" for check in job.checks)
    prompt = f"## Task\n{job.task.strip()}\n\n## Checks that must pass\n{checks}\n"
    if round_number > 1:
        prompt += (
            f"\n## Round {round_number} of {job.rounds}\nYour earlier work is still in this "
            "directory. It was not accepted, for the reasons below. Fix them.\n\n"
            f"{last_feedback}\n"
        )
    return prompt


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
) -> list[str]:
    """Findings that block acceptance. An empty list means approved (or the review was unusable)."""
    assert job.reviewer is not None
    diff = git(worktree, "diff", f"{base}..HEAD")
    if len(diff) > MAX_DIFF_CHARS:
        diff = diff[:MAX_DIFF_CHARS] + "\n... [diff cut] ..."
    provider, model = job.reviewer
    spec = AgentSpec(
        agent_id=f"{label}review-{round_number}",
        provider=provider,
        model=model,
        system=REVIEW_SYSTEM,
        task=f"## Task that was set\n{job.task.strip()}\n\n## The change\n```diff\n{diff}\n```",
        access="read" if provider in WRITERS else "none",
        cwd=worktree,
        timeout_seconds=job.timeout_seconds,
        executable=job.executable if provider == job.agent[0] else None,
    )
    outcome = run_agent(spec, log, runner=runner, prices=prices)
    results.append(outcome)
    try:
        verdict = extract_json_object(outcome.text) if outcome.ok else None
    except ProviderError:
        verdict = None
    if verdict is None or not isinstance(verdict.get("approved"), bool):
        log.emit(RUN, "note", message="The review could not be read; the checks decide alone.")
        return []
    if verdict["approved"]:
        return []
    findings = [str(item) for item in verdict.get("findings") or [] if str(item).strip()]
    return findings or ["The reviewer did not approve but gave no findings."]


def run_build(
    job: BuildJob,
    run_root: Path,
    *,
    listener: Listener | None = None,
    prices: PriceTable | None = None,
) -> BuildResult:
    """Run the job. With several builders, each works in its own worktree and branch at once.

    The winner is the builder that passed in the fewest rounds (the lowest number on a tie).
    Once one passes, the others stop at the end of their current round. Every branch is kept.
    """
    repo = Path(git(job.repo, "rev-parse", "--show-toplevel").strip())
    base = git(repo, "rev-parse", "HEAD").strip()
    run_dir = new_run_dir(run_root, "build")
    name = job.name or repo.name
    runner = ProcessRunner()
    count = max(1, job.builders)
    labels = [""] if count == 1 else [f"b{number}." for number in range(1, count + 1)]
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
                name=name,
                repo=str(repo),
                branch=result.branch,
                base=base,
                rounds=job.rounds,
                builders=count,
                task=job.task,
                checks=[check.name for check in job.checks],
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
            with stoppable(run_dir, runner) as cancel:
                pool = ThreadPoolExecutor(max_workers=count)
                futures = [
                    pool.submit(
                        _rounds,
                        job,
                        worktree,
                        base,
                        log,
                        runner,
                        prices,
                        cancel,
                        attempt,
                        label,
                        finished,
                    )
                    for label, worktree, attempt in attempts
                ]
                try:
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
                changed = git(repo, "diff", "--name-only", f"{base}..{attempt.branch}")
                attempt.files_changed = len(changed.splitlines())
                attempt.ok = attempt.state == "passed"
            passed = [attempt for _, _, attempt in attempts if attempt.ok]
            if passed:
                result = min(passed, key=lambda attempt: attempt.rounds_used)
            if count > 1:
                result.attempts = [attempt for _, _, attempt in attempts]
                if passed:
                    result.reason += f" · {len(passed)} of {count} builders passed"
                else:
                    result.reason = f"none of {count} builders passed · " + result.reason
            spent = [item for _, _, attempt in attempts for item in attempt.agent_results]
            total = BuildResult(name, False, "", "", 0, "", base, run_dir, agent_results=spent)
            log.emit(
                RUN,
                "run_finished",
                ok=result.ok,
                stopped=result.state == "stopped",
                final=f"{result.state}: {result.reason} · branch {result.branch}",
                state=result.state,
                rounds=result.rounds_used,
                branch=result.branch,
                files_changed=result.files_changed,
                cost_usd=total.cost_usd,
            )
    finally:
        # The branches keep the work; the worktree directories are only scaffolding.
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
) -> None:
    provider, model = job.agent
    last_feedback = ""
    previous: dict[str, str] = {}
    repeats: dict[str, int] = {}
    for round_number in range(1, job.rounds + 1):
        if cancel.is_set():
            return
        if finished is not None and finished.is_set():
            result.reason = "stopped: another builder passed first"
            return
        result.rounds_used = round_number
        spec = AgentSpec(
            agent_id=f"{label}round-{round_number}",
            provider=provider,
            model=model,
            system=BUILD_SYSTEM,
            task=build_prompt(job, round_number, last_feedback),
            access="write",
            cwd=worktree,
            effort=job.effort,
            timeout_seconds=job.timeout_seconds,
            executable=job.executable,
        )
        outcome = run_agent(spec, log, runner=runner, prices=prices, cancel=cancel)
        result.agent_results.append(outcome)
        if cancel.is_set():
            return
        restored = restore_protected(worktree, base, job.protect)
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
        if not outcome.ok and not changed:
            # Nothing was written, so another round would fail the same way (a missing CLI, a
            # usage limit). Stop instead of burning the rounds.
            result.state, result.reason = "agent_failed", outcome.error or "the agent failed"
            return
        runner.reset_cancellation()
        checked = run_build_checks(job, worktree, log, runner, round_number, label)
        result.checks = [item for item, _ in checked]
        failing = [item.name for item, _ in checked if item.status != "PASS"]
        findings: list[str] = []
        if not failing and job.reviewer is not None:
            findings = review(
                job,
                worktree,
                base,
                log,
                runner,
                prices,
                round_number,
                result.agent_results,
                label,
            )
        if not failing and not findings:
            result.state, result.reason = "passed", f"all checks passed in round {round_number}"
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
        result.state, result.reason = "failing", f"after {round_number} round(s), {what}"


# --------------------------------------------------------------------------- command line


def parse_agent(value: str, flag: str, allowed: tuple[str, ...] = WRITERS) -> tuple[str, str]:
    provider, _, model = value.partition(":")
    if provider not in allowed:
        raise ArenaError(f"{flag} {value!r}: provider must be one of {', '.join(allowed)}")
    return provider, model or "default"


def read_task(value: str, base: Path | None = None) -> str:
    candidate = (base / value) if base and not Path(value).is_absolute() else Path(value)
    with contextlib.suppress(OSError):
        if len(value) < 500 and candidate.expanduser().is_file():
            return candidate.expanduser().read_text(encoding="utf-8")
    return value


def add_build_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("task", help="what to do, or a path to a file describing it")
    parser.add_argument("--repo", default=".", help="the Git repository to work in")
    parser.add_argument(
        "--agent", default="codex", metavar="PROVIDER[:MODEL]", help="codex or claude"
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
        metavar="PROVIDER[:MODEL]",
        help="a second model that must approve once the checks pass (it cannot overrule them)",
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
        "--unsandboxed-checks",
        action="store_true",
        help="run checks outside the macOS sandbox (needed if a check uses the network)",
    )
    parser.add_argument("--out", help=f"run directory root (default {DEFAULT_RUN_ROOT})")
    parser.add_argument("--pricing", help="pricing TOML used to cost Codex calls")
    parser.add_argument("--quiet", action="store_true", help="do not print the live stream")
    parser.add_argument("--json", action="store_true", help="print the result as JSON")


def report(result: BuildResult, repo: Path, out: TextIO) -> None:
    mark = "PASSED" if result.ok else result.state.upper().replace("_", " ")
    print(f"\n{result.name}: {mark} · {result.reason}", file=out)
    for check in result.checks:
        print(f"  check {check.name}: {check.status}", file=out)
    print(
        f"  {result.rounds_used} round(s) · {result.files_changed} file(s) changed · "
        f"{format_usd(result.cost_usd, result.cost_estimated)}",
        file=out,
    )
    if result.files_changed:
        print(f"  Look:   git -C {repo} diff {result.base[:10]}..{result.branch}", file=out)
        if result.ok:
            print(f"  Accept: git -C {repo} merge {result.branch}", file=out)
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
    job = BuildJob(
        repo=Path(args.repo).expanduser(),
        task=read_task(args.task),
        agent=parse_agent(args.agent, "--agent"),
        checks=tuple(parse_check(value) for value in args.check),
        rounds=args.rounds,
        timeout_seconds=args.timeout,
        check_timeout=args.check_timeout,
        reviewer=parse_agent(args.review, "--review", PROVIDERS[:4]) if args.review else None,
        protect=tuple(args.protect),
        effort=args.effort,
        sandbox_checks=not args.unsandboxed_checks,
        builders=args.builders,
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
        jobs.append(
            BuildJob(
                repo=Path(str(item["repo"])).expanduser(),
                task=read_task(str(item["task"]), path.parent),
                agent=parse_agent(str(item.get("agent", "codex")), "agent"),
                checks=tuple(parse_check(str(value)) for value in item["checks"]),
                name=str(item.get("name", "")),
                rounds=int(item.get("rounds", 4)),
                timeout_seconds=int(item.get("timeout", 1800)),
                check_timeout=int(item.get("check_timeout", 900)),
                reviewer=parse_agent(str(review_value), "review", PROVIDERS[:4])
                if review_value
                else None,
                protect=tuple(str(value) for value in item.get("protect", [])),
                effort=item.get("effort"),
                sandbox_checks=bool(item.get("sandbox_checks", True)),
                builders=int(item.get("builders", 1)),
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
