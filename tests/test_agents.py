from __future__ import annotations

import json
import stat
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_arena.agents import (
    UNRUN_TOOL_CALL,
    AgentError,
    AgentSpec,
    claude_argv,
    codex_argv,
    run_agent,
    run_agents,
)
from agent_arena.events import EventLog, read_events
from agent_arena.pricing import load_price_table

# --------------------------------------------------------------------------- fake CLIs

FAKE_CLI = """#!{python}
import json, sys, time
prompt = sys.stdin.read()
for event in json.loads({events!r}):
    if event == "SLEEP":
        time.sleep(30)
        continue
    if event == "ECHO_PROMPT":
        event = {{"type": "item.completed", "item": {{"type": "agent_message", "text": prompt}}}}
    print(json.dumps(event), flush=True)
sys.exit({code})
"""


def fake_cli(tmp_path: Path, name: str, events: list[Any], code: int = 0) -> str:
    path = tmp_path / name
    path.write_text(FAKE_CLI.format(python=sys.executable, events=json.dumps(events), code=code))
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def _delta(text: str) -> dict[str, Any]:
    return {
        "type": "stream_event",
        "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": text}},
    }


USAGE = {"input_tokens": 10, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
CLAUDE_EVENTS: list[Any] = [
    {"type": "system", "subtype": "init", "model": "claude-test-1"},
    {
        "type": "stream_event",
        "event": {
            "type": "message_start",
            "message": {
                "model": "claude-test-1",
                "id": "m1",
                "usage": {**USAGE, "output_tokens": 1},
            },
        },
    },
    _delta("Four"),
    _delta(".\nBecause 2+2"),
    {
        "type": "assistant",
        "message": {
            "model": "claude-test-1",
            "id": "m1",
            "content": [{"type": "text", "text": "Four.\nBecause 2+2"}],
            "usage": {**USAGE, "output_tokens": 1},
        },
    },
    {
        "type": "stream_event",
        "event": {"type": "message_delta", "usage": {**USAGE, "output_tokens": 9}},
    },
    {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "num_turns": 1,
        "total_cost_usd": 0.0042,
        "usage": {**USAGE, "output_tokens": 9},
        "result": "Four.\nBecause 2+2",
    },
]

CODEX_EVENTS: list[Any] = [
    {"type": "thread.started"},
    {"type": "item.started", "item": {"type": "command_execution", "command": "ls"}},
    {"type": "item.completed", "item": {"type": "agent_message", "text": "Four."}},
    {
        "type": "turn.completed",
        "usage": {
            "input_tokens": 100,
            "cached_input_tokens": 20,
            "cache_write_input_tokens": 0,
            "output_tokens": 7,
        },
    },
]


@pytest.fixture
def log(tmp_path: Path) -> EventLog:
    return EventLog(tmp_path / "run" / "events.jsonl")


def events_of(log: EventLog, agent: str | None = None) -> list[dict[str, Any]]:
    return [e for e in read_events(log.path) if agent is None or e["agent"] == agent]


# --------------------------------------------------------------------------- Claude Code CLI


def test_claude_streams_text_and_reports_usage_and_cli_cost(tmp_path: Path, log: EventLog) -> None:
    spec = AgentSpec(
        "c1",
        "claude",
        "claude-test-1",
        "What is 2+2?",
        executable=fake_cli(tmp_path, "claude", CLAUDE_EVENTS),
    )
    result = run_agent(spec, log)
    assert result.ok and result.error is None
    assert result.text == "Four.\nBecause 2+2"
    assert (result.cost_usd, result.cost_source) == ("0.0042", "cli")
    assert result.calls[0]["output"] == 9  # the final count, not the message_start snapshot
    seen = events_of(log, "c1")
    assert [e["kind"] for e in seen] == ["agent_started", "text", "text", "agent_finished"]
    assert "".join(e["text"] for e in seen if e["kind"] == "text") == result.text
    assert seen[0]["task"] == "What is 2+2?" and seen[0]["provider"] == "claude"


def test_claude_shows_whole_block_when_no_deltas_arrive(tmp_path: Path, log: EventLog) -> None:
    events = [e for e in CLAUDE_EVENTS if "content_block_delta" not in json.dumps(e)]
    spec = AgentSpec("c1", "claude", "m", "q", executable=fake_cli(tmp_path, "claude", events))
    assert run_agent(spec, log).ok
    assert [e["text"] for e in events_of(log) if e["kind"] == "text"] == ["Four.\nBecause 2+2"]


def test_claude_failure_keeps_partial_text_and_names_the_reason(
    tmp_path: Path, log: EventLog
) -> None:
    events = [*CLAUDE_EVENTS[:4]]  # dies mid-answer, no result event
    spec = AgentSpec(
        "c1", "claude", "m", "q", executable=fake_cli(tmp_path, "claude", events, code=7)
    )
    result = run_agent(spec, log)
    assert not result.ok and "exited with code 7" in (result.error or "")
    kinds = [e["kind"] for e in events_of(log)]
    assert kinds == ["agent_started", "text", "text", "error", "agent_finished"]


def test_claude_error_result_is_a_failure(tmp_path: Path, log: EventLog) -> None:
    events = [
        *CLAUDE_EVENTS[:-1],
        {**CLAUDE_EVENTS[-1], "is_error": True, "subtype": "error_max_turns"},
    ]
    spec = AgentSpec("c1", "claude", "m", "q", executable=fake_cli(tmp_path, "claude", events))
    result = run_agent(spec, log)
    assert not result.ok and result.error == "Claude Code reported error_max_turns"


def test_expired_login_is_identified_only_for_a_failed_cli(tmp_path: Path, log: EventLog) -> None:
    message = "Failed to authenticate: this login reached its time limit and cannot be renewed."
    for error in (True, False):
        events = [{**CLAUDE_EVENTS[-1], "result": message, "is_error": error}]
        spec = AgentSpec("c1", "claude", "m", "q", executable=fake_cli(tmp_path, "claude", events))
        result = run_agent(spec, log)
        assert result.ok is not error
        assert ("claude auth login" in (result.error or "")) is error


@pytest.mark.parametrize(
    "event",
    [
        {"error": "authentication_failed"},
        {"errors": ["Failed to authenticate: this login expired. sensitive"]},
        {"is_error": True, "result": "Failed to authenticate: this login expired. sensitive"},
        None,
    ],
)
def test_claude_sign_in_failure_is_safe_across_cli_formats(
    tmp_path: Path, log: EventLog, event: dict[str, Any] | None
) -> None:
    terminal = {"type": "result", "subtype": "error", **(event or {})}
    cli = fake_cli(tmp_path, "claude", [terminal], code=1)
    if not event:
        Path(cli).write_text(
            f"#!{sys.executable}\nimport sys\n"
            "sys.exit('Not logged in · Please run /login sensitive')"
        )
    result = run_agent(AgentSpec("c1", "claude", "m", "q", executable=cli), log)
    assert not result.ok and "claude auth login" in (result.error or "")
    assert "sensitive" not in str(events_of(log, "c1"))


@pytest.mark.parametrize(
    "error",
    [
        {"type": "assistant", "error": "authentication_failed"},
        {"type": "error", "error": {"type": "authentication_failed"}},
        {"type": "stream_event", "event": {"type": "error", "error": "authentication_failed"}},
    ],
)
def test_generic_result_cannot_hide_auth_failure(
    tmp_path: Path, log: EventLog, error: dict[str, Any]
) -> None:
    cli = fake_cli(tmp_path, "claude", [error, {"type": "result", "is_error": True}])
    result = run_agent(AgentSpec("c1", "claude", "m", "q", executable=cli), log)
    assert "claude auth login" in (result.error or "")


def test_timeout_is_a_failure_not_an_exception(tmp_path: Path, log: EventLog) -> None:
    spec = AgentSpec(
        "c1",
        "claude",
        "m",
        "q",
        executable=fake_cli(tmp_path, "claude", [CLAUDE_EVENTS[2], "SLEEP"]),
        timeout_seconds=1,
    )
    result = run_agent(spec, log)
    assert not result.ok and "timed out" in (result.error or "")


def test_claude_argv_follows_access(tmp_path: Path) -> None:
    none = claude_argv(AgentSpec("a", "claude", "m", "q"))
    assert none[none.index("--tools") + 1] == "" and "--allowedTools" not in none
    assert none[none.index("--max-turns") + 1] == "2"
    assert "--include-partial-messages" in none and "stream-json" in none
    # With no tools the model is told so, or it writes tool calls out as if they would run.
    assert "You have no tools" in none[none.index("--append-system-prompt") + 1]
    assert "--no-session-persistence" in none
    write = claude_argv(AgentSpec("a", "claude", "m", "q", access="write", cwd=tmp_path))
    # An agent that changes code can run it, inside a sandbox that it cannot leave.
    assert write[write.index("--tools") + 1] == "Read,Glob,Grep,Edit,Write,Bash"
    assert write[write.index("--max-turns") + 1] == "40" and "--append-system-prompt" not in write
    settings = json.loads(write[write.index("--settings") + 1])
    assert settings["sandbox"] == {
        "enabled": True,
        "autoAllowBashIfSandboxed": True,
        "allowUnsandboxedCommands": False,
    }
    assert "sandbox" not in json.loads(none[none.index("--settings") + 1])
    with pytest.raises(AgentError, match="needs a cwd"):
        AgentSpec("a", "claude", "m", "q", access="read")


def test_a_session_is_kept_only_when_asked_and_carried_on_by_its_id(tmp_path: Path) -> None:
    kept = claude_argv(AgentSpec("a", "claude", "m", "q", remember=True), "new-id")
    assert kept[kept.index("--session-id") + 1] == "new-id" and "--resume" not in kept
    assert "--no-session-persistence" not in kept
    on = claude_argv(AgentSpec("a", "claude", "m", "q", session="old-id"), "ignored")
    assert on[on.index("--resume") + 1] == "old-id" and "--session-id" not in on
    fresh = codex_argv(AgentSpec("a", "codex", "m", "q", access="read", cwd=tmp_path))
    assert "--ephemeral" in fresh and fresh[1:3] == ["exec", "--cd"]
    kept = codex_argv(AgentSpec("a", "codex", "m", "q", access="read", cwd=tmp_path, remember=True))
    assert "--ephemeral" not in kept
    on = codex_argv(AgentSpec("a", "codex", "m", "q", access="write", cwd=tmp_path, session="t1"))
    assert on[1:4] == ["exec", "resume", "t1"] and "--ephemeral" not in on and "--cd" not in on
    assert on[on.index("resume") + 3] == 'sandbox_mode="workspace-write"'


def test_a_tool_call_written_out_as_text_is_a_failure_not_an_answer(
    tmp_path: Path, log: EventLog
) -> None:
    leaked = (
        'I\'ll search for it.\n\n<invoke name="Bash">\n<parameter name="command">'
        "find / -name x</parameter>\n</invoke>"
    )
    for text, ok in (
        (leaked, False),
        ("\n<invoke:Bash>\n</invoke>\n\n(Ready)", False),
        ("42", True),
    ):
        spec = AgentSpec("a", "scripted", "", "q", script=(text,))
        result = run_agent(spec, log)
        assert result.ok is ok
        if not ok:
            assert result.error == UNRUN_TOOL_CALL and result.text == text  # kept, for the record


# --------------------------------------------------------------------------- Codex CLI


def test_codex_streams_messages_tools_and_usage(tmp_path: Path, log: EventLog) -> None:
    table = tmp_path / "pricing.toml"
    table.write_text(
        'version = "t"\n[models."gpt-test"]\ninput_per_mtok = 2\ncache_read_per_mtok = 0.5\n'
        'cache_write_per_mtok = 2\noutput_per_mtok = 10\nreasoning = "included_in_output"\n'
        'source = "https://example.invalid"\nretrieved = "2026-11-29"\n'
    )
    spec = AgentSpec(
        "g1",
        "codex",
        "gpt-test",
        "What is 2+2?",
        executable=fake_cli(tmp_path, "codex", CODEX_EVENTS),
    )
    result = run_agent(spec, log, prices=load_price_table(table))
    assert result.ok and result.text == "Four."
    assert result.calls[0]["input"] == 100 and result.calls[0]["cache_read"] == 20
    assert result.cost_source == "table" and result.cost_usd is not None
    kinds = [(e["kind"], e.get("name")) for e in events_of(log, "g1")]
    assert kinds == [
        ("agent_started", None),
        ("tool", "shell"),
        ("text", None),
        ("agent_finished", None),
    ]


def test_cost_is_unknown_without_a_price_table(tmp_path: Path, log: EventLog) -> None:
    spec = AgentSpec(
        "g1", "codex", "gpt-test", "q", executable=fake_cli(tmp_path, "codex", CODEX_EVENTS)
    )
    result = run_agent(spec, log)
    assert result.ok and result.cost_usd is None and result.cost_source is None
    assert result.cost_missing == ["no pricing table"]


def test_unpriced_model_says_why(tmp_path: Path, log: EventLog) -> None:
    table = tmp_path / "pricing.toml"
    table.write_text('version = "t"\n')
    executable = fake_cli(tmp_path, "codex", CODEX_EVENTS)
    spec = AgentSpec("g1", "codex", "gpt-test", "q", executable=executable)
    result = run_agent(spec, log, prices=load_price_table(table))
    assert result.cost_usd is None
    assert result.cost_missing == ["call 1: model 'gpt-test' not in the pricing file"]
    assert events_of(log)[-1]["cost_missing"] == result.cost_missing


def test_cli_prompt_puts_system_text_before_the_task(tmp_path: Path, log: EventLog) -> None:
    spec = AgentSpec(
        "g1",
        "codex",
        "m",
        "the task",
        system="be brief",
        executable=fake_cli(tmp_path, "codex", ["ECHO_PROMPT"]),
    )
    assert run_agent(spec, log).text == "be brief\n\nthe task\n"


def test_codex_reported_failure(tmp_path: Path, log: EventLog) -> None:
    events = [{"type": "turn.failed", "error": {"message": "usage limit reached"}}]
    spec = AgentSpec("g1", "codex", "m", "q", executable=fake_cli(tmp_path, "codex", events))
    result = run_agent(spec, log)
    assert not result.ok and result.error == "Codex reported: usage limit reached"


@pytest.mark.parametrize(
    "provider,terminal",
    [
        ("codex", []),
        ("codex", [{"type": "turn.completed"}, {"type": "turn.failed"}]),
        ("codex", [{"type": "turn.completed"}, {"type": "error", "message": "failed"}]),
        ("codex", [{"type": "turn.completed", "error": {"message": "failed"}}]),
        (
            "codex",
            [
                {"type": "item.completed", "item": {"type": "agent_message", "text": None}},
                {"type": "turn.completed"},
            ],
        ),
        ("claude", [{"type": "result", "is_error": True}]),
        ("claude", [{"type": "result", "subtype": "error_max_turns"}]),
        ("claude", [{"type": "result", "errors": ["approval withheld"]}]),
    ],
)
def test_incomplete_or_failed_stream_cannot_approve(
    tmp_path: Path, log: EventLog, provider: str, terminal: list[dict[str, Any]]
) -> None:
    from agent_arena.verdicts import read_verdict

    approval = '{"approved": true, "findings": []}'
    if provider == "codex":
        message = {"type": "item.completed", "item": {"type": "agent_message", "text": approval}}
        events = [message, *terminal]
    else:
        events = [{**terminal[0], "result": approval}]
    stream = "\n".join(json.dumps(e) for e in events)  # no trailing newline
    cli = tmp_path / provider
    cli.write_text(f"#!{sys.executable}\nprint({stream!r}, end='')\n")
    cli.chmod(0o700)
    result = run_agent(AgentSpec("review", provider, "m", "q", executable=str(cli)), log)
    assert result.text == approval and not result.ok and read_verdict(result) is None


def test_duplicate_event_fields_cannot_hide_cli_failure(tmp_path: Path, log: EventLog) -> None:
    reply = json.dumps('{"approved":true,"findings":[]}')
    line = '{"type":"result","is_error":true,"is_error":false,"result":' + reply + "}"
    cli = tmp_path / "claude"
    cli.write_text(f"#!{sys.executable}\nprint({line!r})\n")
    cli.chmod(0o700)
    assert not run_agent(AgentSpec("review", "claude", "m", "q", executable=str(cli)), log).ok


@pytest.mark.parametrize(
    "failure",
    [
        {"type": "stream_event", "event": {"type": "error", "error": {"type": "api_error"}}},
        {"type": "assistant", "error": "authentication_failed"},
    ],
)
def test_an_error_before_the_claude_result_blocks_review(
    tmp_path: Path, log: EventLog, failure: dict[str, Any]
) -> None:
    result = {"type": "result", "result": '{"approved":true,"findings":[]}', "is_error": False}
    cli = fake_cli(tmp_path, "claude", [failure, result])
    spec = AgentSpec("review", "claude", "m", "q", verdict=True, executable=cli)
    assert not run_agent(spec, log).ok


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_a_later_cli_message_cannot_erase_an_explicit_rejection(
    tmp_path: Path, log: EventLog, provider: str
) -> None:
    rejected = '{"approved":false,"findings":["wrong"]}'
    approved = '{"approved":true,"findings":[]}'
    if provider == "claude":
        stream = [
            {"type": "assistant", "message": {"content": [{"type": "text", "text": rejected}]}},
            {"type": "result", "result": approved, "is_error": False},
        ]
    else:
        stream = [
            {"type": "item.completed", "item": {"type": "agent_message", "text": rejected}},
            {"type": "item.completed", "item": {"type": "agent_message", "text": approved}},
            {"type": "turn.completed"},
        ]
    cli = fake_cli(tmp_path, provider, stream)
    spec = AgentSpec("review", provider, "m", "q", verdict=True, executable=cli)
    assert not run_agent(spec, log).ok


@pytest.mark.parametrize("phase", ["commentary", "progress"])
def test_a_status_message_alone_is_not_a_codex_verdict(
    tmp_path: Path, log: EventLog, phase: str
) -> None:
    progress = {
        "type": "agent_message",
        "phase": phase,
        "text": '{"approved":true,"findings":[]}',
    }
    cli = fake_cli(
        tmp_path,
        "codex",
        [{"type": "item.completed", "item": progress}, {"type": "turn.completed"}],
    )
    assert not run_agent(
        AgentSpec("review", "codex", "m", "q", verdict=True, executable=cli), log
    ).ok


@pytest.mark.parametrize("agrees", [True, False])
def test_streamed_reviewer_fields_must_agree_with_the_final_message(
    tmp_path: Path,
    log: EventLog,
    agrees: bool,
) -> None:
    final = '{"approved":true,"findings":[]}'
    text = final if agrees else '{"approved":false,"findings":["wrong"]}'
    cli = fake_cli(
        tmp_path,
        "claude",
        [
            _delta(text[:6]),
            _delta(text[6:]),
            {"type": "result", "result": final, "is_error": False},
        ],
    )
    spec = AgentSpec("review", "claude", "m", "q", verdict=True, executable=cli)
    assert run_agent(spec, log).ok is agrees


def test_codex_argv_sandbox_follows_access(tmp_path: Path) -> None:
    read = codex_argv(AgentSpec("a", "codex", "m", "q"))
    assert read[read.index("--sandbox") + 1] == "read-only" and read[-1] == "-"
    write = codex_argv(AgentSpec("a", "codex", "m", "q", access="write", cwd=tmp_path))
    assert write[write.index("--sandbox") + 1] == "workspace-write"
    assert write[write.index("--cd") + 1] == str(tmp_path)


def test_missing_executable_is_a_failed_agent(tmp_path: Path, log: EventLog) -> None:
    spec = AgentSpec("c1", "claude", "m", "q", executable=str(tmp_path / "no-such-claude"))
    result = run_agent(spec, log)
    assert not result.ok and "FileNotFoundError" in (result.error or "")
    assert events_of(log)[-1]["kind"] == "agent_finished"


# --------------------------------------------------------------------------- API providers


class _Stream:
    def __init__(self, *, chunks: list[Any], final: Any) -> None:
        self._chunks, self._final = chunks, final
        self.text_stream = iter(chunks)

    def __enter__(self) -> _Stream:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def __iter__(self) -> Any:
        return iter(self._chunks)

    def get_final_message(self) -> Any:
        return self._final

    def get_final_response(self) -> Any:
        return self._final


class _Endpoint:
    def __init__(self, stream: _Stream) -> None:
        self._stream = stream
        self.payload: dict[str, Any] = {}

    def stream(self, **payload: Any) -> _Stream:
        self.payload = payload
        return self._stream


def test_anthropic_api_streams_and_records_usage(log: EventLog) -> None:
    final = SimpleNamespace(
        model="claude-test-1",
        stop_reason="end_turn",
        usage=SimpleNamespace(
            input_tokens=12,
            cache_read_input_tokens=3,
            cache_creation_input_tokens=0,
            output_tokens=5,
        ),
    )
    endpoint = _Endpoint(_Stream(chunks=["Fo", "ur."], final=final))
    spec = AgentSpec("a1", "anthropic", "claude-test-1", "2+2?", system="be brief")
    result = run_agent(spec, log, client=SimpleNamespace(messages=endpoint))
    assert result.ok and result.text == "Four."
    call = result.calls[0]
    assert (call["input"], call["cache_read"], call["output"]) == (12, 3, 5)
    assert call["not_applicable"] == ["reasoning"]
    assert endpoint.payload["system"] == "be brief"
    assert endpoint.payload["messages"] == [{"role": "user", "content": "2+2?"}]
    assert [e["text"] for e in events_of(log) if e["kind"] == "text"] == ["Fo", "ur."]


def test_anthropic_cut_off_answer_is_a_failure_with_its_text(log: EventLog) -> None:
    final = SimpleNamespace(model="m", stop_reason="max_tokens", usage=None)
    client = SimpleNamespace(messages=_Endpoint(_Stream(chunks=["partial"], final=final)))
    result = run_agent(
        AgentSpec("a1", "anthropic", "m", "q", max_output_tokens=4), log, client=client
    )
    assert not result.ok and result.text == "partial"
    assert result.error == "answer cut off at max_output_tokens=4"
    assert result.calls[0]["output"] is None  # not reported -> null, never zero


def test_openai_api_streams_and_records_usage(log: EventLog) -> None:
    final = SimpleNamespace(
        model="gpt-test",
        status="completed",
        usage=SimpleNamespace(
            input_tokens=40,
            output_tokens=9,
            input_tokens_details=SimpleNamespace(cached_tokens=8, cache_write_tokens=0),
            output_tokens_details=SimpleNamespace(reasoning_tokens=4),
        ),
    )
    chunks = [
        SimpleNamespace(type="response.created"),
        SimpleNamespace(type="response.output_text.delta", delta="Fo"),
        SimpleNamespace(type="response.output_text.delta", delta="ur."),
    ]
    endpoint = _Endpoint(_Stream(chunks=chunks, final=final))
    spec = AgentSpec("o1", "openai", "gpt-test", "2+2?", system="be brief", effort="low")
    result = run_agent(spec, log, client=SimpleNamespace(responses=endpoint))
    assert result.ok and result.text == "Four."
    call = result.calls[0]
    assert (call["input"], call["cache_read"], call["output"], call["reasoning"]) == (40, 8, 9, 4)
    assert call["input_includes_cache_read"] is True
    assert endpoint.payload["instructions"] == "be brief"
    assert endpoint.payload["reasoning"] == {"effort": "low"}


def test_openai_incomplete_response_is_a_failure(log: EventLog) -> None:
    final = SimpleNamespace(model="m", status="incomplete", usage=None)
    client = SimpleNamespace(responses=_Endpoint(_Stream(chunks=[], final=final)))
    result = run_agent(AgentSpec("o1", "openai", "m", "q"), log, client=client)
    assert not result.ok and result.error == "OpenAI response status was 'incomplete'"


@pytest.mark.parametrize("provider", ["anthropic", "openai"])
@pytest.mark.parametrize("case", ["complete", "missing", "contradictory", "error"])
def test_api_review_must_match_the_final_message(provider: str, case: str, log: EventLog) -> None:
    yes = '{"approved":true,"findings":[]}'
    text = '{"approved":false,"findings":["wrong"]}' if case == "contradictory" else yes
    final = SimpleNamespace(status="completed", stop_reason="end_turn")
    if case != "missing":
        final.output_text = text
        final.content = [SimpleNamespace(type="text", text=text)]
    if case == "error":
        final.error = "upstream error"
    client = SimpleNamespace(
        messages=_Endpoint(_Stream(chunks=[yes], final=final)),
        responses=_Endpoint(
            _Stream(
                chunks=[SimpleNamespace(type="response.output_text.delta", delta=yes)], final=final
            )
        ),
    )
    spec = AgentSpec("review", provider, "m", "q", verdict=True)
    reply = run_agent(spec, log, client=client)
    assert reply.text == yes
    assert reply.ok == (case == "complete")


@pytest.mark.parametrize("event", ["response.failed", "response.refusal.delta", "error"])
def test_api_review_does_not_ignore_an_explicit_failure(event: str, log: EventLog) -> None:
    yes = '{"approved":true,"findings":[]}'
    chunks = [
        SimpleNamespace(type="response.output_text.delta", delta=yes),
        SimpleNamespace(type=event),
    ]
    final = SimpleNamespace(status="completed", output_text=yes)
    client = SimpleNamespace(responses=_Endpoint(_Stream(chunks=chunks, final=final)))
    assert not run_agent(
        AgentSpec("review", "openai", "m", "q", verdict=True), log, client=client
    ).ok


def test_api_exception_is_a_failed_agent_not_a_crash(log: EventLog) -> None:
    class Boom:
        def stream(self, **_: Any) -> Any:
            raise RuntimeError("rate limited")

    result = run_agent(
        AgentSpec("a1", "anthropic", "m", "q"), log, client=SimpleNamespace(messages=Boom())
    )
    assert not result.ok and result.error == "RuntimeError: rate limited"


# --------------------------------------------------------------------------- many agents


def test_run_agents_returns_in_order_and_interleaves_in_one_log(log: EventLog) -> None:
    specs = [
        AgentSpec(f"w{i}", "scripted", "", f"q{i}", script=("a", "b"), script_delay_seconds=0.02)
        for i in range(6)
    ]
    results = run_agents(specs, log, parallel=6)
    assert [r.agent_id for r in results] == [f"w{i}" for i in range(6)]
    assert all(r.ok and r.text == "ab" for r in results)
    seen = events_of(log)
    assert [e["seq"] for e in seen] == list(range(1, len(seen) + 1))
    assert len(seen) == 6 * 4
    # with six running at once, no agent finishes before the last one has started
    first_finish = next(i for i, e in enumerate(seen) if e["kind"] == "agent_finished")
    assert sum(e["kind"] == "agent_started" for e in seen[:first_finish]) == 6


def test_parallel_caps_how_many_run_at_once(log: EventLog) -> None:
    running, peak, lock = 0, 0, threading.Lock()

    class Slow:
        def stream(self, **_: Any) -> Any:
            nonlocal running, peak
            with lock:
                running += 1
                peak = max(peak, running)
            time.sleep(0.05)
            with lock:
                running -= 1
            final = SimpleNamespace(model="m", stop_reason="end_turn", usage=None)
            return _Stream(chunks=["x"], final=final)

    specs = [AgentSpec(f"a{i}", "anthropic", "m", "q") for i in range(8)]
    client = SimpleNamespace(messages=Slow())
    results = run_agents(specs, log, parallel=2, clients={"anthropic": client})
    assert all(r.ok for r in results) and peak == 2


def test_one_failure_does_not_stop_the_others(tmp_path: Path, log: EventLog) -> None:
    specs = [
        AgentSpec("ok", "scripted", "", "q", script=("fine",)),
        AgentSpec("bad", "claude", "m", "q", executable=str(tmp_path / "missing")),
    ]
    ok, bad = run_agents(specs, log, parallel=2)
    assert ok.ok and ok.text == "fine" and not bad.ok


def test_bad_specs_are_rejected_before_anything_runs(log: EventLog) -> None:
    with pytest.raises(AgentError, match="unknown provider"):
        AgentSpec("a", "gemini", "m", "q")
    with pytest.raises(AgentError, match="model is required"):
        AgentSpec("a", "claude", "", "q")
    twins = [AgentSpec("a", "scripted", "", "q"), AgentSpec("a", "scripted", "", "q")]
    with pytest.raises(AgentError, match="unique"):
        run_agents(twins, log)
    assert events_of(log) == []


def test_claude_thinking_is_marked_so_silence_does_not_look_like_a_hang(
    tmp_path: Path, log: EventLog
) -> None:
    thinking = {
        "type": "stream_event",
        "event": {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking"}},
    }
    events = [*CLAUDE_EVENTS[:2], thinking, *CLAUDE_EVENTS[2:]]
    spec = AgentSpec("c1", "claude", "m", "q", executable=fake_cli(tmp_path, "claude", events))
    assert run_agent(spec, log).ok
    kinds = [(e["kind"], e.get("name")) for e in events_of(log, "c1")]
    assert kinds[1] == ("tool", "thinking") and kinds[2][0] == "text"


def test_default_model_leaves_the_choice_to_the_cli(tmp_path: Path) -> None:
    assert "--model" not in codex_argv(AgentSpec("a", "codex", "default", "q"))
    assert "--model" not in claude_argv(AgentSpec("a", "claude", "default", "q"))
    assert "--model" in codex_argv(AgentSpec("a", "codex", "gpt-x", "q"))


def test_codex_failure_shows_its_own_message_or_its_last_output(
    tmp_path: Path, log: EventLog
) -> None:
    said = [{"type": "error", "message": "The model `default` does not exist"}]
    spec = AgentSpec("g1", "codex", "m", "q", executable=fake_cli(tmp_path, "c1", said, code=1))
    assert run_agent(spec, log).error == "Codex reported: The model `default` does not exist"
    script = tmp_path / "c2"
    script.write_text(
        f"#!{sys.executable}\nprint('error: unexpected argument --foo')\nraise SystemExit(2)\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    plain = run_agent(AgentSpec("g2", "codex", "m", "q", executable=str(script)), log)
    assert plain.error == "Codex exited with code 2: error: unexpected argument --foo"


def test_codex_runs_outside_a_git_repository(tmp_path: Path) -> None:
    argv = codex_argv(AgentSpec("a", "codex", "m", "q"))
    assert argv[1] == "exec" and "--skip-git-repo-check" in argv


def packaged_prices() -> Any:
    from agent_arena.ask import load_prices

    return load_prices(None)


def test_packaged_table_estimates_a_codex_run_and_says_what_it_assumed(
    tmp_path: Path, log: EventLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AGENT_PRICING_FILE", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))  # no ~/.agent-arena/pricing.toml of the user's own
    usage = {"input_tokens": 100_000, "cached_input_tokens": 40_000, "output_tokens": 10_000}
    events = [
        {"type": "item.completed", "item": {"type": "agent_message", "text": "4"}},
        {"type": "turn.completed", "usage": usage},
    ]
    spec = AgentSpec("g1", "codex", "default", "q", executable=fake_cli(tmp_path, "cx", events))
    result = run_agent(spec, log, prices=packaged_prices())
    # gpt-6.2-sol: 60k fresh input at $2, 40k cached at $0.10, 10k output at $10, per million
    assert result.cost_usd is not None and float(result.cost_usd) == pytest.approx(0.224)
    assert result.cost_source == "table"
    assert result.cost_note == "model not reported; priced as gpt-6.2-sol"
    assert (
        result.calls[0]["model"] == "gpt-6.2-sol" and result.calls[0]["model_source"] == "assumed"
    )
    assert events_of(log)[-1]["cost_note"] == result.cost_note


def test_a_model_the_stream_names_or_the_user_pins_is_priced_without_assumption(
    tmp_path: Path, log: EventLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AGENT_PRICING_FILE", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    usage = {
        "input_tokens": 1_000_000,
        "cached_input_tokens": 0,
        "cache_write_input_tokens": 0,
        "output_tokens": 0,
    }
    turn = {"type": "turn.completed", "usage": usage}
    message = {"type": "item.completed", "item": {"type": "agent_message", "text": "4"}}
    named = [{"type": "thread.started", "session": {"model": "gpt-6.2-astra"}}, message, turn]
    stated = AgentSpec("g1", "codex", "default", "q", executable=fake_cli(tmp_path, "c1", named))
    first = run_agent(stated, log, prices=packaged_prices())
    assert float(first.cost_usd or 0) == pytest.approx(8.0) and first.cost_note is None
    assert first.calls[0]["model_source"] == "reported"
    incomplete = {
        "type": "turn.completed",
        "usage": {"input_tokens": 1_000_000, "cached_input_tokens": 0, "output_tokens": 0},
    }
    estimate = AgentSpec(
        "estimate",
        "codex",
        "default",
        "q",
        executable=fake_cli(tmp_path, "c4", [named[0], message, incomplete]),
    )
    estimated = run_agent(estimate, log, prices=packaged_prices())
    assert float(estimated.cost_usd or 0) == pytest.approx(8.0)
    assert "incomplete usage" in (estimated.cost_note or "")
    pinned = AgentSpec(
        "g2", "codex", "gpt-6.2-sol", "q", executable=fake_cli(tmp_path, "c2", [message, turn])
    )
    second = run_agent(pinned, log, prices=packaged_prices())
    assert float(second.cost_usd or 0) == pytest.approx(2.0) and second.cost_note is None
    unknown = AgentSpec(
        "g3", "codex", "gpt-9", "q", executable=fake_cli(tmp_path, "c3", [message, turn])
    )
    third = run_agent(unknown, log, prices=packaged_prices())
    assert third.cost_usd is None and "'gpt-9' not in the pricing file" in third.cost_missing[0]


def test_users_own_table_wins_and_an_explicit_missing_file_means_no_prices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_arena.ask import load_prices

    monkeypatch.setenv("AGENT_PRICING_FILE", str(tmp_path / "absent.toml"))
    assert load_prices(None) is None
    own = tmp_path / "mine.toml"
    own.write_text('version = "x"\n')
    monkeypatch.setenv("AGENT_PRICING_FILE", str(own))
    table = load_prices(None)
    assert table is not None and table.version == "x" and table.models == {}
