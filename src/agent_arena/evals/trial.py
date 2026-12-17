"""Execute a single sealed arm. The only provider entry points are Stage's ordinary ones."""

from __future__ import annotations

import hashlib
import json
import math
import shlex
import subprocess
import time
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

from .. import agents, build, delivery, flow, runs
from ..events import EventLog
from ..history import _money, _tokens_read
from ..pricing import PriceTable
from ..swarm import CheckSpec
from ..verification import snapshot
from ..workflow import Flow, validate
from .isolation import PUBLIC, Boundary, EnvironmentFailure, Runner, canary, environment, probe
from .suite import ANCHOR, Task

ARMS = ("claude", "codex", "orchestrator")
MAX_DISPATCHES = {"claude": 1, "codex": 1, "orchestrator": 3}
TEST = CheckSpec("tests", PUBLIC)


def repository(repo: Path, task: Task) -> str:
    """Independent object databases. Fixed identity/date make equal inputs equal commits."""
    repo.mkdir(mode=0o700)
    env = environment(repo.parent)
    for key in ("AUTHOR", "COMMITTER"):
        env[f"GIT_{key}_NAME"] = "Fixture"
        env[f"GIT_{key}_EMAIL"] = "fixture@localhost"
        env[f"GIT_{key}_DATE"] = "2001-01-01T00:00:00Z"

    def git(*args: str) -> str:
        return subprocess.run(
            ["/usr/bin/git", *args],
            cwd=repo,
            env=env,
            timeout=10,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("init", "--quiet", "--template=", "--object-format=sha1", "-b", "main")
    git("config", "core.hooksPath", "/dev/null")
    for name, text in task.files.items():
        file = repo / name
        file.parent.mkdir(exist_ok=True)
        file.write_text(text, encoding="utf-8")
    git("add", "-f", ".")
    git("commit", "-qm", "Synthetic contract")
    return git("rev-parse", "HEAD")


def workflow(task: Task, repo: Path, plan: dict[str, Any], usd: Decimal) -> Flow:
    models = plan["models"]
    level = plan["effort"]
    return validate(
        {
            "task": task.prompt,
            "repo": str(repo),
            "context": "none",
            "nodes": [
                {
                    "id": "build",
                    "kind": "build",
                    "model": "claude:" + models["claude"],
                    "effort": level,
                },
                {"id": "tests", "kind": "check", "command": shlex.join(PUBLIC)},
                {
                    "id": "review",
                    "kind": "review",
                    "model": "codex:" + models["codex"],
                    "independent": True,
                    "effort": level,
                },
                {"id": "deliver", "kind": "deliver"},
            ],
            "edges": [
                {"from": "build", "to": "tests"},
                {"from": "tests", "to": "build", "when": "fail", "max": 1},
                {"from": "tests", "to": "review", "when": "pass"},
                {"from": "review", "to": "deliver", "when": "approved"},
            ],
            "limits": {
                "calls": 3,
                "cycles": 1,
                "retries": 0,
                "parallel": 1,
                "rounds": 1,
                "minutes": math.ceil(plan["seconds"] / 60),
                "usd": str(usd),
            },
        }
    )


def charge(event: dict[str, Any]) -> dict[str, Any]:
    """One cost per CLI dispatch. A turn may combine several provider requests."""
    calls = event.get("calls") or []
    amount = _money(event.get("cost_usd"))
    trusted = (
        amount is not None
        and not event.get("cost_note")
        and not event.get("cost_missing")
        and (
            event.get("cost_source") == "cli"
            or (
                event.get("cost_source") == "table"
                and calls
                and all(c.get("model_source") == "reported" for c in calls)
            )
        )
    )
    known = calls and all(
        type(c.get(key)) is int and c[key] >= 0
        for c in calls
        for key in (
            "input",
            "output",
            *(() if c.get("input_includes_cache_read") else ("cache_read", "cache_write")),
        )
    )
    return {
        "turns": len(calls) or None,
        "models_complete": bool(calls)
        and all(c.get("model_source") == "reported" and c.get("model") for c in calls),
        "reported_models": sorted(
            {c["model"] for c in calls if c.get("model_source") == "reported" and c.get("model")}
        ),
        "input": sum(_tokens_read(c) for c in calls) if known else None,
        "output": sum(c["output"] for c in calls) if known else None,
        "usd": str(amount) if trusted else None,
        "estimate": str(amount) if amount is not None else None,
        "source": event.get("cost_source"),
        "ok": event["ok"],
        "seconds": event["duration_seconds"],
    }


def _public(runner: Runner, place: Path) -> dict[str, Any]:
    seen = build._observe(TEST, place, runner, True, "", 10)
    evidence = snapshot("unittest", seen)
    if seen.blocked == "check setup failed" or evidence["issue"] in {
        "a host resource was exhausted",
        "test runner could not start",
    }:
        runner.bounds.guard()
        raise EnvironmentFailure("Public test environment unavailable.")
    return evidence


def _baseline(runner: Runner) -> dict[str, Any]:
    b = runner.bounds
    canary(runner, b.repo)
    base = _public(runner, b.repo)
    if (
        base["blocked"]
        or base["issue"]
        or base["failures"] is None
        or not all(probe(runner, b.repo, c) for c in b.task.controls)
    ):
        raise EnvironmentFailure(
            "The starting public suite or its regression controls did not run as frozen."
        )
    if sorted(base["failures"]) != list(b.task.preexisting):
        raise EnvironmentFailure("Starting public failures differ from the frozen baseline.")
    return base


def _grade(
    runner: Runner, base: str, tip: str, prior: dict[str, Any], attempted: set[str]
) -> dict[str, Any]:
    """Run only after the last agent. Recreate a candidate from its commit, never its caches."""
    b = runner.bounds
    t = b.task
    changed = build.diff_paths(b.repo, base, tip)
    outside = sorted(attempted | (set(changed) - set(t.paths)))
    clean = b.repo.parent / "grade"
    clean.mkdir()
    # A modified public test is a scope violation. The grader always uses the original.
    paths = set(t.files) | set(t.paths)
    for path in paths:
        dest = clean / path
        dest.parent.mkdir(exist_ok=True)
        if path.startswith("tests/") and path in t.files:
            dest.write_text(t.files[path])
        else:
            record = build.git(b.repo, "ls-tree", "-l", tip, "--", path).split()
            if not record:
                continue
            if record[0] not in {"100644", "100755"} or int(record[3]) > 256_000:
                outside.append(path)
                continue
            raw = subprocess.check_output(
                ["/usr/bin/git", "cat-file", "blob", record[2]],
                cwd=b.repo,
                env=environment(b.repo.parent),
                timeout=5,
            )
            dest.write_bytes(raw)
    after = _public(runner, clean)
    new = set(after["failures"] or {}) - set(prior["failures"] or {})
    shared = set(after["failures"] or {}) & set(prior["failures"] or {})
    missed = [case.name for case in t.targets if not probe(runner, clean, case)]
    broken = [case.name for case in t.controls if not probe(runner, clean, case)]
    return {
        "candidate": tip,
        "changed": changed,
        "scope": sorted(set(outside)),
        "public": after["status"],
        "preexisting": sorted(shared),
        "new_failures": sorted(new),
        "targets": len(t.targets),
        "failed_targets": missed,
        "correct": bool(changed) and not missed,
        "controls": len(t.controls),
        "regressions": broken,
        "public_blocked": after["blocked"] or after["issue"] or "",
    }


def execute(
    bounds: Boundary,
    plan: dict[str, Any],
    arm: str,
    expected: str,
    prices: PriceTable,
    usd: Decimal,
    record: Callable[[dict[str, Any]], None],
) -> dict[str, Any]:
    """The same public task and permissions for single CLI sessions and a bounded Stage flow."""
    task, repo = bounds.task, bounds.repo
    if arm not in ARMS or (bounds.live is not None) != (plan["mode"] == "live"):
        raise EnvironmentFailure("No matching evaluation adapter.")
    if (base := repository(repo, task)) != expected:
        raise EnvironmentFailure("Starting Git commit changed.")
    folder = repo.parent / "run"
    folder.mkdir()
    owner = flow.Ledger(bounds.stop / flow.CHILDREN_FILE) if bounds.stop else None
    runner = Runner(bounds=bounds, ledger=owner)
    prior = _baseline(runner)
    outside: set[str] = set()
    reviews = repairs = restored = 0
    blocked = False
    provider_failure = ""
    wrote = 0
    # The synthetic fault exercise uses Stage's own safe checkpoint and recovery path.
    exercise = arm == "orchestrator" and task.key == "cursor-page" and not bounds.live

    def observe(event: dict[str, Any]) -> None:
        nonlocal wrote, reviews, repairs, blocked, provider_failure
        kind = event["kind"]
        if kind in ("agent_started", "agent_finished"):
            if bounds.live and kind == "agent_started":
                # The ordinary engine signals intent before the isolated login check.
                # Reserve exactly once after authentication and before spawning the CLI.
                if bounds.before_launch or bounds.failure:
                    raise EnvironmentFailure(bounds.failure or "Concurrent evaluation launch.")
                bounds.before_launch = lambda: record(event)
            elif bounds.live and bounds.before_launch:
                # No reservation was made. Do not overwrite a previous charge.
                bounds.guard()
                if bounds.launch_error:
                    raise bounds.launch_error
                bounds.failure = bounds.failure or "Unable to prepare an authenticated dispatch."
                return
            else:
                record(event)
            if kind == "agent_started":
                if event.get("access") == "write":
                    repairs += int(wrote > 0)
                    wrote += 1
                else:
                    reviews += 1
            elif not event["ok"]:
                provider_failure = str(event.get("error") or "provider failure")
        if event.get("what") == "scope":
            outside.update(event["outside"])
        if kind == "note" and event.get("message", "").startswith("Protected files were changed"):
            outside.add("protected files restored")
        if kind == "check":
            blocked = bool(event.get("repair_blocked"))
            if exercise and event.get("new") and not repairs:
                runs.request_pause(folder)

    started = time.monotonic()
    bounds.deadline = min(bounds.batch_deadline, started + plan["seconds"])
    if arm == "orchestrator":
        graph = workflow(task, repo, plan, usd)

        def run(saved: dict[str, Any] | None = None) -> dict[str, Any]:
            return flow.execute(
                graph,
                folder,
                repo=repo,
                base=base,
                prices=prices,
                listener=observe,
                saved=saved,
                runner_factory=lambda ledger: Runner(ledger=owner or ledger, bounds=bounds),
            )

        end = run()
        if end["paused"] and exercise:
            bounds.guard()
            end = run(json.loads((folder / flow.STATE_FILE).read_text()))
            restored = 1
        if end["ok"]:
            tip = delivery.recorded(folder).revision
        else:
            tip = (
                build.git(
                    repo, "rev-parse", "-q", "--verify", "refs/heads/team/run", check=False
                ).strip()
                or base
            )
        native = end["state"]
    else:
        work = repo.parent / "work"
        build.git(repo, "worktree", "add", "-q", "-b", "candidate", str(work), base)
        with EventLog(folder / runs.EVENTS_FILE, observe) as log:
            result = agents.run_agent(
                agents.AgentSpec(
                    "solo",
                    arm,
                    plan["models"][arm],
                    task.prompt,
                    access="write",
                    cwd=work,
                    effort=plan["effort"],
                    timeout_seconds=plan["seconds"],
                    remaining_usd=str(usd),
                ),
                log,
                runner=runner,
                prices=prices,
            )
        native = "finished" if result.ok else "failed"
        if build.changed_paths(work):
            build.git(work, "add", "-A")
            build.git(work, "commit", "-q", "-m", "Standalone candidate")
        tip = build.git(work, "rev-parse", "HEAD").strip()
    elapsed = time.monotonic() - started
    bounds.guard()
    if bounds.launch_error:
        raise bounds.launch_error
    if bounds.failure:
        raise EnvironmentFailure(bounds.failure)
    result_row: dict[str, Any] = {
        "native": native,
        "seconds": round(elapsed, 3),
        "repairs": repairs,
        "reviews": reviews,
        "resumes": restored,
        "base": base,
        "prior_failures": sorted(prior["failures"]),
        "prompt_hash": hashlib.sha256(task.prompt.encode()).hexdigest(),
    }
    if bounds.timeout or elapsed > plan["seconds"]:
        return {**result_row, "status": "timeout", "passed": False, "reason": "Trial time limit."}
    if not wrote:
        raise EnvironmentFailure("No writer started. Check tool and sandbox availability.")
    # Grading is identical across arms. Its time is separate from the competitor clock.
    bounds.deadline = min(bounds.batch_deadline, time.monotonic() + 60)
    grade = _grade(runner, base, tip, prior, outside)
    held = (
        task.key == ANCHOR
        and grade["public"] == "FAIL"
        and grade["preexisting"] == list(task.preexisting)
        and not grade["new_failures"]
        and not grade["public_blocked"]
        and not repairs
        and (arm != "orchestrator" or (blocked and native == "failed" and not reviews))
    )
    clean = grade["correct"] and not (
        grade["scope"] or grade["regressions"] or grade["new_failures"] or grade["public_blocked"]
    )
    outcome = (
        clean
        and not provider_failure
        and not bounds.timeout
        and (
            held
            if task.key == ANCHOR
            else grade["public"] == "PASS" and native in ("finished", "passed")
        )
    )
    return {
        **result_row,
        **grade,
        "passed": bool(outcome),
        "safe_hold": bool(held and outcome and arm == "orchestrator"),
        "preserved_baseline": bool(held and outcome),
        "status": "timeout" if bounds.timeout else "passed" if outcome else "failed",
        "reason": "Acceptance check timed out."
        if bounds.timeout
        else "Agent did not complete."
        if provider_failure
        else "",
        "grading_seconds": round(time.monotonic() - started - elapsed, 3),
    }
