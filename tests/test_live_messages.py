"""Messages to a running job: applied, declined in one sentence, never answered by accident."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from agent_arena import flow, intent, watch
from agent_arena.errors import ArenaError
from agent_arena.events import EventLog, read_events
from agent_arena.runs import EVENTS_FILE, post, read_inbox

# ruff: noqa: F811
from .test_flow import (  # noqa: F401
    RIGHT_AT_ONCE,
    build_spec,
    install_codex,
    no_prices,
    repo,
    sh,
)
from .test_team_followup import MODELS, OPTIMAL, start  # noqa: F401
from .test_team_recovery import SINGLE, propose, sample, team

UNUSED = "Not used: the run ended before a builder could act on it"


def receipts(run_dir: Path) -> list[tuple[str, str, str]]:
    return [
        (e["state"], e.get("step", ""), e["message"])
        for e in read_events(run_dir / EVENTS_FILE)
        if e["kind"] == "note" and e.get("re")
    ]


def go(repo: Path, folder: Path, spec: dict[str, Any], when: tuple[str, str], note: str) -> Any:
    folder.mkdir(parents=True)

    def send(event: dict[str, Any]) -> None:
        if (event["kind"], event.get("step")) == when and not read_inbox(folder):
            post(folder, "note", "all", note)

    base = sh(repo, "rev-parse", "HEAD").strip()
    return flow.execute(flow.validate(spec), folder, repo=repo.resolve(), base=base, listener=send)


@pytest.mark.parametrize("breaks", [False, True])
def test_a_builders_own_report_never_answers_a_note(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, breaks: bool
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE + ("\nsys.exit(3)" if breaks else ""))
    folder = tmp_path / "runs" / "one"
    result = go(repo, folder, build_spec(repo), ("step_finished", "plan"), "Use lower case.")
    assert result["ok"] is not breaks
    assert receipts(folder) == [("received", "build", "Use lower case.")]


@pytest.mark.parametrize("reply", ["", "The file holds one word."])
def test_a_late_note_is_answered_by_the_reviewer_or_declined_in_one_sentence(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply: str
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
    spec = build_spec(repo)
    verdict = {"approved": True, "scope_ok": True, "findings": []}
    spec["nodes"][3]["script"] = [json.dumps({**verdict, **({"reply": reply} if reply else {})})]
    folder = tmp_path / "runs" / "late"
    asked = "How long is the file?"
    assert go(repo, folder, spec, ("step_finished", "build"), asked)["ok"]
    last = ("answered", "review", reply) if reply else ("missed", "", UNUSED)
    assert receipts(folder) == [("received", "review", asked), last]


def test_a_note_the_repair_builder_was_given_is_not_called_unused(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample(repo, value=2)
    team(tmp_path, monkeypatch, initial=0)
    folder = tmp_path / "runs" / "repair"
    spec = propose(repo, SINGLE)["spec"]
    assert go(repo, folder, spec, ("step_finished", "build"), "Keep the name value.")["ok"]
    assert receipts(folder) == [("received", "recover", "Keep the name value.")]
    repair = [
        e["task"]
        for e in read_events(folder / EVENTS_FILE)
        if e["kind"] == "agent_started" and e.get("step") == "repair"
    ]
    assert len(repair) == 1 and "Keep the name value." in repair[0]


@pytest.mark.parametrize("mode", ["flow", "build"])
@pytest.mark.parametrize(
    "text",
    ["upgrade to smarter models", OPTIMAL, "stop after this step", "Push it to main."]
    + ["add 2 more agents", "abort", "kill it", "restart", "push it", "open a pull request"],
)
def test_no_route_hands_a_request_about_the_run_to_an_agent(
    tmp_path: Path, mode: str, text: str
) -> None:
    running = {"state": "running", "mode": mode}
    for to in ("all", "b1"):
        with pytest.raises(ArenaError) as refused:
            watch.tell(tmp_path, running, {"kind": "note", "to": to, "value": text})
        assert str(refused.value).count(".") == 1 and str(refused.value).endswith(".")
    assert not read_inbox(tmp_path)
    # A note to one builder that only sounds like Git, or like a stop, goes through.
    for said in (
        "Accept tabs too.",
        "Push it onto the undo stack.",
        "Stop the crash on an empty cart",
    ):
        watch.tell(tmp_path, running, {"kind": "note", "to": "b1", "value": said})
        assert read_inbox(tmp_path)[-1]["value"] == said


def test_live_messages_about_the_run_are_declined_in_one_sentence_with_a_way_through(
    tmp_path: Path, start: dict[str, Any]
) -> None:
    root = tmp_path / "runs"
    working = {"state": "running", "mode": "build"}
    body = {
        "conversational": True,
        "live_steering": True,
        "room": {"kind": "run", "name": "first"},
        "models": [*MODELS, "claude:opus"],
    }
    with EventLog(root / "first" / EVENTS_FILE) as log:
        log.emit("run", "run_started", **start)
        for text in (
            "use opus for the review",
            "set effort to high",
            "add another reviewer",
            "make it use opus",
            "can we use opus instead",
            "allow two more repairs",
            "allow more retries",
            "increase the time limit",
            "give it more time",
            # These may be about the code, so the sentence is true and he can still send them.
            "push it onto the stack",
            "merge defaults into config",
            "publish it as an event",
            "switch to master-detail layout",
            "put the logo on main",
            "stop working",
            "cancel the job",
            "start again from scratch",
            "when it's done push it to main",
            "once the tests pass push it",
            "make a PR",
            "commit this",
            "make a new branch for this",
            "put this on a new branch",
            "tag a release",
            "commit the changes",
            "deploy it",
            "opus please",
            "let codex handle the css",
            "the reviewer should be opus",
            "I want two reviewers",
            "effort should be high",
            "make the agents faster",
            "finish by 5pm",
            "you can stop now",
        ):
            reply = intent.resolve(root, {**body, "text": text})
            assert reply["intent"] == "clarify", text
            assert reply["question"].count(".") == 1 and "?" not in reply["question"]
            assert [c["act"] for c in reply["choices"]] == ["send-note"], text
            posted = watch.tell(tmp_path, working, {"value": text})
            assert posted["entry"]["value"] == text
        for text in (
            "Rename the User model to Account.",
            "How many agents are you using?",
            "Add more time to the countdown.",
            "Increase the timeout of the request to 30 seconds.",
            "Allow two more items in the cart.",
            "Restart the server after the migration.",
            # The project can have models, agents, a budget and paths of its own.
            "the model should save after each epoch",
            "the User model needs an email field",
            "use the User model we already have",
            "the agent loops forever",
            "the monthly budget should reset on the 1st",
            "it should call claude not openai",
            "use the colours from styles/theme.css",
            "copy the steps from .github/workflows/ci.yml",
            "add a team page with everyone's photo",
            "if two people have the same email merge them",
            "load the images from static/img",
            "copy the footer from main.html",
            "refresh every 5 minutes",
            "sessions should last 20 minutes",
            "add a branch picker to the settings page",
            "use the team colours",
        ):
            assert intent.resolve(root, {**body, "text": text})["intent"] == "steer", text


def test_a_team_that_already_sizes_itself_is_not_offered_the_same_plan(
    tmp_path: Path, start: dict[str, Any]
) -> None:
    root = tmp_path / "runs"
    start = copy.deepcopy(start)
    next(n for n in start["spec"]["nodes"] if n["id"] == "build")["adaptive"] = True
    body = {
        "conversational": True,
        "live_steering": True,
        "room": {"kind": "run", "name": "first"},
        "models": MODELS,
        "text": OPTIMAL,
    }
    with EventLog(root / "first" / EVENTS_FILE) as log:
        log.emit("run", "run_started", **start)
        reply = intent.resolve(root, body)
    assert reply["intent"] == "clarify" and "nothing was changed" in reply["question"]
