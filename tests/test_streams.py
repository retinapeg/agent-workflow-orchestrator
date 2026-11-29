from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from agent_arena.pricing import PriceTable, load_price_table, price_call, price_calls
from agent_arena.streams import (
    parse_claude_stream,
    parse_codex_stream,
    reconcile_usage,
    totals,
)


def _start(message_id: str) -> dict:
    return {
        "type": "stream_event",
        "event": {"type": "message_start", "message": {"id": message_id}},
        "parent_tool_use_id": None,
    }


def _delta(output_tokens: int) -> dict:
    return {
        "type": "stream_event",
        "event": {"type": "message_delta", "usage": {"output_tokens": output_tokens}},
        "parent_tool_use_id": None,
    }


CLAUDE_STREAM = [
    {"type": "system", "subtype": "init", "model": "claude-test-1"},
    _start("m1"),
    {
        "type": "assistant",
        "message": {
            "id": "m1",
            "model": "claude-test-1",
            "usage": {
                "input_tokens": 1000,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 500,
                "output_tokens": 3,
            },
        },
    },
    # same message id streamed again (second content block): must not double-count
    {
        "type": "assistant",
        "message": {
            "id": "m1",
            "model": "claude-test-1",
            "usage": {
                "input_tokens": 1000,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 500,
                "output_tokens": 3,
            },
        },
    },
    _delta(20),  # the final output count; the assistant events only carry a snapshot
    # cache_creation missing on purpose: must stay null, never 0
    _start("m2"),
    {
        "type": "assistant",
        "message": {
            "id": "m2",
            "model": "claude-test-1",
            "usage": {"input_tokens": 50, "cache_read_input_tokens": 1500, "output_tokens": 7},
        },
    },
    _delta(30),
    {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "num_turns": 2,
        "duration_api_ms": 1234,
        "total_cost_usd": 0.0123,
        "result": "CHANGED: x",
    },
]


def _pricing(tmp_path: Path, model: str = "claude-test-1") -> Path:
    path = tmp_path / "pricing.toml"
    path.write_text(
        f'version = "test-1"\n[models."{model}"]\ninput_per_mtok = 3\ncache_read_per_mtok = 0.3\n'
        "cache_write_per_mtok = 3.75\noutput_per_mtok = 15\n"
        'source = "https://example.invalid/pricing"\nretrieved = "2026-10-03"\n'
    )
    return path


def test_claude_stream_dedupes_calls_and_keeps_nulls() -> None:
    parsed = parse_claude_stream("\n".join(json.dumps(e) for e in CLAUDE_STREAM))
    calls = parsed["calls"]
    assert len(calls) == 2
    assert calls[0]["output"] == 20
    assert calls[1]["cache_write"] is None  # missing -> null, never 0
    assert parsed["summary"]["cli_reported_cost"] == "0.0123"
    assert parsed["summary"]["turns"] == 2


def test_missing_token_count_is_unpriced_not_zero(tmp_path: Path) -> None:
    calls = parse_claude_stream("\n".join(json.dumps(e) for e in CLAUDE_STREAM))["calls"]
    table = load_price_table(_pricing(tmp_path))
    priced = price_calls(calls, table)
    # call 1: 1000*3 + 500*3.75 + 20*15 per million; call 2 has no cache_write count
    assert priced["cost_usd"] == "0.005175"
    assert (priced["priced_calls"], priced["total_calls"]) == (1, 2)
    assert priced["missing"] == ["call 2: cache_write tokens not reported"]


def test_codex_cached_input_is_not_double_billed(tmp_path: Path) -> None:
    usage = {
        "input_tokens": 1000,
        "cached_input_tokens": 400,
        "cache_write_input_tokens": 100,
        "output_tokens": 100,
    }
    calls = parse_codex_stream(json.dumps({"type": "turn.completed", "usage": usage}), "gpt-test")[
        "calls"
    ]
    # cache writes are billable for Codex: read, not n/a
    assert calls[0]["cache_write"] == 100 and calls[0]["not_applicable"] == []
    assert calls[0]["model_source"] == "declared" and calls[0]["reasoning"] is None
    table = load_price_table(_pricing(tmp_path, "gpt-test"))
    # reasoning not reported -> the pricer refuses to guess
    assert price_call(calls[0], table).missing == "call 1: reasoning tokens not reported"
    table.models["gpt-test"]["reasoning"] = "included_in_output"
    # (1000-400-100)*3 + 400*0.3 + 100*3.75 + 100*15 per million
    assert price_call(calls[0], table).cost == Decimal("0.003495")
    without = dict(usage)
    del without["cache_write_input_tokens"]
    old = parse_codex_stream(json.dumps({"type": "turn.completed", "usage": without}), "gpt-test")
    assert price_call(old["calls"][0], table).missing == "call 1: cache_write tokens not reported"


def test_unpriced_model_is_null_with_the_reason() -> None:
    calls = parse_claude_stream("\n".join(json.dumps(e) for e in CLAUDE_STREAM))["calls"]
    priced = price_calls(calls[:1], PriceTable({}))
    assert priced["cost_usd"] is None and priced["priced_calls"] == 0
    assert "'claude-test-1' not in the pricing file" in priced["missing"][0]


REAL_CLAUDE_LINES = """\
{"type": "system", "subtype": "init", "model": "claude-sonnet-5"}
{"type": "stream_event", "event": {"type": "message_start", "message": {"model": "claude-sonnet-5", "id": "msg_011Cffx6TK73ZeuoqT8EXPA1", "usage": {"input_tokens": 2, "cache_creation_input_tokens": 1657, "cache_read_input_tokens": 4675, "output_tokens": 3}}}, "parent_tool_use_id": null}
{"type": "assistant", "message": {"model": "claude-sonnet-5", "id": "msg_011Cffx6TK73ZeuoqT8EXPA1", "content": [{"type": "thinking"}], "usage": {"input_tokens": 2, "cache_creation_input_tokens": 1657, "cache_read_input_tokens": 4675, "output_tokens": 3}}, "parent_tool_use_id": null}
{"type": "assistant", "message": {"model": "claude-sonnet-5", "id": "msg_011Cffx6TK73ZeuoqT8EXPA1", "content": [{"type": "tool_use"}], "usage": {"input_tokens": 2, "cache_creation_input_tokens": 1657, "cache_read_input_tokens": 4675, "output_tokens": 3}}, "parent_tool_use_id": null}
{"type": "stream_event", "event": {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"input_tokens": 2, "cache_creation_input_tokens": 1657, "cache_read_input_tokens": 4675, "output_tokens": 230, "output_tokens_details": {"thinking_tokens": 137}}}, "parent_tool_use_id": null}
{"type": "stream_event", "event": {"type": "message_start", "message": {"model": "claude-sonnet-5", "id": "msg_011Cffx6ZRhSnEKE6WWi4poJ", "usage": {"input_tokens": 2, "cache_creation_input_tokens": 317, "cache_read_input_tokens": 6332, "output_tokens": 7}}}, "parent_tool_use_id": null}
{"type": "assistant", "message": {"model": "claude-sonnet-5", "id": "msg_011Cffx6ZRhSnEKE6WWi4poJ", "content": [{"type": "text"}], "usage": {"input_tokens": 2, "cache_creation_input_tokens": 317, "cache_read_input_tokens": 6332, "output_tokens": 7}}, "parent_tool_use_id": null}
{"type": "stream_event", "event": {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"input_tokens": 2, "cache_creation_input_tokens": 317, "cache_read_input_tokens": 6332, "output_tokens": 86, "output_tokens_details": {"thinking_tokens": 0}}}, "parent_tool_use_id": null}
{"type": "result", "subtype": "success", "is_error": false, "num_turns": 2, "duration_api_ms": 2105, "total_cost_usd": 0.0132654, "usage": {"input_tokens": 4, "cache_creation_input_tokens": 1974, "cache_read_input_tokens": 11007, "output_tokens": 316}, "result": "CHANGED: hello.txt"}
"""  # noqa: E501


def test_real_transcript_output_is_the_final_count_not_the_snapshot() -> None:
    parsed = parse_claude_stream(REAL_CLAUDE_LINES)
    calls = parsed["calls"]
    assert [c["output"] for c in calls] == [230, 86]  # not the 3 and 7 on the assistant events
    assert [c["cache_read"] for c in calls] == [4675, 6332]
    assert [c["cache_write"] for c in calls] == [1657, 317]
    assert {c["model"] for c in calls} == {"claude-sonnet-5"}
    summed = totals(calls)
    assert summed["output"] == 316
    assert reconcile_usage(summed, parsed["summary"]["result_usage"]) == []


def test_output_is_null_without_a_message_delta_and_the_mismatch_is_flagged() -> None:
    lines = [ln for ln in REAL_CLAUDE_LINES.splitlines() if "message_delta" not in ln]
    parsed = parse_claude_stream("\n".join(lines))
    assert [c["output"] for c in parsed["calls"]] == [None, None]  # snapshot is never reported
    summed = totals(parsed["calls"])
    assert summed["output"] is None and summed["input"] == 4
    assert reconcile_usage(summed, parsed["summary"]["result_usage"]) == [
        "output: per-call sum null != CLI result total 316"
    ]
