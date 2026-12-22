"""How a run ends: what stopped it, where, and what to do next, always in that order.

Each case ends a real run with offline stand-ins and reads its last words. It then resumes the
run with nothing changed and compares what Resume said with what really happened.
"""

# ruff: noqa: F811 (shared fixtures are injected by name)
from __future__ import annotations

import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from agent_arena import cli, ending, flow, intent, launch
from agent_arena.errors import ArenaError
from agent_arena.events import read_events
from agent_arena.history import History
from agent_arena.runs import request_pause, request_stop

from .test_flow import (  # noqa: F401
    IS_42,
    PY,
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
from .test_team_recovery import GOAL, SINGLE, propose, sample, team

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
        **agents: Any,
    ) -> dict[str, Any]:
        """The plan that Stage offers for a typed sentence."""
        sample(self.repo, value=start)
        team(self.tmp, self.patch, **agents)
        spec: dict[str, Any] = propose(self.repo, text)["spec"]
        spec["limits"].update({"calls": calls} if calls else {})
        if claude:
            (self.tmp / "bin/claude").write_text(claude)
        if codex:
            install_codex(self.tmp, self.patch, codex)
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
        "The limit of 1 minutes was reached while gate was running.",
        "It stopped at the gate step.",
        RAISE,
        "Nothing has changed: the limit is still 1 minutes. Raise it to go on.",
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


def test_raising_the_limit_that_stopped_a_run_lets_it_finish(
    bench: Bench, tmp_path: Path, capsys: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, result = go(tmp_path, capsys, bench.guided(GOAL, calls=5))
    folder = Path(result["run_dir"])
    started: list[list[str]] = []
    monkeypatch.setattr(launch, "start", lambda argv, *a, **k: started.append(argv) or {})
    # Stage refuses to start a run again when that would only repeat the same stop.
    for limits in ({}, {"calls": 5}, {"minutes": 90}):
        with pytest.raises(ArenaError, match="the limit is still 5 agent calls. Raise it to at le"):
            launch.resume(tmp_path / "runs", folder, limits)
    assert not started
    code, after = resume(tmp_path, capsys, str(folder), "--limit", "calls=6")
    assert code == 0 and after["state"] == "passed", after["reason"]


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
