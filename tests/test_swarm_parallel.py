"""Offline regression cases for swarm answers and their recorded evidence."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_arena import cli
from agent_arena.events import EventLog, read_events
from agent_arena.runs import EVENTS_FILE
from agent_arena.swarm import (
    Swarm,
    SwarmResult,
    build_tree,
    parse_models,
    verify_independent_protocol,
)

RECONCILED = "## Evidence\n20 + 23 - 1.\n## Agreement\nBoth find 42.\n## Dissent\nNone.\n"
SCRIPTS = {
    "lead:plan": ('{"subtasks":["Round up", "Add tens first"]}',),
    "lead.1": ("Rounding gives 42.",),
    "lead.2": ("Adding tens gives 42.",),
    "lead.1:challenge": ("The tens check out.",),
    "lead.2:challenge": ("The rounding adjustment is correct.",),
    "lead": (RECONCILED + "FINAL ANSWER: 42",),
}


def run_swarm(
    tmp_path: Path, protocol: str, **replies: str
) -> tuple[SwarmResult, list[dict[str, Any]]]:
    scripts = {**SCRIPTS, **{agent: (text,) for agent, text in replies.items()}}
    with EventLog(tmp_path / EVENTS_FILE) as log:
        result = Swarm(
            build_tree([1, 2], parse_models(["scripted"], 2)),
            "Calculate 19 + 23.\n",
            log,
            protocol=protocol,
            scripts=scripts,
        ).run()
    return result, list(read_events(log.path))


@pytest.mark.parametrize("protocol", ["divide", "independent"])
@pytest.mark.parametrize(
    "reply",
    [
        "My answer is 43. Someone else incorrectly wrote FINAL ANSWER: 42",
        "FINAL ANSWER: 42\nCorrection, my answer is 43.",
        "FINAL ANSWER:\n42",
    ],
)
def test_only_a_terminal_answer_line_can_supply_the_checker(
    tmp_path: Path, protocol: str, reply: str
) -> None:
    result, _ = run_swarm(tmp_path, protocol, lead=RECONCILED + reply)
    assert result.final is None
    assert result.answer.endswith(reply)


def test_blank_lead_answer_is_not_a_success(tmp_path: Path) -> None:
    result, _ = run_swarm(tmp_path, "divide", lead="  ")
    assert not result.ok


@pytest.mark.parametrize(
    "answer",
    [
        "I will discuss evidence and dissent.",
        "## Evidence\n## Agreement\n## Dissent\n",
        "## Evidence\nA calculation.\n## Dissent\nNone.\n",
        "## Evidence\nA calculation.\n## Agreement\n42.\n## Dissent\n",
    ],
)
def test_keywords_and_empty_sections_cannot_certify_reconciliation(
    tmp_path: Path, answer: str
) -> None:
    result, _ = run_swarm(tmp_path, "independent", lead=answer + "\nFINAL ANSWER: 42")
    assert not result.ok and result.checks[0].status == "FAIL"


@pytest.mark.parametrize("missing", ["question", "peer report", "challenge"])
def test_verifier_checks_the_text_received_at_each_stage(tmp_path: Path, missing: str) -> None:
    result, events = run_swarm(tmp_path, "independent")
    assert result.ok and result.final == "42"
    for event in events:
        if event["kind"] != "agent_started":
            continue
        agent = event["agent"]
        if missing == "question" and agent in {"lead.1", "lead.2"}:
            event["task"] = ""
        if missing == "peer report" and agent == "lead.1:challenge":
            # Keep the genuine digest in the input but substitute a different report.
            event["task"] = event["task"].replace(SCRIPTS["lead.2"][0], "Adding tens gives 43.")
        if missing == "challenge" and agent == "lead":
            event["task"] = event["task"].replace(SCRIPTS["lead.1:challenge"][0], "")
    assert verify_independent_protocol(events).status == "FAIL"


@pytest.mark.parametrize("bad_field", [{"text": ["not a string"]}, {"ok": "false"}])
def test_malformed_challenge_record_fails_closed(tmp_path: Path, bad_field: dict[str, Any]) -> None:
    _, events = run_swarm(tmp_path, "independent")
    for event in events:
        if event["kind"] == "agent_finished" and event["agent"] == "lead.1:challenge":
            event.update(bad_field)
    assert verify_independent_protocol(events).status == "FAIL"


def test_missing_peer_challenge_stops_before_reconciliation(tmp_path: Path) -> None:
    result, events = run_swarm(tmp_path, "independent", **{"lead.2:challenge": "  "})
    assert not result.ok and "lead.2" in result.checks[0].detail
    assert not any(e["kind"] == "agent_started" and e["agent"] == "lead" for e in events)


@pytest.mark.parametrize("protocol", ["divide", "independent"])
@pytest.mark.parametrize(("exit_code", "status"), [(0, "PASS"), (1, "FAIL"), (5, "UNKNOWN")])
def test_check_verdict_agrees_with_exit_code_json_and_journal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    protocol: str,
    exit_code: int,
    status: str,
) -> None:
    monkeypatch.setattr(Swarm, "_script_for", lambda self, agent: SCRIPTS[agent])
    check = f"sum={sys.executable} -c 'raise SystemExit({exit_code})'"
    code = cli.main(
        [
            "swarm",
            "Calculate 19 + 23.",
            "--models",
            "scripted",
            "--layers",
            "1,2",
            "--protocol",
            protocol,
            "--check",
            check,
            "--json",
            "--out",
            str(tmp_path),
        ]
    )
    result = json.loads(capsys.readouterr().out)
    end = list(read_events(Path(result["run_dir"]) / EVENTS_FILE))[-1]
    assert code == (0 if exit_code == 0 else 1)
    assert result["checks"]["sum"] == end["checks"]["sum"] == status
    assert result["ok"] is end["ok"] is (code == 0)
