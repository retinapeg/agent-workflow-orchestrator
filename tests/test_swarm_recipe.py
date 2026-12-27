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


@pytest.mark.parametrize("advanced", [False, True])
@pytest.mark.parametrize(
    "ban", ["Do not enable Python.", "Never enable Python.", "Avoid enabling code execution."]
)
def test_explicit_python_ban_and_worker_count_apply_before_budget(
    tmp_path: Path, advanced: bool, ban: str
) -> None:
    text = f"Use a swarm of two agents to calculate 19 + 23. {ban} No repairs. Limit to 5 calls."
    body = {"name": "swarm", "text": text, "models": [CODEX, CLAUDE]}
    if advanced:
        result = recipe.prepare_workflow(tmp_path, body)
    else:
        result = intent.resolve(tmp_path, {**body, "conversational": True})
        assert result["intent"] == "create", result
    spec = result["spec"]
    team, verifier, _ = spec["nodes"]
    assert team["workers"] == [CODEX, CLAUDE] and not team.get("code")
    assert verifier["kind"] == "verify" and spec["limits"]["calls"] == 5
    assert not result.get("budget_issue")


@pytest.mark.parametrize("advanced", [False, True])
@pytest.mark.parametrize(
    "selection",
    [
        "Use Codex for planning and Claude for verification.",
        "Use Claude for verification.",
        "Use Codex for planning.",
    ],
)
def test_swarm_honours_explicit_roles(tmp_path: Path, advanced: bool, selection: str) -> None:
    text = f"Use a swarm of two agents to calculate 19 + 23. {selection}"
    body = {"name": "swarm", "text": text, "models": [CODEX, CLAUDE]}
    if advanced:
        result = recipe.prepare_workflow(tmp_path, body)
    else:
        result = intent.resolve(tmp_path, {**body, "conversational": True})
    team, verifier, _ = result["spec"]["nodes"]
    assert team["model"] == CODEX and verifier["model"] == CLAUDE


def test_advanced_size_respects_user_count_and_still_counts_the_verifier(tmp_path: Path) -> None:
    text = "Use a swarm of two agents to calculate 19 + 23. Do not run Python. No repairs."
    body = {"name": "swarm", "text": text}
    with pytest.raises(controls.Clarify, match="5 calls"):
        recipe.prepare_workflow(tmp_path, {**body, "limits": {"calls": 4}})
    spec = recipe.prepare_workflow(tmp_path, {**body, "limits": {"calls": 5}})["spec"]
    assert len(spec["nodes"][0]["workers"]) == 2
    assert not any(edge["to"] == "team" for edge in spec["edges"])


@pytest.mark.parametrize(
    ("task", "calls", "protocol"),
    [
        ("Use two workers to calculate 19 + 23.", 5, "divide"),
        ("Calculate 19 + 23. Two workers,", 5, "divide"),
        ("Use two independent researchers to calculate 19 + 23.", 6, "independent"),
    ],
)
def test_selecting_swarm_before_typing_matches_preparing_afterwards(
    tmp_path: Path, task: str, calls: int, protocol: str
) -> None:
    text = f"{task} No Python. No repairs. Limit to {calls} calls."
    blank = recipe.prepare_workflow(tmp_path, {"name": "swarm"})["spec"]
    body = {
        "text": text,
        "conversational": False,
        "models": [CODEX, CLAUDE, "codex:another"],
        "draft": {"flow": {"mode": "swarm", "spec": blank, "models": []}},
    }
    result = intent.resolve(tmp_path, body)
    assert result["intent"] == "modify" and result["before_spec"] == blank
    assert result["checked"] == recipe.prepare_workflow(tmp_path, {"name": "swarm", "text": text})
    spec = result["spec"]
    team, verifier, _ = spec["nodes"]
    assert team["workers"] == [CODEX, CLAUDE] and not team.get("code")
    assert team.get("protocol", "divide") == protocol
    assert verifier["kind"] == "verify" and spec["limits"]["calls"] == calls
    assert not any(e["to"] == "team" for e in spec["edges"])
    assert blank["limits"]["calls"] == 40 and blank["task"] == ""
    blocked = intent.resolve(tmp_path, {**body, "text": text.replace(f"{calls} calls", "4 calls")})
    assert blocked["intent"] == "clarify" and not blocked["mutate_draft"]


@pytest.mark.parametrize("control", ["Use two workers.", "No Python.", "Limit to 5 calls."])
def test_first_task_cannot_overwrite_manual_swarm_edits(tmp_path: Path, control: str) -> None:
    models = [CLAUDE, CODEX]
    spec = recipe.prepare_workflow(tmp_path, {"name": "swarm", "models": models})["spec"]
    spec["limits"]["calls"] = 4
    spec["nodes"][0]["role"] = "Check all units."
    result = intent.resolve(
        tmp_path,
        {
            "text": f"Calculate the mean. {control}",
            "models": models,
            "conversational": False,
            "draft": {"flow": {"mode": "swarm", "spec": spec}},
        },
    )
    assert result["intent"] == "clarify" and not result["mutate_draft"]
    assert spec["limits"]["calls"] == 4 and spec["nodes"][0]["role"] == "Check all units."


def test_standalone_swarm_approval_binds_protocol_and_cost(tmp_path: Path) -> None:
    from agent_arena import launch

    body = {
        "team": "team",
        "models": [CODEX, CLAUDE],
        "text": "Compute 19 + 23.",
        "code": False,
        "layers": "1,2",
        "max_calls": 5,
    }
    divide = recipe.propose(tmp_path, body)
    independent = recipe.propose(tmp_path, {**body, "protocol": "independent"})
    stale = {**divide["request"], "protocol": "independent", "revision": divide["revision"]}
    with pytest.raises(ArenaError, match="Stale"):
        launch.check(tmp_path, stale)
    assert independent["revision"] != divide["revision"]
    assert divide["calls"] == 4 and independent["calls"] == 5
    assert independent["request"]["max_calls"] == 5
    assert "splits" not in str(independent["stages"])
    approved = {**independent["request"], "revision": independent["revision"]}
    assert launch.check(tmp_path, approved) == body["text"]
    assert "--protocol independent" in " ".join(launch.command(tmp_path, approved, tmp_path / "q"))
    with pytest.raises(ArenaError, match="limits"):
        launch.check(tmp_path, {**approved, "usd": 1})
    with pytest.raises(ArenaError, match="limit"):
        recipe.propose(tmp_path, {**body, "protocol": "independent", "max_calls": 4})
    with pytest.raises(ArenaError, match="limit"):
        recipe.propose(tmp_path, {**body, "text": "Compute 19 + 23. Limit to $1."})
