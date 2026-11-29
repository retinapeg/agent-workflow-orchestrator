from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from agent_arena import cli
from agent_arena.ask import LivePrinter, format_usd
from agent_arena.events import EventLog, read_events


@pytest.fixture(autouse=True)
def _no_real_pricing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_PRICING_FILE", str(tmp_path / "no-pricing.toml"))


def test_ask_runs_every_agent_and_writes_one_event_log(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = cli.main(
        [
            "ask",
            "What is 2+2?",
            "--agent",
            "scripted",
            "--agent",
            "scripted",
            "--out",
            str(tmp_path),
        ]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "[scripted-1] started" in out and "[scripted-2] done" in out
    assert "scripted-1: ok" in out and "Event log: " in out
    (run_dir,) = tmp_path.iterdir()
    events = list(read_events(run_dir / "events.jsonl"))
    assert events[0]["kind"] == "run_started" and events[-1] == {**events[-1], "ok": True}
    assert events[0]["agents"] == ["scripted-1", "scripted-2"]
    assert {e["agent"] for e in events} == {"run", "scripted-1", "scripted-2"}


def test_ask_json_output_and_question_from_a_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    question = tmp_path / "q.md"
    question.write_text("Is the ground state unique?\n")
    out_root = tmp_path / "runs"
    code = cli.main(["ask", str(question), "--agent", "scripted", "--out", str(out_root), "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0 and payload["agents"][0]["ok"] is True
    assert "Is the ground state unique?" in payload["agents"][0]["text"]
    assert Path(payload["run_dir"]).parent == out_root


def test_ask_exit_code_is_3_when_an_agent_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))  # no `claude` executable anywhere
    code = cli.main(
        [
            "ask",
            "q",
            "--agent",
            "scripted",
            "--agent",
            "claude:some-model",
            "--out",
            str(tmp_path / "r"),
        ]
    )
    out = capsys.readouterr().out
    assert code == 3
    assert "scripted-1: ok" in out and "claude-2: FAILED" in out


def test_ask_rejects_a_bad_agent(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["ask", "q", "--agent", "gemini:x", "--out", str(tmp_path)]) == 2
    assert "provider must be one of" in capsys.readouterr().err
    assert cli.main(["ask", "q", "--agent", "claude", "--out", str(tmp_path)]) == 2
    assert "provider:model" in capsys.readouterr().err


def test_live_printer_prints_whole_lines_per_agent(tmp_path: Path) -> None:
    out = io.StringIO()
    with EventLog(tmp_path / "events.jsonl", LivePrinter(out)) as log:
        log.emit("a", "text", text="Hel")
        log.emit("b", "text", text="Other\n")
        log.emit("a", "text", text="lo\nworld")
        log.emit("a", "tool", name="Read", detail="x.py")
        log.emit(
            "a", "agent_finished", ok=True, text="Hello\nworld", duration_seconds=1.5, cost_usd=None
        )
    assert out.getvalue().splitlines() == [
        "[b] Other",
        "[a] Hello",
        "[a] · tool Read x.py",
        "[a] world",
        "[a] done · 1.5s · cost unknown",
    ]


def test_cost_is_shown_to_four_places_and_unknown_is_never_zero() -> None:
    assert format_usd("0.006671600000000001") == "$0.0067"
    assert format_usd(None) == "cost unknown" and format_usd("n/a") == "cost unknown"


def test_estimates_are_marked_as_estimates() -> None:
    assert format_usd("0.224", estimated=True) == "≈$0.2240 at API prices"
    assert format_usd("0.224") == "$0.2240" and format_usd(None, estimated=True) == "cost unknown"


def test_unknown_cost_says_why(tmp_path: Path) -> None:
    out = io.StringIO()
    with EventLog(tmp_path / "events.jsonl", LivePrinter(out)) as log:
        log.emit(
            "a",
            "agent_finished",
            ok=True,
            text="",
            duration_seconds=1.0,
            cost_usd=None,
            cost_missing=["call 1: input tokens not reported"],
        )
    assert out.getvalue().strip() == (
        "[a] done · 1.0s · cost unknown (call 1: input tokens not reported)"
    )
