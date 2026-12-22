"""An ordinary message is clearly a question, clearly work, or gets one question back.

A request for work must never turn into a read-only answer without saying so. A plain
question must not cost an extra step. Nothing here may call a provider.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from agent_arena import intent, project_intent, registry
from agent_arena.events import EventLog
from agent_arena.runs import EVENTS_FILE

MODELS = ["codex:gpt-6.3-astra", "claude:fable", "claude:sonnet"]

WORK = [
    "Let's get a useable version of this running.",
    "Get this app up and running and get all branches merged into main and review and merge "
    "all PR's if they are ok to merge.",
    "Run a swarm of agents that gets this repo into a working tested state.",
    "Fix the failing tests.",
    "Make all the tests pass.",
    "Get the app working.",
    "Finish this project.",
    "Make it work",
    "sort out the broken tests please",
    "Can you get this working?",
    "this is broken, fix it",
    "try and fix it",
    "look into this repo and try and fix it",
    "i want this finished by tomorrow",
    "get it to the point where i can demo it",
    "clean this up and make sure it runs",
    "the tests are red, make them green",
    "work through everything thats broken until its done",
    "make this actually usable",
    "can you just make it run",
    "please finish the search feature",
    "implement the missing functions",
    "keep going until everything passes",
    "build whats left and test it",
    "use as many agents as you need and get this done",
    "get codex and claude to finish this together",
    "wire the search into the app",
    "add a login page",
    "refactor the maths module",
    "sort this out overnight",
    "do the next thing on the handoff",
    "continue where the last run stopped",
]
QUESTIONS = [
    "why are the tests failing?",
    "what does this project do?",
    "how do I get this working?",
    "what's left to do?",
    "is this ready to demo?",
    "explain app/maths.py",
    "what would it take to finish this?",
    "which tests are failing and why",
]
# Work that no list of verbs foresees, or that comes in the shape of a question.
UNFORESEEN = [
    "the search page is still broken",
    "it crashes when the cart is empty",
    "can we finish this tonight?",
    "could we add a login page?",
    "why don't you just finish it",
    "how about fixing the search",
    "do the rest",
    "do the tasks in the notes",
    "do what's left",
    "solve the failing tests",
    "what is broken? fix it.",
    "tell me what is wrong and fix it",
    "work out what is left and do it",
    "can you handle the search bug?",
    "i need the search to work",
    "we need a dark mode",
    "tackle the open items in the readme",
    "take this over the finish line",
    "fix it",
    "try again",
    "tidy the parser",
    "dark mode",
]
# Questions without a question mark, or that do not open with a question word.
PLAIN = [
    "do the tests pass",
    "do we have tests for the cart?",
    "do all the tests still pass?",
    "how do I find the bug and fix it?",
    "how would you finish this?",
    "should we add a login page?",
    "can this run on windows?",
    "i want to understand how the cart works",
    "i wonder why the total is wrong",
    "see why the tests fail",
    "check whether the tests cover the cart",
    "can you see why the tests fail?",
    "anything missing before the demo?",
    "the tests fail on my machine, any idea why?",
    "explain the cart and keep it short",
    "what is the best way to finish this and test it?",
    "tell me about the parser",
    "find the bug in the cart",
    "give me a summary",
    "solve x - 1 = 0",
    "don't change anything, just explain the cart",
    "can you give an example?",
    "get a list of the unfinished functions",
    "let's discuss how to finish this",
]


@pytest.fixture
def sample_repo(tmp_path: Path) -> Path:
    path = tmp_path / "shop"
    (path / "tests").mkdir(parents=True)
    (path / "cart.py").write_text("def total(items):\n    raise NotImplementedError\n")
    (path / "tests" / "test_cart.py").write_text(
        "import unittest\n\nfrom cart import total\n\n\nclass T(unittest.TestCase):\n"
        "    def test_total(self):\n        self.assertEqual(total([1, 2]), 3)\n"
    )
    who = ["-c", "user.name=t", "-c", "user.email=t@localhost"]
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], [*who, "commit", "-qm", "base"]):
        subprocess.run(["git", "-C", str(path), *args], check=True)
    return path


@pytest.fixture(autouse=True)
def no_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    def called(*_: Any, **__: Any) -> None:
        raise AssertionError("resolving a message called a provider")

    monkeypatch.setattr(registry, "refresh", called)
    monkeypatch.setattr("agent_arena.flow.run_agent", called)


def read(root: Path, repo: Path | None, text: str, **extra: Any) -> dict[str, Any]:
    draft = {"repo": str(repo or ""), "repo_explicit": bool(repo), "text": ""}
    body = {"text": text, "conversational": True, "models": MODELS, "draft": draft, **extra}
    return intent.resolve(root, body)


def kind(found: dict[str, Any]) -> str:
    if any(node["kind"] == "build" for node in (found.get("spec") or {}).get("nodes", [])):
        return "work"
    if found["intent"] == "clarify":
        return "asks"
    return "answer" if found.get("answer") is True else found["intent"]


def choices(found: dict[str, Any]) -> list[str]:
    return [choice.get("reading", "") for choice in found.get("choices", [])]


@pytest.mark.parametrize("text", WORK + UNFORESEEN)
def test_work_is_proposed_or_asked_about_but_never_read_only(
    tmp_path: Path, sample_repo: Path, text: str
) -> None:
    found = read(tmp_path, sample_repo, text)
    assert kind(found) in ("work", "asks"), found
    assert not (kind(found) == "asks" and found["mutate_draft"])


@pytest.mark.parametrize("text", QUESTIONS + PLAIN)
def test_a_plain_question_goes_straight_to_a_read_only_answer(
    tmp_path: Path, sample_repo: Path, text: str
) -> None:
    found = read(tmp_path, sample_repo, text)
    assert kind(found) in ("answer", "conversation"), found
    assert "spec" not in found


@pytest.mark.parametrize(
    "text",
    ["Finish this project.", "please finish the search feature", "sort this out overnight"]
    + ["i want this finished by tomorrow", "get codex and claude to finish this together"],
)
def test_an_ordinary_instruction_needs_no_extra_question(
    tmp_path: Path, sample_repo: Path, text: str
) -> None:
    assert kind(read(tmp_path, sample_repo, text)) == "work"


def test_the_one_question_has_two_answers_and_keeps_the_words(
    tmp_path: Path, sample_repo: Path
) -> None:
    text = "the search page is still broken"
    found = read(tmp_path, sample_repo, text)
    assert kind(found) == "asks" and not found["mutate_draft"]
    assert choices(found) == ["change", "answer"]
    assert sample_repo.name in found["question"]
    change = read(tmp_path, sample_repo, text, reading="change")
    assert kind(change) == "work" and change["spec"]["task"] == text
    answer = read(tmp_path, sample_repo, text, reading="answer")
    assert kind(answer) == "answer" and answer["text"] == text and answer["cwd"]
    # Only his click counts. Any other value is ignored, and explicit limits on writing still hold.
    assert kind(read(tmp_path, sample_repo, text, reading="yes")) == "asks"


def test_no_project_means_nothing_to_change(tmp_path: Path) -> None:
    assert kind(read(tmp_path, None, "the search page is still broken")) == "answer"


def test_an_open_plan_is_refined_without_the_question(tmp_path: Path, sample_repo: Path) -> None:
    plan = read(tmp_path, sample_repo, "Add a login page.")
    draft = {
        "repo": str(sample_repo),
        "text": "Add a login page.",
        "flow": {"mode": "engineering", "spec": plan["spec"]},
    }
    found = read(tmp_path, sample_repo, "with a dark theme", draft=draft)
    assert found["intent"] == "task" and not found.get("answer")
    assert found["text"] == "Add a login page.\n\nwith a dark theme"


def test_a_pending_question_does_not_swallow_a_request_for_work(
    tmp_path: Path, sample_repo: Path
) -> None:
    draft = {
        "repo": str(sample_repo),
        "text": "What does this project do?",
        "proposal": {"request": {"mode": "ask", "cwd": str(sample_repo)}},
    }
    text = "take this over the finish line"
    assert choices(read(tmp_path, sample_repo, text, draft=draft)) == ["change", "answer"]
    answer = read(tmp_path, sample_repo, text, draft=draft, reading="answer")
    assert answer["text"] == "What does this project do?\n\n" + text


def run(root: Path, repo: Path, mode: str, ok: bool) -> Path:
    folder = root / f"20260101T000000Z-{mode}-aaaaaa"
    with EventLog(folder / EVENTS_FILE) as log:
        if mode == "flow":
            log.emit("run", "run_started", mode="flow", task="Get this working.", repo=str(repo))
            log.emit("run", "check", name="tests", step="tests", status="FAIL", detail="exit 1")
        else:
            log.emit("run", "run_started", mode="ask", question="What is left?", cwd=str(repo))
        log.emit("run", "run_finished", ok=ok, state="passed" if ok else "failed", reason="tests")
    return folder


@pytest.mark.parametrize(("mode", "ok"), [("flow", False), ("ask", True)])
def test_a_finished_run_asks_too_and_keeps_its_evidence_for_questions(
    tmp_path: Path, sample_repo: Path, mode: str, ok: bool
) -> None:
    folder = run(tmp_path, sample_repo, mode, ok)
    before = (folder / EVENTS_FILE).read_bytes()
    room = {"room": {"kind": "run", "name": folder.name}, "draft": {}}
    text = "take this over the finish line"
    assert choices(read(tmp_path, None, text, **room)) == ["change", "answer"]
    change = read(tmp_path, None, text, **room, reading="change")
    assert kind(change) == "work" and change["repo"] == str(sample_repo)
    answer = read(tmp_path, None, text, **room, reading="answer")
    assert answer["intent"] == "conversation" and not answer["mutate_draft"]
    for question in ("Why did it fail?", "What does that mean?"):
        assert read(tmp_path, None, question, **room)["intent"] == "conversation"
    assert (folder / EVENTS_FILE).read_bytes() == before


def test_a_short_follow_up_keeps_the_objective_of_its_run(
    tmp_path: Path, sample_repo: Path
) -> None:
    """ "Fix it" means nothing without the request that failed."""
    folder = run(tmp_path, sample_repo, "flow", False)
    room = {"room": {"kind": "run", "name": folder.name}, "draft": {}}
    assert choices(read(tmp_path, None, "fix it", **room)) == ["change", "answer"]
    change = read(tmp_path, None, "fix it", **room, reading="change")
    assert change["spec"]["task"] == "Get this working.\n\nfix it"
    assert read(tmp_path, None, "finish it", **room)["spec"]["task"].startswith("Get this working.")
    assert read(tmp_path, None, "Add a menu", **room)["spec"]["task"] == "Add a menu"


def test_a_short_reply_to_an_answer_continues_that_conversation(
    tmp_path: Path, sample_repo: Path
) -> None:
    folder = run(tmp_path, sample_repo, "ask", True)
    room = {"room": {"kind": "run", "name": folder.name}, "draft": {}}
    assert read(tmp_path, None, "Option 3", **room)["intent"] == "conversation"
    assert choices(read(tmp_path, None, "fix it", **room)) == ["change", "answer"]


def test_the_reading_is_a_local_rule(sample_repo: Path) -> None:
    repo = str(sample_repo)
    assert project_intent.action("Finish this project.", repo) == "change"
    assert project_intent.action("what's left to do?", repo) == "answer"
    assert project_intent.action("the search page is still broken", repo) == ""
    json.dumps(intent.resolve(sample_repo.parent, {"text": "hm", "models": MODELS}))
