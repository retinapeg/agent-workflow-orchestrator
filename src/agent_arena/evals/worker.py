"""A serial, bounded worker. No daemon installation, retries or automatic live resumes."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import Any

from .. import agents, flow, jobs, runs
from ..errors import ArenaError
from ..events import being_written
from ..process import ProcessTerminationError
from . import live, plans, report, store, suite, trial
from .isolation import Boundary, EnvironmentFailure


class Halt(ArenaError):
    """A budget or operator stopped this comparison."""


class IdleLost(Halt):
    """The host became active during setup, before the next debit."""


def idle(root: Path, seconds: int) -> bool:
    if being_written(root / jobs.WORKER_LOCK) or any(
        being_written(log) for log in root.glob("*/" + runs.EVENTS_FILE)
    ):
        return False
    status = subprocess.run(
        ["/usr/sbin/ioreg", "-c", "IOHIDSystem", "-r", "-d", "1"],
        capture_output=True,
        timeout=4,
        check=True,
    )
    values = re.findall(rb'"HIDIdleTime"\s*=\s*(\d+)', status.stdout)
    if not values:
        raise EnvironmentFailure("Machine idle time unavailable. No scheduled work started.")
    return min(map(int, values)) >= seconds * 1_000_000_000


class Batch:
    def __init__(
        self, folder: Path, data: dict[str, Any], *, keys: dict[str, str] | None = None
    ) -> None:
        self.folder = folder
        self.root = folder.parents[2]
        self.data = data
        self.plan = data["plan"]
        self.keys = keys or {}
        self.rows: list[dict[str, Any]] = data["trials"]
        self.deadline = time.monotonic() + self.plan["expires"] - time.time()
        self.stop_reason = ""
        self.environment = ""
        self.idle_lost = False

    def save(self, **kwargs: Any) -> None:
        self.data.update(kwargs)
        store.save(self.folder, self.data)

    def guard(self) -> None:
        if runs.stop_requested(self.folder):
            raise Halt("Stopped by operator.")
        if time.monotonic() >= self.deadline or time.time() >= self.plan["expires"]:
            raise Halt("Wall time limit reached.")
        # Stage can translate a blocked agent launch into a failed workflow.
        # Retain the reason outside the engine so a busy host never scores as a failure.
        if self.idle_lost:
            raise IdleLost("Idle condition lost before dispatch.")

    def wait(self, earliest: float) -> None:
        seconds = self.plan["idle_seconds"]
        self.guard()
        while time.time() < earliest or (seconds and not idle(self.root, seconds)):
            if self.data["state"] != "waiting":
                self.save(
                    state="waiting",
                    reason="Waiting for the scheduled time and an idle Mac.",
                    next_start=earliest,
                )
            time.sleep(min(1, max(0.1, self.deadline - time.monotonic())))
            self.guard()
        self.guard()

    def check_budget(self, needed: int = 0) -> None:
        self.guard()
        if self.environment:
            raise EnvironmentFailure(self.environment)
        used = report.usage(self.rows)
        if self.stop_reason:
            raise Halt(self.stop_reason)
        if used["unpriced"]:
            raise Halt("Incomplete charge or model evidence. Further dispatches blocked.")
        if used["dispatches"] + needed > self.plan["max_calls"]:
            raise Halt("Dispatch limit cannot cover the next matched group.")
        if Decimal(used["known_usd"]) >= Decimal(self.plan["usd"]):
            raise Halt("Batch USD threshold reached.")

    def record(self, event: dict[str, Any]) -> None:
        """Durable debit *before* starting each CLI, including a failed launch."""
        row = self.rows[-1]
        calls = row["dispatches"]
        if event["kind"] == "agent_started":
            self.check_budget(1)
            seconds = self.plan["idle_seconds"]
            if seconds and not idle(self.root, seconds):
                self.idle_lost = True
                raise IdleLost("Idle condition lost before dispatch.")
            self.guard()
            provider = event["provider"]
            arm = row["arm"]
            expected = (
                arm
                if arm != "orchestrator"
                else ("claude" if event["access"] == "write" else "codex")
            )
            if (
                provider != expected
                or event["model"] != self.plan["models"][provider]
                or event["effort"] != self.plan["effort"]
                or len(calls) >= trial.MAX_DISPATCHES[arm]
            ):
                self.environment = "Unexpected dispatch or model configuration."
                raise EnvironmentFailure(self.environment)
            calls.append(
                {
                    "provider": provider,
                    "billing": self.plan["billing"][provider]
                    if self.plan["mode"] == "live"
                    else "simulated",
                    "model": event["model"],
                    "effort": event["effort"],
                    "access": event["access"],
                    "started": time.time(),
                    "pending": True,
                }
            )
        else:
            charge = trial.charge(event)
            calls[-1].update(**charge, pending=False)
            error = event.get("error") or ""
            if agents.quota_refusal(error) or re.search(
                r"(?i)not logged in|authentication|sign in|unauthorized|(?:401|403)\b|"
                r"connection (?:refused|reset)|network is unreachable|service unavailable",
                error,
            ):
                self.environment = "Authentication, quota or service unavailable. Check billing."
            elif (
                self.plan["mode"] == "live"
                and "timed out" not in error
                and "Trial deadline" not in error
                and (
                    not charge["models_complete"]
                    or charge["reported_models"] != [calls[-1]["model"]]
                    or charge["input"] is None
                    or charge["output"] is None
                )
            ):
                self.environment = "Missing usage or served model does not match the pinned client."
            if charge["usd"] is None:
                self.stop_reason = "Unverified charge or model. No further dispatches."
            elif sum(Decimal(c["usd"]) for c in calls) >= Decimal(self.plan["per_trial_usd"]):
                self.stop_reason = "Per-trial USD threshold reached."
        self.save()

    def run_one(
        self, entry: dict[str, Any], group: int, repeat: int, arm: str, scenario: int
    ) -> None:
        self.wait(0)
        self.check_budget(1)
        prices = plans.verify(self.plan)
        task = suite.task(entry["key"], entry["seed"])
        if task.digest != entry["digest"] or task.prompt != entry["prompt"]:
            raise EnvironmentFailure("Task or acceptance test changed.")
        row = {
            "arm": arm,
            "task": task.key,
            "round": entry["round"],
            "repeat": repeat,
            "group": group,
            "status": "running",
            "started": time.time(),
            "dispatches": [],
            "interventions": 0,
            "scenario": scenario if self.plan["mode"] == "offline" else None,
        }
        self.rows.append(row)
        self.save(state="running", reason="")
        with tempfile.TemporaryDirectory(prefix="paired-") as tmp:
            bounds = Boundary(
                task,
                Path(tmp).resolve() / "repo",
                min(time.monotonic() + 60, self.deadline),
                scenario,
                self.guard,
                partial(
                    live.authenticate,
                    expected=self.plan["executables"],
                    billing=self.plan["billing"],
                    keys=self.keys,
                    guard=self.guard,
                )
                if self.plan["mode"] == "live"
                else None,
                stop=self.folder,
                batch_deadline=self.deadline,
            )
            result = trial.execute(
                bounds,
                self.plan,
                arm,
                entry["base"],
                prices,
                Decimal(self.plan["per_trial_usd"]),
                self.record,
            )
        self.guard()
        if self.environment:
            raise EnvironmentFailure(self.environment)
        if self.stop_reason and result["status"] != "timeout":
            row.update(
                result, status="stopped", passed=False, reason=self.stop_reason, ended=time.time()
            )
            raise Halt(self.stop_reason)
        row.update(result, ended=time.time())
        self.save()
        self.check_budget()

    def run(self) -> None:
        state, reason = "completed", ""
        shutdown_unconfirmed = False
        try:
            group = 0
            plan = self.plan
            due = plan["created"] + plan["delay_minutes"] * 60
            for i, entry in enumerate(plan["panel"]):
                if i % plan["tasks"] == 0:
                    self.wait(due)
                    due = time.time() + plan["interval_minutes"] * 60
                    if plan["mode"] == "live":
                        plans.verify(plan)
                        self.check_budget(plans.MAX_GROUP)
                        checks = live.preflight(
                            plan["billing"], self.keys, plan["executables"], self.guard
                        )
                        self.guard()
                        self.save(preflight=checks)
                        if not checks["ok"]:
                            raise EnvironmentFailure(
                                " ".join(
                                    result["message"]
                                    for result in checks["providers"].values()
                                    if not result["ok"]
                                )
                            )
                for repeat in range(plan["repeats"]):
                    self.check_budget(plans.MAX_GROUP)
                    # Counterbalance first/last positions. All arms get the same fixture fault.
                    shift = (plan["rotation"] + group) % len(trial.ARMS)
                    for arm in (*trial.ARMS[shift:], *trial.ARMS[:shift]):
                        while True:
                            try:
                                self.run_one(entry, group, repeat, arm, (i + repeat) % 2)
                                break
                            except IdleLost:
                                # Only pre-dispatch setup can be repeated. Never
                                # retry a reserved, attempted or interrupted CLI.
                                if self.rows[-1]["dispatches"]:
                                    raise
                                self.rows.pop()
                                self.idle_lost = False
                                self.save(
                                    state="waiting",
                                    reason="Waiting for the Mac to be idle.",
                                    deferrals=self.data.get("deferrals", 0) + 1,
                                )
                    if not report.matched(plan, group, self.rows[-len(trial.ARMS) :]):
                        raise EnvironmentFailure("Incomplete or mismatched trial evidence.")
                    group += 1
        except Halt as exc:
            state, reason = "stopped", str(exc)
        except EnvironmentFailure as exc:
            state, reason = "environment", str(exc)
        except ProcessTerminationError:
            shutdown_unconfirmed = True
            state = "environment"
            reason = (
                "Could not confirm worker shutdown. Check for remaining processes before retrying."
            )
        except Exception as exc:
            # Never publish a subprocess stderr, request or transcript in the dashboard.
            state = "environment"
            reason = f"Evaluation infrastructure failed ({type(exc).__name__})."
        if runs.stop_requested(self.folder):
            self.data["interventions"] = 1
            if not shutdown_unconfirmed:
                state, reason = "stopped", "Stopped by operator."
        if self.rows and self.rows[-1]["status"] == "running":
            self.rows[-1].update(
                status=state,
                reason=reason,
                ended=time.time(),
                interventions=self.data["interventions"],
            )
        self.save(state=state, reason=reason, ended=time.time())


def main(folder: Path, fd: int, *, child: bool = False) -> None:
    # A stale file, inherited environment or second invocation cannot start a trial.
    root = folder.parents[2]
    if not os.path.samestat(os.fstat(fd), (root / store.LEASE).stat()) or not store._active(
        root, folder.name
    ):
        raise ArenaError("The evaluation worker has no launch lease.")
    os.set_inheritable(fd, False)
    data = store._read(folder)
    plan = data["plan"]
    digest = plans.digest(plan)
    if (
        data["state"] != "starting"
        or data["trials"]
        or os.environ.get("EVAL_PLAN", "") != digest
        or plan["mode"] not in plans.MODES
        or (plan["mode"] == "live" and os.environ.get("EVAL_LIVE_APPROVAL", "") != digest)
    ):
        raise ArenaError("No matching approval.")
    if plan["mode"] == "live":
        live.validate_billing(plan.get("billing"))
    signal.signal(signal.SIGTERM, lambda *_: runs.request_stop(folder))
    if child:
        with (folder / "claimed").open("x"):
            keys = {}
            if plan["mode"] == "live" and "api" in plan["billing"].values():
                payload = sys.stdin.buffer.read(4097)
                if payload:
                    keys = json.loads(payload)
            Batch(folder, data, keys=keys).run()
        return
    # Keep the lease outside the executor. A crash cannot leave a separately
    # sessioned model running without an owner. The supervisor never redispatches.
    with subprocess.Popen(
        [sys.executable, "-I", "-m", __spec__.name, str(folder), str(fd), "run"], pass_fds=(fd,)
    ) as executor:
        try:
            executor.wait(timeout=max(1, plan["expires"] - time.time()) + 12)
        except subprocess.TimeoutExpired:
            executor.kill()
            executor.wait()
        finally:
            ledger = folder / flow.CHILDREN_FILE
            if ledger.exists():
                flow.Ledger(ledger).stop_strays()


if __name__ == "__main__":
    main(Path(sys.argv[1]), int(sys.argv[2]), child=sys.argv[3:] == ["run"])
