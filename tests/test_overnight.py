"""A request that says overnight proposes one: supervised, long enough and with enough calls."""

from __future__ import annotations

import re
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from agent_arena import flow, intent, project_intent, recipe, workflow, workflows

MODELS = ["codex:gpt-6.3-astra", "claude:claude-fable-5-2", "claude:sonnet"]
NO_PLANNER = ["claude:sonnet", "codex:gpt-5"]  # neither may guide the repairs of a team
ONE_TOOL = ["codex:gpt-5"]
SPLIT = "Have Claude and Codex split the work and get this project working overnight"
BETWEEN = "Split the work between Claude and Codex and get this project working overnight."
TEAM = "Use a team of agents to get this project working overnight."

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
    tmp_path: Path,
    repo: Path,
    text: str,
    draft: dict[str, Any] | None = None,
    models: list[str] = MODELS,
) -> dict[str, Any]:
    root = tmp_path / "runs"
    root.mkdir(exist_ok=True)
    chosen = {"repo": str(repo), "repo_explicit": True, **(draft or {})}
    body = {"text": text, "conversational": True, "models": models, "draft": chosen}
    return intent.resolve(root, body)


@pytest.mark.parametrize("text", NIGHT)
def test_work_for_the_night_is_heard(text: str) -> None:
    assert project_intent.overnight(text)


@pytest.mark.parametrize("text", DAY)
def test_a_feature_for_the_night_is_not_work_for_the_night(text: str) -> None:
    assert not project_intent.overnight(text)


# "Not" and "without" deny the clause that they stand in and no later one.
STILL_NIGHT = [
    "Don't change the tests, fix the code overnight.",
    "Don't ask me anything, just get this project working overnight.",
    "Never push anything and fix the failing tests overnight.",
    "Without changing the API, fix the failing tests overnight.",
    "Do not touch the docs, then get every test passing tonight.",
    "Fix the failing tests overnight for 10 hours.",
    "Get this project working and tested overnight for 12 hours.",
    "Fix the failing tests tonight for 90 minutes",
    "Get the tests passing overnight, stop at 5am.",
    "Add dark mode overnight.",
    "Implement batch processing overnight.",
    "Add payment processing overnight.",
    "Update the pricing overnight",
    "Fix the server so it runs by the morning.",
    "Write a script to convert the data tonight",
    "Have Codex and Claude work on this in parallel overnight and get the tests passing",
    "Get this project working. Split the work across two builders overnight.",
    "Use Codex and Claude to finish this overnight.",
    "Split app.py into two modules overnight.",
    "Add a function to convert the units overnight",
    "Add a flag for verbose output overnight",
    "Get this project working overnight. Don't wake me before 7am.",
    "Get this project working overnight. Don't ask me anything overnight.",
    "Finish this project tonight. I will not be back until 8am.",
    "Fix the failing tests and don't spend more than $10 overnight.",
    "Finish the app overnight, but don't push anything tonight.",
]
# What he adds about the night itself, or about himself, does not take the night back.
FOR_THE_NIGHT = [
    "without asking me anything until morning",
    "without waking me before 7am",
    "Do not change the API tonight",
    "Do not change, rename or delete the tests overnight",
    "Do not wait for me until morning",
    "Don't ask or wake me overnight",
    "Don't push, commit or merge anything overnight",
    "Don't deploy anything overnight",
    "Don't use more than 50 calls overnight",
    "I do not want to be woken before 7am",
    "I will not be able to answer until morning",
    "I will not be at my desk until 8am",
    "Never push anything tonight",
    "You don't need to ask me anything until morning",
    "I don't need it until 9am",
    "It doesn't have to be done by morning",
    "I don't want to wait until morning",
    "Don't touch the README tonight",
]
NOT_THE_NIGHT = [
    "Do not build, test or deploy overnight",
    "Do not leave it running overnight",
    "Do not let it run overnight",
    "Do not, under any circumstances, run this overnight",
    "Don't change it overnight",
    "Don't go all night",
    "Don't schedule it overnight",
    "Don't spend the whole night on it",
    "Don't start the agents overnight",
    "Don't touch it overnight",
    "Don't use the whole night",
    "Don't let Claude run overnight",
    "Don't let the team work overnight",
    "Don't leave my Mac running overnight",
    "Don't keep the agents busy all night",
    "I don't want my Mac on all night",
    "I do not want this to take all night",
    "I do not want you to work overnight",
    "I don't want an overnight run",
    "It must not run overnight",
    "It should not be overnight",
    "This does not need to run overnight",
    "You do not have to work overnight",
    "Actually no, don't work on it overnight",
]
STILL_DAY = [
    "Don't run this or work on it overnight",
    "Do not start the agents, or run them, overnight",
    "Do not build, test or deploy overnight.",
    "Don't stop now and don't work on it overnight",
    "Get it working now, but not overnight, please",
    "Fix the server so it runs overnight.",
    "Fix the alarm so that it stays on all night.",
    "Make the lights stay on all night.",
    "Add an option to update prices overnight.",
    "Add a cron job to update prices overnight.",
    "Fix the crash we saw overnight.",
    "Split the bill between the guests overnight",
]


@pytest.mark.parametrize("text", STILL_NIGHT)
def test_a_request_for_the_night_is_heard_in_any_word_order(
    tmp_path: Path, project: Path, text: str
) -> None:
    assert project_intent.overnight(text) and not project_intent.not_overnight(text)
    limits = (spec := ask(tmp_path, project, text)["spec"])["limits"]
    assert spec["overnight"] is True and limits["calls"] >= limits["minutes"] // 2


@pytest.mark.parametrize("text", STILL_DAY)
def test_what_the_project_does_at_night_is_still_ordinary_work(text: str) -> None:
    assert not project_intent.overnight(text)


def test_a_wish_for_the_night_is_told_from_a_no_to_it() -> None:
    for wish in FOR_THE_NIGHT:
        assert project_intent.overnight(f"Get this project working overnight. {wish}."), wish
        assert not project_intent.not_overnight(wish), wish
    for no in NOT_THE_NIGHT:
        assert not project_intent.overnight(f"Finish the parser tonight. {no}."), no
        assert project_intent.not_overnight(no), no


@pytest.mark.parametrize(
    "ban",
    [
        "Do not push anything tonight.",
        "Do not wake me before 7am.",
        "Do not send emails before 8am.",
        "Do not merge it until I wake up.",
        "Never deploy overnight.",
        "Tonight, do not touch the API.",
    ],
)
def test_a_ban_for_the_night_asks_for_no_overnight_run(
    tmp_path: Path, project: Path, ban: str
) -> None:
    assert not project_intent.overnight(ban) and not project_intent.not_overnight(ban)
    assert not project_intent.overnight(f"Fix the parser. {ban}")
    for text, night in (("Get this project working.", None), ("Finish this overnight.", True)):
        spec = ask(tmp_path, project, text)["spec"]
        assert spec.get("overnight") is night
        draft = {"text": spec["task"], "flow": {"mode": "engineering", "spec": spec}}
        found = ask(tmp_path, project, ban, draft)
        after = found.get("spec", spec)
        assert (after.get("overnight"), after["limits"]) == (night, spec["limits"]), found


def test_one_failed_call_does_not_end_a_night_of_a_team(tmp_path: Path, project: Path) -> None:
    team = "Use 3 agents to get this project working"
    assert ask(tmp_path, project, f"{team} overnight")["spec"]["limits"]["retries"] == 1
    assert ask(tmp_path, project, team)["spec"]["limits"]["retries"] == 0
    first = ask(tmp_path, project, team)["spec"]
    flow = {"mode": "engineering", "spec": first}
    later = ask(tmp_path, project, "do it overnight", {"text": first["task"], "flow": flow})
    assert later["spec"]["overnight"] and later["spec"]["limits"]["retries"] == 1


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
        ("Get this project working overnight for 10 hours.", 600, 300),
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
    assert until("Fix the failing tests overnight, stop at 5am", night) == 360
    assert until("Fix the tests overnight. It must be ready by 6:30 am", night) == 450
    assert until("Fix the tests overnight. Please have it done by 6am", night) == 420
    assert until("Fix the tests overnight. New orders stop at 5pm", night) is None
    assert until("Work on this until morning", night) is None
    assert until("Work on this until 25am", night) is None
    assert until("Finish this tonight and stop at 06:00", night) == 420
    assert until("Get this working overnight, until 06:30", night) == 450
    assert until("Fix the tests overnight. The run should stop at 5am.", night) == 360
    assert until("Fix the tests overnight. I want it to stop at 5am.", night) == 360
    assert until("Fix the tests overnight. I'd like it to finish by 6am.", night) == 420
    # The time in a feature is not a limit.
    for about_the_project in (
        "Fix the sale banner overnight. It should end at 11pm.",
        "Fix the timer overnight. It must stop at 6pm.",
        "Overnight, fix the alarm. It should stop at 7pm.",
        "Fix the office lights overnight. They should stop at 11pm.",
        "Fix the shop overnight. We finish at 5pm.",
        "Overnight, add an option to mute alerts until 11pm",
        "Fix the rota page overnight. Shifts start at 09:00 and finish at 17:30.",
        "Fix the countdown overnight. It should start at 8pm and stop at 11pm.",
        "Fix the export overnight. It must be ready by 6am every day.",
        "Fix the shop overnight. We must finish at 5pm on Fridays.",
        "Work on this tonight until 11:30.",  # this evening or tomorrow morning
        "Fix the scheduler tonight. Do not send emails before 8am.",
    ):
        assert until(about_the_project, night) is None, about_the_project
    for words, minutes in {
        "Fix the tests overnight. It should stop at 5am.": 360,
        "Fix the tests overnight. We need to finish by 5am.": 360,
        "Keep fixing the tests until midnight tonight.": 60,
        "Fix the tests tonight, until midnight at the latest.": 60,
        "Until midnight tonight, keep fixing the tests.": 60,
        "Fix the parser tonight. Let it run until midnight.": 60,
        "Finish this tonight. It can run until midnight.": 60,
        "Finish this tonight. My Mac is on until midnight.": 60,
        "Finish this tonight. I only have until midnight.": 60,
        "Tonight you can work until midnight.": 60,
        "Fix the tests tonight. Stop at 23:45.": 45,
    }.items():
        assert until(words, night) == minutes, words
    # A long list of opening hours is read in no time.
    began, hours = time.monotonic(), ", ".join(f"shop {n} until 18:00" for n in range(240))
    assert until(f"Overnight, add these: {hours}", night) is None
    assert time.monotonic() - began < 2
    assert until("Fix the report that goes out by 7am, overnight", night) is None


def test_a_team_gets_the_night_too(tmp_path: Path, project: Path) -> None:
    spec = ask(tmp_path, project, "Use 3 agents to get this project working overnight")["spec"]
    build = next(n for n in spec["nodes"] if n["id"] == "build")
    assert spec["overnight"] and build["takes"] == 3 and spec["limits"]["minutes"] == 480
    assert spec["limits"]["calls"] >= 240
    workflow.validate(spec)


def way_back(spec: dict[str, Any], gate: str) -> list[str]:
    """The steps from a failed gate to the next check. None of them may have a number."""
    flow = workflow.validate(spec)
    steps, outcome = [gate], "fail"
    while len(steps) == 1 or flow.nodes[steps[-1]].kind != "check":
        found = [e for e in flow.edges if (e.source, e.when) == (steps[-1], outcome)]
        assert len(found) == 1, f"{steps[-1]} leads nowhere when it says {outcome}"
        assert flow.bounds[found[0].key] is None, found[0]
        steps.append(found[0].target)
        outcome = "pass"
    return steps


def way_most(spec: dict[str, Any]) -> set[int | None]:
    """How many repairs a failed check may lead to."""
    return {e.get("max") for e in spec["edges"] if (e["from"], e["when"]) == ("tests", "fail")}


@pytest.mark.parametrize("models", [MODELS, NO_PLANNER, ONE_TOOL])
@pytest.mark.parametrize(
    "text",
    [
        SPLIT,
        BETWEEN,
        "Get this project working overnight. Split the work across three builders.",
        "Get this project working overnight. Split the work across two builders. No review.",
        "Split the work across two builders and build a login page overnight",
        "Get this project working overnight. Split the work across two builders, at most 9 calls.",
        TEAM,
        "Use 3 agents to get this project working overnight",
        "Use 2 agents to get this project working overnight with automatic recovery.",
        "Get this project working overnight using two competing takes.",
        "Get this project working overnight with 3 parallel builders.",
        "Get this project working overnight without a plan.",
        "Get this project working overnight. No review.",
        "Get this project working overnight using only Codex.",
    ],
)
def test_no_shape_of_an_overnight_plan_ends_at_the_first_red_check(
    tmp_path: Path, project: Path, text: str, models: list[str]
) -> None:
    found = ask(tmp_path, project, text, models=models)
    if found["intent"] == "clarify":
        assert models == ONE_TOOL and re.search("agents|between", text), found["question"]
        return
    spec = found["spec"]
    assert spec["overnight"] is True
    gates = [n["id"] for n in spec["nodes"] if n["kind"] in ("check", "review")]
    writers = [n["id"] for n in spec["nodes"] if n["kind"] == "build"]
    for gate in gates:
        steps = way_back(spec, gate)
        assert steps[-1] == gates[0] and steps[-2] == writers[-1], steps


@pytest.mark.parametrize(
    ("text", "models", "steps"),
    [
        (SPLIT, MODELS, ["recover", "repair"]),
        (SPLIT, NO_PLANNER, ["repair"]),
        (SPLIT, ONE_TOOL, ["repair"]),
        (TEAM, MODELS, ["recover", "repair"]),
        (TEAM, NO_PLANNER, ["repair"]),
        # Both tools build, so no reviewer is independent of every builder.
        (BETWEEN, MODELS, ["repair"]),
    ],
)
def test_shared_out_work_is_repaired_on_the_merged_branch(
    tmp_path: Path, project: Path, text: str, models: list[str], steps: list[str]
) -> None:
    """A planner guides these repairs if one may. Otherwise a builder repairs what was merged."""
    found = ask(tmp_path, project, text, models=models)
    spec = found["spec"]
    assert way_back(spec, "tests") == ["tests", *steps, "tests"]
    nodes = {n["id"]: n for n in spec["nodes"]}
    build, repair = nodes["build"], nodes["repair"]
    assert build["split"] and build["takes"] == 2 and "merge" in nodes
    assert repair["model"] == build.get("models", [build["model"]])[0]
    tools = {name.partition(":")[0] for name in models}
    own = repair["model"].partition(":")[0]
    assert {own, repair.get("other_tool", own).partition(":")[0]} == tools
    if len(tools) == 2:
        # Both can have written part of it by the morning, so both can be asked to review it.
        review = nodes["review"]
        assert {review[key].partition(":")[0] for key in ("model", "other_tool")} == tools
    assert not any("second look" in said for said in found["prerequisites"])


@pytest.mark.parametrize(
    "text",
    [
        BETWEEN,
        "Implement X. Have Claude Code and Codex split the work with at most 10 calls.",
        "Implement X. Ask Claude and Codex to divide this task overnight.",
        "Have Claude and Codex split the work and fix the parser overnight.",
        f"{SPLIT}. Both tools must edit files.",
        "Have Claude:sonnet and Codex:gpt-6.3-astra split the work and get the app running.",
    ],
)
def test_named_writers_survive_constraints(tmp_path: Path, project: Path, text: str) -> None:
    found = ask(tmp_path, project, text)
    build = next(n for n in found["spec"]["nodes"] if n["id"] == "build")
    assert [m.partition(":")[0] for m in build["models"]] == ["claude", "codex"]
    if "10 calls" in text:
        assert found["spec"]["limits"]["calls"] == 10
    for result in (
        ask(tmp_path, project, text, models=ONE_TOOL),
        ask(tmp_path, project, text + " Require independent review."),
    ):
        assert result["intent"] == "clarify" and not result["mutate_draft"]


@pytest.mark.parametrize("reviewer", ["Codex", "Claude"])
def test_joint_outcome_reserves_the_named_reviewer_and_resizes_the_plan(
    tmp_path: Path, project: Path, reviewer: str
) -> None:
    text = f"{SPLIT}, with independent review from {reviewer}. At most 12 calls."
    first = ask(tmp_path, project, text)["spec"]
    later = reply(tmp_path, project, "Use 3 builders", first, MODELS)
    for spec, count in ((first, 2), (later, 3)):
        assert spec["task"] == text and spec["limits"]["calls"] == 12
        nodes = {n["id"]: n for n in spec["nodes"]}
        assert nodes["build"]["takes"] == count
        assert nodes["review"]["independent"]
        assert nodes["review"]["model"].partition(":")[0] == reviewer.lower()
        assert all(m.partition(":")[0] != reviewer.lower() for m in nodes["build"]["models"])
        assert way_back(spec, "tests") == ["tests", "recover", "repair", "tests"]


def test_joint_outcome_discloses_an_unavailable_provider(tmp_path: Path, project: Path) -> None:
    found = ask(tmp_path, project, SPLIT, models=ONE_TOOL)
    assert "Claude" in found["rechecked"] and "only Codex" in found["rechecked"]
    assert ask(tmp_path, project, BETWEEN, models=ONE_TOOL)["intent"] == "clarify"


@pytest.mark.parametrize(
    ("models", "words"),
    [
        (NO_PLANNER, "Use 3 builders"),
        (MODELS, "Use 3 builders with at most 10 calls."),
        (MODELS, "Allow $1 and use three builders."),
        (MODELS, "Use no builders."),
    ],
)
def test_unsupported_resize_cannot_become_task_text_or_a_partial_edit(
    tmp_path: Path, project: Path, models: list[str], words: str
) -> None:
    spec = ask(tmp_path, project, SPLIT, models=models)["spec"]
    draft = {"text": SPLIT, "flow": {"mode": "engineering", "spec": spec}}
    found = ask(tmp_path, project, words, draft, models)
    assert found["intent"] == "clarify" and not found["mutate_draft"]
    assert spec["task"] == SPLIT and workflow.validate(spec).nodes["build"].takes == 2


@pytest.mark.parametrize("models", [MODELS, NO_PLANNER])
@pytest.mark.parametrize("text", [f"{SPLIT}.", TEAM])
def test_shared_out_work_keeps_to_the_repairs_that_he_names(
    tmp_path: Path, project: Path, text: str, models: list[str]
) -> None:
    spec = ask(tmp_path, project, f"{text} At most 2 repairs.", models=models)["spec"]
    workflow.validate(spec)
    assert spec["overnight"] and way_most(spec) == {2} and spec["limits"]["cycles"] == 2
    none = ask(tmp_path, project, f"{text} No repairs.", models=models)["spec"]
    assert none["overnight"] and not any(e["when"] == "fail" for e in none["edges"])
    assert not {"recover", "repair"} & {n["id"] for n in none["nodes"]}


def reply(
    tmp_path: Path, repo: Path, words: str, spec: dict[str, Any], models: list[str]
) -> dict[str, Any]:
    """The plan after one more message."""
    draft = {"text": spec["task"], "flow": {"mode": "engineering", "spec": spec}}
    found = ask(tmp_path, repo, words, draft, models)
    assert found["intent"] in ("modify", "engineering"), found
    later: dict[str, Any] = found["spec"]
    workflow.validate(later)
    return later


@pytest.mark.parametrize("models", [MODELS, NO_PLANNER])
@pytest.mark.parametrize("text", [SPLIT, BETWEEN, TEAM])
def test_an_open_split_plan_becomes_overnight_and_back(
    tmp_path: Path, project: Path, text: str, models: list[str]
) -> None:
    first = ask(tmp_path, project, text.replace(" overnight", ""), models=models)["spec"]
    guided = any(n.get("recovery") for n in first["nodes"])
    assert "overnight" not in first and guided == (text == TEAM and models == MODELS)
    night = reply(tmp_path, project, "do it overnight", first, models)
    assert way_back(night, "tests")[-2:] == way_back(night, "review")[-2:] == ["repair", "tests"]
    back = reply(tmp_path, project, "not overnight", night, models)
    assert "overnight" not in back and back["nodes"] == first["nodes"]
    assert [{**e, "max": 0} for e in back["edges"]] == [{**e, "max": 0} for e in first["edges"]]
    # By day only a planner has merged work repaired, and then the repairs have a number.
    proposed = ask(tmp_path, project, text, models=models)["spec"]
    by_day = reply(tmp_path, project, "not overnight", proposed, models)
    assert "overnight" not in by_day
    again = any(n.get("recovery") for n in proposed["nodes"])
    assert way_most(by_day) == ({3} if again else set())
    assert ("repair" in {n["id"] for n in by_day["nodes"]}) == again


@pytest.mark.parametrize(
    ("words", "steps"),
    [
        ("Use Claude to build", ["recover", "repair"]),
        ("Use 3 builders", ["recover", "repair"]),
        ("run up to 10 hours", ["recover", "repair"]),
        # These leave no independent review or no room for a planner. The builder repairs alone.
        ("No review", ["repair"]),
        ("Remove the review", ["repair"]),
        ("Use Codex to review", ["repair"]),
        ("Use only Codex", ["repair"]),
        ("Add a summary", ["repair"]),
    ],
)
def test_a_later_message_keeps_the_repairs_of_shared_out_work(
    tmp_path: Path, project: Path, words: str, steps: list[str]
) -> None:
    for models, expected in ((MODELS, steps), (NO_PLANNER, ["repair"])):
        first = ask(tmp_path, project, SPLIT, models=models)["spec"]
        if words == "Use 3 builders" and models == NO_PLANNER:
            continue  # as by day, this is only heard once a planner names the files
        later = reply(tmp_path, project, words, first, models)
        assert way_back(later, "tests") == ["tests", *expected, "tests"]
        if any(n["kind"] == "review" for n in later["nodes"]):
            assert way_back(later, "review") == ["review", *expected, "tests"]


@pytest.mark.parametrize("wish", ["an independent review", "a different provider to review"])
def test_an_independent_review_that_he_asked_for_stays(
    tmp_path: Path, project: Path, wish: str
) -> None:
    first = ask(tmp_path, project, f"{SPLIT}, with {wish}.")["spec"]
    draft = {"text": first["task"], "flow": {"mode": "engineering", "spec": first}}
    found = ask(tmp_path, project, "Use only Codex", draft)
    assert found["intent"] == "clarify" and "Independent review" in found["question"]
    later = reply(tmp_path, project, "Add a summary", first, MODELS)
    assert way_back(later, "tests") == ["tests", "repair", "tests"]
    assert next(n for n in later["nodes"] if n["id"] == "review")["independent"] is True


@pytest.mark.parametrize("models", [MODELS, NO_PLANNER])
@pytest.mark.parametrize("text", [SPLIT, BETWEEN, TEAM])
def test_a_later_message_can_name_the_repairs_or_a_review(
    tmp_path: Path, project: Path, text: str, models: list[str]
) -> None:
    first = ask(tmp_path, project, text, models=models)["spec"]
    for words in ("at most 4 repairs", "at most 4 rounds"):
        later = reply(tmp_path, project, words, first, models)
        assert way_most(later) == {4} and later["limits"]["cycles"] == 4
    none = reply(tmp_path, project, "No repairs", first, models)
    assert not any(e["when"] == "fail" for e in none["edges"])
    assert way_most(reply(tmp_path, project, "at most 4 repairs", none, models)) == {4}
    if text != TEAM:
        unread = ask(tmp_path, project, f"{text.rstrip('.')}. No review.", models=models)["spec"]
        read = reply(tmp_path, project, "Add a review", unread, models)
        assert way_back(read, "review") == ["review", "repair", "tests"]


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


def test_a_later_message_moves_the_end_of_the_night(tmp_path: Path, project: Path) -> None:
    spec = ask(tmp_path, project, "Get this project working overnight.")["spec"]
    for words in ("stop at 5am", "until 6am", "It must be ready by 6am", "stop at 06:00"):
        limits = reply(tmp_path, project, words, spec, MODELS)["limits"]
        expected = project_intent.minutes_until(words)
        assert expected is not None and abs(limits["minutes"] - expected) <= 1, words
        assert limits["calls"] == limits["cycles"] == intent._night_calls(limits["minutes"], 1)
    longer = reply(tmp_path, project, "10 hours", spec, MODELS)["limits"]
    assert (longer["minutes"], longer["calls"], longer["cycles"]) == (600, 300, 300)
    # A number of calls that he named stays, and so does the end if the time is about his app.
    for calls in (40, 240):  # 240 is also what he gets without naming one
        capped = f"Get this project working overnight, at most {calls} calls."
        spec_with = ask(tmp_path, project, capped)["spec"]
        for words in ("stop at 5am", "10 hours"):
            limits = reply(tmp_path, project, words, spec_with, MODELS)["limits"]
            assert limits["calls"] == calls, words
    draft = {"text": spec["task"], "flow": {"mode": "engineering", "spec": spec}}
    for words in ("also mute the alerts until 10pm", "New orders stop at 5pm"):
        assert ask(tmp_path, project, words, draft)["intent"] == "task", words


@pytest.mark.parametrize("models", [MODELS, ONE_TOOL], ids=["planner", "direct"])
def test_a_limit_from_a_message_of_its_own_holds_when_the_night_is_added_or_dropped(
    tmp_path: Path, project: Path, models: list[str]
) -> None:
    def after(*messages: str) -> dict[str, Any]:
        spec = ask(tmp_path, project, "Get this project working.", models=models)["spec"]
        for words in messages:
            spec = reply(tmp_path, project, words, spec, models)
        return spec

    assert after("use 20 calls", "do it overnight")["limits"]["calls"] == 20
    assert after("3 hours", "do it overnight")["limits"]["minutes"] == 180
    assert way_most(after("at most 4 repairs", "do it overnight")) == {4}
    back = after("do it overnight", "at most 20 calls", "not overnight")
    assert "overnight" not in back and back["limits"]["calls"] == 20
    # What he sets in the form afterwards is newer than the message.
    spec = after("use 20 calls")
    spec["limits"]["calls"] = 60
    assert reply(tmp_path, project, "do it overnight", spec, models)["limits"]["calls"] == 240


def test_by_day_more_repairs_get_the_calls_that_they_need(tmp_path: Path, project: Path) -> None:
    for text, words, calls, repairs in (
        ("Get this project working.", "up to 6 repairs", 16, 6),
        ("Fix the parser", "up to 3 repairs", 10, 3),
        ("Get this project working.", "up to 6 repairs and 12 calls", 12, 4),
        ("Get this project working. At most 12 calls.", "up to 6 repairs", 12, 4),
        ("Get this project working. At most 10 calls.", "up to 6 repairs", 10, 3),
        ("Fix the parser", "at most 2 at a time, up to 6 repairs", 16, 6),
    ):
        spec = reply(tmp_path, project, words, ask(tmp_path, project, text)["spec"], MODELS)
        limits = spec["limits"]
        assert (limits["calls"], limits["cycles"]) == (calls, repairs), (text, words)
        assert way_most(spec) == {repairs}
    spec = ask(tmp_path, project, "Fix the parser")["spec"]
    for words in ("at most 2 at a time", "up to 6 repairs"):
        spec = reply(tmp_path, project, words, spec, MODELS)
    assert (spec["limits"]["calls"], spec["limits"]["cycles"]) == (16, 6)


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


def test_the_loop_cycles_follow_the_calls_until_he_sets_fewer(
    tmp_path: Path, project: Path
) -> None:
    spec = ask(tmp_path, project, "Get this project working overnight.")["spec"]

    def cycles(limits: dict[str, Any], *given: str) -> int:
        changed = flow._with_limits({**spec, "limits": limits}, list(given))
        return workflow.validate(changed).limits.cycles

    assert cycles({"minutes": 480, "calls": 240}) == 240, "a plan that sets none"
    assert cycles(spec["limits"], "calls=400") == 400, "Resume with more calls"
    mine = {**spec["limits"], "cycles": 20}
    assert cycles(mine) == cycles(mine, "calls=400") == 20
    assert cycles(spec["limits"], "calls=400", "cycles=7") == 7
    assert workflow._limits({"calls": 240})[0].cycles == 30, "by day the usual number stays"
    words = "\n".join(workflow.describe(workflow.validate({**spec, "limits": mine})))
    assert "as long as repairs make progress, at most 20 in all" in words


def test_a_message_with_more_calls_does_not_cap_the_repairs(tmp_path: Path, project: Path) -> None:
    spec = ask(tmp_path, project, "Get this project working overnight.")["spec"]
    for words, calls in (("use 400 calls", 400), ("at most 100 calls", 100)):
        limits = reply(tmp_path, project, words, spec, MODELS)["limits"]
        assert (limits["calls"], limits["cycles"]) == (calls, calls)
    # A smaller number of loop cycles is his own, whatever he says about the calls.
    mine = reply(tmp_path, project, "at most 20 cycles", spec, MODELS)
    assert mine["limits"]["cycles"] == 20 and way_most(mine) == {None}
    assert reply(tmp_path, project, "use 400 calls", mine, MODELS)["limits"]["cycles"] == 20
    both = reply(tmp_path, project, "use 400 calls and at most 30 cycles", spec, MODELS)
    assert (both["limits"]["calls"], both["limits"]["cycles"]) == (400, 30)


@pytest.mark.parametrize("models", [MODELS, ONE_TOOL], ids=["planner", "direct"])
@pytest.mark.parametrize("words", ["with at most 5 repairs", "in at most 5 rounds"])
def test_a_number_of_repairs_holds_when_the_night_is_added_or_dropped(
    tmp_path: Path, project: Path, words: str, models: list[str]
) -> None:
    first = ask(tmp_path, project, f"Get this project working {words}.", models=models)["spec"]
    text = f"Get this project working overnight {words}."
    proposed = ask(tmp_path, project, text, models=models)["spec"]
    later = reply(tmp_path, project, "do it overnight", first, models)
    assert later["edges"] == proposed["edges"] and later["limits"] == proposed["limits"]
    assert way_most(later) == {5} and later["limits"]["cycles"] == 5
    for night in (later, proposed):
        day = reply(tmp_path, project, "not overnight", night, models)
        assert "overnight" not in day and way_most(day) == {5} and day["limits"]["cycles"] == 5
    # A later message sets the same number, by day and at night.
    for plan in (first, later):
        changed = reply(tmp_path, project, "at most 4 repairs and 30 calls", plan, models)
        assert way_most(changed) == {4} and changed["limits"]["cycles"] == 4
        assert changed["limits"]["calls"] == 30


@pytest.mark.parametrize("models", [MODELS, ONE_TOOL], ids=["planner", "direct"])
def test_loop_cycles_that_he_names_cap_the_whole_night(
    tmp_path: Path, project: Path, models: list[str]
) -> None:
    """One way back has no number then. It could not have more than 50."""
    for count in (5, 100):
        text = f"Get this project working overnight with at most {count} cycles."
        spec = ask(tmp_path, project, text, models=models)["spec"]
        assert spec["limits"]["cycles"] == count and way_most(spec) == {None}
        workflow.validate(spec)
        first = ask(tmp_path, project, text.replace(" overnight", ""), models=models)["spec"]
        later = reply(tmp_path, project, "do it overnight", first, models)
        assert later["limits"]["cycles"] == count and way_most(later) == {None}


@pytest.mark.parametrize("models", [MODELS, NO_PLANNER])
def test_repairs_that_he_refused_stay_out_of_the_night(
    tmp_path: Path, project: Path, models: list[str]
) -> None:
    text = SPLIT.replace(" overnight", "") + ". No repairs."
    first = ask(tmp_path, project, text, models=models)["spec"]
    night = reply(tmp_path, project, "do it overnight", first, models)
    assert night["overnight"] and not any(e["when"] == "fail" for e in night["edges"])


@pytest.mark.parametrize("merged", [False, True])
def test_overnight_every_failure_that_comes_back_counts_as_a_loop(
    project: Path, merged: bool
) -> None:
    """Without a number too, and also if a later step repairs what was merged."""
    steps: list[dict[str, Any]] = [
        {"id": "build", "kind": "build", "model": "codex:gpt-5"},
        {"id": "tests", "kind": "check", "command": "python3 -m unittest"},
        {"id": "review", "kind": "review", "model": "claude:sonnet"},
        {"id": "deliver", "kind": "deliver"},
    ]
    names, to = ["build", "tests", "review", "deliver"], "build"
    if merged:
        steps[0]["takes"] = 2
        steps.append({"id": "merge", "kind": "merge"})
        steps.append({"id": "repair", "kind": "build", "model": "codex:gpt-5"})
        names, to = ["build", "merge", "tests", "review", "deliver"], "repair"
    ways = [
        {"from": a, "to": b, **({"when": "pass"} if a in ("tests", "review") else {})}
        for a, b in zip(names, names[1:], strict=False)
    ]
    if merged:
        ways.append({"from": "repair", "to": "tests"})

    def loops(overnight: bool, **more: Any) -> set[str]:
        back = [{"from": gate, "to": to, "when": "fail", **more} for gate in ("tests", "review")]
        spec = {"task": "Fix it", "repo": str(project), "nodes": steps, "edges": ways + back}
        checked = workflow.validate({**spec, "overnight": overnight})
        return {key for key in checked.loops if key.endswith(":fail")}

    both = {f"tests>{to}:fail", f"review>{to}:fail"}
    assert loops(True) == loops(True, max=2) == loops(False, max=2) == both
    # By day the edge that closes the loop counts, and that is the way back to the tests.
    assert loops(False) == (set() if merged else both)


def test_the_built_in_overnight_workflow_sets_no_number_of_repairs(project: Path) -> None:
    entry = next(one for one in workflows.built_in() if one["spec"].get("overnight"))
    spec = workflows.fill(entry["spec"], workflows.roles(MODELS), ["tests=python3 -m unittest"])
    limits = workflows.check(spec, "Get this working", str(project))["spec"]["limits"]
    assert limits["cycles"] == limits["calls"] == 240
    # A plan of checks has no calls. It still has to be a valid plan.
    check = {"id": "tests", "kind": "check", "command": "python3 -m unittest"}
    only = {"task": "Run them", "repo": str(project), "overnight": True, "nodes": [check]}
    assert workflow.validate(workflow.validate(only).spec).limits.calls == 0


@pytest.mark.parametrize(
    ("text", "named"),
    [
        ("Get this project working.", False),
        ("Get this project working with at most 20 calls.", False),
        ("Get this project working with at most 5 repairs.", True),
        ("Fix the login page in at most three rounds.", True),
        ("Get it working. Allow 5 repairs.\n\nMake that 8 repairs.", True),
    ],
)
def test_the_page_learns_if_he_named_the_number_of_repairs(
    tmp_path: Path, project: Path, text: str, named: bool
) -> None:
    spec = ask(tmp_path, project, "Get this project working.")["spec"]
    checked = workflows.check(spec, text, str(project))
    assert checked.get("repairs_named", False) is named


@pytest.mark.parametrize(
    "words",
    [
        "Change the plan to three builders.",
        "Make it 3 builders.",
        "Three builders please.",
        "Use three builders instead.",
    ],
)
def test_resize_changes_the_graph_and_keeps_the_task(
    tmp_path: Path, project: Path, words: str
) -> None:
    text = f"{SPLIT}. Limit to 12 calls."
    first = ask(tmp_path, project, text)["spec"]
    later = reply(tmp_path, project, words, first, MODELS)
    assert later["task"] == text and later["limits"]["calls"] == 12
    nodes = workflow.validate(later).nodes
    assert nodes["build"].takes == 3 and nodes["review"].independent
    assert way_back(later, "tests") == ["tests", "recover", "repair", "tests"]


@pytest.mark.parametrize(
    "words",
    [
        "Both Claude and Codex must edit files.",
        "Have Claude and Codex both edit files.",
        "Use Claude Code and Codex as builders.",
    ],
)
def test_explicit_pair_cannot_become_solo_or_displace_a_reviewer(
    tmp_path: Path, project: Path, words: str
) -> None:
    text = f"Fix the parser overnight. {words}"
    for request in (text, f"{SPLIT}. {words}"):
        spec = ask(tmp_path, project, request)["spec"]
        build = next(n for n in spec["nodes"] if n["id"] == "build")
        assert build["split"] and [m.split(":")[0] for m in build["models"]] == ["claude", "codex"]
        assert ask(tmp_path, project, request, models=ONE_TOOL)["intent"] == "clarify"
    first = ask(tmp_path, project, SPLIT)["spec"]
    draft = {"text": SPLIT, "flow": {"mode": "engineering", "spec": first}}
    refused = ask(tmp_path, project, words, draft)
    assert refused["intent"] == "clarify" and not refused["mutate_draft"]
