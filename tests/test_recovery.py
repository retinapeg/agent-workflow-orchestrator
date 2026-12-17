"""Crash tests at individual engineering state transitions. Local fixtures only."""

# ruff: noqa: F811 (shared fixtures are injected by name)
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_arena import cli, delivery, flow
from agent_arena.agents import AgentResult, AgentSpec
from agent_arena.events import EventLog, read_events
from agent_arena.runs import post

from .test_flow import (  # noqa: F401
    RIGHT_AT_ONCE,
    SCOPE_APPROVE,
    build_spec,
    events,
    go,
    install_codex,
    no_prices,
    refuse,
    repo,
    resume,
    reviewed_spec,
    sh,
    steps,
)
from .test_flow_limits import judged, saved, tree


def interrupt_after_settlement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, spec: dict[str, Any], calls: int
) -> str:
    write = flow.Engine._write_state

    def persist(self: flow.Engine, data: dict[str, Any]) -> None:
        write(self, data)
        spent = data["spent"]
        if spent["calls"] == calls and spent["pending"] == 0:
            raise RuntimeError("lost after settlement")

    with monkeypatch.context() as patch:
        patch.setattr(flow.Engine, "_write_state", persist)
        with pytest.raises(RuntimeError, match="lost after settlement"):
            go(tmp_path, capsys, spec)
    return str(next((tmp_path / "runs").glob("*-flow-*")))


@pytest.mark.parametrize("dispatch", [1, 2, 3])
def test_settled_plan_builder_or_review_survives_loss_at_the_call_limit(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, dispatch: int
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
    spec = {**reviewed_spec(repo, tmp_path), "limits": {"calls": 3}}
    folder = interrupt_after_settlement(tmp_path, monkeypatch, capsys, spec, dispatch)
    code, result = resume(tmp_path, capsys, folder)
    assert code == 0 and result["ok"] and result["calls"] == 3
    assert [e["agent"] for e in events(result) if e["kind"] == "agent_started"] == [
        "plan-1",
        "b1.build-1",
        "b1.review-1",
    ]
    assert sh(repo, "rev-list", "--count", f"main..{result['branch']}").strip() == "1"
    assert sh(repo, "show", f"{result['revision']}:answer.txt") == "right"
    assert delivery.recorded(Path(folder)).revision == result["revision"]


def test_failure_uses_one_retry_even_if_the_process_dies_after_the_charge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    attempts = []

    def fail(spec: AgentSpec, *args: Any, **kwargs: Any) -> AgentResult:
        attempts.append((spec.agent_id, spec.remaining_usd))
        return AgentResult(spec.agent_id, False, "", "network", cost_usd="0.10", cost_source="cli")

    monkeypatch.setattr(flow, "run_agent", fail)
    folder = interrupt_after_settlement(
        tmp_path, monkeypatch, capsys, judged(retries=1, usd="1.00"), 1
    )
    code, result = resume(tmp_path, capsys, folder)
    assert code == 1 and not result["ok"]
    assert attempts == [("answer-1", "1.00"), ("answer-1.try2", "0.90")]
    assert result["calls"] == 2 and result["cost_usd"] == "0.20"
    assert saved(result)["spent"]["pending"] == 0


def test_the_last_slot_can_be_a_settled_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    real = flow.run_agent
    asked = []

    def retry(spec: AgentSpec, *args: Any, **kwargs: Any) -> AgentResult:
        asked.append(spec.agent_id)
        if spec.agent_id == "gate-1":
            return AgentResult(spec.agent_id, True, "malformed", None)
        return real(spec, *args, **kwargs)

    monkeypatch.setattr(flow, "run_agent", retry)
    folder = interrupt_after_settlement(
        tmp_path, monkeypatch, capsys, judged(retries=1, calls=3), 3
    )
    code, result = resume(tmp_path, capsys, folder)
    assert code == 0 and result["calls"] == 3
    assert asked == ["answer-1", "gate-1", "gate-1.again"]


def test_invalid_writer_checkout_does_not_lose_the_provider_charge(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, "raise AssertionError('unreachable')")
    real = flow.run_agent

    def detach(spec: AgentSpec, *args: Any, **kwargs: Any) -> AgentResult:
        if spec.provider != "codex":
            return real(spec, *args, **kwargs)
        assert spec.cwd is not None and spec.cwd != repo
        sh(spec.cwd, "checkout", "-q", "--detach")
        return AgentResult(spec.agent_id, True, "done", None, cost_usd="0.25", cost_source="cli")

    monkeypatch.setattr(flow, "run_agent", detach)
    code, result = go(tmp_path, capsys, build_spec(repo))
    assert code == 1 and not result["ok"]
    assert result["calls"] == 2 and result["cost_usd"] == "0.25"
    assert saved(result)["spent"]["pending"] == 0 and not saved(result)["claims"]
    assert sh(repo, "symbolic-ref", "HEAD").strip() == "refs/heads/main"


@pytest.mark.parametrize("cut", [1, 10])
def test_nested_plan_keeps_its_slot_and_result_after_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, cut: int
) -> None:
    folder = interrupt_after_settlement(
        tmp_path, monkeypatch, capsys, tree(calls=11, parallel=1), cut
    )
    code, result = resume(tmp_path, capsys, folder)
    assert code == 0 and result["calls"] == 11
    agents = [e["agent"] for e in events(result) if e["kind"] == "agent_started"]
    assert len(agents) == len(set(agents)) == 11


def test_completed_provider_event_recovers_the_pending_charge_and_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    real = flow.run_agent
    checkpoints = []

    def capture(spec: AgentSpec, *args: Any, **kwargs: Any) -> AgentResult:
        checkpoints.append(next((tmp_path / "runs").glob("*/state.json")).read_bytes())
        return real(spec, *args, **kwargs)

    monkeypatch.setattr(flow, "run_agent", capture)
    code, first = go(tmp_path, capsys, judged(calls=2, usd="1"))
    assert code == 0
    folder = Path(first["run_dir"])
    (folder / "state.json").write_bytes(checkpoints[-1])
    path = folder / "events.jsonl"
    log = path.read_bytes().splitlines(keepends=True)
    last = max(e["seq"] for e in events(first) if e["kind"] == "agent_finished")
    path.write_bytes(b"".join(log[:last]))
    code, result = resume(tmp_path, capsys, str(folder))
    assert code == 0 and result["calls"] == 2 and len(checkpoints) == 2
    assert saved(result)["spent"]["unpriced"] == 0
    assert saved(result)["spent"]["pending"] == 0


def test_review_at_its_return_limit_stays_rejected_on_resume(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
    spec = build_spec(repo)
    spec["nodes"][3]["script"] = [refuse("A"), refuse("B"), refuse("C"), SCOPE_APPROVE]
    code, first = go(tmp_path, capsys, spec)
    assert code == 1 and first["calls"] == 7
    taken = saved(first)["walkers"]["b1"]["taken"]
    code, result = resume(tmp_path, capsys, first["run_dir"])
    assert code == 1 and result["calls"] == first["calls"]
    assert result["gates"]["review"] == "fail" and not result["revision"]
    assert saved(result)["walkers"]["b1"]["taken"] == taken


def test_edit_between_commit_and_resume_cannot_change_the_writers_identity(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
    spec = build_spec(repo)
    spec["nodes"][3] = {"id": "review", "kind": "review", "model": "codex", "independent": True}
    write = flow.Engine._write_state

    def persist(self: flow.Engine, data: dict[str, Any]) -> None:
        write(self, data)
        if data.get("commits", {}).get("b1", {}).get("revision"):
            raise RuntimeError("lost after commit")

    with monkeypatch.context() as patch:
        patch.setattr(flow.Engine, "_write_state", persist)
        with pytest.raises(RuntimeError, match="lost after commit"):
            go(tmp_path, capsys, spec)
    folder = next((tmp_path / "runs").glob("*-flow-*"))
    post(folder, "edit", "build", '{"model":"claude"}')
    code, result = resume(tmp_path, capsys, str(folder))
    assert code == 1 and "independent" in result["reason"] and result["calls"] == 2
    assert result["lanes"][0]["built_by"] == ["codex:default"]


def test_a_budget_stop_cannot_turn_a_rejection_into_approval_without_a_repair(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    behaviour = RIGHT_AT_ONCE + '\nwith (work / "progress").open("a") as f: f.write("x")\n'
    install_codex(tmp_path, monkeypatch, behaviour)
    spec = build_spec(repo)
    spec["limits"] = {"cycles": 1, "calls": 7}
    spec["nodes"][3]["script"] = [refuse("missing A"), refuse("missing B"), SCOPE_APPROVE]
    code, first = go(tmp_path, capsys, spec)
    assert code == 3 and first["calls"] == 5
    code, still = resume(tmp_path, capsys, first["run_dir"])
    assert code == 3 and still["calls"] == 5 and saved(still)["spent"]["cycles"] == 1
    code, result = resume(tmp_path, capsys, first["run_dir"], "--limit", "cycles=2")
    assert code == 0 and result["calls"] == 7 and saved(result)["spent"]["cycles"] == 2
    assert sh(repo, "show", f"{result['branch']}:progress") == "xxx"
    assert [s[0] for s in steps(result)] == ["plan", *(["build", "tests", "review"] * 3), "deliver"]
    builder = next(
        e for e in events(result) if e["kind"] == "agent_started" and e["agent"] == "b1.build-3"
    )
    assert "missing B" in builder["task"]


@pytest.mark.parametrize("cut", ["step_finished", "check"])
def test_loss_just_after_a_finished_test_does_not_repeat_the_command(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, cut: str
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
    emit = EventLog.emit

    def interrupt(self: EventLog, agent: str, kind: str, **data: Any) -> dict[str, Any]:
        event = emit(self, agent, kind, **data)
        if kind == cut and data.get("step") == "tests":
            raise RuntimeError("lost after passing the tests")
        return event

    with monkeypatch.context() as patch:
        patch.setattr(EventLog, "emit", interrupt)
        with pytest.raises(RuntimeError, match="lost after passing"):
            go(tmp_path, capsys, reviewed_spec(repo, tmp_path))
    folder = next((tmp_path / "runs").glob("*-flow-*"))
    code, result = resume(tmp_path, capsys, str(folder))
    assert code == 0
    assert len([e for e in events(result) if e["kind"] == "check"]) == 1
    assert [s[0] for s in steps(result)] == ["plan", "build", "tests", "review", "deliver"]
    assert delivery.recorded(folder).revision == result["revision"]


@pytest.mark.parametrize("window", ["after check", "before step event"])
def test_failed_check_recovers_its_feedback_without_retrying_the_command(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, window: str
) -> None:
    install_codex(
        tmp_path,
        monkeypatch,
        """
feedback = prompt.partition('Why the work came back')[2]
(work / 'answer.txt').write_text('right' if 'diagnostic: 1900' in feedback else 'wrong')
""",
    )
    spec = build_spec(repo)
    spec["nodes"][2]["command"] = spec["nodes"][2]["command"].replace(
        "import sys;", "import sys; print('diagnostic: 1900'); print('bad century');"
    )
    emit = EventLog.emit

    def cut(self: EventLog, agent: str, kind: str, **data: Any) -> dict[str, Any]:
        if window == "before step event" and kind == "step_finished" and data["outcome"] == "fail":
            raise RuntimeError("lost the failed check")
        event = emit(self, agent, kind, **data)
        if window == "after check" and kind == "check" and data["status"] == "FAIL":
            raise RuntimeError("lost the failed check")
        return event

    with monkeypatch.context() as patch:
        patch.setattr(EventLog, "emit", cut)
        with pytest.raises(RuntimeError, match="lost the failed check"):
            go(tmp_path, capsys, spec)
    folder = next((tmp_path / "runs").glob("*-flow-*"))
    code, result = resume(tmp_path, capsys, str(folder))
    assert code == 0 and result["calls"] == 4
    assert [e["status"] for e in events(result) if e["kind"] == "check"] == ["FAIL", "PASS"]


def test_a_writer_who_committed_their_own_change_cannot_judge_it_after_resume(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    binary = install_codex(tmp_path, monkeypatch, '(work / "answer.txt").write_text("wrong")')
    claude = binary / "claude"
    claude.write_text(
        f"#!{sys.executable}\n"
        + """
from pathlib import Path
import json, subprocess, sys
sys.stdin.read()
Path("answer.txt").write_text("right")
subprocess.run(["git","-c","user.name=Writer","-c","user.email=w@localhost","commit","-qam","repair"],check=True)
print(json.dumps({"type":"result","result":"repaired","is_error":False,"total_cost_usd":0}))
"""
    )
    claude.chmod(0o700)
    spec = build_spec(repo)
    spec["nodes"][3] = {"id": "review", "kind": "review", "model": "claude", "independent": True}
    spec["nodes"].insert(2, {"id": "other", "kind": "agent", "model": "claude", "access": "write"})
    spec["edges"][1:2] = [{"from": "build", "to": "other"}, {"from": "other", "to": "tests"}]
    folder = interrupt_after_settlement(tmp_path, monkeypatch, capsys, spec, 3)
    code, result = resume(tmp_path, capsys, folder)
    assert code == 1 and "independent" in result["reason"]
    assert result["lanes"][0]["built_by"] == ["codex:default", "claude:default"]
    assert result["calls"] == 3 and result["gates"]["tests"] == "pass"


def test_loss_after_the_terminal_event_never_reopens_a_passed_run(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
    emit = EventLog.emit

    def cut(self: EventLog, agent: str, kind: str, **data: Any) -> dict[str, Any]:
        event = emit(self, agent, kind, **data)
        if kind == "run_finished":
            raise RuntimeError("lost at the end")
        return event

    with monkeypatch.context() as patch:
        patch.setattr(EventLog, "emit", cut)
        with pytest.raises(RuntimeError, match="lost at the end"):
            go(tmp_path, capsys, reviewed_spec(repo, tmp_path))
    folder = next((tmp_path / "runs").glob("*-flow-*"))
    initial = delivery.recorded(folder)
    prior = (folder / "events.jsonl").read_bytes()
    assert cli.main(["flow", "--resume", str(folder)]) == 2
    assert "finished" in capsys.readouterr().err.lower()
    assert (folder / "events.jsonl").read_bytes() == prior
    assert delivery.recorded(folder) == initial


def test_resume_rejects_an_unrecorded_candidate_even_with_the_expected_commit_subject(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
    spec = {**build_spec(repo), "limits": {"calls": 2}}
    code, result = go(tmp_path, capsys, spec)
    assert code == 3
    checkpoint = saved(result)
    assert checkpoint["walkers"]["b1"]["cursor"] == "review"
    folder = Path(result["run_dir"])
    branch = checkpoint["walkers"]["b1"]["branch"]
    sh(repo, "checkout", "-q", branch)
    (repo / "extra.txt").write_text("unreviewed")
    sh(repo, "add", ".")
    sh(repo, "commit", "-q", "-m", "team flow: build, visit 1")
    sh(repo, "checkout", "-q", "main")
    original = (folder / "state.json").read_bytes()
    assert cli.main(["flow", "--resume", str(folder), "--limit", "calls=3"]) == 2
    assert "candidate" in capsys.readouterr().err.lower()
    assert (folder / "state.json").read_bytes() == original
    assert json.loads(original)["spent"]["calls"] == 2
    assert not any(e["kind"] == "run_resumed" for e in read_events(folder / "events.jsonl"))
    assert sh(repo, "show", f"{branch}:extra.txt") == "unreviewed"


@pytest.mark.parametrize("defect", ["command", "calls", "minutes", "cursor", "identity"])
def test_damaged_checkpoint_cannot_change_a_gate_or_restore_an_allowance(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, defect: str
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
    code, first = go(tmp_path, capsys, {**build_spec(repo), "limits": {"calls": 1}})
    assert code == 3 and first["calls"] == 1
    folder = Path(first["run_dir"])
    checkpoint = saved(first)
    if defect == "command":
        checkpoint["spec"]["nodes"][2]["command"] = "true"
    elif defect == "calls":
        checkpoint["spent"]["calls"] = 0
    elif defect == "minutes":
        checkpoint["spec"]["limits"]["minutes"] += 10
    elif defect == "cursor":
        checkpoint["walkers"]["b1"]["cursor"] = "review"
    else:
        checkpoint["run"] = "another"
    (folder / "state.json").write_text(json.dumps(checkpoint))
    prior = events(first)
    assert cli.main(["flow", "--resume", str(folder), "--limit", "calls=3"]) == 2
    assert "checkpoint" in capsys.readouterr().err.lower()
    assert events(first) == prior and saved(first) == checkpoint
