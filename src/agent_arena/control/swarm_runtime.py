"""Foreground owner of bounded worker processes for one durable execution graph."""

from __future__ import annotations

import queue
import signal
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING, Any

from agent_arena.process import ProcessRunner, ProcessTerminationError

from . import swarm_transport as transport

if TYPE_CHECKING:
    from .swarm import GraphLedger


GLOBAL_LIMIT = 6
TERMINAL = {"cancelled", "failed", "verified", "needs_review", "stopped"}
CONTROL_INTERVAL = 0.5
STARTUP_GRACE = 25.0
HEARTBEAT_GRACE = transport.HEARTBEAT * 5


@dataclass
class _Attempt:
    claim: dict[str, Any]
    runner: ProcessRunner
    future: Future[dict[str, Any]]
    cancellation_requested: bool = False
    heartbeat_deadline: float = field(default_factory=lambda: time.monotonic() + STARTUP_GRACE)
    heartbeat_lost: bool = False


@contextmanager
def _signals() -> Iterator[Callable[[], bool]]:
    requested = False

    def mark(*_: object) -> None:
        # Signal handlers must not wait for the SQLite or process-registry lock.
        nonlocal requested
        requested = True

    previous = {}
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous[sig] = signal.signal(sig, mark)
    try:
        yield lambda: requested
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def _cancel(runners: dict[str, ProcessRunner]) -> set[str]:
    """Signal all affected groups promptly and wait for their cleanup receipts."""
    failed = set()
    if runners:
        with ThreadPoolExecutor(max_workers=min(len(runners), GLOBAL_LIMIT)) as pool:
            futures = {key: pool.submit(runner.cancel_all) for key, runner in runners.items()}
            for key, future in futures.items():
                try:
                    future.result()
                except ProcessTerminationError:
                    failed.add(key)
    return failed


def _machines(
    ledger: GraphLedger, graph: dict[str, Any], run_id: str, interrupted: Callable[[], bool]
) -> list[dict[str, Any]]:
    workers = [{"host": None, "capacity": transport.CAPACITY}, *ledger.workers()]
    machines: list[dict[str, Any]] = []
    own_attempts = {n.get("attempt_id") for n in graph["nodes"] if n["state"] == "running"}

    def admit(row: dict[str, Any], report: dict[str, Any]) -> None:
        foreign = sum(task["attempt_id"] not in own_attempts for task in report["active_tasks"])
        free_slots = max(0, report["capacity"] - foreign)
        # Match the existing Git scheduler's 512 MiB low-memory dispatch hold.
        memory = report["available_memory_bytes"]
        capacity = 0 if memory is not None and memory < 512 * 1024**2 else free_slots
        machines.append(
            dict(
                host=row["host"],
                capacity=min(capacity, row["capacity"]),
                providers=[p for p, status in report["providers"].items() if status["available"]],
                report=report,
            )
        )

    wake = threading.Event()
    probes = {}
    runners = {}
    with ThreadPoolExecutor(max_workers=GLOBAL_LIMIT) as pool:
        for row in workers:
            host = row["host"]
            if host is None and set(graph["providers"]) == {"offline"}:
                admit(row, transport.local_capabilities(("offline",)))
                continue
            runner = ProcessRunner()
            future = pool.submit(transport.probe_worker, host, runner=runner)
            future.add_done_callback(lambda _: wake.set())
            probes[future] = row
            runners[host or "local"] = runner
        try:
            while probes:
                wake.clear()
                if interrupted() or ledger.maintain(run_id)["state"] != "running":
                    break
                for future in list(probes):
                    if not future.done():
                        continue
                    row = probes.pop(future)
                    runners.pop(row["host"] or "local")
                    try:
                        report = future.result()
                    except (OSError, ValueError):
                        # A missing or unreachable machine cannot advertise capacity.
                        continue
                    admit(row, report)
                if probes:
                    wake.wait(CONTROL_INTERVAL)
        finally:
            failures = _cancel(runners)
            if failures:
                raise ProcessTerminationError("Could not confirm worker probe cleanup")
    # Restore registration order so the same free slots have a deterministic tie-break.
    order = {row["host"]: i for i, row in enumerate(workers)}
    return sorted(machines, key=lambda row: order[row["host"]])


def _invoke(
    claim: dict[str, Any], runner: ProcessRunner, heartbeat: Callable[[], None]
) -> dict[str, Any]:
    options = {
        k: claim[k] for k in ("attempt_id", "lease", "provider", "model", "prompt", "timeout")
    }
    try:
        if claim["host"] is None:
            return transport.dispatch_local(**options, runner=runner, on_heartbeat=heartbeat)
        return transport.dispatch_remote(
            claim["host"], **options, runner=runner, on_heartbeat=heartbeat
        )
    except InterruptedError:
        return transport._fail(claim["model"], "cancelled")
    except ValueError:
        return transport._fail(claim["model"], "invalid_request")


def run_graph(ledger: GraphLedger, run_id: str, *, resume: bool = False) -> dict[str, Any]:
    """Run until terminal, paused and drained, or interrupted. SQLite owns the verdict."""
    with ledger.scheduler_lock(), _signals() as interrupted:
        graph = ledger.get(run_id)
        if graph["state"] in TERMINAL or (graph["state"] == "paused" and not resume):
            return ledger.maintain(run_id)
        if ledger.halted():
            raise ValueError("global stop is set")
        if ledger.other_leases(run_id):
            raise ValueError("another run has an outstanding worker lease in this state directory")
        if resume and graph["state"] == "paused":
            ledger.control(run_id, "resume")
        graph = ledger.activate(run_id)
        if graph["state"] != "running":
            return graph
        try:
            machines = _machines(ledger, graph, run_id, interrupted)
            ledger.record_machines(run_id, machines)
        except BaseException:
            ledger.interrupt(run_id)
            raise
        active: dict[str, _Attempt] = {}
        beats: queue.SimpleQueue[tuple[str, str]] = queue.SimpleQueue()
        wake = threading.Event()
        unconfirmed: set[str] = set()
        parked = False

        def record_beat(ident: str, lease: str) -> None:
            beats.put((ident, lease))
            wake.set()

        def stop_attempts(attempts: list[_Attempt]) -> None:
            runners = {}
            for item in attempts:
                if not item.cancellation_requested and not item.future.done():
                    item.cancellation_requested = True
                    runners[item.claim["attempt_id"]] = item.runner
            unconfirmed.update(_cancel(runners))

        with ThreadPoolExecutor(max_workers=GLOBAL_LIMIT) as pool:
            try:
                while True:
                    wake.clear()
                    if (interrupted() or unconfirmed) and not parked:
                        ledger.interrupt(run_id)
                        parked = True
                    while not beats.empty():
                        ident, lease = beats.get()
                        if ident in active:
                            ledger.heartbeat(run_id, ident, lease)
                            active[ident].heartbeat_deadline = time.monotonic() + HEARTBEAT_GRACE
                    graph = ledger.maintain(run_id)
                    state = graph["state"]
                    live = {
                        node.get("attempt_id")
                        for node in graph["nodes"]
                        if node["state"] == "running"
                    }
                    cancel = []
                    for key, item in active.items():
                        if parked or state in TERMINAL or key not in live:
                            cancel.append(item)
                        elif not item.future.done() and time.monotonic() >= item.heartbeat_deadline:
                            item.heartbeat_lost = True
                            cancel.append(item)
                    stop_attempts(cancel)
                    for ident, item in list(active.items()):
                        if not item.future.done():
                            continue
                        del active[ident]
                        try:
                            response = item.future.result()
                        except ProcessTerminationError:
                            if not item.heartbeat_lost or item.runner.active_count():
                                unconfirmed.add(ident)
                                continue
                            response = transport._fail(item.claim["model"], "transport_unavailable")
                        if item.heartbeat_lost:
                            # Loss of a worker receipt reserves its lease until its
                            # independent deadline and cleanup grace have elapsed.
                            response.update(
                                status="failed",
                                text="",
                                error="transport_unavailable",
                                reason="heartbeat_timeout",
                            )
                        elif (
                            item.cancellation_requested
                            and not response.get("worker_confirmed")
                            and item.runner.termination_evidence()
                        ):
                            # The local SSH process stopped, but the Air may be asleep.
                            unconfirmed.add(ident)
                        if ident not in unconfirmed:
                            ledger.finish(run_id, ident, item.claim["lease"], response)
                    if unconfirmed and not parked:
                        continue
                    graph = ledger.maintain(run_id)
                    if not active and (parked or graph["state"] != "running"):
                        if unconfirmed:
                            for attempt_id in sorted(unconfirmed):
                                ledger.unconfirmed(run_id, attempt_id)
                            graph = ledger.get(run_id)
                        return graph
                    if not parked and graph["state"] == "running":
                        while len(active) < GLOBAL_LIMIT and not interrupted():
                            claim = ledger.claim(run_id, machines)
                            if not claim:
                                break
                            runner = ProcessRunner()
                            ident, lease = claim["attempt_id"], claim["lease"]
                            future = pool.submit(
                                _invoke,
                                claim,
                                runner,
                                partial(record_beat, ident, lease),
                            )
                            active[ident] = _Attempt(claim, runner, future)
                            future.add_done_callback(lambda _: wake.set())
                    # Worker completions wake us immediately. The bounded wait also
                    # sees an operator's changes in a separate Terminal process.
                    wake_at = graph.get("wake_at") or (time.time() + CONTROL_INTERVAL)
                    wake.wait(max(0.05, min(CONTROL_INTERVAL, wake_at - time.time())))
            except BaseException:
                # Keep leases for recovery until the worker has a confirmed outcome.
                try:
                    ledger.interrupt(run_id)
                finally:
                    stop_attempts(list(active.values()))
                raise
