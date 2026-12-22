"""Overnight repairs go on for as long as they help. Offline stand-ins only.

Both stand-ins plan, build and review. A builder starts with the failure that its prompt names
first, finishes a few functions per turn and gives up on those that are out of its reach.
"""

# ruff: noqa: F811 (shared fixtures are injected by name)
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from agent_arena import delivery, flow, intent, night

from .test_flow import PY, events, go, no_prices, repo, resume, sh  # noqa: F401
from .test_starting_failures import ASTRA, FABLE, MAC, project

pytestmark = pytest.mark.usefixtures("no_prices")
TEXT = "Get this project working and tested overnight."
GUIDED = ["claude:sonnet", ASTRA, FABLE]
DIRECT = ["claude:sonnet", "codex:gpt-5"]
TOOL = r"""#!PYTHON
import json, os, re, sys, time
from pathlib import Path

args, me = sys.argv[1:], Path(sys.argv[0]).name
if "--help" in args:
    print("--model")
    sys.exit(0)
box, prompt = Path(sys.argv[0]).parent, sys.stdin.read()
rules = json.loads((box / "crew.json").read_text())[me]
work = Path(args[args.index("--cd") + 1]) if "--cd" in args else Path.cwd()
jobs = {
    "small": "Reply with the word ready",
    "recover": "read-only recovery planner",
    "review": "You are reviewing another engineer",
    "build": "You are working unattended in the Git checkout",
}
job = next((name for name, words in jobs.items() if words in prompt), "plan")
found = re.search(r"Work on this first: \S*test_(\w+)", prompt)
focus = found.group(1) if found else ""
log = box / "calls.jsonl"
with log.open("a") as out:
    out.write(json.dumps([me, job, focus]) + "\n")
turn = sum(json.loads(line)[:2] == [me, job] for line in log.read_text().splitlines())


def say(reply, error=""):
    if me == "claude":
        print(json.dumps({"type": "result", "result": error or reply, "is_error": bool(error)}))
    elif error:
        print(json.dumps({"type": "turn.failed", "error": {"message": error}}))
    else:
        item = {"type": "agent_message", "text": reply}
        print(json.dumps({"type": "item.completed", "item": item}))
        usage = {"input_tokens": 1, "output_tokens": 1}
        print(json.dumps({"type": "turn.completed", "usage": usage}))
    sys.exit(bool(error))


keys = [name for name in os.environ if name.endswith("API_KEY")]
half = work / "half.txt"
if keys or (half.exists() and "## Go on from here" in prompt):
    with (box / "seen.txt").open("a") as out:
        out.write(f"{me} {' '.join(keys) or 'went on'}\n")
if limit := rules["limit"].get(job, {}).get(str(turn)):
    seconds, words = limit
    if job == "build":
        half.write_text("half done\n")
    if seconds is not None:
        info = {"status": "rejected", "resetsAt": time.time() + seconds}
        print(json.dumps({"type": "rate_limit_event", "rate_limit_info": info}))
    say("", words)
if job == "small":
    say("ready")
half.unlink(missing_ok=True)
first, last = rules["down"].get(job, [0, -1])
if first <= turn <= last:
    say("", "the service is not available")
if job == "recover":
    if turn in rules["blocked"]:
        say(json.dumps({"action": "blocked", "reason": rules["reason"]}))
    reply = {"action": "repair", "reason": "work remains", "task": "Finish it"}
    say(json.dumps({**reply, "files": ["maths.py"]}))
if job == "review":
    wrong = rules["refuse"][turn - 1] if turn <= len(rules["refuse"]) else []
    say(json.dumps({"approved": not wrong, "scope_ok": True, "findings": wrong}))
if job == "plan":
    part = {"id": "maths", "task": "Finish the functions", "files": ["maths.py"]}
    say(json.dumps({"parts": [part], "fixes": {"tests": "maths.py"}}))
path = work / "maths.py"
text = path.read_text().replace("BROKEN = 1\n", "")
unfinished = "def f%s():\n    raise NotImplementedError"
todo = [n for n in re.findall(r"def f(\w+)\(\)", text) if unfinished % n in text]
can = [n for n in todo if n not in rules["cannot"]]
if focus in todo:
    can = [focus, *(n for n in can if n != focus)] if focus in can else []
for n in can[: rules["pace"]]:
    text = text.replace(unfinished % n, f"def f{n}():\n    return {n}")
path.write_text(text + f"# {me} {turn}\n" + "BROKEN = 1\n" * (turn in rules["breaks"]))
say("done")
"""


def crew(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **rules: dict[str, Any]) -> None:
    """``codex`` and ``claude`` name what each stand-in does differently from a good one."""
    box = tmp_path / "bin"
    box.mkdir(exist_ok=True)
    usual = {"pace": 1, "cannot": [], "breaks": [], "refuse": [], "down": {}, "blocked": []}
    usual.update(reason="the cause cannot be found", limit={})
    settings = {name: {**usual, **rules.get(name, {})} for name in ("codex", "claude")}
    (box / "crew.json").write_text(json.dumps(settings))
    for name in settings:
        tool = box / name
        tool.write_text(TOOL.replace("PYTHON", PY))
        tool.chmod(0o700)
    monkeypatch.setenv("PATH", f"{box}{os.pathsep}{os.environ['PATH']}")


def calls(tmp_path: Path, job: str = "build") -> list[str]:
    """Who was called for this job, and which test it was told to start with."""
    log = (tmp_path / "bin/calls.jsonl").read_text().splitlines()
    return [f"{who} {focus}".strip() for who, what, focus in map(json.loads, log) if what == job]


def plan(repo: Path, text: str = TEXT, models: list[str] = GUIDED) -> dict[str, Any]:
    draft = {"repo": str(repo), "checks": [f"tests={PY} -m pytest -q"]}
    body = {"text": text, "conversational": True, "draft": draft, "models": models}
    found = intent.resolve(repo.parent, body)
    assert found["intent"] == "engineering", found
    spec: dict[str, Any] = found["spec"]
    assert spec["overnight"] is True
    return spec


def notes(result: dict[str, Any]) -> list[str]:
    told = ("second_try", "put_back", "set_aside")
    return [e["what"] for e in events(result) if e["kind"] == "note" and e.get("what") in told]


# ------------------------------------------------------------------------------- the plan


@MAC
@pytest.mark.parametrize("models", [GUIDED, DIRECT])
def test_the_plan_names_the_other_tool_for_every_step_that_can_get_stuck(
    repo: Path, models: list[str]
) -> None:
    spec = plan(repo, models=models)
    for node in spec["nodes"]:
        if node["kind"] in ("plan", "build", "review"):
            assert {node["model"].split(":")[0], node["other_tool"].split(":")[0]} == {
                "claude",
                "codex",
            }, node
    assert not any("max" in e for e in spec["edges"])


@MAC
@pytest.mark.parametrize(
    ("text", "models"),
    [(TEXT, ["codex:gpt-5"]), (f"{TEXT} Use only Codex.", GUIDED)],
)
def test_one_tool_alone_has_no_second_try(repo: Path, text: str, models: list[str]) -> None:
    assert not any("other_tool" in node for node in plan(repo, text, models)["nodes"])


# -------------------------------------------------------------------------------- the runs


@MAC
@pytest.mark.parametrize("models", [GUIDED, DIRECT])
def test_repairs_go_on_for_as_long_as_they_make_progress(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    models: list[str],
) -> None:
    project(repo)
    crew(tmp_path, monkeypatch)
    code, result = go(tmp_path, capsys, plan(repo, models=models))
    assert code == 0, result["reason"]
    assert calls(tmp_path) == ["codex", *(f"codex {n}" for n in range(1, 6))]
    assert notes(result) == []
    assert result["night"] == {
        "Works now": "All 6 tests that failed at the start now pass. The tests and review steps "
        "pass.",
        "Left": "Nothing.",
    }
    assert "All 6 tests" in result["final"] and result["independent"]


@MAC
@pytest.mark.parametrize("models", [GUIDED, DIRECT])
def test_the_other_tool_gets_one_try_and_both_then_approve_the_result(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    models: list[str],
) -> None:
    project(repo, 4)
    crew(tmp_path, monkeypatch, codex={"cannot": ["1"]})
    code, result = go(tmp_path, capsys, plan(repo, models=models))
    assert code == 0, result["reason"]
    # Codex gets nowhere with test 1, Claude repairs it, and then the usual tool goes on.
    assert calls(tmp_path) == ["codex", "codex 1", "claude 1", "codex 2", "codex 3"]
    assert notes(result) == ["second_try", "put_back"]
    assert sorted(calls(tmp_path, "review")) == ["claude", "codex"]
    assert result["independent"]
    delivery.accept(Path(result["run_dir"]), result["revision"], ["maths.py"])
    assert "# codex 2" not in (repo / "maths.py").read_text(), "the useless try is not kept"


@MAC
def test_what_neither_tool_can_repair_is_set_aside_and_the_rest_goes_on(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    project(repo, 4)
    crew(tmp_path, monkeypatch, codex={"cannot": ["1"]}, claude={"cannot": ["1"]})
    code, result = go(tmp_path, capsys, plan(repo))
    assert code == 1 and result["state"] == "failed"
    # Test 1 gets another look once the rest of the code has changed.
    tried = ["codex 1", "claude 1"]
    assert calls(tmp_path) == ["codex", *tried, "codex 2", "codex 3", *tried]
    assert notes(result) == ["second_try", "put_back", "set_aside", "put_back"] * 2
    assert result["stop"]["what"] == (
        "1 test still fails (tests/test_maths.py::test_1), and Claude and Codex could not "
        "repair it. 3 of the 4 tests that failed at the start now pass."
    )
    morning = result["night"]
    assert morning["Works now"] == "3 of the 4 tests that failed at the start now pass."
    assert morning["Left"] == "tests/test_maths.py::test_1 (Claude and Codex could not repair it)."
    assert result["stop"]["next"].startswith("Repair what is left yourself")
    assert result["resume"]["same"], "Resume has nothing new to try"
    # The branch ends at the best version. The tries that helped nothing are undone on it.
    branch = next(word for word in morning["Branch"].split() if word.startswith("team/"))
    assert sh(repo, "rev-parse", branch).startswith(morning["Branch"].split()[-1].strip("."))
    text = sh(repo, "show", f"{branch}:maths.py")
    assert text.count("NotImplementedError") == 1 and "# claude" not in text


@MAC
def test_the_other_tool_finishes_a_repair_that_fixed_one_thing_and_broke_another(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    project(repo, 3)
    (repo / "tests/test_extra.py").write_text(
        "import maths\ndef test_extra():\n    assert not hasattr(maths, 'BROKEN')\n"
    )
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", "more tests")
    crew(tmp_path, monkeypatch, codex={"breaks": [2]})
    code, result = go(tmp_path, capsys, plan(repo))
    assert code == 0, result["reason"]
    assert [one.split()[0] for one in calls(tmp_path)] == ["codex", "codex", "claude"]
    assert notes(result) == ["second_try"], "its changes were kept"
    prompts = [e["task"] for e in events(result) if e["kind"] == "agent_started"]
    assert any("broke 1 test" in p and "Its changes are still here" in p for p in prompts)


@MAC
def test_a_planner_that_sees_no_repair_hands_over_to_the_other_planner(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    project(repo, 2)
    crew(tmp_path, monkeypatch, codex={"blocked": [1]}, claude={"blocked": [1]})
    code, result = go(tmp_path, capsys, plan(repo))
    planners = calls(tmp_path, "recover")
    assert code == 1 and len(set(planners)) == 2, planners  # both said no, so nothing is left
    assert "the cause cannot be found" in json.dumps(events(result))
    assert calls(tmp_path) == ["codex"] and "set_aside" in notes(result)


@MAC
def test_code_kept_for_the_owner_is_set_aside_at_once(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    project(repo, 2)
    kept = {"blocked": [1], "reason": "f1 in maths.py is reserved for the owner"}
    crew(tmp_path, monkeypatch, codex=kept, claude=kept)
    code, result = go(tmp_path, capsys, plan(repo))
    assert code == 1 and len(calls(tmp_path, "recover")) == 1
    assert "second_try" not in notes(result) and "test_1" in result["night"]["Left"]


@MAC
def test_a_tool_that_cannot_run_hands_over_and_two_of_them_end_the_run(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    project(repo, 4)
    crew(tmp_path, monkeypatch, codex={"down": {"build": [2, 99]}, "pace": 2})
    code, result = go(tmp_path, capsys, plan(repo))
    assert code == 0, result["reason"]
    assert [one.split()[0] for one in calls(tmp_path)][:4] == ["codex"] * 3 + ["claude"]
    (tmp_path / "bin/calls.jsonl").unlink()
    down = {"down": {"build": [2, 99]}}
    crew(tmp_path, monkeypatch, codex=down, claude={"down": {"build": [1, 99]}})
    code, result = go(tmp_path, capsys, plan(repo))
    assert code == 1 and set(calls(tmp_path)[1:]) == {"codex 1", "claude 1"}, "it stops there"
    assert "test_3" in result["night"]["Left"], result["night"]


@MAC
def test_a_first_build_that_cannot_run_moves_to_the_other_tool(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    project(repo, 2)
    crew(tmp_path, monkeypatch, codex={"down": {"build": [1, 99]}}, claude={"pace": 2})
    code, result = go(tmp_path, capsys, plan(repo))
    assert code == 0, result["reason"]
    assert calls(tmp_path) == ["codex", "codex", "claude"]
    assert calls(tmp_path, "review") == ["codex"] and result["independent"]


@MAC
def test_reviews_count_as_progress_while_they_find_less(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    project(repo, 2)
    wrong = ["maths.py:2 is unclear", "maths.py:4 is unclear", "maths.py:9 is unused"]
    crew(tmp_path, monkeypatch, codex={"pace": 2}, claude={"refuse": [wrong, wrong[:2], wrong[:1]]})
    code, result = go(tmp_path, capsys, plan(repo))
    assert code == 0, result["reason"]
    assert calls(tmp_path) == ["codex"] * 4 and notes(result) == []


@MAC
def test_a_reviewer_who_repeats_an_objection_ends_the_run_after_both_tools_tried(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    project(repo, 2)
    same = {"pace": 2, "refuse": [["maths.py:2 is unclear"]] * 9}
    crew(tmp_path, monkeypatch, codex=same, claude=same)
    code, result = go(tmp_path, capsys, plan(repo))
    assert code == 1 and calls(tmp_path) == ["codex", "codex", "claude"]
    assert "review refused the change 3 times and Claude and Codex" in result["reason"]
    assert "All 2 tests that failed at the start now pass" in result["night"]["Works now"]
    assert "maths.py:2 is unclear" in result["night"]["Left"]


@MAC
def test_only_one_tool_sets_a_failure_aside_after_its_own_try(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    project(repo, 3)
    crew(tmp_path, monkeypatch, codex={"cannot": ["1"]})
    code, result = go(tmp_path, capsys, plan(repo, models=["codex:gpt-5"]))
    assert code == 1 and calls(tmp_path) == ["codex", "codex 1", "codex 2", "codex 1"]
    assert "test_1 (Codex could not repair it)" in result["night"]["Left"]


@MAC
def test_a_limit_ends_the_night_and_says_what_works_and_what_is_left(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    project(repo)
    crew(tmp_path, monkeypatch)
    code, result = go(tmp_path, capsys, plan(repo), "--limit", "calls=6")
    assert code == 1 and "Raise the limit to at least 7" in result["stop"]["next"]
    assert result["night"]["Works now"] == "2 of the 6 tests that failed at the start now pass."
    assert "test_2" in result["night"]["Left"] and "Works now: 2 of the 6" in result["final"]
    code, result = resume(tmp_path, capsys, result["run_dir"], "--limit", "calls=99")
    assert code == 0 and result["night"]["Left"] == "Nothing.", result["reason"]


@MAC
def test_a_named_number_of_repairs_still_holds_overnight(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    project(repo)
    crew(tmp_path, monkeypatch)
    code, result = go(tmp_path, capsys, plan(repo, f"{TEXT} Do at most 2 repairs."))
    assert code == 1 and calls(tmp_path) == ["codex", "codex 1", "codex 2"]
    assert "3 of the 6 tests" in result["night"]["Works now"]


@MAC
def test_a_crash_right_after_a_try_was_undone_loses_nothing(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """The commit that undoes a try is there before the checkpoint knows about it."""
    project(repo, 3)
    crew(tmp_path, monkeypatch, codex={"cannot": ["1"]})
    tell, crashed = flow.Engine._tell, []

    def cut(self: Any, w: Any, what: str, message: str, **facts: Any) -> None:
        if what == "put_back" and not crashed:
            crashed.append(message)
            raise RuntimeError("power cut")
        tell(self, w, what, message, **facts)

    monkeypatch.setattr(flow.Engine, "_tell", cut)
    with pytest.raises(RuntimeError, match="power cut"):
        go(tmp_path, capsys, plan(repo))
    (folder,) = [p.parent for p in (tmp_path / "runs").glob("*/state.json")]
    code, result = resume(tmp_path, capsys, str(folder))
    assert code == 0, result["reason"]
    assert calls(tmp_path) == ["codex", "codex 1", "claude 1", "codex 2"]


# ---------------------------------------------------------------------- the rules by themselves


def red(*tests: str, **more: Any) -> dict[str, Any]:
    return {"status": "FAIL", "failures": {f"FAILED {test}": "why" for test in tests}, **more}


def test_what_is_left_names_only_what_a_repair_could_clear() -> None:
    blocked = red("a.py::test_1", "a.py::T::test_2", blocked_tests=["T.test_2"])
    assert night.left({"unit": blocked}) == ["a.py::test_1"]
    assert night.left({"unit": red(), "slow": {"status": "PASS"}}) == ["the unit check"]
    assert night.left({"unit": red("a.py::test_1", repair_blocked="it failed before")}) == []


def test_a_command_without_test_names_cannot_go_on_for_ever() -> None:
    state: dict[str, Any] = {}
    move = {"cleared": 0, "broke": [], "lost": [], "changed_output": True}
    changed = {"unit": red(since_repair=move)}
    assert [night.setback(state, changed) for _ in range(night.GUESSES)] == [""] * night.GUESSES
    assert "only changed what the check prints" in night.setback(state, changed)


def test_a_failure_that_was_set_aside_returns_only_when_the_code_changed() -> None:
    state: dict[str, Any] = {"version": 1, "tried": [{"by": "codex:x", "why": "No."}]}
    assert night.aim(state, ["one", "two"]) and state["focus"] == "one"
    night.set_aside(state)
    assert night.aim(state, ["one", "two"]) and state["focus"] == "two"
    assert not night.aim(state, ["one"]), "nothing changed since"
    state["version"] = 2
    assert night.aim(state, ["one"]) and state["focus"] == "one" and state["aside"] == {}
