"""Supervise one overnight workflow launched by the app.

Only the first worker can begin a run or accept new limits. A replacement must claim
the dead worker's checkpoint under the engine's run lock. The supervisor has one PID
for the page and queue, one deadline and at most two replacements.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Any

from . import flow
from .awake import IdleSleepAssertion
from .errors import ArenaError
from .events import RUN, read_events
from .process import ProcessTerminationError
from .runs import (
    CHARGER_FILE,
    DEFAULT_RUN_ROOT,
    EVENTS_FILE,
    new_run_dir,
    pause_requested,
    stop_requested,
)
from .workflow import validate

RESTARTS = 2
CRASH = 70  # distinct from every ordinary flow exit, including failed gates
UNCONFIRMED = 71  # reap owned groups, but never redispatch the affected writer
INTERRUPTS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGQUIT)


def _checkpoint(folder: Path) -> dict[str, Any]:
    data = json.loads((folder / flow.STATE_FILE).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("spec"), dict):
        raise ArenaError("invalid workflow checkpoint")
    flow.check_checkpoint(folder, data)
    return data


def _interrupted(folder: Path, owner: int, deadline: float) -> bool:
    """Reap the worker's strays and charge elapsed time without advancing a single step."""
    if not (folder / flow.STATE_FILE).is_file() or _checkpoint(folder).get("owner") != owner:
        return False
    with flow._claimed(folder):
        saved = _checkpoint(folder)
        if (
            saved.get("owner") != owner
            or saved.get("run") != folder.name
            or saved["spec"].get("overnight") is not True
            or saved.get("ended") is not None
        ):
            return False
        # A kill can land between a terminal event and its corresponding checkpoint.
        active = False
        failed: dict[str, str] = {}
        for event in read_events(folder / EVENTS_FILE):
            if event.get("agent") != RUN:
                continue
            kind = event["kind"]
            if kind in ("run_started", "run_resumed"):
                active = event.get("pid") == os.getpid()
                failed.clear()
            elif kind == "run_finished":
                active = False
            elif kind == "step_started":
                failed.pop(event["lane"], None)
            elif kind == "step_finished" and event.get("outcome") in ("fail", "error", "stopped"):
                failed[event["lane"]] = event["step"]
        if not active:
            return False
        flow.Ledger(folder / flow.CHILDREN_FILE).stop_strays()
        # A long step might have run all night since its last checkpoint. An explicit
        # resume tomorrow must inherit that time too, even after the final crash.
        budget = saved["spec"]["limits"]["minutes"] * 60
        elapsed = round(budget - max(0.0, deadline - time.time()), 3)
        saved["spent"]["seconds"] = max(saved["spent"]["seconds"], elapsed)
        saved["updated"] = None  # the supervisor already charged time through the interruption
        flow.write_checkpoint(folder, saved)
        walkers = saved["walkers"]
        if (
            stop_requested(folder)
            or pause_requested(folder)
            or saved["spent"].get("quota_pause")
            or any(w["status"] in ("stopped", "failed", "broke") for w in walkers.values())
        ):
            return False
        return not any(walkers[lane]["cursor"] == step for lane, step in failed.items())


def supervise(folder: Path, argv: list[str], deadline: float) -> int:
    awake = IdleSleepAssertion()
    stopping = False

    def stop(*_: object) -> None:
        nonlocal stopping
        stopping = True

    previous = {sig: signal.signal(sig, stop) for sig in INTERRUPTS}
    try:
        for attempt in range(RESTARTS + 1):
            if (
                stopping
                or (attempt and (stop_requested(folder) or pause_requested(folder)))
                or time.time() >= deadline
            ):
                return 3
            command = [
                sys.executable,
                "-P",
                "-m",
                "agent_arena.detached",
                "--worker",
                str(folder),
                *argv,
            ]
            with subprocess.Popen(command) as child:
                while not stopping and time.time() < deadline:
                    awake.update()
                    looked = time.time()
                    try:
                        code = child.wait(timeout=min(1.0, max(0, deadline - looked)))
                        break
                    except subprocess.TimeoutExpired:
                        if (folder / CHARGER_FILE).exists():
                            deadline += time.time() - looked  # the run's own clock stands still
                else:
                    # Only signal our own unreaped child. SIGTERM is a checkpointed stop.
                    if not stopping:
                        print("Overnight time limit reached. Stopping the worker.", flush=True)
                    stopping = True
                    child.terminate()
                    try:
                        code = child.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        code = child.wait()
            if code == UNCONFIRMED:
                _interrupted(folder, child.pid, deadline)
                return 2
            if code >= 0 and code != CRASH:
                return code
            if not _interrupted(folder, child.pid, deadline) or stopping or -code in INTERRUPTS:
                return 3
            if attempt == RESTARTS or time.time() + 1 >= deadline:
                break
            print(f"Worker {child.pid} exited ({code}). Resuming {folder.name}.", flush=True)
            argv = [
                "--recover-owner",
                str(child.pid),
                "--resume",
                str(folder),
                "--out",
                str(folder.parent),
                "--quiet",
            ]
            time.sleep(1)
        print("Overnight recovery limit reached. Checkpoint kept for manual resume.", flush=True)
        return 3
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        awake.release()


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--recover-owner", type=int, help=argparse.SUPPRESS)
    flow.add_arguments(parser)
    args = parser.parse_args(argv)
    try:
        if args.worker:
            if not args.resume and any(args.worker.iterdir()):
                raise ArenaError("a new workflow needs its own empty run directory")
            return flow.run(
                args,
                supervisor_pid=os.getppid(),
                new_dir=None if args.resume else args.worker,
                recover_owner=args.recover_owner,
            )
        root = Path(args.out) if args.out else DEFAULT_RUN_ROOT
        folder = flow.find_run(root, args.resume) if args.resume else None
        saved = _checkpoint(folder) if folder else None
        spec = saved["spec"] if saved else flow.load(args.spec, root)
        checked = validate(flow._with_limits(spec, args.limit))
        if checked.spec.get("overnight") is not True:
            raise ArenaError("only overnight workflows can be supervised")
        spent = float(saved["spent"]["seconds"]) if saved else 0.0
        deadline = time.time() + checked.limits.minutes * 60 - spent
        if deadline <= time.time():
            raise ArenaError("time limit reached. Raise the minutes limit to carry on")
        return supervise(folder or new_run_dir(root, "flow").resolve(), argv, deadline)
    except ProcessTerminationError as exc:
        print(f"team: error: {exc}", file=sys.stderr)
        return UNCONFIRMED
    except (ArenaError, OSError, ValueError) as exc:
        print(f"team: error: {exc}", file=sys.stderr)
        return 2
    except Exception:
        traceback.print_exc()
        return CRASH


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
