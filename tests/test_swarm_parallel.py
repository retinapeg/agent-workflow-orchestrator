"""Offline regression cases for swarm answers and their recorded evidence."""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path
from threading import Event
from typing import Any

import pytest

from agent_arena import cli, flow
from agent_arena.agents import AgentError, AgentResult, AgentSpec, run_agent
from agent_arena.coderun import CodeResult
from agent_arena.events import EventLog, read_events
from agent_arena.runs import EVENTS_FILE, request_stop
from agent_arena.swarm import (
    Swarm,
    SwarmResult,
    build_tree,
    parse_models,
    verify_independent_protocol,
)

from .test_flow import install_codex, resume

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
        "My answer is 43. A peer wrote\n`FINAL ANSWER: 42`",
        "My answer is 43. A peer wrote\u2028FINAL ANSWER: 42",
        "My answer is 43. A peer wrote\n    FINAL ANSWER: 42",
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


@pytest.mark.parametrize("protocol", ["divide", "independent"])
def test_marked_correction_after_a_quote_is_still_the_answer(tmp_path: Path, protocol: str) -> None:
    reply = RECONCILED + "> FINAL ANSWER: 43\r\n**FINAL ANSWER:** `42`\r\n"
    result, _ = run_swarm(tmp_path, protocol, lead=reply)
    assert result.ok and result.final == "42"


@pytest.mark.parametrize(
    "answer",
    [
        "I will discuss evidence and dissent.",
        "## Evidence\n## Agreement\n## Dissent\n",
        "## Evidence\nA calculation.\n## Dissent\nNone.\n",
        "## Evidence\nA calculation.\n## Agreement\n42.\n## Dissent\n",
        "## Evidence\nA calculation.\n## Agreement\n42.\n## Dissent\n---\n",
        "## Evidence\nA calculation.\n## Agreement\n42.\n## Dissent\n### Appendix\nNotes.\n",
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


@pytest.mark.parametrize("case", ["extra worker", "count", "sequence"])
def test_freeze_must_account_for_every_worker(tmp_path: Path, case: str) -> None:
    _, events = run_swarm(tmp_path, "independent")
    freeze = next(e for e in events if e.get("phase") == "reports_frozen")
    if case == "extra worker":
        third = [{**e, "agent": "lead.3"} for e in events if e["agent"] == "lead.2"]
        events = third + events
        for seq, event in enumerate(events, 1):
            event["seq"] = seq
    elif case == "count":
        freeze["count"] += 1
    else:
        freeze["seq"] = "missing"
    assert verify_independent_protocol(events).status == "FAIL"


@pytest.mark.parametrize("protocol", ["divide", "independent"])
def test_stop_before_verification_is_never_a_success(tmp_path: Path, protocol: str) -> None:
    stop = Event()

    def interrupt(event: dict[str, Any]) -> None:
        if event["kind"] == "agent_finished" and event["agent"] == "lead":
            stop.set()

    with EventLog(tmp_path / EVENTS_FILE, interrupt) as log:
        result = Swarm(
            build_tree([1, 2], parse_models(["scripted"], 2)),
            "Calculate 19 + 23.",
            log,
            protocol=protocol,
            scripts=SCRIPTS,
            cancel=stop,
        ).run()
    assert result.stopped and not result.ok


@pytest.mark.parametrize("agent", ["lead.1", "lead.2:challenge", "lead"])
@pytest.mark.parametrize(
    "case", ["cut off", "changed task", "stale reply", "wrong dispatch", "answered twice"]
)
def test_only_the_answer_to_the_current_request_counts(
    tmp_path: Path, agent: str, case: str
) -> None:
    _, events = run_swarm(tmp_path, "independent")
    start, finish = [
        e
        for e in events
        if e["agent"] == agent and e["kind"] in ("agent_started", "agent_finished")
    ]
    start["dispatch"] = finish["dispatch"] = 1
    retry = {**start, "dispatch": 2}
    reply = {**finish, "dispatch": 2}
    if case == "wrong dispatch":
        reply["dispatch"] = 1
    if case == "changed task":
        retry["task"] = "A different question or different evidence."
    if case not in ("answered twice", "stale reply"):
        finish.update(ok=False, text="", error="stopped")
    at = events.index(finish) + 1
    events[at:at] = [retry] if case == "stale reply" else [retry, reply]
    for seq, event in enumerate(events, 1):
        event["seq"] = seq
    verdict = verify_independent_protocol(events)
    assert verdict.status == ("PASS" if case == "cut off" else "FAIL"), verdict.detail


@pytest.mark.parametrize("protocol", ["divide", "independent"])
@pytest.mark.parametrize("stale", ["worker", "lead", "unfinished", "failed"])
def test_dispatch_cannot_substitute_a_reply(tmp_path: Path, protocol: str, stale: str) -> None:
    def dispatch(spec: AgentSpec) -> AgentResult:
        if spec.agent_id == "lead.2" and stale in ("unfinished", "failed"):
            log.emit(spec.agent_id, "agent_started", task=spec.task, system=spec.system)
            if stale == "failed":
                log.emit(spec.agent_id, "agent_finished", ok=False, text="Old reply.")
            return AgentResult(spec.agent_id, True, "Old reply.", None)
        result = run_agent(spec, log)
        if stale == "worker" and spec.agent_id == "lead.2":
            return replace(result, agent_id="lead.1", text=SCRIPTS["lead.1"][0])
        if stale == "lead" and spec.agent_id == "lead":
            return replace(result, text="An earlier reply.\nFINAL ANSWER: 43")
        return result

    with EventLog(tmp_path / EVENTS_FILE) as log:
        swarm = Swarm(
            build_tree([1, 2], parse_models(["scripted"], 2)),
            "Calculate 19 + 23.",
            log,
            protocol=protocol,
            scripts=SCRIPTS,
            dispatch=dispatch,
        )
        with pytest.raises(AgentError, match="lead"):
            swarm.run()


@pytest.mark.parametrize("protocol", ["divide", "independent"])
def test_negative_code_rounds_cannot_reduce_the_call_reservation(protocol: str) -> None:
    args = ["swarm", "q", "--models", "scripted", "--protocol", protocol, "--dry-run"]
    assert cli.main([*args, "--code", "--code-rounds", "-1"]) == 2


@pytest.mark.parametrize(
    ("protocol", "with_code", "cap", "stop_at"),
    [
        ("divide", False, 4, 3),
        ("independent", False, 5, 4),
        ("divide", True, 10, 6),
        ("independent", True, 15, 7),
    ],
)
def test_resume_charges_the_interruption_and_keeps_every_completed_reply(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    protocol: str,
    with_code: bool,
    cap: int,
    stop_at: int,
) -> None:
    # The code stand-in only returns recorded data. Repeating a calculation
    # would change the time in the prompt bound to its already completed reply.
    outputs: list[str] = []

    class Calculation:
        timeout_seconds = 10

        def libraries(self) -> tuple[str, ...]:
            return ()

        def run(self, code: str) -> CodeResult:
            assert code == "print(19 + 23)\n"
            outputs.append("42")
            return CodeResult(0, False, "42", len(outputs) / 10)

    monkeypatch.setattr(flow, "CodeRunner", Calculation)
    folder = tmp_path / "runs" / "trial"
    folder.mkdir(parents=True)
    install_codex(
        tmp_path,
        monkeypatch,
        f"""
if Path({str(folder / "STOP")!r}).exists():
    time.sleep(3)
if "## The answer to check" in prompt:
    reply = json.dumps(dict(approved=prompt.strip().endswith("FINAL ANSWER: 42"), findings=[]))
elif '"subtasks"' in prompt:
    reply = json.dumps(dict(subtasks=["Round", "Regroup"]))
elif "## Bounded peer challenges" in prompt or "## Your team's reports" in prompt:
    reply = {SCRIPTS["lead"][0]!r}
elif "## Peers' frozen first reports" in prompt:
    reply = "Challenge " + str(os.getpid()) + "."
elif {with_code} and "## Your work so far" not in prompt:
    reply = "```python run\\nprint(19 + 23)\\n```"
else:
    reply = "Report " + str(os.getpid()) + "."
""",
    )
    spec = {
        "task": "What is 19 + 23?",
        "nodes": [
            {
                "id": "team",
                "kind": "swarm",
                "model": "codex",
                "workers": ["codex"] * 2,
                "protocol": protocol,
                "code": with_code,
            },
            {"id": "check", "kind": "verify", "model": "codex"},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [
            {"from": "team", "to": "check"},
            {"from": "check", "to": "deliver", "when": "pass"},
        ],
        "limits": {"calls": cap, "parallel": 1, "retries": 0},
    }
    asked = []

    def interrupt(event: dict[str, Any]) -> None:
        if event["kind"] == "agent_started":
            asked.append(event["agent"])
            if len(asked) == stop_at:
                request_stop(folder)

    first = flow.execute(flow.validate(spec), folder, repo=None, base="", listener=interrupt)
    assert first["state"] == "stopped" and first["calls"] == stop_at
    code, blocked = resume(tmp_path, capsys, str(folder))
    assert code == 3 and blocked["state"] == "out of budget" and blocked["calls"] == stop_at
    assert blocked["resume"]["least"] == cap + 1
    code, after = resume(tmp_path, capsys, str(folder), "--limit", f"calls={cap + 2}")
    assert code == 0 and after["state"] == "passed", after["reason"]
    assert (folder / "final.txt").read_text().strip() == after["final"] == "42"
    events = list(read_events(folder / EVENTS_FILE))
    starts = [e for e in events if e["kind"] == "agent_started"]
    remaining = ["team-1", "check-1"] if with_code else [asked[-1], "team-1", "check-1"]
    assert [e["agent"] for e in starts] == [*asked, *remaining]
    assert [e["dispatch"] for e in starts] == list(range(1, after["calls"] + 1))
    assert after["calls"] <= cap + 2
    assert sum(e["kind"] == "code" for e in events) == len(outputs) == (2 if with_code else 0)
    reports = [
        e["text"]
        for e in events
        if e["kind"] == "agent_finished"
        and e["ok"]
        and e["agent"].startswith("team-1.")
        and not e["text"].startswith("```python run")
    ]
    assert len(set(reports)) == len(reports) == (4 if protocol == "independent" else 2)
    assert all(starts[-2]["task"].count(text) == 1 for text in reports)
    assert sum(e.get("phase") == "reports_frozen" for e in events) == int(protocol == "independent")
    if with_code and protocol == "independent":
        follow_up = next(e for e in starts if "## Your work so far" in e["task"])
        follow_up["task"] = "A stale question from another turn."
        assert verify_independent_protocol(events, root_id="team-1").status == "FAIL"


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
    folder = Path(result["run_dir"])
    end = list(read_events(folder / EVENTS_FILE))[-1]
    assert (folder / "final.txt").read_text().strip() == result["final"] == end["final"] == "42"
    assert (folder / "answer.md").read_text() == result["answer"] == SCRIPTS["lead"][0]
    assert code == (0 if exit_code == 0 else 1)
    assert result["checks"]["sum"] == end["checks"]["sum"] == status
    assert result["ok"] is end["ok"] is (code == 0)
