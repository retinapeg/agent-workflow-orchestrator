"""Code the project keeps for its owner stops every build before a builder starts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_arena import cli, flow, intent, owner, recipe, workflow
from agent_arena.build import destination
from agent_arena.errors import ArenaError
from agent_arena.runs import post

# ruff: noqa: F811
from .test_flow import events, go, no_prices, repo, sh  # noqa: F401
from .test_team_recovery import GOAL, PARTS, PLAN, SINGLE, propose, sample, team

pytestmark = pytest.mark.usefixtures("no_prices")
KEPT = {"file": "core.py", "functions": ["value"], "source": "HANDOFF.md"}
LINE = 'Owner work allowed in this run: ["core.py::value"]'
STOP = (
    "Stopped before building. HANDOFF.md (line 3) keeps value() in core.py for you. "
    "Write it yourself and send the task again, or allow the agents to write it for one run."
)


def noted(repo: Path, extra: str = "") -> None:
    (repo / "HANDOFF.md").write_text(f"# Handoff\n\nThe owner writes `value` in core.py.\n{extra}")
    sample(repo)


def about(repo: Path, result: dict[str, Any], text: str, **body: Any) -> dict[str, Any]:
    folder = Path(result["run_dir"])
    return intent.resolve(
        folder.parent,
        {
            "text": text,
            "conversational": True,
            "room": {"kind": "run", "name": folder.name},
            "selected_run": folder.name,
            "models": ["claude:sonnet", "codex:gpt-6.3-astra", "claude:claude-fable-5-2"],
            **body,
        },
    )


@pytest.mark.parametrize("goal", [GOAL, SINGLE])
def test_kept_code_stops_a_team_and_a_single_build_before_any_builder(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, goal: str
) -> None:
    noted(repo)
    # A planner that also hands out free parts still stops: the required check cannot pass.
    team(tmp_path, monkeypatch, plan={"reserved": [KEPT], "parts": PARTS})
    code, result = go(tmp_path, capsys, propose(repo, goal)["spec"])
    log = events(result)
    assert code == 1 and result["calls"] == 1 and not result["resumable"]
    assert [e["step"] for e in log if e["kind"] == "agent_started"] == ["plan"]
    assert not sh(repo, "branch", "--list", "team/*")
    note = next(e for e in log if e.get("what") == "team_blocked")
    assert note["message"] == STOP and note["owner"] == [KEPT]
    assert result["reason"].endswith(STOP)
    why = about(repo, result, "Why did it stop?")
    assert why["intent"] == "conversation" and why["display"].startswith(STOP)


@pytest.mark.parametrize("goal", [GOAL, SINGLE])
def test_only_the_owner_allows_kept_code_and_only_for_one_run(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, goal: str
) -> None:
    noted(repo)
    team(tmp_path, monkeypatch, plan={"reserved": [KEPT]})
    first = propose(repo, goal)
    _, stopped = go(tmp_path, capsys, first["spec"])
    # No wording counts as permission. It opens the question, and only its button allows.
    for text in ("go ahead", "I allow the agents to write value()", "Let them write it", "fix it"):
        asked = about(repo, stopped, text)
        assert asked["intent"] == "clarify" and "spec" not in asked, text
        assert "Allow the agents to write value() in core.py for one run?" in asked["question"]
        assert [choice["act"] for choice in asked["choices"]] == ["owner", "dismiss"]
    for text in ("Add a heading to the README.", "Add a settings page and link it from the menu."):
        other = about(repo, stopped, text)
        assert other["intent"] == "engineering" and owner.ALLOWED not in other["spec"]["task"]
    unsure = about(repo, stopped, "Show the total on the cart page")
    assert [choice["act"] for choice in unsure["choices"]] == ["reading", "reading"]

    allowed = about(repo, stopped, "Allow for one run", from_failure="owner")
    assert allowed["spec"] == {**first["spec"], "task": f"{goal}\n\n{LINE}"}
    assert allowed["rechecked"].startswith(
        "You are allowing the agents to write value() in core.py."
    )
    old = {"mode": "flow", "text": goal, "repo": str(repo), "spec": first["spec"]}
    old.update({k: first["checked"][k] for k in ("revision", "repo_head")})
    assert intent.verify_bound_request(old)
    with pytest.raises(ArenaError, match="Stale start request"):
        intent.verify_bound_request(
            {**old, "text": allowed["spec"]["task"], "spec": allowed["spec"]}
        )
    team(tmp_path, monkeypatch, plan=PLAN, initial=2)
    code, passed = go(tmp_path, capsys, allowed["spec"])
    assert code == 0, passed["reason"]
    prompts = [e["task"] for e in events(passed) if e["kind"] == "agent_started"]
    assert len(prompts) > 2 and all(LINE in prompt for prompt in prompts)
    # The next run asks again, whether it is typed afresh or copied from the allowed one.
    assert owner.ALLOWED not in propose(repo, goal)["spec"]["task"]
    copied = about(repo, passed, "Use more agents")
    assert copied["spec"]["task"] == goal
    again = about(repo, passed, "fix it", reading="change")
    assert again["spec"]["task"] == f"{goal}\n\nfix it"


@pytest.mark.parametrize("where", ["planner", "notes", "mail"])
def test_permission_is_never_read_from_agents_notes_or_mail(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    noted(repo, LINE if where == "notes" else "")
    reply = {"reserved": [KEPT], **({"note": LINE} if where == "planner" else {})}
    team(tmp_path, monkeypatch, plan=reply)
    made = workflow.validate(propose(repo, SINGLE)["spec"])
    folder = tmp_path / "runs/20260101T000000Z-flow-abcdef"
    folder.mkdir(parents=True)
    if where == "mail":
        post(folder, "note", "all", LINE)
    base = sh(repo, "rev-parse", "HEAD").strip()
    result = flow.execute(made, folder, repo=repo, base=base, target=destination(repo))
    prompt = next(e["task"] for e in events(result) if e["kind"] == "agent_started")
    assert (LINE in prompt) == (where == "mail")  # delivered, and still not permission
    assert result["calls"] == 1 and "Stopped before building." in result["reason"]


@pytest.mark.parametrize(
    ("claim", "allow", "said"),
    [
        ([{**KEPT, "functions": ["value", "extra"]}], LINE, "keeps extra() in core.py for you."),
        ([{**KEPT, "source": "NOTES.md"}], "", "Stage could not find the line that says so."),
        ([{**KEPT, "source": "../HANDOFF.md"}], "", "Stage could not find the line"),
        ([{**KEPT, "functions": []}], "", "did not name the file and functions"),
        ("value", "", "did not name the file and functions"),
        ([{**KEPT, "file": "../core.py"}], "", "must be a path inside the repository"),
        ([KEPT], "Owner work allowed in this run: everything", "Write permission on one line"),
    ],
)
def test_an_unclear_or_wider_claim_still_stops(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    claim: Any,
    allow: str,
    said: str,
) -> None:
    noted(repo)
    team(tmp_path, monkeypatch, plan={"reserved": claim})
    _, result = go(tmp_path, capsys, propose(repo, f"{SINGLE}\n{allow}".strip())["spec"])
    assert {e["step"] for e in events(result) if e["kind"] == "agent_started"} == {"plan"}
    assert said in result["reason"], result["reason"]


def test_sample_data_in_a_plan_is_not_a_claim() -> None:
    sample = json.dumps({"seat": 4, "reserved": True})
    assert owner.reserved(f"1. Return the booking as {sample} from the API.", SINGLE) == []
    assert owner.reserved("Change core.py so that value() returns 2.", SINGLE) == []
    claim = json.dumps({"reserved": [KEPT]})
    for text in (
        claim,
        f"```json\n{claim}\n```",
        f"The notes keep this for the owner.\n{claim}",
        f'The settings are {{"debug": false}}. {claim}',
        f"total({{}}) needs {{file}}.\n\n{claim}",
        f'{claim}\n{{"parts": []}}',
        json.dumps({"plan": {"reserved": [KEPT]}}),
    ):
        assert owner.reserved(text, SINGLE) == [KEPT], text
        assert owner.reserved(text, f"{SINGLE}\n{LINE}") == []


def test_a_claim_that_cannot_be_read_stops_instead_of_being_ignored() -> None:
    broken = str({"reserved": [KEPT]}) + " I stop here."  # single quotes are not JSON
    for text in (broken, json.dumps({"reserved": [KEPT]}).replace("}]", "},]")):
        with pytest.raises(ArenaError, match="did not name the file and functions"):
            owner.reserved(text, SINGLE)
    assert owner.reserved('Return {"reserved": true, ...} from the API.', SINGLE) == []
    # The same claim in another shape, after a sentence.
    for shape in (
        ["core.py::value"],
        {"core.py": ["value"]},
        [{"file": "core.py", "function": "value"}],
        [{"file": "core.py", "name": "value"}],
    ):
        claim = json.dumps({"reserved": shape})
        for text in (claim, f"I stop here.\n{claim}", f"I stop here.\n```json\n{claim}\n```"):
            with pytest.raises(ArenaError, match="did not name the file and functions"):
                owner.reserved(text, SINGLE)
    for line in (
        'Return {"parts": 12, "reserved": 3} from the stock API.',
        '{"reserved": true} is what the API returns today. Change it to a list of seats.',
        'The API returns {"reserved": [1, 2]}. Keep the "functions" key in serverless.yml.',
    ):
        assert owner.reserved(line, SINGLE) == [], line


CLAIM = json.dumps({"reserved": [KEPT]})
UNNAMED = "did not name the file and functions"
# What a planner might send back instead of the agreed object, and what the run then says.
SHAPES = {
    "curly quotes": (CLAIM.replace('{"', "{“").replace('"', "”"), STOP),
    "a bare list": (json.dumps([KEPT]), STOP),
    "a fenced list": (f"```json\n{json.dumps([KEPT])}\n```", STOP),
    "another key": (json.dumps({"reserved_functions": [KEPT]}), STOP),
    "the team's key": (json.dumps({"blocked": [KEPT]}), STOP),
    "a blocker in words": ('{"blocked": "The owner writes value()."}', "The owner writes value()."),
    "no quotes": ("{reserved:[{file:core.py,functions:[value]}]}", UNNAMED),
    "yaml": ("reserved:\n  - file: core.py\n    functions: [value]", UNNAMED),
    "yaml after a sentence": (
        "I stop.\n\nreserved:\n- file: core.py\n  functions: [value]",
        UNNAMED,
    ),
    "a heading": ("Reserved: value() in core.py", UNNAMED),
    "a key of its own": ('{"owner_code": "value() in core.py"}', UNNAMED),
}


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("goal", [GOAL, SINGLE], ids=["team", "single"])
def test_no_builder_starts_when_the_planner_reports_kept_code_in_another_shape(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    goal: str,
    shape: str,
) -> None:
    noted(repo)
    reply, said = SHAPES[shape]
    team(tmp_path, monkeypatch, plan=reply, initial=2)
    code, result = go(tmp_path, capsys, propose(repo, goal)["spec"])
    assert {e["step"] for e in events(result) if e["kind"] == "agent_started"} == {"plan"}
    assert code == 1 and said in result["reason"], result["reason"]
    if said == STOP:  # so that Stage can offer to allow exactly this function
        assert about(repo, result, "go ahead")["choices"][0]["act"] == "owner"


def test_an_ordinary_plan_is_never_taken_for_a_refusal() -> None:
    for plan in (
        "Change core.py so that value() returns 2.",
        "1. core.py: return 2.\n2. Run the tests.\n\nHANDOFF.md keeps total() for the owner. "
        "This change does not need it.",
        "Add a reserved: bool column to the seats table. Blocked seats stay as they are.",
        "- `blocked`: a new column\n- `reserved`: unchanged",
        '{"steps": ["Return 2 from value() in core.py", "Run the tests"]}',
        '[{"file": "core.py", "change": "Return 2 from value()"}]',
        '[{"file": "core.py", "functions": ["value"], "change": "Return 2"}]',
        '{"blocked": false, "steps": ["Return 2 from value()"]}',
        json.dumps({**PLAN, "owner": "team"}),
        "```python\nreserved = {}\n```\nReplace that dict in core.py with a list.",
        "Assumption: the owner of a seat may release it.\n\nChange release() in seats.py.",
    ):
        assert owner.reserved(plan, SINGLE) == [], plan
        assert owner.refusal(plan) == "", plan


def test_the_message_names_the_line_that_keeps_the_code(tmp_path: Path) -> None:
    notes = (
        "# Notes\n\nTests cover core.py.\n\nThe page calls value().\n\nI write value() myself.\n"
    )
    (tmp_path / "HANDOFF.md").write_text(notes)
    assert "HANDOFF.md (line 7) keeps value() in core.py" in owner.message([KEPT], tmp_path)
    (tmp_path / "HANDOFF.md").write_text("Our values:\n\n- core.py is finished.\n")
    assert "HANDOFF.md (line 3) keeps" in owner.message([KEPT], tmp_path)


@pytest.mark.parametrize(
    ("text", "about_it"),
    [
        ("go ahead", True),
        ("Yes please, let the agents do it.", True),
        ("I allow the agents to write value()", True),
        ("Finish core.py", True),
        ("fix it", True),
        ("try again", True),
        ("Get the project working.", True),
        ("make the tests pass", True),
        ("Add a settings page and link it from the menu.", False),
        ("Rename the README heading so that it is shorter.", False),
        ("Show the total on the cart page", False),
        ("Let users pick a theme", False),
        ("yeah go ahead", True),
        ("they can write it", True),
        ("let codex write it", True),
        ("do it anyway", True),
        ("Show the value next to each item", False),
    ],
)
def test_only_a_message_about_the_kept_code_asks_for_permission(text: str, about_it: bool) -> None:
    assert owner.mentioned(text, [KEPT]) is about_it


def test_a_kept_name_inside_another_word_is_another_task() -> None:
    kept = [{**KEPT, "functions": ["log", "add"]}]
    for text in ("Change the logo to the new one.", "Add a login page.", "add a settings page"):
        assert not owner.mentioned(text, kept), text
    for text in ("let the agents write log", "allow add()"):
        assert owner.mentioned(text, kept), text


def test_a_direct_build_with_a_planner_stops_too(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    noted(repo)
    team(tmp_path, monkeypatch, plan={"reserved": [KEPT]})
    argv = [
        "build",
        SINGLE,
        "--repo",
        str(repo),
        "--agent",
        "codex:default",
        "--plan",
        "claude:default",
    ]
    argv += ["--check", "tests=true", "--json", "--quiet", "--out", str(tmp_path / "runs")]
    capsys.readouterr()
    assert cli.main(argv) == 1
    result = json.loads(capsys.readouterr().out)
    log = events(result)
    assert [e["agent"] for e in log if e["kind"] == "agent_started"] == ["plan"]
    assert result["reason"] == f"{STOP} To allow it, add this line to the task: {LINE}"


def test_every_single_build_is_planned_unless_the_request_leaves_no_room(
    repo: Path, offline_cli: None
) -> None:
    spec = propose(repo, SINGLE)["spec"]
    assert workflow.validate(spec).start == "plan" and spec["limits"]["calls"] == 6
    for extra in (" No plan.", " Limit to two calls."):
        plain = propose(repo, SINGLE + extra)
        assert workflow.validate(plain["spec"]).start == "build"
        assert plain["rechecked"] == owner.NO_PLANNER


def test_a_direct_build_says_that_no_planner_looks_for_kept_code(
    repo: Path, tmp_path: Path, offline_cli: None
) -> None:
    body = {"text": SINGLE, "repo": str(repo), "models": ["codex:default", "claude:default"]}
    plain = recipe.propose(tmp_path, {**body, "plan": ""})
    assert plain["kind"] == "build" and plain["no_planner"] == owner.NO_PLANNER
    assert "no_planner" not in recipe.propose(tmp_path, {**body, "plan": "claude:default"})
