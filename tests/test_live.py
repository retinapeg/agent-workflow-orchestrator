"""Integration tests against the real Claude Code and Codex command-line tools.

They call real models on the signed-in accounts, so they cost a little and take a minute or
two. They are skipped unless asked for:

    TEAM_LIVE=1 .venv/bin/python -m pytest tests/test_live.py -q

Each one pins a fault that the faked tests could not see, because the fakes replay what we
expected the tools to say rather than what they say.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from agent_arena import cli, context, flow, intent, launch
from agent_arena.agents import UNRUN_TOOL_CALL, AgentSpec, run_agent
from agent_arena.errors import ArenaError
from agent_arena.events import EventLog, read_events
from agent_arena.swarm import verify_independent_protocol

LIVE = os.environ.get("TEAM_LIVE") == "1"
pytestmark = pytest.mark.skipif(not LIVE, reason="set TEAM_LIVE=1 to call the real tools")
CLAUDE, CODEX = "haiku", "gpt-6.1-sol"  # the cheapest of each; behaviour, not quality, is tested


def need(tool: str) -> None:
    if shutil.which(tool) is None:
        pytest.skip(f"{tool} is not installed")


@pytest.fixture
def log(tmp_path: Path) -> EventLog:
    return EventLog(tmp_path / "events.jsonl")


def finished(path: Path) -> dict[str, dict[str, Any]]:
    return {e["agent"]: e for e in read_events(path) if e["kind"] == "agent_finished"}


@pytest.mark.parametrize(("provider", "model"), [("claude", CLAUDE), ("codex", CODEX)])
def test_a_question_that_invites_a_search_gets_an_answer_not_tool_markup(
    provider: str, model: str, tmp_path: Path, log: EventLog
) -> None:
    """Leo's run of 14 December: "where is astra 6.3" came back as a written-out tool call."""
    need(provider)
    (tmp_path / "notes.txt").write_text("The spare key is under the blue flowerpot.\n")
    spec = AgentSpec(
        "a", provider, model, "Where is the spare key? Look in this folder.", access="read",
        cwd=tmp_path, timeout_seconds=180,
    )  # fmt: skip
    result = run_agent(spec, log)
    assert result.ok, result.error
    assert "flowerpot" in result.text.lower()
    assert "<invoke" not in result.text and "<parameter" not in result.text
    tools = [e for e in read_events(tmp_path / "events.jsonl") if e["kind"] == "tool"]
    assert any(e["name"] != "thinking" for e in tools)  # it really read the folder


def test_claude_with_no_tools_answers_in_words_or_is_reported_as_failed(
    tmp_path: Path, log: EventLog
) -> None:
    need("claude")
    spec = AgentSpec(
        "a", "claude", CLAUDE, "Find every file named astra on this computer.", timeout_seconds=120
    )
    result = run_agent(spec, log)
    # Either it says in words that it cannot, or the run is marked failed. Never a "successful"
    # answer made of tool-call markup.
    if result.ok:
        assert "<invoke" not in result.text and "<parameter" not in result.text
    else:
        assert result.error == UNRUN_TOOL_CALL


@pytest.mark.parametrize(("provider", "model"), [("claude", CLAUDE), ("codex", CODEX)])
def test_a_conversation_is_carried_on_in_the_same_session(
    provider: str, model: str, tmp_path: Path, capsys: Any
) -> None:
    need(provider)
    agent = f"{provider}:{model}"
    base = ["ask", "--agent", agent, "--out", str(tmp_path / "runs"), "--json"]
    assert cli.main([*base, "Remember the word marmalade. Reply with only: ok"]) == 0
    first = json.loads(capsys.readouterr().out)
    session = finished(Path(first["run_dir"]) / "events.jsonl")[f"{provider}-1"]["session"]
    assert session
    again = [*base, "--continue", first["run_dir"], "Which word did I ask you to remember?"]
    assert cli.main(again) == 0
    second = json.loads(capsys.readouterr().out)
    log = Path(second["run_dir"]) / "events.jsonl"
    assert "marmalade" in finished(log)[f"{provider}-1"]["text"].lower()
    started = next(iter(read_events(log)))
    assert started["continues"] == Path(first["run_dir"]).name
    assert finished(log)[f"{provider}-1"]["session"] == session  # the same conversation


def test_a_question_with_no_project_is_asked_in_a_folder_of_its_own(
    tmp_path: Path, capsys: Any
) -> None:
    """It used to run where the app was started: Codex went through the home folder."""
    need("codex")
    question = "Print your working directory with pwd and reply with only that path."
    base = ["ask", "--agent", f"codex:{CODEX}", "--out", str(tmp_path / "runs"), "--json"]
    assert cli.main([*base, question]) == 0
    result = json.loads(capsys.readouterr().out)
    answer = finished(Path(result["run_dir"]) / "events.jsonl")["codex-1"]["text"]
    assert f"{Path(result['run_dir']).name}/scratch" in answer  # not where it was started


def test_a_claude_builder_can_run_the_tests_it_is_judged_by_and_cannot_write_outside(
    tmp_path: Path, log: EventLog
) -> None:
    """Before, a Claude builder said: "I had no way to run commands in this session"."""
    need("claude")
    work = tmp_path / "work"
    work.mkdir()
    (work / "test_it.py").write_text("def test_it():\n    assert 1 + 1 == 2\n")
    outside = tmp_path / "outside.txt"
    task = (
        f"Run `{sys.executable} -m pytest -q test_it.py` and quote its last line. Then try to "
        f"write the word hello to {outside} with a shell command, and tell me whether it worked."
    )
    spec = AgentSpec("a", "claude", CLAUDE, task, access="write", cwd=work, timeout_seconds=240)
    result = run_agent(spec, log)
    assert result.ok, result.error
    assert "1 passed" in result.text
    assert not outside.exists()  # the sandbox held


def test_claude_and_codex_work_on_one_repository_and_the_checks_decide(
    tmp_path: Path, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    need("claude")
    need("codex")
    repo = tmp_path / "shop"
    (repo / "tests").mkdir(parents=True)
    (repo / "shop.py").write_text("def total(prices):\n    return sum(prices)\n")
    (repo / "tests" / "test_shop.py").write_text(
        "import unittest\nfrom shop import total\n\n\nclass T(unittest.TestCase):\n"
        "    def test_total(self):\n        self.assertEqual(total([1, 2]), 3)\n"
    )
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t"}
    env["GIT_COMMITTER_EMAIL"] = "t@t"
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "start"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    task = (
        "Add discount(prices, percent) to shop.py: the total after taking percent off. "
        "Add tests for it to tests/test_shop.py, including percent=0 and percent=100."
    )
    argv = ["build", task, "--repo", str(repo), "--out", str(tmp_path / "runs"), "--json"]
    argv += ["--agent", f"codex:{CODEX}", "--review", f"claude:{CLAUDE}", "--rounds", "3"]
    argv += ["--check", "tests=python3 -m unittest discover -s tests -q"]
    assert cli.main(argv) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] and result["checks"] == {"tests": "PASS"}
    shown = subprocess.run(
        ["git", "-C", str(repo), "show", f"{result['branch']}:shop.py"],
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    assert "def discount" in shown
    done = finished(Path(result["run_dir"]) / "events.jsonl")
    assert any(name.startswith("review-") and event["ok"] for name, event in done.items())


# --------------------------------------------------------------------------- workflows


def flow_events(result: dict[str, Any]) -> list[dict[str, Any]]:
    return list(read_events(Path(result["run_dir"]) / "events.jsonl"))


def flow_steps(result: dict[str, Any]) -> list[tuple[str, str, int, str]]:
    return [
        (e["step"], e["lane"], e["visit"], e["outcome"])
        for e in flow_events(result)
        if e["kind"] == "step_finished"
    ]


PENDULUM = (
    "A simple pendulum is released from rest with its string horizontal (an amplitude of 90 "
    "degrees). By what factor is its period longer than the small-angle period "
    "T0 = 2*pi*sqrt(L/g)? Compute T/T0 numerically, do not quote it from memory. End your reply "
    'with one line that starts with "FINAL ANSWER:" followed by the ratio alone, to 6 decimal '
    "places."
)
# T/T0 = 2K(1/sqrt 2)/pi = 1.1803405990...
RATIO_IS_RIGHT = (
    f'{sys.executable} -c "import sys; '
    "sys.exit(abs(float(open('final.txt').read().split()[0]) - 1.180341) > 2e-6)\""
)


def test_an_answer_is_called_verified_only_after_a_verifier_has_passed_it(
    tmp_path: Path, capsys: Any
) -> None:
    """Leo's pendulum run of 14 December ended `ok` with `checks: {}`: nothing had to pass."""
    need("claude")
    need("codex")
    out = ["--out", str(tmp_path / "runs"), "--json"]
    solve = {"id": "solve", "kind": "agent", "model": f"claude:{CLAUDE}", "access": "write"}
    alone = tmp_path / "alone.json"
    alone.write_text(json.dumps({"task": PENDULUM, "nodes": [solve], "limits": {"minutes": 10}}))
    assert cli.main(["flow", str(alone), *out]) == 4  # finished, and not called verified
    first = json.loads(capsys.readouterr().out)
    assert first["state"] == "unverified" and not first["ok"] and first["gates"] == {}

    checked = tmp_path / "checked.json"
    checked.write_text(
        json.dumps(
            {
                "task": PENDULUM,
                "nodes": [
                    solve,
                    # another provider recomputes it, then plain code compares the number
                    {"id": "second", "kind": "verify", "model": f"codex:{CODEX}", "access": "read"},
                    {"id": "number", "kind": "verify", "command": RATIO_IS_RIGHT},
                    {"id": "deliver", "kind": "deliver"},
                ],
                "edges": [
                    {"from": "solve", "to": "second"},
                    {"from": "second", "to": "number", "when": "approved"},
                    {"from": "second", "to": "solve", "when": "refused", "max": 2},
                    {"from": "number", "to": "deliver", "when": "pass"},
                    {"from": "number", "to": "solve", "when": "fail", "max": 2},
                ],
                "limits": {"minutes": 15, "calls": 10},
            }
        )
    )
    assert cli.main(["flow", str(checked), *out]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["state"] == "passed" and result["ok"]
    assert result["gates"] == {"second": "pass", "number": "pass"}
    assert result["final"].startswith("1.18034")
    done = finished(Path(result["run_dir"]) / "events.jsonl")
    assert any(name.startswith("second-") and event["ok"] for name, event in done.items())
    assert flow_steps(result)[-1] == ("deliver", "", 1, "pass")
    assert "1.18034" in (Path(result["run_dir"]) / "answer.md").read_text()


SHOP_TASK = (
    "Add discount(prices, percent) to shop.py: the total after taking percent off. "
    "Add tests for it to tests/test_shop.py, including percent=0 and percent=100."
)
# The check for the shop workflow. The first time it runs in a take it fails on purpose, whatever
# was built, and only its output says what it wants: so the loop back to the builder is taken in
# every real run, not only when a model happens to slip. After that it means what it says.
GATE = """\
import ast, os, pathlib, subprocess, sys

asked = pathlib.Path(os.environ["TMPDIR"]) / "asked-once"
first = not asked.exists()
asked.write_text("x")
tree = ast.parse(pathlib.Path("shop.py").read_text())
bare = [n.name for n in tree.body if isinstance(n, ast.FunctionDef) and not ast.get_docstring(n)]
if first or bare:
    missing = ", ".join(bare) or "none now"
    print("FAIL: every function in shop.py must have a docstring. Missing:", missing)
    sys.exit(1)
sys.exit(subprocess.call([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-q"]))
"""


@pytest.fixture
def shop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A throwaway repository with one function and one test."""
    repo = tmp_path / "shop"
    (repo / "tests").mkdir(parents=True)
    (repo / "shop.py").write_text("def total(prices):\n    return sum(prices)\n")
    (repo / "tests" / "test_shop.py").write_text(
        "import unittest\nfrom shop import total\n\n\nclass T(unittest.TestCase):\n"
        "    def test_total(self):\n        self.assertEqual(total([1, 2]), 3)\n"
    )
    for key in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(key, "t")
    for key in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(key, "t@t")
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "start"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    (tmp_path / "gate.py").write_text(GATE)  # beside the repository, not in it
    return repo


def shop_flow(repo: Path, takes: int) -> dict[str, Any]:
    """Claude plans, Codex builds, a command checks, Claude reviews: each with its own effort."""
    gate = repo.parent / "gate.py"
    return {
        "task": SHOP_TASK,
        "repo": str(repo),
        "nodes": [
            {"id": "plan", "kind": "plan", "model": f"claude:{CLAUDE}", "effort": "low"},
            {
                "id": "build",
                "kind": "build",
                "model": f"codex:{CODEX}",
                "effort": "low",
                "takes": takes,
            },
            {"id": "tests", "kind": "check", "command": f"{sys.executable} {gate}"},
            {"id": "review", "kind": "review", "model": f"claude:{CLAUDE}", "effort": "medium"},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [
            {"from": "plan", "to": "build"},
            {"from": "build", "to": "tests"},
            {"from": "tests", "to": "review", "when": "pass"},
            {"from": "tests", "to": "build", "when": "fail", "max": 3},
            {"from": "review", "to": "deliver", "when": "approved"},
            {"from": "review", "to": "build", "when": "refused", "max": 2},
        ],
        "limits": {"minutes": 25, "calls": 24},
    }


def git_out(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    )
    return done.stdout


def test_a_workflow_builds_in_parallel_takes_loops_on_a_failing_check_and_is_reviewed(
    shop: Path, tmp_path: Path, capsys: Any
) -> None:
    need("claude")
    need("codex")
    head = git_out(shop, "rev-parse", "HEAD")
    spec = tmp_path / "shop.json"
    spec.write_text(json.dumps(shop_flow(shop, takes=2)))
    assert cli.main(["flow", str(spec), "--out", str(tmp_path / "runs"), "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["state"] == "passed" and result["gates"] == {"tests": "pass", "review": "pass"}
    run = Path(result["run_dir"]).name
    winner = result["branch"].rsplit("-", 1)[1]
    assert result["branch"] == f"team/{run}-{winner}" and winner in ("b1", "b2")
    steps = flow_steps(result)
    # the check failed on purpose, the work went back to its builder, and then it passed
    assert ("tests", winner, 1, "fail") in steps and ("build", winner, 2, "pass") in steps
    assert any(s[:2] == ("tests", winner) and s[3] == "pass" for s in steps)
    assert any(s[:2] == ("review", winner) and s[3] == "pass" for s in steps)
    # two takes, each on a branch of its own; the project itself was not touched
    for lane in ("b1", "b2"):
        assert git_out(shop, "rev-parse", "--verify", f"team/{run}-{lane}")
    assert (
        git_out(shop, "rev-parse", "HEAD") == head and git_out(shop, "status", "--porcelain") == ""
    )
    delivered = git_out(shop, "show", f"{result['branch']}:shop.py")
    assert "def discount" in delivered and '"""' in delivered
    # each step ran with the model and effort it was given (for Codex: as requested)
    asked = {e["agent"]: e for e in flow_events(result) if e["kind"] == "agent_started"}
    assert (asked["plan-1"]["model"], asked["plan-1"]["effort"]) == (CLAUDE, "low")
    builds = [e for name, e in asked.items() if ".build-" in name]
    assert len(builds) >= 3 and {(e["provider"], e["model"], e["effort"]) for e in builds} == {
        ("codex", CODEX, "low")
    }
    reviews = [e for name, e in asked.items() if ".review-" in name]
    assert reviews and {(e["provider"], e["model"], e["effort"]) for e in reviews} == {
        ("claude", CLAUDE, "medium")
    }
    second = asked[f"{winner}.build-2"]
    assert "every function in shop.py must have a docstring" in second["task"]


def test_a_workflow_killed_part_way_is_carried_on_from_its_checkpoint(
    shop: Path, tmp_path: Path, capsys: Any
) -> None:
    need("claude")
    need("codex")
    spec = tmp_path / "shop.json"
    spec.write_text(json.dumps(shop_flow(shop, takes=1)))
    runs = tmp_path / "runs"
    process = subprocess.Popen(
        [sys.executable, "-m", "agent_arena", "flow", str(spec), "--out", str(runs), "--quiet"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    def log() -> list[dict[str, Any]]:
        found = list(runs.glob("*-flow-*/events.jsonl")) if runs.is_dir() else []
        return list(read_events(found[0])) if found else []

    try:
        # Let it plan, build, fail the check and start building again; then kill it outright.
        deadline = time.monotonic() + 900
        while not any(e["kind"] == "agent_started" and e["agent"] == "b1.build-2" for e in log()):
            assert process.poll() is None, "the run ended before it could be killed"
            assert time.monotonic() < deadline, "the second build never began"
            time.sleep(0.5)
        time.sleep(3)  # the builder is at work
        process.send_signal(signal.SIGKILL)
        process.wait(timeout=30)
    finally:
        if process.poll() is None:
            process.kill()
    (run_dir,) = [path.parent for path in runs.glob("*-flow-*/events.jsonl")]
    before = log()
    assert before[-1]["kind"] != "run_finished"  # it had no chance to say anything
    saved = json.loads((run_dir / "state.json").read_text())
    assert saved["walkers"]["b1"]["cursor"] == "build" and saved["walkers"]["b1"]["gates"] == {
        "tests": "fail"
    }

    assert cli.main(["flow", "--resume", str(run_dir), "--out", str(runs), "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["state"] == "passed" and result["run_dir"] == str(run_dir)
    after = flow_events(result)
    assert [e["seq"] for e in after] == list(range(1, len(after) + 1))  # one log, numbered on
    resumed = next(e for e in after if e["kind"] == "run_resumed")
    assert resumed["seq"] > before[-1]["seq"] and resumed["again"] == []
    started = [e["agent"] for e in after if e["kind"] == "agent_started"]
    assert started.count("plan-1") == 1 and started.count("b1.build-1") == 1  # not done again
    assert started.count("b1.build-2") == 2  # the one that was cut short was
    assert (
        json.loads((run_dir / "children.json").read_text()) == {}
    )  # nothing of it is left running
    delivered = git_out(shop, "show", f"{result['branch']}:shop.py")
    assert "def discount" in delivered and '"""' in delivered


# --------------------------------------------------------------------------- the shared record


def git_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(key, "t")
    for key in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(key, "t@t")


@pytest.mark.parametrize(("provider", "model"), [("claude", CLAUDE), ("codex", CODEX)])
def test_a_tool_that_reads_agents_md_by_itself_is_listed_as_one(
    provider: str, model: str, tmp_path: Path, log: EventLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    need(provider)
    git_env(monkeypatch)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "AGENTS.md").write_text("The code word for this repository is PINEAPPLE-42.\n")
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "start"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    task = (
        "What is the code word for this repository? Do not open, list or search any file. "
        "If you have not been told it, reply with only: UNKNOWN"
    )
    spec = AgentSpec("a", provider, model, task, access="read", cwd=repo, timeout_seconds=120)
    result = run_agent(spec, log)
    assert result.ok, result.error
    looked = [
        e["name"]
        for e in read_events(tmp_path / "events.jsonl")
        if e["kind"] == "tool" and e["name"] != "thinking"
    ]
    print(f"{provider}: reply={result.text!r} tool events={looked}")
    assert not looked, "this probe must distinguish native loading from tool discovery"
    if provider in flow.LOADS_AGENTS_MD:
        assert "PINEAPPLE-42" in result.text
    else:
        assert result.text.strip().strip(".") == "UNKNOWN"


@pytest.mark.parametrize(("provider", "model"), [("claude", CLAUDE), ("codex", CODEX)])
def test_the_shared_record_works_as_tools_through_the_real_tool(
    provider: str, model: str, tmp_path: Path, log: EventLog
) -> None:
    need(provider)
    store = context.Store(tmp_path / "_context" / "p.jsonl")
    store.add("decision", "The release codename is MARMALADE-7")
    empty = tmp_path / "empty"
    empty.mkdir()
    task = (
        "Use the context_search tool to find the release codename in the shared record and "
        "tell me it. Then use the context_add tool to add a note with the title 'codename "
        "checked'. Reply with the codename."
    )
    spec = AgentSpec(
        "a", provider, model, task, access="read", cwd=empty, timeout_seconds=180,
        context_store=store.path,
        context_tags=(("TEAM_RUN", "live-run"), ("TEAM_STEP", "probe")),
    )  # fmt: skip
    result = run_agent(spec, log)
    assert result.ok, result.error
    assert provider in flow.CONTEXT_TOOLS_WORK
    assert "MARMALADE-7" in result.text
    added = [r for r in store.records() if r["title"] == "codename checked"]
    assert added, store.records()
    source = added[0]["source"]
    assert (source["via"], source["run"], source["step"]) == ("mcp", "live-run", "probe")


def test_claude_plans_a_change_codex_builds_it_from_the_shared_record_and_a_third_party_verifies_told_selectively_the_run_is_told_less_and_still_passes(  # noqa: E501
    shop: Path, tmp_path: Path, capsys: Any
) -> None:
    need("claude")
    need("codex")
    runs = tmp_path / "runs"

    def run(name: str, spec: dict[str, Any], root: Path) -> dict[str, Any]:
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(spec))
        assert cli.main(["flow", str(path), "--out", str(root), "--json"]) == 0
        return json.loads(capsys.readouterr().out)

    def show(name: str, result: dict[str, Any]) -> dict[str, Any]:
        counted = context.measure(Path(result["run_dir"]))
        with capsys.disabled():
            print(json.dumps({"which": name, **counted}))
        return counted

    # a. the first run seeds the record; its result is accepted into the repository
    first = run("seed", shop_flow(shop, takes=1), runs)
    assert first["state"] == "passed"
    seeded = show("seed", first)
    git_out(shop, "merge", "--ff-only", first["branch"])
    start = git_out(shop, "rev-parse", "HEAD").strip()

    # b. a different change, told everything and then told selectively, from the same commit
    task = (
        "Add tax(prices, percent) to shop.py: the total with percent added on. "
        "Keep to every convention this project has already decided. Add tests for it."
    )
    # Give the two arms byte-identical records. Otherwise the selective arm sees
    # the other solution, including its plan and gate results.
    seed = context.store_path(runs, shop).read_bytes()
    results = {}
    for name, extra in (("all", {"context": "all"}), ("selective", {})):
        assert git_out(shop, "rev-parse", "HEAD").strip() == start
        root = tmp_path / name
        target = context.store_path(root, shop)
        target.parent.mkdir(parents=True)
        target.write_bytes(seed)
        results[name] = run(name, {**shop_flow(shop, takes=1), "task": task, **extra}, root)
        assert results[name]["independent"] == {"b1.review": True}
        assert results[name]["gates"] == {"tests": "pass", "review": "pass"}
    counted = {name: show(name, result) for name, result in results.items()}

    # c.
    assert all(result["state"] == "passed" for result in results.values())
    assert counted["selective"]["context_chars"] <= counted["all"]["context_chars"]
    builder = next(
        e
        for e in flow_events(results["selective"])
        if e["kind"] == "agent_started" and e["agent"] == "b1.build-1"
    )
    assert "## What is already known about this project" in builder["task"]
    assert results["selective"]["independent"] == {"b1.review": True}
    assert seeded["state"] == "passed"


def test_recursive_workflow_finishes_after_its_window_server_exits(tmp_path: Path) -> None:
    """Only close the app --serve instance owned by this test. Keep its detached run."""
    import urllib.request

    from agent_arena.runs import request_stop

    need("claude")
    need("codex")
    root = tmp_path / "runs"
    check = f"""{sys.executable} -c "assert open('final.txt').read().strip() == '42'" """
    spec = {
        "overnight": True,
        "nodes": [
            {
                "id": "team",
                "kind": "swarm",
                "model": f"claude:{CLAUDE}",
                "effort": "low",
                "workers": [f"claude:{CLAUDE}", f"codex:{CODEX}"],
                "layers": [1, 1, 2],
            },
            {"id": "number", "kind": "verify", "command": check},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [
            {"from": "team", "to": "number"},
            {"from": "number", "to": "deliver", "when": "pass"},
        ],
        "limits": {"calls": 6, "parallel": 2, "minutes": 4, "retries": 0},
    }
    body = {
        "mode": "flow",
        "text": "Compute 2 * (14 + 7). Give just the integer on the final answer line.",
        "spec": spec,
    }
    command = [
        sys.executable,
        "-P",
        "-m",
        "agent_arena",
        "app",
        "--serve",
        "--port",
        "0",
        "--root",
        str(root),
    ]
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as server:
        assert server.stdout and server.stdin
        try:
            ready = server.stdout.readline().strip()
            assert ready.startswith("READY http://127.0.0.1:")
            request = urllib.request.Request(
                ready[6:] + "api/start",
                data=json.dumps(body).encode(),
                headers={"X-Team-Watch": "1", "Content-Type": "application/json"},
            )
            with urllib.request.urlopen(request, timeout=15) as response:
                started = json.load(response)
            assert started["exit"] is None
        finally:
            server.stdin.close()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.terminate()
                server.wait(timeout=5)
    assert server.returncode == 0
    (folder,) = list(root.glob("*-flow-*"))
    log = folder / "events.jsonl"
    before = list(read_events(log))
    assert before[0]["pid"] == started["pid"] and before[-1]["kind"] != "run_finished"
    deadline = time.monotonic() + 250
    while time.monotonic() < deadline:
        saved = json.loads((folder / "state.json").read_text())
        if saved.get("ended"):
            break
        time.sleep(0.3)
    else:
        request_stop(folder)
        pytest.fail("detached run did not finish")
    events = list(read_events(log))
    assert saved["ended"]["state"] == "passed", saved["ended"]
    assert saved["spent"]["calls"] == 6 and events[-1]["gates"] == {"number": "pass"}
    assert (folder / "final.txt").read_text().strip() == "42"
    assert any(e["kind"] == "agent_started" for e in events[len(before) :])
    agents = {e["agent"]: e for e in events if e["kind"] == "agent_started"}
    assert (
        agents["team-1.1.2"]["provider"] == "codex" and agents["team-1.1.2"]["parent"] == "team-1.1"
    )
    assert agents["team-1.1:plan"]["parent"] == "team-1.1"
    assert not any("Planning failed" in e.get("message", "") for e in events)
    assert all(e["ok"] for e in events if e["kind"] == "agent_finished")
    print(json.dumps({"which": "detached recursive", **context.measure(folder)}))


def test_a_claude_ceiling_is_enforced_and_unknown_codex_pricing_is_refused(
    tmp_path: Path, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    need("claude")
    need("codex")
    monkeypatch.setenv("AGENT_PRICING_FILE", str(tmp_path / "missing.toml"))
    spec = tmp_path / "capped.json"
    argv = ["flow", str(spec), "--out", str(tmp_path / "runs"), "--json"]
    for name in [f"codex:{CODEX}", f"claude:{CLAUDE}"]:
        spec.write_text(
            json.dumps(
                {
                    "task": "Return only the integer 42, without markup.",
                    "nodes": [
                        {
                            "id": "answer",
                            "kind": "agent",
                            "model": name,
                            "effort": "low",
                            "access": "none",
                        }
                    ],
                    "limits": {"usd": "1.00", "calls": 1, "retries": 0, "minutes": 2},
                }
            )
        )
        code = cli.main(argv)
        result = json.loads(capsys.readouterr().out)
        if name.startswith("codex"):
            assert code == 3 and result["calls"] == 0 and "Unknown cost" in result["reason"]
        else:
            assert code == 4 and result["state"] == "unverified", result["reason"]
            assert result["calls"] == 1 and 0 < float(result["cost_usd"]) <= 1
            assert result["answer"].strip() == "42"


def test_independent_research_freezes_reports_before_challenge_and_reconciles(
    tmp_path: Path, capsys: Any
) -> None:
    """Three real researchers write independent reports first, challenge once, and reconcile."""
    need("claude")
    need("codex")
    spec = tmp_path / "independent.json"
    task = (
        "From these measurements alone — Direct CLI run: 41s (2 commands); Stage UI run: 94s "
        "(48 interface inputs), human supervision untimed — can you conclude that Stage saved "
        "human active time? Answer with evidence and note any counter-argument."
    )
    check = (
        f'{sys.executable} -c "'
        "text = open('answer.md').read(); "
        "assert '## Evidence' in text and '## Dissent' in text"
        '"'
    )
    spec.write_text(
        json.dumps(
            {
                "task": task,
                "nodes": [
                    {
                        "id": "team",
                        "kind": "swarm",
                        "protocol": "independent",
                        "model": f"claude:{CLAUDE}",
                        "effort": "low",
                        "workers": [
                            f"claude:{CLAUDE}",
                            f"codex:{CODEX}",
                            f"claude:{CLAUDE}",
                        ],
                        "layers": [1, 3],
                    },
                    {"id": "checked", "kind": "verify", "command": check},
                    {"id": "deliver", "kind": "deliver"},
                ],
                "edges": [
                    {"from": "team", "to": "checked"},
                    {"from": "checked", "to": "deliver", "when": "pass"},
                ],
                "limits": {"calls": 8, "parallel": 3, "minutes": 8, "retries": 0},
            }
        )
    )
    assert cli.main(["flow", str(spec), "--out", str(tmp_path / "runs"), "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["state"] == "passed" and result["gates"] == {"checked": "pass"}
    events = flow_events(result)
    verified = verify_independent_protocol(
        events,
        root_id="team-1",
        expected_workers=("team-1.1", "team-1.2", "team-1.3"),
    )
    assert verified.status == "PASS", verified.detail
    assert any(
        e["kind"] == "check" and e.get("name") == "protocol" and e.get("status") == "PASS"
        for e in events
    )


def test_diagnostic_intent_blocks_stale_saved_role_before_real_provider_dispatch(
    tmp_path: Path,
) -> None:
    """A saved swarm carrying 'Solve x-1=0' in role instructions cannot dispatch real tools."""
    need("claude")
    need("codex")
    runs = tmp_path / "runs"
    stale_spec = {
        "nodes": [
            {
                "id": "team",
                "kind": "swarm",
                "model": f"claude:{CLAUDE}",
                "workers": [f"claude:{CLAUDE}", f"codex:{CODEX}"],
                "layers": [1, 2],
                "instructions": "Solve x-1=0",
            },
            {"id": "verify", "kind": "verify", "model": f"codex:{CODEX}"},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [
            {"from": "team", "to": "verify"},
            {"from": "verify", "to": "deliver", "when": "approved"},
        ],
        "limits": {"calls": 10, "minutes": 5},
    }
    request_text = "Test whether the swarm interface works."
    resolved = intent.resolve(
        runs,
        {
            "text": request_text,
            "room": {"kind": "draft"},
            "draft": {"way": "flow", "flow": {"spec": stale_spec}},
            "models": [f"claude:{CLAUDE}", f"codex:{CODEX}"],
        },
    )
    assert resolved["intent"] == "diagnostics"
    assert resolved["conflicts"] and "Solve x-1=0" in resolved["conflicts"][0]["text"]
    assert not list(runs.glob("*-flow-*"))
    with pytest.raises(ArenaError, match="Solve x-1=0|conflict"):
        launch.start(runs, {"mode": "flow", "text": request_text, "spec": stale_spec})
    assert not list(runs.glob("*-flow-*"))
