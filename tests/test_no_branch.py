"""A build needs a branch to keep its result on. Without one it is refused before it starts."""

# ruff: noqa: F811 (shared fixtures are injected by name)
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agent_arena import cli, intent, recipe
from agent_arena.build import NO_BRANCH
from agent_arena.errors import ArenaError

from .test_flow import PY, no_prices, repo, sh  # noqa: F401
from .test_starting_failures import ASTRA, FABLE

pytestmark = pytest.mark.usefixtures("no_prices")
MODELS = ["claude:sonnet", ASTRA, FABLE]


@pytest.mark.parametrize(
    "text",
    [
        "Fix the calculation in core.py.",
        "Get this project working overnight.",
        "Fix core.py in 20 minutes with one repair.",
    ],
)
def test_a_plan_that_builds_says_that_there_is_no_branch(repo: Path, text: str) -> None:
    body = {"text": text, "repo": str(repo), "models": MODELS, "checks": [f"tests={PY} -m pytest"]}
    before = recipe.propose(repo.parent, body)
    assert before["ready"] and "no_branch" not in before, before["problems"]
    sh(repo, "checkout", "-q", "--detach")
    after = recipe.propose(repo.parent, body)
    assert not after["ready"] and NO_BRANCH in after["problems"]
    # A plan that was approved on the branch cannot start here either.
    with pytest.raises(ArenaError, match="No branch is checked out"):
        intent.verify_bound_request(before["request"])


def test_the_conversation_shows_it_on_the_plan(repo: Path) -> None:
    sh(repo, "checkout", "-q", "--detach")
    draft = {"repo": str(repo), "checks": [f"tests={PY} -m pytest -q"]}
    body = {"text": "Make all the tests pass.", "conversational": True, "draft": draft}
    found = intent.resolve(repo.parent, {**body, "models": MODELS})
    assert found["intent"] == "engineering" and found["checked"]["no_branch"] == NO_BRANCH


def test_a_question_and_a_plan_of_checks_need_no_branch(repo: Path) -> None:
    sh(repo, "checkout", "-q", "--detach")
    body: dict[str, Any] = {"text": "What does core.py do?", "repo": str(repo), "models": MODELS}
    assert recipe.propose(repo.parent, {**body, "answer": True})["ready"]
    draft = {"repo": str(repo), "checks": [f"tests={PY} -m pytest -q"]}
    body = {"text": "Run the tests.", "conversational": True, "draft": draft, "models": MODELS}
    found = intent.resolve(repo.parent, body)
    assert found["intent"] == "checks" and "no_branch" not in found["checked"]


def test_the_command_line_refuses_it_too(repo: Path, tmp_path: Path, capsys: Any) -> None:
    sh(repo, "checkout", "-q", "--detach")
    runs = tmp_path / "runs"
    code = cli.main(
        ["build", "Fix it", "--repo", str(repo), "--check", "tests=true"]
        + ["--agent", "codex:gpt-5", "--out", str(runs)]
    )
    assert code == 2 and "No branch is checked out" in capsys.readouterr().err
    assert not list(runs.glob("*/events.jsonl"))
