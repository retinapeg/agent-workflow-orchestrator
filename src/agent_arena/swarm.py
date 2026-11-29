"""``team swarm``: a research question worked by agents arranged in layers.

The shape is one list. ``[1, 3, 9]`` is one lead, three sub-leads and nine workers; each
sub-lead gets three workers. ``[1]`` is a single agent, which is the baseline every larger
shape has to beat.

How a run goes
--------------
1. **Plan, top down.** Every agent that has agents under it splits its task into exactly one
   sub-task per child.
2. **Work.** The bottom layer answers its sub-tasks, all in parallel.
3. **Synthesise, bottom up.** Every agent with children reads their reports and answers its own
   task. The lead's answer is the run's answer.
4. **Check.** Optional commands you supply decide whether the answer is right. A model never
   marks the run correct.

Every model call goes through ``run_agent``, so the whole run is in one event log and shows in
``team watch``.
"""

from __future__ import annotations

import argparse
import json
import shlex
import sys
import tempfile
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, TextIO

from .agents import PROVIDERS, AgentError, AgentResult, AgentSpec, run_agent
from .ask import LivePrinter, format_usd, load_prices
from .coderun import CodeRunner, extract_run_block, tool_instructions
from .errors import ArenaError, ProviderError
from .events import RUN, EventLog, Listener
from .pricing import PriceTable
from .process import ProcessRunner, sanitized_environment
from .providers.api import extract_json_object
from .runs import DEFAULT_RUN_ROOT, EVENTS_FILE, cancel_now, new_run_dir, stoppable

FINAL_MARKER = "FINAL ANSWER:"
DEFAULT_MAX_CALLS = 40
CHECK_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "VIRTUAL_ENV")

# Swarm agents get no tools. Said outright, because a model that assumes it can run code will
# spend its reply announcing a calculation it then cannot perform.
NO_TOOLS = """

You have no tools in this conversation: you cannot run code, search, or read files. Do every \
calculation by reasoning, show the working, and never say you will run or look up something."""

PLAN_SYSTEM = """\
You are coordinating a research team. Split the task you are given into exactly {count} \
sub-tasks that {count} people can work on independently and at the same time.

- Each sub-task must stand on its own. The person doing it sees only what you write, so \
include every definition, convention and constraint they need.
- Make the sub-tasks different from each other: different parts of the problem, or different \
methods on the same part (a direct derivation, a search for a counterexample, a small exactly \
solvable case, a numerical check). Overlap wastes the team.
- Do not solve the task yourself.

Reply with only a JSON object of the form {{"subtasks": ["...", "..."]}} holding exactly \
{count} strings."""

WORK_SYSTEM = """\
You are one researcher in a team. Answer the task as rigorously as you can. Say plainly what \
you established, what you assumed, and what you are unsure of. Be exact and do not pad."""

SYNTHESIS_SYSTEM = """\
You gave your team the sub-tasks below and these are their reports. A report can be wrong, and \
reports can disagree: check them against each other and against your own reasoning before you \
rely on them. Where they disagree, say so, say which you believe, and why.

Now answer your own task. Be exact and do not pad."""

FINAL_INSTRUCTION = f"""

End your reply with one line that starts with "{FINAL_MARKER}" followed by the answer alone, in \
the form the question asks for. Put working, formulas and caveats above that line, not on it."""


@dataclass
class Node:
    id: str
    layer: int
    parent: str | None
    provider: str
    model: str
    children: list[Node] = field(default_factory=list)

    @property
    def plan_id(self) -> str:
        return f"{self.id}:plan"


@dataclass(frozen=True)
class CheckSpec:
    name: str
    argv: tuple[str, ...]


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: str  # PASS, FAIL or UNKNOWN
    detail: str


@dataclass
class SwarmResult:
    ok: bool
    stopped: bool
    answer: str
    final: str | None
    results: list[AgentResult]
    checks: list[CheckResult]

    @property
    def cost_usd(self) -> str | None:
        """The sum when every call that ran is priced; otherwise unknown."""
        ran = [result for result in self.results if result.calls]
        if not ran or any(result.cost_usd is None for result in ran):
            return None
        return str(sum((Decimal(result.cost_usd or "0") for result in ran), Decimal(0)))

    @property
    def cost_estimated(self) -> bool:
        """True when any part of the total is an API-price estimate, not a reported cost."""
        return any(result.cost_source == "table" for result in self.results)


# --------------------------------------------------------------------------- shape


def parse_layers(value: str) -> list[int]:
    try:
        layers = [int(part) for part in value.replace(" ", "").split(",") if part]
    except ValueError as exc:
        raise ArenaError(f"--layers {value!r}: write it like 1,3,9") from exc
    if not layers or layers[0] != 1:
        raise ArenaError("--layers must start with 1 (the lead), for example 1,3,9")
    for above, below in zip(layers, layers[1:], strict=False):
        if below < above:
            raise ArenaError(
                f"--layers {value}: a layer cannot be smaller than the one above it "
                f"({below} < {above}); every agent with a team needs at least one member"
            )
    if any(size < 1 for size in layers):
        raise ArenaError("--layers: every layer needs at least one agent")
    return layers


def parse_models(values: list[str], depth: int) -> list[list[tuple[str, str]]]:
    """One entry per layer; each entry is the provider:model choices that layer rotates through.

    Fewer entries than layers repeats the last one for the layers below.
    """
    if not values:
        raise ArenaError("give at least one --models entry, for example claude:MODEL")
    parsed: list[list[tuple[str, str]]] = []
    for value in values:
        choices = []
        for part in value.split(","):
            provider, _, model = part.strip().partition(":")
            if provider not in PROVIDERS:
                raise ArenaError(
                    f"--models {part!r}: provider must be one of {', '.join(PROVIDERS)}"
                )
            if provider != "scripted" and not model:
                raise ArenaError(f"--models {part!r}: write it as provider:model")
            choices.append((provider, model))
        parsed.append(choices)
    if len(parsed) > depth:
        raise ArenaError(f"{len(parsed)} --models entries but only {depth} layers")
    return parsed + [parsed[-1]] * (depth - len(parsed))


def build_tree(layers: list[int], models: list[list[tuple[str, str]]]) -> Node:
    """Agents in a layer are shared out as evenly as possible among the layer above."""
    provider, model = models[0][0]
    root = Node("lead", 0, None, provider, model)
    above = [root]
    for depth, size in enumerate(layers[1:], start=1):
        current: list[Node] = []
        for index in range(size):
            parent = above[index % len(above)]
            # Rotate within each team, so a team given two models is itself mixed.
            provider, model = models[depth][len(parent.children) % len(models[depth])]
            node = Node(
                f"{parent.id}.{len(parent.children) + 1}", depth, parent.id, provider, model
            )
            parent.children.append(node)
            current.append(node)
        above = current
    return root


def walk(node: Node) -> list[Node]:
    return [node, *(item for child in node.children for item in walk(child))]


def count_calls(root: Node, code_rounds: int = 0) -> int:
    """The most model calls the shape can make.

    Every agent answers once, an agent with a team also plans once, and with code switched on
    each answer can take up to ``code_rounds`` further calls (one after each run).
    """
    nodes = walk(root)
    return len(nodes) * (1 + code_rounds) + sum(1 for node in nodes if node.children)


def describe(root: Node) -> list[dict[str, Any]]:
    """The planned tree, for the event log and the watch page."""
    rows: list[dict[str, Any]] = []
    for node in walk(root):
        base = {"parent": node.parent, "provider": node.provider, "model": node.model}
        role = "lead" if node.parent is None else "sub-lead" if node.children else "worker"
        rows.append({"id": node.id, "role": role, "layer": node.layer, **base})
        if node.children:
            rows.append({"id": node.plan_id, "role": "plan", "layer": node.layer, **base})
            rows[-1]["parent"] = node.id
    return rows


def render_tree(root: Node) -> str:
    lines = []
    for node in walk(root):
        label = f"{node.provider}:{node.model}" if node.model else node.provider
        calls = "plan + synthesise" if node.children else "answer"
        lines.append(f"{'  ' * node.layer}{node.id}  {label}  ({calls})")
    return "\n".join(lines)


# --------------------------------------------------------------------------- the run


def parse_subtasks(text: str, count: int) -> list[str] | None:
    """The planner's sub-tasks, or None if it did not return exactly ``count`` of them."""
    try:
        subtasks = extract_json_object(text).get("subtasks")
    except ProviderError:
        return None
    if not isinstance(subtasks, list) or len(subtasks) != count:
        return None
    cleaned = [item.strip() for item in subtasks if isinstance(item, str) and item.strip()]
    return cleaned if len(cleaned) == count else None


def extract_final(text: str) -> str | None:
    """The text after the last FINAL ANSWER marker, with surrounding markup stripped."""
    position = text.rfind(FINAL_MARKER)
    if position < 0:
        return None
    line = text[position + len(FINAL_MARKER) :].strip().splitlines()
    final = line[0].strip().strip("*_` ").strip() if line else ""
    return final or None


class Swarm:
    def __init__(
        self,
        root: Node,
        question: str,
        log: EventLog,
        *,
        parallel: int = 3,
        runner: ProcessRunner | None = None,
        prices: PriceTable | None = None,
        cancel: threading.Event | None = None,
        clients: dict[str, Any] | None = None,
        effort: str | None = None,
        timeout_seconds: int = 600,
        max_output_tokens: int = 8000,
        scripts: dict[str, tuple[str, ...]] | None = None,
        code: CodeRunner | None = None,
        code_rounds: int = 2,
    ) -> None:
        if parallel < 1:
            raise ArenaError("--parallel must be at least 1")
        self.root, self.question, self.log = root, question, log
        self._gate = threading.BoundedSemaphore(parallel)
        self._runner = runner or ProcessRunner()
        self._prices, self._clients = prices, clients or {}
        self._cancel = cancel or threading.Event()
        self._effort, self._timeout, self._max_tokens = effort, timeout_seconds, max_output_tokens
        self._scripts = scripts or {}
        self._code, self._code_rounds = code, code_rounds
        self._script_turn: dict[str, int] = {}
        self._results: list[AgentResult] = []
        # CLI agents can read files where they start. An empty directory keeps them away
        # from whatever is beside the command, such as a file of exact answers.
        self._agent_dir = Path(tempfile.mkdtemp(prefix="team-swarm-"))
        self._results_lock = threading.Lock()

    def run(self) -> SwarmResult:
        lead = self._solve(self.root, self.question)
        return SwarmResult(
            ok=lead.ok,
            stopped=self._cancel.is_set(),
            answer=lead.text,
            final=extract_final(lead.text),
            results=self._results,
            checks=[],
        )

    def _call(self, node: Node, agent_id: str, system: str, task: str) -> AgentResult:
        spec = AgentSpec(
            agent_id=agent_id,
            provider=node.provider,
            model=node.model,
            task=task,
            system=system,
            parent=node.id if agent_id != node.id else node.parent,
            effort=self._effort,
            timeout_seconds=self._timeout,
            max_output_tokens=self._max_tokens,
            cwd=self._agent_dir,
            script=self._script_for(agent_id),
        )
        with self._gate:  # held only while this one call runs, never while waiting on a team
            result = run_agent(
                spec,
                self.log,
                runner=self._runner,
                prices=self._prices,
                client=self._clients.get(node.provider),
                cancel=self._cancel,
            )
        with self._results_lock:
            self._results.append(result)
        return result

    def _plan_note(self) -> str:
        if self._code is None:
            return ""
        return "\n\nThe people doing the sub-tasks can run Python, so you may ask for computations."

    def _script_for(self, agent_id: str) -> tuple[str, ...]:
        """Scripted provider only. With code on, a script holds one whole reply per call."""
        script = self._scripts.get(agent_id, ())
        if self._code is None or not script:
            return script
        with self._results_lock:
            turn = self._script_turn.get(agent_id, 0)
            self._script_turn[agent_id] = turn + 1
        return (script[min(turn, len(script) - 1)],)

    def _answer(self, node: Node, system: str, task: str) -> AgentResult:
        """One agent's answer to its task, running any code it asks for along the way."""
        closing = FINAL_INSTRUCTION if node.parent is None else ""
        if self._code is None:
            return self._call(node, node.id, system + NO_TOOLS + closing, task)
        system += tool_instructions(self._code, self._code_rounds) + closing
        result = self._call(node, node.id, system, task)
        transcript = ""
        for used in range(1, self._code_rounds + 1):
            code = extract_run_block(result.text) if result.ok else None
            if code is None:
                break
            outcome = self._code.run(code)
            self.log.emit(
                node.id,
                "code",
                round=used,
                code=code,
                output=outcome.output,
                exit_code=outcome.exit_code,
                timed_out=outcome.timed_out,
                seconds=round(outcome.seconds, 3),
            )
            transcript += (
                f"\n\n### Your reply {used}\n{result.text.strip()}"
                f"\n\n### What run {used} printed ({outcome.summary})\n```\n{outcome.output}\n```"
            )
            left = self._code_rounds - used
            status = (
                f"You have {left} run{'s' if left != 1 else ''} left."
                if left
                else "You have no runs left: reply now with your answer and no run block."
            )
            result = self._call(
                node, node.id, system, f"{task}\n\n## Your work so far{transcript}\n\n{status}"
            )
        return result

    def _context(self, node: Node, task: str) -> str:
        if node.parent is None:
            return task
        return f"Overall question, for context only:\n{self.question}\n\nYour task:\n{task}"

    def _solve(self, node: Node, task: str) -> AgentResult:
        if not node.children:
            return self._answer(node, WORK_SYSTEM, self._context(node, task))

        count = len(node.children)
        plan = self._call(
            node,
            node.plan_id,
            PLAN_SYSTEM.format(count=count) + self._plan_note(),
            self._context(node, task),
        )
        subtasks = parse_subtasks(plan.text, count) if plan.ok else None
        if subtasks is None:
            reason = plan.error or f"the plan was not a list of exactly {count} sub-tasks"
            self.log.emit(
                node.id,
                "note",
                message=f"Planning failed ({reason}); each team member gets the whole task.",
            )
            subtasks = [
                f"{task}\n\n(You are member {index} of {count} working on this independently. "
                "Choose your own approach.)"
                for index in range(1, count + 1)
            ]
        with ThreadPoolExecutor(max_workers=count, thread_name_prefix=node.id) as pool:
            reports = list(pool.map(self._solve, node.children, subtasks))

        sections = []
        for child, subtask, report in zip(node.children, subtasks, reports, strict=True):
            body = report.text.strip() or "(no report)"
            if not report.ok:
                body = f"(This member failed: {report.error}. Partial text follows.)\n{body}"
            sections.append(f"### Sub-task given to {child.id}\n{subtask}\n\n### Report\n{body}")
        briefing = f"{self._context(node, task)}\n\n## Your team's reports\n\n" + "\n\n".join(
            sections
        )
        return self._answer(node, SYNTHESIS_SYSTEM, briefing)


# --------------------------------------------------------------------------- checks


def parse_check(value: str) -> CheckSpec:
    name, separator, command = value.partition("=")
    if not separator or not name.strip() or not command.strip():
        raise ArenaError(f"--check {value!r}: write it as name=command")
    try:
        argv = tuple(shlex.split(command))
    except ValueError as exc:
        raise ArenaError(f"--check {value!r}: {exc}") from exc
    return CheckSpec(name.strip(), argv)


def run_checks(
    checks: list[CheckSpec], run_dir: Path, log: EventLog, runner: ProcessRunner, timeout: int
) -> list[CheckResult]:
    """Exit 0 is PASS, exit 1 is FAIL, anything else (including a timeout) is UNKNOWN."""
    paths = {"answer": str(run_dir / "answer.md"), "final": str(run_dir / "final.txt")}
    env = sanitized_environment(
        CHECK_ENV,
        {
            "TEAM_RUN_DIR": str(run_dir),
            "TEAM_ANSWER_FILE": paths["answer"],
            "TEAM_FINAL_FILE": paths["final"],
        },
    )
    results = []
    for check in checks:
        argv = [
            part.replace("{answer}", paths["answer"]).replace("{final}", paths["final"])
            for part in check.argv
        ]
        try:
            done = runner.run(
                argv, cwd=Path.cwd(), timeout_seconds=timeout, max_output_bytes=200_000, env=env
            )
            status = {0: "PASS", 1: "FAIL"}.get(done.exit_code or 0, "UNKNOWN")
            if done.timed_out:
                status = "UNKNOWN"
            output = (done.stdout.strip() or done.stderr.strip()).splitlines()
            detail = "timed out" if done.timed_out else (output[-1][:300] if output else "")
        except (OSError, InterruptedError) as exc:
            status, detail = "UNKNOWN", f"{type(exc).__name__}: {exc}"
        result = CheckResult(check.name, status, detail)
        log.emit(RUN, "check", name=result.name, status=result.status, detail=result.detail)
        results.append(result)
    return results


# --------------------------------------------------------------------------- command line


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("question", help="the research question, or a path to a file with it")
    parser.add_argument(
        "--layers", default="1,3", help="agents per layer, lead first (default 1,3; try 1,3,9)"
    )
    parser.add_argument(
        "--models",
        nargs="+",
        required=True,
        metavar="PROVIDER:MODEL",
        help="one entry per layer, lead first; the last entry covers any layers below it. "
        "Use a comma to rotate within a layer: claude:A,codex:B",
    )
    parser.add_argument(
        "--check",
        action="append",
        default=[],
        metavar="NAME=COMMAND",
        help="a command that decides if the answer is right: exit 0 pass, 1 fail. {answer} and "
        "{final} are replaced by the paths of the full answer and the FINAL ANSWER line",
    )
    parser.add_argument("--parallel", type=int, default=3, help="model calls running at once")
    parser.add_argument(
        "--max-calls",
        type=int,
        default=DEFAULT_MAX_CALLS,
        help=f"refuse to start if the shape needs more model calls (default {DEFAULT_MAX_CALLS})",
    )
    parser.add_argument("--dry-run", action="store_true", help="show the tree and stop")
    add_code_arguments(parser)
    parser.add_argument("--effort", help="reasoning effort, passed to providers that take one")
    parser.add_argument("--timeout", type=int, default=600, help="seconds per model call")
    parser.add_argument("--max-output-tokens", type=int, default=8000)
    parser.add_argument("--check-timeout", type=int, default=120, help="seconds per check")
    parser.add_argument("--out", help=f"run directory root (default {DEFAULT_RUN_ROOT})")
    parser.add_argument("--pricing", help="pricing TOML used to cost API and Codex calls")
    parser.add_argument("--quiet", action="store_true", help="do not print the live stream")
    parser.add_argument("--json", action="store_true", help="print the result as JSON")


@dataclass
class Settings:
    """Everything about how a swarm runs that is not its shape or its question."""

    parallel: int = 3
    effort: str | None = None
    timeout_seconds: int = 600
    max_output_tokens: int = 8000
    check_timeout: int = 120
    prices: PriceTable | None = None
    code: CodeRunner | None = None
    code_rounds: int = 2
    scripts: dict[str, tuple[str, ...]] | None = None  # scripted provider, for tests and demos


Scorer = Callable[[SwarmResult], CheckResult]


def code_runner_from(args: argparse.Namespace) -> CodeRunner | None:
    if not args.code:
        return None
    return CodeRunner(
        python=args.python,
        timeout_seconds=args.code_timeout,
        allow_unsandboxed=args.allow_unsandboxed_code,
    )


def add_code_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--code", action="store_true", help="let agents run Python and see what it prints"
    )
    parser.add_argument("--code-rounds", type=int, default=2, help="runs allowed per answer")
    parser.add_argument("--code-timeout", type=int, default=60, help="seconds per run")
    parser.add_argument("--python", help="interpreter for agent code (default: this one)")
    parser.add_argument(
        "--allow-unsandboxed-code",
        action="store_true",
        help="run agent code where the macOS sandbox is unavailable, with limits only",
    )


def execute(
    question: str,
    root: Node,
    layers: list[int],
    run_root: Path,
    settings: Settings,
    *,
    checks: Sequence[CheckSpec] = (),
    scorer: Scorer | None = None,
    listener: Listener | None = None,
    label: str = "swarm",
) -> tuple[SwarmResult, Path]:
    """Run one swarm to completion in a new run directory, check it, and finish its log."""

    run_dir = new_run_dir(run_root, label)
    (run_dir / "question.md").write_text(question, encoding="utf-8")
    rounds = settings.code_rounds if settings.code else 0
    runner = ProcessRunner()
    with EventLog(run_dir / EVENTS_FILE, listener) as log:
        log.emit(
            RUN,
            "run_started",
            mode="swarm",
            question=question,
            layers=layers,
            parallel=settings.parallel,
            planned_calls=count_calls(root, rounds),
            code=settings.code.isolation if settings.code else None,
            tree=describe(root),
        )
        with stoppable(run_dir, runner) as cancel:
            swarm = Swarm(
                root,
                question,
                log,
                parallel=settings.parallel,
                runner=runner,
                prices=settings.prices,
                cancel=cancel,
                effort=settings.effort,
                timeout_seconds=settings.timeout_seconds,
                max_output_tokens=settings.max_output_tokens,
                scripts=settings.scripts,
                code=settings.code,
                code_rounds=settings.code_rounds,
            )
            pool = ThreadPoolExecutor(max_workers=1)
            job = pool.submit(swarm.run)
            try:
                result = job.result()
            except KeyboardInterrupt:  # Ctrl-C: stop the agents, then finish the log normally
                cancel_now(cancel, runner)
                result = job.result()
            finally:
                pool.shutdown()
        (run_dir / "answer.md").write_text(result.answer, encoding="utf-8")
        (run_dir / "final.txt").write_text((result.final or "") + "\n", encoding="utf-8")
        if result.ok and not result.stopped:
            runner.reset_cancellation()
            result.checks = run_checks(list(checks), run_dir, log, runner, settings.check_timeout)
            if scorer is not None:
                scored = scorer(result)
                log.emit(RUN, "check", name=scored.name, status=scored.status, detail=scored.detail)
                result.checks.append(scored)
        log.emit(
            RUN,
            "run_finished",
            ok=result.ok,
            stopped=result.stopped,
            final=result.final,
            failed_agents=sum(not item.ok for item in result.results),
            checks={item.name: item.status for item in result.checks},
            cost_usd=result.cost_usd,
        )
    return result, run_dir


def run(args: argparse.Namespace, out: TextIO | None = None) -> int:
    stream = out or sys.stdout
    supplied = Path(args.question).expanduser()
    question = supplied.read_text(encoding="utf-8") if supplied.is_file() else args.question
    if not question.strip():
        raise AgentError("the question is empty")
    layers = parse_layers(args.layers)
    root = build_tree(layers, parse_models(args.models, len(layers)))
    checks = [parse_check(value) for value in args.check]
    rounds = args.code_rounds if args.code else 0
    agents, calls = len(walk(root)), count_calls(root, rounds)
    size = f"{agents} agents, {'up to ' if rounds else ''}{calls} model calls"

    if args.dry_run:
        print(render_tree(root), file=stream)
        print(f"\n{size}, up to {args.parallel} at once", file=stream)
        return 0
    if calls > args.max_calls:
        raise ArenaError(
            f"--layers {args.layers} can make {calls} model calls, over the limit of "
            f"{args.max_calls}. Raise it on purpose with --max-calls {calls}."
        )
    code = code_runner_from(args)
    listener = None if args.quiet or args.json else LivePrinter(stream)
    if listener is not None:
        print(size + (f". Agent code: {code.isolation}" if code else ""), file=stream)
    settings = Settings(
        parallel=args.parallel,
        effort=args.effort,
        timeout_seconds=args.timeout,
        max_output_tokens=args.max_output_tokens,
        check_timeout=args.check_timeout,
        prices=load_prices(args.pricing),
        code=code,
        code_rounds=args.code_rounds,
    )
    run_root = Path(args.out) if args.out else DEFAULT_RUN_ROOT
    result, run_dir = execute(
        question, root, layers, run_root, settings, checks=checks, listener=listener
    )
    _report(result, run_dir, stream, as_json=args.json)
    if result.stopped or not result.ok:
        return 3
    return 1 if any(item.status != "PASS" for item in result.checks) else 0


def _report(result: SwarmResult, run_dir: Path, out: TextIO, *, as_json: bool) -> None:
    failed = [item for item in result.results if not item.ok]
    if as_json:
        payload = {
            "run_dir": str(run_dir),
            "ok": result.ok,
            "stopped": result.stopped,
            "final": result.final,
            "answer": result.answer,
            "calls": len(result.results),
            "failed_agents": [item.agent_id for item in failed],
            "checks": {item.name: item.status for item in result.checks},
            "cost_usd": result.cost_usd,
        }
        print(json.dumps(payload, indent=2), file=out)
        return
    print(file=out)
    state = "stopped" if result.stopped else "ok" if result.ok else "FAILED"
    cost = format_usd(result.cost_usd, result.cost_estimated)
    print(
        f"Run: {state} · {len(result.results)} model calls · {cost}"
        + (f" · {len(failed)} agents failed" if failed else ""),
        file=out,
    )
    print(f"Final answer: {result.final or '(the lead gave no FINAL ANSWER line)'}", file=out)
    for check in result.checks:
        detail = f" · {check.detail}" if check.detail else ""
        print(f"Check {check.name}: {check.status}{detail}", file=out)
    print(f"Full answer: {run_dir / 'answer.md'}", file=out)
    print(f"Event log:   {run_dir / EVENTS_FILE}", file=out)
    print(f"Watch it:    team watch {run_dir}", file=out)
