"""Regression tests for intent routing, conflicting saved roles, and launch protection."""

from __future__ import annotations

import json
import subprocess
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from agent_arena import flow, intent, jobs, launch, projects, recipe, watch, workflows
from agent_arena.agents import AgentResult, AgentSpec
from agent_arena.errors import ArenaError
from agent_arena.events import EventLog, read_events
from agent_arena.history import History
from agent_arena.runs import EVENTS_FILE, post

from .conftest import git

PAGE = {"X-Team-Watch": "1", "Content-Type": "application/json"}
CHAT_MODELS = ["codex:fixture", "claude:fixture"]


def _recording_provider(records: list[AgentSpec]):
    """Stand-in recording provider that follows the prompt it actually receives."""

    def fake_run_agent(spec: AgentSpec, log: EventLog, **_: Any) -> AgentResult:
        records.append(spec)
        log.emit(
            spec.agent_id,
            "agent_started",
            provider=spec.provider,
            model=spec.model,
            parent=spec.parent,
            task=spec.task,
            system=spec.system,
        )
        prompt = f"{spec.system}\n{spec.task}"
        if spec.agent_id.startswith("second-"):
            text = json.dumps(
                {
                    "approved": False,
                    "findings": [
                        "The answer solves x-1=0 instead of testing whether "
                        "the swarm interface works."
                    ],
                }
            )
        elif spec.agent_id.endswith(":plan"):
            text = json.dumps({"subtasks": [f"Part {i}: follow instructions" for i in range(1, 6)]})
        elif "Solve x-1=0" in prompt:
            text = "Solving x - 1 = 0 gives x = 1.\nFINAL ANSWER: x = 1"
        else:
            text = "FINAL ANSWER: x = 1" if "x-1=0" in spec.task else "FINAL ANSWER: ok"
        log.emit(
            spec.agent_id,
            "agent_finished",
            ok=True,
            text=text,
            error=None,
            calls=[{"provider": spec.provider, "model": spec.model, "input": 10, "output": 6}],
            cost_usd="0",
            cost_source="cli",
            duration_seconds=0.01,
        )
        return AgentResult(
            agent_id=spec.agent_id,
            ok=True,
            text=text,
            error=None,
            calls=[{"provider": spec.provider, "model": spec.model, "input": 10, "output": 6}],
            cost_usd="0",
            cost_source="cli",
        )

    return fake_run_agent


@pytest.fixture
def sample_repo(tmp_path: Path) -> Path:
    path = tmp_path / "project"
    (path / "tests").mkdir(parents=True)
    (path / "app.py").write_text("def parse(x: str) -> int:\n    return int(x)\n")
    (path / "tests" / "test_app.py").write_text(
        "import unittest\n\n"
        "class T(unittest.TestCase):\n"
        "    def test_ok(self):\n"
        "        assert True\n"
    )
    git(path, "init", "-q", "-b", "main")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "initial")
    return path


@pytest.fixture
def api_server(tmp_path: Path) -> Iterator[tuple[str, Path]]:
    root = tmp_path / "runs"
    root.mkdir(parents=True, exist_ok=True)
    httpd = watch.make_server(root, port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}", root
    finally:
        httpd.shutdown()
        httpd.server_close()


def _http_post(url: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers=PAGE)
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read())


@pytest.mark.parametrize(
    "text",
    [
        "How does this API work?",
        "Explain app.py.",
        "Why does the parser reject dates?",
        "Review this project without making changes.",
        "How would I fix app.py?",
        "How can I fix a bug and add tests?",
        "Use Claude only. How can I fix a bug and add tests?",
        "Ask Claude how I can fix this and add tests.",
        "How do I install the project and update config.py?",
        "What happens if I rename this file and change the imports?",
        "Please do not edit files. Explain what this class does.",
        "Show me how to implement a parser, read-only.",
        "Don't fix app.py. What is wrong with it?",
        "Can you explain how to add a CLI flag?",
        "Only show me how to update app.py.",
        "I don't want to change app.py.",
        "How do I get this project up and running?",
        "Explain how to get a usable version of the demo running.",
        "Can you tell me how to get the app working?",
        "Let's discuss how to get the app running.",
        "Get a list of running services.",
        "Get the app running in read-only mode.",
        "Get this app running without doing any coding.",
        "Get the app running without changing a thing.",
        "Get the app running, no coding please.",
        "Get this working without changing any code.",
        "Don't get the server running. Only explain the setup.",
        "Get the demo running without edits.",
        "Get the app running without code changes.",
        "Get this working without touching source code.",
        "Do not edit any source files. Get this app working.",
        "Get the app running, do not write to disk.",
        "Get the app running, just show me how.",
        "Get this working, but only explain how for now.",
        "How can I start the app and fix the startup errors?",
        "Tell me how to launch this server locally.",
        "Show me how to get the app running and fix any issues.",
        "Start the app without making changes.",
        "Get this working without touching source.",
        "Get the app running without modifying it.",
        "I need this app running, but don't change it.",
        "Start this app. Do not alter any files.",
        "Start the app in read-only mode.",
        "Don't start the app. Review the logs.",
        "Review this app and recommend fixes.",
        "Review this project and explain how to fix the tests.",
        "Investigate the project and fix nothing.",
        "Explain the start up sequence.",
        "Spin up a list of demo ideas.",
        "How do I run a swarm of agents to fix app.py?",
        "Use two agents to explain how to fix app.py.",
        "Have a team of agents review the code without making changes.",
        "Use a swarm to propose a plan to fix app.py.",
        "Run a swarm to get this repo working, but don't edit anything.",
        "Don't run a swarm to fix app.py. Explain what broke.",
        "Use a team to make recommendations for getting this app working.",
        "Run a swarm of agents to create an implementation plan for this app.",
        "Use a team of agents to get this repository working, but only describe the steps.",
        "Get this repo into a working state. Review only.",
        "Run a swarm to research the market for a new app.",
        "Run a swarm to get this repo working. I don't want any changes yet.",
        "Run a swarm to get this repo working. But don’t implement yet.",
        "Get two agents to fix it, but stop before changing any files.",
        "Use an agent swarm to explain the failing tests.",
        "How can I get a team of agents to fix this repo?",
    ],
)
def test_conversational_project_questions_never_propose_a_writer(
    tmp_path: Path, sample_repo: Path, text: str
) -> None:
    repo = str(sample_repo)
    body = {"conversational": True, "text": text, "models": CHAT_MODELS}
    for explicit in (False, True):
        decision = intent.resolve(
            tmp_path, {**body, "draft": {"repo": repo, "repo_explicit": explicit}}
        )
        assert decision["intent"] == "task" and decision["answer"] is True
        assert decision["cwd"] == decision["repo"] == repo
        assert "spec" not in decision


@pytest.mark.parametrize(
    "text",
    [
        "Get a working demo URL from the README.",
        "Get the app running time from the log.",
        "I need a usable version of this answer for my notes.",
        "I need a working build ID.",
        "I need the server running time.",
        "Run the app by me before changing anything.",
        "Run the numbers for the app.",
        "Start the application process for a grant.",
    ],
)
def test_words_that_only_resemble_a_project_outcome_get_one_question(
    tmp_path: Path, sample_repo: Path, text: str
) -> None:
    """None of these is clearly a question or clearly work. Guessing either way was wrong."""
    body = {"conversational": True, "text": text, "models": CHAT_MODELS}
    for explicit in (False, True):
        draft = {"repo": str(sample_repo), "repo_explicit": explicit}
        decision = intent.resolve(tmp_path, {**body, "draft": draft})
        assert decision["intent"] == "clarify" and "spec" not in decision
        assert [choice["reading"] for choice in decision["choices"]] == ["change", "answer"]


@pytest.mark.parametrize(
    "text",
    [
        "Add a dark mode toggle.",
        "Can you add a button to the homepage?",
        "Can you also update README.md?",
        "Please update the download flow.",
        "Change number() to return 42.",
        "Remove the redundant menu item.",
        "Fix app.py, but don't change the tests.",
        "Get the app running without changing the tests.",
        "Implement a read-only view.",
        "Implement a read-only mode for the editor.",
        "Create a GitHub Actions workflow for linting.",
        "Create a flow chart in README.md.",
        "Let’s get a useable version of the app running.",
        "Let's get this up and running.",
        "Please get the demo working.",
        "Could you get this project to run?",
        "Get the existing app running and verify the app works.",
        "Run the full test suite and get this repository passing.",
        "I need a usable version of this.",
        "Let us make the demo work.",
        "Can we get this demo running end-to-end?",
        "I want this to work properly.",
        "I'd like to get a version of this up & running.",
        "Get the app working. Don't just tell me how.",
        "Start the app.",
        "Please launch this app locally.",
        "Spin up the local demo.",
        "Start up the server and verify it works.",
        "Bring up the web app.",
        "Bring this project up locally.",
        "Can you get all this running?",
        "Run the application on my Mac.",
        "Run this project and fix whatever is broken.",
        "Could you get the UI up and running?",
        "Can you go until this is a working engineering harness?",
        "Keep going until the app works.",
        "Get all tests passing.",
        "Get the test suite passing.",
        "Get this repository into a fully working, tested state.",
        "Bring this repo back to a working state.",
        "Fix the build on the current branch.",
        "I want to see a working demo.",
        "Investigate the startup failure and fix it.",
        "Review the project, then fix any issues.",
        "Audit the codebase and slim it down.",
        "Find out what fails and repair the failures.",
        "Run the tests and fix what fails.",
    ],
)
def test_conversational_changes_propose_checked_work_or_ask_for_a_project(
    tmp_path: Path, sample_repo: Path, text: str
) -> None:
    body = {"conversational": True, "text": text, "models": CHAT_MODELS}
    unresolved = intent.resolve(tmp_path, body)
    assert unresolved["intent"] == "engineering" and unresolved["question"]
    assert not unresolved["repo"]
    draft = {"repo": str(sample_repo), "checks": ["unit=make test", "lint=make lint"]}
    result = intent.resolve(tmp_path, {**body, "draft": draft})
    assert result["intent"] == "engineering"
    assert result["spec"]["task"] == text
    steps = result["spec"]["nodes"]
    assert [n["command"] for n in steps if n["kind"] == "check"] == ["make test", "make lint"]
    assert [n["model"] for n in steps if n["kind"] in ("build", "review")] == CHAT_MODELS
    assert result["spec"]["limits"]["calls"] and result["spec"]["limits"]["minutes"]


@pytest.mark.parametrize(
    ("suffix", "writer", "reviewer"),
    [
        ("", "codex", "claude"),
        ("Require independent review.", "codex", "claude"),
        ("Require independent review from Codex.", "claude", "codex"),
        ("Use Claude to build and Claude to review.", "claude", "claude"),
    ],
)
def test_divided_work_reserves_the_reviewer_unless_explicitly_assigned(
    tmp_path: Path, sample_repo: Path, suffix: str, writer: str, reviewer: str
) -> None:
    result = intent.resolve(
        tmp_path,
        {
            "text": f"Implement X and split the work across two builders. {suffix}",
            "conversational": True,
            "draft": {"repo": str(sample_repo)},
            "models": [*CHAT_MODELS, "claude:large"],
        },
    )
    assert result["intent"] == "engineering"
    _, build, merge, _, review, _ = result["spec"]["nodes"]
    assert build["takes"] == 2 and build["split"] and merge["kind"] == "merge"
    writers = build.get("models") or [build["model"]]
    assert {model.partition(":")[0] for model in writers} == {writer}
    assert review["model"] == f"{reviewer}:fixture"
    assert bool(review.get("independent")) == ("independent" in suffix)
    assert any("second look" in item for item in result["prerequisites"]) == (writer == reviewer)


def test_only_automatic_divided_work_reserves_a_provider(tmp_path: Path, sample_repo: Path) -> None:
    for request in (
        "Implement X using two competing takes.",
        "Implement X and split the work across two builders. No review.",
        "Implement X and split the work between Claude and Codex.",
        "Implement X. Have Claude Code and Codex split the work.",
        "Implement X. Ask Codex and Claude to split this task.",
    ):
        result = intent.resolve(
            tmp_path,
            {
                "text": request,
                "conversational": True,
                "draft": {"repo": str(sample_repo)},
                "models": CHAT_MODELS,
            },
        )
        nodes = result["spec"]["nodes"]
        build = next(n for n in nodes if n["kind"] == "build")
        assert build["takes"] == 2 and set(build["models"]) == set(CHAT_MODELS)
        assert bool(build.get("split")) == ("split" in request)
        assert any(n["kind"] == "review" for n in nodes) == ("No review" not in request)
        assert any("second look" in s for s in result["prerequisites"]) == ("Claude" in request)


@pytest.mark.parametrize("style", ["split the work across two builders", "use two competing takes"])
def test_automatic_builds_price_only_assigned_models(
    tmp_path: Path, sample_repo: Path, style: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_PRICING_FILE", str(Path(workflows.__file__).with_name("prices.toml")))
    body = {
        "text": f"Implement X and {style}. Limit to $2.",
        "conversational": True,
        "draft": {"repo": str(sample_repo)},
        "models": ["codex:gpt-6.2-astra", "claude:fixture", "codex:gpt-6.2-sol", "codex:unpriced"],
    }
    decision = intent.resolve(tmp_path, body)
    assert "budget_issue" not in decision["checked"]
    body["draft"] = {"repo": str(sample_repo), "agent": ["codex:unpriced"]}
    selected = intent.resolve(tmp_path, body)
    assert "codex:unpriced" in selected["checked"]["budget_issue"]
    body["draft"] = {"repo": str(sample_repo), "agent": body["models"][:2]}
    assert intent.resolve(tmp_path, body)["intent"] == "clarify"


@pytest.mark.parametrize("prefix", ["Use Claude Code to", "Ask Claude to", "Have Claude"])
def test_project_outcome_preserves_provider_limits_and_read_only_folders(
    tmp_path: Path, sample_repo: Path, prefix: str
) -> None:
    request = f"{prefix} get the demo running. No retries. Limit to 4 calls and $1."
    body = {"conversational": True, "text": request, "models": CHAT_MODELS}
    decision = intent.resolve(tmp_path, {**body, "draft": {"repo": str(sample_repo)}})
    assert decision["intent"] == "engineering"
    spec = decision["spec"]
    assert spec["task"] == request
    assert next(n for n in spec["nodes"] if n["kind"] == "build")["model"] == CHAT_MODELS[1]
    assert any(n["kind"] == "check" and n["command"] for n in spec["nodes"])
    assert next(n for n in spec["nodes"] if n["kind"] == "review")["model"] == CHAT_MODELS[0]
    limits = spec["limits"]
    assert (limits["calls"], limits["retries"], Decimal(limits["usd"])) == (4, 0, 1)
    folder = tmp_path / "notes"
    folder.mkdir()
    result = intent.resolve(tmp_path, {**body, "draft": {"repo": str(folder)}})
    assert result["intent"] == "clarify" and not result["mutate_draft"]
    assert "Git project" in result["question"]


@pytest.mark.parametrize(
    ("text", "parts"),
    [
        ("Run a swarm of agents that gets this repo into a working tested state.", 2),
        ("Please use a team of agents to get this repository working and tested.", 2),
        ("Could you spin up as many agents as you need to get this app running?", 2),
        ("Have multiple agents fix the failing tests.", 2),
        ("Use three coding agents to fix the demo.", 3),
        ("Launch a swarm of 3 agents that fixes the broken build.", 3),
        ("Fix the build using a swarm of agents.", 2),
        ("Get this repo into a working, tested state using a swarm of agents.", 2),
        ("Run a swarm to get the tests green. No retries.", 2),
        ("Run an agent swarm to get this project running.", 2),
        ("Can you get a team of agents to fix this repo?", 2),
        ("Get my project in a working state using multiple agents.", 2),
        ("Get the code in this repo working with three agents.", 3),
        ("Use a swarm to diagnose and resolve the failures in this repo.", 2),
        ("Use a swarm to implement the changes. Use three builders.", 3),
    ],
)
def test_team_request_builds_in_isolation_and_reviews_the_merge(
    tmp_path: Path, sample_repo: Path, offline_cli: None, text: str, parts: int
) -> None:
    body = {"conversational": True, "text": text, "models": CHAT_MODELS}
    for repo in ("", str(sample_repo)):
        draft = {"repo": repo, "checks": ["unit=make test", "web=make web"]}
        result = intent.resolve(tmp_path, {**body, "draft": draft})
        assert result["intent"] == "engineering" and not result.get("answer"), result
        plan = result["spec"]
        assert plan["task"] == text
        if not repo:
            assert result["question"] and not result["repo"]
            continue
        assert plan["repo"] == repo and result["checked"]["repo_head"] == git(
            sample_repo, "rev-parse", "HEAD"
        )
        assert [n["kind"] for n in plan["nodes"]] == [
            "plan",
            "build",
            "merge",
            "check",
            "check",
            "review",
            "deliver",
        ]
        _, build, _, unit, web, review, _ = plan["nodes"]
        assert build["takes"] == parts and build["split"] and build["require_files"]
        assert plan["check_all"] and [unit["command"], web["command"]] == ["make test", "make web"]
        assert review["independent"] and review["model"] == "claude:fixture"
        assert {m.split(":")[0] for m in build["models"]} == {"codex"}
        assert plan["limits"]["calls"] == parts + 2 and plan["limits"]["retries"] == 0
        assert plan["limits"]["parallel"] == parts
        assert not (tmp_path / launch.INBOX).exists()


def test_team_request_uses_normal_cli_defaults_before_other_catalogue_versions(
    tmp_path: Path, sample_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(recipe.registry, "codex_models", lambda: ([], "usual"))
    models = ["claude:other", "codex:other", "claude:sonnet", "codex:usual"]
    body = {"models": models, "conversational": True, "draft": {"repo": str(sample_repo)}}
    task = "Run a swarm to fix the app."
    for extra, model in (("", "codex:usual"), (" Use codex:other to build.", "codex:other")):
        result = intent.resolve(tmp_path, {**body, "text": task + extra})
        plan, build, _, _, review, _ = result["spec"]["nodes"]
        assert plan["model"] == review["model"] == "claude:sonnet"
        assert build["model"] == model and set(build.get("models", [model])) == {model}
    pair = task + " Split the work between codex:usual and codex:other."
    result = intent.resolve(tmp_path, {**body, "text": pair})
    assert result["spec"]["nodes"][1]["models"] == ["codex:usual", "codex:other"]


def test_team_request_preserves_controls_and_declines_impossible_plans(
    tmp_path: Path, sample_repo: Path, offline_cli: None
) -> None:
    def decide(text: str, **draft: Any) -> dict[str, Any]:
        return intent.resolve(
            tmp_path,
            {
                "conversational": True,
                "models": CHAT_MODELS,
                "text": text,
                "draft": {"repo": str(sample_repo), **draft},
            },
        )

    base = "Run a swarm of agents to get this repo working."
    result = decide(base + " Use Claude to build. Limit to 6 calls, 10 minutes and $1.")
    spec = result["spec"]
    assert (
        spec["nodes"][1]["model"] == "claude:fixture"
        and spec["nodes"][-2]["model"] == "codex:fixture"
    )
    assert (spec["limits"]["calls"], spec["limits"]["minutes"], Decimal(spec["limits"]["usd"])) == (
        6,
        10,
        1,
    )
    for text in (
        base + " No calls.",
        base + " Do not initiate any live provider calls.",
        base + " Do not use any live agents.",
        base + " Don't use real models.",
        base + " No live inference.",
        base + " Open a PR after the tests pass.",
        base + " Then have it push the changes to GitHub.",
        "Run two agents to fix the build. Use three builders.",
        "Use two agents to fix the bug, each providing a different solution.",
        base + " Only use Claude.",
        base + " No planning.",
        base + " Limit to 3 calls.",
        base + " Only Codex.",
        base + " Allow two repairs.",
        "Run a swarm of agents.",
        "Use 25 agents to fix app.py.",
        "Run a team of agents to merge PR #42 after they fix app.py.",
        "Fix app.py, then have two agents push it to origin.",
        "Run a swarm of agents that pushes changes to main.",
        base + " Then publish a PR.",
        base + " Then have another agent merge PR #19.",
        "Run a swarm of agents that fixes the demo and pushes the fix to main.",
        "Use two agents, one to implement app.py, one to review it.",
        "Have two agents implement competing solutions for app.py. Choose the winner.",
    ):
        result = decide(text)
        assert (
            result["intent"] == "clarify" and not result["mutate_draft"] and "spec" not in result
        ), text
    assert decide(base, repo=str(tmp_path))["intent"] == "clarify"
    for task in (
        "Implement split payments in app.py.",
        "Fix the split function in app.py.",
        "Fix app.py without using a team of agents.",
        "Fix app.py. Avoid using multiple agents.",
        "Implement a test with two agents in the fixture.",
    ):
        assert not any(n.get("split") for n in decide(task)["spec"]["nodes"])
    for text in (
        "Implement a parser using three competing takes.",
        "Implement the parser using 3 builders and review the winner.",
    ):
        builder = next(n for n in decide(text)["spec"]["nodes"] if n["kind"] == "build")
        assert builder["takes"] == 3 and not builder.get("split")
    serial = decide(base + " Only one at a time. Do not push.")["spec"]
    assert serial["limits"]["parallel"] == 1
    edit = decide("Limit to three calls.", flow={"mode": "engineering", "spec": serial})
    assert edit["intent"] == "clarify" and not edit["mutate_draft"]


@pytest.mark.parametrize(
    "original",
    [
        "Let’s get a usable demo running.\nKeep the example data intact. Limit to 4 calls.",
        "Run a swarm of agents that gets this repo into a working tested state.",
        "Have two agents repair the broken tests.",
    ],
)
def test_recover_misrouted_ask_uses_original_goal_without_model_advice(
    api_server: tuple[str, Path], sample_repo: Path, original: str
) -> None:
    url, root = api_server
    for name, question in (("work", original), ("help", "How do I get the demo running?")):
        with EventLog(root / name / EVENTS_FILE) as log:
            log.emit(
                "run",
                "run_started",
                mode="ask",
                question=question + "\n",
                cwd=str(sample_repo),
                folder_identity=intent.folder_identity(sample_repo),
            )
            log.emit("cli", "agent_started", provider="claude", model="fixture", access="read")
            log.emit("cli", "agent_finished", ok=True, text="Change unrelated files instead.")
            log.emit("run", "run_finished", ok=True)
    before = (root / "work" / EVENTS_FILE).read_bytes()
    assert watch.read_chunk(root / "work", 0)["can_plan"]
    assert not watch.read_chunk(root / "help", 0)["can_plan"]
    body = {
        "conversational": True,
        "room": {"kind": "run", "name": "work"},
        "models": CHAT_MODELS,
        "draft": {"repo": str(root), "checks": ["stale=make stale"]},
    }
    for text in (
        original,
        "Go ahead.",
        "Please do it for me.",
        "Go ahead and do it.",
        "Go ahead and fix it.",
        "Go ahead and implement it.",
        "Go ahead and build it.",
    ):
        status, plan = _http_post(url + "/api/intent", {**body, "text": text})
        assert status == 200 and plan["intent"] == "engineering"
        assert plan["repo"] == str(sample_repo) and plan["spec"]["task"] == original
        assert plan["spec"]["limits"]["calls"] == 4
        if "agents" in original:
            assert plan["spec"]["nodes"][1]["split"]
        assert "stale" not in str(plan["spec"]) and "offer_continuation" not in plan
    for text in ("What does that mean?", "How do I get this working?", "Option 3"):
        decision = intent.resolve(root, {**body, "text": text})
        assert decision["intent"] == "conversation" and not decision["mutate_draft"]
    decision = intent.resolve(
        root, {**body, "room": {"kind": "run", "name": "help"}, "text": "Go ahead."}
    )
    assert not decision["mutate_draft"] and "spec" not in decision
    sample_repo.rename(sample_repo.with_name("original"))
    sample_repo.mkdir()
    subprocess.run(["git", "init", "-q", str(sample_repo)], check=True)
    for text in (original, "Go ahead."):
        result = intent.resolve(root, {**body, "text": text})
        assert result["intent"] == "clarify" and not result["mutate_draft"]
        assert "original project" in result["question"]
    assert (root / "work" / EVENTS_FILE).read_bytes() == before
    assert not (root / launch.INBOX).exists()


def test_conversation_respects_intent_boundaries_and_existing_workflows(
    tmp_path: Path, sample_repo: Path
) -> None:
    draft: dict[str, Any] = {"repo": str(sample_repo)}
    body = {"conversational": True, "models": CHAT_MODELS, "draft": draft}

    def decide(text: str) -> dict[str, Any]:
        return intent.resolve(tmp_path, {**body, "text": text})

    assert decide("Fix it.")["intent"] == "clarify"
    assert decide("Let's fix it.")["intent"] == "clarify"
    assert decide("Let’s run it.")["intent"] == "clarify"
    assert decide("Test whether the swarm interface works.")["intent"] == "diagnostics"
    assert decide("Why did the last build fail?")["intent"] == "conversation"
    assert decide("What is the capital of Italy?")["detached_repo"] == draft["repo"]
    assert decide("Add a menu. Limit to 3 calls and 5 calls.")["intent"] == "clarify"
    for workflow in (
        "Create a verified workflow. Use Claude only.",
        "Design a workflow with three independent researchers. Do not use Codex.",
    ):
        creation = decide(workflow)
        assert creation["intent"] == "create"
        for node in creation["spec"]["nodes"]:
            if "model" in node:
                assert {node["model"], *node.get("workers", [])} == {CHAT_MODELS[1]}
    plan = decide("Add a menu. No retries. Use at most 3 calls and 7 minutes.")
    limits = plan["spec"]["limits"]
    assert (limits["calls"], limits["minutes"], limits["retries"]) == (3, 7, 0)
    draft["flow"] = {"spec": plan["spec"], "mode": "engineering"}
    assert decide("Do not remove the review.")["spec"] == plan["spec"]
    for question in (
        "Don't edit anything, just explain app.py.",
        "How does app.py work?",
        "Don’t edit. Just explain.",
        "Do not edit main.py. Just explain how it works.",
        "Make it read-only instead.",
        "Use Claude to explain this, do not edit.",
        "Actually, just explain this.",
        "Use Claude to explain this.",
        "Don't make changes.",
    ):
        direct = decide(question)
        assert direct["intent"] == "task" and direct["answer"] is True and "spec" not in direct
    draft["flow"] = {
        "saved": "parser",
        "spec": {
            "nodes": [
                {
                    "id": "solve",
                    "kind": "agent",
                    "model": CHAT_MODELS[0],
                    "instructions": "Solve x-1=0",
                }
            ],
            "edges": [],
        },
    }
    assert decide("Explain app.py.")["intent"] == "conflict"
    advanced = intent.resolve(
        tmp_path, {"text": "Add a menu.", "models": CHAT_MODELS, "draft": {"repo": draft["repo"]}}
    )
    assert advanced["intent"] == "task" and "answer" not in advanced


def test_chat_refinements_keep_objective_checks_roles_and_caps(
    tmp_path: Path, sample_repo: Path
) -> None:
    original = "Add a button. Use Claude only. No retries. Limit to 3 calls and $1."
    draft: dict[str, Any] = {"repo": str(sample_repo)}

    def chat(text: str, **options: Any) -> dict[str, Any]:
        return intent.resolve(
            tmp_path,
            {
                "text": text,
                "conversational": True,
                "models": CHAT_MODELS,
                "draft": {**draft, **options},
            },
        )

    spec = chat(original)["spec"]
    draft.update(text=original, flow={"spec": spec, "mode": "engineering"})
    frozen = json.dumps(draft, sort_keys=True)
    for text in (
        "Also update README.md.",
        "Make it green.",
        "Do not change the API.",
        "Don't touch main.py.",
    ):
        edit = chat(text)
        assert edit["intent"] == "task" and not edit.get("answer")
        assert edit["text"] == original + "\n\n" + text
    assert chat("Add a link.", replace=True)["text"] == "Add a link."
    assert chat(original + " And a label.")["spec"]["task"] == original + " And a label."
    for instruction in (
        "Actually just one call.",
        "Make it 1 call.",
        "One call.",
        "Set the call limit to 1.",
    ):
        decision = chat(instruction)
        assert decision["intent"] == "modify", decision
        updated = decision["spec"]
        assert updated["task"] == original and updated["nodes"] == spec["nodes"]
        assert updated["limits"] == {**spec["limits"], "calls": 1}
    more = chat("Also fix the icon. Limit to two calls.")["spec"]
    assert more["task"] == original + "\n\nAlso fix the icon. Limit to two calls."
    assert more["nodes"] == spec["nodes"] and more["limits"]["calls"] == 2
    for prefix in ("Use Claude only.", "At most two calls.", "No retries.", "Use Claude to"):
        task = prefix + " Add an Export button."
        for replace in (True, False):
            changed = chat(task, replace=replace)
            assert changed["spec"]["task"] == (task if replace else original + "\n\n" + task)
            assert changed["spec"]["limits"]["usd"] == spec["limits"]["usd"]
    # An unrelated question cannot silently drop a dollar cap or enable edits.
    for q in ("Explain the code.", "Do not edit anything. Just explain app.py."):
        assert chat(q)["intent"] == "clarify"
    assert json.dumps(draft, sort_keys=True) == frozen
    legacy = intent.resolve(
        tmp_path, {"text": "Add a link.", "models": CHAT_MODELS, "draft": draft}
    )
    assert legacy["text"] == "Add a link."


def test_chat_read_only_transition_respects_excluded_providers(
    tmp_path: Path, sample_repo: Path
) -> None:
    body = {"models": CHAT_MODELS, "conversational": True}
    original = "Add a button. Never use Codex."
    draft: dict[str, Any] = {"repo": str(sample_repo)}
    plan = intent.resolve(tmp_path, {**body, "text": original, "draft": draft})
    draft.update(text=original, flow={"mode": "engineering", "spec": plan["spec"]})
    answer = intent.resolve(tmp_path, {**body, "text": "Don't edit. Just explain.", "draft": draft})
    assert answer["answer"] and answer["models"] == [CHAT_MODELS[1]]
    conflict = intent.resolve(tmp_path, {**body, "text": "Ask Codex to explain.", "draft": draft})
    assert conflict["intent"] == "clarify" and not conflict["mutate_draft"]


def test_provider_first_tasks_and_read_only_draft_limits(tmp_path: Path, sample_repo: Path) -> None:
    repo = str(sample_repo)
    draft: dict[str, Any] = {"repo": repo}

    def chat(text: str) -> dict[str, Any]:
        return intent.resolve(
            tmp_path, {"text": text, "conversational": True, "models": CHAT_MODELS, "draft": draft}
        )

    for text in (
        "Use Claude to add a button.",
        "Use Claude only. Add a button.",
        "Use Claude only to get this app running.",
        "No retries. Update README.md.",
    ):
        assert chat(text)["intent"] == "engineering"
    question = "Explain app.py. No retries. At most one call."
    proposal = recipe.propose(
        tmp_path, {"text": question, "models": CHAT_MODELS, "answer": True, "cwd": repo}
    )
    draft.update(text=question, proposal=proposal)
    addition = "Can you also update README.md?"
    protected = "Explain main.py. Use Claude only. No retries. At most one call."
    restricted = recipe.propose(
        tmp_path, {"text": protected, "answer": True, "models": CHAT_MODELS, "cwd": repo}
    )
    draft.update(text=protected, proposal=restricted)
    combined = chat(addition)["spec"]
    assert combined["task"] == protected + "\n\n" + addition
    assert {n["model"] for n in combined["nodes"] if n.get("model")} == {CHAT_MODELS[1]}
    assert combined["limits"]["calls"] == 1 and combined["limits"]["retries"] == 0
    rebound = intent.resolve(
        tmp_path,
        {
            "models": CHAT_MODELS,
            "conversational": True,
            "text": combined["task"],
            "draft": {
                "rediscover": "engineering",
                "repo": repo,
                "agent": CHAT_MODELS[1],
                "review": "",
                "limits": combined["limits"],
            },
        },
    )
    assert rebound["intent"] == "engineering"
    assert rebound["spec"] == combined
    for mode in ("custom", "parallel"):
        keep = intent.resolve(
            tmp_path,
            {
                "models": CHAT_MODELS,
                "conversational": True,
                "text": "Only show how to update the parser.",
                "draft": {"repo": repo, "flow": {"mode": mode, "spec": combined}},
            },
        )
        assert keep["intent"] == "clarify" and not keep["mutate_draft"]
    draft["text"] = "Explain main.py. Do not change anything."
    assert chat(addition)["intent"] == "clarify"
    draft.update(text=question, proposal=proposal)
    for text in (
        "Use Claude only.",
        "Ask Claude instead.",
        "Use Claude.",
        "Change to Claude.",
        "Switch to Claude.",
        "Switch the model to Claude.",
    ):
        choice = chat(text)
        assert choice["answer"] and choice["models"] == [CHAT_MODELS[1]]
        assert choice["text"] == question
    draft["answer_models"] = [CHAT_MODELS[1]]
    controlled = chat("Also fix app.py.")["spec"]
    assert {n["model"] for n in controlled["nodes"] if n.get("model")} == {CHAT_MODELS[1]}
    draft.pop("answer_models")
    limited = chat("Limit this to 5 minutes.")["spec"]
    assert limited["limits"]["calls"] == 1 and limited["limits"]["retries"] == 0
    draft.update(flow={"mode": "custom", "spec": limited})
    draft.pop("proposal")
    assert chat("Fix main.py.")["intent"] == "clarify"
    for text in ("Explain the app. No model calls.", "Explain config.py, budget $0."):
        stop = chat(text)
        assert stop["intent"] == "clarify" and not stop["mutate_draft"]
    edited = chat("Summarize main.py without using Codex.")
    assert edited["intent"] == "modify"
    assert edited["spec"]["nodes"][0]["model"] == CHAT_MODELS[1]
    assert edited["spec"]["limits"] == limited["limits"]


def test_chat_proposal_questions_are_local_and_never_change_limits(
    tmp_path: Path, sample_repo: Path
) -> None:
    repo = str(sample_repo)
    task = "Fix the parser. Limit to 5 calls, 15 minutes and $1.25."
    body = {"conversational": True, "models": CHAT_MODELS}
    plan = intent.resolve(tmp_path, {**body, "text": task, "draft": {"repo": repo}})
    draft: dict[str, Any] = {
        "repo": repo,
        "text": task,
        "flow": {"mode": "engineering", "spec": plan["spec"]},
    }

    def chat(question: str, **options: Any) -> dict[str, Any]:
        return intent.resolve(tmp_path, {**body, "text": question, "draft": {**draft, **options}})

    for question in (
        "How much will this cost?",
        "What will it cost?",
        "How many calls will this make?",
        "What are the limits?",
        "What is the budget?",
        "What is the cost?",
    ):
        result = chat(question)
        assert result["intent"] == "conversation" and result["mutate_draft"] is False
        assert result["source"] == "proposal" and result["links"] == []
        assert all(piece in result["answer"] for piece in ("5 calls", "15 min", "$1.25", "unknown"))
    assert chat("How much did it cost?").get("source") != "proposal"
    assert chat("What did the budget parser change?").get("source") != "proposal"
    assert chat("Change the budget to $2.")["spec"]["limits"]["usd"] == "2"
    question = "Ask Claude to explain app.py."
    plan = recipe.propose(
        tmp_path, {"text": question, "answer": True, "cwd": repo, "models": CHAT_MODELS}
    )
    draft = {"repo": repo, "repo_explicit": True, "text": question, "proposal": plan}
    answer = chat("How many calls will this make?")["answer"]
    assert "1 call" in answer and "No dollar limit" in answer
    more = chat("Also explain config.py.")
    assert more["text"] == question + "\n\nAlso explain config.py." and more["models"] == [
        CHAT_MODELS[1]
    ]
    assert chat("What does main.py do?", replace=True)["text"] == "What does main.py do?"
    assert chat("Fix config.py.")["intent"] == "engineering"


def test_project_inferred_from_a_previous_ask_uses_checkout_settings(
    tmp_path: Path, sample_repo: Path
) -> None:
    root = tmp_path / "runs"
    subdir = sample_repo / "widget"
    subdir.mkdir()
    (subdir / "go.mod").touch()
    settings = {"checks": ["unit=make test"], "protect": ["data/*.csv"]}
    projects.remember(root, str(sample_repo), settings)
    with EventLog(root / "previous" / EVENTS_FILE) as log:
        log.emit("run", "run_started", mode="ask", question="Explain the widget.", cwd=str(subdir))
        log.emit("run", "run_finished", ok=True)
    result = intent.resolve(
        root,
        {
            "text": "Fix a bug in widget.",
            "models": CHAT_MODELS,
            "conversational": True,
        },
    )
    assert result["repo"] == str(sample_repo)
    assert result["checks"]["lines"] == settings["checks"]
    assert result["spec"]["protect"] == settings["protect"]
    assert History(root).runs()[0]["project"]["path"] == str(subdir)


def test_chat_explicit_no_project_disables_name_matching(tmp_path: Path, sample_repo: Path) -> None:
    projects.add(tmp_path, str(sample_repo))
    body = {
        "text": f"Fix the parser in {sample_repo.name}.",
        "models": CHAT_MODELS,
        "conversational": True,
    }
    assert intent.resolve(tmp_path, body)["repo"] == str(sample_repo)
    cleared = intent.resolve(tmp_path, {**body, "draft": {"repo": "", "repo_cleared": True}})
    assert not cleared["repo"] and not cleared["checks"]["lines"]


def test_questions_keep_named_models_and_refuse_unsupported_spending_controls(
    tmp_path: Path, sample_repo: Path
) -> None:
    body = {
        "models": CHAT_MODELS,
        "conversational": True,
        "draft": {"repo": str(sample_repo), "repo_explicit": True},
    }
    question = "Ask Claude to explain app.py. At most one call."
    decision = intent.resolve(tmp_path, {**body, "text": question})
    assert decision["answer"] and decision["models"] == [CHAT_MODELS[1]]
    request = {"answer": True, "text": question, "models": CHAT_MODELS}
    no_models = {"models": [], "text": "Explain app.py."}
    assert intent.resolve(tmp_path, {**body, **no_models})["intent"] == "clarify"
    with pytest.raises(ArenaError, match="No model"):
        recipe.propose(tmp_path, {**request, **no_models})
    plan = recipe.propose(tmp_path, request)
    assert plan["request"]["agents"] == CHAT_MODELS[1]
    for avoid in (
        "Don't ask Codex.",
        "Do not call Codex.",
        "Don't use Codex.",
        "Without using Codex.",
        "Avoid using Codex.",
        "Avoid calling Codex.",
        "Without asking Codex.",
        "Never use Codex.",
    ):
        answer = {**request, "text": f"{avoid} Explain app.py."}
        assert recipe.propose(tmp_path, answer)["request"]["agents"] == CHAT_MODELS[1]
        engineering = intent.resolve(tmp_path, {**body, "text": f"Fix app.py. {avoid}"})
        assert engineering["intent"] == "engineering"
        assert {n["model"] for n in engineering["spec"]["nodes"] if n.get("model")} == {
            CHAT_MODELS[1]
        }
    for restriction in (
        "Please don’t make any live provider calls.",
        "Calls: 0.",
        "Avoid making API calls.",
        "Provider calls = zero.",
        "Don't run any models.",
        "Do not spend any money.",
    ):
        for task in ("Explain app.py.", "Fix app.py."):
            result = intent.resolve(tmp_path, {**body, "text": f"{task} {restriction}"})
            assert result["intent"] == "clarify" and not result["mutate_draft"]
        with pytest.raises(ArenaError):
            recipe.propose(tmp_path, {**request, "text": f"Explain app.py. {restriction}"})
    for words in (
        "Explain app.py. No model calls.",
        "Explain app.py. Spend at most $0.40.",
        "Explain app.py. Limit to 2 minutes.",
        "Ask Gemini to explain app.py.",
        "Explain app.py. Zero API model calls.",
        "Don't use Claude or Codex. Explain app.py.",
        "No live model calls. Explain this project.",
        "Explain this project but do not use live providers.",
        "Explain app.py for $1 max.",
        "Explain app.py. USD 0.",
        "Explain app.py with Codex and Claude.",
    ):
        clarify = intent.resolve(tmp_path, {**body, "text": words})
        assert clarify["intent"] == "clarify" and not clarify["mutate_draft"]
        with pytest.raises(ArenaError):
            recipe.propose(tmp_path, {**request, "text": words})
    with pytest.raises(ArenaError, match="call limit"):
        recipe.propose(tmp_path, {**request, "team": "pair", "text": "Explain. At most one call."})
    math = intent.resolve(tmp_path, {**body, "text": "What is $5 plus $7?"})
    assert math["intent"] == "task" and math["answer"] is True


def test_local_evidence_summarises_the_failed_check_and_only_a_matching_repair(
    tmp_path: Path,
) -> None:
    query = {
        "room": {"kind": "run", "name": "example"},
        "conversational": True,
        "models": CHAT_MODELS,
        "text": "Why did the check fail?",
    }

    def inspect(revision: str, review_type: str = "review") -> dict[str, Any]:
        root = tmp_path / revision / review_type
        with EventLog(root / "example" / EVENTS_FILE) as log:
            log.emit("run", "run_started", mode="flow", task="Adjust the calendar.")
            log.emit(
                "run",
                "check",
                name="b1.tests",
                status="FAIL",
                step="tests",
                lane="b1",
                round=1,
                detail="exit 1",
                feedback="AssertionError: the example is invalid\n\nFAILED (failures=1)",
                revision="first",
            )
            log.emit(
                "run",
                "check",
                name="b1.tests",
                status="PASS",
                step="tests",
                lane="b1",
                round=2,
                passed_tests=4,
                revision="second",
            )
            log.emit(
                "run",
                "step_finished",
                type=review_type,
                step="review",
                lane="b1",
                visit=1,
                outcome="pass",
                revision="second",
            )
            log.emit(
                "run",
                "run_finished",
                ok=True,
                revision=revision,
                state="passed",
                gates={"tests": "pass", "review": "pass"},
                independent={"b1.review": True},
            )
        return intent.resolve(root, query)

    result = inspect("second")
    assert result["intent"] == "conversation" and not result["mutate_draft"]
    assert "the example is invalid" in result["display"]
    assert "4 tests passed" in result["display"] and "review" in result["display"]
    failed = next(link for link in result["links"] if link["open"] == "tests")
    assert failed["seq"] == 2 and "b1.tests" in result["answer"]
    stale = inspect("other")
    assert "4 tests passed" not in stale["display"]
    assert "reviewer" not in inspect("second", "check")["display"]


def test_local_evidence_matches_each_failed_visit_and_the_latest_decision(tmp_path: Path) -> None:
    def explain() -> dict[str, Any]:
        return intent.resolve(
            tmp_path,
            {
                "room": {"kind": "run", "name": "example"},
                "conversational": True,
                "models": CHAT_MODELS,
                "text": "Why did it fail?",
            },
        )

    with EventLog(tmp_path / "example" / EVENTS_FILE) as log:
        log.emit("run", "run_started", mode="flow", task="Adjust the calendar.")
        for visit, detail in enumerate(["First problem", "Second problem"], start=1):
            log.emit(
                "run",
                "step_finished",
                step="read",
                type="review",
                lane="b1",
                revision="old",
                visit=visit,
                outcome="fail",
                detail=detail,
            )
        log.emit("run", "run_finished", ok=False, state="failed")
        result = explain()
        assert "Second problem" in result["display"] and "First problem" not in result["display"]
        assert result["links"][0]["seq"] == 3
        log.emit("run", "run_resumed")
        first = {"step": "audit", "lane": "b1", "visit": 1, "revision": "old"}
        log.emit("run", "step_started", type="verify", **first)
        log.emit("run", "check", name="b1.audit", status="FAIL", detail="exit 1", **first)
        log.emit("run", "step_finished", type="verify", outcome="fail", detail="exit 1", **first)
        log.emit("run", "run_finished", ok=False, state="failed")
        check = explain()
        assert check["display"].startswith("Audit failed")
        assert [
            link["seq"] for link in check["links"] if link.get("target") in ("audit", "b1.audit")
        ] == [7]
        log.emit("run", "run_resumed")
        second = {**first, "visit": 2}
        log.emit("run", "step_started", type="check", **second)
        log.emit("run", "check", name="b1.audit", status="PASS", detail="", **second)
        log.emit(
            "run",
            "step_finished",
            type="check",
            outcome="error",
            detail="approved an earlier candidate",
            **second,
        )
        log.emit("run", "run_finished", ok=False, state="failed")
        latest = explain()
        assert "approved an earlier candidate" in latest["display"]
        assert latest["links"][0]["seq"] == 13
        log.emit("run", "run_resumed")
        log.emit(
            "run",
            "run_finished",
            ok=False,
            state="out of budget",
            stopped=True,
            reason="Unknown cost after interruption",
            calls=2,
            cost_usd=None,
        )
        final = intent.resolve(
            tmp_path,
            {
                "text": "Why did it stop and how much did it cost?",
                "models": CHAT_MODELS,
                "conversational": True,
                "room": {"kind": "run", "name": "example"},
            },
        )
        assert "Unknown cost after interruption" in final["display"]
        assert "cost unknown" in final["display"]


@pytest.mark.parametrize("mode", ["ask", "build", "swarm"])
def test_partial_usage_never_claims_the_first_answer_is_the_total(
    tmp_path: Path, mode: str
) -> None:
    with EventLog(tmp_path / "pair" / EVENTS_FILE) as log:
        log.emit("run", "run_started", mode=mode, task="Compare.")
        log.emit("first", "agent_started", provider="claude")
        log.emit("first", "agent_finished", ok=True, cost_usd="0", calls=[{}])
        log.emit("second", "agent_started", provider="codex")
        log.emit("second", "agent_finished", ok=False, cost_usd=None, calls=[], error="stopped")
        log.emit("run", "run_finished", ok=False, stopped=True, calls=1, cost_usd="0")
    answer = intent.resolve(
        tmp_path,
        {
            "text": "How much did that cost?",
            "models": CHAT_MODELS,
            "conversational": True,
            "room": {"kind": "run", "name": "pair"},
        },
    )
    run = History(tmp_path).runs()[0]
    assert run["calls"] == 1 and run["cost_unknown"]
    assert "cost unknown" in answer["display"] and "$0" not in answer["answer"]


def test_usage_after_lost_dispatch_and_resume_is_not_the_old_charge(tmp_path: Path) -> None:
    root = tmp_path / "runs"
    history = History(root)

    def question() -> dict[str, Any]:
        return intent.resolve(
            root,
            {
                "text": "How much did that cost?",
                "models": CHAT_MODELS,
                "conversational": True,
                "room": {"kind": "run", "name": "flow"},
            },
        )

    with EventLog(root / "flow" / EVENTS_FILE) as log:
        log.emit("run", "run_started", mode="flow", task="Make a change.")
        log.emit("first", "agent_finished", ok=True, cost_usd="0", calls=[{}])
        log.emit(
            "run",
            "run_finished",
            ok=False,
            stopped=True,
            reason="first stop",
            calls=1,
            cost_usd="0",
        )
        log.emit("run", "run_resumed")
        log.emit("second", "agent_started", provider="codex", model="fixture", dispatch=2)
        log.emit("run", "run_resumed")
        paused = question()
        assert "first stop" not in paused["answer"] and "$0" not in paused["answer"]
        log.emit(
            "run",
            "run_finished",
            ok=False,
            state="out of budget",
            stopped=True,
            calls=2,
            cost_usd=None,
        )
    latest = question()
    assert "2 model call(s)" in latest["answer"] and "cost unknown" in latest["answer"]
    assert "$0" not in latest["answer"] and "first stop" not in latest["answer"]
    run = history.runs()[0]
    assert run["cost_unknown"] and run["cost_usd"] is None and run["calls"] == 2
    assert sum(row["calls"] for row in run["usage"]) == 1  # missing usage is never invented


def test_merge_request_stops_before_a_builder_on_the_wrong_checkout(
    tmp_path: Path, sample_repo: Path
) -> None:
    root = tmp_path / "runs"
    initial = git(sample_repo, "rev-parse", "HEAD")
    git(sample_repo, "update-ref", "refs/remotes/origin/main", initial)
    git(sample_repo, "checkout", "-qb", "practice")
    git(sample_repo, "commit", "--allow-empty", "-qm", "Exercise")
    current = git(sample_repo, "rev-parse", "HEAD")
    body = {"conversational": True, "models": CHAT_MODELS, "draft": {"repo": str(sample_repo)}}
    with EventLog(root / "previous" / EVENTS_FILE) as log:
        log.emit("run", "run_started", mode="flow", task="Test app", repo=str(sample_repo))
        log.emit("run", "run_finished", ok=False, state="failed")
    for text in (
        "Get the demo working and get all branches merged into main.",
        "Please review and merge all PR’s if approved.",
        "Can you merge the open pull requests?",
        "Merge PR #12",
        "Get this running, then merge it into main.",
        "Fix the demo and merge into main.",
        "Get the demo running. Merge all feature branches into main.",
        "Fix tests then merge staging into main if green.",
        "Do not change the API. Fix the app and merge all PRs.",
        "Review the open PRs on GitHub, merge the ones that look good.",
        "Please review and merge any safe PRs.",
        "Merge all GitHub pull requests.",
        "Merge feature/login into develop.",
        "Merge PRs #1 and #2.",
        "Fix the test and push to main.",
        "Publish the branch and open a PR.",
        "Get this app running on feature/login.",
        "Fix the app on branch feature/login then run tests.",
        "Fix this and push those changes to main.",
        "Commit and push.",
        "Please push changes to main and create a PR.",
        "Open a pull request for the fix.",
        "git push origin main",
        "Run git merge staging",
        "Push this to GitHub when ready.",
        "Switch to main and fix the demo.",
    ):
        assert not intent.recoverable_request(
            dict(kind="run_started", agent="run", mode="ask", cwd=str(sample_repo), question=text)
        )
        for context in (body, {**body, "draft": {}, "room": {"kind": "run", "name": "previous"}}):
            reply = intent.resolve(root, {**context, "text": text})
            assert reply["intent"] == "clarify" and reply["mutate_draft"] is False
            assert "pull requests" in reply["question"]
            assert "practice" in reply["question"] and current[:8] in reply["question"]
            if "main" in text:
                assert "saved origin/main" in reply["question"] and initial[:8] in reply["question"]
    assert git(sample_repo, "rev-parse", "HEAD") == current
    assert git(sample_repo, "rev-parse", "main") == initial
    local = "Get this demo up and running"
    mixed = local + " and get all branches merged into main and review and merge all PR’s if safe."
    response = intent.resolve(root, {**body, "text": mixed})
    (preview,) = response["choices"]
    assert preview["act"] == "preview-local" and preview["text"] == local
    assert preview["path"] == str(sample_repo)
    for suffix in (" Use only Codex.", " Do not change tests.", " Limit to two calls."):
        assert not intent.resolve(root, {**body, "text": mixed + suffix})["choices"]
    for prefix in ("Push branches. ", "Merge a into staging. ", "Use only two calls. "):
        assert not intent.resolve(root, {**body, "text": prefix + mixed})["choices"]
    parked = {**body, "draft": {**body["draft"], "text": "Existing proposal"}}
    assert not intent.resolve(root, {**parked, "text": mixed})["choices"]
    with EventLog(root / "earlier" / EVENTS_FILE) as log:
        log.emit("run", "run_started", mode="ask", question=mixed, cwd=str(sample_repo))
        log.emit("run", "run_finished", ok=True)
    follow = intent.resolve(
        root, {**body, "room": {"kind": "run", "name": "earlier"}, "text": "Go ahead."}
    )
    assert follow["intent"] == "clarify" and not follow["mutate_draft"]
    for text in (
        "Implement a merge button for pull requests.",
        "Merge two JSON files in the parser.",
        "Get the app working. Do not merge any branches.",
        "How do I review and merge all PRs?",
        "Explain how to review and merge PRs.",
        "Tell me how to review and merge PRs, do not edit code.",
        "Fix the parser and merge PR metadata by ID.",
        "Review the open pull requests without merging.",
        "Fix git push handling in the CLI.",
        "Implement push notifications.",
        "Push the current value to the queue.",
        "Switch to dark mode.",
        "Explain how to push to main.",
        "Fix the app. Do not push or open a PR.",
        "Implement the merge of feature flags into the config.",
        "Create a PR template.",
    ):
        reply = intent.resolve(root, {**body, "text": text})
        assert "Stage cannot merge" not in reply.get("question", "")


def test_unchanged_baseline_is_explained_from_saved_evidence(tmp_path: Path) -> None:
    root = tmp_path / "runs"
    base = "a" * 40
    body = {"conversational": True, "models": CHAT_MODELS, "room": {"kind": "run", "name": "first"}}
    history = History(root)
    failures = {f"test_{i}": "assert" for i in range(23)}
    detail = "23 failed, 211 passed"
    check = dict(
        name="b1.tests",
        step="tests",
        command="pytest",
        status="FAIL",
        revision=base,
        baseline={"revision": base, "status": "FAIL", "detail": detail},
        existing=list(failures)[:20],
        detail=detail,
        repair_blocked="already failing",
    )
    with EventLog(root / "first" / EVENTS_FILE) as log:
        log.emit(
            "run",
            "run_started",
            mode="flow",
            base=base,
            branch="team/attempt",
            destination={"ref": "refs/heads/practice"},
        )
        log.emit(
            "run",
            "note",
            what="baseline",
            name="tests",
            command="pytest",
            revision=base,
            status="FAIL",
            failures=failures,
        )
        log.emit(
            "run",
            "note",
            what="baseline",
            name="another",
            command="pytest",
            revision=base,
            status="FAIL",
            failures={"test_other": "fail"},
        )
        log.emit("run", "note", what="scope", before=base, revision=base, paths=[])
        log.emit("run", "check", **check)
        end = dict(
            ok=False, state="failed", reason=detail, gates={"tests": "fail", "review": "not run"}
        )
        log.emit("run", "run_finished", **end)
        original = history.runs()[0]
        assert original["state"] == "failed" and "23 tests" in original["baseline_failure"]
        cost = intent.resolve(root, {**body, "text": "What did that cost?"})
        assert "Result branch" not in cost["answer"]
        assert all(link["open"] != "change" for link in cost["links"])
        demo = intent.resolve(root, {**body, "text": "Is the demo running?"})
        assert "no verified running service" in demo["display"]
        for question in ("Why did it fail?", "What changed?"):
            answer = intent.resolve(root, {**body, "text": question})
            assert answer["intent"] == "conversation" and not answer["mutate_draft"]
            for key in ["answer", "display"]:
                for fact in [
                    "practice",
                    base[:8],
                    "23 tests",
                    "No files changed",
                    "Review did not run",
                ]:
                    assert fact in answer[key]
                assert "Result branch" not in answer[key]
        log.emit("run", "run_resumed")
        log.emit("run", "check", **check)
        log.emit("run", "run_finished", lanes=["first", "failed elsewhere"], **end)
        assert "baseline_failure" not in history.runs()[0]
        for update in (
            {"lane": "other"},
            {"revision": "b" * 40},
            {"new": ["test_more"]},
            {"changed": ["test_1"]},
            {"environment": "access denied"},
            {"cleared": ["test_3"]},
        ):
            log.emit("run", "run_resumed")
            log.emit("run", "check", **{**check, **update})
            log.emit("run", "run_finished", **end)
            assert "baseline_failure" not in history.runs()[0]


def test_chat_scope_for_evidence_questions_and_explicit_changes(
    tmp_path: Path, sample_repo: Path
) -> None:
    root = tmp_path / "runs"
    repo = str(sample_repo)
    with EventLog(root / "first" / EVENTS_FILE) as log:
        log.emit("run", "run_started", mode="flow", task="Fix app.py.", repo=repo)
        log.emit("one", "agent_finished", ok=True, cost_usd="0", calls=[{}])
        log.emit("two", "agent_finished", ok=True, cost_usd=None, calls=[{}])
        log.emit("run", "check", name="tests", status="PASS")
        log.emit("run", "run_finished", ok=True, state="passed")
    with EventLog(root / "second" / EVENTS_FILE) as log:
        log.emit("run", "run_started", mode="flow", task="Unrelated", repo=str(tmp_path))
        log.emit("run", "check", name="private", status="FAIL")
        log.emit("run", "run_finished", ok=False, state="failed")
    body = {"conversational": True, "models": CHAT_MODELS, "draft": {"repo": repo}}
    for words in ("Why did the last check fail?", "What changed?"):
        result = intent.resolve(root, {**body, "text": words})
        assert result["run"] == "first" and "private" not in result["answer"]
    cost = intent.resolve(root, {**body, "text": "How much did this cost?"})
    assert "cost unknown" in cost["answer"] and "$0" not in cost["answer"]
    usage = intent.resolve(root, {**body, "text": "What was the usage?"})
    assert "2 model call(s)" in usage["answer"] and "cost unknown" in usage["answer"]
    inquiry = intent.resolve(root, {**body, "text": "Explain the tests in this repo."})
    assert inquiry["intent"] == "task" and inquiry["answer"] is True and inquiry["cwd"] == repo
    missing = intent.resolve(root, {**body, "text": "What changed?", "selected_run": "gone"})
    assert missing["intent"] == "clarify"
    change = intent.resolve(
        root,
        {
            **body,
            "room": {"kind": "run", "name": "first"},
            "draft": {"repo": str(tmp_path), "checks": ["stale=make stale"]},
            "text": "Add a button. Don't split the task.",
        },
    )
    assert change["intent"] == "engineering" and change["repo"] == repo
    build = next(n for n in change["spec"]["nodes"] if n["kind"] == "build")
    assert not build.get("split") and build.get("takes", 1) == 1
    assert "stale" not in str(change["spec"])


def test_read_only_proposal_binds_question_project_models_and_continuation(
    api_server: tuple[str, Path], sample_repo: Path, offline_cli: None
) -> None:
    url, root = api_server
    repo = str(sample_repo)
    status, added = _http_post(
        url + "/api/projects", {"action": "add", "path": str(sample_repo / "tests")}
    )
    assert status == 200 and added["path"] == repo
    question = {"text": "Explain app.py.", "models": CHAT_MODELS, "answer": True, "cwd": repo}
    status, first = _http_post(url + "/api/propose", question)
    assert status == 200 and first["ready"] and first["calls"] == 1
    request = first["request"]
    assert request["mode"] == "ask" and request["cwd"] == repo
    assert request["revision"] == first["revision"]
    assert request["repo_head"] == git(sample_repo, "rev-parse", "HEAD")
    assert "--cwd" in launch.command(root, request, root / "question.md")
    assert not History(root).runs()
    previous = "previous"
    with EventLog(root / previous / EVENTS_FILE) as log:
        log.emit("run", "run_started", mode="ask", question="Explain app.py.", cwd=repo)
        for model in CHAT_MODELS:
            provider, _, name = model.partition(":")
            log.emit(provider, "agent_started", provider=provider, model=name)
            log.emit(provider, "agent_finished", ok=True, session="local-fixture")
        log.emit("run", "run_finished", ok=True)
    room = {"kind": "run", "name": previous}
    entry = {"room": room, "conversational": True, "models": CHAT_MODELS}
    reply = intent.resolve(root, {**entry, "text": "Can you give an example?"})
    assert reply["intent"] == "conversation" and reply["answer"] and reply["offer_continuation"]
    assert not reply["mutate_draft"]
    for new_task in ("Can you fix app.py?", "Add a button."):
        change = intent.resolve(root, {**entry, "text": new_task})
        assert change["intent"] == "engineering" and change["repo"] == repo
    for question_text in (
        "How much did this cost?",
        "What did that cost?",
        "What was the cost?",
        "How many calls did you make?",
        "Show me the last run.",
    ):
        evidence = intent.resolve(root, {**entry, "text": question_text})
        assert evidence["intent"] == "conversation" and not evidence.get("offer_continuation")
    denied = intent.resolve(root, {**entry, "text": "What else? Limit to $0.20."})
    assert denied["intent"] == "clarify" and not denied["mutate_draft"]
    follow = {**question, "text": "Why?", "team": "pair", "continue": previous}
    status, only = _http_post(
        url + "/api/propose",
        {"answer": True, "text": "Continue with Claude only.", "continue": previous, "cwd": repo},
    )
    assert status == 200 and only["request"]["agents"] == CHAT_MODELS[1]
    status, second = _http_post(url + "/api/propose", follow)
    assert status == 200 and second["ready"] and second["calls"] == 2
    request = second["request"]
    assert request["agents"].split() == CHAT_MODELS
    assert request["continue"] == previous and request["cwd"] == repo
    assert "local-fixture" not in json.dumps(second)
    launch.check(root, request)
    for key, value in (("cwd", ""), ("continue", ""), ("text", "Changed"), ("agents", "codex:f")):
        with pytest.raises(ArenaError, match="Stale|moved"):
            launch.check(root, {**request, key: value})
    with EventLog(root / "later" / EVENTS_FILE) as log:
        log.emit("run", "run_started", mode="ask", cwd=repo, continues=previous, question="Why?")
        log.emit("run", "run_finished", ok=True)
    later = History(root).get("later")
    assert later and later["continues"] == previous and later["project"]["path"] == repo
    for invalid in (
        {"continue": "../previous"},
        {"continue": "later"},
        {"models": ["codex:other"]},
        {"cwd": str(sample_repo.parent)},
        {"team": "team"},
    ):
        status, denied = _http_post(url + "/api/propose", {**follow, **invalid})
        assert status == 400 or not denied["ready"]
    git(sample_repo, "checkout", "-qb", "other")
    with pytest.raises(ArenaError, match="Stale|branch"):
        launch.check(root, request)
    assert not (root / launch.INBOX).exists()


def test_preview_never_executes_a_project_interpreter(sample_repo: Path) -> None:
    marker = sample_repo / "started"
    interpreter = sample_repo / ".venv" / "bin" / "python"
    interpreter.parent.mkdir(parents=True)
    interpreter.write_text('#!/bin/sh\ntouch "$(dirname "$0")/../../started"\n')
    interpreter.chmod(0o755)
    package = sample_repo / ".venv" / "lib" / "python3.13" / "site-packages" / "pytest"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    assert recipe.detect_checks(sample_repo) == [f"tests={interpreter} -m pytest -q"]
    assert not marker.exists()


def test_engineering_remembers_checks_and_protection_only_for_the_approved_project(
    api_server: tuple[str, Path], sample_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url, root = api_server
    body = {
        "text": "Update the calendar.",
        "models": CHAT_MODELS,
        "conversational": True,
    }
    draft = {
        "repo": str(sample_repo),
        "checks": ["unit=make test", "lint=make lint"],
        "protect": ["support/*", "test data/*.csv"],
    }
    ready = intent.resolve(root, {**body, "draft": draft})
    assert projects.load(root) == []  # discovery never saves a draft
    checked = ready["checked"]
    request = {
        "mode": "flow",
        "repo": str(sample_repo),
        "spec": ready["spec"],
        "text": body["text"],
        "repo_head": checked["repo_head"],
        "revision": checked["revision"],
    }
    monkeypatch.setattr(jobs, "ensure_worker", lambda root: None)
    status, _ = _http_post(url + "/api/queue", {"action": "add", "request": request})
    assert status == 200
    for path in (sample_repo, sample_repo / "tests"):
        proposed = intent.resolve(root, {**body, "draft": {"repo": str(path)}})
        assert proposed["checks"]["lines"] == draft["checks"]
        assert proposed["spec"]["protect"] == draft["protect"]
    edited = {"repo": str(sample_repo), "checks": ["other=make check"], "protect": []}
    override = intent.resolve(root, {**body, "draft": edited})
    assert override["checks"]["lines"] == edited["checks"] and not override["spec"].get("protect")

    # A different Git checkout can later occupy the same folder.
    sample_repo.rename(sample_repo.with_name("old"))
    sample_repo.mkdir()
    (sample_repo / "go.mod").touch()
    git(sample_repo, "init", "-q", "-b", "main")
    git(sample_repo, "add", "go.mod")
    git(sample_repo, "commit", "-qm", "replacement")
    other = intent.resolve(root, {**body, "draft": {"repo": str(sample_repo)}})
    assert other["checks"]["lines"] == ["tests=go test ./..."]
    assert not other["spec"].get("protect")
    assert "checks" not in projects.listing(root, [])[0]


def test_read_only_draft_cannot_gain_a_writer_from_a_limit_edit(
    tmp_path: Path, sample_repo: Path
) -> None:
    repo = str(sample_repo)
    question = "Explain app.py."
    plan = recipe.propose(
        tmp_path, {"text": question, "answer": True, "cwd": repo, "models": CHAT_MODELS}
    )
    response = intent.resolve(
        tmp_path,
        {
            "text": "At most 2 calls.",
            "models": CHAT_MODELS,
            "conversational": True,
            "draft": {"text": question, "repo": repo, "proposal": plan},
        },
    )
    assert response["intent"] == "modify"
    spec = response["spec"]
    assert spec["repo"] == repo and spec["task"] == question
    answer, deliver = spec["nodes"]
    assert answer["kind"] == "agent" and answer["model"] == CHAT_MODELS[0]
    assert answer.get("access", "read") == "read" and deliver["kind"] == "deliver"
    assert spec["limits"]["calls"] == 2
    for extra in ({"continue": "prior"}, {"agents": " ".join(CHAT_MODELS)}):
        draft = {
            "text": question,
            "repo": repo,
            "proposal": {"request": {**plan["request"], **extra}},
        }
        refused = intent.resolve(
            tmp_path,
            {
                "text": "At most 2 calls.",
                "models": CHAT_MODELS,
                "conversational": True,
                "draft": draft,
            },
        )
        assert refused["intent"] == "clarify" and not refused["mutate_draft"]


def test_saved_swarm_conflicting_algebra_role_is_flagged_and_blocked_before_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Original regression: saved swarm retains 'Solve x-1=0' in step instructions while user asks
    'Test whether the swarm interface works.' Preview must flag the conflict with zero provider
    calls, and both launch and engine execution must block before any team or verifier dispatch.
    """
    root = tmp_path / "runs"
    records: list[AgentSpec] = []
    monkeypatch.setattr(flow, "run_agent", _recording_provider(records))

    saved_template = {
        "name": "saved-swarm",
        "nodes": [
            {
                "id": "team",
                "kind": "swarm",
                "model": "scripted:lead",
                "workers": [
                    "scripted:w1",
                    "scripted:w2",
                    "scripted:w3",
                    "scripted:w4",
                    "scripted:w5",
                ],
                "layers": [1, 5],
                "instructions": "Solve x-1=0",
            },
            {"id": "second", "kind": "verify", "model": "scripted:verifier"},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [
            {"from": "team", "to": "second"},
            {"from": "second", "to": "deliver", "when": "approved"},
            {"from": "second", "to": "team", "when": "refused", "max": 1},
        ],
        "limits": {"minutes": 30, "calls": 40},
    }
    workflows.save(root, "saved-swarm", saved_template)

    request_text = "Test whether the swarm interface works."
    prepared = recipe.prepare_workflow(root, {"name": "saved-swarm", "text": request_text})
    assert len(records) == 0, "Preview/prepare must make zero provider calls"

    blocked = False
    try:
        spec = launch.flow_spec({"mode": "flow", "text": request_text, "spec": prepared["spec"]})
        run_dir = root / "20261215T000000Z-flow-repro"
        run_dir.mkdir(parents=True, exist_ok=True)
        flow.execute(flow.validate(spec), run_dir, repo=None, base="")
    except ArenaError:
        blocked = True

    inherited_team_calls = [
        s for s in records if s.agent_id.startswith("team-") and "Solve x-1=0" in s.task
    ]
    verifier_calls = [s for s in records if s.agent_id.startswith("second-")]

    assert prepared.get("conflicts"), (
        f"Expected conflict flagged on preview; instead ran {len(inherited_team_calls)} team "
        f"calls inheriting 'Solve x-1=0' and {len(verifier_calls)} verifier rejections"
    )
    assert prepared["conflicts"][0]["text"] == "Solve x-1=0"
    assert "saved-swarm" in prepared["conflicts"][0]["source"]
    assert blocked
    assert len(inherited_team_calls) == 0
    assert len(verifier_calls) == 0


def test_another_stale_goal_is_blocked_while_genuine_algebra_request_is_allowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No banned-string list: another stale goal ('Implement OAuth token refresh in auth.py') is
    blocked against an unrelated task, while a genuine algebra request ('Solve x-1=0') passes.
    """
    root = tmp_path / "runs"
    records: list[AgentSpec] = []
    monkeypatch.setattr(flow, "run_agent", _recording_provider(records))

    stale_oauth = {
        "name": "oauth-helper",
        "nodes": [
            {
                "id": "solve",
                "kind": "agent",
                "model": "scripted:lead",
                "instructions": "Implement OAuth token refresh in auth.py",
            },
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [{"from": "solve", "to": "deliver"}],
    }
    workflows.save(root, "oauth-helper", stale_oauth)
    checked_stale = recipe.prepare_workflow(
        root, {"name": "oauth-helper", "text": "Summarize how queue locks work."}
    )
    assert checked_stale.get("conflicts")
    with pytest.raises(ArenaError, match="Conflicting instruction"):
        launch.flow_spec(
            {
                "mode": "flow",
                "text": "Summarize how queue locks work.",
                "spec": checked_stale["spec"],
            }
        )
    assert len(records) == 0

    # Ambiguous non-conflicting saved instruction requires explicit retain/edit/remove decision.
    ambiguous_saved = {
        "name": "custom-tone",
        "nodes": [
            {
                "id": "solve",
                "kind": "agent",
                "model": "scripted:lead",
                "instructions": "Keep terminology aligned with Q4 treasury ledgers.",
            },
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [{"from": "solve", "to": "deliver"}],
    }
    workflows.save(root, "custom-tone", ambiguous_saved)
    amb = recipe.prepare_workflow(
        root, {"name": "custom-tone", "text": "Summarize Q4 treasury variance."}
    )
    assert not amb.get("conflicts")
    assert amb.get("ambiguous_roles")
    retained_spec = {**amb["spec"], "role_decisions": {"solve": "retain"}}
    resolved = workflows.check(
        retained_spec, "Summarize Q4 treasury variance.", "", source_name="custom-tone"
    )
    assert not resolved.get("ambiguous_roles") and not resolved.get("conflicts")

    # Genuine algebra request with reusable role guidance runs cleanly!
    algebra_spec = {
        "name": "algebra",
        "task": "Solve x-1=0",
        "nodes": [
            {
                "id": "solve",
                "kind": "agent",
                "model": "scripted:lead",
                "role": "You are a careful mathematics tutor. Show each algebraic step clearly.",
            },
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [{"from": "solve", "to": "deliver"}],
    }
    checked_alg = workflows.check(algebra_spec, "Solve x-1=0")
    assert not checked_alg.get("conflicts") and not checked_alg.get("ambiguous_roles")
    validated = launch.flow_spec(
        {"mode": "flow", "text": "Solve x-1=0", "spec": checked_alg["spec"]}
    )
    run_dir = root / "20261215T000100Z-flow-alg"
    run_dir.mkdir(parents=True, exist_ok=True)
    outcome = flow.execute(flow.validate(validated), run_dir, repo=None, base="")
    assert outcome["final"] == "x = 1" and len(records) == 1


@pytest.mark.parametrize("with_remembered_repo", [False, True])
def test_all_five_usability_intents_and_paraphrases_make_zero_provider_calls(
    tmp_path: Path,
    sample_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    with_remembered_repo: bool,
) -> None:
    """All five acceptance cases in docs/USABILITY.md + paraphrases make zero provider calls."""
    root = tmp_path / "runs"
    root.mkdir(parents=True, exist_ok=True)

    def forbidden(*_: Any, **__: Any) -> Any:
        raise AssertionError("Preview/intent resolution must never call a provider or probe!")

    monkeypatch.setattr(flow, "run_agent", forbidden)
    monkeypatch.setattr(watch.registry, "refresh", forbidden)

    # Seed one failed run for Conversation evidence lookup, and one conflicting saved swarm.
    failed_run = root / "20261215T010000Z-flow-failed"
    with EventLog(failed_run / EVENTS_FILE) as log:
        log.emit(
            "run", "run_started", mode="flow", task="Add duration parser", repo=str(sample_repo)
        )
        log.emit(
            "run",
            "check",
            name="b1.tests",
            status="FAIL",
            round=1,
            detail="AssertionError: expected 60, got 0",
        )
        log.emit(
            "run",
            "run_finished",
            ok=False,
            stopped=False,
            state="failed",
            reason=(
                "tests was still failing after going back 1 time(s): "
                "AssertionError: expected 60, got 0"
            ),
            gates={"tests": "fail"},
            facts=["State: failed", "Still wrong: b1.tests failed"],
        )

    workflows.save(
        root,
        "saved-swarm",
        {
            "name": "saved-swarm",
            "nodes": [
                {
                    "id": "team",
                    "kind": "swarm",
                    "model": "claude:sonnet",
                    "workers": ["codex:gpt-6.2-astra", "claude:sonnet"],
                    "instructions": "Solve x-1=0",
                },
                {"id": "deliver", "kind": "deliver"},
            ],
            "edges": [{"from": "team", "to": "deliver"}],
        },
    )

    models = ["codex:gpt-6.2-astra", "claude:sonnet"]
    rem_repo = str(sample_repo) if with_remembered_repo else ""
    base_draft = {"text": "Existing draft goal", "repo": rem_repo, "repo_explicit": False}

    # 1. Conversation (raw + paraphrase + finished build room)
    for prompt in ("Why did the last check fail?", "Explain what failed in the previous test run"):
        conv = intent.resolve(
            root, {"text": prompt, "room": {"kind": "draft"}, "draft": base_draft, "models": models}
        )
        assert conv["intent"] == "conversation" and conv["mutate_draft"] is False
        assert "AssertionError: expected 60, got 0" in conv["answer"]
        assert any(link["run"] == failed_run.name for link in conv["links"])

    on_done = intent.resolve(
        root,
        {
            "text": "Summarize what happened on this build.",
            "room": {"kind": "run", "name": failed_run.name},
            "selected_run": failed_run.name,
            "draft": base_draft,
            "models": models,
        },
    )
    assert on_done["intent"] == "conversation" and on_done["mutate_draft"] is False

    # 2. Create (raw + paraphrase)
    for prompt in (
        "Design a workflow with three independent researchers who exchange findings.",
        "Create a research pipeline where 3 independent analysts investigate, "
        "challenge each other and reconcile.",
        "Build a three-researcher workflow where everyone reports independently "
        "before challenging peers.",
        "Ask three models to investigate independently, exchange findings and agree on what to do.",
    ):
        created = intent.resolve(
            root,
            {
                "text": prompt,
                "room": {"kind": "draft"},
                "draft": {"repo": rem_repo},
                "models": models,
            },
        )
        assert created["intent"] == "create"
        spec = created["spec"]
        assert spec["nodes"][0]["kind"] == "swarm" and spec["nodes"][0]["protocol"] == "independent"
        assert len(spec["nodes"][0]["workers"]) == 3
        assert any(n["kind"] == "verify" for n in spec["nodes"])
        assert spec["task"] == ""  # topology prompt does not pollute the research question

    # 3. Modify (raw + paraphrase)
    seed_flow = {
        "name": "Engineering",
        "task": "Keep parser error messages stable",
        "repo": str(sample_repo),
        "nodes": [
            {"id": "build", "kind": "build", "model": "codex:gpt-6.2-astra"},
            {"id": "tests", "kind": "check", "command": "python3 -m unittest"},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [
            {"from": "build", "to": "tests"},
            {"from": "tests", "to": "deliver", "when": "pass"},
            {"from": "tests", "to": "build", "when": "fail", "max": 3},
        ],
        "limits": {"minutes": 60, "calls": 20, "retries": 2},
    }
    for prompt in (
        "Keep the objective, remove the retry and add review.",
        "Preserve the goal, drop the repair loop and insert a review gate.",
        "Preserve the current goal, drop the failure retry loop and insert a review gate.",
    ):
        mod = intent.resolve(
            root,
            {
                "text": prompt,
                "room": {"kind": "draft"},
                "draft": {
                    "text": seed_flow["task"],
                    "repo": str(sample_repo),
                    "flow": {"spec": seed_flow, "mode": "engineering"},
                },
                "models": models,
            },
        )
        assert mod["intent"] == "modify"
        assert mod["spec"]["task"] == "Keep parser error messages stable"
        assert mod["diff"]["objective_preserved"] is True
        assert not any(e.get("when") in ("fail", "refused") for e in mod["spec"]["edges"])
        assert mod["spec"]["limits"]["retries"] == 0
        rev_node = next(n for n in mod["spec"]["nodes"] if n["kind"] == "review")
        assert rev_node["model"] == "claude:sonnet"  # different provider from codex builder!
        assert mod["diff"]["affected_checks"]

    # 4. Engineering (raw + paraphrase)
    for prompt in (
        "Add a parser, update the CLI, test and review it. Allow one repair.",
        "Implement a flag parser, wire the CLI command, run unit tests and review with 1 repair.",
    ):
        eng = intent.resolve(
            root,
            {
                "text": prompt,
                "room": {"kind": "draft"},
                "draft": {"repo": rem_repo},
                "models": models,
            },
        )
        assert eng["intent"] == "engineering"
        build_node = next(n for n in eng["spec"]["nodes"] if n["kind"] == "build")
        review_node = next(n for n in eng["spec"]["nodes"] if n["kind"] == "review")
        assert build_node.get("takes", 1) == 1  # one implementer by default
        assert build_node["model"].partition(":")[0] != review_node["model"].partition(":")[0]
        assert eng["spec"]["limits"]["cycles"] == 1  # one shared repair allowance
        if with_remembered_repo:
            assert eng["repo"] == str(sample_repo.resolve())
            assert not eng["question"]
        else:
            assert eng["question"] and eng["prerequisites"]

    # 5. Diagnostics (raw + paraphrase)
    for prompt in (
        "Test whether the swarm interface works.",
        "Test the swarm interface.",
        "Check if our saved swarm workflow mode is working.",
    ):
        diag = intent.resolve(
            root, {"text": prompt, "room": {"kind": "draft"}, "draft": base_draft, "models": models}
        )
        assert diag["intent"] == "diagnostics" and diag["mutate_draft"] is False
        assert diag["conflicts"] and diag["conflicts"][0]["text"] == "Solve x-1=0"
        assert diag["smoke_test"]["calls"] <= 4
        assert not any(n.get("instructions") for n in diag["smoke_test"]["spec"]["nodes"])

    # Remembered project guard: a pure conceptual question does not become a repo code build.
    if with_remembered_repo:
        q_only = intent.resolve(
            root,
            {
                "text": "What is the escape velocity of Europa?",
                "room": {"kind": "draft"},
                "draft": base_draft,
                "models": models,
            },
        )
        assert (
            q_only["intent"] == "task"
            and q_only["repo"] == ""
            and q_only.get("detached_repo") == rem_repo
        )


def test_engineering_controls_survive_check_prepare_and_draft_edits(
    api_server: tuple[str, Path], sample_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url, root = api_server

    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("unexpected provider or probe")

    monkeypatch.setattr(flow, "run_agent", forbidden)
    monkeypatch.setattr(watch.registry, "refresh", forbidden)
    checks = ["unit=python3 -m unittest", "extra=python3 app.py"]
    monkeypatch.setattr(recipe, "_checks_for", lambda *args: (checks, "fixture"))
    text = (
        "Fix app.py. Use Claude for implementation and Codex for independent review. "
        "Limit to 15 minutes, 4 calls and $2.50. Allow one repair and zero retries."
    )
    body = {
        "text": text,
        "models": ["codex:fixture", "claude:fixture"],
        "draft": {"repo": str(sample_repo)},
    }
    code, decision = _http_post(f"{url}/api/intent", body)
    assert code == 200 and decision["intent"] == "engineering"
    code, checked = _http_post(f"{url}/api/flow/check", {"spec": decision["spec"]})
    assert code == 200
    request = {
        **{k: checked[k] for k in ("spec", "revision", "repo_head")},
        "mode": "flow",
        "text": text,
        "repo": str(sample_repo),
    }
    argv, log = launch.prepare(root, request)
    saved = json.loads(log.with_suffix(".json").read_text())
    assert str(log.with_suffix(".json")) in argv
    assert saved == checked["spec"] == decision["spec"]
    nodes = {n["kind"]: n for n in saved["nodes"]}
    assert nodes["build"]["model"] == "claude:fixture"
    assert nodes["review"]["model"] == "codex:fixture" and nodes["review"]["independent"]
    assert [n["command"] for n in saved["nodes"] if n["kind"] == "check"] == [
        "python3 -m unittest",
        "python3 app.py",
    ]
    limits = saved["limits"]
    assert (limits["minutes"], limits["calls"], Decimal(limits["usd"])) == (15, 4, Decimal("2.50"))
    assert limits["cycles"] == 1 and limits["retries"] == 0
    returns = [e for e in saved["edges"] if e["when"] == "fail"]
    assert len(returns) == 3 and all(e["max"] == 1 for e in returns)
    active = {
        "text": text,
        "repo": str(sample_repo),
        "flow": {"mode": "engineering", "spec": saved},
    }
    for edit in ("Keep the objective. Do not remove the review.", "Do not remove the retry.", ""):
        result = intent.resolve(
            root, {**body, "text": edit + " Set the call limit to 3.", "draft": active}
        )
        assert result["intent"] == "modify"
        # The plan also keeps that he named this number.
        kept = {"named_limits": {"calls": 3}}
        assert result["spec"] == {**saved, "limits": {**limits, "calls": 3}, **kept}
    change = "Set the budget to $1.50, time limit to 5 minutes and retries to two."
    edited = intent.resolve(root, {**body, "text": change, "draft": active})
    assert edited["spec"]["limits"] == {**limits, "minutes": 5, "usd": "1.50", "retries": 2}
    assert edited["spec"]["nodes"] == saved["nodes"]
    assert edited["spec"]["edges"] == saved["edges"]


@pytest.mark.parametrize(
    "words",
    [
        "Use Claude for implementation and Codex for review.",
        "Require independent review.",
        "Have Codex implement and Claude review.",
        "Use codex:absent as the builder.",
        "Use Codex for review. Do not review.",
        "Use Codex as builder. Cap at 3 calls. Limit to 8 calls.",
    ],
)
def test_impossible_or_contradictory_controls_preserve_the_draft(
    tmp_path: Path, sample_repo: Path, words: str
) -> None:
    body = {
        "text": "Fix app.py. " + words,
        "draft": {"repo": str(sample_repo)},
        "models": ["codex:fixture"],
    }
    result = intent.resolve(tmp_path, body)
    assert result["intent"] == "clarify" and result["question"]
    assert result["mutate_draft"] is False and "spec" not in result


@pytest.mark.parametrize(
    "prefix", ["Fix incorrect leap year detection.", "Create an engineering workflow."]
)
def test_create_and_engineering_obey_named_models_hours_review_and_no_repair(
    sample_repo: Path, tmp_path: Path, prefix: str
) -> None:
    text = (
        prefix + " Have claude:large implement and codex:small review. Don't skip review. "
        "Up to two hours and six calls, no repairs. Allow two provider retries."
    )
    body = {
        "text": text,
        "draft": {"repo": str(sample_repo)},
        "models": ["codex:small", "claude:tiny", "claude:large"],
    }
    result = intent.resolve(tmp_path, body)
    assert result["intent"] == ("create" if prefix.startswith("Create") else "engineering")
    spec = result["spec"]
    nodes = {node["kind"]: node for node in spec["nodes"]}
    assert nodes["build"]["model"] == "claude:large"
    assert nodes["review"]["model"] == "codex:small"
    assert "check" in nodes and not any(e["when"] == "fail" for e in spec["edges"])
    assert {k: spec["limits"][k] for k in ("minutes", "calls", "retries")} == {
        "minutes": 120,
        "calls": 6,
        "retries": 2,
    }


@pytest.mark.parametrize(
    "request_text",
    [
        "Use Claude to fix app.py. Have the change reviewed by Codex.",
        "Fix app.py. Require an independent review from Codex.",
    ],
)
def test_engineering_honours_the_named_reviewer_even_when_it_is_the_default_builder(
    tmp_path: Path, sample_repo: Path, request_text: str
) -> None:
    body = {
        "text": request_text,
        "draft": {"repo": str(sample_repo)},
        "models": ["codex:fixture", "claude:fixture"],
    }
    decision = intent.resolve(tmp_path, body)
    assert decision["intent"] == "engineering"
    request = {"name": "engineering", "repo": str(sample_repo), **body}
    for spec in (
        decision["spec"],
        recipe.prepare_workflow(tmp_path, request)["spec"],
        recipe.propose(tmp_path, request)["request"]["spec"],
    ):
        roles = {node["kind"]: node.get("model") for node in spec["nodes"]}
        assert roles["build"] == "claude:fixture" and roles["review"] == "codex:fixture"


def test_preparing_engineering_preserves_selected_roles_and_limits(
    tmp_path: Path, sample_repo: Path
) -> None:
    body = {
        "name": "engineering",
        "text": "Fix app.py.",
        "repo": str(sample_repo),
        "models": ["codex:f", "claude:f"],
        "agent": ["claude:f"],
        "review": ["codex:f"],
        "plan": "",
        "limits": {"minutes": 7, "calls": 3, "retries": 0, "usd": "0.60"},
    }
    spec = recipe.prepare_workflow(tmp_path, body)["spec"]
    assert [n["model"] for n in spec["nodes"] if "model" in n] == ["claude:f", "codex:f"]
    assert body["limits"].items() <= spec["limits"].items()


def test_provider_first_objective_replaces_the_previous_file(
    tmp_path: Path, sample_repo: Path
) -> None:
    draft = {"repo": str(sample_repo), "text": "Fix app.py."}
    body = {"models": ["codex:f", "claude:f"], "draft": draft}
    previous = intent.resolve(tmp_path, {**body, "text": draft["text"]})["spec"]
    request = "Use Claude to fix foo.py. Have the change reviewed by Codex."
    decision = intent.resolve(
        tmp_path, {**body, "text": request, "draft": {**draft, "flow": {"spec": previous}}}
    )
    assert decision["spec"]["task"] == request
    assert previous["task"] == "Fix app.py."


def test_excluded_provider_cannot_reappear_on_a_later_attempt_or_inside_a_swarm(
    tmp_path: Path, sample_repo: Path
) -> None:
    spec = {
        "task": "Fix app.py.",
        "repo": str(sample_repo),
        "nodes": [
            {"id": "team", "kind": "swarm", "model": "claude:f", "workers": ["codex:f"]},
            {
                "id": "build",
                "kind": "build",
                "model": "claude:f",
                "escalate": [{"after": 1, "model": "codex:f", "effort": "high"}],
            },
            {"id": "tests", "kind": "check", "command": "python3 -m unittest"},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [
            {"from": "team", "to": "build"},
            {"from": "build", "to": "tests"},
            {"from": "tests", "to": "build", "when": "fail", "max": 1},
            {"from": "tests", "to": "deliver", "when": "pass"},
        ],
    }
    body = {
        "text": "Do not use Codex.",
        "draft": {"text": spec["task"], "repo": str(sample_repo), "flow": {"spec": spec}},
        "models": ["codex:f", "claude:f"],
    }
    edited = intent.resolve(tmp_path, body)
    assert edited["intent"] == "modify"
    team, build, *_ = edited["spec"]["nodes"]
    assert build["model"] == "claude:f"
    assert build["escalate"] == [{"after": 1, "effort": "high"}]
    assert team["workers"] == ["claude:f"]


def test_all_engineering_entry_points_keep_explicit_assignments_and_limits(
    tmp_path: Path, sample_repo: Path
) -> None:
    models = ["codex:fixture", "claude:fixture"]
    text = (
        "Add leap year support to the calendar. Use Claude Code to implement and Codex to review. "
        "Cap at 0.5 hours and 3 total calls, $ 1.50 budget. Do not retry."
    )
    base = {"repo": str(sample_repo), "text": text, "models": models}
    proposal = recipe.propose(tmp_path, {**base, "team": "solo"})
    assert proposal["request"]["mode"] == "flow"
    prepared = recipe.prepare_workflow(tmp_path, {**base, "name": "engineering"})
    direct = intent.resolve(tmp_path, {**base, "draft": {"repo": str(sample_repo)}})
    assert direct["intent"] == "engineering"
    for spec in (prepared["spec"], direct["spec"], proposal["request"]["spec"]):
        steps = {n["kind"]: n for n in spec["nodes"]}
        assert spec["task"] == text
        assert steps["build"]["model"] == "claude:fixture" and not steps["build"].get("models")
        assert steps["review"]["model"] == "codex:fixture"
        assert spec["limits"]["minutes"] == 30 and spec["limits"]["calls"] == 3
        assert spec["limits"]["usd"] == "1.50" and spec["limits"]["retries"] == 0
    for words in ("Use Claude only", "Do not use Codex to implement. Use Claude"):
        only = intent.resolve(
            tmp_path, {**base, "text": f"Fix app.py. {words}, with no review.", "draft": base}
        )
        assert only["intent"] == "engineering"
        assert {n["model"] for n in only["spec"]["nodes"] if "model" in n} == {"claude:fixture"}


@pytest.mark.parametrize(
    "text",
    [
        "Use the teams to check an arithmetic result.",
        "Set out the proof of the claim.",
        "Have the workers examine the data.",
    ],
)
def test_open_workflow_receives_an_objective_that_starts_with_a_control_verb(
    tmp_path: Path, text: str
) -> None:
    spec = {
        "nodes": [{"id": "team", "kind": "swarm", "model": "scripted", "workers": ["scripted"]}],
        "edges": [],
    }
    result = intent.resolve(
        tmp_path,
        {"text": text, "draft": {"flow": {"mode": "swarm", "spec": spec}}, "models": ["scripted"]},
    )
    assert result["intent"] == "task" and result["text"] == text


def test_provider_first_task_sets_the_goal_in_an_empty_engineering_template(
    tmp_path: Path, sample_repo: Path
) -> None:
    models = ["codex:fixture", "claude:fixture"]
    task = "Use Claude to implement the missing function in app.py. Limit to 3 calls."
    spec = {
        "repo": str(sample_repo),
        "nodes": [
            {"id": "build", "kind": "build", "model": "codex:fixture"},
            {"id": "tests", "kind": "check", "command": "python3 -m unittest"},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [
            {"from": "build", "to": "tests"},
            {"from": "tests", "to": "deliver", "when": "pass"},
        ],
    }
    result = intent.resolve(
        tmp_path,
        {
            "text": task,
            "models": models,
            "draft": {"repo": str(sample_repo), "flow": {"mode": "engineering", "spec": spec}},
        },
    )
    assert result["spec"]["task"] == task
    assert result["spec"]["nodes"][0]["model"] == "claude:fixture"
    assert result["spec"]["limits"]["calls"] == 3


def test_edits_preserve_the_objective_checks_and_disabled_repairs(
    tmp_path: Path, sample_repo: Path
) -> None:
    models = ["codex:fixture", "claude:fixture"]
    text = "Fix app.py. No review and no repairs."
    draft: dict[str, Any] = {"repo": str(sample_repo)}
    spec = intent.resolve(tmp_path, {"text": text, "models": models, "draft": draft})["spec"]
    draft.update(text=text, flow={"mode": "engineering", "spec": spec})

    def edit(words: str) -> dict[str, Any]:
        response = intent.resolve(tmp_path, {"text": words, "models": models, "draft": draft})
        assert response["intent"] == "modify" and response["diff"]["objective_preserved"]
        assert response["spec"]["task"] == text
        return response["spec"]

    assert edit("Do not add review.") == spec
    assert edit("At most 2 calls.")["limits"]["calls"] == 2
    assert edit("No provider retries.")["limits"]["retries"] == 0
    reviewed = edit("Add review.")
    assert any(n["kind"] == "review" for n in reviewed["nodes"])
    assert not any(e["when"] == "fail" for e in reviewed["edges"])
    draft["flow"]["spec"] = reviewed
    fixed = edit("Allow one repair.")
    assert [e["max"] for e in fixed["edges"] if e["when"] == "fail"] == [1, 1]
    draft["flow"]["spec"] = fixed
    assert edit("Do not remove the retry.") == fixed
    assert edit("Do not remove the review.") == fixed
    assert not any(n["kind"] == "review" for n in edit("Skip review.")["nodes"])


def test_seat_choices_and_limits_survive_the_form_and_queue(
    tmp_path: Path, sample_repo: Path
) -> None:
    body = {
        "repo": str(sample_repo),
        "text": "Fix app.py.",
        "models": ["codex:test", "claude:test"],
        "agent": ["claude:test"],
        "review": "codex:test",
        "plan": "",
        "efforts": {"b1": "medium", "review": "high"},
        "limits": {"calls": 4, "minutes": 7, "retries": 0, "usd": "3.00"},
        "protect": ["fixture.yaml"],
    }
    plan = recipe.propose(tmp_path, body)
    item = jobs.add(tmp_path, plan["request"])
    _, log = launch.prepare(tmp_path, item["body"])
    saved = json.loads(log.with_suffix(".json").read_text())
    assert saved == plan["spec"] and saved["protect"] == body["protect"]
    assert all(saved["limits"][k] == v for k, v in body["limits"].items())
    assert [(n["model"], n["effort"]) for n in saved["nodes"] if n.get("model")] == [
        ("claude:test", "medium"),
        ("codex:test", "high"),
    ]
    with pytest.raises(ArenaError, match="limit"):
        recipe.propose(tmp_path, {**body, "text": "Fix app.py with at most 2 calls."})
    with pytest.raises(ArenaError, match="limits"):
        launch.prepare(tmp_path, {**body, "mode": "build"})


def test_approved_graph_and_branch_are_pinned_through_worker_start(
    tmp_path: Path, sample_repo: Path
) -> None:
    spec = {
        "task": "Report the local value.",
        "repo": str(sample_repo),
        "nodes": [
            {"id": "answer", "kind": "agent", "model": "scripted", "script": ["original"]},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [{"from": "answer", "to": "deliver"}],
    }
    checked = workflows.check(spec)
    request = {**checked, "mode": "flow", "text": spec["task"], "repo": str(sample_repo)}
    argv, log = launch.prepare(tmp_path, request)
    with pytest.raises(ArenaError, match="Stale"):
        launch.prepare(tmp_path, {k: v for k, v in request.items() if k != "revision"})
    queued = jobs.add(tmp_path, {"mode": "flow", "text": spec["task"], "spec": spec})["body"]
    assert queued["repo_head"] == checked["repo_head"] and queued["revision"]
    changed = json.loads(json.dumps(checked["spec"]))
    changed["nodes"][0]["script"] = ["injected"]
    for altered in (changed, {**checked["spec"], "sandbox_checks": False}):
        with pytest.raises(ArenaError, match="Stale"):
            launch.prepare(tmp_path, {**request, "spec": altered})
    git(sample_repo, "checkout", "-qb", "other")
    current = workflows.check(spec)
    assert current["repo_head"] == checked["repo_head"]
    assert current["repo_branch"] == "other" and checked["repo_branch"] == "main"
    assert current["revision"] != checked["revision"]
    with pytest.raises(ArenaError, match="Stale|branch"):
        launch.prepare(tmp_path, queued)
    with pytest.raises(ArenaError, match="Stale|branch"):
        launch.prepare(tmp_path, request)
    for attempt in ("destination", "spec"):
        if attempt == "spec":
            git(sample_repo, "checkout", "-q", "main")
            log.with_suffix(".json").write_text(json.dumps(changed))
        refused = subprocess.run(argv, capture_output=True, check=False, text=True)
        assert refused.returncode == 2 and "approved" in refused.stderr.lower()
        assert not list(tmp_path.glob("*-flow-*"))


def test_proposal_revision_binding_rejects_stale_starts_duplicate_starts_and_moved_repo(
    api_server: tuple[str, Path], sample_repo: Path
) -> None:
    url, root = api_server
    status, plan = _http_post(
        f"{url}/api/propose",
        {
            "text": "Add CLI help test",
            "repo": str(sample_repo),
            "models": ["codex:gpt-6.2-astra", "claude:sonnet"],
        },
    )
    assert status == 200 and plan["revision"].startswith("rev-") and plan["repo_head"]

    # Tampering with task, limits, checks, or protection invalidates the revision.
    stale_task = {
        **plan["request"],
        "text": "Different unapproved task",
        "revision": plan["revision"],
    }
    code, err = _http_post(f"{url}/api/start", stale_task)
    assert code == 400 and "Stale start request" in err["error"]

    # Moving the target repository HEAD invalidates repo_head binding.
    (sample_repo / "app.py").write_text("def parse(x: str) -> int:\n    return int(x.strip())\n")
    git(sample_repo, "commit", "-qam", "concurrent commit")
    moved_req = {**plan["request"], "revision": plan["revision"], "repo_head": plan["repo_head"]}
    code, err = _http_post(f"{url}/api/start", moved_req)
    assert code == 400 and "moved to a new commit" in err["error"]

    # Duplicate start with the same revision/launch_key is rejected.
    _, ask_plan = _http_post(
        f"{url}/api/propose", {"text": "What is 2 + 2?", "models": ["scripted:ok"]}
    )
    bound_ask = {
        **ask_plan["request"],
        "revision": ask_plan["revision"],
        "launch_key": f"room1:{ask_plan['revision']}",
    }
    code1, _ = _http_post(f"{url}/api/start", bound_ask)
    assert code1 == 200
    code2, dup_err = _http_post(f"{url}/api/start", bound_ask)
    assert code2 == 400 and "Duplicate start refused" in dup_err["error"]


def test_recheck_blocks_conflicts_on_queue_resume_live_edits_and_repeated_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "runs"
    root.mkdir(parents=True, exist_ok=True)
    records: list[AgentSpec] = []

    def scripted_mismatch(spec: AgentSpec, log: EventLog, **_: Any) -> AgentResult:
        records.append(spec)
        if spec.agent_id.startswith("verify-"):
            text = json.dumps(
                {
                    "approved": False,
                    "findings": ["Answered an unrelated problem instead of the task that was set."],
                }
            )
        else:
            text = "Unrelated answer"
        return AgentResult(spec.agent_id, True, text, None, [{}], "0", "cli")

    monkeypatch.setattr(flow, "run_agent", scripted_mismatch)

    bad_spec = {
        "nodes": [
            {"id": "solve", "kind": "agent", "model": "scripted", "instructions": "Solve x-1=0"},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [{"from": "solve", "to": "deliver"}],
    }
    # 1. Queue add rejects conflicting role.
    with pytest.raises(ArenaError, match="Conflicting instruction"):
        jobs.add(
            root, {"mode": "flow", "text": "Test whether the interface works.", "spec": bad_spec}
        )

    # 2. Queue execution rechecks if _queue.json was mutated on disk before worker runs it.
    clean_spec = {
        "nodes": [
            {"id": "solve", "kind": "agent", "model": "scripted"},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [{"from": "solve", "to": "deliver"}],
    }
    jobs.hold(root, True)
    jobs.add(
        root, {"mode": "flow", "text": "Test whether the interface works.", "spec": clean_spec}
    )
    q_data = json.loads((root / "_queue.json").read_text())
    q_data["items"][0]["body"]["spec"] = bad_spec
    (root / "_queue.json").write_text(json.dumps(q_data))
    jobs.hold(root, False)
    jobs.work(root, patience=0.2)
    settled = jobs.snapshot(root, History(root))
    assert settled["items"][0]["state"] == "failed"
    assert "Conflicting instruction" in (settled["items"][0]["note"] or "")

    # 3. Resume rejects a checkpoint containing a conflicting instruction.
    ckpt_dir = root / "20261215T020000Z-flow-ckpt"
    ckpt_dir.mkdir(parents=True)
    (ckpt_dir / EVENTS_FILE).write_text("")
    (ckpt_dir / "state.json").write_text(
        json.dumps(
            {
                "version": 2,
                "run": ckpt_dir.name,
                "spec": {**bad_spec, "task": "Test whether the interface works."},
                "walkers": {"": {"lane": "", "cursor": "solve", "status": "stopped"}},
                "spent": {"calls": 0, "seconds": 0.0, "usd": "0", "unpriced": 0, "cycles": 0},
                "ended": {"state": "stopped", "reason": "stopped"},
            }
        )
    )
    with pytest.raises(ArenaError, match="Conflicting instruction"):
        launch.resume(root, ckpt_dir)

    # 4. Live edit trying to inject a conflicting instruction is refused, and repeated objective
    # conflict on repair stops immediately (before max=5 loops!).
    loop_spec = {
        "task": "Explain the queue lock invariant",
        "nodes": [
            {"id": "solve", "kind": "agent", "model": "scripted"},
            {"id": "verify", "kind": "verify", "model": "scripted"},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [
            {"from": "solve", "to": "verify"},
            {"from": "verify", "to": "deliver", "when": "approved"},
            {"from": "verify", "to": "solve", "when": "refused", "max": 5},
        ],
    }
    live_dir = root / "20261215T030000Z-flow-live"
    live_dir.mkdir(parents=True)
    injected: list[str] = []

    def inject_bad_edit(ev: dict[str, Any]) -> None:
        if ev.get("kind") == "step_finished" and ev.get("step") == "solve" and not injected:
            entry = post(live_dir, "edit", "solve", json.dumps({"instructions": "Solve x-1=0"}))
            injected.append(entry["id"])

    records.clear()
    outcome = flow.execute(
        flow.validate(loop_spec), live_dir, repo=None, base="", listener=inject_bad_edit
    )
    log_events = list(read_events(live_dir / EVENTS_FILE))
    refused_receipts = [
        e
        for e in log_events
        if e.get("kind") == "note" and e.get("re") in injected and e.get("state") == "refused"
    ]
    assert (
        len(refused_receipts) == 1 and "Conflicting instruction" in refused_receipts[0]["message"]
    )
    # Stopped immediately after the 2nd objective-conflict rejection instead of looping 5 times!
    assert outcome["state"] == "failed"
    assert "repeated objective conflict" in outcome["reason"]
    assert len([s for s in records if s.agent_id.startswith("solve-")]) == 2


def test_plain_folder_keeps_read_only_questions_and_never_detaches_for_edits(
    tmp_path: Path,
) -> None:
    root = tmp_path / "history"
    folder = tmp_path / "Desktop" / "Documents"
    folder.mkdir(parents=True)
    projects.add(root, str(folder))
    body = {
        "room": {"kind": "draft"},
        "conversational": True,
        "models": CHAT_MODELS,
        "draft": {"repo": str(folder), "repo_explicit": True},
    }
    response = intent.resolve(root, {**body, "text": "Explain the files in this folder."})
    assert response["answer"] and response["cwd"] == str(folder)
    proposal = recipe.propose(root, {**response, "models": CHAT_MODELS})
    draft = {**body["draft"], "text": response["text"], "proposal": proposal}
    blocked = intent.resolve(root, {**body, "draft": draft, "text": "At most 2 calls."})
    assert blocked["intent"] == "clarify" and not blocked["mutate_draft"]
    assert "Git" in blocked["question"]
    with pytest.raises(ArenaError, match="Git project"):
        intent.enrich_checked_workflow({"spec": {"repo": str(folder)}})
    for mode in ("flow", "build"):
        with pytest.raises(ArenaError, match="Git project"):
            intent.verify_bound_request({"mode": mode, "repo": str(folder), "text": "Fix main.py"})
    with pytest.raises(ArenaError, match="Git project"):
        recipe.prepare_workflow(
            root,
            {
                "name": "engineering",
                "repo": str(folder),
                "checks": ["test=true"],
                "models": CHAT_MODELS,
            },
        )
    for text in ("Fix a bug in main.py.", "Add a file called main.py. Limit this to two calls."):
        blocked = intent.resolve(root, {**body, "text": text})
        assert blocked["intent"] == "clarify" and not blocked["mutate_draft"]
        assert "Git" in blocked["question"] and "read" in blocked["question"]
    assert not list(folder.iterdir())


def test_blocked_repair_explains_the_baseline_once_from_recorded_events(tmp_path: Path) -> None:
    context = dict(lane="b1", step="tests", visit=1, revision="abc", detail="1 failed")
    with EventLog(tmp_path / "example" / EVENTS_FILE) as log:
        log.emit("run", "run_started", mode="flow", task="Add a widget.")
        log.emit(
            "run",
            "check",
            **context,
            round=1,
            name="b1.tests",
            status="FAIL",
            comparison="Against ffffffff · 1 test failed on both revisions",
            repair_blocked="access was denied on both revisions",
        )
        log.emit("run", "step_finished", **context, type="check", outcome="error")
        log.emit("run", "run_finished", ok=False, state="failed", gates={"tests": "fail"})
    answer = intent.resolve(
        tmp_path,
        {
            "room": {"kind": "run", "name": "example"},
            "conversational": True,
            "models": CHAT_MODELS,
            "text": "Why did the check fail?",
        },
    )
    assert answer["intent"] == "conversation" and not answer["mutate_draft"]
    assert "1 test failed on both revisions" in answer["display"]
    assert answer["display"].count("Automatic repair stopped") == 1
    assert "access was denied" in answer["display"]
    assert any(item["seq"] == 2 for item in answer["links"])
