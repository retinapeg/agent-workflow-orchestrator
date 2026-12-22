"""How a run ends: what stopped it, where, and what to do next, always in that order.

Each case ends a real run with offline stand-ins and reads its last words. It then resumes the
run with nothing changed and compares what Resume said with what really happened.
"""

# ruff: noqa: F811 (shared fixtures are injected by name)
from __future__ import annotations

import json
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_arena import cli, ending, flow, intent, launch
from agent_arena.errors import ArenaError
from agent_arena.events import read_events
from agent_arena.history import History
from agent_arena.runs import post, request_pause, request_stop

from .test_flow import (  # noqa: F401
    IS_42,
    PY,
    SCOPE_APPROVE,
    answer,
    build_spec,
    events,
    go,
    install_codex,
    no_prices,
    repo,
    resume,
    sh,
)
from .test_team_recovery import GOAL, PARTS, PLAN, SINGLE, propose, sample, team

pytestmark = [
    pytest.mark.usefixtures("no_prices"),
    pytest.mark.skipif(sys.platform != "darwin", reason="baselines need the macOS sandbox"),
]
AGAIN = '(work / "core.py").write_text("def value(): return 2 # second try\\n")'
SIGNED_OUT, NO_ALLOWANCE = (
    f"#!{PY}\nimport json\nprint(json.dumps({{'type': 'result', 'is_error': True, "
    f"'subtype': 'error', 'result': {said!r}}}))\n"
    for said in ("Not logged in · Please run /login", "You've hit your limit · resets 3am")
)
NEW_PLAN = "Open a new plan to try again, or finish the rest yourself."
SAME = "Nothing in this run has changed since it stopped. Resume would run"
NO = {"approved": False, "findings": ["Not enough"]}
APART = {**PLAN, "parts": [PARTS[0], {**PARTS[1], "depends_on": []}]}  # neither needs the other
BOOM = 'print("boom", file=sys.stderr); sys.exit(3)'
BUDGET = """say("", 2.02, subtype="error_max_budget_usd", is_error=True); sys.exit(1)"""


def paid(first: str, *, half: bool = False) -> str:
    """Claude alone, with a cost for each call. ``first`` ends its first go at building."""
    return f"""#!{PY}
import json, sys, time
from pathlib import Path
if "--help" in sys.argv:
    print("--model"); sys.exit()
prompt, seen = sys.stdin.read(), Path(sys.argv[0]).with_name("built")
def say(text, cost=0.01, **more):
    print(json.dumps({{"type": "result", "result": text, "total_cost_usd": cost, **more}}))
    sys.stdout.flush()
if "You are planning a change" in prompt:
    say("Change core.py."); sys.exit()
if not seen.exists():
    seen.touch()
    Path("core.py").write_text("def value(): retur") if {half} else None
    {first}
Path("core.py").write_text("def value(): return 2\\n")
say("Done.")
"""


class Bench:
    """One throwaway project with its stand-in agents."""

    def __init__(self, repo: Path, tmp: Path, patch: pytest.MonkeyPatch) -> None:
        self.repo, self.tmp, self.patch = repo, tmp, patch

    def guided(
        self,
        text: str,
        *,
        start: int = 0,
        calls: int = 0,
        claude: str = "",
        codex: str = "",
        models: list[str] | None = None,
        **agents: Any,
    ) -> dict[str, Any]:
        """The plan that Stage offers for a typed sentence."""
        sample(self.repo, value=start)
        team(self.tmp, self.patch, **agents)
        spec: dict[str, Any] = propose(self.repo, text, models=models)["spec"]
        spec["limits"].update({"calls": calls} if calls else {})
        if claude:
            (self.tmp / "bin/claude").write_text(claude)
        if codex:
            install_codex(self.tmp, self.patch, codex)
        return spec

    def alone(self, claude: str, limit: str = " Spend at most $2.") -> dict[str, Any]:
        """Claude Code is the only agent, so nobody can review. The limit is typed."""
        return self.guided(SINGLE + limit, claude=claude, models=["claude:sonnet"])

    def plain(self, repairs: int = 1) -> dict[str, Any]:
        """The test passed at the start. The builder breaks it, never the same way twice."""
        sample(self.repo, value=2)
        install_codex(
            self.tmp,
            self.patch,
            'now = f"def value(): return 0 # {time.time()}\\n"\n(work / "core.py").write_text(now)',
        )
        spec = build_spec(self.repo)
        spec["nodes"][2]["command"] = f"{PY} -m pytest -q"
        spec["edges"][3]["max"] = repairs
        return spec

    def looped(self, repairs: int = 3, takes: int = 1, **limits: int) -> dict[str, Any]:
        """An older graph that sends a failure straight back to its builder, who never fixes it."""
        install_codex(self.tmp, self.patch, '(work / "answer.txt").write_text("wrong")')
        spec = {**build_spec(self.repo, takes=takes), "limits": limits}
        spec["edges"][3]["max"] = repairs
        return spec

    def slow(self) -> dict[str, Any]:
        """The run's own minute ends while its command is still working."""
        elapsed = flow.Engine._elapsed
        self.patch.setattr(flow.Engine, "_elapsed", lambda engine: elapsed(engine) + 58.5)
        return asked("42", f'{PY} -c "import time; time.sleep(5)"', minutes=1)

    def contest(self, how: str, **limits: int) -> dict[str, Any]:
        """Two attempts at the same work. The first never delivers."""
        first, second = ("right", "wrong") if how == "refuse" else ("wrong", "right")
        install_codex(
            self.tmp,
            self.patch,
            'first = "b1" in Path(work).parts\n'
            f'(work / "answer.txt").write_text({first!r} if first else {second!r})',
        )
        spec = build_spec(self.repo, takes=2)
        spec["edges"] = [e for e in spec["edges"] if e.get("when") != "refused"]
        spec["edges"][3]["max"] = 1
        spec["limits"] = {"retries": 0, **limits}
        if how == "refuse":
            spec["nodes"][3]["script"] = [json.dumps({**json.loads(SCOPE_APPROVE), **NO})]
        else:
            del spec["edges"][3]
            spec["nodes"].append({"id": "summary", "kind": "summary", "model": "claude"})
            spec["edges"].append({"from": "deliver", "to": "summary"})
            claude = self.tmp / "bin/claude"
            claude.write_text(f"#!{PY}\nimport sys\nsys.exit('boom')\n")
            claude.chmod(0o700)
        return spec

    def checks(self, bad: str = "unit lint") -> dict[str, Any]:
        """Two suites and no model. Each runs whatever the other says."""
        code = {name: "1/0" if name in bad else "pass" for name in ("unit", "lint")}
        return {
            "task": "Run the checks",
            "repo": str(self.repo),
            "nodes": [
                {"id": name, "kind": "check", "command": f"{PY} -c {code[name]}"} for name in code
            ],
            "edges": [{"from": "unit", "to": "lint", "when": when} for when in ("pass", "fail")],
        }

    def priced(self, cost: float, usd: float, model: str = "claude") -> dict[str, Any]:
        """One agent that reports what it cost, and a second one that has to judge its answer."""
        reply = {"type": "result", "result": "FINAL ANSWER: 42", "total_cost_usd": cost}
        install_codex(self.tmp, self.patch, "pass")
        claude = self.tmp / "bin/claude"
        claude.write_text(f"#!{PY}\nimport json\nprint(json.dumps({reply!r}))\n")
        claude.chmod(0o700)
        spec = asked("42", verdict="unused", usd=usd)  # type: ignore[arg-type]
        spec["nodes"][0] = {"id": "answer", "kind": "agent", "model": model}
        spec["nodes"][1] = {"id": "gate", "kind": "verify", "model": "claude"}
        return spec


def asked(reply: str, command: str = "", *, verdict: str = "", **limits: int) -> dict[str, Any]:
    """A question with one gate: a command, or a second agent's verdict."""
    judge = {"command": command} if command else {"model": "scripted", "script": [verdict]}
    return {
        "task": "What is six times seven?",
        "nodes": [
            answer(reply),
            {"id": "gate", "kind": "verify", **judge},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [
            {"from": "answer", "to": "gate"},
            {"from": "gate", "to": "deliver", "when": "pass"},
        ],
        "limits": limits,
    }


@dataclass(frozen=True)
class End:
    make: Callable[[Bench], dict[str, Any]]
    what: str
    where: str
    next: str = NEW_PLAN
    resume: str = ""  # what Resume says it would do. Empty when it is not offered.
    same: bool = True  # whether resuming with nothing changed only repeats this ending
    state: str = "failed"


RED = "1 test still fails (tests/test_it.py::test_it), and the last repair fixed none of them."
RESERVED = {"action": "blocked", "reason": "This file is reserved."}
TRY_AGENT = "Check that this agent works in a terminal, then start again."
DECIDE = "Settle that, then send the request again with your decision."
SETTLE = "Ask for that to be settled in a new request, or change it yourself."
RAISE = "Raise that limit, then resume to go on from there."
CASES = {
    "a loop runs out": End(
        lambda b: b.looped(repairs=1),
        "The tests command fails (exit 1) after 1 repair.",
        "It stopped at the tests step, on commit ",
        resume="Resume runs tests again on commit ",
        same=False,
    ),
    "two attempts at the same work": End(
        lambda b: b.looped(repairs=1, takes=2),
        "None of the 2 attempts passed. "
        "Attempt 1: The tests command fails (exit 1) after 1 repair.",
        "It stopped at the tests step of attempt 1, on commit ",
        resume="Resume runs tests again on commit ",
        same=False,
    ),
    "too few calls for a repair": End(
        lambda b: b.guided(GOAL, calls=5),
        "1 test fails (tests/test_it.py::test_it). "
        "Another repair needs 3 more agent calls, and 2 of 5 are left.",
        "It stopped at the tests step after the parts were merged, on commit ",
        "Raise the limit to at least 6 agent calls, then resume.",
        "Nothing has changed: the limit is still 5 agent calls. Raise it to at least 6 to go on.",
    ),
    "calls": End(
        lambda b: b.guided(GOAL, calls=2),
        "The limit of 2 agent calls was reached.",
        "It stopped at the build step of part client.",
        RAISE,
        "Nothing has changed: the limit is still 2 agent calls. Raise it to go on.",
        state="out of budget",
    ),
    "cycles": End(
        lambda b: b.looped(cycles=1),
        "The limit of 1 loop cycles was reached.",
        "It stopped at the tests step.",
        RAISE,
        "Nothing has changed: the limit is still 1 loop cycles. Raise it to go on.",
        state="out of budget",
    ),
    "minutes": End(
        Bench.slow,
        "The limit of 1 minutes was reached.",
        "It stopped at the gate step.",
        RAISE,
        "Nothing has changed: the limit is still 1 minutes. Raise it to go on.",
        state="out of budget",
    ),
    "too few cycles for a repair": End(
        lambda b: b.looped(repairs=1, cycles=1),
        "The tests command fails (exit 1) after 1 repair. "
        "Another repair needs 1 more loop cycle, and 0 of 1 are left.",
        "It stopped at the tests step, on commit ",
        "Raise the limit to at least 2 loop cycles, then resume.",
        "Nothing has changed: the limit is still 1 loop cycles. Raise it to at least 2 to go on.",
    ),
    "another attempt can go on": End(
        lambda b: b.contest("refuse"),
        "None of the 2 attempts passed. Attempt 1: The reviewer refused the change: Not enough.",
        "It stopped at the review step of attempt 1, on commit ",
        SETTLE,
        "Resume runs tests again on commit ",
        same=False,
    ),
    "a step after the chosen attempt": End(
        lambda b: b.contest("summary"),
        "Claude Code exited with code 1: boom.",
        "It stopped at the summary step.",
        TRY_AGENT,
    ),
    "a limit after the chosen attempt": End(
        lambda b: b.contest("summary", calls=4),
        "The limit of 4 agent calls was reached.",
        "It stopped at the summary step.",
        RAISE,
        "Nothing has changed: the limit is still 4 agent calls. Raise it to go on.",
        state="out of budget",
    ),
    "tests in a plain loop": End(
        Bench.plain,
        "1 test still fails (tests/test_it.py::test_it) after 1 repair.",
        "It stopped at the tests step, on commit ",
        resume="Resume runs tests again on commit ",
        same=False,
    ),
    "two limits are used up": End(
        lambda b: b.looped(repairs=1, cycles=1, calls=3),
        "The tests command fails (exit 1) after 1 repair. "
        "Another repair needs 2 more agent calls, and 0 of 3 are left. "
        "It also needs 1 more loop cycle, and 0 of 1 are left.",
        "It stopped at the tests step, on commit ",
        "Raise the limits to at least 5 agent calls and 2 loop cycles, then resume.",
        "Nothing has changed: the limits are still 3 agent calls and 1 loop cycles. "
        "Raise them to at least 5 and 2 to go on.",
    ),
    "a crash under a dollar limit": End(
        lambda b: b.alone(paid(BOOM)),
        "Claude Code exited with code 3: boom.",
        "It stopped at the build step.",
        TRY_AGENT,
    ),
    "a planner crashes under a dollar limit": End(
        lambda b: b.alone(f"#!{PY}\nimport sys\n{BOOM}\n"),
        "Claude Code exited with code 3: boom.",
        "It stopped at the plan step, before building.",
        TRY_AGENT,
    ),
    "a run of checks": End(
        Bench.checks,
        "The unit and lint commands fail.",
        "All 2 checks ran on commit ",
        "Ask for this to be fixed, or fix it yourself.",
        f"{SAME} all the checks again on the same commit ",
    ),
    "one of two checks": End(
        lambda b: b.checks(bad="unit"),
        "The unit command fails.",
        "All 2 checks ran on commit ",
        "Ask for this to be fixed, or fix it yourself.",
        f"{SAME} all the checks again on the same commit ",
    ),
    "a swarm needs more calls": End(
        lambda b: {
            "task": "What is six times seven?",
            "nodes": [
                answer("42"),
                {"id": "crew", "kind": "swarm", "model": "scripted", "workers": ["scripted"] * 2},
            ],
            "edges": [{"from": "answer", "to": "crew"}],
            "limits": {"calls": 3},
        },
        "The limit of 3 agent calls is too low: crew can make 4 agent calls and 2 are left.",
        "It stopped at the crew step.",
        "Raise that limit to at least 5, then resume to go on from there.",
        "Nothing has changed: the limit is still 3 agent calls. Raise it to at least 5 to go on.",
        state="out of budget",
    ),
    "more dollars than the limit": End(
        lambda b: b.priced(cost=5.3, usd=5),
        "The limit of $5 was exceeded.",
        "It stopped at the gate step.",
        "Raise that limit to at least $5.31, then resume to go on from there.",
        "Nothing has changed: the limit is still $5. Raise it to at least $5.31 to go on.",
        state="out of budget",
    ),
    "a model without a price": End(
        lambda b: b.priced(cost=0, usd=5, model="codex"),
        "Unknown cost for codex:default. No call made under the dollar limit.",
        "It stopped before the first step.",
        "Start again without a dollar limit, or with a model that Stage can price.",
        "Nothing has changed: Stage has no price for this model, so Resume would stop again.",
        state="out of budget",
    ),
    "an answer is refused": End(
        lambda b: asked("41", verdict='{"approved": false, "findings": ["That is not right"]}'),
        "The gate step refused the answer: That is not right.",
        "It stopped at the gate step.",
        SETTLE,
    ),
    "an answer fails its command": End(
        lambda b: asked("41", IS_42),
        "The gate command fails (exit 1).",
        "It stopped at the gate step.",
        resume=f"{SAME} gate again.",
    ),
}
for who, text, start, merged, part in (
    ("team", GOAL, 0, " after the parts were merged", " of part core"),
    ("single", SINGLE, 2, "", ""),
):

    def plan(
        text: str = text, start: int = start, claude: str = "", **agents: Any
    ) -> Callable[[Bench], dict[str, Any]]:
        return lambda bench: bench.guided(text, start=start, claude=claude, **agents)

    CASES |= {
        f"{who}: a repair fixes nothing": End(
            plan(repair=1),
            RED,
            f"It stopped at the tests step{merged}, on commit ",
            resume=f"{SAME} tests again on the same commit ",
        ),
        f"{who}: the reviewer refuses": End(
            plan(initial=2, reject=True, extra=AGAIN, start=2),
            "The reviewer refused the change after the approved repair: Correct the calculation.",
            f"It stopped at the review step{merged}, on commit ",
            SETTLE,
        ),
        f"{who}: the recovery planner is blocked": End(
            plan(recovery=RESERVED),
            "Recovery planner reported: This file is reserved.",
            f"It stopped at the recover step{merged}.",
            DECIDE,
        ),
        f"{who}: the builder crashes": End(
            plan(codex='print("boom", file=sys.stderr); sys.exit(3)'),
            "Codex exited with code 3: boom.",
            f"It stopped at the build step{part}.",
            TRY_AGENT,
        ),
        f"{who}: signed out": End(
            plan(claude=SIGNED_OUT),
            "Claude Code sign-in failed.",
            "It stopped at the plan step, before building.",
            "Use claude auth login to sign in again.",
            "Resume goes on from the plan step.",
            same=False,
        ),
        f"{who}: no allowance": End(
            plan(claude=NO_ALLOWANCE),
            "Claude usage limit reached.",
            "It stopped at the plan step.",
            "Resume after the allowance resets.",
            "Resume goes on from the plan step.",
            same=False,
            state="out of budget",
        ),
    }


def test_a_name_in_the_cause_never_chooses_the_next_step() -> None:
    for name in ("tests/test_environment.py::test_it", "test_environment (tests.test_env.Case)"):
        assert ending.stop(f"1 test still fails ({name})", "Here.")["next"] == NEW_PLAN
    assert ending.stop("the environment is broken", "Here.")["next"] == (
        "Fix the test environment, then start again."
    )


@pytest.fixture
def bench(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Bench:
    return Bench(repo, tmp_path, monkeypatch)


def dispatched(result: dict[str, Any]) -> int:
    return sum(event["kind"] == "agent_started" for event in events(result))


def summary_of(tmp_path: Path, name: str) -> dict[str, Any]:
    found = History(tmp_path / "runs").get(name)
    assert found
    return found


@pytest.mark.parametrize("name", CASES)
def test_the_last_line_says_what_where_and_next_and_resume_tells_the_truth(
    name: str, bench: Bench, tmp_path: Path, capsys: Any
) -> None:
    case = CASES[name]
    code, result = go(tmp_path, capsys, case.make(bench))
    assert code != 0 and result["state"] == case.state, result["reason"]
    stop = result["stop"]
    assert list(stop) == ["what", "where", "next"]
    assert (stop["what"], stop["next"]) == (case.what, case.next)
    assert stop["where"].startswith(case.where)
    assert result["final"] == f"{stop['what']} {stop['where']} {stop['next']}"
    assert "original revision" not in result["final"]
    # The page and a later question read the same words.
    summary = summary_of(tmp_path, Path(result["run_dir"]).name)
    assert summary["stop"] == stop and summary["resumable"] is bool(case.resume)
    if not case.resume:
        assert "resume" not in summary
        return
    assert summary["resume"]["say"].startswith(case.resume)
    assert summary["resume"]["same"] is case.same
    before = dispatched(result)
    _, after = resume(tmp_path, capsys, result["run_dir"])
    assert (dispatched(after) == before) is case.same, summary["resume"]["say"]
    if case.same and case.state == "failed" and "limit" not in summary["resume"]:
        assert after["stop"] == stop


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The commands that Stage would run to carry a run on. None of them really starts."""
    commands: list[list[str]] = []

    def spawn(argv: list[str], log: Path) -> Any:
        commands.append(argv)
        return SimpleNamespace(pid=1, poll=lambda: 0)

    monkeypatch.setattr(launch, "spawn", spawn)
    return commands


def test_raising_the_limit_that_stopped_a_run_lets_it_finish(
    bench: Bench, tmp_path: Path, capsys: Any, started: list[list[str]]
) -> None:
    _, result = go(tmp_path, capsys, bench.guided(GOAL, calls=5))
    folder = Path(result["run_dir"])
    # Stage refuses to start a run again when that would only repeat the same stop.
    for limits in ({}, {"calls": 5}, {"minutes": 90}):
        with pytest.raises(ArenaError, match="the limit is still 5 agent calls. Raise it to at le"):
            launch.resume(tmp_path / "runs", folder, limits)
    assert not started
    launch.resume(tmp_path / "runs", folder, {"calls": 6})
    assert started[0][-5:-3] == ["--limit", "calls=6"]
    code, after = resume(tmp_path, capsys, str(folder), "--limit", "calls=6")
    assert code == 0 and after["state"] == "passed", after["reason"]


@pytest.mark.parametrize("at", ["baseline", "plan", "build"])
def test_what_the_runs_minutes_cut_off_starts_again_once_they_are_raised(
    at: str, bench: Bench, tmp_path: Path, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A go ends just before the run's limit does. Its lost result must not end the next one."""
    spec = bench.guided(SINGLE, start=2)
    spec["limits"]["minutes"] = 1
    hang, clock = tmp_path / "hang", {"now": 0.0, "skip": 0.0}
    hang.touch()
    if at != "baseline":
        agent = tmp_path / "bin" / ("claude" if at == "plan" else "codex")
        first, rest = agent.read_text().split("\n", 1)
        half = 'open("half.py", "w").write("unfinished")' if at == "build" else "pass"
        wait = f"if os.path.exists({str(hang)!r}) and '--help' not in sys.argv:"
        agent.write_text(f"{first}\nimport os, sys, time\n{wait}\n {half}\n time.sleep(30)\n{rest}")
    elapsed = flow.Engine._elapsed
    agent_run, check_run = flow.run_agent, flow.capture_baseline

    def now(engine: Any) -> float:
        clock["now"] = elapsed(engine)
        return clock["now"] + clock["skip"]

    def almost_over(run: Callable[..., Any], *args: Any, **more: Any) -> Any:
        """The last seconds of the run's minute, whatever came before them took."""
        began = time.monotonic()
        result = run(*args, **more)
        clock["skip"] = 59.3 - clock["now"] - (time.monotonic() - began)
        return result

    def agent_go(asked: Any, *args: Any, **more: Any) -> Any:
        if at not in asked.agent_id:
            return agent_run(asked, *args, **more)
        return almost_over(agent_run, replace(asked, timeout_seconds=1), *args, **more)

    def check_go(*args: Any, **more: Any) -> Any:
        return almost_over(check_run, *args, **{**more, "timeout": 0.01})

    with monkeypatch.context() as patch:
        patch.setattr(flow.Engine, "_elapsed", now)
        patch.setattr(flow, "run_agent", agent_go)
        if at == "baseline":
            patch.setattr(flow, "capture_baseline", check_go)
        _, result = go(tmp_path, capsys, spec)
    assert result["state"] == "out of budget" and result["resumable"], result["reason"]
    assert result["stop"]["what"] == "The limit of 1 minutes was reached."
    named = "tests" if at == "baseline" else at
    assert result["stop"]["where"].startswith(f"It stopped at the {named} step")
    assert result["stop"]["next"] == RAISE
    hang.unlink()
    code, after = resume(tmp_path, capsys, result["run_dir"], "--limit", "minutes=2")
    assert code == 0 and after["state"] == "passed", after["reason"]
    # The result holds nothing that the first builder left unfinished, and it can be accepted.
    changed = sh(bench.repo, "diff", "--name-only", "HEAD", after["branch"]).split()
    assert changed == ["core.py"]
    command = ["accept", result["run_dir"], "--revision", after["revision"]]
    assert cli.main([*command, "--approve-path", "core.py"]) == 0


@pytest.mark.parametrize("how", ["stop", "pause", "crash"])
def test_an_interrupted_run_goes_on_from_the_step_it_names(
    how: str, bench: Bench, tmp_path: Path, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "runs/interrupted"
    folder.mkdir(parents=True)
    checked = flow.validate(bench.guided(GOAL))
    base = sh(bench.repo, "rev-parse", "HEAD").strip()

    def listen(event: dict[str, Any]) -> None:
        if event["kind"] == "agent_started" and event.get("step") == "repair":
            (request_stop if how == "stop" else request_pause)(folder)

    commit = flow.Engine._commit

    def lost(engine: Any, walker: Any, node: Any, *rest: Any) -> Any:
        if node.id == "repair":
            raise RuntimeError("the worker was lost")
        return commit(engine, walker, node, *rest)

    if how == "crash":
        monkeypatch.setattr(flow.Engine, "_commit", lost)
        with pytest.raises(RuntimeError, match="the worker was lost"):
            flow.execute(checked, folder, repo=bench.repo, base=base)
        monkeypatch.setattr(flow.Engine, "_commit", commit)
    else:
        flow.execute(checked, folder, repo=bench.repo, base=base, listener=listen)
    summary = summary_of(tmp_path, folder.name)
    assert summary["resumable"] and summary["resume"]["same"] is False
    if how == "pause":  # his own pause needs no explanation
        assert "stop" not in summary
    else:
        cause = "The worker ended without recording a result."
        assert summary["stop"] == {
            "what": cause if how == "crash" else "The run was stopped before it finished.",
            "where": "It stopped at the repair step"
            + ("." if how == "crash" else " after the parts were merged."),
            "next": "Resume to go on from there.",
        }
    code, after = resume(tmp_path, capsys, str(folder))
    assert code == 0 and after["state"] == "passed", after["reason"]


def test_runs_from_before_this_wording_are_still_explained(
    bench: Bench, tmp_path: Path, capsys: Any
) -> None:
    """An older record has neither ``stop`` nor ``resume``. Its history words them the same way."""
    _, result = go(tmp_path, capsys, bench.guided(GOAL, repair=1))
    folder = Path(result["run_dir"])
    log = [json.loads(line) for line in (folder / "events.jsonl").read_text().splitlines()]
    for key in ("stop", "resume"):
        del log[-1][key]
    (folder / "events.jsonl").write_text("".join(json.dumps(event) + "\n" for event in log))
    summary = summary_of(tmp_path, folder.name)
    assert summary["stop"]["what"].startswith("1 test still fails")
    assert summary["stop"]["where"] == "It stopped at the tests step."
    assert summary["stop"]["next"] == NEW_PLAN
    assert summary["resume"]["same"] is True
    assert summary["resume"]["say"].startswith(SAME.partition(" Resume")[0])


@pytest.mark.parametrize("how", ["limit", "stop"])
def test_an_older_run_that_can_go_on_says_so(
    how: str, bench: Bench, tmp_path: Path, capsys: Any
) -> None:
    folder = tmp_path / "runs/older"
    folder.mkdir(parents=True)
    checked = flow.validate(bench.guided(GOAL, calls=2 if how == "limit" else 0))

    def listen(event: dict[str, Any]) -> None:
        if how == "stop" and event["kind"] == "agent_started":
            request_stop(folder)

    base = sh(bench.repo, "rev-parse", "HEAD").strip()
    flow.execute(checked, folder, repo=bench.repo, base=base, listener=listen)
    log = [json.loads(line) for line in (folder / "events.jsonl").read_text().splitlines()]
    del log[-1]["stop"], log[-1]["resume"]
    (folder / "events.jsonl").write_text("".join(json.dumps(event) + "\n" for event in log))
    summary = summary_of(tmp_path, folder.name)
    assert summary["resumable"]
    assert summary["stop"]["next"] == (RAISE if how == "limit" else "Resume to go on from there.")


@pytest.mark.parametrize("half", [False, True])
def test_a_call_that_the_dollar_limit_ended_is_made_again_once_it_is_raised(
    half: bool, bench: Bench, tmp_path: Path, capsys: Any
) -> None:
    """Claude Code ends a call by itself at the limit, perhaps with a file half-written."""
    _, result = go(tmp_path, capsys, bench.alone(paid(BUDGET, half=half)))
    assert result["stop"]["what"] == "The limit of $2 was exceeded."
    assert result["stop"]["next"] == (
        "Raise that limit to at least $2.04, then resume to go on from there."
    )
    code, after = resume(tmp_path, capsys, result["run_dir"], "--limit", "usd=9")
    assert code == 0 and after["state"] == "passed", after["reason"]
    assert after["calls"] == 3 and after["cost_usd"] == "2.04"
    assert sh(bench.repo, "show", after["branch"] + ":core.py") == "def value(): return 2\n"


@pytest.mark.parametrize("half", [False, True])
def test_a_crash_on_the_last_allowed_call_blames_the_limit_only_if_that_helps(
    half: bool, bench: Bench, tmp_path: Path, capsys: Any
) -> None:
    write = '(work / "core.py").write_text("def value(): retur"); ' if half else ""
    codex = f"""
seen, planning = work.parent / "seen", "You are planning a change" in prompt
if not planning and not seen.exists():
    seen.touch(); {write}{BOOM}
if not planning:
    (work / "core.py").write_text("def value(): return 2\\n")
"""
    text = SINGLE + " Limit to two calls."
    spec = bench.guided(text, codex=codex, models=["codex:gpt-6.3-astra"])
    _, result = go(tmp_path, capsys, spec)
    if half:  # nobody may write over what it left, so a higher limit would change nothing
        assert result["stop"]["what"].startswith("Codex exited with code 3: boom. Partial work")
        assert result["stop"]["next"] == TRY_AGENT and not result["resumable"]
        return
    assert result["stop"]["what"] == "The limit of 2 agent calls was reached."
    code, after = resume(tmp_path, capsys, result["run_dir"], "--limit", "calls=3")
    assert code == 0 and after["state"] == "passed", after["reason"]


def test_an_interrupted_call_under_a_dollar_limit_says_why_the_run_cannot_go_on(
    bench: Bench, tmp_path: Path, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = bench.alone(paid("time.sleep(30)"))
    spec["limits"]["minutes"] = 1
    elapsed = flow.Engine._elapsed
    monkeypatch.setattr(flow.Engine, "_elapsed", lambda engine: elapsed(engine) + 56)
    _, result = go(tmp_path, capsys, spec)
    assert result["stop"] == {
        "what": "The limit of 1 minutes was reached.",
        "where": "It stopped at the build step.",
        "next": ending.UNPRICED,
    }
    assert not result["resumable"] and result["cost_usd"] is None


def test_stopping_the_builder_under_a_dollar_limit_says_why_the_run_cannot_go_on(
    bench: Bench, tmp_path: Path
) -> None:
    folder = tmp_path / "runs/stopped"
    folder.mkdir(parents=True)

    def listen(event: dict[str, Any]) -> None:
        if event["kind"] == "agent_started" and event.get("step") == "build":
            threading.Timer(1, lambda: post(folder, "stop", "b1")).start()

    spec = flow.validate(bench.alone(paid("time.sleep(30)")))
    base = sh(bench.repo, "rev-parse", "HEAD").strip()
    result = flow.execute(spec, folder, repo=bench.repo, base=base, listener=listen)
    assert result["stop"]["next"] == ending.UNPRICED and not result["resumable"], result["stop"]


@pytest.mark.parametrize("how", ["calls", "minutes", "quota", "pause", "stop"])
def test_a_part_that_already_failed_is_named_and_never_offered_again(
    how: str, bench: Bench, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One part breaks down. Then a limit or the owner ends the other one, which is fine."""
    refused = (
        'print(json.dumps({"type": "error", "message": "You\'ve hit your limit"})); sys.exit(1)'
    )
    other = {"quota": f"time.sleep(1); {refused}", "minutes": "time.sleep(30)"}.get(
        how, "time.sleep(3)"
    )
    crash = f"""
if "Fix the calculation" in prompt.split("## Your part")[1]: {BOOM}
{other}
(work / "client.py").write_text("from core import value\\n")
"""
    spec = bench.guided(GOAL, calls=2 if how == "calls" else 0, codex=crash, plan=APART)
    if how == "minutes":
        spec["limits"]["minutes"] = 1
        elapsed = flow.Engine._elapsed
        monkeypatch.setattr(flow.Engine, "_elapsed", lambda engine: elapsed(engine) + 54)
    dispatch = flow.Engine._dispatch

    def in_turn(engine: Any, walker: Any, *rest: Any) -> Any:
        while how == "calls" and walker.lane == "b2" and engine.spent["calls"] < 2:
            time.sleep(0.01)  # the part that breaks down takes the last call
        return dispatch(engine, walker, *rest)

    monkeypatch.setattr(flow.Engine, "_dispatch", in_turn)
    folder = tmp_path / "runs/one-part"
    folder.mkdir(parents=True)

    def listen(event: dict[str, Any]) -> None:
        if how in ("pause", "stop") and event["kind"] == "step_finished" and event["lane"] == "b1":
            (request_stop if how == "stop" else request_pause)(folder)

    base = sh(bench.repo, "rev-parse", "HEAD").strip()
    result = flow.execute(flow.validate(spec), folder, repo=bench.repo, base=base, listener=listen)
    mine = "The run was stopped before it finished, and part core had already failed: "
    assert result["state"] == ("stopped" if how == "stop" else "failed"), result["reason"]
    assert result["stop"] == {
        "what": (mine if how == "stop" else "") + "Codex exited with code 3: boom.",
        "where": "It stopped at the build step of part core.",
        "next": TRY_AGENT,
    }
    assert not result["resumable"] and not result["paused"]


@pytest.mark.parametrize("takes", [1, 2])
def test_stopping_one_builder_offers_to_go_on_with_it(
    takes: int, bench: Bench, tmp_path: Path, capsys: Any
) -> None:
    each = """time.sleep(3)
mine = "Fix the calculation" in prompt.split("## Your part")[1]
wrote = "def value(): return 2\\n" if mine else "from core import value\\n"
(work / ("core.py" if mine else "client.py")).write_text(wrote)
"""
    spec = bench.guided(GOAL, codex=each, plan=APART)
    folder = tmp_path / "runs/one-stopped"
    folder.mkdir(parents=True)

    def listen(event: dict[str, Any]) -> None:
        if event["kind"] == "agent_started" and event["agent"] == "b1.build-1":
            for lane in ("b1", "b2")[:takes]:
                post(folder, "stop", lane)

    base = sh(bench.repo, "rev-parse", "HEAD").strip()
    result = flow.execute(flow.validate(spec), folder, repo=bench.repo, base=base, listener=listen)
    assert result["resumable"] and result["stop"]["next"] == "Resume to go on from there."
    code, after = resume(tmp_path, capsys, str(folder))
    assert code == 0 and after["state"] == "passed", after["reason"]


@pytest.mark.parametrize("how", ["minutes", "stop", "calls"])
def test_work_that_passed_everything_is_named_when_the_run_ends_before_delivery(
    how: str, bench: Bench, tmp_path: Path, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two attempts at the same work. The first passes. The second is still building."""
    crash = "sys.exit(1)" if how == "calls" else "time.sleep(30)"
    install_codex(
        bench.tmp,
        bench.patch,
        f'if "b2" in Path(work).parts: time.sleep(3); {crash}\n'
        '(work / "answer.txt").write_text("right")',
    )
    spec = {**build_spec(bench.repo, takes=2), "limits": {"retries": 1}}
    if how == "calls":
        spec["limits"]["calls"] = 4
    clock = {"skip": 0.0}
    elapsed = flow.Engine._elapsed
    folder = tmp_path / "runs/ready"
    folder.mkdir(parents=True)

    def listen(event: dict[str, Any]) -> None:
        if event["kind"] == "step_finished" and event["step"] == "review":
            threading.Timer(1, lambda: request_stop(folder)).start() if how == "stop" else None

    if how == "minutes":
        spec["limits"]["minutes"] = 1
        clock["skip"] = 53
    base = sh(bench.repo, "rev-parse", "HEAD").strip()
    with monkeypatch.context() as patch:
        patch.setattr(flow.Engine, "_elapsed", lambda engine: elapsed(engine) + clock["skip"])
        result = flow.execute(
            flow.validate(spec), folder, repo=bench.repo, base=base, listener=listen
        )
    cause = {
        "minutes": "The limit of 1 minutes was reached",
        "stop": "The run was stopped before it finished",
        "calls": "The limit of 4 agent calls was reached",
    }[how]
    stop = result["stop"]
    assert stop["what"] == f"{cause}. Attempt 1 passed tests and review but was not delivered."
    assert stop["where"].startswith("It stopped at the deliver step of attempt 1, on commit ")
    assert stop["next"] == ("Raise that limit, then resume" if how == "minutes" else "Resume") + (
        " to deliver it."
    )
    assert result["gates"] == {"tests": "pass", "review": "pass"}
    if how != "minutes":
        assert result["resume"]["say"] == "Resume delivers attempt 1. No agent starts."
    before = dispatched(result)
    extra = ["--limit", "minutes=9"] if how == "minutes" else []
    code, after = resume(tmp_path, capsys, str(folder), *extra)
    assert code == 0 and after["winner"] == "b1", after["reason"]
    assert dispatched(after) == before


@pytest.mark.parametrize("after", ["nothing", "his own commit"])
def test_a_stopped_builder_that_had_committed_by_itself_starts_that_step_again(
    after: str, bench: Bench, tmp_path: Path, capsys: Any
) -> None:
    """The unfinished commit is left out. A commit that the owner added is never thrown away."""
    codex = f"""
import subprocess
if "You are planning a change" not in prompt and not os.path.exists({str(tmp_path / "hung")!r}):
    os.mkdir({str(tmp_path / "hung")!r})
    (work / "core.py").write_text("def value(): return 1\\n")
    (work / "half.py").write_text("unfinished\\n")
    subprocess.run(["git", "-C", str(work), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(work), "commit", "-qm", "work in progress"], check=True)
    time.sleep(30)
if "You are planning a change" not in prompt:
    (work / "core.py").write_text("def value(): return 2\\n")
"""
    spec = bench.guided(SINGLE, codex=codex)
    folder = tmp_path / "runs/committed"
    folder.mkdir(parents=True)

    def listen(event: dict[str, Any]) -> None:
        if event["kind"] == "agent_started" and event.get("step") == "build":
            threading.Timer(2, lambda: request_stop(folder)).start()

    base = sh(bench.repo, "rev-parse", "HEAD").strip()
    result = flow.execute(flow.validate(spec), folder, repo=bench.repo, base=base, listener=listen)
    assert result["resumable"] and result["stop"]["next"] == "Resume to go on from there."
    branch = result["lanes"][0]["branch"]
    left = sh(bench.repo, "rev-parse", branch).strip()
    assert left != base
    if after == "his own commit":
        tree = sh(bench.repo, "rev-parse", f"{branch}^{{tree}}").strip()
        mine = sh(bench.repo, "commit-tree", tree, "-p", left, "-m", "Mine").strip()
        sh(bench.repo, "update-ref", f"refs/heads/{branch}", mine)
        command = ["flow", "--resume", str(folder), "--out", str(tmp_path / "runs")]
        assert cli.main(command) != 0
        assert "The recorded candidate for b1 changed or is missing." in capsys.readouterr().err
        assert sh(bench.repo, "rev-parse", branch).strip() == mine
        return
    code, done = resume(tmp_path, capsys, str(folder))
    assert code == 0 and done["state"] == "passed", done["reason"]
    assert sh(bench.repo, "diff", "--name-only", base, done["branch"]).split() == ["core.py"]
    notes = [e["message"] for e in events(done) if e["kind"] == "note"]
    kept = f"{branch}-left-{left[:8]}"
    assert any("starts again without it" in note and kept in note for note in notes)
    assert sh(bench.repo, "rev-parse", kept).strip() == left  # nothing is thrown away


def test_a_stop_that_lands_as_the_builder_finishes_can_be_resumed(
    bench: Bench, tmp_path: Path, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first build is committed but its step is not over. It must not count as a repair."""
    folder = tmp_path / "runs/late-stop"
    folder.mkdir(parents=True)
    spec, commit = bench.guided(SINGLE, start=2), flow.Engine._commit

    def then_stop(engine: Any, walker: Any, node: Any, *rest: Any) -> Any:
        changed = commit(engine, walker, node, *rest)
        request_stop(folder)
        while not engine._stopping(walker):
            time.sleep(0.01)
        return changed

    base = sh(bench.repo, "rev-parse", "HEAD").strip()
    with monkeypatch.context() as patch:
        patch.setattr(flow.Engine, "_commit", then_stop)
        result = flow.execute(flow.validate(spec), folder, repo=bench.repo, base=base)
    assert result["state"] == "stopped" and result["resumable"]
    code, after = resume(tmp_path, capsys, str(folder))
    assert code == 0 and after["state"] == "passed", after["reason"]


def test_a_builder_that_its_allowance_cut_off_starts_again_without_what_it_left(
    bench: Bench, tmp_path: Path, capsys: Any
) -> None:
    refused = (
        'print(json.dumps({"type": "error", "message": "You\'ve hit your usage limit"})); '
        "sys.exit(1)"
    )
    codex = f"""
seen = work.parent / "seen"
if not seen.exists():
    seen.touch()
    (work / "core.py").write_text("def value(): retur")
    (work / "half.py").write_text("unfinished")
    {refused}
(work / "core.py").write_text("def value(): return 2\\n")
"""
    _, result = go(tmp_path, capsys, bench.guided(SINGLE, codex=codex))
    assert result["stop"] == {
        "what": "Codex usage limit reached.",
        "where": "It stopped at the build step.",
        "next": "Resume after the allowance resets.",
    }
    code, after = resume(tmp_path, capsys, result["run_dir"])
    assert code == 0 and after["state"] == "passed", after["reason"]
    assert sh(bench.repo, "diff", "--name-only", "HEAD", after["branch"]).split() == ["core.py"]
    assert sh(bench.repo, "show", after["branch"] + ":core.py") == "def value(): return 2\n"


def test_the_part_that_failed_is_named_and_not_the_one_that_waited_for_it(
    bench: Bench, tmp_path: Path, capsys: Any
) -> None:
    """The plan lists a part before the one that it needs."""
    plan = {**PLAN, "parts": PLAN["parts"][::-1]}
    _, result = go(tmp_path, capsys, bench.guided(GOAL, codex=BOOM, plan=plan))
    assert result["stop"] == {
        "what": "Codex exited with code 3: boom.",
        "where": "It stopped at the build step of part core.",
        "next": TRY_AGENT,
    }


@pytest.mark.parametrize(
    ("said", "cause"),
    [
        ("Not logged in · Please run /login", "Claude Code sign-in failed"),
        ("You've hit your limit · resets 3am", "Claude usage limit reached"),
    ],
)
def test_a_finished_attempt_is_delivered_although_the_other_agent_was_refused(
    said: str, cause: str, bench: Bench, tmp_path: Path, capsys: Any
) -> None:
    """Codex makes the first attempt and it passes. Claude, which makes the second, may not run."""
    install_codex(bench.tmp, bench.patch, '(work / "answer.txt").write_text("right")')
    reply = {"type": "result", "result": said, "is_error": True, "subtype": "error"}
    claude = bench.tmp / "bin/claude"
    claude.write_text(
        f"#!{PY}\nimport json, sys, time\n"
        'if "--help" in sys.argv:\n    print("--model"); sys.exit()\n'
        f"time.sleep(3)\nprint(json.dumps({reply!r}))\n"
    )
    claude.chmod(0o700)
    spec = build_spec(bench.repo, takes=2)
    next(n for n in spec["nodes"] if n["kind"] == "build")["models"] = ["codex", "claude"]
    _, result = go(tmp_path, capsys, spec)
    assert result["stop"]["what"] == (
        f"{cause}. Attempt 1 passed tests and review but was not delivered."
    )
    assert result["stop"]["next"] == "Resume to deliver it." and result["resumable"]
    before = dispatched(result)
    code, after = resume(tmp_path, capsys, result["run_dir"])
    assert code == 0 and after["winner"] == "b1", after["reason"]
    assert dispatched(after) == before


def test_an_unusable_plan_is_the_cause_even_when_a_limit_is_used_up_as_well(
    bench: Bench, tmp_path: Path, capsys: Any
) -> None:
    """No try is left, so a higher limit would not help."""
    _, result = go(tmp_path, capsys, bench.guided(GOAL, calls=1, claude=paid("pass")))
    assert result["stop"]["what"].startswith("The plan could not be used.")
    assert result["stop"]["where"] == "It stopped at the plan step, before building."
    assert result["stop"]["next"] == NEW_PLAN and not result["resumable"]


@pytest.mark.parametrize("lost", ["the time", "the cost"])
def test_a_lost_research_session_never_offers_what_it_cannot_do(lost: str) -> None:
    """Its limits are fixed and it has no plan."""
    saved = {
        "spec": {"limits": {"minutes": 5, "usd": "1"}, "research": {}},
        "spent": {"seconds": 1.0, "pending": int(lost == "the cost"), "unpriced": 0},
        "updated": time.time() - (600 if lost == "the time" else 0),
    }
    assert ending.cut_short(saved) == {"same": True, "never": True, "say": "Start a new session."}


def test_research_that_was_stopped_in_its_challenge_round_can_be_finished(
    bench: Bench, tmp_path: Path, capsys: Any
) -> None:
    """The challenge that was cut off is made again. That is still one answer each."""
    install_codex(
        bench.tmp,
        bench.patch,
        f"""
if "## Peers' frozen first reports" in prompt:
    reply = "I stand by my finding."
    try:
        os.mkdir({str(tmp_path / "hung")!r})
        time.sleep(30)
    except FileExistsError:
        pass
elif "## Bounded peer challenges" in prompt:
    reply = "## Evidence\\nThe logs.\\n## Agreement\\nThe disk.\\n## Dissent\\nNone."
else:
    reply = f"The disk is slow. Report {{os.getpid()}}"
""",
    )
    crew = {"kind": "swarm", "model": "codex", "workers": ["codex"] * 3, "protocol": "independent"}
    spec = {"task": "Why is our cache slow?", "nodes": [{"id": "research", **crew}]}
    folder, asked = tmp_path / "runs/research", []
    folder.mkdir(parents=True)

    def listen(event: dict[str, Any]) -> None:
        if event["kind"] == "agent_started" and event["agent"].endswith(":challenge"):
            asked.append(event["agent"])
            if len(asked) == 3:
                threading.Timer(1.5, lambda: request_stop(folder)).start()

    result = flow.execute(flow.validate(spec), folder, repo=None, base="", listener=listen)
    assert result["stop"]["next"] == "Resume to go on from there." and result["calls"] == 6
    _, after = resume(tmp_path, capsys, str(folder))
    assert after["state"] == "unverified" and after["calls"] == 8, after["reason"]
    assert "The disk." in (folder / "answer.md").read_text()


def test_a_dollar_limit_must_cover_what_was_already_spent(
    bench: Bench, tmp_path: Path, capsys: Any, started: list[list[str]]
) -> None:
    _, result = go(tmp_path, capsys, bench.priced(cost=5.3, usd=5))
    folder = Path(result["run_dir"])
    with pytest.raises(ArenaError, match=r"the limit is still \$5. Raise it to at least \$5.31"):
        launch.resume(tmp_path / "runs", folder, {"usd": "5.1"})
    assert not started
    launch.resume(tmp_path / "runs", folder, {"usd": "5.31"})
    assert "usd=5.31" in started[0]


def test_every_limit_that_is_used_up_has_to_be_raised(
    bench: Bench, tmp_path: Path, capsys: Any, started: list[list[str]]
) -> None:
    _, result = go(tmp_path, capsys, bench.looped(repairs=1, cycles=1, calls=3))
    folder = Path(result["run_dir"])
    for limits in ({}, {"calls": 5}, {"cycles": 2}, {"calls": 4, "cycles": 2}):
        with pytest.raises(ArenaError, match="Raise them to at least 5 and 2 to go on"):
            launch.resume(tmp_path / "runs", folder, limits)
    assert not started
    launch.resume(tmp_path / "runs", folder, {"calls": 5, "cycles": 2})
    before = dispatched(result)
    _, after = resume(tmp_path, capsys, str(folder), "--limit", "calls=5", "--limit", "cycles=2")
    assert dispatched(after) > before


@pytest.mark.parametrize("how", ["dollars", "minutes", "plain"])
def test_a_lost_worker_never_promises_a_resume_that_stops_at_once(
    how: str,
    bench: Bench,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    started: list[list[str]],
) -> None:
    """The worker dies during a call. Hours later the owner opens the page."""

    class Killed(BaseException):
        pass

    def lost(asked: Any, *args: Any, **more: Any) -> Any:
        if "build" in asked.agent_id:
            raise Killed
        return run_agent(asked, *args, **more)

    run_agent, settle = flow.run_agent, flow.Engine._settle
    spec = bench.alone(paid("pass"), " Spend at most $2." if how == "dollars" else "")
    folder = tmp_path / "runs/20261222T000000Z-flow-aaaaaa"
    folder.mkdir(parents=True)
    base = sh(bench.repo, "rev-parse", "HEAD").strip()
    with monkeypatch.context() as patch:
        patch.setattr(flow, "run_agent", lost)
        patch.setattr(
            flow.Engine, "_settle", lambda e, key, got: settle(e, key, got) if got else None
        )
        with pytest.raises(Killed):
            flow.execute(flow.validate(spec), folder, repo=bench.repo, base=base)
    now = time.time
    if how == "minutes":
        monkeypatch.setattr(time, "time", lambda: now() + 8 * 3600)
    summary = summary_of(tmp_path, folder.name)
    assert summary["state"] == "interrupted"
    assert summary["stop"]["what"] == "The worker ended without recording a result."
    if how == "plain":
        assert summary["resumable"] and summary["resume"]["same"] is False
        launch.resume(tmp_path / "runs", folder)
        return
    if how == "dollars":
        assert not summary["resumable"] and summary["stop"]["next"] == ending.UNPRICED
        needed = "the cost of the interrupted call is not known"
    else:
        assert summary["resume"]["limit"] == "minutes" and summary["resume"]["least"] > 480
        assert summary["stop"]["next"].startswith("Raise that limit to at least 48")
        needed = "the limit is still 90 minutes. Raise it to at least 48"
    with pytest.raises(ArenaError, match=needed):
        launch.resume(tmp_path / "runs", folder)
    assert not started


def test_a_new_plan_repeats_the_request_from_the_current_commit(
    bench: Bench, tmp_path: Path, capsys: Any
) -> None:
    """The next useful step after a stop. Permission that was given for one run is not repeated."""
    _, result = go(tmp_path, capsys, bench.guided(SINGLE, start=2, repair=1))
    (bench.repo / "notes.md").write_text("Something changed since.\n")
    sh(bench.repo, "add", "-A")
    sh(bench.repo, "commit", "-qm", "Something changed since")
    name = Path(result["run_dir"]).name

    def again(selected: str = name) -> dict[str, Any]:
        return intent.resolve(
            tmp_path / "runs",
            {
                "text": "Open a new plan",
                "from_failure": "again",
                "conversational": True,
                "room": {"kind": "run", "name": selected},
                "selected_run": selected,
                "models": ["claude:sonnet", "codex:gpt-6.3-astra"],
            },
        )

    fresh = again()
    assert fresh["intent"] == "engineering" and fresh["spec"]["task"] == SINGLE
    assert fresh["checked"]["repo_head"] == sh(bench.repo, "rev-parse", "HEAD").strip()
    assert again("no-such-run")["intent"] == "clarify"


def test_builds_questions_and_swarms_end_the_same_way(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    def last(*argv: str) -> dict[str, str]:
        assert cli.main([*argv, "--out", str(tmp_path / "runs"), "--json"]) != 0
        folder = Path(json.loads(capsys.readouterr().out)["run_dir"])
        end = list(read_events(folder / "events.jsonl"))[-1]
        assert end["kind"] == "run_finished" and end["final"] == ending.message(end["stop"])
        stop: dict[str, str] = end["stop"]
        return stop

    install_codex(tmp_path, monkeypatch, '(work / "answer.txt").write_text("wrong " * len(prompt))')
    check = f"right={PY} -c \"import sys; sys.exit(open('answer.txt').read() != 'right')\""
    stop = last("build", "Write it.", "--repo", str(repo), "--check", check, "--rounds", "2")
    assert "right" in stop["what"] and "after 2 round(s)" in stop["what"]
    assert stop["where"].startswith("It stopped in round 2 of 2, on branch ")
    assert stop["next"] == "Start again, or finish the rest yourself."
    (tmp_path / "bin/codex").write_text(f"#!{PY}\nimport sys\nsys.exit('boom')\n")
    assert last("ask", "What is six times seven?", "--agent", "codex:x") == {
        "what": "codex-1 did not answer: Codex exited with code 1: boom.",
        "where": "It stopped while codex-1 was answering.",
        "next": TRY_AGENT,
    }
    swarm = ("swarm", "What is six times seven?", "--layers", "1", "--models", "scripted")
    assert last(*swarm, "--check", f"right={PY} -c 'raise SystemExit(1)'") == {
        "what": "The right check did not pass.",
        "where": "It stopped at the checks, after the answer was written.",
        "next": "Read the answer and what the check printed, then ask again.",
    }
