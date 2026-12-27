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
import hashlib
import json
import shlex
import sys
import tempfile
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, TextIO

from . import ending
from .agents import CLAUDE_SIGN_IN, PROVIDERS, AgentError, AgentResult, AgentSpec, run_agent
from .ask import LivePrinter, format_usd, load_prices
from .coderun import CodeResult, CodeRunner, extract_run_block, tool_instructions
from .errors import ArenaError, ProviderError
from .events import RUN, EventLog, Listener, read_events
from .pricing import PriceTable
from .process import ProcessRunner, sanitized_environment
from .replies import extract_json_object
from .runs import DEFAULT_RUN_ROOT, EVENTS_FILE, cancel_now, new_run_dir, stoppable

FINAL_MARKER = "FINAL ANSWER:"
DEFAULT_MAX_CALLS = 40
PROTOCOLS = ("divide", "independent")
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

INDEPENDENT_REPORT_SYSTEM = """\
You are one of several independent researchers given the exact same question and evidence. \
You work in complete isolation: you see no peer reports and no grading answer. Examine the \
evidence directly, check every number and assumption, separate measured quantities from \
estimates, and write your own independent first report. Be exact and do not pad."""

PEER_CHALLENGE_SYSTEM = """\
Every researcher's first report was frozen before any exchange. Below are your own frozen \
first report and your peers' frozen first reports. Run one bounded peer challenge: test each \
peer's assumptions, arithmetic and claims against the evidence, identify any unsupported \
inferences or missing controls, and state clearly whether you revise or stand by your finding."""

RECONCILE_SYSTEM = """\
You are reconciling an independent research study after all first reports were frozen and one \
bounded peer challenge completed. Write a concise reconciliation using these headings:
## Evidence
Cite the specific evidence, numbers and frozen reports that withstand scrutiny.
## Agreement
State what the independent researchers established together.
## Dissent
Preserve any unresolved disagreement, methodological limitation or minority objection \
honestly. Never hide dissent; write "None" only if every report and challenge converged \
without objection."""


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
    stop: dict[str, str] = field(default_factory=dict)  # why it did not pass, where, what next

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


def build_tree(
    layers: list[int], models: list[list[tuple[str, str]]], *, root_id: str = "lead"
) -> Node:
    """Agents in a layer are shared out as evenly as possible among the layer above."""
    provider, model = models[0][0]
    root = Node(root_id, 0, None, provider, model)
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


def _validate_independent_root(root: Node) -> None:
    if len(root.children) < 2 or any(child.children for child in root.children):
        raise ArenaError(
            "independent protocol requires one lead and at least two flat researchers "
            "(for example --layers 1,3)"
        )


def count_calls(root: Node, code_rounds: int = 0, *, protocol: str = "divide") -> int:
    """The most model calls the shape can make.

    In ``divide`` protocol every agent answers once and each agent with a team also plans once.
    In ``independent`` protocol every researcher writes one isolated first report and one bounded
    peer challenge after freeze, and the lead reconciles once. With code switched on each answer
    can take up to ``code_rounds`` further calls (one after each run).
    """
    if protocol not in PROTOCOLS:
        raise ArenaError(f"protocol must be one of {', '.join(PROTOCOLS)}")
    if code_rounds < 0:
        raise ArenaError("--code-rounds cannot be negative")
    if protocol == "independent":
        _validate_independent_root(root)
        return (2 * len(root.children) + 1) * (1 + code_rounds)
    nodes = walk(root)
    return len(nodes) * (1 + code_rounds) + sum(1 for node in nodes if node.children)


def describe(root: Node, *, protocol: str = "divide") -> list[dict[str, Any]]:
    """The planned tree, for the event log and the watch page."""
    if protocol == "independent":
        _validate_independent_root(root)
    rows: list[dict[str, Any]] = []
    for node in walk(root):
        base = {"parent": node.parent, "provider": node.provider, "model": node.model}
        role = "lead" if node.parent is None else "sub-lead" if node.children else "worker"
        rows.append({"id": node.id, "role": role, "layer": node.layer, **base})
        if node.children and protocol != "independent":
            rows.append({"id": node.plan_id, "role": "plan", "layer": node.layer, **base})
            rows[-1]["parent"] = node.id
    return rows


def render_tree(root: Node, *, protocol: str = "divide") -> str:
    if protocol == "independent":
        _validate_independent_root(root)
    lines = []
    for node in walk(root):
        label = f"{node.provider}:{node.model}" if node.model else node.provider
        if protocol == "independent":
            calls = "reconcile" if node.children else "first report + peer challenge"
        else:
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
    """Only a marked last line can supply a checker, never an inline quote or a draft."""
    # A pasted Unicode separator is still part of the same line. Markdown code
    # quotes and indented code are examples, even when they contain a marker.
    line = text.rstrip().rpartition("\n")[2]
    if line.startswith(("    ", "\t")):
        return None
    line = line.lstrip(" ").lstrip("*_")
    if line.startswith(f"`{FINAL_MARKER}`"):
        line = line[1:]
    if not line.startswith(FINAL_MARKER):
        return None
    return line[len(FINAL_MARKER) :].strip().strip("*_` ").strip() or None


def _report_digest(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()[:16]


def _freeze(events: Iterable[Mapping[str, Any]], root_id: str) -> Mapping[str, Any] | None:
    return next(
        (
            ev
            for ev in events
            if ev.get("kind") == "note"
            and ev.get("phase") == "reports_frozen"
            and ev.get("agent") == root_id
        ),
        None,
    )


def _challenge_prompt(question: str, frozen: Sequence[tuple[str, str, str]], index: int) -> str:
    own_id, own_text, own_sha = frozen[index]
    peers = [
        f"### Peer report {pid} (sha256:{psha})\n{ptext}"
        for pid, ptext, psha in frozen
        if pid != own_id
    ]
    return (
        f"## Question and evidence\n{question}\n\n"
        f"## Your frozen first report ({own_id}, sha256:{own_sha})\n{own_text}\n\n"
        "## Peers' frozen first reports\n\n" + "\n\n".join(peers)
    )


def _reconcile_prompt(
    question: str, frozen: Sequence[tuple[str, str, str]], challenges: Sequence[str]
) -> str:
    frozen_block = "\n\n".join(
        f"### Frozen first report {wid} (sha256:{sha})\n{text}" for wid, text, sha in frozen
    )
    challenge_block = "\n\n".join(
        f"### Peer challenge by {wid}\n{challenge}"
        for (wid, _, _), challenge in zip(frozen, challenges, strict=True)
    )
    return (
        f"## Question and evidence\n{question}\n\n"
        f"## Frozen first reports\n\n{frozen_block}\n\n"
        f"## Bounded peer challenges\n\n{challenge_block}"
    )


def _recorded_reply(event: Mapping[str, Any]) -> str:
    text = event.get("text")
    return text.strip() if event.get("ok") is True and isinstance(text, str) else ""


def _code_transcript(reply: str, event: Mapping[str, Any]) -> str:
    """Use the journal's timing precision both originally and on Resume."""
    outcome = CodeResult(event["exit_code"], event["timed_out"], event["output"], event["seconds"])
    return (
        f"\n\n### Your reply {event['round']}\n{reply.strip()}"
        f"\n\n### What run {event['round']} printed ({outcome.summary})\n```\n{outcome.output}\n```"
    )


def _attempt_error(events: Sequence[Mapping[str, Any]], agents: set[str]) -> str | None:
    """A retry can replace a cut-off call, never a completed answer."""
    pending: dict[str, Mapping[str, Any]] = {}
    prompts: dict[str, tuple[Any, ...]] = {}
    answered: dict[str, str] = {}
    continuations: dict[str, str] = {}
    for event in events:
        aid = str(event.get("agent") or "")
        if aid not in agents:
            continue
        kind = event.get("kind")
        if kind == "agent_started":
            seq = event.get("seq")
            if type(seq) is not int or seq <= 0:
                return f"missing request sequence for {aid}"
            if aid in answered:
                if aid.endswith(":challenge"):
                    worker = aid.removesuffix(":challenge")
                    return f"unbounded peer challenge calls (2) for {worker}"
                return f"duplicate answer from {aid}"
            prompt = tuple(event.get(k) for k in ("provider", "model", "system", "task"))
            if prompts.setdefault(aid, prompt) != prompt:
                return f"changed inputs on retry for {aid}"
            task = event.get("task")
            if aid in continuations and (
                not isinstance(task, str) or task.rpartition("\n\n")[0] != continuations[aid]
            ):
                return f"incorrect calculation transcript for {aid}"
            pending[aid] = event
        elif kind == "agent_finished":
            start = pending.pop(aid, None)
            if start is None or any(
                event.get(k) != start.get(k) for k in ("dispatch", "lane", "step", "visit")
            ):
                return f"reply without a matching dispatch for {aid}"
            begin, end = start.get("seq"), event.get("seq")
            if type(begin) is not int or type(end) is not int or not 0 < begin < end:
                return f"reply out of order for {aid}"
            if reply := _recorded_reply(event):
                answered[aid] = reply
        elif kind == "code":
            # A real Python turn permits one continuation with a new transcript.
            reply = answered.pop(aid, "")
            block = extract_run_block(reply)
            if not block or block != event.get("code"):
                return f"unexpected code round for {aid}"
            task = prompts.pop(aid)[-1]
            previous = continuations.get(aid, f"{task}\n\n## Your work so far")
            try:
                continuations[aid] = previous + _code_transcript(reply, event)
            except (KeyError, TypeError, ValueError):
                return f"missing calculation evidence for {aid}"
    if pending:
        return f"missing reply to the last request for {next(iter(pending))}"
    return None


def _missing_section(text: str) -> str | None:
    """Verify the requested structure. A final answer cannot stand in for dissent."""
    populated = set()
    section = ""
    for line in text.splitlines():
        body = line.strip()
        if body.startswith("#") and body.lstrip("#").startswith(" "):
            section = body[3:].strip().lower() if body.startswith("## ") else ""
        elif any(c.isalnum() for c in body) and not body.lstrip("*_`").startswith(FINAL_MARKER):
            populated.add(section)
    return next((s for s in ("evidence", "agreement", "dissent") if s not in populated), None)


def verify_independent_protocol(
    events: Sequence[Mapping[str, Any]],
    *,
    root_id: str = "lead",
    expected_workers: Sequence[str] | None = None,
    forbidden_inputs: Sequence[str] = (),
) -> CheckResult:
    """Deterministically verify an independent-research event log.

    Checks:
    1. Every expected researcher received the exact same question/evidence in Phase 1 with zero
       peer leakage and zero forbidden grading answers.
    2. Every researcher produced a non-empty Phase 1 report, and all Phase 1 reports finished and
       were frozen (``reports_frozen`` with matching SHA-256 digests) strictly before any Phase 2
       peer challenge started.
    3. Exactly one bounded peer challenge ran per researcher after the freeze barrier, receiving
       the frozen peer reports.
    4. Lead reconciliation received the frozen reports and challenges after all peers finished,
       and supplied evidence, agreement and dissent sections.
    """
    workers = list(expected_workers or [])
    freeze = _freeze(events, root_id)
    if not workers and freeze and isinstance(freeze.get("digests"), Mapping):
        workers = [str(k) for k in freeze["digests"]]
    if not workers:
        prefix = f"{root_id}."
        seen_w: list[str] = []
        for ev in events:
            aid = str(ev.get("agent") or "")
            if (
                ev.get("kind") == "agent_started"
                and aid.startswith(prefix)
                and ":" not in aid[len(prefix) :]
                and "." not in aid[len(prefix) :]
                and aid not in seen_w
            ):
                seen_w.append(aid)
        workers = seen_w
    if len(workers) < 2:
        return CheckResult("protocol", "FAIL", "at least two independent researchers are required")

    agents = {root_id, *workers, *(f"{wid}:challenge" for wid in workers)}
    if error := _attempt_error(events, agents):
        return CheckResult("protocol", "FAIL", error)

    p1_starts: dict[str, list[Mapping[str, Any]]] = {w: [] for w in workers}
    p1_finishes: dict[str, list[Mapping[str, Any]]] = {w: [] for w in workers}
    ch_starts: dict[str, list[Mapping[str, Any]]] = {w: [] for w in workers}
    ch_finishes: dict[str, list[Mapping[str, Any]]] = {w: [] for w in workers}
    lead_starts: list[Mapping[str, Any]] = []
    lead_finishes: list[Mapping[str, Any]] = []

    for ev in events:
        aid = str(ev.get("agent") or "")
        kind = str(ev.get("kind") or "")
        if (
            kind in ("agent_started", "agent_finished")
            and aid.startswith(f"{root_id}.")
            and aid not in agents
        ):
            return CheckResult("protocol", "FAIL", f"unaccounted researcher {aid}")
        if aid == f"{root_id}:plan" and kind == "agent_started":
            return CheckResult(
                "protocol", "FAIL", "independent protocol must not split work through a planner"
            )
        if aid in p1_starts:
            if kind == "agent_started":
                p1_starts[aid].append(ev)
            elif kind == "agent_finished":
                p1_finishes[aid].append(ev)
        elif aid.endswith(":challenge") and aid[: -len(":challenge")] in ch_starts:
            wid = aid[: -len(":challenge")]
            if kind == "agent_started":
                ch_starts[wid].append(ev)
            elif kind == "agent_finished":
                ch_finishes[wid].append(ev)
        elif aid == root_id:
            if kind == "agent_started":
                lead_starts.append(ev)
            elif kind == "agent_finished":
                lead_finishes.append(ev)

    # 1. Check all Phase 1 reports exist and are non-empty.
    p1_texts: dict[str, str] = {}
    p1_tasks: set[str] = set()
    for wid in workers:
        if not p1_starts[wid] or not p1_finishes[wid]:
            return CheckResult("protocol", "FAIL", f"missing first report from {wid}")
        text = _recorded_reply(p1_finishes[wid][-1])
        if not text:
            return CheckResult("protocol", "FAIL", f"empty or failed first report from {wid}")
        p1_texts[wid] = text
        first_task = p1_starts[wid][0].get("task")
        if not isinstance(first_task, str) or not first_task.strip():
            return CheckResult("protocol", "FAIL", f"missing question for {wid}")
        p1_tasks.add(first_task)
        combined_input = f"{p1_starts[wid][0].get('system') or ''}\n{first_task}"
        for secret in forbidden_inputs:
            if secret and secret in combined_input:
                return CheckResult(
                    "protocol", "FAIL", f"forbidden grading answer leaked into {wid} input"
                )
        if "## Peers' frozen first reports" in combined_input:
            return CheckResult("protocol", "FAIL", f"peer report header leaked into {wid} Phase 1")

    if len(p1_tasks) != 1:
        return CheckResult(
            "protocol", "FAIL", "researchers did not receive identical question and evidence"
        )
    shared_question = next(iter(p1_tasks))

    # Cross-check that no researcher's Phase 1 prompt contained another researcher's report body.
    for wid in workers:
        prompt_text = (
            f"{p1_starts[wid][0].get('system') or ''}\n{p1_starts[wid][0].get('task') or ''}"
        )
        for other_id, other_report in p1_texts.items():
            if other_id == wid:
                continue
            probe = other_report[:120].strip()
            if len(probe) >= 20 and probe not in shared_question and probe in prompt_text:
                return CheckResult(
                    "protocol", "FAIL", f"peer report from {other_id} leaked into {wid} Phase 1"
                )

    # 2. Check freeze barrier exists, has matching SHA-256 digests, and precedes every exchange.
    if freeze is None:
        return CheckResult("protocol", "FAIL", "first reports were not frozen before exchange")
    freeze_seq = freeze.get("seq")
    if type(freeze_seq) is not int or freeze_seq <= 0:
        return CheckResult("protocol", "FAIL", "invalid freeze sequence")
    raw_digests = freeze.get("digests")
    digests = dict(raw_digests) if isinstance(raw_digests, Mapping) else {}
    if freeze.get("count") != len(workers) or len(digests) != len(workers):
        return CheckResult("protocol", "FAIL", "frozen researcher count does not match the team")
    for wid in workers:
        fin_seq = int(p1_finishes[wid][-1].get("seq") or 0)
        if fin_seq >= freeze_seq:
            return CheckResult(
                "protocol",
                "FAIL",
                f"{wid} finished after freeze barrier ({fin_seq} >= {freeze_seq})",
            )
        expected_sha = _report_digest(p1_texts[wid])
        if digests.get(wid) != expected_sha:
            return CheckResult("protocol", "FAIL", f"frozen digest mismatch for {wid}")

    # 3. Check one bounded peer challenge per researcher after freeze.
    frozen = [(wid, p1_texts[wid], digests[wid]) for wid in workers]
    challenges = []
    max_challenge_end = freeze_seq
    for index, wid in enumerate(workers):
        if not ch_starts[wid] or not ch_finishes[wid]:
            return CheckResult("protocol", "FAIL", f"missing peer challenge from {wid}")
        start_seq = int(ch_starts[wid][0].get("seq") or 0)
        end_seq = int(ch_finishes[wid][-1].get("seq") or 0)
        if start_seq <= freeze_seq:
            return CheckResult(
                "protocol",
                "FAIL",
                f"{wid}:challenge started before freeze ({start_seq} <= {freeze_seq})",
            )
        challenge = _recorded_reply(ch_finishes[wid][-1])
        if not challenge:
            return CheckResult("protocol", "FAIL", f"empty or failed peer challenge from {wid}")
        expected = _challenge_prompt(shared_question, frozen, index)
        if ch_starts[wid][0].get("task") != expected:
            return CheckResult("protocol", "FAIL", f"{wid}:challenge received incorrect reports")
        challenges.append(challenge)
        max_challenge_end = max(max_challenge_end, end_seq)

    # 4. Check lead reconciliation ran after challenges and cites evidence and dissent.
    if not lead_starts or not lead_finishes:
        return CheckResult("protocol", "FAIL", "missing lead reconciliation")
    lead_start_seq = int(lead_starts[0].get("seq") or 0)
    if lead_start_seq <= max_challenge_end:
        return CheckResult(
            "protocol",
            "FAIL",
            f"reconciliation started before peer challenges finished "
            f"({lead_start_seq} <= {max_challenge_end})",
        )
    lead_text = _recorded_reply(lead_finishes[-1])
    if not lead_text:
        return CheckResult("protocol", "FAIL", "lead reconciliation failed or was empty")
    if lead_starts[0].get("task") != _reconcile_prompt(shared_question, frozen, challenges):
        return CheckResult("protocol", "FAIL", "lead received incorrect reports or challenges")
    if missing_part := _missing_section(lead_text):
        return CheckResult(
            "protocol", "FAIL", f"lead reconciliation omitted explicit {missing_part}"
        )

    return CheckResult(
        "protocol",
        "PASS",
        f"{len(workers)} independent reports frozen before 1 bounded peer challenge and reconciled",
    )


class Swarm:
    def __init__(
        self,
        root: Node,
        question: str,
        log: EventLog,
        *,
        protocol: str = "divide",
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
        dispatch: Callable[[AgentSpec], AgentResult] | None = None,
        forbidden_inputs: Sequence[str] = (),
    ) -> None:
        if parallel < 1:
            raise ArenaError("--parallel must be at least 1")
        if protocol not in PROTOCOLS:
            raise ArenaError(f"protocol must be one of {', '.join(PROTOCOLS)}")
        if protocol == "independent":
            _validate_independent_root(root)
        self.root, self.question, self.log = root, question, log
        self.protocol = protocol
        self._forbidden_inputs = tuple(forbidden_inputs)
        self._dispatch = dispatch
        self._sign_in_required = threading.Event()
        self._gate = threading.BoundedSemaphore(parallel)
        self._runner = runner or ProcessRunner()
        self._prices, self._clients = prices, clients or {}
        self._cancel = cancel or threading.Event()
        self._effort, self._timeout, self._max_tokens = effort, timeout_seconds, max_output_tokens
        self._scripts = scripts or {}
        self._code, self._code_rounds = code, code_rounds
        # Workflow agent IDs include the lane and visit. A recovered model call
        # must get its original calculation back, including the reported time.
        self._saved_code = {}
        if code and dispatch:
            self._saved_code = {
                (e["agent"], e["round"]): e for e in read_events(log.path) if e["kind"] == "code"
            }
        self._script_turn: dict[str, int] = {}
        self._results: list[AgentResult] = []
        # CLI agents can read files where they start. An empty directory keeps them away
        # from whatever is beside the command, such as a file of exact answers.
        self._agent_dir: Path
        self._results_lock = threading.Lock()

    def run(self) -> SwarmResult:
        checks: list[CheckResult] = []
        with tempfile.TemporaryDirectory(prefix="team-swarm-") as scratch:
            self._agent_dir = Path(scratch)
            if self.protocol == "independent":
                lead = self._solve_independent(self.root, self.question)
            else:
                lead = self._solve(self.root, self.question)
        stopped = self._cancel.is_set()
        ok = not stopped and lead.ok and bool(lead.text.strip())
        recorded = []
        if not stopped and (self.protocol == "independent" or (ok and self._dispatch)):
            recorded = list(read_events(self.log.path))
        if ok and self._dispatch:
            # On Resume a dispatch may return a saved reply without another call.
            # Only the last completed turn per agent can supply this answer.
            logged = {
                e["agent"]: e for e in recorded if e["kind"] in ("agent_started", "agent_finished")
            }
            for aid, result in {r.agent_id: r for r in self._results}.items():
                last = logged.get(aid, {})
                if result.ok and (last.get("ok") is not True or last.get("text") != result.text):
                    raise AgentError(f"The reply from {aid} differs from the recorded answer.")
        if self.protocol == "independent" and not stopped:
            verified = verify_independent_protocol(
                recorded,
                root_id=self.root.id,
                expected_workers=[c.id for c in self.root.children],
                forbidden_inputs=self._forbidden_inputs,
            )
            self.log.emit(
                RUN,
                "check",
                name=verified.name,
                status=verified.status,
                detail=verified.detail,
            )
            checks.append(verified)
            if verified.status != "PASS":
                ok = False
        return SwarmResult(
            ok=ok,
            stopped=stopped,
            answer=lead.text,
            final=extract_final(lead.text),
            results=self._results,
            checks=checks,
        )

    def _isolated_cwd(self, name: str) -> Path:
        safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in name)
        place = self._agent_dir / safe
        place.mkdir(parents=True, exist_ok=True)
        return place

    def _call(
        self, node: Node, agent_id: str, system: str, task: str, *, cwd: Path | None = None
    ) -> AgentResult:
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
            cwd=cwd or self._agent_dir,
            script=self._script_for(agent_id),
        )
        with self._gate:  # held only while this one call runs, never while waiting on a team
            if self._sign_in_required.is_set():
                # Already running peers can finish. An unstarted step has no usage or log entry.
                return AgentResult(agent_id, False, "", CLAUDE_SIGN_IN)
            result = (
                self._dispatch(spec)
                if self._dispatch
                else run_agent(
                    spec,
                    self.log,
                    runner=self._runner,
                    prices=self._prices,
                    client=self._clients.get(node.provider),
                    cancel=self._cancel,
                )
            )
            if result.agent_id != agent_id:
                raise AgentError(f"Expected a reply from {agent_id}, got {result.agent_id}.")
            if result.error == CLAUDE_SIGN_IN:
                self._sign_in_required.set()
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

    def _answer(
        self,
        node: Node,
        system: str,
        task: str,
        *,
        agent_id: str | None = None,
        cwd: Path | None = None,
        closing: str | None = None,
    ) -> AgentResult:
        """One agent's answer to its task, running any code it asks for along the way."""
        aid = agent_id or node.id
        end = (FINAL_INSTRUCTION if node.parent is None else "") if closing is None else closing
        if self._code is None:
            return self._call(node, aid, system + NO_TOOLS + end, task, cwd=cwd)
        system += tool_instructions(self._code, self._code_rounds) + end
        result = self._call(node, aid, system, task, cwd=cwd)
        transcript = ""
        for used in range(1, self._code_rounds + 1):
            code = extract_run_block(result.text) if result.ok else None
            if code is None:
                break
            record = self._saved_code.get((aid, used))
            if record is None:
                outcome = self._code.run(code)
                record = self.log.emit(
                    aid,
                    "code",
                    round=used,
                    code=code,
                    output=outcome.output,
                    exit_code=outcome.exit_code,
                    timed_out=outcome.timed_out,
                    seconds=round(outcome.seconds, 3),
                )
            elif record["code"] != code:
                raise AgentError(f"The code for {aid} round {used} changed before recovery.")
            transcript += _code_transcript(result.text, record)
            left = self._code_rounds - used
            status = (
                f"You have {left} run{'s' if left != 1 else ''} left."
                if left
                else "You have no runs left: reply now with your answer and no run block."
            )
            result = self._call(
                node,
                aid,
                system,
                f"{task}\n\n## Your work so far{transcript}\n\n{status}",
                cwd=cwd,
            )
        return result

    def _solve_independent(self, node: Node, question: str) -> AgentResult:
        """Independent research: isolated reports -> freeze -> 1 challenge -> reconcile."""
        children = node.children
        count = len(children)

        # Phase 1: identical question & evidence in separate contexts and isolated directories.
        def run_first(pair: tuple[int, Node]) -> AgentResult:
            idx, child = pair
            return self._answer(
                child,
                INDEPENDENT_REPORT_SYSTEM,
                question,
                agent_id=child.id,
                cwd=self._isolated_cwd(f"p1-{idx}-{child.id}"),
                closing="",
            )

        with ThreadPoolExecutor(max_workers=count, thread_name_prefix=f"{node.id}-p1") as pool:
            first_reports = list(pool.map(run_first, enumerate(children, start=1)))

        if self._cancel.is_set():
            return AgentResult(node.id, False, "", "stopped", [])

        missing = [
            child.id
            for child, rep in zip(children, first_reports, strict=True)
            if not rep.ok or not rep.text.strip()
        ]
        if missing:
            reason = f"missing independent first report from {', '.join(missing)}"
            self.log.emit(node.id, "note", message=f"Independent protocol failed: {reason}.")
            return AgentResult(node.id, False, "", reason, [])

        # Freeze barrier: commit SHA-256 digests of all Phase 1 reports before any exchange.
        frozen: tuple[tuple[str, str, str], ...] = tuple(
            (child.id, rep.text.strip(), _report_digest(rep.text))
            for child, rep in zip(children, first_reports, strict=True)
        )
        digests = {wid: sha for wid, _, sha in frozen}
        prior = _freeze(read_events(self.log.path), node.id)
        if prior is None:
            self.log.emit(
                node.id,
                "note",
                phase="reports_frozen",
                protocol="independent",
                count=count,
                digests=digests,
                message=f"Froze {count} independent first reports before peer challenge.",
            )
        elif prior.get("digests") != digests:
            raise AgentError("The first reports changed after they were frozen.")

        # Phase 2: one bounded peer challenge per researcher using frozen peer reports.
        def run_challenge(pair: tuple[int, Node]) -> AgentResult:
            idx, child = pair
            return self._answer(
                child,
                PEER_CHALLENGE_SYSTEM,
                _challenge_prompt(question, frozen, idx - 1),
                agent_id=f"{child.id}:challenge",
                cwd=self._isolated_cwd(f"p2-{idx}-{child.id}"),
                closing="",
            )

        with ThreadPoolExecutor(max_workers=count, thread_name_prefix=f"{node.id}-p2") as pool:
            challenges = list(pool.map(run_challenge, enumerate(children, start=1)))

        if self._cancel.is_set():
            return AgentResult(node.id, False, "", "stopped", [])

        missing_ch = [
            f"{child.id}:challenge"
            for child, ch in zip(children, challenges, strict=True)
            if not ch.ok or not ch.text.strip()
        ]
        if missing_ch:
            reason = f"missing peer challenge from {', '.join(missing_ch)}"
            self.log.emit(node.id, "note", message=f"Independent protocol failed: {reason}.")
            return AgentResult(node.id, False, "", reason, [])

        # Phase 3: lead reconciliation citing evidence and preserving dissent.
        return self._answer(
            node,
            RECONCILE_SYSTEM,
            _reconcile_prompt(question, frozen, [ch.text.strip() for ch in challenges]),
            agent_id=node.id,
            cwd=self._isolated_cwd(f"p3-{node.id}"),
            closing=FINAL_INSTRUCTION,
        )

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
        if plan.error == CLAUDE_SIGN_IN:
            return plan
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
            status = "UNKNOWN"
            if not done.timed_out and done.exit_code is not None:
                status = {0: "PASS", 1: "FAIL"}.get(done.exit_code, "UNKNOWN")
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
    parser.add_argument(
        "--protocol",
        choices=PROTOCOLS,
        default="divide",
        help="divide splits into sub-tasks (default); independent freezes isolated first reports "
        "before one bounded peer challenge and reconciliation",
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

    protocol: str = "divide"
    parallel: int = 3
    effort: str | None = None
    timeout_seconds: int = 600
    max_output_tokens: int = 8000
    check_timeout: int = 120
    prices: PriceTable | None = None
    code: CodeRunner | None = None
    code_rounds: int = 2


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
    listener: Listener | None = None,
) -> tuple[SwarmResult, Path]:
    """Run one swarm to completion in a new run directory, check it, and finish its log."""

    run_dir = new_run_dir(run_root, "swarm")
    (run_dir / "question.md").write_text(question, encoding="utf-8")
    rounds = settings.code_rounds if settings.code else 0
    runner = ProcessRunner()
    with EventLog(run_dir / EVENTS_FILE, listener) as log:
        log.emit(
            RUN,
            "run_started",
            mode="swarm",
            protocol=settings.protocol,
            question=question,
            layers=layers,
            parallel=settings.parallel,
            planned_calls=count_calls(root, rounds, protocol=settings.protocol),
            code=settings.code.isolation if settings.code else None,
            tree=describe(root, protocol=settings.protocol),
        )
        with stoppable(run_dir, runner) as cancel:
            swarm = Swarm(
                root,
                question,
                log,
                protocol=settings.protocol,
                parallel=settings.parallel,
                runner=runner,
                prices=settings.prices,
                cancel=cancel,
                effort=settings.effort,
                timeout_seconds=settings.timeout_seconds,
                max_output_tokens=settings.max_output_tokens,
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
        if result.ok and not result.stopped and checks:
            runner.reset_cancellation()
            result.checks.extend(
                run_checks(list(checks), run_dir, log, runner, settings.check_timeout)
            )
        if red := [item for item in result.checks if item.status != "PASS"]:
            result.ok = False
            result.stop = ending.stop(
                " and ".join(
                    f"the {item.name} check did not pass"
                    + (f" ({item.detail})" if item.detail else "")
                    for item in red
                ),
                "It stopped at the checks, after the answer was written.",
                "Read the answer and what the check printed, then ask again",
            )
        elif not result.ok and not result.stopped:
            lost = [(item.agent_id, item.error) for item in result.results if not item.ok]
            result.stop = ending.unanswered(lost or [("the lead", None)])
        log.emit(
            RUN,
            "run_finished",
            ok=result.ok,
            stopped=result.stopped,
            **({"stop": result.stop} if result.stop else {}),
            final=result.final or ending.message(result.stop) or None,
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
    agents = len(walk(root))
    calls = count_calls(root, rounds, protocol=args.protocol)
    size = f"{agents} agents, {'up to ' if rounds else ''}{calls} model calls"

    if args.dry_run:
        print(render_tree(root, protocol=args.protocol), file=stream)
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
        protocol=args.protocol,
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
    if result.stopped:
        return 3
    if result.ok:
        return 0
    # A supplied check rejected a completed answer (1), or the swarm itself failed (3).
    if not result.checks or (args.protocol == "independent" and result.checks[0].status != "PASS"):
        return 3
    return 1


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
    if result.stop:
        print(ending.message(result.stop), file=out)
    print(f"Full answer: {run_dir / 'answer.md'}", file=out)
    print(f"Event log:   {run_dir / EVENTS_FILE}", file=out)
    print(f"Watch it:    team watch {run_dir}", file=out)
