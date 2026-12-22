"""Before approval, say when the checkout is not main or lacks commits saved from origin/main."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from agent_arena import intent, launch, recipe, workflows

# ruff: noqa: F811
from .conftest import git
from .test_intent_safety import sample_repo  # noqa: F401

MODELS = ["codex:gpt-6.3-astra", "claude:claude-fable-5-2", "claude:sonnet"]
WORK = {
    "checks": "Run the tests.",
    "single": "Fix the calculation in app.py.",
    "team": "Use a team of agents to get this project working and tested.",
}


def ask(repo: Path, text: str, **more: Any) -> dict[str, Any]:
    draft = {"repo": str(repo), "repo_explicit": True}
    body = {"text": text, "conversational": True, "models": MODELS, "draft": draft}
    return intent.resolve(repo.parent / "runs", {**body, **more})


def finished_on_origin(repo: Path, number: int, name: str = "main") -> str:
    """Give the saved origin/<name> commits that no local branch has. No remote is needed."""
    start = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "--detach")
    for i in range(number):
        git(repo, "commit", "--allow-empty", "-qm", f"Finished {i}")
    git(repo, "update-ref", f"refs/remotes/origin/{name}", "HEAD")
    git(repo, "checkout", "-q", "main")
    assert git(repo, "rev-parse", "HEAD") == start
    return start


@pytest.mark.parametrize("kind", WORK)
def test_approval_says_not_main_and_counts_missing_commits(
    sample_repo: Path, offline_cli: None, kind: str
) -> None:
    finished_on_origin(sample_repo, 3)
    behind = ask(sample_repo, WORK[kind])["checked"]
    assert "3 commits that this checkout lacks" in behind["branch_notice"]
    assert "not main" not in behind["branch_notice"]
    git(sample_repo, "checkout", "-qb", "practice")
    git(sample_repo, "commit", "--allow-empty", "-qm", "Mine")  # ahead as well as behind
    reply = ask(sample_repo, WORK[kind])["checked"]
    assert reply["branch_notice"].startswith("practice is checked out, not main. ")
    assert "saved origin/main" in reply["branch_notice"]
    assert "3 commits that this checkout lacks" in reply["branch_notice"]
    git(sample_repo, "merge", "-q", "--no-edit", "refs/remotes/origin/main")
    current = ask(sample_repo, WORK[kind])["checked"]
    assert current["branch_notice"] == "practice is checked out, not main."
    git(sample_repo, "checkout", "-q", "main")
    git(sample_repo, "merge", "-q", "refs/remotes/origin/main")
    fresh = ask(sample_repo, WORK[kind])["checked"]
    assert "branch_notice" not in fresh and fresh["revision"] != behind["revision"]


def test_direct_builds_and_questions_carry_the_same_notice(
    sample_repo: Path, offline_cli: None
) -> None:
    finished_on_origin(sample_repo, 1)
    root = sample_repo.parent / "runs"
    for body in (
        {"text": "Fix app.py.", "repo": str(sample_repo), "team": "pair"},
        {"text": "How does app.py work?", "answer": True, "cwd": str(sample_repo)},
    ):
        plan = recipe.propose(root, {**body, "models": MODELS[:1] if "cwd" in body else MODELS})
        assert "1 commit that this checkout lacks" in plan["branch_notice"]
        assert plan["ready"] and not plan["problems"]  # it informs and never blocks
        assert "branch_notice" not in plan["request"]


def test_the_notice_is_not_part_of_the_approved_revision(sample_repo: Path) -> None:
    spec = {
        "task": "Report the value.",
        "repo": str(sample_repo),
        "nodes": [
            {"id": "answer", "kind": "agent", "model": "scripted", "script": ["x"]},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [{"from": "answer", "to": "deliver"}],
    }
    before = workflows.check(spec)
    finished_on_origin(sample_repo, 2)  # someone fetches while the proposal is open
    after = workflows.check(spec)
    assert "branch_notice" not in before and "2 commits" in after["branch_notice"]
    assert before["revision"] == after["revision"]
    request = {**before, "mode": "flow", "text": spec["task"], "repo": str(sample_repo)}
    launch.prepare(sample_repo.parent / "runs", request)


def test_other_main_branches_and_checkouts_are_described_honestly(
    sample_repo: Path, tmp_path: Path
) -> None:
    def notice(repo: Path) -> str:
        head = git(repo, "rev-parse", "HEAD")
        return intent.proposal_stamp({"repo": str(repo)}, head).get("branch_notice", "")

    assert notice(sample_repo) == ""  # on main, with no remote
    git(sample_repo, "checkout", "-qb", "older")
    git(sample_repo, "checkout", "-q", "main")
    git(sample_repo, "commit", "--allow-empty", "-qm", "Only on local main")
    git(sample_repo, "checkout", "-q", "older")
    assert notice(sample_repo).startswith("older is checked out, not main. main (last commit ")
    assert "has 1 commit that this checkout lacks" in notice(sample_repo)
    assert "fetch" not in notice(sample_repo)
    git(sample_repo, "checkout", "-q", "main")
    git(sample_repo, "branch", "-m", "main", "trunk")
    assert notice(sample_repo) == ""  # nothing here says which branch is the main one
    git(sample_repo, "update-ref", "refs/remotes/origin/trunk", "HEAD")
    git(sample_repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
    assert notice(sample_repo) == ""
    git(sample_repo, "checkout", "-qb", "practice")
    assert notice(sample_repo) == "practice is checked out, not trunk."
    git(sample_repo, "checkout", "-q", "--detach")
    assert notice(sample_repo) == "No branch is checked out, so this is not trunk."
    # With no saved origin/HEAD, the branch's own copy on origin can still be ahead.
    git(sample_repo, "checkout", "-q", "trunk")
    git(sample_repo, "symbolic-ref", "--delete", "refs/remotes/origin/HEAD")
    git(sample_repo, "checkout", "-q", "--detach")
    git(sample_repo, "commit", "--allow-empty", "-qm", "Elsewhere")
    git(sample_repo, "update-ref", "refs/remotes/origin/trunk", "HEAD")
    git(sample_repo, "checkout", "-q", "trunk")
    assert notice(sample_repo).startswith("The saved origin/trunk (last commit ")
    # A clone cut to one commit counts too few or too many, so no number is given.
    git(sample_repo, "commit", "--allow-empty", "-qm", "Second")
    shallow = tmp_path / "shallow"
    git(tmp_path, "clone", "-q", "--depth=1", sample_repo.as_uri(), str(shallow))
    assert notice(shallow) == ""
    git(sample_repo, "commit", "--allow-empty", "-qm", "Third")
    git(shallow, "fetch", "-q", "origin")
    assert "cannot count" in notice(shallow) and "1 commit" not in notice(shallow)


def test_comparing_branches_never_fetches(
    sample_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A partial clone fetches a missing commit on demand unless Git is told not to."""
    git(sample_repo, "config", "uploadpack.allowFilter", "true")
    git(sample_repo, "config", "uploadpack.allowAnySHA1InWant", "true")
    partial = tmp_path / "partial"
    git(tmp_path, "clone", "-q", "--filter=blob:none", sample_repo.as_uri(), str(partial))
    git(sample_repo, "commit", "--allow-empty", "-qm", "Only on the remote")
    missing = git(sample_repo, "rev-parse", "HEAD")
    ref = partial / ".git/refs/remotes/origin/main"
    ref.parent.mkdir(parents=True, exist_ok=True)
    ref.write_text(missing + "\n")
    stamp = intent.proposal_stamp({"repo": str(partial)}, git(partial, "rev-parse", "HEAD"))
    monkeypatch.setenv("GIT_NO_LAZY_FETCH", "1")
    absent = subprocess.run(["git", "-C", str(partial), "cat-file", "-e", missing], check=False)
    assert absent.returncode  # still not here
    assert "could not compare" in stamp["branch_notice"]
