"""Spend, interruption and recursion with local replies. Never open a provider session."""

# ruff: noqa: F811  (fixtures used by name)
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from agent_arena import agents, flow
from agent_arena.agents import AgentResult, AgentSpec, claude_argv
from agent_arena.errors import ArenaError

from .test_flow import (  # noqa: F401
    APPROVE,
    RIGHT_AT_ONCE,
    answer,
    build_spec,
    events,
    go,
    install_codex,
    no_prices,
    repo,
    resume,
    sh,
)


def saved(result: dict[str, Any]) -> dict[str, Any]:
    return json.loads((Path(result["run_dir"]) / "state.json").read_text())


def judged(**limits: Any) -> dict[str, Any]:
    return {
        "task": "q",
        "nodes": [
            answer("42"),
            {"id": "gate", "kind": "verify", "model": "scripted", "script": [APPROVE]},
        ],
        "edges": [{"from": "answer", "to": "gate"}],
        "limits": limits,
    }


@pytest.mark.parametrize("amount", [0, -1, "Infinity", "NaN", "sNaN", True, "not a number"])
def test_invalid_dollar_limit_never_reaches_a_provider(amount: Any) -> None:
    with pytest.raises(ArenaError, match="usd"):
        flow.validate(judged(usd=amount))


def test_unpriceable_later_step_refused_before_the_first_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, "raise AssertionError('unreachable')")
    spec = judged(usd=1)
    spec["nodes"][1] = {"id": "gate", "kind": "verify", "model": "codex:unpriced"}
    code, result = go(tmp_path, capsys, spec)
    assert code == 3 and result["state"] == "out of budget"
    assert "codex:unpriced" in result["reason"] and result["calls"] == 0
    assert not any(e["kind"] == "agent_started" for e in events(result))


@pytest.mark.parametrize(
    "cost,note",
    [(None, None), ("NaN", None), ("-1", None), ("Infinity", None), ("0.1", "assumed rate")],
)
def test_missing_or_invalid_cost_on_a_passing_final_gate_survives_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, cost: str | None, note: str | None
) -> None:
    real = flow.run_agent

    def priced(spec: AgentSpec, *args: Any, **kwargs: Any) -> AgentResult:
        if spec.agent_id.startswith("gate"):
            return AgentResult(
                spec.agent_id, True, APPROVE, None, [{}], cost, "cli", cost_note=note
            )
        return real(spec, *args, **kwargs)

    monkeypatch.setattr(flow, "run_agent", priced)
    code, result = go(tmp_path, capsys, judged(usd=1))
    assert code == 3 and result["state"] == "out of budget" and not result["ok"]
    assert result["gates"] == {"gate": "pass"} and result["cost_usd"] is None
    assert saved(result)["spent"]["unpriced"] == 1
    code, again = resume(tmp_path, capsys, result["run_dir"], "--limit", "usd=1000")
    assert code == 3 and "unknown cost" in again["reason"].lower() and again["calls"] == 2


@pytest.mark.parametrize("source", [None, "estimate", "table"])
def test_an_amount_without_verified_provenance_stops_the_next_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, source: str | None
) -> None:
    def unconfirmed(spec: AgentSpec, *args: Any, **kwargs: Any) -> AgentResult:
        return AgentResult(spec.agent_id, True, "42", None, [{}], "0", source)

    monkeypatch.setattr(flow, "run_agent", unconfirmed)
    code, result = go(tmp_path, capsys, judged(usd=1))
    assert code == 3 and result["calls"] == 1
    assert "unknown cost" in result["reason"].lower()


def test_a_finished_gate_cannot_hide_an_overrun_or_charge_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    budgets = []

    def priced(spec: AgentSpec, *args: Any, **kwargs: Any) -> AgentResult:
        budgets.append(spec.remaining_usd)
        return AgentResult(spec.agent_id, True, APPROVE, None, cost_usd="0.30", cost_source="cli")

    monkeypatch.setattr(flow, "run_agent", priced)
    code, result = go(tmp_path, capsys, judged(usd="0.50", calls=2))
    assert code == 3 and "exceeded" in result["reason"] and result["cost_usd"] == "0.60"
    assert resume(tmp_path, capsys, result["run_dir"])[0] == 3
    assert resume(tmp_path, capsys, result["run_dir"], "--limit", "usd=0.60")[0] == 0
    assert budgets == ["0.50", "0.20"]


def test_a_crash_after_claim_keeps_the_call_and_unknown_charge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    checkpoint = []
    real = flow.run_agent

    def capture(spec: AgentSpec, *args: Any, **kwargs: Any) -> AgentResult:
        path = next((tmp_path / "runs").glob("*/state.json"))
        checkpoint.append(json.loads(path.read_text()))
        return real(spec, *args, **kwargs)

    monkeypatch.setattr(flow, "run_agent", capture)
    code, result = go(tmp_path, capsys, judged(calls=1, usd=1))
    assert code == 3 and len(checkpoint) == 1
    before = checkpoint[0]
    assert before["spent"]["calls"] == before["spent"]["pending"] == 1
    assert before["walkers"][""]["visits"] == {}
    path = Path(result["run_dir"]) / "state.json"
    path.write_text(json.dumps(before))
    code, again = resume(tmp_path, capsys, result["run_dir"], "--limit", "calls=5")
    assert code == 3 and "unknown cost" in again["reason"] and len(checkpoint) == 1
    assert saved(again)["spent"]["pending"] == 0 and saved(again)["spent"]["unpriced"] == 1


def test_unreported_model_cannot_be_promoted_to_known_cost_by_later_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    def estimate(spec: AgentSpec, *args: Any, **kwargs: Any) -> AgentResult:
        return AgentResult(
            spec.agent_id, True, "42", None, [{"model_source": "declared"}], "0.01", "table"
        )

    monkeypatch.setattr(flow, "run_agent", estimate)
    code, result = go(tmp_path, capsys, judged(calls=1))
    assert code == 3
    code, again = resume(
        tmp_path, capsys, result["run_dir"], "--limit", "calls=3", "--limit", "usd=1"
    )
    assert code == 3 and "unknown cost" in again["reason"] and again["calls"] == 1


@pytest.mark.parametrize("model_event", ["missing", "tool", "reported", "conflicting"])
def test_only_confirmed_codex_identity_can_fund_the_next_step_under_a_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, model_event: str
) -> None:
    # A complete token estimate for an explicit model still needs a served model.
    model = "gpt-6.2-sol"
    stream: list[dict[str, Any]] = []
    if model_event in ("reported", "conflicting"):
        stream.append({"type": "thread.started", "session": {"model": model}})
    if model_event == "tool":
        stream.append({"type": "item.completed", "item": {"type": "mcp_tool_call", "model": model}})
    if model_event == "conflicting":
        stream.append({"type": "turn.started", "model": "gpt-6.2-astra"})
    stream.extend(
        [
            {"type": "item.completed", "item": {"type": "agent_message", "text": "42"}},
            {
                "type": "turn.completed",
                "usage": {
                    "input_tokens": 107609,
                    "cached_input_tokens": 102934,
                    "cache_write_input_tokens": 0,
                    "output_tokens": 532,
                    "reasoning_output_tokens": 31,
                },
            },
        ]
    )
    install_codex(
        tmp_path, monkeypatch, f"for event in {stream!r}: print(json.dumps(event))\nsys.exit(0)"
    )
    spec = judged(usd=2, calls=2)
    spec["nodes"][0] = {"id": "answer", "kind": "agent", "model": "codex:" + model}
    rates = str(Path(flow.__file__).with_name("prices.toml"))
    code, result = go(tmp_path, capsys, spec, "--pricing", rates)
    first = next(e for e in events(result) if e["kind"] == "agent_finished")
    assert first["ok"] and first["cost_usd"] == "0.0249634"
    if model_event == "reported":
        assert code == 0 and result["calls"] == 2 and result["cost_usd"] == "0.0249634"
        return
    assert first["calls"][0]["model_source"] == "declared"
    assert code == 3 and result["calls"] == 1 and result["cost_usd"] is None
    assert "Codex" in result["reason"] and "estimate" in result["reason"]
    assert not result["resumable"] and saved(result)["spent"]["unpriced"] == 1
    code, again = resume(tmp_path, capsys, result["run_dir"], "--limit", "usd=10")
    assert code == 3 and again["calls"] == 1 and not again["resumable"]


def test_retry_spends_its_own_slot_and_claude_gets_the_remaining_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    attempts = []

    def fail(spec: AgentSpec, *args: Any, **kwargs: Any) -> AgentResult:
        attempts.append((spec.agent_id, spec.remaining_usd))
        return AgentResult(spec.agent_id, False, "", "network", cost_usd="0.01", cost_source="cli")

    monkeypatch.setattr(flow, "run_agent", fail)
    code, result = go(tmp_path, capsys, judged(usd="0.02", retries=3))
    assert code == 3 and attempts == [("answer-1", "0.02"), ("answer-1.try2", "0.01")]
    assert saved(result)["spent"]["pending"] == 0
    argv = claude_argv(AgentSpec("a", "claude", "haiku", "q", remaining_usd="0.01"))
    assert argv[argv.index("--max-budget-usd") + 1] == "0.01"


def tree(**limits: Any) -> dict[str, Any]:
    return {
        "task": "q",
        "limits": limits,
        "nodes": [
            {
                "id": "team",
                "kind": "swarm",
                "model": "scripted",
                "workers": ["scripted"],
                "layers": [1, 2, 4],
            },
            {"id": "gate", "kind": "verify", "model": "scripted", "script": [APPROVE]},
        ],
        "edges": [{"from": "team", "to": "gate"}],
    }


def test_a_recursive_step_counts_every_plan_member_and_synthesis(
    tmp_path: Path, capsys: Any
) -> None:
    code, result = go(tmp_path, capsys, tree(calls=9))
    assert code == 3 and result["calls"] == 0 and "10 agent calls" in result["reason"]
    code, result = go(tmp_path, capsys, tree(calls=11))
    assert code == 0 and result["calls"] == 11
    parents = {e["agent"]: e["parent"] for e in events(result) if e["kind"] == "agent_started"}
    assert parents["team-1.1.1"] == "team-1.1" and parents["team-1.2.2"] == "team-1.2"
    assert parents["team-1.2:plan"] == "team-1.2" and parents["team-1.2"] == "team-1"


@pytest.mark.parametrize("layers", [[], [1], [2, 2], [1, 3, 2], [1, False], [1, 64, 64], [1] * 9])
def test_malformed_or_unbounded_trees_are_refused(layers: list[Any]) -> None:
    spec = tree()
    spec["nodes"][0]["layers"] = layers
    with pytest.raises(ArenaError):
        flow.validate(spec)


def test_hard_budget_serializes_nested_work_and_stops_at_first_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    active = maximum = 0
    lock = threading.Lock()
    dispatched = []

    def measured(spec: AgentSpec, *args: Any, **kwargs: Any) -> AgentResult:
        nonlocal active, maximum
        with lock:
            active += 1
            maximum = max(active, maximum)
            dispatched.append(spec.agent_id)
            counter = len(dispatched)
        time.sleep(0.02)
        with lock:
            active -= 1
        return AgentResult(
            spec.agent_id,
            True,
            '["one","two"]',
            None,
            [{}],
            None if counter == 4 else "0.01",
            "cli",
        )

    monkeypatch.setattr(flow, "run_agent", measured)
    code, result = go(tmp_path, capsys, tree(usd=1, parallel=8))
    assert code == 3 and maximum == 1 and len(dispatched) == result["calls"] == 4
    assert "unknown cost" in result["reason"].lower()


def test_a_sibling_checkpoint_keeps_the_last_finished_visit(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
    waiting = threading.Event()
    allow = threading.Event()
    snapshots = []
    real_step = flow.Engine._step
    real_save = flow.Engine._write_state

    def step(engine: flow.Engine, w: flow.Walker, node: Any) -> tuple[str, str]:
        if node.kind == "build" and w.lane == "b2":
            assert waiting.wait(15)
        result = real_step(engine, w, node)
        if node.kind == "build" and w.lane == "b1":
            waiting.set()
            assert allow.wait(15)
        return result

    def save(engine: flow.Engine, data: dict[str, Any]) -> None:
        real_save(engine, data)
        second = data["walkers"].get("b2", {})
        if waiting.is_set() and not allow.is_set() and second.get("cursor") == "tests":
            snapshots.append(data["walkers"]["b1"])
            allow.set()

    monkeypatch.setattr(flow.Engine, "_step", step)
    monkeypatch.setattr(flow.Engine, "_write_state", save)
    code, _ = go(tmp_path, capsys, build_spec(repo, takes=2))
    assert code == 0 and len(snapshots) == 1
    assert snapshots[0]["cursor"] == "build" and snapshots[0]["builds"] == 0
    assert "build" not in snapshots[0]["visits"]


@pytest.mark.parametrize("failed_step", ["answer", "gate"])
def test_expired_sign_in_is_not_retried_or_reported_as_a_bad_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, failed_step: str
) -> None:
    original = flow.run_agent
    refused = []

    def dispatch(spec: AgentSpec, *args: Any, **kwargs: Any) -> AgentResult:
        if spec.agent_id.startswith(failed_step):
            refused.append(spec.agent_id)
            return AgentResult(spec.agent_id, False, "", flow.CLAUDE_SIGN_IN)
        return original(spec, *args, **kwargs)

    monkeypatch.setattr(flow, "run_agent", dispatch)
    _, result = go(tmp_path, capsys, judged(retries=4))
    assert len(refused) == 1
    assert not result["ok"] and "claude auth login" in result["reason"]


def test_sign_in_failure_blocks_recursive_fan_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    def refused(spec: AgentSpec, *args: Any, **kwargs: Any) -> AgentResult:
        return AgentResult(spec.agent_id, False, "", flow.CLAUDE_SIGN_IN)

    monkeypatch.setattr(flow, "run_agent", refused)
    spec = tree(retries=4, parallel=1)
    spec["nodes"][0].update(model="claude:fixture", workers=["claude:fixture"])
    _, result = go(tmp_path, capsys, spec)
    assert result["state"] == "failed" and result["calls"] == 1
    assert flow.CLAUDE_SIGN_IN in result["reason"]
    assert saved(result)["spent"]["unpriced"] == 1
    assert saved(result)["spent"]["sign_in_required"] is True


def test_quota_refusal_pauses_before_retry_or_swarm_fan_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    def refused(spec: AgentSpec, *args: Any, **kwargs: Any) -> AgentResult:
        return AgentResult(spec.agent_id, False, "", "Codex reported: usage limit reached")

    monkeypatch.setattr(flow, "run_agent", refused)
    for spec in (tree(retries=4), judged(retries=4)):
        code, result = go(tmp_path, capsys, spec)
        assert code == 3 and result["calls"] == 1 and "usage limit" in result["reason"]
        assert saved(result)["spent"]["quota_pause"] == result["reason"]
        assert any(e.get("warning") == "quota" for e in events(result))


def test_unknown_process_identity_keeps_the_ledger_and_refuses_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "children.json"
    path.write_text('{"94":""}')
    monkeypatch.setattr(flow, "_born", lambda pid: "")
    signals = []
    monkeypatch.setattr(flow.os, "killpg", lambda pid, action: signals.append(action))
    with pytest.raises(ArenaError, match="cannot confirm"):
        flow.Ledger(path).stop_strays()
    assert signals and set(signals) == {0} and json.loads(path.read_text()) == {"94": ""}


def test_dated_prices_are_frozen_across_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    prices = tmp_path / "rates.toml"

    def write_table(rate: int) -> None:
        prices.write_text(
            f'[models.x]\nsource="fixture"\nretrieved="2026-12-01"\ninput_per_mtok={rate}\noutput_per_mtok=1\n'
        )

    write_table(2)
    seen = []

    def rate(spec: AgentSpec, *args: Any, **kwargs: Any) -> AgentResult:
        seen.append(kwargs["prices"].models["x"]["input_per_mtok"])
        return AgentResult(
            spec.agent_id, True, APPROVE, None, [{"model_source": "reported"}], "0.1", "table"
        )

    monkeypatch.setattr(flow, "run_agent", rate)
    code, first = go(tmp_path, capsys, judged(calls=1, usd=1), "--pricing", str(prices))
    assert code == 3 and saved(first)["pricing"]["sha256"]
    write_table(500)
    code, second = resume(
        tmp_path, capsys, first["run_dir"], "--limit", "calls=2", "--pricing", str(prices)
    )
    assert code == 0 and seen == [2, 2] and second["cost_usd"] == "0.2"


def test_five_dollar_ceiling_across_nested_calls_simulated_time_and_save_reopen_resume(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """Exercise $5 ceiling across nested swarm calls, 8-hour/12-call/1-cycle/0-retry configuration,
    save/reopen/start/resume parity, simulated clock deadline, and crash recovery.
    """
    from agent_arena import workflows

    root = tmp_path / "runs"
    # 1. Save, reopen, start and resume match 8h (480m), 12 calls, 1 cycle, 0 retries.
    configured = {
        "name": "eight-hour-build",
        "overnight": True,
        "context": "none",
        "protect": ["tests/*"],
        "limits": {
            "minutes": 480,
            "calls": 12,
            "parallel": 2,
            "rounds": 2,
            "cycles": 1,
            "retries": 0,
            "usd": "5.00",
        },
        "nodes": [
            {
                "id": "team",
                "kind": "swarm",
                "model": "scripted",
                "workers": ["scripted", "scripted"],
                "layers": [1, 2],
            },
            {"id": "gate", "kind": "verify", "model": "scripted", "script": [APPROVE]},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [
            {"from": "team", "to": "gate"},
            {"from": "gate", "to": "deliver", "when": "approved"},
            {"from": "gate", "to": "team", "when": "refused", "max": 1},
        ],
    }
    workflows.save(root, "eight-hour-build", configured)
    reopened = workflows.find(root, "eight-hour-build")
    assert reopened is not None
    assert reopened["limits"] == {
        "minutes": 480,
        "calls": 12,
        "parallel": 2,
        "rounds": 2,
        "cycles": 1,
        "retries": 0,
        "usd": "5.00",
    }
    assert (
        reopened["context"] == "none"
        and reopened["protect"] == ["tests/*"]
        and reopened["overnight"] is True
    )

    # 2. Exercise $5 ceiling across nested swarm calls (plan + 2 leaves + synthesis = 4 calls):
    # each call costs $1.50 -> after call 4 ($6.00 > $5.00), gate is refused before dispatch!
    seen_remaining: list[str | None] = []

    # Keep the real dispatch journal so each priced reply is bound to its call.
    def nested_priced(spec: AgentSpec, *args: Any, **kwargs: Any) -> agents._Outcome:
        seen_remaining.append(spec.remaining_usd)
        reply = (
            '{"subtasks": ["part 1", "part 2"]}'
            if spec.agent_id.endswith(":plan")
            else "FINAL ANSWER: 42"
        )
        return agents._Outcome(text=reply, calls=[{}], cli_cost="1.50")

    monkeypatch.setitem(agents._HANDLERS, "scripted", nested_priced)
    code, result = go(tmp_path, capsys, {**reopened, "task": "Compute 6 * 7"})
    assert code == 3 and result["state"] == "out of budget"
    assert result["calls"] == 4 and result["cost_usd"] == "6.00"
    assert seen_remaining == ["5.00", "3.50", "2.00", "0.50"]

    # Raise ceiling on resume and confirm saved limits/context/protect persist!
    monkeypatch.setitem(
        agents._HANDLERS,
        "scripted",
        lambda *a, **kw: agents._Outcome(text=APPROVE, calls=[{}], cli_cost="0.25"),
    )
    code, resumed = resume(tmp_path, capsys, result["run_dir"], "--limit", "usd=7.00")
    assert code == 0 and resumed["state"] == "passed" and resumed["cost_usd"] == "6.25"
    assert [e["cost_usd"] for e in events(resumed) if e["kind"] == "agent_finished"] == [
        "1.50",
        "1.50",
        "1.50",
        "1.50",
        "0.25",
    ]
    final_ckpt = saved(resumed)
    assert final_ckpt["spec"]["limits"]["minutes"] == 480
    assert final_ckpt["spec"]["limits"]["calls"] == 12
    assert final_ckpt["spec"]["limits"]["cycles"] == 1
    assert final_ckpt["spec"]["limits"]["retries"] == 0
    assert final_ckpt["spec"]["context"] == "none"
    assert final_ckpt["spec"]["protect"] == ["tests/*"]

    # 3. Simulated 8-hour clock exhaustion stops before dispatching the next step.
    fake_clock = [1000.0]
    monkeypatch.setattr(flow.time, "monotonic", lambda: fake_clock[0])

    def advance_eight_hours(spec: AgentSpec, *args: Any, **kwargs: Any) -> AgentResult:
        fake_clock[0] += 480 * 60 + 5
        return AgentResult(spec.agent_id, True, "42", None, [{}], "0.10", "cli")

    monkeypatch.setattr(flow, "run_agent", advance_eight_hours)
    code, timed_out = go(tmp_path, capsys, judged(minutes=480, calls=12, usd="5.00"))
    assert code == 3 and timed_out["state"] == "out of budget"
    assert "480 minutes" in timed_out["reason"] and timed_out["calls"] == 1
