"""Exercise automatic team recovery without starting an external provider."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from agent_arena import flow, intent, team_recovery, workflow
from agent_arena.errors import ArenaError
from agent_arena.verification import Observation, compare

# ruff: noqa: F811
from .test_flow import PY, events, go, install_codex, no_prices, repo, resume, sh  # noqa: F401

pytestmark = pytest.mark.usefixtures("no_prices")
GOAL = "Use a team of agents to get this project working and tested."
FABLE = "claude:claude-fable-5-2"
ASTRA = "codex:gpt-6.3-astra"


def propose(source: Path, text: str = GOAL, *, models: list[str] | None = None) -> dict[str, Any]:
    return intent.resolve(
        source.parent,
        {
            "text": text,
            "conversational": True,
            "draft": {"repo": str(source), "checks": [f"tests={PY} -m pytest -q"]},
            "models": models or ["claude:sonnet", ASTRA, FABLE],
        },
    )


@pytest.mark.parametrize("strong", [FABLE, ASTRA])
def test_approved_team_previews_exact_planner_and_one_bounded_recovery(
    repo: Path,
    strong: str,
    offline_cli: None,
) -> None:
    models = ["claude:sonnet", ASTRA] + ([FABLE] if strong == FABLE else [])
    proposal = propose(repo, models=models)
    assert proposal["intent"] == "engineering"
    spec = proposal["spec"]
    assert spec["task"] == GOAL
    assert spec["limits"]["calls"] == 7
    assert spec["limits"]["cycles"] == 1 and spec["limits"]["retries"] == 0
    checked = workflow.validate(spec)
    assert checked.nodes["plan"].model == checked.nodes["recover"].model == tuple(strong.split(":"))
    assert checked.nodes["build"].adaptive
    assert checked.nodes["recover"].recovery
    assert checked.nodes["review"].independent
    assert checked.nodes["repair"].model == checked.nodes["build"].model
    assert checked.bounds["repair>tests:pass"] is None
    assert {k: v for k, v in checked.bounds.items() if v} == {
        "tests>recover:fail": 1,
        "review>recover:fail": 1,
    }
    assert not list(repo.parent.glob("*/events.jsonl"))


def test_recovery_cannot_grow_explicit_limits_or_drop_verification(
    repo: Path, offline_cli: None
) -> None:
    for extra in (" Limit to four calls.", " No repairs."):
        spec = propose(repo, GOAL + extra)["spec"]
        assert spec["limits"]["calls"] == 4
        assert not any(n.get("recovery") for n in spec["nodes"])
    spec = propose(repo)["spec"]
    for source, target in [("repair", "review"), ("recover", "deliver"), ("tests", "deliver")]:
        modified = copy.deepcopy(spec)
        next(e for e in modified["edges"] if e["from"] == source)["to"] = target
        with pytest.raises(ArenaError):
            workflow.validate(modified)
    for value in ("false", 1):
        modified = copy.deepcopy(spec)
        modified["nodes"][1]["adaptive"] = value
        with pytest.raises(ArenaError):
            workflow.validate(modified)


PARTS = [
    {"id": "core", "task": "Fix the calculation", "files": ["core.py"]},
    {"id": "client", "task": "Add a public client", "files": ["client.py"], "depends_on": ["core"]},
]
PLAN = {"parts": PARTS, "fixes": {"tests": "core.py"}}
FIX = {
    "action": "repair",
    "reason": "wrong constant",
    "task": "Correct the calculation",
    "files": ["core.py"],
}


def sample(repo: Path, *, value: int = 0) -> None:
    (repo / "core.py").write_text(f"def value(): return {value}\n")
    (repo / "tests/test_it.py").write_text(
        "from core import value\ndef test_it():\n    assert value() == 2\n"
    )
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", "exercise")


def team(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    plan: dict[str, Any] = PLAN,
    recovery: dict[str, Any] = FIX,
    initial: int = 0,
    repair: int = 2,
    extra: str = "",
    reject: bool = False,
) -> None:
    directory = install_codex(
        tmp_path,
        monkeypatch,
        f"""
if "## One approved repair on the merged candidate" in prompt:
    (work / "core.py").write_text("def value(): return {repair} # repaired\\n")
    {extra}
elif "Fix the calculation" in prompt.split("## Your part")[1]:
    (work / "core.py").write_text("def value(): return {initial} # first\\n")
    reply = "Core interface available"
else:
    assert "Dependency commits" in prompt and "Core interface available" in prompt
    (work / "client.py").write_text("from core import value\\n")
""",
    )
    script = directory / "claude"
    script.write_text(f"""#!{PY}
import sys,json
if "--help" in sys.argv:
    print("--model")
    sys.exit(0)
task = sys.stdin.read()
if "read-only recovery planner" in task:
    assert "## Why it came back" in task and "## Only eligible repair files" in task
    reply = {recovery!r}
elif "## Scope check" in task:
    assert "scope_ok" in task and "## Stage checks on" in task
    ok = not {reject!r} or "# repaired" in task
    reply = {{"approved":ok, "scope_ok":True, "findings":[] if ok else ["Correct the calculation"]}}
else:
    reply = {plan!r}
print(json.dumps({{"type":"result", "result":json.dumps(reply), "is_error":False}}))
""")
    script.chmod(0o700)


@pytest.mark.parametrize("mode", ["target", "regression", "one", "review"])
def test_team_recovers_entire_candidate_then_rechecks_and_reviews(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    mode: str,
) -> None:
    sample(repo, value=2 if mode in ("regression", "review") else 0)
    plan = {**PLAN, "parts": PARTS[:1]} if mode == "one" else PLAN
    team(
        tmp_path,
        monkeypatch,
        plan=plan,
        initial=2 if mode == "review" else 0,
        reject=mode == "review",
    )
    spec = propose(repo)["spec"]
    code, result = go(tmp_path, capsys, spec)
    assert code == 0 and result["winner"] == "m", result["reason"]
    assert result["calls"] == 6 - (mode == "one") + (mode == "review")
    assert result["independent"] == {"m.review": True}
    calls = [e for e in events(result) if e["kind"] == "agent_started"]
    checks = [e for e in events(result) if e["kind"] == "check" and e.get("lane") == "m"]
    assert [c["status"] for c in checks] == ["PASS" if mode == "review" else "FAIL", "PASS"]
    assert bool(checks[0].get("targeted_failure")) == (mode in ("target", "one"))
    assert checks[0]["revision"] != checks[1]["revision"] == result["revision"]
    assert [c["agent"] for c in calls[-3:]] == [
        "m.recover-1",
        "m.repair-1",
        "m.review-2" if mode == "review" else "m.review-1",
    ]
    assert checks[0]["revision"] in calls[-3]["task"]
    assert calls[-3]["model"] == "claude-fable-5-2"
    assert "team_send" not in calls[-2]["system"]
    assert ("team_send" in calls[1]["system"]) == (mode != "one")
    assert result["revision"] in calls[-1]["task"]
    assert "repaired" in sh(repo, "show", result["revision"] + ":core.py")
    assert "repaired" not in (repo / "core.py").read_text()


@pytest.mark.parametrize(
    "plan",
    [
        {"blocked": "Only the owner may implement the missing functions."},
        {
            "parts": [{"task": "Verify failures", "files": ["tests/test_new.py"]}],
            "fixes": {"tests": "tests/test_new.py"},
        },
        {
            "parts": [
                {"task": "Just run tests", "files": ["core.py"]},
                {"task": "Update handoff", "files": ["handoff.md"]},
            ]
        },
        {
            "parts": [{"task": "Update handoff", "files": ["handoff.md"]}],
            "fixes": {"tests": "handoff.md"},
        },
    ],
)
def test_red_outcome_cannot_spend_builder_calls_on_filler(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    plan: dict[str, Any],
) -> None:
    sample(repo)
    team(tmp_path, monkeypatch, plan=plan)
    code, result = go(tmp_path, capsys, propose(repo)["spec"])
    assert code and result["calls"] == 1
    assert any(e.get("what") == "team_blocked" for e in events(result))
    assert not sh(repo, "branch", "--list", "team/*")


@pytest.mark.parametrize("mode", ["unrelated", "owner", "outside", "second", "wrong-file", "low"])
def test_team_fails_closed_without_unbounded_spend(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    mode: str,
) -> None:
    sample(repo)
    decision = {
        "owner": {"action": "blocked", "reason": "This file is reserved."},
        "outside": {**FIX, "files": ["extra.py"]},
    }.get(mode, FIX)
    team(
        tmp_path,
        monkeypatch,
        recovery=decision,
        repair=1 if mode == "second" else 2,
        extra='(work/"client.py").write_text("# unrelated")' if mode == "wrong-file" else "",
    )
    spec = propose(
        repo, "Use a team of agents to implement a client." if mode == "unrelated" else GOAL
    )["spec"]
    if mode == "low":
        spec["limits"]["calls"] = 5
    code, result = go(tmp_path, capsys, spec)
    assert code and result["state"] == "failed", result
    assert (
        result["calls"]
        == {"unrelated": 3, "low": 3, "outside": 4, "owner": 4, "second": 5, "wrong-file": 5}[mode]
    ), result["reason"]
    assert not any(
        c["kind"] == "agent_started" and c["agent"].startswith("m.review") for c in events(result)
    )
    if mode in ("wrong-file", "outside"):
        assert "Scope approval" in result["reason"]
    if mode == "owner":
        assert "reserved" in result["reason"]


def test_restart_after_repair_writer_committed_directly(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """Restore the bound writer response across a crash before the Stage commit record."""
    sample(repo)
    team(
        tmp_path,
        monkeypatch,
        extra="""import subprocess
    subprocess.run(['git','commit','-qam','repair'],cwd=work,check=True)""",
    )
    folder = tmp_path / "runs" / "recovery"
    folder.mkdir(parents=True)
    spec = workflow.validate(propose(repo)["spec"])
    base = sh(repo, "rev-parse", "HEAD").strip()
    commit = flow.Engine._commit

    def interrupt(
        engine: flow.Engine, w: flow.Walker, node: workflow.Node, visit: int, by: str
    ) -> int:
        if node.id == "repair":
            raise RuntimeError("Interrupted after writer")
        return commit(engine, w, node, visit, by)

    monkeypatch.setattr(flow.Engine, "_commit", interrupt)
    with pytest.raises(RuntimeError, match="Interrupted after writer"):
        flow.execute(spec, folder, repo=repo, base=base)
    monkeypatch.setattr(flow.Engine, "_commit", commit)
    code, result = resume(tmp_path, capsys, str(folder))
    assert code == 0, result["reason"]
    assert result["calls"] == 6
    repair = [
        e for e in events(result) if e.get("agent") == "m.repair-1" and e["kind"] == "agent_started"
    ]
    assert len(repair) == 1


def test_exact_model_and_opt_out_on_initial_team(repo: Path, offline_cli: None) -> None:
    assert (
        propose(repo, GOAL + " Use Astra 6.3 for planning.")["spec"]["nodes"][0]["model"] == ASTRA
    )
    for clause in ["No recovery.", "No automatic repairs.", "Disable recovery.", "Never repair."]:
        assert not any(
            n.get("recovery") for n in propose(repo, GOAL + " " + clause)["spec"]["nodes"]
        )
    for clause in [
        "Use Fable 5.1 for planning.",
        "Do not use Fable.",
        "Use only Astra.",
        "Only use Fable.",
        "Use Astra to review.",
        "No Fable.",
    ]:
        assert propose(repo, GOAL + " " + clause)["intent"] == "clarify"
    assert (
        propose(repo, GOAL + " Use Fable too.", models=[ASTRA, "claude:sonnet"])["intent"]
        == "clarify"
    )
    opt = propose(repo, "Use the optimal number of agents to get this app running.")
    assert opt["spec"]["nodes"][1]["adaptive"]


def test_unambiguous_decision_and_narrow_baseline_targets() -> None:
    for doc in ['{"action":"blocked","action":"repair"}', "No. " + json.dumps(FIX), "[]"]:
        with pytest.raises(ArenaError):
            team_recovery.decision(doc)
    red = {"tests": {"status": "FAIL"}}
    for clause in ["Do not push.", "Only use my existing subscription."]:
        assert team_recovery.red_checks(GOAL + " " + clause, red) == ["tests"]
    for clause in ["Do not repair the old failures.", "Leave existing test failures alone."]:
        assert not team_recovery.red_checks(GOAL + " " + clause, red)
    assert not team_recovery.red_checks(
        "Use a team to get this app running and run the tests.", red
    )
    left = "FAILED test_old.py::test_old - error"
    before = Observation(
        "FAIL", "", left + "\nFAILED test_new.py::test_new - error\n2 failed in 0.03s"
    )
    after = Observation("FAIL", "", left + "\n1 failed in 0.03s")
    assert compare("pytest", after, "base", before, targeted=True)["repair_blocked"]


def test_group_rechecks_all_commands_on_new_commit_before_review(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    sample(repo)
    team(tmp_path, monkeypatch)
    (repo / "tests/test_other.py").write_text("def test_ok():\n    assert True\n")
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", "Separate suite")
    checks = [
        f"{name}={PY} -m pytest -q tests/test_{test}.py"
        for name, test in [("tests", "it"), ("other", "other")]
    ]
    spec = intent.resolve(
        tmp_path,
        {
            "text": GOAL,
            "conversational": True,
            "draft": {"repo": str(repo), "checks": checks},
            "models": ["claude:sonnet", FABLE, ASTRA],
        },
    )["spec"]
    assert spec["check_all"]
    code, result = go(tmp_path, capsys, spec)
    assert code == 0, result["reason"]
    observed = [
        (e["step"], e["status"], e["revision"])
        for e in events(result)
        if e["kind"] == "check" and e.get("lane") == "m"
    ]
    before, after = observed[0][2], result["revision"]
    assert before != after
    assert observed == [
        ("tests", "FAIL", before),
        ("other", "PASS", before),
        ("tests", "PASS", after),
        ("other", "PASS", after),
    ]
    for modified in ({**spec, "check_all": False}, {**spec, "sandbox_checks": False}):
        with pytest.raises(ArenaError):
            workflow.validate(modified)
