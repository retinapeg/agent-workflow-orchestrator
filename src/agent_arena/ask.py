"""``team ask``: send one question to several agents at once and watch them answer.

This is the smallest thing built on ``run_agents``: no layers, no checks. It exists to prove
that Claude and GPT agents can run side by side through one boundary, with every step in one
event log.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from importlib import resources
from pathlib import Path
from typing import Any, TextIO

from . import ending
from .agents import PROVIDERS, AgentError, AgentResult, AgentSpec, run_agents
from .errors import ArenaError
from .events import RUN, EventLog, being_written, read_events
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


@dataclass(frozen=True)
class Conversation:
    """One snapshot. Keep provider session IDs out of requests, commands and errors."""

    folder: Path
    models: list[str]
    sessions: dict[str, str] = field(repr=False)
    fingerprint: str

    @property
    def name(self) -> str:
        return self.folder.name

    def digest_for(self, selected: list[str]) -> str:
        if (
            not selected
            or len(set(selected)) != len(selected)
            or any(model not in self.sessions for model in selected)
        ):
            raise ArenaError("Stale conversation. A selected model has no unique saved session.")
        # A provider may mutate its session even on a failed or interrupted reply.
        # Its first child already advances that turn. Other models remain independent.
        for child in self.folder.parent.iterdir():
            path = child / EVENTS_FILE
            if (
                child == self.folder
                or child.is_symlink()
                or path.is_symlink()
                or not path.is_file()
            ):
                continue
            try:
                with path.open("rb") as handle:
                    started = json.loads(handle.readline())
            except (FileNotFoundError, NotADirectoryError, ValueError):
                continue
            if not isinstance(started, dict) or started.get("continues") != self.name:
                continue
            used = started.get("models")
            if not isinstance(used, list) or not used or any(model in used for model in selected):
                raise ArenaError(
                    "Stale conversation. A follow-up already started. "
                    "Open the latest answer or ask a new question."
                )
        stamp = json.dumps([self.name, self.fingerprint, selected])
        return hashlib.sha256(stamp.encode()).hexdigest()


@contextmanager
def _reserve_turn(prior: Conversation | None) -> Iterator[None]:
    """Serialize the last check and the flushed child header, never the provider call."""
    if prior is None:
        yield
        return
    with (prior.folder / EVENTS_FILE).open("rb") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ArenaError("A follow-up is starting. Check the latest answer.") from exc
        yield


def _conversation_events(path: Path) -> Iterator[dict[str, Any]]:
    try:
        yield from read_events(path)
    except (TypeError, UnicodeError) as exc:
        raise ArenaError("This conversation log is damaged. Ask a new question.") from exc


def folder_identity(folder: Path) -> str:
    """A replacement directory at a familiar path is a different project."""
    try:
        info = folder.stat()
    except OSError as exc:
        raise ArenaError("The selected folder is unavailable. Choose it again.") from exc
    return f"{info.st_dev}:{info.st_ino}"


def earlier_sessions(root: Path, wanted: str, cwd: str, *, cli: bool = False) -> Conversation:
    """Read a completed question once, deriving its fingerprint and sessions together."""
    if not wanted.strip():
        raise ArenaError("Choose a conversation from the run history.")
    folder = root.expanduser() / wanted
    if cli:
        explicit = Path(wanted).expanduser()
        if "/" in wanted or not (folder / EVENTS_FILE).is_file():
            folder = explicit
        elif (explicit / EVENTS_FILE).is_file() and not folder.samefile(explicit):
            raise ArenaError("Two conversations match that name. Supply the full --continue path.")
    elif wanted in (".", "..") or Path(wanted).name != wanted:
        raise ArenaError("Choose a conversation from the run history.")
    path = folder / EVENTS_FILE
    if not cli and (folder.is_symlink() or path.is_symlink()):
        raise ArenaError("Choose a conversation from the run history.")
    invalid = "Choose a successfully completed question to continue."
    if not path.is_file():
        raise ArenaError(invalid)
    if being_written(path):
        raise ArenaError("This turn is in use. Check the latest answer or try again.")
    agents: dict[str, str] = {}
    completed: set[str] = set()
    sessions: dict[str, str] = {}
    fingerprint = hashlib.sha256()
    finished = False
    for index, event in enumerate(_conversation_events(path), 1):
        if event.get("seq") != index or finished:
            raise ArenaError(invalid)
        fingerprint.update(json.dumps(event, sort_keys=True).encode())
        kind, agent = event.get("kind"), str(event.get("agent") or "")
        if index == 1:
            if agent != RUN or kind != "run_started" or event.get("mode") != "ask":
                raise ArenaError(invalid)
            if (event.get("cwd") or event.get("repo") or "") != cwd or (
                event.get("folder_identity")
                and event["folder_identity"] != folder_identity(Path(cwd))
            ):
                raise ArenaError("Stale conversation. Continue in the original project.")
        elif kind in ("run_started", "run_resumed"):
            raise ArenaError(invalid)
        elif kind == "agent_started":
            model = f"{event.get('provider')}:{event.get('model') or ''}"
            if not agent or agent in agents or model in agents.values():
                raise ArenaError(invalid)
            agents[agent] = model
        elif kind == "agent_finished":
            model = agents.get(agent, "")
            if not model or agent in completed or event.get("ok") is not True:
                raise ArenaError(invalid)
            completed.add(agent)
            session = event.get("session")
            if (
                isinstance(session, str)
                and session.strip()
                and model.startswith(("codex:", "claude:"))
                and model.partition(":")[2]
            ):
                sessions[model] = session
        elif kind == "run_finished":
            finished = (
                agent == RUN
                and event.get("ok") is True
                and not (event.get("stopped") or event.get("paused"))
                and event.get("state") in (None, "done", "passed", "unverified")
                and completed == agents.keys()
            )
            if not finished:
                raise ArenaError(invalid)
    if not finished or not sessions:
        raise ArenaError(invalid)
    return Conversation(folder.resolve(), list(agents.values()), sessions, fingerprint.hexdigest())


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--approved", help=argparse.SUPPRESS)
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
        help="continue a successful answer by run name or folder. Use the same --cwd and "
        "select agents that saved a session",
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
    cwd = Path(args.cwd).expanduser().resolve() if args.cwd else None
    if cwd and not cwd.is_dir():
        raise ArenaError(f"--cwd {args.cwd}: no such folder")
    earlier = None
    if args.continues is not None:
        earlier = earlier_sessions(
            root, args.continues or "", str(cwd or ""), cli=args.approved is None
        )
    with ExitStack() as logs:
        with _reserve_turn(earlier):
            digest = earlier.digest_for(args.agent) if earlier else None
            identity = folder_identity(cwd) if cwd else None
            if args.approved is not None:
                from .build import approval
                from .intent import question_destination, repo_head_of

                folder = str(cwd or "")
                head = repo_head_of(folder)
                target = question_destination(folder, head)
                content = [question.removesuffix("\n"), digest, args.agent, args.effort or ""]
                if approval(content, head, target) != args.approved:
                    raise ArenaError(
                        "The approved question, conversation or project changed. Preview again."
                    )
            run_dir = new_run_dir(root, "ask")
            if not cwd:
                cwd = (
                    run_dir / "scratch"
                )  # somewhere of its own: never the folder it was started in
                cwd.mkdir()
            specs = [
                parse_agent(
                    value, index, question, args, cwd, earlier.sessions[value] if earlier else None
                )
                for index, value in enumerate(args.agent, 1)
            ]
            listener = None if args.quiet or args.json else LivePrinter(stream)
            log = logs.enter_context(EventLog(run_dir / EVENTS_FILE, listener))
            log.emit(
                RUN,
                "run_started",
                mode="ask",
                agents=[spec.agent_id for spec in specs],
                models=list(args.agent),
                question=question,
                cwd=str(cwd) if args.cwd else None,
                folder_identity=identity,
                continues=earlier.name if earlier else None,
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
        lost = [(result.agent_id, result.error) for result in results if not result.ok]
        stop = ending.unanswered(lost) if lost and not stopped else None
        ended = {"stop": stop, "final": ending.message(stop)} if stop else {}
        log.emit(RUN, "run_finished", ok=not lost, stopped=stopped, **ended)
    _report(results, run_dir, stream, as_json=args.json, said=ended.get("final"))
    return 0 if all(result.ok for result in results) else 3


def _report(
    results: list[AgentResult], run_dir: Path, out: TextIO, *, as_json: bool, said: Any = None
) -> None:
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
    if said:
        print(said, file=out)
    print(f"Event log: {run_dir / EVENTS_FILE}", file=out)
    print(f"Watch it:  team watch {run_dir}", file=out)
