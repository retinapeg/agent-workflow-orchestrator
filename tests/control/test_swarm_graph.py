import json

import pytest

from agent_arena.control.store import Conflict
from agent_arena.control.swarm import GraphLedger, digest

MACHINES = [{"host": None, "capacity": 3, "providers": ["offline", "claude", "codex"]}]
AGENT = ("offline", "independent_solver")


@pytest.fixture
def ledger(tmp_path):
    return GraphLedger(tmp_path / "state")


def start(ledger, agents=None, **kwargs):
    graph = ledger.submit(
        "What is six times seven?", agents or [AGENT], answer_sha256=digest("42"), **kwargs
    )
    ledger.activate(graph["id"])
    return graph["id"]


def reply(answer="41", proposals=()):
    return dict(
        status="completed",
        model="scripted-v1",
        error=None,
        text=json.dumps(dict(answer=answer, proposals=list(proposals), evidence=[])),
        usage=dict(input_tokens=None, output_tokens=None, total_tokens=None),
    )


def finish(ledger, run, claim, response):
    return ledger.finish(run, claim["attempt_id"], claim["lease"], response)


def test_recursive_proposal_fencing_and_scope(ledger):
    run = start(ledger, allow_delegation=True, max_depth=4)
    root = ledger.claim(run, MACHINES)
    assert digest("42") not in root["prompt"]
    assert json.loads(root["prompt"])["inputs"] == []
    assert not ledger.finish(run, root["attempt_id"], "wrong", reply())
    assert finish(ledger, run, root, reply(proposals=["Which units?", "Which units?"]))
    assert not finish(ledger, run, root, reply(proposals=["Run a new graph?"]))
    child = ledger.claim(run, MACHINES)
    assert json.loads(child["prompt"])["task"] == "Which units?"
    assert finish(ledger, run, child, reply(proposals=["What is the scale?"]))
    grandchild = ledger.claim(run, MACHINES)
    finish(ledger, run, grandchild, reply(proposals=["Another question?"]))
    join = ledger.claim(run, MACHINES)
    assert len(json.loads(join["prompt"])["inputs"]) == 3
    assert finish(ledger, run, join, reply("42"))
    exported = ledger.export(run)
    assert exported["graph"]["state"] == "verified"
    assert len(exported["attempts"]) == 4
    assert root["lease"] not in json.dumps(exported)
    assert [e["reason"] for e in exported["events"] if e["kind"] == "swarm.proposal_declined"] == [
        "depth limit"
    ]


def test_crash_recovery_fences_expired_lease_and_retains_sibling(ledger):
    run = start(ledger, agents=[AGENT, AGENT])
    one, lost = [ledger.claim(run, MACHINES) for _ in range(2)]
    finish(ledger, run, one, reply("42"))
    with ledger.transaction() as db:
        db.execute("UPDATE swarm_attempts SET exclusive_until=0 WHERE id=?", (lost["attempt_id"],))
    reopened = GraphLedger(ledger.home)
    reopened.maintain(run)
    replacement = reopened.claim(run, MACHINES)
    assert replacement["node"] == lost["node"] and replacement["attempt_id"] != lost["attempt_id"]
    assert not finish(reopened, run, lost, reply("stale"))
    finish(reopened, run, replacement, reply())
    join = reopened.claim(run, MACHINES)
    finish(reopened, run, join, reply("wrong join"))
    g = reopened.get(run)
    assert g["state"] == "verified" and g["final"] == one["node"]
    assert g["calls"] == 4
    assert len(reopened.export(run)["attempts"]) == 4


def test_dependency_versus_independent_cancellation(ledger):
    run = start(ledger, agents=[AGENT, AGENT])
    one = ledger.claim(run, MACHINES)
    sibling = ledger.claim(run, MACHINES)
    ledger.control(run, "cancel", one["node"])
    assert finish(ledger, run, one, reply("late answer"))
    assert finish(ledger, run, sibling, reply("42"))
    g = ledger.maintain(run)
    assert g["state"] == "cancelled"
    assert [n["state"] for n in g["nodes"]] == ["cancelled", "done", "cancelled"]


def test_deterministic_caps_across_hosts_and_providers(ledger):
    run = start(
        ledger,
        agents=[AGENT] * 3 + [("codex", "researcher")],
        parallel=2,
        machine_limit=1,
        provider_limit=1,
    )
    machines = MACHINES + [{**MACHINES[0], "host": "air"}]
    a, b = [ledger.claim(run, machines) for _ in range(2)]
    assert {a["host"], b["host"]} == {None, "air"}
    assert {a["provider"], b["provider"]} == {"offline", "codex"}
    assert ledger.claim(run, machines) is None


@pytest.mark.parametrize("case", ["max_rounds", "max_agents", "max_depth"])
def test_refinement_budget_stops_without_extra_dispatch(ledger, case):
    args = {case: 0 if case == "max_rounds" else 1}
    run = start(ledger, **args)
    finish(ledger, run, ledger.claim(run, MACHINES), reply())
    assert ledger.get(run)["state"] == "failed"
    assert ledger.get(run)["calls"] == 1
    assert ledger.claim(run, MACHINES) is None


def test_invalid_contract_does_not_mutate_graph_or_spawn(ledger):
    run = start(ledger, allow_delegation=True)
    response = reply()
    response["text"] = '{"answer":"42","proposals":[],"evidence":[],"answer":"7"}'
    finish(ledger, run, ledger.claim(run, MACHINES), response)
    assert ledger.get(run)["state"] == "failed"
    assert len(ledger.get(run)["nodes"]) == 2
    assert not ledger.get(run)["verification"]


def test_ambiguous_remote_result_quarantines_capacity(ledger):
    run = start(ledger)
    remote = [{**MACHINES[0], "host": "air"}]
    first = ledger.claim(run, remote)
    finish(ledger, run, first, dict(status="failed", error="transport_unavailable", usage=None))
    assert ledger.get(run)["nodes"][0]["state"] == "pending"
    assert ledger.claim(run, remote) is None
    assert ledger.other_leases("different_run")
    assert ledger.resources(run)["total_tokens"] is None


def test_rate_limit_opens_circuit_without_provider_substitution(ledger):
    run = start(ledger)
    claim = ledger.claim(run, MACHINES)
    finish(ledger, run, claim, dict(status="failed", error="rate_limited", usage=None))
    assert ledger.get(run)["state"] == "paused"
    assert ledger.resources(run)["circuits"][0]["provider"] == "offline"
    ledger.control(run, "resume")
    ledger.activate(run)
    assert ledger.claim(run, MACHINES) is None
    assert ledger.get(run)["state"] == "paused"
    assert ledger.confirm_quota_reset("offline")["cleared"] == 1
    ledger.control(run, "resume")
    ledger.activate(run)
    assert ledger.claim(run, MACHINES)["provider"] == "offline"


def test_submission_conflict_and_illegal_budget(ledger):
    one = ledger.submit("public math", [AGENT], key="same")
    assert ledger.submit("public math", [AGENT], key="same")["id"] == one["id"]
    with pytest.raises(Conflict):
        ledger.submit("different", [AGENT], key="same")
    with pytest.raises(ValueError):
        ledger.submit("public math", [AGENT], max_rounds=4)
    with pytest.raises(ValueError):
        ledger.submit("SECRET_KEY=testing123", [AGENT])
    assert len(ledger.graphs()) == 1


def test_dated_price_table_is_frozen_and_cash_remains_unknown(ledger, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    table = tmp_path / "pricing.toml"
    table.write_text(
        'version="test"\n[models.fixture]\nsource="fixture"\nretrieved="2026-11-27"\n'
        'input_per_mtok=1\ncache_read_per_mtok=0.5\noutput_per_mtok=2\nreasoning="included_in_output"\n'
    )
    run = start(ledger, agents=[("codex", "researcher")])
    table.write_text("")
    result = reply("42")
    result.update(
        model="fixture",
        usage={
            "input_tokens": 100,
            "cached_input_tokens": 20,
            "output_tokens": 10,
            "total_tokens": 110,
        },
    )
    finish(ledger, run, ledger.claim(run, MACHINES), result)
    resources = ledger.resources(run)
    assert float(resources["api_equivalent_usd"]) == pytest.approx(0.00011)
    assert resources["cash_expenditure_usd"] is None
    assert resources["total_tokens"] == 110


def test_adaptive_allocation_and_independence(ledger):
    arms = [AGENT, ("codex", "independent_solver")]
    easy = start(ledger, agents=arms, adaptive=True, synthesiser="claude")
    finish(ledger, easy, ledger.claim(easy, MACHINES), reply("42"))
    assert ledger.get(easy)["calls"] == 1 and ledger.get(easy)["state"] == "verified"

    hard = start(ledger, agents=arms, adaptive=True, synthesiser="claude", repair_critic="codex")
    finish(ledger, hard, ledger.claim(hard, MACHINES), reply("wrong"))
    alternate = ledger.claim(hard, MACHINES)
    assert alternate["provider"] == "codex" and not json.loads(alternate["prompt"])["inputs"]
    finish(ledger, hard, alternate, reply("41"))
    join = ledger.claim(hard, MACHINES)
    assert join["provider"] == "claude" and len(json.loads(join["prompt"])["inputs"]) == 2
    finish(ledger, hard, join, reply("40"))
    critic = ledger.claim(hard, MACHINES)
    assert critic["provider"] == "codex" and json.loads(critic["prompt"])["role"] == "critic"
    finish(ledger, hard, critic, reply("Check multiplication"))
    finish(ledger, hard, ledger.claim(hard, MACHINES), reply("42"))
    assert ledger.get(hard)["calls"] == 5 and ledger.get(hard)["state"] == "verified"
