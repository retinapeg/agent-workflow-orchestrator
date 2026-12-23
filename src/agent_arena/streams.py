"""Parse the event streams Claude Code and Codex print, into per-call usage records.

One call is one model API request. Missing token counts stay ``None`` and are never
reported as zero, so a later pricing step can refuse to guess.
"""

from __future__ import annotations

import json
from typing import Any

from .allowance import unreachable

CATEGORIES = ("input", "cache_read", "cache_write", "output", "reasoning")


def _fmt(value: Any) -> str:
    return "null" if value is None else f"{value:,}" if isinstance(value, int) else str(value)


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def parse_claude_stream(stdout: str) -> dict[str, Any]:
    """Per-API-call usage from Claude stream-json. One call = one assistant message id.

    Output tokens come only from the message_delta stream event (the final count). The
    usage on an assistant event is the message_start snapshot; reporting its
    output_tokens would undercount, so without a message_delta the output is ``None``.
    """

    calls: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    final: dict[str, dict[str, Any]] = {}
    streaming: str | None = None
    result: dict[str, Any] | None = None
    init_model: str | None = None
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "system" and event.get("subtype") == "init":
            init_model = event.get("model") if isinstance(event.get("model"), str) else None
        elif event.get("type") == "stream_event" and isinstance(event.get("event"), dict):
            if event.get("parent_tool_use_id"):
                continue
            inner = event["event"]
            started = inner.get("message")
            if inner.get("type") == "message_start" and isinstance(started, dict):
                streaming = str(started["id"]) if started.get("id") else None
            elif (
                inner.get("type") == "message_delta"
                and streaming is not None
                and isinstance(inner.get("usage"), dict)
            ):
                final[streaming] = inner["usage"]
        elif event.get("type") == "assistant" and isinstance(event.get("message"), dict):
            message = event["message"]
            if event.get("parent_tool_use_id"):
                continue  # sub-agent traffic; Task is not allowed, but never double-count
            key = str(message.get("id") or f"anon-{len(order)}")
            if key not in calls:
                order.append(key)
            usage = message.get("usage") if isinstance(message.get("usage"), dict) else None
            calls[key] = {"model": message.get("model"), "usage": usage}
        elif event.get("type") == "result":
            result = event
    records = []
    for index, key in enumerate(order, start=1):
        usage = calls[key]["usage"]
        closing = final.get(key)
        split = usage.get("cache_creation") if usage else None
        split = split if isinstance(split, dict) else {}
        tier = usage.get("service_tier") if usage else None
        records.append(
            {
                "call": index,
                "provider": "claude_cli",
                "model": calls[key]["model"] or None,
                "model_source": "reported" if calls[key]["model"] else "missing",
                "input": _int_or_none(usage.get("input_tokens")) if usage else None,
                "cache_read": _int_or_none(usage.get("cache_read_input_tokens")) if usage else None,
                "cache_write": _int_or_none(usage.get("cache_creation_input_tokens"))
                if usage
                else None,
                # priced separately; None when the CLI gave no 5m/1h split
                "cache_write_5m": _int_or_none(split.get("ephemeral_5m_input_tokens")),
                "cache_write_1h": _int_or_none(split.get("ephemeral_1h_input_tokens")),
                "service_tier": tier if isinstance(tier, str) else None,
                "output": _int_or_none(closing.get("output_tokens")) if closing else None,
                "reasoning": None,
                "not_applicable": ["reasoning"],  # Claude bills thinking as output tokens
                "input_includes_cache_read": False,
                "single_request": True,  # one message id = one API request
                "wall_time_s": None,  # not reported per call by the CLI
            }
        )
    summary: dict[str, Any] = {
        "init_model": init_model,
        "turns": None,
        "duration_api_ms": None,
        "cli_reported_cost": None,
        "is_error": None,
        "subtype": None,
        "final_text": None,
        "result_usage": None,
        "permission_denials": [],
        "quota": _quota_delta([]),
    }
    if result is not None:
        denials = result.get("permission_denials")
        for denial in denials if isinstance(denials, list) else []:
            if not isinstance(denial, dict):
                continue
            tool_input = denial.get("tool_input")
            command = tool_input.get("command") if isinstance(tool_input, dict) else None
            summary["permission_denials"].append(
                {
                    "tool": denial.get("tool_name"),
                    "input": command if isinstance(command, str) else tool_input,
                }
            )
        reported = result.get("usage") if isinstance(result.get("usage"), dict) else None
        if reported is not None:
            summary["result_usage"] = {
                "input": _int_or_none(reported.get("input_tokens")),
                "cache_read": _int_or_none(reported.get("cache_read_input_tokens")),
                "cache_write": _int_or_none(reported.get("cache_creation_input_tokens")),
                "output": _int_or_none(reported.get("output_tokens")),
            }
        summary.update(
            turns=_int_or_none(result.get("num_turns")),
            duration_api_ms=_int_or_none(result.get("duration_api_ms")),
            cli_reported_cost=(
                str(result["total_cost_usd"]) if result.get("total_cost_usd") is not None else None
            ),
            is_error=result.get("is_error"),
            subtype=result.get("subtype"),
            final_text=result.get("result") if isinstance(result.get("result"), str) else None,
        )
    return {"calls": records, "summary": summary, "terminal_event": result is not None}


def reconcile_usage(
    call_totals: dict[str, int | None], result_usage: dict[str, int | None] | None
) -> list[str]:
    """Compare the per-call sums with the totals in the CLI's own result event."""

    if result_usage is None:
        return []
    return [
        f"{category}: per-call sum {_fmt(call_totals.get(category))} != "
        f"CLI result total {_fmt(reported)}"
        for category, reported in result_usage.items()
        if reported is not None and call_totals.get(category) != reported
    ]


def _primary_rate_limit(node: Any, depth: int = 0) -> dict[str, Any] | None:
    """The first ``rate_limits.primary`` object inside an event, if the CLI exposes one."""

    if not isinstance(node, dict) or depth > 4:
        return None
    limits = node.get("rate_limits")
    if isinstance(limits, dict) and isinstance(limits.get("primary"), dict):
        return dict(limits["primary"])
    for value in node.values():
        found = _primary_rate_limit(value, depth + 1)
        if found is not None:
            return found
    return None


def _quota_delta(samples: list[dict[str, Any]]) -> dict[str, Any]:
    """Change in ``used_percent`` between the first and last sample; None when not exposed."""

    used = [
        s["used_percent"]
        for s in samples
        if isinstance(s.get("used_percent"), (int, float))
        and not isinstance(s.get("used_percent"), bool)
    ]
    window = next((s.get("window_minutes") for s in reversed(samples)), None)
    return {
        "used_pct_delta": round(used[-1] - used[0], 4) if len(used) >= 2 else None,
        "window_minutes": window if isinstance(window, int) else None,
    }


def codex_error(event: dict[str, Any]) -> str:
    """What an error event of Codex says, in its own words."""
    item = event.get("item")
    said = item.get("message") if isinstance(item, dict) else None
    message: Any = event.get("error") or event.get("message") or said
    if isinstance(message, dict):
        message = message.get("message") or json.dumps(message)
    return str(message or event.get("type"))


def codex_reconnects(event: dict[str, Any]) -> bool:
    """Codex lost its connection and tries again by itself. Only the end of the turn decides."""
    return event.get("type") == "error" and unreachable(codex_error(event))


def parse_codex_stream(stdout: str, declared_model: str) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    final_text: str | None = None
    failure: str | None = None
    dropped: str | None = None
    quota: list[dict[str, Any]] = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        primary = _primary_rate_limit(event)
        if primary is not None:
            quota.append(primary)
        kind = event.get("type")
        if codex_reconnects(event):
            dropped = "codex lost its connection"
        elif kind in {"turn.failed", "error"}:
            failure = "codex emitted a failure/error event"
        if kind == "item.completed" and isinstance(event.get("item"), dict):
            item = event["item"]
            if item.get("type") == "agent_message" and isinstance(item.get("text"), str):
                final_text = item["text"]
        if kind == "turn.completed":
            dropped = None  # it came back and finished
            usage = event.get("usage") if isinstance(event.get("usage"), dict) else None
            records.append(
                {
                    "call": len(records) + 1,
                    "provider": "codex_cli",
                    "model": declared_model,
                    "model_source": "declared",  # codex usage does not name the model
                    "input": _int_or_none(usage.get("input_tokens")) if usage else None,
                    "cache_read": _int_or_none(usage.get("cached_input_tokens")) if usage else None,
                    "cache_write": _int_or_none(usage.get("cache_write_input_tokens"))
                    if usage
                    else None,
                    "output": _int_or_none(usage.get("output_tokens")) if usage else None,
                    "reasoning": _int_or_none(usage.get("reasoning_output_tokens"))
                    if usage
                    else None,
                    "not_applicable": [],
                    "input_includes_cache_read": True,  # input counts cached tokens too
                    "single_request": False,  # a turn adds up several requests
                    "wall_time_s": None,
                }
            )
    failure = failure or dropped
    return {
        "calls": records,
        "summary": {
            "init_model": None,
            "turns": len(records) if records else None,
            "duration_api_ms": None,
            "cli_reported_cost": None,  # codex reports no cost
            "is_error": failure is not None,
            "subtype": failure,
            "final_text": final_text,
            "result_usage": None,
            "permission_denials": [],
            "quota": _quota_delta(quota),
        },
        "terminal_event": bool(records),
    }


# --------------------------------------------------------------------------- pricing


def totals(calls: list[dict[str, Any]]) -> dict[str, int | None]:
    out: dict[str, int | None] = {}
    for category in CATEGORIES:
        values = [c.get(category) for c in calls if category not in c.get("not_applicable", [])]
        ints = [v for v in values if isinstance(v, int)]
        complete = bool(values) and len(ints) == len(values)
        out[category] = sum(ints) if complete else None
    return out
