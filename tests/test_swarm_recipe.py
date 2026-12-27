"""Advanced Swarm must apply the request before it previews the team and call limit."""

from pathlib import Path

import pytest

from agent_arena import controls, intent, recipe
from agent_arena.errors import ArenaError

CODEX, CLAUDE = "codex:fixture", "claude:fixture"


@pytest.fixture(autouse=True)
def both_ready(monkeypatch: pytest.MonkeyPatch, offline_cli: None) -> None:
    monkeypatch.setattr(recipe, "ready_models", lambda: [CODEX, CLAUDE])


@pytest.mark.parametrize(
    ("words", "allowed"),
    [
        ("Only use Codex. No Claude.", CODEX),
        ("Do not use Codex.", CLAUDE),
        ("Claude Code only.", CLAUDE),
    ],
)
def test_restrictions_cover_lead_workers_and_verifier(
    tmp_path: Path, words: str, allowed: str
) -> None:
    text = f"Compare ideal gases. {words} Limit to 14 calls."
    preview = recipe.prepare_workflow(tmp_path, {"name": "swarm", "text": text})
    spec = preview["spec"]
    team, verifier, deliver = spec["nodes"]
    assert team["model"] == verifier["model"] == allowed
    assert team["workers"] == [allowed] * 3
    assert team["code"] and verifier["kind"] == "verify" and deliver["kind"] == "deliver"
    assert spec["limits"]["calls"] == 14
    request = {"mode": "flow", "spec": spec, "text": text, "revision": preview["revision"]}
    intent.verify_bound_request(request)
    spec["limits"]["calls"] = 40
    with pytest.raises(ArenaError, match="Stale"):
        intent.verify_bound_request(request)


@pytest.mark.parametrize("cap", [5, 13])
def test_a_pass_must_fit_with_code_rounds_and_verification(tmp_path: Path, cap: int) -> None:
    text = f"Compare ideal gases. Only use Codex. No Claude. Limit to {cap} calls."
    with pytest.raises(controls.Clarify, match="14 calls"):
        recipe.prepare_workflow(tmp_path, {"name": "swarm", "text": text})


def test_form_limit_accounts_for_the_actual_number_of_workers(tmp_path: Path) -> None:
    body = {
        "name": "swarm",
        "text": "Compare ideal gases.",
        "models": [CODEX, CLAUDE, "codex:other", "claude:other"],
    }
    with pytest.raises(controls.Clarify, match="17 calls"):
        recipe.prepare_workflow(tmp_path, {**body, "limits": {"calls": 16}})
    spec = recipe.prepare_workflow(tmp_path, {**body, "limits": {"calls": 17}})["spec"]
    assert spec["limits"]["calls"] == 17
    assert len(spec["nodes"][0]["workers"]) == 4


@pytest.mark.parametrize(
    "changes",
    [
        {"text": "No Claude or Codex."},
        {"text": "Codex only.", "models": [CLAUDE], "available_models": [CODEX, CLAUDE]},
        {"text": "No model calls."},
        {"text": "At most 16 calls.", "limits": {"calls": 20}},
    ],
)
def test_impossible_controls_never_fall_back_to_defaults(
    tmp_path: Path, changes: dict[str, object]
) -> None:
    with pytest.raises(controls.Clarify):
        recipe.prepare_workflow(tmp_path, {"name": "swarm", **changes})


def test_plain_swarm_retains_its_default_team_and_limit(tmp_path: Path) -> None:
    spec = recipe.prepare_workflow(tmp_path, {"name": "swarm", "text": "Compare gases."})["spec"]
    team, verifier, _ = spec["nodes"]
    assert team["model"] == CLAUDE and verifier["model"] == CODEX
    assert team["workers"] == [CODEX, CLAUDE, CODEX]
    assert spec["limits"]["calls"] == 40


def test_advanced_bans_python_and_repair_even_with_template_defaults(tmp_path: Path) -> None:
    body = {
        "name": "swarm",
        "text": "Compare gases. Do not run Python. No repairs. Limit to 6 calls.",
    }
    spec = recipe.prepare_workflow(tmp_path, body)["spec"]
    assert not spec["nodes"][0].get("code")
    assert spec["limits"]["calls"] == 6
    assert not any(e["to"] == "team" for e in spec["edges"])
    spec["limits"]["calls"] = 5
    assert "6 calls" in recipe.workflows.check(spec)["budget_issue"]
