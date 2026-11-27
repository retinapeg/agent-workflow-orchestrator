"""Terminal commands for the desktop swarm coordinator and its SSH worker."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..providers.swarm_cli import PROVIDERS

if TYPE_CHECKING:
    from .swarm import GraphLedger


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="team swarm", description=__doc__)
    checkout = Path(__file__).resolve().parents[3]
    root = checkout if (checkout / "src/agent_arena").is_dir() else Path.cwd()
    parser.add_argument(
        "--home",
        type=Path,
        default=root / ".arena-control/swarm",
        help="coordinator state directory (default: .arena-control/swarm in the checkout)",
    )
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("doctor", help="inspect local CLI authentication and worker capacity")
    submit = commands.add_parser("submit", help="store an objective and print its run ID")
    submit.add_argument("objective")
    submit.add_argument(
        "--agent",
        action="append",
        metavar="PROVIDER[:ROLE]",
        help="add an independent branch (repeatable, default: codex)",
    )
    submit.add_argument(
        "--model",
        action="append",
        metavar="PROVIDER=MODEL",
        help="set a model for one provider (repeatable)",
    )
    submit.add_argument("--synthesiser", choices=PROVIDERS, help="provider to join the answers")
    submit.add_argument("--critic", choices=PROVIDERS, help="provider to critique the candidate")
    submit.add_argument(
        "--adaptive",
        action="store_true",
        help="try the first solver and escalate only if the public check fails or is absent",
    )
    submit.add_argument(
        "--repair-critic",
        choices=PROVIDERS,
        help="use this critic only for failed-check refinement",
    )
    submit.add_argument("--max-rounds", type=int, default=3, help="refinement rounds (0 to 3)")
    submit.add_argument("--max-agents", type=int, default=16, help="total provider call budget")
    submit.add_argument("--parallel", type=int, default=6, help="concurrent calls (1 to 6)")
    submit.add_argument("--machine-limit", type=int, default=3, help="concurrent calls per machine")
    submit.add_argument(
        "--provider-limit", type=int, default=2, help="concurrent calls per provider"
    )
    submit.add_argument("--max-depth", type=int, default=12, help="maximum dependency depth")
    submit.add_argument("--timeout", type=int, default=90, help="seconds per call (maximum 600)")
    submit.add_argument("--time-limit", type=int, default=600, help="seconds for the run")
    submit.add_argument(
        "--allow-delegation",
        action="store_true",
        help="allow scheduler-validated subtask proposals",
    )
    submit.add_argument(
        "--answer-sha256",
        metavar="HEX",
        help="expected SHA-256 digest for deterministic answer verification",
    )
    submit.add_argument("--key", help="idempotency key for this submission")
    for action, description in (
        ("start", "execute a submitted run in the foreground"),
        ("pause", "pause new dispatches for a run"),
        ("resume", "resume dispatch and execution in the foreground"),
        ("cancel", "cancel a run or one of its tasks"),
        ("graph", "inspect the persisted task graph"),
        ("resources", "show call budgets, usage and costs"),
        ("export", "write the experiment record to standard output as JSON"),
        ("events", "write events in order as JSON Lines"),
    ):
        command = commands.add_parser(action, help=description)
        command.add_argument("run", metavar="RUN")
        if action == "cancel":
            command.add_argument("task", metavar="TASK", nargs="?")
        if action == "events":
            command.add_argument(
                "--follow", action="store_true", help="follow until the run pauses or ends"
            )
    agents = commands.add_parser("agents", help="list active agents for one run or all runs")
    agents.add_argument("run", metavar="RUN", nargs="?")
    reassign = commands.add_parser(
        "reassign", help="change a pending task's provider before dispatch"
    )
    reassign.add_argument("run", metavar="RUN")
    reassign.add_argument("task", metavar="TASK")
    reassign.add_argument("provider", choices=PROVIDERS)
    commands.add_parser("stop", help="request a global emergency stop")
    reset = commands.add_parser(
        "confirm-quota-reset",
        help="clear a quota hold after verifying provider allowance has reset",
    )
    reset.add_argument("provider", choices=PROVIDERS)
    commands.add_parser("clear-stop", help="clear the global emergency stop")
    enroll = commands.add_parser("worker-add", help="probe and register a private SSH host")
    enroll.add_argument("host", metavar="HOST")
    enroll.add_argument(
        "--capacity",
        type=int,
        metavar="N",
        default=None,
        help="maximum simultaneous tasks (default: reported capacity)",
    )
    commands.add_parser("workers", help="list registered workers from the local ledger")
    commands.add_parser("worker-stdio", help="serve one structured request on standard input")
    return parser


def _pairs(values: list[str], separator: str) -> list[tuple[str, str]]:
    pairs = []
    for entry in values:
        provider, delimiter, value = entry.partition(separator)
        if separator == ":" and (not delimiter or value == "solver"):
            value = "independent_solver"
        if provider not in PROVIDERS or not value.strip():
            raise ValueError(f"invalid provider declaration: {entry}")
        pairs.append((provider, value.strip()))
    return pairs


def _public(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: _public(v) for k, v in value.items() if k not in {"lease", "lease_token", "token"}
        }
    if isinstance(value, (list, tuple)):
        return [_public(v) for v in value]
    return value


def _print(value: Any, *, line: bool = False) -> None:
    print(json.dumps(_public(value), indent=None if line else 2, allow_nan=False), flush=True)


def _summary(graph: dict[str, Any]) -> dict[str, Any]:
    final = next(node for node in graph["nodes"] if node["id"] == graph["final"])
    summary = {key: graph[key] for key in ("id", "state", "calls")}
    summary["answer"] = final.get("result", {}).get("answer")
    for field in ("reason", "cleanup_unconfirmed"):
        if graph.get(field):
            summary[field] = graph[field]
    return summary


def _events(ledger: GraphLedger, run: str, follow: bool) -> None:
    from .swarm import TERMINAL

    after = 0
    while True:
        graph = ledger.get(run)
        for event in ledger.events(run, after=after):
            _print(event, line=True)
            after = event["id"]
        if not follow or graph["state"] in TERMINAL | {"paused"}:
            return
        time.sleep(1)


def _dispatch(args: argparse.Namespace) -> int:
    from .swarm_transport import CAPACITY, probe_worker, worker_stdio

    if args.action == "worker-stdio":
        return worker_stdio()
    if args.action == "doctor":
        _print(probe_worker())
        return 0

    from .swarm import GraphLedger

    ledger = GraphLedger(args.home.expanduser().resolve())
    if args.action == "submit":
        model_pairs = _pairs(args.model or [], "=")
        if len(dict(model_pairs)) != len(model_pairs):
            raise ValueError("declare each provider model only once")
        graph = ledger.submit(
            args.objective,
            _pairs(args.agent or ["codex"], ":"),
            models=dict(model_pairs),
            synthesiser=args.synthesiser,
            critic=args.critic,
            repair_critic=args.repair_critic,
            adaptive=args.adaptive,
            max_rounds=args.max_rounds,
            max_agents=args.max_agents,
            parallel=args.parallel,
            machine_limit=args.machine_limit,
            provider_limit=args.provider_limit,
            max_depth=args.max_depth,
            timeout=args.timeout,
            time_limit=args.time_limit,
            allow_delegation=args.allow_delegation,
            answer_sha256=args.answer_sha256,
            key=args.key,
        )
        print(graph["id"])
    elif args.action in ("start", "resume"):
        from .swarm_runtime import run_graph

        graph = run_graph(ledger, args.run, resume=args.action == "resume")
        _print(_summary(graph))
        if graph.get("cleanup_unconfirmed") or graph["state"] != "verified":
            return 3
    elif args.action in ("pause", "cancel"):
        graph = ledger.control(args.run, args.action, getattr(args, "task", None))
        _print(_summary(graph))
    elif args.action == "reassign":
        ledger.reassign(args.run, args.task, args.provider)
        _print({"run": args.run, "task": args.task, "provider": args.provider})
    elif args.action in ("stop", "clear-stop"):
        stop = args.action == "stop"
        ledger.emergency(stop)
        _print({"emergency_stop_requested": stop})
    elif args.action == "agents":
        graphs = [ledger.get(args.run)] if args.run else ledger.graphs()
        _print(
            [
                {"run": graph["id"], **node}
                for graph in graphs
                for node in graph["nodes"]
                if node["state"] in {"running", "interrupting"}
            ]
        )
    elif args.action == "graph":
        _print(ledger.get(args.run))
    elif args.action == "resources":
        _print(ledger.resources(args.run))
    elif args.action == "export":
        _print(ledger.export(args.run))
    elif args.action == "events":
        _events(ledger, args.run, args.follow)
    elif args.action == "worker-add":
        if args.host == "local":
            raise ValueError("local is reserved for the coordinator")
        if args.capacity is not None and not 1 <= args.capacity <= CAPACITY:
            raise ValueError(f"capacity must be between 1 and {CAPACITY}")
        report = probe_worker(args.host)
        capacity = report["capacity"] if args.capacity is None else args.capacity
        if not 1 <= capacity <= report["capacity"]:
            raise ValueError(f"requested capacity must be between 1 and {report['capacity']}")
        ledger.register(args.host, capacity)
        _print({"host": args.host, "capacity": capacity, "report": report})
    elif args.action == "confirm-quota-reset":
        _print(ledger.confirm_quota_reset(args.provider))
    elif args.action == "workers":
        _print(ledger.workers())
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return _dispatch(args)
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        return 1
    except (KeyError, OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        print(f"team swarm: {exc}", file=sys.stderr)
    return 2
