"""``team ask``: send one question to several agents at once and watch them answer.

This is the smallest thing built on ``run_agents``: no layers, no checks. It exists to prove
that Claude and GPT agents can run side by side through one boundary, with every step in one
event log.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation
from importlib import resources
from pathlib import Path
from typing import Any, TextIO

from .agents import PROVIDERS, AgentError, AgentResult, AgentSpec, run_agents
from .errors import ArenaError
from .events import RUN, EventLog, read_events
from .pricing import ENV_VAR, PriceTable, default_pricing_path, load_price_table
from .process import ProcessRunner
from .runs import DEFAULT_RUN_ROOT, EVENTS_FILE, cancel_now, new_run_dir, stoppable


def parse_agent(
    value: str,
    index: int,
    question: str,
    args: argparse.Namespace,
    cwd: Path | None = None,
    session: str | None = None,
) -> AgentSpec:
    """``provider:model`` -> a spec. ``scripted`` needs no model.

    The agent may read what is under ``cwd`` (a project, or an empty folder of its own) and
    nothing else. Its session is kept, so the conversation can be carried on.
    """
    provider, _, model = value.partition(":")
    if provider not in PROVIDERS:
        raise AgentError(f"--agent {value!r}: provider must be one of {', '.join(PROVIDERS)}")
    if provider != "scripted" and not model:
        raise AgentError(f"--agent {value!r}: write it as provider:model")
    return AgentSpec(
        agent_id=f"{provider}-{index}",
        provider=provider,
        model=model,
        task=question,
        system=args.system,
        effort=args.effort,
        timeout_seconds=args.timeout,
        max_output_tokens=args.max_output_tokens,
        cwd=cwd or Path.cwd(),
        access="read" if cwd is not None and provider in ("claude", "codex") else "none",
        remember=provider in ("claude", "codex"),
        session=session,
    )


def format_usd(value: str | None, estimated: bool = False) -> str:
    """Display form only; the event log keeps the exact figure.

    ``estimated`` marks a figure worked out from API list prices (the run itself was on a
    subscription), as opposed to one the provider reported.
    """
    try:
        if not value:
            return "cost unknown"
        amount = f"${Decimal(value):.4f}"
        return f"≈{amount} at API prices" if estimated else amount
    except InvalidOperation:
        return "cost unknown"


class LivePrinter:
    """Print each agent's answer line by line as it arrives, labelled with the agent's id."""

    def __init__(self, out: TextIO) -> None:
        self._out = out
        self._partial: dict[str, str] = {}

    def __call__(self, event: dict[str, Any]) -> None:
        agent, kind = event["agent"], event["kind"]
        if kind == "agent_started":
            self._line(agent, f"started · {event['provider']} · {event['model'] or 'no model'}")
        elif kind == "text":
            *lines, rest = (self._partial.get(agent, "") + event["text"]).split("\n")
            self._partial[agent] = rest
            for line in lines:
                self._line(agent, line)
        elif kind == "tool":
            self._line(agent, f"· tool {event['name']} {event.get('detail', '')}".rstrip())
        elif kind in {"error", "note"}:
            self._line(agent, f"! {event['message']}")
        elif kind == "code":
            self._line(agent, f"· ran Python (run {event['round']}, exit {event['exit_code']})")
            for line in str(event["output"]).splitlines()[:12]:
                self._line(agent, f"  | {line}")
        elif kind == "check":
            detail = f" · {event['detail']}" if event.get("detail") else ""
            self._line(agent, f"check {event['name']}: {event['status']}{detail}")
        elif kind == "agent_finished":
            rest = self._partial.pop(agent, "")
            if rest:  # the last line had no trailing newline
                self._line(agent, rest)
            cost = format_usd(event.get("cost_usd"), event.get("cost_source") == "table")
            if event.get("cost_note"):
                cost += f" ({event['cost_note']})"
            elif not event.get("cost_usd") and event.get("cost_missing"):
                cost += f" ({event['cost_missing'][0]})"
            state = "done" if event["ok"] else "FAILED"
            self._line(agent, f"{state} · {event['duration_seconds']}s · {cost}")

    def _line(self, agent: str, text: str) -> None:
        print(f"[{agent}] {text}", file=self._out, flush=True)


def load_prices(path: str | None) -> PriceTable | None:
    if path:
        chosen = Path(path).expanduser()
        if not chosen.is_file():
            raise ArenaError(f"pricing file not found: {chosen}")
        return load_price_table(chosen)
    chosen = default_pricing_path()
    if chosen.is_file():
        return load_price_table(chosen)
    if os.environ.get(ENV_VAR):  # pointed somewhere on purpose, and nothing is there
        return None
    # No table of the user's own: estimate with the list prices shipped with the tool.
    with resources.as_file(resources.files("agent_arena").joinpath("prices.toml")) as packaged:
        return load_price_table(packaged)


def earlier_sessions(root: Path, wanted: str) -> tuple[str, dict[str, str]]:
    """The run being carried on, and the session each of its agents left: model -> session.

    A conversation is a chain of runs. Each agent's session is its provider's own record of
    the conversation so far, so carrying on costs no re-reading and loses nothing.
    """
    run_dir = Path(wanted).expanduser()
    if not (run_dir / EVENTS_FILE).is_file():
        run_dir = root.expanduser() / Path(wanted).name
    if not (run_dir / EVENTS_FILE).is_file():
        raise ArenaError(f"--continue {wanted}: no such run")
    models: dict[str, str] = {}
    sessions: dict[str, str] = {}
    for event in read_events(run_dir / EVENTS_FILE):
        if event.get("kind") == "agent_started":
            model = str(event.get("model") or "")
            models[str(event["agent"])] = f"{event.get('provider')}:{model}" if model else ""
        elif event.get("kind") == "agent_finished" and event.get("session"):
            sessions[models.get(str(event["agent"]), "")] = str(event["session"])
    if not sessions:
        raise ArenaError(
            f"{run_dir.name} kept no session to carry on (it was run before conversations "
            "could be continued, or by a provider that has none)"
        )
    return run_dir.name, sessions


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("question", help="the question, or a path to a file containing it")
    parser.add_argument(
        "--agent",
        action="append",
        required=True,
        metavar="PROVIDER:MODEL",
        help=f"repeat once per agent; providers: {', '.join(PROVIDERS)}",
    )
    parser.add_argument("--system", default="", help="instructions given to every agent")
    parser.add_argument(
        "--cwd",
        help="a folder the agents may read (a project); without it each run gets an empty "
        "folder of its own, never your home folder",
    )
    parser.add_argument(
        "--continue",
        dest="continues",
        metavar="RUN",
        help="carry on the conversation of an earlier `team ask` run (its folder or its name): "
        "each agent picks up its own session where it left off",
    )
    parser.add_argument("--parallel", type=int, default=3, help="agents running at once")
    parser.add_argument("--effort", help="reasoning effort, passed to providers that take one")
    parser.add_argument("--timeout", type=int, default=600, help="seconds per agent")
    parser.add_argument("--max-output-tokens", type=int, default=8000)
    parser.add_argument("--out", help=f"run directory root (default {DEFAULT_RUN_ROOT})")
    parser.add_argument("--pricing", help="pricing TOML used to cost API and Codex calls")
    parser.add_argument("--quiet", action="store_true", help="do not print the live stream")
    parser.add_argument("--json", action="store_true", help="print the results as JSON")


def run(args: argparse.Namespace, out: TextIO | None = None) -> int:
    stream = out or sys.stdout
    supplied = Path(args.question).expanduser()
    question = supplied.read_text(encoding="utf-8") if supplied.is_file() else args.question
    root = Path(args.out) if args.out else DEFAULT_RUN_ROOT
    earlier, sessions = earlier_sessions(root, args.continues) if args.continues else ("", {})
    run_dir = new_run_dir(root, "ask")
    if args.cwd:
        cwd = Path(args.cwd).expanduser().resolve()
        if not cwd.is_dir():
            raise ArenaError(f"--cwd {args.cwd}: no such folder")
    else:
        cwd = run_dir / "scratch"  # somewhere of its own: never the folder it was started in
        cwd.mkdir()
    specs = [
        parse_agent(value, index, question, args, cwd, sessions.get(value))
        for index, value in enumerate(args.agent, 1)
    ]
    listener = None if args.quiet or args.json else LivePrinter(stream)
    with EventLog(run_dir / EVENTS_FILE, listener) as log:
        log.emit(
            RUN,
            "run_started",
            mode="ask",
            agents=[spec.agent_id for spec in specs],
            models=list(args.agent),
            question=question,
            cwd=str(cwd) if args.cwd else None,
            continues=earlier or None,
            parallel=args.parallel,
        )
        runner = ProcessRunner()
        with stoppable(run_dir, runner) as cancel:
            pool = ThreadPoolExecutor(max_workers=1)
            job = pool.submit(
                run_agents,
                specs,
                log,
                parallel=args.parallel,
                runner=runner,
                prices=load_prices(args.pricing),
                cancel=cancel,
            )
            try:
                results = job.result()
            except KeyboardInterrupt:  # Ctrl-C: stop the agents, then finish the log normally
                cancel_now(cancel, runner)
                results = job.result()
            finally:
                pool.shutdown()
            stopped = cancel.is_set()
        log.emit(RUN, "run_finished", ok=all(result.ok for result in results), stopped=stopped)
    _report(results, run_dir, stream, as_json=args.json)
    return 0 if all(result.ok for result in results) else 3


def _report(results: list[AgentResult], run_dir: Path, out: TextIO, *, as_json: bool) -> None:
    if as_json:
        payload = {
            "run_dir": str(run_dir),
            "agents": [
                {
                    "agent": result.agent_id,
                    "ok": result.ok,
                    "error": result.error,
                    "text": result.text,
                    "cost_usd": result.cost_usd,
                    "duration_seconds": result.duration_seconds,
                }
                for result in results
            ],
        }
        print(json.dumps(payload, indent=2), file=out)
        return
    print(file=out)
    for result in results:
        cost = format_usd(result.cost_usd, result.cost_source == "table")
        if result.cost_usd is None and result.cost_missing:
            cost += f" ({result.cost_missing[0]})"
        state = "ok" if result.ok else f"FAILED ({result.error})"
        print(f"{result.agent_id}: {state} · {result.duration_seconds}s · {cost}", file=out)
    print(f"Event log: {run_dir / EVENTS_FILE}", file=out)
    print(f"Watch it:  team watch {run_dir}", file=out)
