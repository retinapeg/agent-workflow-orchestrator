"""Stage should propose the swarm it will actually be able to run. No provider calls."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from agent_arena import intent, workflow, workflows

MODELS = ["codex:gpt-6.3-astra", "claude:sonnet"]
INDEPENDENT = "Create a workflow with three independent researchers to investigate heat capacity"


def decide(root: Path, message: str, **draft: Any) -> dict[str, Any]:
    return intent.resolve(
        root, {"text": message, "conversational": True, "models": MODELS, "draft": draft}
    )


@pytest.mark.parametrize(
    ("request_text", "size", "protocol", "task"),
    [
        (
            "Use a swarm of three agents to compare two explanations for superconductivity.",
            3,
            "divide",
            "compare two explanations for superconductivity.",
        ),
        ("Ask a swarm what a qubit is.", 3, "divide", "what a qubit is."),
        ("Use a swarm to compare two models.", 3, "divide", "compare two models."),
        (
            "Use a swarm of two models to compare four workers.",
            2,
            "divide",
            "compare four workers.",
        ),
        ("Please use a swarm of 4 agents to explain QED.", 4, "divide", "explain QED."),
        (
            "Use six independent researchers to compare ideal gases.",
            6,
            "independent",
            "compare ideal gases.",
        ),
        (
            "Create a swarm workflow with two workers to investigate magnets.",
            2,
            "divide",
            "magnets",
        ),
    ],
)
def test_explicit_swarm_has_workers_and_a_verifier(
    tmp_path: Path, request_text: str, size: int, protocol: str, task: str
) -> None:
    result = decide(tmp_path, request_text)
    assert result["intent"] == "create" and not result["needs_task"]
    assert result["checked"]["revision"] and result["spec"]["task"] == task
    flow = workflow.validate(result["spec"])
    first = flow.nodes[flow.start]
    assert first.kind == "swarm" and first.protocol == protocol
    assert first.layers == (1, size) and len(first.workers) == size
    assert {node.kind for node in flow.nodes.values()} == {"swarm", "verify", "deliver"}
    assert not flow.repo and not flow.fork


@pytest.mark.parametrize(
    ("extra", "code", "calls"),
    [
        (" using Python.", True, 44),
        (" using Python. Disable repairs.", True, 22),
        (" to explain the genetic code.", False, 16),
        (" using Python. No retries.", True, 22),
        (" using Python. Add a summary.", True, 45),
        (" using Claude Code.", False, 16),
        (" using Codex.", False, 16),
        (". Do not run Python.", False, 16),
        (" without code.", False, 16),
        (" using Python. Limit to 25 calls.", True, 25),
    ],
)
def test_independent_call_budget_includes_tools_and_checks(
    tmp_path: Path, extra: str, code: bool, calls: int
) -> None:
    result = decide(tmp_path, INDEPENDENT + extra)
    spec = result["spec"]
    assert spec["limits"]["calls"] == calls
    assert spec["nodes"][0].get("code", False) is code
    assert not result["checked"].get("budget_issue")


def test_budget_too_small_never_becomes_an_approved_plan(tmp_path: Path) -> None:
    result = decide(tmp_path, INDEPENDENT + " using Python. Limit to 21 calls.")
    assert result["intent"] == "clarify" and not result["mutate_draft"]
    assert "22 calls" in result["question"]
    spec = decide(tmp_path, INDEPENDENT + " using Python.")["spec"]
    spec["limits"]["calls"] = 20
    assert "22 calls" in workflows.check(spec)["budget_issue"]


def test_divided_swarm_respects_models_and_code_budget(tmp_path: Path) -> None:
    text = "Use a swarm of two agents to calculate the mean using Python. Do not use Codex."
    spec = decide(tmp_path, text)["spec"]
    assert spec["limits"]["calls"] == 22  # two visits, each 3 x 3 answers + plan + verifier
    assert all(
        name.startswith("claude:")
        for node in spec["nodes"]
        for name in (node.get("model", ""), *node.get("workers", ()))
        if name
    )


def test_swarm_mentions_and_engineering_keep_their_routes(tmp_path: Path) -> None:
    for text in ("What is swarm intelligence?", "How do I use a swarm to compare gases?"):
        assert decide(tmp_path, text)["answer"] is True
    assert decide(tmp_path, "Use a swarm to explain QED.", repo=str(tmp_path))["answer"] is True
    build = decide(tmp_path, "Use a swarm of 3 agents to fix all failing tests overnight.")
    assert build["intent"] == "engineering" and build["spec"]["overnight"]
    assert any(n.get("split") and n.get("takes") == 3 for n in build["spec"]["nodes"])


@pytest.mark.parametrize(("final", "passes"), [("42", True), ("43", False), ("", False)])
def test_smoke_requires_a_correct_final_without_giving_away_the_answer(
    tmp_path: Path, final: str, passes: bool
) -> None:
    preview = intent.build_disposable_smoke_test(MODELS)
    flow = workflow.validate(preview["spec"])
    assert "42" not in flow.task
    assert not flow.repo and flow.limits.calls == 4 and flow.limits.retries == 0
    assert flow.nodes["team"].kind == "swarm" and len(flow.nodes["team"].workers) == 2
    assert preview["shape"]["gates"] == ["answer"]
    command = flow.nodes["answer"].command
    assert command == ("grep", "-Fxq", "42", "final.txt")
    (tmp_path / "final.txt").write_text(final + "\n")
    assert (subprocess.run(command, cwd=tmp_path).returncode == 0) is passes


def test_stage_default_solo_preview_keeps_explicit_team_request(tmp_path: Path) -> None:
    message = (
        "Use a swarm of two agents to calculate 19 + 23 using two different methods. "
        "No retries. Limit to 5 calls."
    )
    default = {"mode": "ask", "text": "", "agents": "claude:sonnet", "revision": "rev-default"}
    draft = {"text": "", "flow": None, "proposal": {"request": default, "ready": False}}
    result = decide(tmp_path, message, **draft)
    assert result["intent"] == "create"
    assert result["spec"]["limits"]["calls"] == 5
    assert result["spec"]["nodes"][0]["layers"] == [1, 2]
    for existing in ({"continue": "older"}, {"text": "Existing task."}, {"cwd": str(tmp_path)}):
        result = decide(tmp_path, message, proposal={"request": {**default, **existing}})
        assert result.get("intent") != "create"


@pytest.mark.parametrize("restriction", ["Only use Codex.", "Use only Codex.", "Codex only."])
def test_provider_only_instruction_keeps_a_fresh_question_as_a_swarm(
    tmp_path: Path, restriction: str
) -> None:
    result = decide(
        tmp_path,
        f"Use a swarm of two agents to calculate 19 + 23. {restriction}",
        proposal={"request": {"mode": "ask", "text": "", "agents": MODELS[1]}},
    )
    assert result["intent"] == "create"
    team, verifier, _ = result["spec"]["nodes"]
    assert team["workers"] == [MODELS[0]] * 2
    assert team["model"] == verifier["model"] == MODELS[0]
