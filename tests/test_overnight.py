"""A request that says overnight proposes one: supervised, long enough and with enough calls."""

from __future__ import annotations

import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from agent_arena import intent, project_intent, recipe, workflow

MODELS = ["codex:gpt-6.3-astra", "claude:claude-fable-5-2", "claude:sonnet"]

NIGHT = [
    "Get this project working and tested overnight.",
    "Keep going all night until every test passes.",
    "Finish this project tonight.",
    "Work on this until morning.",
    "Work on this until the morning, please",
    "Overnight, fix the failing tests.",
    "Tonight, get every test passing.",
    "Tonight please finish the parser",
    "I'm going to bed. Get this project working by the morning.",
    "Make all the tests pass. You have until morning.",
    "Fix everything that is broken tonight",
    "Get it working while I'm asleep",
    "sort this out overnight",
    "Build a login page overnight",
    "Use 3 agents to finish this overnight",
    "Can you keep working on this through the night?",
    "Fix the overnight job tonight.",
    "Fix the failing tests and run all night",
    "Fix the failing tests overnight, for 5 hours.",
    "Do as much as you can overnight",
    "Don't stop until morning, get the tests passing",
    "Please work through the night on this project and fix the tests",
    "I want this done by morning",
    "I need the login page finished by tomorrow morning",
    "Get the tests passing. Let it run overnight.",
    "Keep working until 7am and get the tests green",
    "Fix the tests in an overnight run.",
    "Start an overnight run that fixes the failing tests",
    "Work overnight to get the search finished",
    "Get this working, take all night if you need",
    "Refactor the parser and add tests for it tonight.",
    "Try to fix the crash overnight",
    "Fix the tests that are failing overnight",
    "Let the agents work on this all night",
    "Get codex and claude to work on this overnight",
    "Carry on overnight with the parser",
    "The tests should all pass by the morning",
    "Solve all the failing tests tonight, don't stop until they pass",
]
# Each of these says what the project does at night, or says not to work then.
DAY = [
    "Add an overnight shipping option",
    "Add overnight shipping",
    "Fix the overnight job",
    "Finish the overnight sync",
    "Show tonight's games",
    "Add a page that lists the events tonight",
    "Make the backup run overnight",
    "Change the cron to run overnight",
    "Add a job that runs overnight",
    "Add a job to run overnight",
    "Fix the crash that happens overnight",
    "Keep users signed in overnight",
    "Support parking overnight",
    "Let people book overnight stays",
    "Rename the tab to Tonight",
    'Change the label to "All night"',
    "Add a cleanup job and let it run overnight",
    "Add a cleanup job. It should run overnight.",
    "Don't work on this overnight, just fix the typo",
    "Fix the typo, but not overnight",
    "Add a filter for tonight",
    "The sync breaks overnight, fix it",
    "Overnight the server crashes, fix it",
    "Fix the cart, the login page breaks overnight",
    "Add a button that says tonight",
    "Make the report ready by 7am every day",
    "Update the homepage to show tonight",
    "Make the shop open all night",
    "Keep the server running all night",
    "Get the lights to stay on all night",
    "Fix the bug where the app sleeps all night",
    "Add an option to ship overnight",
    "Make alarms silent until 7am",
    "Add a countdown until morning",
    "Mute alerts until morning",
    "Why do the tests fail overnight?",
    "Stop the app sleeping overnight",
    "Customers can book a room for the night",
    "Fix the failing tests.",
    "Get this project working.",
]


@pytest.fixture
def project(tmp_path: Path) -> Path:
    repo = tmp_path / "demo"
    (repo / "tests").mkdir(parents=True)
    (repo / "tests/test_it.py").write_text(
        "import unittest\n\n\nclass T(unittest.TestCase):\n"
        "    def test_it(self):\n        self.assertTrue(True)\n"
    )
    for args in (
        ["init", "-q", "-b", "main"],
        ["add", "-A"],
        ["-c", "user.name=T", "-c", "user.email=t@local", "commit", "-qm", "start"],
    ):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    return repo


def ask(
    tmp_path: Path, repo: Path, text: str, draft: dict[str, Any] | None = None
) -> dict[str, Any]:
    root = tmp_path / "runs"
    root.mkdir(exist_ok=True)
    chosen = {"repo": str(repo), "repo_explicit": True, **(draft or {})}
    body = {"text": text, "conversational": True, "models": MODELS, "draft": chosen}
    return intent.resolve(root, body)


@pytest.mark.parametrize("text", NIGHT)
def test_work_for_the_night_is_heard(text: str) -> None:
    assert project_intent.overnight(text)


@pytest.mark.parametrize("text", DAY)
def test_a_feature_for_the_night_is_not_work_for_the_night(text: str) -> None:
    assert not project_intent.overnight(text)


@pytest.mark.parametrize("text", NIGHT)
def test_the_plan_is_an_overnight_run(tmp_path: Path, project: Path, text: str) -> None:
    found = ask(tmp_path, project, text)
    assert found["intent"] == "engineering", found.get("question")
    spec = found["spec"]
    assert spec["overnight"] is True
    limits = spec["limits"]
    if not re.search(r"\d", text) or "agents" in text:
        assert limits["minutes"] == 480
    # One call every two minutes, which no real agent keeps up for a whole night.
    assert limits["calls"] >= limits["minutes"] // 2
    workflow.validate(spec)
    # Repairs have no fixed number. Every other plan keeps one.
    back = [e for e in spec["edges"] if e["when"] == "fail" and e["from"] != "review"]
    assert back and not any("max" in e for e in back)


@pytest.mark.parametrize("text", ["Add an overnight shipping option", "Get this project working."])
def test_other_work_keeps_its_ordinary_limits(tmp_path: Path, project: Path, text: str) -> None:
    spec = ask(tmp_path, project, text)["spec"]
    assert "overnight" not in spec
    assert spec["limits"]["minutes"] == 90 and spec["limits"]["calls"] <= 10
    assert all("max" in e for e in spec["edges"] if e["when"] in ("fail", "refused"))


def test_both_sentences_own_the_failures_at_the_start(tmp_path: Path, project: Path) -> None:
    for text in (
        "Get this project working and tested overnight.",
        "Keep going all night until every test passes.",
        "Work on this until morning.",
        "Tonight, get every test passing.",
    ):
        assert project_intent.failure_scope(text) == "all"
        assert project_intent.action(text, str(project)) == "change"
    assert project_intent.failure_scope("Build a login page overnight") == "none"


@pytest.mark.parametrize(
    ("text", "minutes", "calls"),
    [
        ("Fix the failing tests overnight, for 5 hours.", 300, 150),
        ("Get this project working overnight, at most 12 hours.", 720, 360),
        ("Get this project working overnight with at most 40 calls.", 480, 40),
        ("Get this project working overnight in 90 minutes and 20 calls.", 90, 20),
    ],
)
def test_a_limit_that_he_names_wins(
    tmp_path: Path, project: Path, text: str, minutes: int, calls: int
) -> None:
    limits = ask(tmp_path, project, text)["spec"]["limits"]
    assert (limits["minutes"], limits["calls"]) == (minutes, calls)


def test_a_number_of_repairs_that_he_names_is_kept(tmp_path: Path, project: Path) -> None:
    spec = ask(tmp_path, project, "Get this project working overnight with at most 5 repairs.")[
        "spec"
    ]
    back = [e for e in spec["edges"] if e["when"] == "fail" and e["from"] != "review"]
    assert [e["max"] for e in back] == [5]
    assert spec["overnight"] and spec["limits"]["calls"] == 240


def test_a_clock_time_sets_the_hours() -> None:
    night = datetime.fromisoformat("2026-01-05T23:00:00+00:00")
    until = project_intent.minutes_until
    assert until("Keep working until 7am", night) == 480
    assert until("Get the tests passing by 6:30 am tomorrow", night) == 450
    assert until("Work on this until 8 in the morning", night) == 540
    assert until("Work on this tonight until midnight", night) == 60
    assert until("Work on this until morning", night) is None
    assert until("Work on this until 25am", night) is None
    # The time in a feature is not a limit.
    assert until("Fix the report that goes out by 7am, overnight", night) is None


def test_a_team_gets_the_night_too(tmp_path: Path, project: Path) -> None:
    spec = ask(tmp_path, project, "Use 3 agents to get this project working overnight")["spec"]
    build = next(n for n in spec["nodes"] if n["id"] == "build")
    assert spec["overnight"] and build["takes"] == 3 and spec["limits"]["minutes"] == 480
    assert spec["limits"]["calls"] >= 240
    workflow.validate(spec)


def test_one_provider_gets_the_night_too(tmp_path: Path, project: Path) -> None:
    root = tmp_path / "runs"
    root.mkdir()
    spec = intent.resolve(
        root,
        {
            "text": "Get this project working overnight.",
            "conversational": True,
            "models": ["codex:gpt-6.3-astra"],
            "draft": {"repo": str(project), "repo_explicit": True},
        },
    )["spec"]
    assert spec["overnight"] and spec["limits"]["minutes"] == 480
    flow = workflow.validate(spec)
    assert {flow.bounds[e.key] for e in flow.edges if e.when == "fail"} == {None}


def test_an_open_plan_becomes_overnight_and_back(tmp_path: Path, project: Path) -> None:
    first = ask(tmp_path, project, "Get this project working.")
    assert "overnight" not in first["spec"]

    def reply(text: str, spec: dict[str, Any]) -> dict[str, Any]:
        flow = {"mode": "engineering", "spec": spec}
        return ask(tmp_path, project, text, {"text": spec["task"], "flow": flow})

    for words in ("do it overnight", "Overnight please", "keep going all night", "run it tonight"):
        later = reply(words, first["spec"])
        assert later["intent"] == "modify", (words, later)
        spec = later["spec"]
        assert spec["overnight"] and spec["limits"]["minutes"] == 480, words
        assert spec["limits"]["calls"] == 240
        assert spec["task"].startswith("Get this project working.")
        workflow.validate(spec)
    back = reply("not overnight", spec)["spec"]
    assert "overnight" not in back and back["limits"]["minutes"] == 90
    assert back["limits"]["calls"] == first["spec"]["limits"]["calls"]
    workflow.validate(back)
    # A limit from the first message still holds.
    capped = ask(tmp_path, project, "Get this project working with at most 30 calls.")["spec"]
    assert reply("do it overnight", capped)["spec"]["limits"]["calls"] == 30


def test_the_direct_form_proposes_it_too(tmp_path: Path, project: Path) -> None:
    root = tmp_path / "runs"
    root.mkdir()
    body = {"text": "Get this project working overnight.", "repo": str(project), "models": MODELS}
    plan = recipe.propose(root, body)
    assert plan["kind"] == "flow" and plan["request"]["spec"]["overnight"] is True
    assert plan["calls"] == 240 and plan["ready"]


def test_the_night_belongs_to_the_approved_plan(tmp_path: Path, project: Path) -> None:
    found = ask(tmp_path, project, "Get this project working overnight.")
    spec = found["spec"]
    request = {"mode": "flow", "spec": spec, "text": spec["task"], "repo": str(project)}
    head = intent.repo_head_of(str(project))
    approved = intent.proposal_stamp(request, head)["revision"]
    changed = {**request, "spec": {k: v for k, v in spec.items() if k != "overnight"}}
    assert intent.proposal_stamp(changed, head)["revision"] != approved


def test_running_the_tests_overnight_is_still_only_a_check(tmp_path: Path, project: Path) -> None:
    found = ask(tmp_path, project, "Run the tests overnight")
    assert found["intent"] == "checks" and found["spec"]["limits"]["calls"] == 0


def test_only_an_overnight_plan_may_leave_repairs_open(tmp_path: Path, project: Path) -> None:
    spec = ask(tmp_path, project, "Get this project working overnight.")["spec"]
    day = {k: v for k, v in spec.items() if k != "overnight"}
    with pytest.raises(workflow.ArenaError, match="other_tool needs an overnight run"):
        workflow.validate(day)
    day["nodes"] = [{k: v for k, v in n.items() if k != "other_tool"} for n in day["nodes"]]
    with pytest.raises(workflow.ArenaError, match="Recovery must return"):
        workflow.validate(day)
    words = "\n".join(workflow.describe(workflow.validate(spec)))
    assert "as long as repairs make progress" in words
