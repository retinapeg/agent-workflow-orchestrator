"""The one place this project calls a model.

``run_agent(spec, log)`` sends one task to one agent and returns its answer. While the agent
works, everything it does is written to the run's event log (see ``events.py``): the prompt as
sent, each chunk of the answer as it arrives, each tool it uses, and at the end its token usage
and cost. Callers never see provider differences; they pick a provider by name.

Providers
---------
``claude``     Claude Code CLI, on the signed-in subscription
``codex``      Codex CLI, on the signed-in subscription
``anthropic``  Anthropic API, billed per token (needs ``ANTHROPIC_API_KEY``)
``openai``     OpenAI API, billed per token (needs ``OPENAI_API_KEY``)
``scripted``   no model: replays fixed text, for tests and offline demos

A swarm is this function called many times at once; ``run_agents`` does that with a cap on how
many run in parallel.
"""

from __future__ import annotations

import codecs
import json
import re
import sys
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from . import allowance, research
from .errors import ArenaError
from .events import EventLog
from .pricing import PriceTable, price_calls
from .process import ProcessRunner, ProcessTerminationError, sanitized_environment
from .replies import unique_fields
from .streams import codex_error, codex_reconnects, parse_claude_stream, parse_codex_stream
from .team_mail import Mailbox

PROVIDERS = ("claude", "codex", "anthropic", "openai", "scripted")
Access = Literal["none", "read", "write"]

# What the CLI child processes may inherit. USER and LOGNAME let macOS credential-store lookups
# resolve the signed-in user; CODEX_HOME locates the Codex sign-in.
CLI_ENV = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TMPDIR", "CODEX_HOME")
MAX_CLI_OUTPUT_BYTES = 50_000_000

_READ_TOOLS = "Read,Glob,Grep"
# An agent that changes code must be able to run it. Its shell is confined to its working
# directory with no network (see ``claude_argv``), as Codex's is.
_WRITE_TOOLS = "Read,Glob,Grep,Edit,Write,Bash"
_NO_TOOLS = (
    "You have no tools in this conversation: you cannot read files, search or run anything. "
    "Never write out a tool call. Answer from what you know and what you were given, and say "
    "plainly when that is not enough."
)
# A model that was given no tools sometimes writes a tool call out as text. That is not an
# answer, and nothing was run.
_TOOL_MARKUP = re.compile(r"<(?:antml:)?invoke[\s:>]|<function_calls>|<parameter name=|<tool_call>")
UNRUN_TOOL_CALL = (
    "the model wrote out a tool call instead of answering; it has no such tool here, so "
    "nothing was run"
)


DEFAULT_MODEL = "default"  # CLI providers: leave the model to the CLI itself
STOPPED = "stopped"  # the ``error`` of an agent that was cancelled


class AgentError(ArenaError):
    """The agent could not be started at all (bad spec, missing SDK, missing executable)."""


@dataclass(frozen=True)
class AgentSpec:
    """One agent and the one task it is given."""

    agent_id: str
    provider: str
    model: str
    task: str
    system: str = ""
    parent: str | None = None  # the agent that delegated this task, for the tree view
    # CLI providers only: "none" gives the agent no tools, "read" lets it read files under
    # ``cwd``, "write" lets it edit them too. API providers never have tools.
    access: Access = "none"
    cwd: Path | None = None
    effort: str | None = None
    timeout_seconds: int = 600
    max_output_tokens: int = 8000
    max_turns: int = 40
    remaining_usd: str | None = None  # print-mode provider ceiling, where supported
    executable: str | None = None
    script: tuple[str, ...] = ()  # scripted provider: the chunks to replay
    script_delay_seconds: float = 0.0
    # CLI providers: a conversation that can be carried on. ``remember`` keeps this call's
    # session so a later call can continue it; ``session`` is the one to continue now.
    remember: bool = False
    session: str | None = None
    # CLI providers: a project's shared record (context.py), offered to the agent as tools over
    # MCP. ``context_tags`` says where what it adds came from: the run and the step.
    context_store: Path | None = None
    context_tags: tuple[tuple[str, str], ...] = ()
    verdict: bool = False  # a gate needs one final answer
    team_mail: Mailbox | None = None  # only assigned to split builders
    lounge: research.Channel | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.lounge and (
            self.provider != "claude"
            or self.access != "none"
            or self.context_store
            or self.team_mail
            or self.session
            or self.remember
            or self.cwd
            or self.executable
        ):
            raise AgentError("Research participants require a fresh tool-free Claude Code channel.")
        if self.provider not in PROVIDERS:
            raise AgentError(
                f"unknown provider {self.provider!r}; choose one of {', '.join(PROVIDERS)}"
            )
        if not self.agent_id or not self.task.strip():
            raise AgentError("an agent needs an id and a non-empty task")
        if self.provider != "scripted" and not self.model:
            raise AgentError(f"agent {self.agent_id}: a model is required")
        if self.access != "none" and self.provider in {"claude", "codex"} and self.cwd is None:
            raise AgentError(f"agent {self.agent_id}: access={self.access!r} needs a cwd")


@dataclass(frozen=True)
class AgentResult:
    agent_id: str
    ok: bool
    text: str
    error: str | None
    calls: list[dict[str, Any]] = field(default_factory=list)
    cost_usd: str | None = None  # None means not known, never zero
    cost_source: str | None = None  # "cli" (reported by the CLI) or "table" (priced by us)
    cost_missing: list[str] = field(default_factory=list)  # why the cost is not known
    cost_note: str | None = None  # an assumption the estimate rests on
    duration_seconds: float = 0.0
    session: str | None = None  # the provider's session, when one was kept


@dataclass
class _Outcome:
    text: str = ""
    error: str | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)
    cli_cost: str | None = None
    session: str | None = None


def _missing_breakdown(call: dict[str, Any], prices: PriceTable) -> bool:
    if "cache_write" in call.get("not_applicable", ()):
        return False
    if call.get("cache_write") is None:
        return True
    rates = prices.models.get(str(call.get("model")), {})
    return bool(
        call["cache_write"]
        and "cache_write_1h_per_mtok" in rates
        and (call.get("cache_write_5m") is None or call.get("cache_write_1h") is None)
    )


CLAUDE_SIGN_IN = "Claude Code sign-in failed. Use claude auth login to sign in again."
_LOGIN_FAILURE = re.compile(
    r"failed to authenticate: this login|not logged in .+ /login|authentication_failed", re.I
)


def quota_refusal(message: str | None) -> bool:
    """Classify failure diagnostics only, as in desktop-swarm's provider adapter."""
    return allowance.refused(message)


def _own_words(event: dict[str, Any], private: bool) -> str:
    """Why Claude Code failed. Its status alone can say "success" for a call that did."""
    status = event.get("subtype")
    if private or status not in (None, "success"):
        return str(status or "error")
    said = event.get("error") or event.get("result") or event.get("errors") or "error"
    return " ".join(str(said).split())[:300]


def run_agent(
    spec: AgentSpec,
    log: EventLog,
    *,
    runner: ProcessRunner | None = None,
    prices: PriceTable | None = None,
    client: Any = None,
    cancel: threading.Event | None = None,
) -> AgentResult:
    """Run one agent to completion, streaming its work into ``log``.

    Never raises for a failure inside the agent: that comes back as ``ok=False`` with the
    reason in ``error`` and whatever text arrived before it. ``client`` injects an SDK client
    for the API providers (tests use this). Setting ``cancel`` stops the agent at its next
    chunk; CLI agents are stopped by cancelling ``runner``.
    """

    started = time.monotonic()
    log.emit(
        spec.agent_id,
        "agent_started",
        provider=spec.provider,
        model=spec.model,
        parent=spec.parent,
        access=spec.access,
        effort=spec.effort,
        system="" if spec.lounge else spec.system,
        task="" if spec.lounge else spec.task,
    )
    stop = cancel or threading.Event()
    if stop.is_set():
        outcome = _Outcome(error=STOPPED)
    else:
        try:
            handler = _HANDLERS[spec.provider]
            outcome = handler(spec, log, runner or ProcessRunner(), client, stop)
        except ProcessTerminationError:
            # A possibly active writer is an ownership failure. Never retry it
            # as a provider error or turn it into a successful stop.
            log.emit(spec.agent_id, "error", message="Could not confirm agent shutdown.")
            raise
        except Exception as exc:  # noqa: BLE001 - one agent's failure must not take down a swarm
            outcome = _Outcome(error=f"{type(exc).__name__}: {exc}")
        if stop.is_set():
            outcome.error = STOPPED
        elif outcome.error is None and _TOOL_MARKUP.search(outcome.text):
            outcome.error = UNRUN_TOOL_CALL
    if spec.lounge:
        if outcome.error:
            outcome.text = ""
            if quota_refusal(outcome.error):
                outcome.error = "Claude subscription usage limit reached."
            elif outcome.error not in (STOPPED, CLAUDE_SIGN_IN):
                outcome.error = (
                    "Claude Code did not complete a tool-free turn. Check sign-in and model access."
                )
        else:
            try:
                outcome.text = research.publish(outcome.text)
            except (ValueError, RecursionError):
                outcome.text, outcome.error = "", "Invalid Research reply. No entry was published."
    if outcome.error:
        log.emit(spec.agent_id, "error", message=outcome.error)

    cost, source = outcome.cli_cost, "cli" if outcome.cli_cost else None
    missing: list[str] = []
    note: str | None = None
    if cost is None and outcome.calls and prices is not None:
        assumed = dict(prices.assumed).get(spec.provider)
        for call in outcome.calls:
            if call.get("model") == DEFAULT_MODEL and assumed:
                call["model"], call["model_source"] = assumed, "assumed"
                note = f"model not reported; priced as {assumed}"
    if cost is None and outcome.calls:
        if prices is None:
            missing = ["no pricing table"]
        else:
            priced = price_calls(outcome.calls, prices)
            missing = list(priced["missing"])
            # A partial sum would read as the full cost, so it is only reported when complete.
            if not missing:
                cost, source = priced["cost_usd"], "table"
                if priced["long_context_unknown"] or any(
                    _missing_breakdown(call, prices) for call in outcome.calls
                ):
                    note = note or "incomplete usage breakdown; estimated from base rates"
    result = AgentResult(
        agent_id=spec.agent_id,
        ok=outcome.error is None,
        text=outcome.text,
        error=outcome.error,
        calls=outcome.calls,
        cost_usd=cost,
        cost_source=source,
        cost_missing=missing,
        cost_note=note if cost is not None else None,
        duration_seconds=round(time.monotonic() - started, 3),
        session=outcome.session,
    )
    log.emit(
        spec.agent_id,
        "agent_finished",
        ok=result.ok,
        text=result.text,
        error=result.error,
        calls=result.calls,
        cost_usd=result.cost_usd,
        cost_source=result.cost_source,
        cost_missing=result.cost_missing,
        cost_note=result.cost_note,
        duration_seconds=result.duration_seconds,
        session=result.session,
    )
    return result


def run_agents(
    specs: Sequence[AgentSpec],
    log: EventLog,
    *,
    parallel: int = 3,
    runner: ProcessRunner | None = None,
    prices: PriceTable | None = None,
    clients: dict[str, Any] | None = None,
    cancel: threading.Event | None = None,
) -> list[AgentResult]:
    """Run many agents, at most ``parallel`` at a time. Results come back in ``specs`` order.

    Once ``cancel`` is set, agents that have not started are skipped and reported as stopped.
    """

    if parallel < 1:
        raise AgentError("parallel must be at least 1")
    ids = [spec.agent_id for spec in specs]
    if len(set(ids)) != len(ids):
        raise AgentError("agent ids must be unique within a run")
    shared = runner or ProcessRunner()
    lookup = clients or {}
    with ThreadPoolExecutor(max_workers=parallel, thread_name_prefix="agent") as pool:
        futures = [
            pool.submit(
                run_agent,
                spec,
                log,
                runner=shared,
                prices=prices,
                client=lookup.get(spec.provider),
                cancel=cancel,
            )
            for spec in specs
        ]
        return [future.result() for future in futures]


# --------------------------------------------------------------------------- shared helpers


def _prompt(spec: AgentSpec) -> str:
    """CLI providers take one prompt on stdin, so the system text goes in front of the task."""
    return f"{spec.system.strip()}\n\n{spec.task.strip()}\n" if spec.system.strip() else spec.task


class _LineFeed:
    """Turn the byte chunks a process prints into complete JSON objects, one per line."""

    def __init__(self, handle: Callable[[dict[str, Any]], None]) -> None:
        self._handle = handle
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._buffer = ""
        self.malformed = False

    def __call__(self, channel: str, chunk: bytes) -> None:
        if channel != "stdout":
            return
        self._buffer += self._decoder.decode(chunk)
        *lines, self._buffer = self._buffer.split("\n")
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line, object_pairs_hook=unique_fields)
            except (ValueError, RecursionError):
                self.malformed = True
                continue
            if isinstance(event, dict) and isinstance(event.get("type"), str):
                self._handle(event)
            else:
                self.malformed = True

    def finish(self) -> None:
        # A terminal failure can be the last line, without a trailing newline.
        self("stdout", b"\n")


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _process_failure(result: Any, what: str) -> str | None:
    if result.timed_out:
        return f"{what} timed out after {result.duration_seconds:.0f}s"
    if result.exit_code != 0:
        # Some CLIs explain a failure on stdout, so fall back to its last plain-text lines.
        plain = [line for line in (result.stdout or "").splitlines() if line.strip()[:1] != "{"]
        tail = ((result.stderr or "").strip().splitlines() or plain)[-3:]
        return f"{what} exited with code {result.exit_code}" + (
            ": " + " | ".join(line.strip()[:300] for line in tail) if tail else ""
        )
    return None


# --------------------------------------------------------------------------- Claude Code CLI


CONTEXT_SERVER = "context"
CONTEXT_TOOLS = ("context_search", "context_get", "context_add")


def context_server(spec: AgentSpec) -> dict[str, Any] | None:
    """How a tool starts the server that offers the shared record: a command, and where from.

    The same for every provider; each is told it in its own way (``claude_argv``,
    ``codex_argv``). An agent with no tools at all is not given these either.
    """
    if spec.context_store is None or spec.access == "none":
        return None
    package = str(Path(__file__).resolve().parent.parent)
    args = ["-m", "agent_arena.context_mcp", "--store", str(spec.context_store)]
    if spec.team_mail and spec.access == "write":
        box = spec.team_mail
        args.insert(0, "-P")  # Never import the server from the builder's checkout.
        args.extend(["--team", str(box.run_dir.absolute()), box.lane, ",".join(box.peers)])
    return {
        "command": sys.executable,
        "args": args,
        "env": {"PYTHONPATH": package, **dict(spec.context_tags)},
    }


def claude_argv(spec: AgentSpec, session: str | None = None) -> list[str]:
    """``session`` is the id a new, kept session is to have (see ``AgentSpec.remember``)."""
    tools = {"none": "", "read": _READ_TOOLS, "write": _WRITE_TOOLS}[spec.access]
    server = context_server(spec)
    servers = {CONTEXT_SERVER: server} if server else {}
    names: tuple[str, ...] = CONTEXT_TOOLS
    if spec.team_mail and spec.access == "write":
        names = (*names, "team_send", "team_read")
    allowed = ",".join([tools, *(f"mcp__{CONTEXT_SERVER}__{name}" for name in names if server)])
    settings: dict[str, Any] = {"disableAllHooks": True}
    if spec.access == "write":
        # Commands run inside the working directory only, with no network, and never outside
        # that sandbox. Checked against the real CLI: a write elsewhere is refused.
        settings["sandbox"] = {
            "enabled": True,
            "autoAllowBashIfSandboxed": True,
            "allowUnsandboxedCommands": False,
        }
    if spec.session:
        kept = ["--resume", spec.session]
    elif session:
        kept = ["--session-id", session]
    else:
        kept = ["--no-session-persistence"]
    return [
        spec.executable or "claude",
        "-p",
        *(["--max-budget-usd", spec.remaining_usd] if spec.remaining_usd else []),
        *(["--model", spec.model] if spec.model != DEFAULT_MODEL else []),
        *(["--effort", spec.effort] if spec.effort else []),
        "--output-format",
        "stream-json",
        "--verbose",
        # Without this the stream carries no text deltas and no final per-call token counts.
        "--include-partial-messages",
        *kept,
        *(
            ["--system-prompt", research.PROTOCOL]
            if spec.lounge
            else []
            if tools
            else ["--append-system-prompt", _NO_TOOLS]
        ),
        "--max-turns",
        str(1 if spec.lounge else spec.max_turns if tools else 2),
        "--tools",
        tools,
        *(["--allowedTools", allowed] if tools else []),
        "--permission-mode",
        "dontAsk",
        "--strict-mcp-config",
        "--mcp-config",
        json.dumps({"mcpServers": servers}, separators=(",", ":")),
        "--setting-sources",
        "",
        "--settings",
        json.dumps(settings, separators=(",", ":")),
        "--disable-slash-commands",
    ]


def _run_claude(
    spec: AgentSpec, log: EventLog, runner: ProcessRunner, _: Any, __: threading.Event
) -> _Outcome:
    state: dict[str, Any] = {"streamed": False, "final": None, "failed": None, "session": None}
    state["resets"] = None  # when a usage limit ends, if Claude Code says so
    state["limited"] = False  # it refused a call for a limit and has not gone on since
    verdicts: set[str] = set()
    deltas: list[str] = []

    def finish_block() -> None:
        text = "".join(deltas)
        deltas.clear()
        if '"approved"' in text:
            verdicts.add(text.strip())

    def handle(event: dict[str, Any]) -> None:
        error = event.get("error") or _dict(event.get("event")).get("error")
        if error and not event.get("parent_tool_use_id") and _LOGIN_FAILURE.search(str(error)):
            state["sign_in"] = True
            state["failed"] = CLAUDE_SIGN_IN
        if state.get("sign_in") and event.get("type") in ("assistant", "stream_event"):
            return
        if spec.lounge:
            inner = _dict(event.get("event"))
            if (
                event.get("parent_tool_use_id")
                or event.get("permission_denials")
                or ("num_turns" in event and event.get("num_turns") != 1)
                or "tool" in str(event.get("type", ""))
                or "tool" in str(_dict(inner.get("content_block")).get("type", ""))
                or _dict(inner.get("delta")).get("type") == "input_json_delta"
            ):
                state["failed"] = "Unexpected tool use or multiple turns"
            if event.get("type") == "system" and event.get("subtype") == "init":
                if (
                    state.get("isolated")
                    or event.get("tools") != []
                    or event.get("mcp_servers")
                    or event.get("apiKeySource") not in (None, "none")
                ):
                    state["failed"] = "Unexpected tool or authentication configuration"
                state["isolated"] = True
            if event.get("type") == "assistant":
                blocks = _dict(event.get("message")).get("content") or []
                if any("tool" in str(_dict(item).get("type", "")) for item in blocks):
                    state["failed"] = "Unexpected tool use"
            # Never journal or stream partial notepad text, tool inputs or unvalidated output.
            if event.get("type") in ("stream_event", "assistant"):
                if event.get("error") or _dict(event.get("event")).get("type") == "error":
                    state["failed"] = str(event.get("error") or "stream error")
                return
        if event.get("parent_tool_use_id"):
            return
        kind = event.get("type")
        if kind == "rate_limit_event":
            limit = _dict(event.get("rate_limit_info"))
            # With extra usage that he has switched on, the same call goes through all the same.
            if limit.get("status") == "rejected" and not limit.get("isUsingOverage"):
                state["resets"] = allowance.epoch(limit.get("resetsAt"))
                state["limited"] = True
            return
        if kind == "system" and event.get("subtype") == "init" and (spec.remember or spec.session):
            state["session"] = event.get("session_id") or None
        if kind == "stream_event":
            inner = _dict(event.get("event"))
            if inner.get("type") == "error":
                state["failed"] = str(inner.get("error") or "stream error")
            delta = _dict(inner.get("delta"))
            block = _dict(inner.get("content_block"))
            if spec.verdict and inner.get("type") in ("content_block_stop", "message_stop"):
                finish_block()
            if inner.get("type") == "content_block_start" and block.get("type") == "thinking":
                # Thinking text is not shown, but a long silence should not look like a hang.
                log.emit(spec.agent_id, "tool", name="thinking", detail="")
            elif inner.get("type") == "content_block_delta" and delta.get("type") == "text_delta":
                text = delta.get("text")
                if isinstance(text, str) and text:
                    state["streamed"] = True
                    if spec.verdict:
                        deltas.append(text)
                    log.emit(spec.agent_id, "text", text=text)
        elif kind == "assistant":
            finish_block()
            if event.get("error"):
                state["failed"] = str(event["error"])
                state["limited"] = state["limited"] or state["failed"] == "rate_limit"
            elif state["limited"]:  # it goes on, so that limit has passed
                state["limited"] = False
                state["failed"] = None if state["failed"] == "rate_limit" else state["failed"]
            content = _dict(event.get("message")).get("content")
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use":
                    log.emit(
                        spec.agent_id,
                        "tool",
                        name=str(block.get("name") or "tool"),
                        detail=_tool_detail(block.get("input")),
                    )
                elif block.get("type") == "text":
                    text = block.get("text")
                    if spec.verdict and isinstance(text, str) and '"approved"' in text:
                        verdicts.add(text.strip())
                    if not state["streamed"] and isinstance(text, str) and text:
                        log.emit(spec.agent_id, "text", text=text)
            state["streamed"] = False
        elif kind == "error":
            state["failed"] = str(event.get("error") or "error")
        elif kind == "result":
            if state.get("completed"):
                state["failed"] = "multiple results"
            state["completed"] = True
            if isinstance(event.get("result"), str):
                state["final"] = event["result"]
            if (
                event.get("is_error", False) is not False
                or event.get("subtype") not in (None, "success")
                or event.get("error")
                or event.get("errors")
            ):
                diagnostics = " ".join(
                    str(event.get(k) or "") for k in ("subtype", "error", "result", "errors")
                )
                if _LOGIN_FAILURE.search(diagnostics):
                    state["sign_in"] = True
                state["failed"] = _own_words(event, spec.lounge is not None)
                other = str(event.get("subtype") or "").startswith("error_max_")
                if quota_refusal(diagnostics) or (state["limited"] and not other):
                    state["failed"] = "usage limit reached"
                    state["resets"] = state["resets"] or allowance.resets(diagnostics, time.time())

    session = str(uuid.uuid4()) if spec.remember and not spec.session else None
    feed = _LineFeed(handle)
    argv = claude_argv(spec, session)
    result = runner.run(
        [*spec.lounge.prefix, *argv[1:]] if spec.lounge else argv,
        cwd=spec.lounge.cwd if spec.lounge else spec.cwd or Path.cwd(),
        timeout_seconds=spec.timeout_seconds,
        max_output_bytes=MAX_CLI_OUTPUT_BYTES,
        stdin_text=spec.task if spec.lounge else _prompt(spec),
        env=spec.lounge.env if spec.lounge else sanitized_environment(CLI_ENV),
        on_output=feed,
    )
    feed.finish()
    finish_block()
    parsed = parse_claude_stream(result.stdout)
    summary = parsed["summary"]
    cost = summary.get("cli_reported_cost")
    outcome = _Outcome(
        text=state["final"] or ("" if spec.verdict else summary.get("final_text") or ""),
        calls=parsed["calls"],
        cli_cost=cost if isinstance(cost, str) else None,
        session=state["session"] or spec.session or session,
    )
    outcome.error = _process_failure(result, "Claude Code")
    if state["limited"] and not state.get("completed") and outcome.error:
        state["failed"] = "usage limit reached"
    if spec.lounge and (not state.get("isolated") or not state["final"] or len(outcome.calls) != 1):
        outcome.error = "Claude Code did not confirm the Research turn."
    if verdicts and verdicts != {outcome.text.strip()}:
        outcome.error = "Claude Code returned contradictory reviewer answers"
    if state["failed"] and (
        outcome.error is None
        or quota_refusal(state["failed"])
        or allowance.unreachable(state["failed"])
    ):
        outcome.error = f"Claude Code reported {state['failed']}"
        if state["resets"] and quota_refusal(state["failed"]):
            outcome.error += f", resets {allowance.iso(state['resets'])}"
    if outcome.error is None and not parsed["terminal_event"]:
        outcome.error = "Claude Code ended without a result event"
    if outcome.error is None and (
        feed.malformed or summary["is_error"] or summary["subtype"] not in (None, "success")
    ):
        outcome.error = "Claude Code returned an invalid or failed result"
    if outcome.error and (
        state.get("sign_in") or _LOGIN_FAILURE.search(f"{state['failed']} {result.stderr}")
    ):
        outcome.text, outcome.error = "", CLAUDE_SIGN_IN
    return outcome


def _tool_detail(inputs: Any) -> str:
    if not isinstance(inputs, dict):
        return ""
    for key in ("file_path", "path", "pattern", "command", "query", "description"):
        value = inputs.get(key)
        if isinstance(value, str) and value:
            return value[:300]
    return ""


# --------------------------------------------------------------------------- Codex CLI


def codex_argv(spec: AgentSpec) -> list[str]:
    sandbox = "workspace-write" if spec.access == "write" else "read-only"
    server = context_server(spec)
    shared: list[str] = []
    if server:  # Codex takes an MCP server as settings, written as TOML
        env = ", ".join(f"{key} = {json.dumps(value)}" for key, value in server["env"].items())
        shared = [
            "-c",
            f"mcp_servers.{CONTEXT_SERVER}.command={json.dumps(server['command'])}",
            "-c",
            f"mcp_servers.{CONTEXT_SERVER}.args={json.dumps(server['args'])}",
            "-c",
            f"mcp_servers.{CONTEXT_SERVER}.env={{{env}}}",
            # Under approval_policy "never" a tool call is refused unless it is pre-approved.
            "-c",
            f'mcp_servers.{CONTEXT_SERVER}.default_tools_approval_mode="approve"',
        ]
    if spec.session:
        # Carrying a conversation on: `resume` takes its place from the session, so the
        # directory is the process's own and the sandbox is given as a setting.
        start = ["exec", "resume", spec.session, "-c", f'sandbox_mode="{sandbox}"']
    else:
        start = ["exec", "--cd", str(spec.cwd or Path.cwd()), "--sandbox", sandbox]
    return [
        spec.executable or "codex",
        *start,
        # Swarm agents start in an empty scratch directory, which is not a Git repository.
        "--skip-git-repo-check",
        "-c",
        "sandbox_workspace_write.network_access=false",
        "-c",
        'approval_policy="never"',
        "--ignore-user-config",
        *shared,
        # A session is written down only when it is to be carried on.
        *([] if spec.remember or spec.session else ["--ephemeral"]),
        "--json",
        *(["-c", f'model_reasoning_effort="{spec.effort}"'] if spec.effort else []),
        *(["--model", spec.model] if spec.model != DEFAULT_MODEL else []),
        "-",
    ]


def _run_codex(
    spec: AgentSpec, log: EventLog, runner: ProcessRunner, _: Any, __: threading.Event
) -> _Outcome:
    state: dict[str, Any] = {"final": None, "failed": None, "session": None}
    reported: set[str] = set()

    def handle(event: dict[str, Any]) -> None:
        kind = event.get("type")
        state["away"] = codex_reconnects(event)  # until it says something else
        if state.get("completed"):
            state["failed"] = "unexpected event after turn completion"
        if codex_reconnects(event) and not state.get("completed"):
            state["dropped"] = codex_error(event)
            return
        if kind == "turn.completed":
            state["completed"] = True
            if (
                event.get("error")
                or event.get("errors")
                or event.get("is_error", False) is not False
            ):
                state["failed"] = "error in completed turn"
        if kind == "thread.started" and (spec.remember or spec.session):
            state["session"] = event.get("thread_id") or None
        # A tool's payload can name any model. Only trust consistent CLI metadata.
        if kind in ("thread.started", "turn.started", "turn.completed"):
            metadata = _dict(event.get("session" if kind == "thread.started" else "turn"))
            for value in (event.get("model"), metadata.get("model")):
                if isinstance(value, str) and value and value != DEFAULT_MODEL:
                    reported.add(value)
        item = _dict(event.get("item"))
        item_type = item.get("type")
        if kind == "item.completed" and item_type == "agent_message":
            text = item.get("text")
            if not isinstance(text, str) or not text.strip():
                state["failed"] = "invalid completed message"
            elif spec.verdict and item.get("phase") == "commentary":
                if '"approved"' in text:
                    state["failed"] = "verdict in a progress message"
            elif spec.verdict and item.get("phase") not in (None, "final_answer"):
                state["failed"] = "unknown reviewer message phase"
            elif spec.verdict and state["final"] is not None:
                state["failed"] = "multiple reviewer answers"
            else:
                state["final"] = text
                log.emit(spec.agent_id, "text", text=text + "\n")
        elif kind == "item.started" and item_type == "command_execution":
            log.emit(
                spec.agent_id, "tool", name="shell", detail=str(item.get("command") or "")[:300]
            )
        elif kind == "item.completed" and item_type == "file_change":
            paths = [
                str(change.get("path", ""))
                for change in item.get("changes") or []
                if isinstance(change, dict)
            ]
            log.emit(spec.agent_id, "tool", name="edit", detail=", ".join(paths)[:300])
        elif kind in {"turn.failed", "error"} or (
            kind == "item.completed" and item_type == "error"
        ):
            state["failed"] = codex_error(event)

    feed = _LineFeed(handle)
    result = runner.run(
        codex_argv(spec),
        cwd=spec.cwd or Path.cwd(),
        timeout_seconds=spec.timeout_seconds,
        max_output_bytes=MAX_CLI_OUTPUT_BYTES,
        stdin_text=_prompt(spec),
        env=sanitized_environment(CLI_ENV),
        on_output=feed,
    )
    feed.finish()
    parsed = parse_codex_stream(result.stdout, spec.model)
    if len(reported) == 1:
        model = reported.pop()
        for call in parsed["calls"]:
            call["model"], call["model_source"] = model, "reported"
    outcome = _Outcome(
        text=state["final"] or ("" if spec.verdict else parsed["summary"].get("final_text") or ""),
        calls=parsed["calls"],
        session=state["session"] or spec.session,
    )
    outcome.error = _process_failure(result, "Codex")
    lost = state.get("dropped") if outcome.error or not state.get("completed") else None
    if result.timed_out and not state.get("away"):
        lost = None  # it had come back, and then its step time ran out
    if said := state["failed"] or lost:  # Codex's own message says more than its exit code
        outcome.error = f"Codex reported: {said}"
    if outcome.error is None and not outcome.text:
        outcome.error = "Codex ended without an answer"
    if outcome.error is None and (
        feed.malformed or not parsed["terminal_event"] or parsed["summary"]["is_error"]
    ):
        outcome.error = "Codex ended without a valid completed turn"
    return outcome


# --------------------------------------------------------------------------- Anthropic API


def _run_anthropic(
    spec: AgentSpec, log: EventLog, _: ProcessRunner, client: Any, stop: threading.Event
) -> _Outcome:
    if client is None:
        try:
            from anthropic import Anthropic
        except ImportError as exc:
            raise AgentError("install the API extra: pip install -e '.[api]'") from exc
        client = Anthropic(max_retries=0)
    payload: dict[str, Any] = {
        "model": spec.model,
        "max_tokens": spec.max_output_tokens,
        "messages": [{"role": "user", "content": spec.task}],
        "timeout": spec.timeout_seconds,
    }
    if spec.system.strip():
        payload["system"] = spec.system
    parts: list[str] = []
    with client.messages.stream(**payload) as stream:
        for chunk in stream.text_stream:
            if stop.is_set():
                return _Outcome(text="".join(parts))
            parts.append(chunk)
            log.emit(spec.agent_id, "text", text=chunk)
        final = stream.get_final_message()
    usage = getattr(final, "usage", None)
    outcome = _Outcome(
        text="".join(parts),
        calls=[
            {
                "call": 1,
                "provider": "anthropic_api",
                "model": getattr(final, "model", None) or spec.model,
                "model_source": "reported" if getattr(final, "model", None) else "declared",
                "input": _count(usage, "input_tokens"),
                "cache_read": _count(usage, "cache_read_input_tokens"),
                "cache_write": _count(usage, "cache_creation_input_tokens"),
                "output": _count(usage, "output_tokens"),
                "reasoning": None,
                "not_applicable": ["reasoning"],  # thinking is billed as output tokens
                "input_includes_cache_read": False,
                "single_request": True,
                "wall_time_s": None,
            }
        ],
    )
    reason = getattr(final, "stop_reason", None)
    if reason == "max_tokens":
        outcome.error = f"answer cut off at max_output_tokens={spec.max_output_tokens}"
    elif reason not in {"end_turn", "stop_sequence"}:
        outcome.error = f"Anthropic stop reason was {reason!r}"
    elif spec.verdict:
        texts = [
            getattr(block, "text", None)
            for block in getattr(final, "content", []) or []
            if getattr(block, "type", None) == "text"
        ]
        if getattr(final, "error", None) or texts != [outcome.text]:
            outcome.error = "Anthropic did not confirm the streamed reviewer answer"
    return outcome


# --------------------------------------------------------------------------- OpenAI API


def _run_openai(
    spec: AgentSpec, log: EventLog, _: ProcessRunner, client: Any, stop: threading.Event
) -> _Outcome:
    if client is None:
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise AgentError("install the API extra: pip install -e '.[api]'") from exc
        client = OpenAI(max_retries=0)
    payload: dict[str, Any] = {
        "model": spec.model,
        "input": spec.task,
        "max_output_tokens": spec.max_output_tokens,
        "store": False,
        "timeout": spec.timeout_seconds,
    }
    if spec.system.strip():
        payload["instructions"] = spec.system
    if spec.effort:
        payload["reasoning"] = {"effort": spec.effort}
    parts: list[str] = []
    failed = False
    with client.responses.stream(**payload) as stream:
        for event in stream:
            if stop.is_set():
                return _Outcome(text="".join(parts))
            kind = getattr(event, "type", None)
            if kind in {
                "error",
                "response.failed",
                "response.incomplete",
                "response.refusal.delta",
                "response.refusal.done",
            }:
                failed = True
            if kind == "response.output_text.delta":
                chunk = getattr(event, "delta", "")
                if isinstance(chunk, str) and chunk:
                    parts.append(chunk)
                    log.emit(spec.agent_id, "text", text=chunk)
        final = stream.get_final_response()
    usage = getattr(final, "usage", None)
    outcome = _Outcome(
        text="".join(parts),
        calls=[
            {
                "call": 1,
                "provider": "openai_api",
                "model": getattr(final, "model", None) or spec.model,
                "model_source": "reported" if getattr(final, "model", None) else "declared",
                "input": _count(usage, "input_tokens"),
                "cache_read": _count(getattr(usage, "input_tokens_details", None), "cached_tokens"),
                "cache_write": _count(
                    getattr(usage, "input_tokens_details", None), "cache_write_tokens"
                ),
                "output": _count(usage, "output_tokens"),
                "reasoning": _count(
                    getattr(usage, "output_tokens_details", None), "reasoning_tokens"
                ),
                "not_applicable": [],
                "input_includes_cache_read": True,  # input_tokens counts cached tokens too
                "single_request": True,
                "wall_time_s": None,
            }
        ],
    )
    status = getattr(final, "status", None)
    if status != "completed":
        outcome.error = f"OpenAI response status was {status!r}"
    elif spec.verdict and (
        failed
        or getattr(final, "error", None)
        or getattr(final, "incomplete_details", None)
        or getattr(final, "output_text", None) != outcome.text
    ):
        outcome.error = "OpenAI did not confirm the streamed reviewer answer"
    return outcome


def _count(source: Any, name: str) -> int | None:
    value = getattr(source, name, None)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


# --------------------------------------------------------------------------- scripted


def _run_scripted(
    spec: AgentSpec, log: EventLog, _: ProcessRunner, __: Any, stop: threading.Event
) -> _Outcome:
    chunks = spec.script or (f"[scripted answer to: {spec.task.strip()[:80]}]",)
    sent: list[str] = []
    for chunk in chunks:
        if spec.script_delay_seconds:
            stop.wait(spec.script_delay_seconds)
        if stop.is_set():
            break
        sent.append(chunk)
        log.emit(spec.agent_id, "text", text=chunk)
    return _Outcome(text="".join(sent))


_Handler = Callable[[AgentSpec, EventLog, ProcessRunner, Any, threading.Event], _Outcome]
_HANDLERS: dict[str, _Handler] = {
    "claude": _run_claude,
    "codex": _run_codex,
    "anthropic": _run_anthropic,
    "openai": _run_openai,
    "scripted": _run_scripted,
}
