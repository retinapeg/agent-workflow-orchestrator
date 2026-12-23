"""What Claude Code and Codex say at a usage limit, in the words that people have reported."""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from agent_arena import allowance
from agent_arena.agents import AgentResult, AgentSpec, quota_refusal, run_agent
from agent_arena.events import EventLog

from .test_flow import PY

NOW = datetime(2026, 12, 22, 23, 30).timestamp()  # this Mac's clock


def here(*when: int) -> float:
    return datetime(*when).timestamp()  # type: ignore[arg-type]


def there(zone: str, *when: int) -> float:
    return datetime(*when, tzinfo=ZoneInfo(zone)).timestamp()  # type: ignore[arg-type, misc]


@pytest.mark.parametrize(
    ("message", "at"),
    [
        ("You've hit your limit · resets 6:40am (America/New_York)", None),
        ("5-hour limit reached ∙ resets 2am", here(2026, 12, 23, 2)),
        ("You've hit your session limit · resets 4:15am", here(2026, 12, 23, 4, 15)),
        ("Usage limit reached ∙ resets 11:59pm", here(2026, 12, 22, 23, 59)),
        ("You've hit your weekly limit · resets Dec 25, 3pm", here(2026, 12, 25, 15)),
        ("You've hit your Opus limit · resets Jan 2 at 9am", here(2027, 1, 2, 9)),
        ("You've hit your Sonnet limit · resets Thu 3pm", here(2026, 12, 24, 15)),
        (f"Claude AI usage limit reached|{int(NOW) + 900}", NOW + 900),
        ("Claude Code reported usage limit reached, resets 2026-12-23T03:00:00+00:00", None),
        ("You've hit your usage limit. Upgrade to Pro or try again at 3:36 AM.", None),
        (
            "Codex reported: You've hit your usage limit. Visit the usage page to purchase more "
            "credits or try again at Dec 26th, 2026 11:21 AM.",
            here(2026, 12, 26, 11, 21),
        ),
        ("usage limit reached, try again in 3 days 4 hours 15 minutes", NOW + 274500),
        ("Rate limit reached. Please try again in 6m0s.", NOW + 360),
        ("Rate limit reached. Please try again in 20.5s", NOW + 20.5),
        ("You've hit your monthly spend limit", 0),
        ("Request rejected (429)", 0),
        ("You're out of extra usage", 0),
        ("Out of usage credits · waiting for auto-reload", 0),
        ("Quota exceeded. Check your plan and billing details.", 0),
        ("rate_limit", 0),
        ("usage limit reached · resets 25:99pm", 0),
        ("usage limit reached · resets Feb 31, 3pm", 0),
        ("usage limit reached · resets 3pm (Nowhere/Town)", 0),
        ("usage limit reached · resets Mar 20th, 2031 3:36 PM", 0),
    ],
)
def test_a_usage_limit_is_recognised_and_its_reset_time_read(
    message: str, at: float | None
) -> None:
    zoned = {
        "6:40am": there("America/New_York", 2026, 12, 23, 6, 40),
        "T03:00": there("UTC", 2026, 12, 23, 3),
        "3:36 AM": here(2026, 12, 23, 3, 36),
    }
    if at is None:
        at = next(when for words, when in zoned.items() if words in message)
    assert quota_refusal(message)
    assert (allowance.resets(message, NOW) or 0) == pytest.approx(at)


def test_a_reset_that_has_just_passed_is_not_tomorrow() -> None:
    late = datetime(2026, 12, 23, 2, 0, 40).timestamp()
    assert allowance.resets("5-hour limit reached ∙ resets 2am", late) == here(2026, 12, 23, 2)
    assert allowance.resets("5-hour limit reached ∙ resets 1am", late) == here(2026, 12, 24, 1)


@pytest.mark.parametrize(
    "message",
    [
        "Claude Code reported error_during_execution",
        "Codex exited with code 1",
        "the tests failed 429x",
        "exceeded the size limit",
        "",
        None,
    ],
)
def test_other_failures_are_no_usage_limit(message: str | None) -> None:
    assert not quota_refusal(message) and not allowance.unreachable(message)


@pytest.mark.parametrize(
    "message",
    [
        "API Error: Repeated 529 Overloaded errors",
        "API Error: 500 Internal server error",
        "Unable to connect to API (ENOTFOUND)",
        "Codex reported: stream disconnected before completion",
        "The model is experiencing high load",
    ],
)
def test_an_outage_is_told_from_a_usage_limit(message: str) -> None:
    assert allowance.unreachable(message) and not quota_refusal(message)


def test_the_clock_names_the_day_only_when_it_is_far_off() -> None:
    assert allowance.clock(here(2026, 12, 23, 3), NOW) == "03:00"
    assert allowance.clock(here(2026, 12, 25, 15), NOW) == "Fri 25 Dec at 15:00"


def tool(folder: Path, name: str, rows: list[dict[str, object]], code: int = 1) -> str:
    path = folder / name
    lines = "\n".join(json.dumps(row) for row in rows)
    path.write_text(
        f"#!{PY}\nimport sys\nif '--help' in sys.argv: print('--model'); sys.exit()\n"
        f"sys.stdin.read()\nprint({lines!r})\nsys.exit({code})\n"
    )
    path.chmod(0o700)
    return str(path)


def asked(folder: Path, provider: str, rows: list[dict[str, object]], code: int) -> AgentResult:
    spec = AgentSpec(
        "a", provider, "m", "task", executable=tool(folder, provider, rows, code), cwd=folder
    )
    with EventLog(folder / "events.jsonl") as log:
        return run_agent(spec, log)


def said(folder: Path, provider: str, rows: list[dict[str, object]]) -> str:
    result = asked(folder, provider, rows, 1)
    assert not result.ok and result.error
    return result.error


def test_claude_reports_the_reset_time_of_its_event_stream(tmp_path: Path) -> None:
    at = int(time.time()) + 4000
    limit = {"status": "rejected", "resetsAt": at, "rateLimitType": "five_hour"}
    error = said(
        tmp_path,
        "claude",
        [
            {"type": "rate_limit_event", "rate_limit_info": limit},
            {"type": "assistant", "error": "rate_limit", "message": {"content": []}},
            {
                "type": "result",
                "subtype": "success",
                "is_error": True,
                "result": "You've hit your limit · resets 6:40pm (America/New_York)",
            },
        ],
    )
    assert quota_refusal(error) and allowance.resets(error, time.time()) == at, error


def test_claude_reports_the_reset_time_of_its_message(tmp_path: Path) -> None:
    allowed = {"status": "allowed_warning", "resetsAt": int(time.time()) + 9999}
    result = {"type": "result", "is_error": True, "result": "Usage limit reached ∙ try again in 2h"}
    error = said(
        tmp_path, "claude", [{"type": "rate_limit_event", "rate_limit_info": allowed}, result]
    )
    assert allowance.resets(error, time.time()) == pytest.approx(time.time() + 7200, abs=20), error


def test_claude_names_what_went_wrong_when_its_own_status_does_not(tmp_path: Path) -> None:
    down = {"type": "result", "subtype": "success", "is_error": True}
    error = said(tmp_path, "claude", [{**down, "result": "API Error: 529 Overloaded"}])
    assert error == "Claude Code reported API Error: 529 Overloaded"
    assert allowance.unreachable(error)


def test_codex_keeps_the_reset_time_in_its_own_words(tmp_path: Path) -> None:
    words = "You've hit your usage limit. To get more access now, try again in 1 hour 5 minutes."
    error = said(tmp_path, "codex", [{"type": "turn.failed", "error": {"message": words}}])
    assert quota_refusal(error)
    assert allowance.resets(error, time.time()) == pytest.approx(time.time() + 3900, abs=20)


LIMITED = {"type": "rate_limit_event"}
REFUSED = {"type": "assistant", "error": "rate_limit", "message": {"content": []}}


@pytest.mark.parametrize(
    "words",
    [
        "You've reached your Opus limit · resets 3am",
        "You've hit your Opus 4.6 limit · resets 3am",
        "Something new",
    ],
)
@pytest.mark.parametrize("signals", [["event"], ["error"], ["event", "error"]])
def test_claudes_own_signal_counts_whatever_its_message_says(
    tmp_path: Path, signals: list[str], words: str
) -> None:
    at = int(time.time()) + 4000
    limit = {**LIMITED, "rate_limit_info": {"status": "rejected", "resetsAt": at}}
    rows = [{"event": limit, "error": REFUSED}[signal] for signal in signals]
    rows.append({"type": "result", "subtype": "success", "is_error": True, "result": words})
    error = said(tmp_path, "claude", rows)
    assert quota_refusal(error), error
    if "event" in signals:
        assert allowance.resets(error, time.time()) == at, error
    elif "3am" in words:
        assert allowance.resets(error, time.time()) is not None, error


def test_a_refusal_without_any_result_is_a_usage_limit_too(tmp_path: Path) -> None:
    at = int(time.time()) + 4000
    limit = {**LIMITED, "rate_limit_info": {"status": "rejected", "resetsAt": at}}
    error = said(tmp_path, "claude", [limit])
    assert quota_refusal(error) and allowance.resets(error, time.time()) == at, error


ANSWER = {"type": "assistant", "message": {"content": [{"type": "text", "text": "Working."}]}}


@pytest.mark.parametrize(
    "rows",
    [
        # It went on after the refusal, and then failed for another reason.
        [REFUSED, ANSWER, {"type": "result", "subtype": "success", "is_error": True, "result": ""}],
        [REFUSED, ANSWER, {"type": "result", "subtype": "error_max_turns", "is_error": True}],
        [REFUSED, {"type": "result", "subtype": "error_max_turns", "is_error": True}],
        # Extra usage that he has switched on takes the calls that his plan refuses.
        [
            {
                **LIMITED,
                "rate_limit_info": {"status": "rejected", "resetsAt": 1, "isUsingOverage": True},
            },
            {"type": "result", "subtype": "success", "is_error": True, "result": "Tool failed"},
        ],
    ],
)
def test_another_failure_after_a_refusal_is_no_usage_limit(
    tmp_path: Path, rows: list[dict[str, object]]
) -> None:
    error = said(tmp_path, "claude", rows)
    assert not quota_refusal(error) and not allowance.unreachable(error), error


@pytest.mark.parametrize(
    "signal", [{**LIMITED, "rate_limit_info": {"status": "rejected"}}, REFUSED]
)
def test_a_call_that_went_on_after_a_refusal_is_kept(
    tmp_path: Path, signal: dict[str, object]
) -> None:
    done = {"type": "result", "subtype": "success", "is_error": False, "result": "All done."}
    result = asked(tmp_path, "claude", [signal, ANSWER, done], 0)
    assert result.ok and result.text == "All done.", result.error


def test_a_refusal_that_calls_itself_a_success_is_still_a_failure(tmp_path: Path) -> None:
    """Its text is the refusal and not an answer, whatever the result event says."""
    words = "You've reached your Opus limit · resets 3am"
    done = {"type": "result", "subtype": "success", "is_error": False, "result": words}
    result = asked(tmp_path, "claude", [REFUSED, done], 0)
    assert not result.ok and quota_refusal(result.error), result.error


DROPPED = {
    "type": "error",
    "message": "Reconnecting... 1/5 (stream disconnected before completion: idle timeout)",
}
DONE = [
    {"type": "item.completed", "item": {"type": "agent_message", "text": "All done."}},
    {"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}},
]


def test_a_codex_call_that_reconnected_and_finished_is_kept(tmp_path: Path) -> None:
    result = asked(tmp_path, "codex", [DROPPED, DROPPED, *DONE], 0)
    assert result.ok and result.text == "All done.", result.error
    assert result.calls and result.calls[0]["output"] == 1


@pytest.mark.parametrize(
    ("rows", "code"),
    [
        ([DROPPED], 1),  # it never came back
        ([DROPPED], 0),
        ([DROPPED, DONE[0]], 0),  # an answer, but no end of the turn
        ([DROPPED, *DONE], 1),
        ([DROPPED, {"type": "turn.failed", "error": {"message": DROPPED["message"]}}], 1),
        ([*DONE, DROPPED], 0),
    ],
)
def test_a_codex_call_that_did_not_finish_after_a_drop_has_failed(
    tmp_path: Path, rows: list[dict[str, object]], code: int
) -> None:
    result = asked(tmp_path, "codex", rows, code)
    assert not result.ok and result.error
    assert allowance.unreachable(result.error) or rows[0] is DONE[0], result.error


def test_a_codex_call_that_ran_out_of_time_after_a_drop_is_no_outage(tmp_path: Path) -> None:
    """It came back and went on until its step time was over. Waiting would not help."""
    path = Path(tool(tmp_path, "codex", [DROPPED, DONE[0]], 0))
    path.write_text(
        path.read_text().replace("sys.exit(0)", "sys.stdout.flush()\nimport time\ntime.sleep(60)")
    )
    spec = AgentSpec(
        "a", "codex", "m", "task", executable=str(path), cwd=tmp_path, timeout_seconds=2
    )
    with EventLog(tmp_path / "events.jsonl") as log:
        result = run_agent(spec, log)
    assert not result.ok and "timed out after" in str(result.error)
    assert not allowance.unreachable(result.error)
