"""A workflow as it is written down, and the check that it can be run.

``validate`` takes the plain JSON of a workflow (see ``flow.py`` for what one looks like and
what its steps mean) and returns it as a ``Flow``, or raises ``ArenaError`` saying what is wrong
in words the person who wrote it can act on. Nothing here runs anything, so the same check
serves the command line, the page that composes workflows, and a run that is being edited
while it works.

What the check holds a workflow to:

- every step can be reached from the first one, which is where a run starts;
- a gate (``check``, ``review``, ``verify``) says where a pass goes and where a failure goes;
  no other step has a failing outcome to branch on;
- every loop ends: the edge that closes one is taken at most ``max`` times;
- with a repository, the first ``build`` step is where the takes begin, a take may loop back
  as far as that step and no further, and the run ends in ``deliver``.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from .agents import PROVIDERS
from .build import EFFORTS, WRITERS, is_test, parse_agent
from .errors import ArenaError
from .pricing import PriceTable
from .swarm import CheckSpec, parse_layers

KINDS = (
    "plan",
    "agent",
    "swarm",
    "build",
    "check",
    "review",
    "verify",
    "merge",
    "deliver",
    "summary",
)
GATES = ("check", "review", "verify")
STATES = ("passed", "unverified", "failed", "stopped", "out of budget")
WHEN = {"always": "pass", "pass": "pass", "approved": "pass", "fail": "fail", "refused": "fail"}
ACCESS = ("none", "read", "write")
CONTEXT = ("selective", "all", "none")
MAX_NODES, MAX_TAKES, MAX_WORKERS, MAX_TEXT = 40, 16, 16, 20_000
MAX_SWARM_DEPTH, MAX_SWARM_SIZE = 8, 128
TEAM_PLANNERS = ("claude:claude-fable-5-2", "codex:gpt-6.3-astra")
ID = re.compile(r"[a-z][a-z0-9_-]{0,31}")
RESERVED = re.compile(r"all|run|trunk|m|b[0-9]+")

_COMMON = {"model", "effort", "instructions", "role", "timeout", "script"}
PROTOCOLS = ("divide", "independent")
OPTIONS: dict[str, frozenset[str]] = {
    "plan": frozenset(_COMMON | {"escalate", "recovery", "other_tool"}),
    "agent": frozenset(_COMMON | {"escalate", "access"}),
    "swarm": frozenset(
        {
            "model",
            "effort",
            "instructions",
            "role",
            "timeout",
            "workers",
            "code",
            "layers",
            "protocol",
        }
    ),
    "build": frozenset(
        {
            "model",
            "effort",
            "instructions",
            "role",
            "timeout",
            "escalate",
            "takes",
            "models",
            "split",
            "require_files",
            "adaptive",
            "other_tool",
        }
    ),
    "check": frozenset({"command", "timeout"}),
    "review": frozenset(_COMMON | {"escalate", "independent", "other_tool"}),
    "verify": frozenset(_COMMON | {"escalate", "access", "command"}),
    "merge": frozenset(),
    "deliver": frozenset(),
    "summary": frozenset(_COMMON),
}


@dataclass(frozen=True)
class Limits:
    minutes: int = 120  # of working time, counted across every time the run is carried on
    calls: int = 60  # times an agent may be started
    parallel: int = 3  # agents working at once
    rounds: int = 3  # times an edge that closes a loop is taken, when the edge does not say
    cycles: int = 30  # loop edges taken in the whole run
    retries: int = 1  # times an agent that fails outright is tried again
    usd: Decimal | None = None  # spend, at API list prices, where the price is known


LIMIT_RANGES = {
    "minutes": (1, 100_000),
    "calls": (1, 100_000),
    "parallel": (1, 16),
    "rounds": (1, 50),
    "cycles": (1, 10_000),
    "retries": (0, 5),
}


@dataclass(frozen=True)
class Escalation:
    after: int  # from the visit after this many, use ...
    model: tuple[str, str] | None
    effort: str | None


@dataclass(frozen=True)
class Node:
    id: str
    kind: str
    model: tuple[str, str] | None = None
    effort: str | None = None
    instructions: str = ""
    role: str = ""
    independent: bool = False  # the reviewer must not have built any of this work
    timeout: int = 0  # seconds for one go; 0 means the usual for its kind
    access: str = "read"  # agent, verify
    takes: int = 1  # build
    models: tuple[tuple[str, str], ...] = ()  # build: the takes' models in turn
    split: bool = False  # build: each take does one part of the plan
    require_files: bool = False  # reject a team plan without a write list for every part
    adaptive: bool = False  # takes is a maximum, not a requirement to create filler
    recovery: bool = False  # read-only planning on the exact failed candidate
    workers: tuple[tuple[str, str], ...] = ()  # swarm
    layers: tuple[int, ...] = ()  # lead, sub-leads and workers at each depth
    code: bool = False  # swarm: its agents may run Python
    protocol: str = "divide"  # swarm: "divide" or "independent"
    command: tuple[str, ...] = ()  # check, verify
    escalate: tuple[Escalation, ...] = ()
    # Overnight: another provider's model. It plans or builds once if this step's own got nowhere.
    # On a review it judges too once both providers have written part of the work.
    other_tool: tuple[str, str] | None = None
    script: tuple[str, ...] = ()  # the scripted provider's reply for each visit (tests)

    @property
    def every_model(self) -> tuple[tuple[str, str], ...]:
        """Every model that this step can call."""
        rules = (rule.model for rule in self.escalate)
        named = (self.model, *self.models, *self.workers, *rules, self.other_tool)
        return tuple(model for model in named if model)


@dataclass(frozen=True)
class Edge:
    source: str
    target: str
    when: str  # "pass" or "fail"
    max: int | None

    @property
    def key(self) -> str:
        return f"{self.source}>{self.target}:{self.when}"


@dataclass(frozen=True)
class Flow:
    name: str
    task: str
    repo: Path | None
    nodes: dict[str, Node]
    edges: tuple[Edge, ...]
    limits: Limits
    protect: tuple[str, ...]
    sandbox_checks: bool
    # How much of the project's shared record each agent is given: what bears on its step
    # ("selective"), all of it ("all"), or nothing, with nothing written either ("none").
    context: str
    start: str
    fork: str  # the build step where the takes begin; "" when nothing is built
    merge: str
    deliver: str
    bounds: dict[str, int | None]  # edge key -> how often it may be taken
    loops: frozenset[str]  # keys of the edges that each use up one of limits.cycles
    spec: dict[str, Any]  # the same workflow as plain JSON, as checked

    @property
    def lanes(self) -> tuple[str, ...]:
        takes = self.nodes[self.fork].takes if self.fork else 0
        return tuple(f"b{number}" for number in range(1, takes + 1))

    @property
    def gates(self) -> tuple[str, ...]:
        return tuple(node.id for node in self.nodes.values() if node.kind in GATES)

    @property
    def checks_only(self) -> bool:
        """Repository diagnostics have no writer, review or deliverable."""
        return all(node.kind == "check" for node in self.nodes.values())

    @property
    def check_group(self) -> tuple[str, ...]:
        """One ordered series judged together before any return to the builder."""
        if not self.spec.get("check_all"):
            return ()
        return tuple(n.id for n in self.nodes.values() if n.kind == "check")

    @property
    def checks(self) -> tuple[CheckSpec, ...]:
        """The commands that must pass, to tell a builder what its work is held to."""
        return tuple(
            CheckSpec(node.id, node.command) for node in self.nodes.values() if node.command
        )


def only_known(raw: Mapping[str, Any], allowed: frozenset[str] | set[str], what: str) -> None:
    unknown = sorted(set(raw) - set(allowed))
    if unknown:
        raise ArenaError(f"{what}: unknown {', '.join(unknown)}")


def _whole(value: object, what: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ArenaError(f"{what} must be a whole number")
    if not low <= value <= high:
        raise ArenaError(f"{what} must be between {low} and {high}")
    return value


def _words(value: object, what: str) -> str:
    if not isinstance(value, str):
        raise ArenaError(f"{what} must be text")
    if len(value) > MAX_TEXT:
        raise ArenaError(f"{what} is too long")
    return value


def model_name(model: tuple[str, str] | None) -> str:
    return ":".join(model) if model else ""


def priceable(provider: str, model: str, prices: PriceTable | None) -> bool:
    """Can an exact price be available? Actual usage still has to be settled after each call."""
    if provider in ("scripted", "claude"):  # local replay or metered by the CLI
        return True
    rates = prices.models.get(model) if prices and model != "default" else None
    if not rates:
        return False
    for key in ("input_per_mtok", "output_per_mtok"):
        try:
            rate = Decimal(str(rates.get(key)))
        except InvalidOperation:
            return False
        if not rate.is_finite() or rate < 0:
            return False
    return True


def budget_issue(flow: Flow, prices: PriceTable | None) -> str:
    """Use the same preflight for Stage and the engine, including every escalation."""
    if flow.limits.usd is not None:
        for node in flow.nodes.values():
            for model in node.every_model:
                if not priceable(*model, prices):
                    return (
                        f"Unknown cost for {model_name(model)}. "
                        "No call made under the dollar limit."
                    )
    return ""


def _models(value: object, what: str) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, list) or not value:
        raise ArenaError(f"{what} must be a list of models, each written provider:model")
    return tuple(parse_agent(_words(item, what), what, PROVIDERS) for item in value)


def _node(raw: object) -> tuple[Node, dict[str, Any]]:
    """One step, checked, and the same step as plain JSON."""
    if not isinstance(raw, dict):
        raise ArenaError("each step is an object with an id and a kind")
    node_id, kind = raw.get("id"), raw.get("kind")
    if not isinstance(node_id, str) or not ID.fullmatch(node_id) or RESERVED.fullmatch(node_id):
        raise ArenaError(
            f"step id {node_id!r}: use lower-case letters, digits, - and _, starting with a "
            "letter (all, run, trunk, m and b1, b2, ... are taken)"
        )
    where = f"step {node_id}"
    if kind not in KINDS:
        raise ArenaError(f"{where}: kind must be one of {', '.join(KINDS)}")
    only_known(raw, OPTIONS[kind] | {"id", "kind"}, f"{where} ({kind})")
    out: dict[str, Any] = {"id": node_id, "kind": kind}
    fields: dict[str, Any] = {}

    if "independent" in raw:
        if type(raw["independent"]) is not bool:
            raise ArenaError(f"{where}: independent must be true or false")
        fields["independent"] = out["independent"] = raw["independent"]
    if raw.get("model"):
        allowed = WRITERS if kind == "build" else PROVIDERS
        fields["model"] = parse_agent(_words(raw["model"], f"{where}: model"), where, allowed)
        out["model"] = model_name(fields["model"])
    if raw.get("command"):
        try:
            fields["command"] = tuple(shlex.split(_words(raw["command"], f"{where}: command")))
        except ValueError as exc:
            raise ArenaError(f"{where}: command: {exc}") from exc
        out["command"] = shlex.join(fields["command"])
    if kind == "verify":
        if bool(fields.get("model")) == bool(fields.get("command")):
            raise ArenaError(
                f"{where}: a verify step is a model that gives a verdict or a command that "
                "must exit 0; give one of them"
            )
    elif kind == "check":
        if not fields.get("command"):
            raise ArenaError(f"{where}: a check needs a command, which must exit 0 to pass")
    elif "model" in OPTIONS[kind] and not fields.get("model"):
        raise ArenaError(f"{where}: a {kind} step needs a model, written provider:model")

    if raw.get("effort"):
        if raw["effort"] not in EFFORTS:
            raise ArenaError(f"{where}: effort is one of {', '.join(EFFORTS)}")
        fields["effort"] = out["effort"] = raw["effort"]
    if raw.get("instructions"):
        text = _words(raw["instructions"], f"{where}: instructions").strip()
        fields["instructions"] = out["instructions"] = text
    if raw.get("role"):
        role_text = _words(raw["role"], f"{where}: role").strip()
        fields["role"] = out["role"] = role_text
    if raw.get("timeout"):
        fields["timeout"] = out["timeout"] = _whole(raw["timeout"], f"{where}: timeout", 10, 86_400)
    if "access" in raw:
        if raw["access"] not in ACCESS:
            raise ArenaError(f"{where}: access is one of {', '.join(ACCESS)}")
        fields["access"] = out["access"] = raw["access"]
    model = fields.get("model")
    if model and model[0] in ("anthropic", "openai") and kind in ("agent", "verify"):
        if fields.get("access", "read") != "none" and "access" in raw:
            raise ArenaError(f"{where}: the API providers have no tools; set access to none")
        fields["access"] = "none"
    if "takes" in raw:
        fields["takes"] = out["takes"] = _whole(raw["takes"], f"{where}: takes", 1, MAX_TAKES)
    if raw.get("models"):
        fields["models"] = tuple(
            parse_agent(_words(item, f"{where}: models"), where, WRITERS)
            for item in (raw["models"] if isinstance(raw["models"], list) else [raw["models"]])
        )
        out["models"] = [model_name(item) for item in fields["models"]]
    if raw.get("split"):
        fields["split"] = out["split"] = True
        if raw.get("require_files"):
            fields["require_files"] = out["require_files"] = True
    for flag in ("adaptive", "recovery"):
        if flag in raw and not isinstance(raw[flag], bool):
            raise ArenaError(f"{where}: {flag} must be true or false")
        if raw.get(flag):
            fields[flag] = out[flag] = True
    if fields.get("adaptive") and not fields.get("require_files"):
        raise ArenaError("An adaptive team requires a split with explicit file assignments.")
    if kind == "swarm":
        fields["workers"] = _models(raw.get("workers"), f"{where}: workers")
        if len(fields["workers"]) > MAX_WORKERS:
            raise ArenaError(f"{where}: at most {MAX_WORKERS} workers")
        out["workers"] = [model_name(item) for item in fields["workers"]]
        if "layers" in raw:
            layers = raw["layers"]
            if not isinstance(layers, list) or not 2 <= len(layers) <= MAX_SWARM_DEPTH:
                raise ArenaError(
                    f"{where}: layers needs 2 to {MAX_SWARM_DEPTH} levels including the lead"
                )
            sizes = [_whole(n, f"{where}: layer size", 1, MAX_SWARM_SIZE) for n in layers]
            if sum(sizes) > MAX_SWARM_SIZE:
                raise ArenaError(f"{where}: at most {MAX_SWARM_SIZE} agents in a swarm")
            fields["layers"] = tuple(parse_layers(",".join(map(str, sizes))))
            out["layers"] = sizes
        if raw.get("code"):
            fields["code"] = out["code"] = True
        if raw.get("protocol"):
            if raw["protocol"] not in PROTOCOLS:
                raise ArenaError(f"{where}: protocol is one of {', '.join(PROTOCOLS)}")
            fields["protocol"] = raw["protocol"]
            if raw["protocol"] != "divide":
                out["protocol"] = raw["protocol"]
        if fields.get("protocol") == "independent":
            effective_layers = fields.get("layers") or (1, len(fields["workers"]))
            if len(effective_layers) != 2 or effective_layers[1] < 2:
                raise ArenaError(
                    f"{where}: independent protocol requires one lead and at least two flat "
                    "researchers (layers [1, N] with N >= 2)"
                )
    if raw.get("script"):
        script = raw["script"] if isinstance(raw["script"], list) else [raw["script"]]
        fields["script"] = tuple(_words(item, f"{where}: script") for item in script)
        out["script"] = list(fields["script"])
    if raw.get("escalate"):
        rules, listed = [], []
        if not isinstance(raw["escalate"], list):
            raise ArenaError(f"{where}: escalate is a list such as [{{after: 2, model: ...}}]")
        for rule in raw["escalate"]:
            if not isinstance(rule, dict):
                raise ArenaError(f"{where}: each escalate entry is an object")
            only_known(rule, {"after", "model", "effort"}, f"{where}: escalate")
            after = _whole(rule.get("after"), f"{where}: escalate after", 1, 50)
            allowed = WRITERS if kind == "build" else PROVIDERS
            stronger = (
                parse_agent(_words(rule["model"], where), where, allowed)
                if rule.get("model")
                else None
            )
            level = rule.get("effort") or None
            if level is not None and level not in EFFORTS:
                raise ArenaError(f"{where}: escalate effort is one of {', '.join(EFFORTS)}")
            if stronger is None and level is None:
                raise ArenaError(f"{where}: an escalate entry names a model, an effort or both")
            rules.append(Escalation(after, stronger, level))
            listed.append(
                {
                    "after": after,
                    **({"model": model_name(stronger)} if stronger else {}),
                    **({"effort": level} if level else {}),
                }
            )
        order = sorted(range(len(rules)), key=lambda index: rules[index].after)
        fields["escalate"] = tuple(rules[index] for index in order)
        out["escalate"] = [listed[index] for index in order]
    if raw.get("other_tool"):
        other = parse_agent(_words(raw["other_tool"], f"{where}: other_tool"), where, WRITERS)
        own = fields.get("models") or (fields["model"],)
        if all(other[0] == name[0] for name in own):
            raise ArenaError(f"{where}: other_tool names a model from another provider")
        fields["other_tool"], out["other_tool"] = other, model_name(other)
    return Node(id=node_id, kind=kind, **fields), out


def _limits(
    raw: object, *, checks_only: bool = False, overnight: bool = False
) -> tuple[Limits, dict[str, Any]]:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ArenaError("limits is an object such as {minutes: 60, calls: 30}")
    only_known(raw, set(LIMIT_RANGES) | {"usd"}, "limits")
    values: dict[str, Any] = {
        name: _whole(
            raw[name], f"limits: {name}", 0 if checks_only and name == "calls" else low, high
        )
        for name, (low, high) in LIMIT_RANGES.items()
        if name in raw
    }
    if raw.get("usd") is not None:
        try:
            values["usd"] = Decimal(str(raw["usd"]))
        except InvalidOperation as exc:
            raise ArenaError("limits: usd must be a number of dollars") from exc
        if not values["usd"].is_finite() or not values["usd"] > 0:
            raise ArenaError("limits: usd must be more than nothing")
    if checks_only:
        values.update(calls=0, retries=0, parallel=1)
    elif overnight and "cycles" not in values:
        # Every repair takes a call, so this many sets no number of repairs. Fewer is his own.
        calls = values.get("calls", Limits.calls)
        values["cycles"] = min(calls, LIMIT_RANGES["cycles"][1])
    limits = Limits(**values)
    out = {name: getattr(limits, name) for name in LIMIT_RANGES}
    if limits.usd is not None:
        out["usd"] = str(limits.usd)
    return limits, out


def _reach(start: str, edges: Sequence[Edge], stop_at: frozenset[str] = frozenset()) -> set[str]:
    """Every step that can be got to from ``start``. Steps in ``stop_at`` are not gone past."""
    seen, waiting = {start}, [start]
    while waiting:
        here = waiting.pop()
        if here in stop_at and here != start:
            continue
        for edge in edges:
            if edge.source == here and edge.target not in seen:
                seen.add(edge.target)
                waiting.append(edge.target)
    return seen


def _order(start: str, edges: Sequence[Edge]) -> list[str]:
    """The steps in the order a walk from ``start`` first meets them."""
    seen, waiting = [start], [start]
    while waiting:
        here = waiting.pop(0)
        for edge in edges:
            if edge.source == here and edge.target not in seen:
                seen.append(edge.target)
                waiting.append(edge.target)
    return seen


def open_limits(spec: dict[str, Any]) -> dict[str, Any]:
    """A copy of the limits of a plan that is about to get new ones.

    Overnight the loop cycles follow the calls, and only fewer cycles are his own cap. Any other
    number is left out, so that more calls don't turn the old one into a cap.
    """
    limits = dict(spec.get("limits") or {})
    calls, cycles = limits.get("calls"), limits.get("cycles")
    if not spec.get("overnight") or not isinstance(calls, int) or not isinstance(cycles, int):
        return limits
    if cycles >= calls:
        del limits["cycles"]
    return limits


def recovery_calls(builders: int, repairs: int, *, planned: bool) -> int:
    """A plan, the builders, a plan and a builder for each repair, and two reviews."""
    return int(planned) + builders + 2 * repairs + 2


def affordable_repairs(calls: int, builders: int, wanted: int, *, planned: bool) -> int:
    """How many of the wanted repairs a call limit leaves room for, before a last review."""
    return min(wanted, (calls - int(planned) - builders - 1) // 2)


def _check_recovery(
    nodes: dict[str, Node], edges: list[Edge], start: str, *, overnight: bool
) -> None:
    """A read-only plan before each scoped repair, always back through every gate.

    A failing check can be repaired as often as its edge says, each time only after progress. A
    refused review is repaired once. Overnight both may leave the number out, and another
    provider can take over a repair. Then that provider's reviews need a second reviewer.
    """
    checks = [n.id for n in nodes.values() if n.kind == "check"]
    split = "merge" in nodes and nodes["merge"].kind == "merge"
    planned = split or ("plan" in nodes and nodes["plan"].kind == "plan")
    roles = {
        "build": "build",
        "review": "review",
        "deliver": "deliver",
        "recover": "plan",
        "repair": "build",
    }
    if planned:
        roles["plan"] = "plan"
    if split:
        roles["merge"] = "merge"
    if (
        start != ("plan" if planned else "build")
        or not checks
        or len(nodes) != len(roles) + len(checks)
        or any(key not in nodes or nodes[key].kind != kind for key, kind in roles.items())
        or (split and not nodes["build"].require_files)
        or (not split and (nodes["build"].takes != 1 or nodes["build"].models))
        or not nodes["review"].independent
        or (planned and nodes["plan"].recovery)
        or not nodes["recover"].recovery
        or model_name(nodes["recover"].model) not in TEAM_PLANNERS
        or nodes["recover"].escalate
        or nodes["repair"].escalate
        or (
            nodes["recover"].other_tool
            and model_name(nodes["recover"].other_tool) not in TEAM_PLANNERS
        )
        or nodes["repair"].model not in (nodes["build"].models or (nodes["build"].model,))
    ):
        raise ArenaError(
            "Recovery requires one builder or a file-scoped team, a listed Fable 5.2 or "
            "Astra 6.3 planner, an original builder for repair and independent review."
        )
    writers = {model[0] for model in (nodes["build"].models or (nodes["build"].model,)) if model}
    writers.update(rule.model[0] for rule in nodes["build"].escalate if rule.model)
    reviewer = nodes["review"]
    if any(
        model and model[0] in writers | {"scripted"}
        for model in (reviewer.model, *(rule.model for rule in reviewer.escalate))
    ):
        raise ArenaError("Recovery requires a reviewer independent of every builder.")
    others = [nodes[key].other_tool for key in ("build", "repair")]
    if any(other and reviewer.model and other[0] == reviewer.model[0] for other in others) and (
        not reviewer.other_tool
    ):
        raise ArenaError("A reviewer whose own provider can repair needs an other_tool.")
    forward = (["plan"] if planned else []) + ["build"] + (["merge"] if split else [])
    forward.extend([*checks, "review", "deliver"])
    expected: set[tuple[str, str, str, int | None]] = {
        (a, b, "pass", None) for a, b in zip(forward, forward[1:], strict=False)
    }
    expected.update({("recover", "repair", "pass", None), ("repair", checks[0], "pass", None)})
    into = [e.max for e in edges if e.target == "recover" and e.source in checks]
    endless = overnight and bool(into) and not any(into)
    repairs = None if endless else max(1, *(most or 0 for most in into)) if into else 1
    expected.update((n, "recover", "fail", repairs) for n in checks)
    refused = [e.max for e in edges if (e.source, e.target) == ("review", "recover")]
    expected.add(("review", "recover", "fail", None if endless and refused == [None] else 1))
    if {(e.source, e.target, e.when, e.max) for e in edges} != expected:
        raise ArenaError("Recovery must return to all checks and independent review.")


def validate(spec: object, *, checks_pending: bool = False) -> Flow:
    """Check a workflow and return it ready to run. Raises ArenaError saying what is wrong."""
    if not isinstance(spec, dict):
        raise ArenaError("a workflow is a JSON object with a task, nodes and edges")
    if "research" in spec:
        from . import research

        if spec != research.spec(spec["research"]):
            raise ArenaError(
                "Research has no project or task. Start a new session to change its settings."
            )
    only_known(
        spec,
        {
            "name",
            "about",
            "task",
            "repo",
            "nodes",
            "edges",
            "limits",
            "protect",
            "sandbox_checks",
            "check_all",
            "overnight",
            "context",
            "layout",
            "role_decisions",
            "suggested_limits",
            "named_limits",
            "research",
        },
        "the workflow",
    )
    task = _words(spec.get("task") or "", "task")
    if not task.strip():
        raise ArenaError("the workflow needs a task: say what is to be done")
    repo = Path(str(spec["repo"])).expanduser() if spec.get("repo") else None
    raw_nodes = spec.get("nodes")
    if not isinstance(raw_nodes, list) or not raw_nodes:
        raise ArenaError("the workflow needs nodes: a list of steps")
    if len(raw_nodes) > MAX_NODES:
        raise ArenaError(f"a workflow has at most {MAX_NODES} steps")
    nodes: dict[str, Node] = {}
    listed = []
    for raw in raw_nodes:
        node, plain = _node(raw)
        if node.id in nodes:
            raise ArenaError(f"two steps are called {node.id}")
        nodes[node.id] = node
        listed.append(plain)

    raw_edges = spec.get("edges") or []
    if not isinstance(raw_edges, list):
        raise ArenaError("edges is a list such as [{from: build, to: tests}]")
    edges: list[Edge] = []
    for raw in raw_edges:
        if not isinstance(raw, dict):
            raise ArenaError("each edge is an object with from and to")
        only_known(raw, {"from", "to", "when", "max"}, "an edge")
        source, target = raw.get("from"), raw.get("to")
        for end in (source, target):
            if end not in nodes:
                raise ArenaError(f"an edge names {end!r}, which is not a step")
        assert isinstance(source, str) and isinstance(target, str)
        if source == target:
            raise ArenaError(f"an edge cannot go from {source} to itself")
        word = str(raw.get("when") or "always")
        if word not in WHEN:
            raise ArenaError(f"{source} to {target}: when is one of {', '.join(WHEN)}")
        kind = nodes[source].kind
        if kind in GATES and word == "always":
            raise ArenaError(
                f"{source} is a gate, so the edge to {target} must say when it is taken: "
                "pass or fail (approved or refused)"
            )
        if kind not in GATES and WHEN[word] == "fail":
            raise ArenaError(
                f"{source} ({kind}) has no failing outcome to branch on: if it cannot do its "
                "job the run ends there. Only check, review and verify pass or fail"
            )
        most = (
            None
            if raw.get("max") is None
            else _whole(raw["max"], f"{source} to {target}: max", 1, 50)
        )
        edge = Edge(source, target, WHEN[word], most)
        if any(other.key == edge.key for other in edges):
            raise ArenaError(f"there are two edges from {source} to {target} for the same outcome")
        edges.append(edge)

    checks_only = all(node.kind == "check" for node in nodes.values())
    limits, limits_out = _limits(
        spec.get("limits"), checks_only=checks_only, overnight=spec.get("overnight") is True
    )
    protect = spec.get("protect") or []
    if not isinstance(protect, list) or not all(isinstance(item, str) for item in protect):
        raise ArenaError("protect is a list of file patterns such as tests/*")

    start = next(iter(nodes))
    missed = [name for name in nodes if name not in _reach(start, edges)]
    if missed:
        raise ArenaError(
            f"{', '.join(missed)} can never be reached from {start}, the first step. Connect "
            "or remove them"
        )
    # Of two edges for one outcome, the first that is not used up is taken: so every edge
    # before the last must be able to be used up.
    for edge in edges:
        later = [o for o in edges if (o.source, o.when) == (edge.source, edge.when)]
        if edge is not later[-1] and edge.max is None:
            raise ArenaError(
                f"{edge.source} to {later[-1].target} can never be taken: the edge to "
                f"{edge.target} comes first and has no max"
            )
    # Every loop ends: the edge that closes one (it leads back to a step met earlier on the
    # way from the start) may be taken only so many times. Going round any loop takes one.
    # Overnight, a gate may send work back without a number. Progress, calls and time end it.
    if "overnight" in spec and not isinstance(spec["overnight"], bool):
        raise ArenaError("overnight must be true or false")
    overnight = bool(spec.get("overnight"))
    if not overnight and any(node.other_tool for node in nodes.values()):
        raise ArenaError("other_tool needs an overnight run")
    met = {name: place for place, name in enumerate(_order(start, edges))}
    # Overnight that ends a loop through a repair step too, so its way back has no number.
    counted = [
        e
        for e in edges
        if not (overnight and e.when == "fail" and nodes[e.source].kind in ("check", "review"))
    ]
    bounds = {
        edge.key: edge.max
        if edge.max is not None
        else (
            limits.rounds
            if met[edge.target] <= met[edge.source]
            and edge.source in _reach(edge.target, counted)
            and not (overnight and edge.when == "fail")
            else None
        )
        for edge in edges
    }
    if any(n.recovery for n in nodes.values()):
        _check_recovery(nodes, edges, start, overnight=overnight)
        if not checks_pending and any(
            not is_test(n.id, n.command) for n in nodes.values() if n.kind == "check"
        ):
            raise ArenaError("Guided recovery requires real test commands.")
        if spec.get("sandbox_checks") is False or (
            sum(n.kind == "check" for n in nodes.values()) > 1 and not spec.get("check_all")
        ):
            raise ArenaError("Recovery requires the complete sandboxed check series.")
        # Only the edges into recovery count as a cycle. The validated return
        # through repair to the first check must not consume a second cycle.
        bounds = {edge.key: edge.max and min(edge.max, limits.cycles) for edge in edges}
    # Without a number, a failure that comes back to the same gate still counts as a loop. So he
    # can cap an overnight run with fewer loop cycles than calls.
    loops = frozenset(
        edge.key
        for edge in edges
        if bounds[edge.key] is not None
        or (overnight and edge.when == "fail" and edge.source in _reach(edge.target, edges))
    )

    def only(kind: str) -> str:
        found = [node.id for node in nodes.values() if node.kind == kind]
        if len(found) > 1:
            raise ArenaError(f"a workflow has one {kind} step; this one has {', '.join(found)}")
        return found[0] if found else ""

    merge, deliver = only("merge"), only("deliver")
    builds = [name for name in _order(start, edges) if nodes[name].kind == "build"]
    fork = builds[0] if builds else ""
    if repo is None:
        for node in nodes.values():
            if node.kind in ("build", "check", "review", "merge"):
                raise ArenaError(
                    f"step {node.id} ({node.kind}) works in a repository, and this workflow "
                    "has none. Give it a repo, or use agent and verify for an answer"
                )
    elif checks_only:
        if spec.get("sandbox_checks") is False:
            raise ArenaError("Project checks require the sandbox.")
        if not all(is_test(node.id, node.command) for node in nodes.values()):
            raise ArenaError("Each project check needs a real test command.")
        order = list(nodes)
        required = {
            (before, after, outcome)
            for before, after in zip(order, order[1:], strict=False)
            for outcome in ("pass", "fail")
        }
        if len(edges) != len(required) or any(
            e.max is not None or (e.source, e.target, e.when) not in required for e in edges
        ):
            raise ArenaError("Each project check must continue to the next on both pass and fail.")
    elif not fork:
        for node in nodes.values():
            if node.kind in ("check", "review", "merge"):
                raise ArenaError(
                    f"step {node.id} ({node.kind}) has nothing to look at: no build step "
                    "changes anything"
                )
    for name in builds[1:]:
        if nodes[name].takes != 1 or nodes[name].models or nodes[name].split:
            raise ArenaError(
                f"only the first build step ({fork}) makes takes; {name} works in whichever "
                "take reaches it, so it cannot set takes, models or split"
            )
    if fork:
        if not deliver:
            raise ArenaError("a workflow that builds must end in a deliver step")
        # (When the build step comes first there is nothing before it.)
        before = set() if start == fork else _reach(start, edges, frozenset({fork})) - {fork}
        during = _reach(fork, edges, frozenset({deliver}))
        if deliver not in during:
            raise ArenaError(f"{deliver} cannot be reached from {fork}")
        for name in sorted(before):
            if name in during:
                raise ArenaError(
                    f"{name} comes before the takes begin and is also reached from inside "
                    f"them: a take can loop back as far as {fork}, no further"
                )
            if nodes[name].kind not in ("plan", "agent", "swarm", "verify", "summary"):
                raise ArenaError(
                    f"step {name} ({nodes[name].kind}) comes before {fork}, when nothing has "
                    "been built yet"
                )
        for name in sorted(during):
            if nodes[name].kind in ("plan", "summary") and not nodes[name].recovery:
                raise ArenaError(
                    f"step {name} ({nodes[name].kind}) is inside the takes; put it before "
                    f"{fork} or after {deliver}"
                )
        if merge and deliver in _reach(fork, edges, frozenset({merge})) - {merge}:
            raise ArenaError(
                f"some way from {fork} reaches {deliver} without going through {merge}"
            )
        head = nodes[fork]
        if head.split and (
            head.takes < 2 or not merge or "plan" not in {nodes[n].kind for n in before}
        ):
            raise ArenaError(
                f"step {fork}: split shares the work out, so it needs at least 2 takes, a "
                "plan step before it and a merge step after"
            )
    if deliver:
        for name in sorted(_reach(deliver, edges) - {deliver}):
            if nodes[name].kind != "summary":
                raise ArenaError(f"only a summary can follow {deliver}; {name} cannot")
    inside = _reach(fork, edges, frozenset({deliver})) if fork else set()
    for node in nodes.values():
        writes = node.access == "write"
        if node.kind == "verify" and writes and node.id in inside:
            raise ArenaError(f"step {node.id}: a verifier must not change the work it checks")
        if node.kind == "agent" and writes and repo is not None and node.id not in inside:
            raise ArenaError(
                f"step {node.id}: only steps inside the takes change the repository; before "
                f"{fork or 'a build step'} an agent may read"
            )

    out: dict[str, Any] = {"name": _words(spec.get("name") or "", "name").strip(), "task": task}
    if "research" in spec:
        out["research"] = spec["research"]
    if "suggested_limits" in spec:
        if not isinstance(spec["suggested_limits"], bool):
            raise ArenaError("suggested_limits must be true or false")
        out["suggested_limits"] = spec["suggested_limits"]
    if "named_limits" in spec:  # what his messages set, which a change to overnight keeps
        named = spec["named_limits"]
        numbers = named.values() if isinstance(named, dict) else [None]
        if not all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in numbers):
            raise ArenaError("named_limits must hold numbers")
        only_known(named, {*LIMIT_RANGES, "usd", "repairs"}, "named_limits")
        out["named_limits"] = dict(named)
    if spec.get("about"):  # a line saying what the workflow is for, shown where it is chosen
        out["about"] = _words(spec["about"], "about").strip()
    if repo is not None:
        out["repo"] = str(repo)
    out["nodes"] = listed
    out["edges"] = [
        {
            "from": edge.source,
            "to": edge.target,
            "when": edge.when if nodes[edge.source].kind in GATES else "always",
            **({"max": edge.max} if edge.max is not None else {}),
        }
        for edge in edges
    ]
    out["limits"] = limits_out
    if protect:
        out["protect"] = list(protect)
    if spec.get("sandbox_checks") is False:
        out["sandbox_checks"] = False
    if not isinstance(spec.get("check_all", False), bool):
        raise ArenaError("check_all must be true or false")
    if spec.get("check_all"):
        group = [n.id for n in nodes.values() if n.kind == "check"]
        if not fork or not group:
            raise ArenaError("check_all needs a build and test commands.")
        repairs = {
            tuple((e.target, bounds[e.key]) for e in edges if e.source == name and e.when == "fail")
            for name in group
        }
        if len(repairs) != 1 or any(
            nodes[target].kind != "build" and not nodes[target].recovery
            for route in repairs
            for target, _ in route
        ):
            raise ArenaError("Grouped checks must use the same repair steps and limits.")
        for source, target in zip(group, group[1:], strict=False):
            forward = [e for e in edges if e.source == source and e.when == "pass"]
            incoming = [e for e in edges if e.target == target]
            if len(forward) != 1 or forward != incoming or bounds[forward[0].key] is not None:
                raise ArenaError("Keep the required checks together in a single ordered series.")
        if len(group) > 1:
            out["check_all"] = True
    if overnight:
        out["overnight"] = True
    shared = spec.get("context") or "selective"
    if shared not in CONTEXT:
        raise ArenaError(f"context is one of {', '.join(CONTEXT)}")
    if shared != "selective":
        out["context"] = shared
    if spec.get("layout") is not None:
        raw_layout = spec["layout"]
        if not isinstance(raw_layout, dict):
            raise ArenaError("layout must be an object mapping step ids to {x, y}")
        cleaned_layout: dict[str, dict[str, float]] = {}
        for lid, coords in raw_layout.items():
            if lid not in nodes or not isinstance(coords, dict):
                continue
            x, y = coords.get("x"), coords.get("y")
            if (
                isinstance(x, (int, float))
                and not isinstance(x, bool)
                and isinstance(y, (int, float))
                and not isinstance(y, bool)
            ):
                cleaned_layout[str(lid)] = {"x": round(float(x), 1), "y": round(float(y), 1)}
        if cleaned_layout:
            out["layout"] = cleaned_layout
    if spec.get("role_decisions") is not None:
        raw_decisions = spec["role_decisions"]
        if not isinstance(raw_decisions, dict):
            raise ArenaError("role_decisions must be an object")
        cleaned_decisions = {
            str(k): str(v)
            for k, v in raw_decisions.items()
            if str(k) in nodes and str(v) in ("retain", "retained", "edited", "removed")
        }
        if cleaned_decisions:
            out["role_decisions"] = cleaned_decisions
    return Flow(
        name=out["name"],
        task=task,
        repo=repo,
        nodes=nodes,
        edges=tuple(edges),
        limits=limits,
        protect=tuple(protect),
        sandbox_checks=spec.get("sandbox_checks") is not False,
        context=shared,
        start=start,
        fork=fork,
        merge=merge,
        deliver=deliver,
        bounds=bounds,
        loops=loops,
        spec=out,
    )


def shape(flow: Flow) -> dict[str, Any]:
    """Where each step stands, for whoever draws the workflow. Worked out once, here.

    ``before`` are the steps ahead of the takes (all of them when nothing is built), ``each``
    the steps every take does, ``joined`` the steps on the takes merged, ``after`` what
    follows delivery. ``bounds`` is how often each edge that closes a loop may be taken.
    """
    order = _order(flow.start, flow.edges)
    ends = frozenset({flow.deliver}) if flow.deliver else frozenset()
    during = _reach(flow.fork, flow.edges, ends) - ends if flow.fork else set()
    joined = _reach(flow.merge, flow.edges, ends) - ends - {flow.merge} if flow.merge else set()
    after = _reach(flow.deliver, flow.edges) - {flow.deliver} if flow.deliver else set()
    return {
        "start": flow.start,
        "fork": flow.fork,
        "merge": flow.merge,
        "deliver": flow.deliver,
        "before": [n for n in order if n not in during and n not in after and n != flow.deliver],
        "each": [n for n in order if n in during and n not in joined and n != flow.merge],
        "joined": [n for n in order if n in joined],
        "after": [n for n in order if n in after],
        "lanes": list(flow.lanes),
        "gates": list(flow.gates),
        "bounds": {key: most for key, most in flow.bounds.items() if most is not None},
    }


def describe(flow: Flow) -> list[str]:
    """The workflow in words, a line for each step and each edge."""
    lines = []
    for node in flow.nodes.values():
        who = model_name(node.model) or " ".join(node.command)
        extra = [f"effort {node.effort}"] if node.effort else []
        if node.kind == "build" and node.takes > 1:
            extra.append(f"{node.takes} takes" + (", a part each" if node.split else ""))
        if node.workers:
            extra.append(f"{len(node.workers)} workers")
        if node.escalate:
            extra.append("escalates")
        if node.other_tool:
            why = "reviews its own repairs with it" if node.kind == "review" else "gets one try"
            extra.append(f"{model_name(node.other_tool)} {why}")
        lines.append(f"  {node.id:<14} {node.kind:<8} {' · '.join([who, *extra]).strip(' ·')}")
    for edge in flow.edges:
        gate = flow.nodes[edge.source].kind in GATES
        when = f" when it {'passes' if edge.when == 'pass' else 'fails'}" if gate else ""
        most = flow.bounds[edge.key]
        often = f", at most {most} time{'s' if most != 1 else ''}" if most else ""
        if not most and edge.key in flow.loops:  # only overnight
            often = ", as long as repairs make progress"
            if flow.limits.cycles < flow.limits.calls:
                often += f", at most {flow.limits.cycles} in all"
        lines.append(f"  {edge.source} -> {edge.target}{when}{often}")
    limits = flow.limits
    spend = f" · ${limits.usd} at most" if limits.usd is not None else ""
    lines.append(
        f"  limits: {limits.minutes} minutes · {limits.calls} agent calls · "
        f"{limits.parallel} at once{spend}"
    )
    gates = ", ".join(flow.gates)
    lines.append(
        f"  ends passed only if {gates} pass"
        if gates
        else "  nothing has to pass, so it can only end unverified"
    )
    return lines
