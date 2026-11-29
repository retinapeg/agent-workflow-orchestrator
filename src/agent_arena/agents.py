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
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from .errors import ArenaError
from .events import EventLog
from .pricing import PriceTable, price_calls
from .process import ProcessRunner, sanitized_environment
from .streams import parse_claude_stream, parse_codex_stream

PROVIDERS = ("claude", "codex", "anthropic", "openai", "scripted")
Access = Literal["none", "read", "write"]

# What the CLI child processes may inherit. USER and LOGNAME let macOS credential-store lookups
# resolve the signed-in user; CODEX_HOME locates the Codex sign-in.
CLI_ENV = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TMPDIR", "CODEX_HOME")
MAX_CLI_OUTPUT_BYTES = 50_000_000

_READ_TOOLS = "Read,Glob,Grep"
_WRITE_TOOLS = "Read,Glob,Grep,Edit,Write"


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
    executable: str | None = None
    script: tuple[str, ...] = ()  # scripted provider: the chunks to replay
    script_delay_seconds: float = 0.0

    def __post_init__(self) -> None:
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


@dataclass
class _Outcome:
    text: str = ""
    error: str | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)
    cli_cost: str | None = None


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
        system=spec.system,
        task=spec.task,
    )
    stop = cancel or threading.Event()
    if stop.is_set():
        outcome = _Outcome(error=STOPPED)
    else:
        try:
            handler = _HANDLERS[spec.provider]
            outcome = handler(spec, log, runner or ProcessRunner(), client, stop)
        except Exception as exc:  # noqa: BLE001 - one agent's failure must not take down a swarm
            outcome = _Outcome(error=f"{type(exc).__name__}: {exc}")
        if stop.is_set():
            outcome.error = STOPPED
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

    def __call__(self, channel: str, chunk: bytes) -> None:
        if channel != "stdout":
            return
        self._buffer += self._decoder.decode(chunk)
        *lines, self._buffer = self._buffer.split("\n")
        for line in lines:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict):
                self._handle(event)


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _named_model(event: dict[str, Any], depth: int = 0) -> str | None:
    """A model name stated anywhere near the top of a stream event."""
    value = event.get("model")
    if isinstance(value, str) and value and value != DEFAULT_MODEL:
        return value
    if depth < 2:
        for child in event.values():
            if isinstance(child, dict):
                found = _named_model(child, depth + 1)
                if found:
                    return found
    return None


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


def claude_argv(spec: AgentSpec) -> list[str]:
    tools = {"none": "", "read": _READ_TOOLS, "write": _WRITE_TOOLS}[spec.access]
    return [
        spec.executable or "claude",
        "-p",
        *(["--model", spec.model] if spec.model != DEFAULT_MODEL else []),
        *(["--effort", spec.effort] if spec.effort else []),
        "--output-format",
        "stream-json",
        "--verbose",
        # Without this the stream carries no text deltas and no final per-call token counts.
        "--include-partial-messages",
        "--no-session-persistence",
        "--max-turns",
        str(spec.max_turns if tools else 2),
        "--tools",
        tools,
        *(["--allowedTools", tools] if tools else []),
        "--permission-mode",
        "dontAsk",
        "--strict-mcp-config",
        "--mcp-config",
        '{"mcpServers":{}}',
        "--setting-sources",
        "",
        "--settings",
        '{"disableAllHooks":true}',
        "--disable-slash-commands",
    ]


def _run_claude(
    spec: AgentSpec, log: EventLog, runner: ProcessRunner, _: Any, __: threading.Event
) -> _Outcome:
    state: dict[str, Any] = {"streamed": False, "final": None, "failed": None}

    def handle(event: dict[str, Any]) -> None:
        if event.get("parent_tool_use_id"):
            return
        kind = event.get("type")
        if kind == "stream_event":
            inner = _dict(event.get("event"))
            delta = _dict(inner.get("delta"))
            block = _dict(inner.get("content_block"))
            if inner.get("type") == "content_block_start" and block.get("type") == "thinking":
                # Thinking text is not shown, but a long silence should not look like a hang.
                log.emit(spec.agent_id, "tool", name="thinking", detail="")
            elif inner.get("type") == "content_block_delta" and delta.get("type") == "text_delta":
                text = delta.get("text")
                if isinstance(text, str) and text:
                    state["streamed"] = True
                    log.emit(spec.agent_id, "text", text=text)
        elif kind == "assistant":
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
                elif block.get("type") == "text" and not state["streamed"]:
                    # The deltas for this message never arrived; show the whole block instead.
                    text = block.get("text")
                    if isinstance(text, str) and text:
                        log.emit(spec.agent_id, "text", text=text)
            state["streamed"] = False
        elif kind == "result":
            if isinstance(event.get("result"), str):
                state["final"] = event["result"]
            if event.get("is_error"):
                state["failed"] = str(event.get("subtype") or "error")

    result = runner.run(
        claude_argv(spec),
        cwd=spec.cwd or Path.cwd(),
        timeout_seconds=spec.timeout_seconds,
        max_output_bytes=MAX_CLI_OUTPUT_BYTES,
        stdin_text=_prompt(spec),
        env=sanitized_environment(CLI_ENV),
        on_output=_LineFeed(handle),
    )
    parsed = parse_claude_stream(result.stdout)
    summary = parsed["summary"]
    cost = summary.get("cli_reported_cost")
    outcome = _Outcome(
        text=state["final"] or summary.get("final_text") or "",
        calls=parsed["calls"],
        cli_cost=cost if isinstance(cost, str) else None,
    )
    outcome.error = _process_failure(result, "Claude Code")
    if outcome.error is None and state["failed"]:
        outcome.error = f"Claude Code reported {state['failed']}"
    if outcome.error is None and not parsed["terminal_event"]:
        outcome.error = "Claude Code ended without a result event"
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
    return [
        spec.executable or "codex",
        "exec",
        # Swarm agents start in an empty scratch directory, which is not a Git repository.
        "--skip-git-repo-check",
        "--cd",
        str(spec.cwd or Path.cwd()),
        "--sandbox",
        "workspace-write" if spec.access == "write" else "read-only",
        "-c",
        "sandbox_workspace_write.network_access=false",
        "-c",
        'approval_policy="never"',
        "--ignore-user-config",
        "--ephemeral",
        "--json",
        *(["-c", f'model_reasoning_effort="{spec.effort}"'] if spec.effort else []),
        *(["--model", spec.model] if spec.model != DEFAULT_MODEL else []),
        "-",
    ]


def _run_codex(
    spec: AgentSpec, log: EventLog, runner: ProcessRunner, _: Any, __: threading.Event
) -> _Outcome:
    state: dict[str, Any] = {"final": None, "failed": None, "model": None}

    def handle(event: dict[str, Any]) -> None:
        kind = event.get("type")
        if state["model"] is None:  # use the model's real name if Codex ever states it
            state["model"] = _named_model(event)
        item = _dict(event.get("item"))
        item_type = item.get("type")
        if kind == "item.completed" and item_type == "agent_message":
            text = item.get("text")
            if isinstance(text, str) and text:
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
            message: Any = event.get("error") or event.get("message") or item.get("message")
            if isinstance(message, dict):
                message = message.get("message") or json.dumps(message)
            state["failed"] = str(message or kind)

    result = runner.run(
        codex_argv(spec),
        cwd=spec.cwd or Path.cwd(),
        timeout_seconds=spec.timeout_seconds,
        max_output_bytes=MAX_CLI_OUTPUT_BYTES,
        stdin_text=_prompt(spec),
        env=sanitized_environment(CLI_ENV),
        on_output=_LineFeed(handle),
    )
    parsed = parse_codex_stream(result.stdout, spec.model)
    if state["model"]:
        for call in parsed["calls"]:
            call["model"], call["model_source"] = state["model"], "reported"
    outcome = _Outcome(
        text=state["final"] or parsed["summary"].get("final_text") or "",
        calls=parsed["calls"],
    )
    if state["failed"]:  # Codex's own message says more than its exit code
        outcome.error = f"Codex reported: {state['failed']}"
    else:
        outcome.error = _process_failure(result, "Codex")
    if outcome.error is None and not outcome.text:
        outcome.error = "Codex ended without an answer"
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
    with client.responses.stream(**payload) as stream:
        for event in stream:
            if stop.is_set():
                return _Outcome(text="".join(parts))
            if getattr(event, "type", None) == "response.output_text.delta":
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
