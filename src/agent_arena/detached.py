"""Supervise one overnight workflow launched by the app.

Only the first worker can begin a run or accept new limits. A replacement must claim
the dead worker's checkpoint under the engine's run lock. The supervisor has one PID
for the page and queue, one deadline and at most two replacements.

It holds a lock for as long as it lives and leaves a sign of life every few seconds. When
the app starts, ``carry_on`` looks for overnight runs whose supervisor is gone without a
word. A new supervisor takes over the checkpoint, with the time that was left at the last sign.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import traceback
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import ending, flow, launch
from .awake import IdleSleepAssertion
from .errors import ArenaError
from .events import RUN, being_written, read_events
from .process import ProcessTerminationError
from .runs import (
    ALIVE_FILE,
    CHARGER_FILE,
    DEFAULT_RUN_ROOT,
    EVENTS_FILE,
    RESUMES,
    STOP_FILE,
    new_run_dir,
    pause_requested,
    request_stop,
    sign_of_life,
    stop_requested,
    stopped_by_signal,
    write_whole,
)
from .workflow import validate

RESTARTS = 2
BEAT = 5.0  # seconds between two signs of life
ASLEEP = 5.0  # a second that took this much longer by the clock was spent asleep
GRACE = 30.0  # seconds for the worker to end at its own time limit and say so
SETTLED = 600.0  # seconds after which a signal was no shutdown, if the Mac still runs
SUPERVISOR_LOCK = "supervisor.lock"
CRASH = 70  # distinct from every ordinary flow exit, including failed gates
UNCONFIRMED = 71  # reap owned groups, but never redispatch the affected writer
INTERRUPTS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGQUIT)


def _checkpoint(folder: Path) -> dict[str, Any]:
    data = json.loads((folder / flow.STATE_FILE).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("spec"), dict):
        raise ArenaError("invalid workflow checkpoint")
    flow.check_checkpoint(folder, data)
    return data


def _by_signal(ended: dict[str, Any]) -> bool:
    """Whether an ending can come from a signal. A pause and every other ending are final."""
    return ended.get("state") == "stopped" and not ended.get("paused")


def _interrupted(folder: Path, owner: int, deadline: float, cut: str = "") -> bool:
    """Reap the worker's strays and charge elapsed time without advancing a single step.

    ``cut`` says that the supervisor is gone too, after a "restart" or a "crash". On its way down
    the Mac ends every program with a signal. A run that ended like that was not stopped by him.
    """
    if not (folder / flow.STATE_FILE).is_file() or _checkpoint(folder).get("owner") != owner:
        return False
    with flow._claimed(folder):
        saved = _checkpoint(folder)
        ended = saved.get("ended")
        restart = cut == "restart"
        shut_down = restart and ended is not None and _by_signal(ended)
        if (
            saved.get("owner") != owner
            or saved.get("run") != folder.name
            or saved["spec"].get("overnight") is not True
            or (ended is not None and not shut_down)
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
                active = bool(cut) or event.get("pid") == os.getpid()
                failed.clear()
            elif kind == "run_finished":
                # An earlier takeover clears the ending, and can be cut off before it writes a word.
                active = active and _by_signal(event) and (shut_down or bool(cut and not ended))
            elif kind == "step_started":
                failed.pop(event["lane"], None)
            elif kind == "step_finished" and event.get("outcome") in (
                ("fail", "error") if restart else ("fail", "error", "stopped")
            ):
                failed[event["lane"]] = event["step"]
        if not active:
            return False
        flow.Ledger(folder / flow.CHILDREN_FILE).stop_strays()
        # A long step might have run all night since its last checkpoint. An explicit
        # resume tomorrow must inherit that time too, even after the final crash.
        budget = ending.time_limit(saved, sign_of_life(folder))
        elapsed = round(budget - max(0.0, deadline - time.time()), 3)
        saved["spent"]["seconds"] = max(saved["spent"]["seconds"], elapsed)
        saved["updated"] = None  # the supervisor already charged time through the interruption
        walkers = saved["walkers"]
        his = any(w.get("reason") == "stopped by you" for w in walkers.values())
        if restart and not his and stopped_by_signal(folder):
            saved["ended"] = None
            (folder / STOP_FILE).unlink()
        flow.write_checkpoint(folder, saved)
        over = ("failed", "broke") if restart and not his else ("stopped", "failed", "broke")
        parts = {lane: w for lane, w in walkers.items() if lane != flow.TRUNK}
        works = any(
            w["status"] in ("running", "stopped") and w["status"] not in over
            for w in parts.values()
        )
        # Repairs after the merge can finish a part that neither tool could build. Without a
        # merge the parts are rivals, and one that passes is enough.
        nodes = saved["spec"].get("nodes") or []
        spares = bool(nodes) and len(parts) > 1
        if any(node.get("kind") == "merge" for node in nodes):
            spares = any(node.get("id") == "repair" for node in nodes)
            spares = spares and not (saved.get("result") or {}).get("merged")
        spares = spares and (works or any(w["status"] == "parked" for w in parts.values()))
        # None of these holds up another one that still works.
        away = {
            lane
            for lane, w in parts.items()
            if w["status"] in ("merged", "parked", "lost")
            or (works and w["status"] == "broke" and "usage limit" in w.get("reason", ""))
            or (spares and w["status"] == "failed")
        }
        for lane, w in walkers.items():  # the other tool was about to try, or the next failure
            on = w.get("night") or {}
            if w["status"] == "running" and (on.get("tried") or on.get("aside")):
                away.add(lane)
        if (
            stop_requested(folder)
            or pause_requested(folder)
            or saved["spent"].get("quota_pause")
            or any(w["status"] in over for lane, w in walkers.items() if lane not in away)
        ):
            return False
        return not any(
            walkers[lane]["cursor"] == step for lane, step in failed.items() if lane not in away
        )


@contextlib.contextmanager
def _sole(folder: Path) -> Iterator[None]:
    """One supervisor per run. The system gives the lock back when its holder dies."""
    with (folder / SUPERVISOR_LOCK).open("a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ArenaError(f"{folder.name} already has a supervisor") from exc
        yield


def _sign(folder: Path, deadline: float, resumes: int, **more: Any) -> None:
    """What this supervisor knows now, for whoever finds the run after a power cut."""
    now = time.time()
    data = {"pid": os.getpid(), "at": now, "left": deadline - now, "resumes": resumes, **more}
    with contextlib.suppress(OSError):  # a full disk must not end the work itself
        write_whole(folder / ALIVE_FILE, json.dumps(data) + "\n")


def supervise(
    folder: Path, argv: list[str], deadline: float, *, limit: float = 0, grace: float = 0
) -> int:
    with _sole(folder):
        return _supervise(folder, argv, deadline, limit=limit, grace=grace)


def _supervise(
    folder: Path,
    argv: list[str],
    deadline: float,
    why: str = "",
    *,
    limit: float = 0,
    grace: float = 0,
) -> int:
    """``limit`` is the run's time limit in seconds, kept next to the time that is left of it.

    The worker ends at that limit by itself and says so. This stops it ``grace`` seconds later.
    """
    awake = IdleSleepAssertion()
    stopping = signalled = False
    resumes = int(sign_of_life(folder).get("resumes") or 0)

    def stop(*_: object) -> None:
        nonlocal stopping, signalled
        stopping = signalled = True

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
            _sign(folder, deadline, resumes, limit=limit, why=why)
            signed = time.monotonic()
            with subprocess.Popen(command) as child:
                while not stopping and time.time() < deadline + grace:
                    awake.update()
                    looked, ticked = time.time(), time.monotonic()
                    if ticked - signed >= BEAT:
                        _sign(folder, deadline, resumes, limit=limit, why=why)
                        signed = ticked
                    resting = (folder / CHARGER_FILE).exists()
                    try:
                        code = child.wait(timeout=min(1.0, max(0, deadline + grace - looked)))
                        break
                    except subprocess.TimeoutExpired:
                        passed = time.time() - looked
                        asleep = passed - (time.monotonic() - ticked)
                        if resting or (folder / CHARGER_FILE).exists():
                            deadline += passed  # the run's own clock stands still
                        elif asleep > ASLEEP:
                            deadline += asleep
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
            signalled = signalled or -code in INTERRUPTS
            if not _interrupted(folder, child.pid, deadline) or stopping or signalled:
                return 3
            if attempt == RESTARTS or resumes >= RESUMES or time.time() + 1 >= deadline:
                break
            print(f"Worker {child.pid} exited ({code}). Resuming {folder.name}.", flush=True)
            resumes, why = resumes + 1, "worker"
            argv = _again(folder, child.pid)
            time.sleep(1)
        print("Overnight recovery limit reached. Checkpoint kept for manual resume.", flush=True)
        return 3
    finally:
        if signalled:  # its worker may have been too young to leave this mark itself
            with contextlib.suppress(OSError):
                request_stop(folder, by_signal=True)
        _sign(folder, deadline, resumes, limit=limit, over=True)  # it left on purpose
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        awake.release()


def _again(folder: Path, owner: int) -> list[str]:
    """The command line that carries on from the checkpoint of a worker that is gone."""
    recover = ["--recover-owner", str(owner), "--resume", str(folder)]
    return [*recover, "--out", str(folder.parent), "--quiet"]


# --------------------------------------------------------------------------- after a restart


def booted() -> float:
    """When this Mac last started, or 0 if it does not say."""
    program = shutil.which("sysctl")
    if program is None:
        return 0.0
    try:
        said = subprocess.run(
            [program, "-n", "kern.boottime"], capture_output=True, text=True, timeout=10
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return 0.0
    found = re.search(r"\bsec = (\d+)", said)
    return float(found[1]) if found else 0.0


def _cut_off(folder: Path, boot: float) -> str:
    """What cut this overnight run off: "restart", "crash" or, if nothing did, "".

    A supervisor that leaves on purpose says so. Only a restart may undo such an ending, because
    the system ends every program with a signal on its way down. His own Stop is never undone.
    """
    sign = sign_of_life(folder)
    if not sign or sign["left"] <= 1 or sign["resumes"] >= RESUMES or pause_requested(folder):
        return ""
    restart = boot > sign["at"]
    if (sign.get("over") or stop_requested(folder)) and not (restart and stopped_by_signal(folder)):
        return ""
    return "restart" if restart else "crash"


def carry_on(root: Path) -> list[str]:
    """Go on with each overnight run that a restart, crash or power cut interrupted.

    Every way to open the app calls this. It never raises, because the page has to open in any
    case. The new supervisor checks everything again under its lock, so two windows that open
    together never run one twice.
    """
    names, boot = [], booted()
    found: list[Path] = []
    with contextlib.suppress(OSError):
        found = sorted(root.glob(f"*/{ALIVE_FILE}"))
    for file in found:
        folder = file.parent
        try:
            if folder.is_symlink() or file.is_symlink():
                continue  # Never adopt or change a neighbouring root's run.
            if not _cut_off(folder, boot):
                last = sign_of_life(folder).get("at", 0)
                if boot and boot <= last < time.time() - SETTLED and stopped_by_signal(folder):
                    request_stop(folder)  # the Mac went on, so someone ended it. That holds
                continue
            if being_written(folder / SUPERVISOR_LOCK) or being_written(folder / EVENTS_FILE):
                continue
            ended = _checkpoint(folder).get("ended")
            if ended and not (stopped_by_signal(folder) and _by_signal(ended)):
                continue
            inbox = root / launch.INBOX
            inbox.mkdir(parents=True, exist_ok=True)
            log = inbox / f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')}.log"
            command = [sys.executable, "-P", "-m", "agent_arena.detached", "--adopt", str(folder)]
            launch.spawn(command, log)
        except (ArenaError, OSError, ValueError, KeyError) as exc:
            print(f"{folder.name} could not go on by itself: {exc}", file=sys.stderr)
            continue
        print(f"{folder.name} was interrupted. It goes on by itself.", file=sys.stderr)
        names.append(folder.name)
    return names


def _adopt(folder: Path) -> int:
    """Take over a run whose supervisor is gone, with the time that it had left."""
    with _sole(folder):
        why = _cut_off(folder, booted())
        sign, saved = sign_of_life(folder), _checkpoint(folder)
        if not why:
            raise ArenaError(f"{folder.name} was not cut off")
        deadline, owner = time.time() + sign["left"], saved["owner"]
        limit = ending.time_limit(saved, sign)
        if not _interrupted(folder, owner, deadline, why):
            # Do not try this at every start.
            _sign(folder, deadline, sign["resumes"], limit=limit, over=True)
            raise ArenaError(f"{folder.name} cannot go on by itself")
        _sign(folder, deadline, sign["resumes"] + 1, limit=limit, why=why)
        print(f"{folder.name} goes on after a {why}.", flush=True)
        again = _again(folder, owner)
        code = _supervise(folder, again, deadline, why, limit=limit, grace=GRACE)
        if code in (0, 1, 4) and not stop_requested(folder) and not pause_requested(folder):
            # The restart may have taken the queue worker as well as this supervisor.
            from . import jobs

            try:
                jobs.ensure_worker(folder.parent, recovered=folder.name)
            except (ArenaError, OSError) as exc:
                print(f"Could not continue the queue: {exc}", file=sys.stderr)
        return code


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--recover-owner", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--adopt", type=Path, help=argparse.SUPPRESS)
    flow.add_arguments(parser)
    args = parser.parse_args(argv)
    try:
        if args.worker:
            if not args.resume and any(
                path.name not in (ALIVE_FILE, ALIVE_FILE + ".tmp", SUPERVISOR_LOCK)
                for path in args.worker.iterdir()
            ):
                raise ArenaError("a new workflow needs its own empty run directory")
            return flow.run(
                args,
                supervisor_pid=os.getppid(),
                new_dir=None if args.resume else args.worker,
                recover_owner=args.recover_owner,
            )
        if args.adopt:
            return _adopt(args.adopt)
        root = Path(args.out) if args.out else DEFAULT_RUN_ROOT
        folder = flow.find_run(root, args.resume) if args.resume else None
        saved = _checkpoint(folder) if folder else None
        spec = saved["spec"] if saved else flow.load(args.spec, root)
        checked = validate(flow._with_limits(spec, args.limit))
        if checked.spec.get("overnight") is not True:
            raise ArenaError("only overnight workflows can be supervised")
        spent = ending.used(saved, sign_of_life(folder)) if folder and saved else 0.0
        limit = checked.limits.minutes * 60
        deadline = time.time() + limit - spent
        if deadline <= time.time():
            raise ArenaError("time limit reached. Raise the minutes limit to carry on")
        folder = folder or new_run_dir(root, "flow").resolve()
        return supervise(folder, argv, deadline, limit=limit, grace=GRACE)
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
