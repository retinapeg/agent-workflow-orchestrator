"""``team flow`` with stand-in agents: no model is called.

Agents that only talk are the ``scripted`` provider, replaying what the test gives them. Agents
that change files are a stand-in ``codex`` on the PATH, as in ``test_build.py``.
"""

from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from agent_arena import cli, context, delivery, flow, intent
from agent_arena.errors import ArenaError
from agent_arena.events import read_events
from agent_arena.history import History
from agent_arena.runs import post, request_pause, request_stop

from .test_build import install_scope_reviewer, lose_writer_probe

PY = sys.executable
FAKE_CODEX = '''#!{python}
"""A stand-in for the Codex CLI: reads the prompt, edits files in the directory it is given."""
import json, os, sys, time
from pathlib import Path
args = sys.argv[1:]
work = Path(args[args.index("--cd") + 1])
prompt = sys.stdin.read()
reply = "done"
{behaviour}
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": reply}}}}))
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 1, "output_tokens": 1}}}}))
'''
RIGHT_ON_SECOND_TRY = """
(work / "answer.txt").write_text("right" if "Why the work came back" in prompt else "wrong")
"""
RIGHT_AT_ONCE = """
(work / "answer.txt").write_text("right")
"""
IS_RIGHT = f"{PY} -c \"import sys; sys.exit(open('answer.txt').read() != 'right')\""
IS_42 = f"{PY} -c \"import sys; sys.exit(open('final.txt').read().strip() != '42')\""
SCOPE_APPROVE = '{"approved": true, "scope_ok": true, "findings": []}'
APPROVE = '{"approved": true, "findings": []}'


def refuse(why: str) -> str:
    return json.dumps({"approved": False, "findings": [why]})


def sh(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture(autouse=True)
def no_prices(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_PRICING_FILE", str(tmp_path / "no-pricing.toml"))
    for key in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(key, "Test")
    for key in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(key, "test@localhost")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "project"
    (path / "tests").mkdir(parents=True)
    (path / "README.md").write_text("# project\n")
    (path / "tests" / "test_it.py").write_text("def test_it():\n    assert True\n")
    sh(path, "init", "-q", "-b", "main")
    sh(path, "add", "-A")
    sh(path, "commit", "-q", "-m", "start")
    return path


def install_codex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, behaviour: str) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "codex"
    fake.write_text(FAKE_CODEX.format(python=PY, behaviour=behaviour))
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    if str(bin_dir) not in os.environ["PATH"].split(os.pathsep):
        monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return bin_dir


def go(
    tmp_path: Path, capsys: Any, spec: dict[str, Any], *extra: str
) -> tuple[int, dict[str, Any]]:
    path = tmp_path / "flow.json"
    path.write_text(json.dumps(spec))
    code = cli.main(["flow", str(path), "--out", str(tmp_path / "runs"), "--json", *extra])
    return code, json.loads(capsys.readouterr().out)


def resume(tmp_path: Path, capsys: Any, run_dir: str, *extra: str) -> tuple[int, dict[str, Any]]:
    code = cli.main(
        ["flow", "--resume", run_dir, "--out", str(tmp_path / "runs"), "--json", *extra]
    )
    return code, json.loads(capsys.readouterr().out)


def events(result: dict[str, Any]) -> list[dict[str, Any]]:
    return list(read_events(Path(result["run_dir"]) / "events.jsonl"))


def steps(result: dict[str, Any]) -> list[tuple[str, str, int, str]]:
    """Each finished step: its name, its take, which visit, and how it came out."""
    return [
        (e["step"], e["lane"], e["visit"], e["outcome"])
        for e in events(result)
        if e["kind"] == "step_finished"
    ]


def answer(*replies: str) -> dict[str, Any]:
    return {"id": "answer", "kind": "agent", "model": "scripted", "script": list(replies)}


LOOP = [
    {"from": "answer", "to": "verify"},
    {"from": "verify", "to": "answer", "when": "fail", "max": 2},
    {"from": "verify", "to": "deliver", "when": "pass"},
]


# --------------------------------------------------------------------------- answers


def test_one_agent_finishes_unverified_because_nothing_had_to_pass(
    tmp_path: Path, capsys: Any
) -> None:
    spec = {"task": "What is six times seven?", "nodes": [answer("It is 42.\nFINAL ANSWER: 42")]}
    code, result = go(tmp_path, capsys, spec)
    assert code == 4 and result["state"] == "unverified" and not result["ok"]
    assert "nothing in this workflow had to pass" in result["reason"]
    run_dir = Path(result["run_dir"])
    assert "42" in (run_dir / "answer.md").read_text()
    assert (run_dir / "final.txt").read_text() == "42\n"
    log = events(result)
    assert log[0]["kind"] == "run_started" and log[0]["mode"] == "flow"
    assert log[0]["spec"]["nodes"][0] == {
        "id": "answer",
        "kind": "agent",
        "model": "scripted:default",
        "script": ["It is 42.\nFINAL ANSWER: 42"],
    }
    assert steps(result) == [("answer", "", 1, "pass")]
    # everything the agent did says which step it belongs to
    started = next(e for e in log if e["kind"] == "agent_started")
    assert (started["agent"], started["step"], started["visit"]) == ("answer-1", "answer", 1)
    assert log[-1]["kind"] == "run_finished" and log[-1]["state"] == "unverified"
    assert [e["seq"] for e in log] == list(range(1, len(log) + 1))


def test_a_failed_verification_sends_the_answer_back_and_then_it_is_verified(
    tmp_path: Path, capsys: Any
) -> None:
    spec = {
        "task": "What is six times seven?",
        "nodes": [
            answer("FINAL ANSWER: 41", "FINAL ANSWER: 42"),
            {"id": "verify", "kind": "verify", "command": IS_42},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": LOOP,
    }
    code, result = go(tmp_path, capsys, spec)
    assert code == 0 and result["state"] == "passed" and result["ok"]
    assert result["gates"] == {"verify": "pass"} and result["final"] == "42"
    assert steps(result) == [
        ("answer", "", 1, "pass"),
        ("verify", "", 1, "fail"),
        ("answer", "", 2, "pass"),
        ("verify", "", 2, "pass"),
        ("deliver", "", 1, "pass"),
    ]
    second = [e for e in events(result) if e["kind"] == "agent_started"][1]
    assert "## Why it came back" in second["task"] and "Check `verify` failed" in second["task"]
    assert "FINAL ANSWER: 41" in second["task"]  # it is shown what it said before
    checks = [(e["name"], e["status"]) for e in events(result) if e["kind"] == "check"]
    assert checks == [("verify", "FAIL"), ("verify", "PASS")]
    facts = (Path(result["run_dir"]) / "summary.md").read_text()
    assert "Verified: verify" in facts and "Still wrong: nothing known" in facts


def test_a_loop_that_never_passes_ends_failed_after_its_last_time_round(
    tmp_path: Path, capsys: Any
) -> None:
    spec = {
        "task": "What is six times seven?",
        "nodes": [
            answer("FINAL ANSWER: 41"),
            {"id": "verify", "kind": "verify", "command": IS_42},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": LOOP,
    }
    code, result = go(tmp_path, capsys, spec)
    assert code == 1 and result["state"] == "failed" and result["gates"] == {"verify": "fail"}
    assert "verify was still failing after going back 2 time(s)" in result["reason"]
    assert [s for s in steps(result) if s[0] == "verify"] == [
        ("verify", "", n, "fail") for n in (1, 2, 3)
    ]
    assert result["resumable"]


def test_a_model_can_be_the_verifier_and_a_verdict_that_cannot_be_read_is_not_a_pass(
    tmp_path: Path, capsys: Any
) -> None:
    def spec(*verdicts: str) -> dict[str, Any]:
        judge = {"id": "verify", "kind": "verify", "model": "scripted", "script": list(verdicts)}
        return {
            "task": "q",
            "nodes": [answer("first", "second"), judge, {"id": "deliver", "kind": "deliver"}],
            "edges": LOOP,
        }

    code, result = go(tmp_path, capsys, spec(refuse("the sign is wrong"), APPROVE))
    assert code == 0 and result["state"] == "passed"
    second = [
        e for e in events(result) if e["agent"] == "answer-2" and e["kind"] == "agent_started"
    ]
    assert (
        "verify did not approve" in second[0]["task"] and "the sign is wrong" in second[0]["task"]
    )
    asked = next(
        e for e in events(result) if e["agent"] == "verify-1" and e["kind"] == "agent_started"
    )
    assert "## The answer to check\nfirst" in asked["task"] and "did not do it" in asked["system"]

    code, result = go(tmp_path, capsys, spec("It all looks fine to me."))
    assert code == 1 and result["state"] == "failed" and result["gates"] == {"verify": "fail"}
    assert "gave no verdict that could be read" in result["reason"]
    asked_twice = [e["agent"] for e in events(result) if e["kind"] == "agent_started"]
    assert asked_twice == ["answer-1", "verify-1", "verify-1.again"]


@pytest.mark.parametrize(
    "text",
    [
        APPROVE + " but I reject it",
        "I reject this.\n```json\n" + APPROVE + "\n```",
        '{"approved":false,"approved":true,"findings":[]}',
        '{"approved":true,"findings":["wrong result"],"findings":[]}',
        '{"approved":true}',
        '{"approved":1,"findings":[]}',
        '{"approved":true,"findings":null}',
        '{"approved":true,"findings":"missing tests"}',
        '{"approved":true,"findings":[null]}',
        '{"approved":true,"findings":["must fix rounding"]}',
        '{"approved":true,"findings":[],"rejected":true}',
        '{"approved":true,"findings":[],"reply":"Do not approve."}',
    ],
)
def test_ambiguous_review_fails_closed_without_a_retry(
    tmp_path: Path, capsys: Any, text: str
) -> None:
    spec = {
        "task": "q",
        "limits": {"retries": 0},
        "nodes": [
            answer("42"),
            {"id": "judge", "kind": "verify", "model": "scripted", "script": [text]},
        ],
        "edges": [{"from": "answer", "to": "judge"}],
    }
    code, result = go(tmp_path, capsys, spec)
    assert code == 1 and result["gates"] == {"judge": "fail"}
    assert result["calls"] == 2 and "no verdict" in result["reason"]


def test_a_gate_that_never_ran_leaves_the_run_unverified(tmp_path: Path, capsys: Any) -> None:
    spec = {
        "task": "q",
        "nodes": [
            answer("FINAL ANSWER: 42"),
            {"id": "first", "kind": "verify", "command": IS_42},
            {"id": "second", "kind": "verify", "command": IS_42},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [
            {"from": "answer", "to": "first"},
            {"from": "first", "to": "deliver", "when": "pass"},
            {"from": "first", "to": "second", "when": "fail"},
            {"from": "second", "to": "deliver", "when": "pass"},
        ],
    }
    code, result = go(tmp_path, capsys, spec)
    assert code == 4 and result["state"] == "unverified"
    assert result["gates"] == {"first": "pass", "second": "not run"}
    assert "second never ran" in result["reason"]


def test_a_swarm_is_one_step_and_a_summary_can_follow(tmp_path: Path, capsys: Any) -> None:
    spec = {
        "task": "Is the ground state unique?",
        "nodes": [
            {
                "id": "team",
                "kind": "swarm",
                "model": "scripted",
                "workers": ["scripted", "scripted"],
            },
            {"id": "deliver", "kind": "deliver"},
            {
                "id": "morning",
                "kind": "summary",
                "model": "scripted",
                "script": ["Delivered an answer; nothing checked it."],
            },
        ],
        "edges": [{"from": "team", "to": "deliver"}, {"from": "deliver", "to": "morning"}],
    }
    code, result = go(tmp_path, capsys, spec)
    assert code == 4 and result["state"] == "unverified"
    started = [e["agent"] for e in events(result) if e["kind"] == "agent_started"]
    assert started[0] == "team-1:plan" and set(started[1:3]) == {"team-1.1", "team-1.2"}
    assert started[3:] == ["team-1", "morning-1"]
    assert all(e["step"] == "team" for e in events(result) if e["agent"].startswith("team-1"))
    assert result["calls"] == 5 and result["summary"] == "Delivered an answer; nothing checked it."
    record = next(
        e for e in events(result) if e["agent"] == "morning-1" and e["kind"] == "agent_started"
    )
    assert (
        "Verified: nothing" in record["task"]
        and "## The answer that was delivered" in record["task"]
    )


# --------------------------------------------------------------------------- limits and carrying on


def test_a_run_out_of_budget_is_carried_on_from_its_checkpoint_in_the_same_log(
    tmp_path: Path, capsys: Any
) -> None:
    spec = {
        "task": "q",
        "nodes": [
            answer("FINAL ANSWER: 41", "FINAL ANSWER: 42"),
            {"id": "verify", "kind": "verify", "command": IS_42},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": LOOP,
        "limits": {"calls": 1},
    }
    code, result = go(tmp_path, capsys, spec)
    assert code == 3 and result["state"] == "out of budget" and result["resumable"]
    assert "limit of 1 agent calls" in result["reason"]
    assert steps(result) == [("answer", "", 1, "pass"), ("verify", "", 1, "fail")]
    before = len(events(result))
    summary = History(tmp_path / "runs").get(Path(result["run_dir"]).name)
    assert summary and summary["state"] == "stopped" and summary["outcome"] == "out of budget"
    assert summary["resumable"]

    # still out of budget unless it is given more
    assert resume(tmp_path, capsys, result["run_dir"])[1]["state"] == "out of budget"
    code, again = resume(tmp_path, capsys, result["run_dir"], "--limit", "calls=5")
    assert code == 0 and again["state"] == "passed" and again["run_dir"] == result["run_dir"]
    log = events(again)
    assert [e["seq"] for e in log] == list(range(1, len(log) + 1))  # one log, numbered on
    assert [e["kind"] for e in log].count("run_resumed") == 2 and len(log) > before
    assert steps(again)[-3:] == [
        ("answer", "", 2, "pass"),
        ("verify", "", 2, "pass"),
        ("deliver", "", 1, "pass"),
    ]
    summary = History(tmp_path / "runs").get(Path(result["run_dir"]).name)
    assert summary and summary["state"] == "done" and summary["outcome"] == "passed"
    assert cli.main(["flow", "--resume", result["run_dir"], "--out", str(tmp_path / "runs")]) == 2
    assert "there is nothing to carry on" in capsys.readouterr().err


def test_minutes_and_cycles_are_limits_too(tmp_path: Path, capsys: Any) -> None:
    spec = {
        "task": "q",
        "nodes": [
            answer("FINAL ANSWER: 41"),
            {"id": "verify", "kind": "verify", "command": IS_42},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [
            {"from": "answer", "to": "verify"},
            {"from": "verify", "to": "answer", "when": "fail", "max": 9},
            {"from": "verify", "to": "deliver", "when": "pass"},
        ],
        "limits": {"cycles": 2},
    }
    code, result = go(tmp_path, capsys, spec)
    assert code == 3 and result["state"] == "out of budget"
    assert "limit of 2 loop cycles" in result["reason"]
    assert [s for s in steps(result) if s[0] == "answer"] == [
        ("answer", "", n, "pass") for n in (1, 2, 3)
    ]


def test_an_agent_that_fails_outright_is_tried_once_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    flag = tmp_path / "failed-once"
    install_codex(
        tmp_path,
        monkeypatch,
        f"""
flag = Path({str(flag)!r})
if not flag.exists():
    flag.write_text("x")
    sys.exit(7)
reply = "FINAL ANSWER: 42"
""",
    )
    spec = {"task": "q", "nodes": [{"id": "answer", "kind": "agent", "model": "codex"}]}
    code, result = go(tmp_path, capsys, spec)
    assert code == 4 and result["final"] == "42" and result["calls"] == 2
    tried = [e["agent"] for e in events(result) if e["kind"] == "agent_started"]
    assert tried == ["answer-1", "answer-1.try2"]
    assert any("trying again" in e["message"] for e in events(result) if e["kind"] == "note")


def wait_for(what: str, test: Any, seconds: float = 30) -> Any:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        found = test()
        if found:
            return found
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


def only_run(tmp_path: Path) -> Path:
    def found() -> Path | None:
        runs = [p for p in (tmp_path / "runs").glob("*-flow-*") if (p / "events.jsonl").is_file()]
        return runs[0] if runs else None

    return wait_for("the run to appear", found)


@pytest.mark.parametrize("pausing", [False, True])
def test_stop_ends_a_working_run_cleanly_and_it_can_be_carried_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, pausing: bool
) -> None:
    install_codex(tmp_path, monkeypatch, "time.sleep(60)")
    spec = {
        "task": "q",
        "nodes": [
            answer("a first thought"),
            {"id": "slow", "kind": "agent", "model": "codex"},
            {"id": "verify", "kind": "verify", "model": "scripted", "script": [APPROVE]},
        ],
        "edges": [{"from": "answer", "to": "slow"}, {"from": "slow", "to": "verify"}],
    }
    path = tmp_path / "flow.json"
    path.write_text(json.dumps(spec))
    codes: list[int] = []
    worker = threading.Thread(
        target=lambda: codes.append(
            cli.main(["flow", str(path), "--out", str(tmp_path / "runs"), "--json"])
        )
    )
    worker.start()
    run_dir = only_run(tmp_path)
    wait_for(
        "the slow step to start",
        lambda: any(
            e["kind"] == "agent_started" and e["agent"] == "slow-1"
            for e in read_events(run_dir / "events.jsonl")
        ),
    )
    began = time.monotonic()
    if pausing:
        request_pause(run_dir)  # an immediate stop overrides a pending graceful pause
    request_stop(run_dir)
    worker.join(timeout=30)
    assert not worker.is_alive() and time.monotonic() - began < 20
    result = json.loads(capsys.readouterr().out)
    assert codes == [3] and result["state"] == "stopped" and result["resumable"]
    assert not result["paused"]
    assert steps(result) == [("answer", "", 1, "pass"), ("slow", "", 1, "stopped")]

    install_codex(tmp_path, monkeypatch, 'reply = "a second thought"')
    code, again = resume(tmp_path, capsys, str(run_dir))
    assert code == 0 and again["state"] == "passed"
    # the step that was cut short is done again as the same visit, not counted twice
    assert steps(again)[-2:] == [("slow", "", 1, "pass"), ("verify", "", 1, "pass")]
    checked = next(
        e for e in events(again) if e["agent"] == "verify-1" and e["kind"] == "agent_started"
    )
    assert "a second thought" in checked["task"]


# --------------------------------------------------------------------------- a repository


def build_spec(repo: Path, **build: Any) -> dict[str, Any]:
    return {
        "task": "Write the right answer.",
        "repo": str(repo),
        "nodes": [
            {"id": "plan", "kind": "plan", "model": "scripted", "script": ["Write answer.txt."]},
            {"id": "build", "kind": "build", "model": "codex", **build},
            {"id": "tests", "kind": "check", "command": IS_RIGHT},
            {"id": "review", "kind": "review", "model": "scripted", "script": [SCOPE_APPROVE]},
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
    }


def test_unconfirmed_writer_shutdown_preserves_ledger_and_checkout(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_arena.process import ProcessTerminationError

    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
    owned = lose_writer_probe(monkeypatch)
    folder = tmp_path / "run"
    folder.mkdir()
    base = sh(repo, "rev-parse", "HEAD").strip()
    with pytest.raises(ProcessTerminationError, match="unconfirmed"):
        flow.execute(flow.validate(build_spec(repo)), folder, repo=repo, base=base)
    assert len(owned) == 1
    ledger = folder / flow.CHILDREN_FILE
    assert list(json.loads(ledger.read_text())) == [str(owned[0])]
    assert (folder / "b1/work/answer.txt").read_text() == "right"
    assert not (repo / "answer.txt").exists()
    assert not any(e["kind"] == "run_finished" for e in read_events(folder / "events.jsonl"))
    # A new owner must resolve this record before its first dispatch.
    flow.Ledger(ledger).stop_strays()
    assert json.loads(ledger.read_text()) == {}


def reviewed_spec(repo: Path, tmp_path: Path) -> dict[str, Any]:
    """Use a separate offline reviewer process for tests of acceptance evidence."""
    install_scope_reviewer(tmp_path)
    spec = build_spec(repo)
    spec["nodes"][3] = {
        "id": "review",
        "kind": "review",
        "model": "claude:fixture",
        "independent": True,
    }
    return spec


@pytest.mark.parametrize("legacy_failure", [False, True])
def test_pause_keeps_the_committed_candidate_before_checks_and_does_not_rebuild(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, legacy_failure: bool
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
    head = sh(repo, "rev-parse", "HEAD").strip()
    folder = tmp_path / "runs" / "pause-flow"
    folder.mkdir(parents=True)
    spec = flow.validate({**reviewed_spec(repo, tmp_path), "limits": {"calls": 3}})

    def pause(event: dict[str, Any]) -> None:
        if event["kind"] == "agent_started" and event["step"] == "build":
            request_pause(folder)

    result = flow.execute(spec, folder, repo=repo, base=head, listener=pause)
    assert result["paused"] and result["calls"] == 2 and result["resumable"]
    assert steps(result) == [("plan", "", 1, "pass"), ("build", "b1", 1, "pass")]
    saved = json.loads((folder / flow.STATE_FILE).read_text())
    flow.check_checkpoint(folder, saved)
    lane = saved["walkers"]["b1"]
    assert lane["cursor"] == "tests" and lane["tip"] != head
    assert sh(repo, "show", f"{lane['tip']}:answer.txt") == "right"
    assert sh(repo, "rev-parse", "HEAD").strip() == head
    assert not result["revision"]
    with pytest.raises(ArenaError):
        delivery.recorded(folder)

    if legacy_failure:
        mark_legacy_partial(result, "b1")
    code, done = resume(tmp_path, capsys, str(folder))
    if legacy_failure:
        assert code == 1 and done["calls"] == 2 and "partial output" in done["reason"]
        assert not done["revision"] and not any(e["kind"] == "check" for e in events(done))
        return
    assert code == 0 and done["calls"] == 3 and done["revision"] == lane["tip"]
    assert steps(done)[2:] == [
        ("tests", "b1", 1, "pass"),
        ("review", "b1", 1, "pass"),
        ("deliver", "", 1, "pass"),
    ]
    assert delivery.recorded(folder).revision == lane["tip"]


def test_pause_drains_both_parallel_builders_before_any_check(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
    folder = tmp_path / "runs" / "parallel-flow"
    folder.mkdir(parents=True)
    head = sh(repo, "rev-parse", "HEAD").strip()
    spec = flow.validate(build_spec(repo, takes=2))
    run = flow.run_agent
    dispatched = threading.Barrier(2, action=lambda: request_pause(folder), timeout=10)

    def wait_for_both(agent: Any, *args: Any, **kwargs: Any) -> Any:
        if agent.provider == "codex":
            dispatched.wait()  # both slots have already been claimed
        return run(agent, *args, **kwargs)

    def stop_one(event: dict[str, Any]) -> None:
        if event["kind"] == "step_finished" and event["lane"] == "b1":
            post(folder, "stop", "b1")  # can arrive after the last inbox poll before pause

    monkeypatch.setattr(flow, "run_agent", wait_for_both)
    result = flow.execute(spec, folder, repo=repo, base=head, listener=stop_one)
    assert result["paused"] and result["calls"] == 3
    assert sorted(steps(result)) == [
        ("build", "b1", 1, "pass"),
        ("build", "b2", 1, "pass"),
        ("plan", "", 1, "pass"),
    ]
    assert not any(e["kind"] == "check" for e in events(result))
    code, done = resume(tmp_path, capsys, str(folder))
    assert code == 0 and done["state"] == "passed"
    assert done["winner"] == "b2"
    assert not any(step == "build" or lane == "b1" for step, lane, *_ in steps(done)[3:])


def test_a_late_pause_does_not_turn_a_finished_step_into_a_retry(tmp_path: Path) -> None:
    spec = flow.validate({"task": "q", "nodes": [answer("finished")]})

    def pause(event: dict[str, Any]) -> None:
        if event["kind"] == "agent_started":
            request_pause(tmp_path)

    result = flow.execute(spec, tmp_path, repo=None, base="", listener=pause)
    assert result["state"] == "unverified" and not result["paused"] and not result["resumable"]


def test_plan_build_check_review_deliver_with_a_failing_check_that_loops(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_ON_SECOND_TRY)
    head = sh(repo, "rev-parse", "HEAD")
    code, result = go(tmp_path, capsys, build_spec(repo))
    assert code == 0 and result["state"] == "passed" and result["files_changed"] == 1
    assert result["gates"] == {"tests": "pass", "review": "pass"}
    assert steps(result) == [
        ("plan", "", 1, "pass"),
        ("build", "b1", 1, "pass"),
        ("tests", "b1", 1, "fail"),
        ("build", "b1", 2, "pass"),
        ("tests", "b1", 2, "pass"),
        ("review", "b1", 1, "pass"),
        ("deliver", "", 1, "pass"),
    ]
    run = Path(result["run_dir"]).name
    assert result["branch"] == f"team/{run}"
    # the work is on a branch of its own; the checked-out files and HEAD are untouched
    assert sh(repo, "show", f"{result['branch']}:answer.txt") == "right"
    assert not (repo / "answer.txt").exists() and sh(repo, "rev-parse", "HEAD") == head
    assert sh(repo, "status", "--porcelain") == "" and sh(repo, "worktree", "list").count("\n") == 1
    commits = sh(repo, "log", "--format=%s", f"main..{result['branch']}").split("\n")
    assert commits[:2] == ["team flow: build, visit 2", "team flow: build, visit 1"]
    started = {e["agent"]: e for e in events(result) if e["kind"] == "agent_started"}
    assert list(started) == ["plan-1", "b1.build-1", "b1.build-2", "b1.review-1"]
    first, second = started["b1.build-1"], started["b1.build-2"]
    assert (
        first["access"] == "write"
        and "## Plan" in first["task"]
        and "Write answer.txt." in first["task"]
    )
    assert "- tests:" in first["task"] and "Why the work came back" not in first["task"]
    assert "Check `tests` failed (exit 1" in second["task"]
    assert "+right" in started["b1.review-1"]["task"]  # the reviewer is shown the change
    summary = History(tmp_path / "runs").get(run)
    assert summary and summary["mode"] == "flow" and summary["state"] == "done"
    assert summary["outcome"] == "passed" and summary["branch"] == result["branch"]
    assert summary["checks"] == {"b1.tests": "PASS"} and summary["project"]["path"] == str(
        repo.resolve()
    )


def test_accept_needs_both_the_test_and_the_actual_review_of_the_winner(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
    code, result = go(tmp_path, capsys, reviewed_spec(repo, tmp_path))
    assert code == 0
    folder = Path(result["run_dir"])
    log = folder / "events.jsonl"
    revision = sh(repo, "rev-parse", result["branch"]).strip()
    assert revision == result["revision"] == delivery.recorded(folder).revision
    original = log.read_bytes()
    for defect in (
        "missing",
        "malformed",
        "failed",
        "contradictory",
        "check",
        "missing check start",
        "wrong check lane",
        "wrong check visit",
        "command",
        "foreign reply",
        "missing start",
        "missing dispatch",
        "different reviewer",
        "scope missing",
        "reviewer wrote the change",
        "failed writer",
        "unfinished writer",
        "stale",
        "lane",
    ):
        rows = events(result)
        reviewed = next(e for e in rows if e["kind"] == "agent_finished" and e["step"] == "review")
        if defect == "missing":
            rows.remove(reviewed)
        elif defect == "malformed":
            reviewed["text"] = "looks good"
        elif defect == "failed":
            reviewed["ok"] = False
        elif defect == "contradictory":
            reviewed["text"] = '{"approved":true,"findings":["wrong result"]}'
        elif defect == "check":
            rows.remove(next(e for e in rows if e["kind"] == "check"))
        elif defect in ("failed writer", "unfinished writer"):
            writer = next(e for e in rows if e["kind"] == "agent_finished" and e["step"] == "build")
            if defect == "failed writer":
                writer["ok"] = False
            else:
                rows.remove(writer)
        elif defect == "missing check start":
            rows.remove(
                next(e for e in rows if e["kind"] == "step_started" and e["step"] == "tests")
            )
        elif defect == "wrong check lane":
            next(e for e in rows if e["kind"] == "check")["lane"] = "b2"
        elif defect == "wrong check visit":
            next(e for e in rows if e["kind"] == "check")["visit"] += 1
        elif defect == "command":
            next(e for e in rows if e["kind"] == "check")["command"] = "true"
        elif defect == "foreign reply":
            reviewed["revision"] = sh(repo, "rev-parse", "HEAD").strip()
        elif defect == "missing start":
            rows.remove(
                next(e for e in rows if e["kind"] == "agent_started" and e["step"] == "review")
            )
        elif defect == "missing dispatch":
            for e in rows:
                if e.get("step") == "review":
                    e.pop("dispatch", None)
        elif defect == "scope missing":
            reviewed["text"] = APPROVE
        elif defect == "reviewer wrote the change":
            next(e for e in rows if e["kind"] == "agent_started" and e["access"] == "write")[
                "provider"
            ] = "claude"
        elif defect == "different reviewer":
            next(e for e in rows if e["kind"] == "agent_started" and e["step"] == "review")[
                "provider"
            ] = "codex"
        elif defect == "stale":
            gate = next(e for e in rows if e["kind"] == "step_finished" and e["step"] == "review")
            gate["revision"] = sh(repo, "rev-parse", "HEAD").strip()
        else:
            rows[-1]["winner"] = "b2"
        log.write_text("".join(json.dumps({**e, "seq": i}) + "\n" for i, e in enumerate(rows, 1)))
        with pytest.raises(ArenaError):
            delivery.accept(folder, revision, ["answer.txt"])
        assert not (repo / "answer.txt").exists()
        log.write_bytes(original)
    for wrong in (None, ["*"], ["answer.txt", "other"], []):
        with pytest.raises(ArenaError, match="approve every"):
            delivery.accept(folder, revision, wrong)
    assert delivery.accept(folder, revision, ["answer.txt"])["accepted"]
    assert sh(repo, "rev-parse", "HEAD").strip() == revision
    assert (repo / "answer.txt").read_text() == "right"


def test_a_workflow_cannot_use_true_as_its_only_test(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
    spec = build_spec(repo)
    next(n for n in spec["nodes"] if n["kind"] == "check")["command"] = "true"
    code, result = go(tmp_path, capsys, spec)
    assert code == 0 and not result["tested"]
    with pytest.raises(ArenaError):
        delivery.accept(Path(result["run_dir"]), result["revision"])
    assert not (repo / "answer.txt").exists()


def test_a_workflow_can_begin_with_its_build_step(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
    spec = build_spec(repo)
    spec["nodes"] = spec["nodes"][1:]  # no plan first
    spec["edges"] = spec["edges"][1:]
    code, result = go(tmp_path, capsys, spec)
    assert code == 0 and result["state"] == "passed"
    assert steps(result)[0] == ("build", "b1", 1, "pass")


def test_takes_work_at_once_on_branches_of_their_own_and_one_is_delivered(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
    spec = build_spec(repo, takes=2, models=["codex:one", "codex:two"])
    code, result = go(tmp_path, capsys, spec)
    assert code == 0 and result["state"] == "passed"
    run = Path(result["run_dir"]).name
    assert result["branch"] in (f"team/{run}-b1", f"team/{run}-b2")
    lanes = {lane["lane"]: lane for lane in result["lanes"]}
    assert set(lanes) == {"b1", "b2"} and "parked" in {lane["state"] for lane in lanes.values()}
    for lane in ("b1", "b2"):  # every branch is kept, whichever was delivered
        assert sh(repo, "show", f"team/{run}-{lane}:answer.txt") == "right"
    models = {e["agent"]: e["model"] for e in events(result) if e["kind"] == "agent_started"}
    assert models["b1.build-1"] == "one" and models["b2.build-1"] == "two"
    assert sh(repo, "worktree", "list").count("\n") == 1


def test_a_refused_review_goes_back_to_the_builder_with_the_findings(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
    spec = build_spec(repo)
    spec["nodes"][3]["script"] = [refuse("README invents a result"), SCOPE_APPROVE]
    code, result = go(tmp_path, capsys, spec)
    assert code == 0 and result["state"] == "passed"
    assert [s for s in steps(result) if s[0] == "review"] == [
        ("review", "b1", 1, "fail"),
        ("review", "b1", 2, "pass"),
    ]
    second = next(
        e for e in events(result) if e["agent"] == "b1.build-2" and e["kind"] == "agent_started"
    )
    assert (
        "review did not approve" in second["task"] and "README invents a result" in second["task"]
    )


def test_a_stronger_model_takes_over_after_repeated_failure(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_ON_SECOND_TRY)
    spec = build_spec(repo, escalate=[{"after": 1, "model": "codex:stronger", "effort": "high"}])
    code, result = go(tmp_path, capsys, spec)
    assert code == 0
    used = [
        (e["agent"], e["model"], e["effort"])
        for e in events(result)
        if e["kind"] == "agent_started" and ".build-" in e["agent"]
    ]
    assert used == [("b1.build-1", "default", None), ("b1.build-2", "stronger", "high")]
    begun = [e for e in events(result) if e["kind"] == "step_started" and e["step"] == "build"]
    assert [e["model"] for e in begun] == ["codex:default", "codex:stronger"]


def split_spec(repo: Path, behaviour_check: str) -> dict[str, Any]:
    plan = 'Two files.\n{"parts": ["Write a.txt holding A", "Write b.txt holding B"]}'
    return {
        "task": "Write a.txt and b.txt.",
        "repo": str(repo),
        "nodes": [
            {"id": "plan", "kind": "plan", "model": "scripted", "script": [plan]},
            {"id": "build", "kind": "build", "model": "codex", "takes": 2, "split": True},
            {"id": "merge", "kind": "merge"},
            {"id": "both", "kind": "check", "command": behaviour_check},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [
            {"from": "plan", "to": "build"},
            {"from": "build", "to": "merge"},
            {"from": "merge", "to": "both"},
            {"from": "both", "to": "deliver", "when": "pass"},
        ],
    }


@pytest.mark.skipif(sys.platform != "darwin", reason="sandboxed macOS baseline")
def test_split_baseline_and_budget_blocks_remain_resumable(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
    ready = tmp_path / "fixture-ready"
    probe = f"if not Path({str(ready)!r}).exists(): Path({str(tmp_path / 'outside')!r}).touch()"
    spec = split_spec(repo, f'{PY} -c "from pathlib import Path\n{probe}"')
    spec["limits"] = {"calls": 1}
    code, blocked = go(tmp_path, capsys, spec)
    assert code == 1 and blocked["calls"] == 0 and blocked["resumable"]
    assert "blocked before building" in blocked["reason"]
    ready.touch()
    code, limited = resume(tmp_path, capsys, blocked["run_dir"])
    assert code == 3 and limited["state"] == "out of budget" and limited["resumable"]


def test_split_work_is_merged_and_the_merged_result_is_what_gets_checked(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(
        tmp_path,
        monkeypatch,
        """
part = prompt.split("## Your part")[1]
name = "a.txt" if "a.txt" in part else "b.txt"
(work / name).write_text(name[0].upper())
""",
    )
    code, result = go(tmp_path, capsys, split_spec(repo, "test -f a.txt -a -f b.txt"))
    assert code == 0 and result["state"] == "passed" and result["files_changed"] == 2
    run = Path(result["run_dir"]).name
    assert result["branch"] == f"team/{run}"
    assert (
        sh(repo, "show", f"team/{run}:a.txt") == "A"
        and sh(repo, "show", f"team/{run}:b.txt") == "B"
    )
    assert ("merge", "", 1, "pass") in steps(result) and ("both", "m", 1, "pass") in steps(result)
    parts = {
        e["lane"]: e["job"]
        for e in events(result)
        if e["kind"] == "step_started" and e["step"] == "build"
    }
    assert parts == {"b1": "Write a.txt holding A", "b2": "Write b.txt holding B"}  # its actual job
    states = {lane["lane"]: lane["state"] for lane in result["lanes"]}
    assert states == {"b1": "merged", "b2": "merged", "m": "parked"}


@pytest.mark.usefixtures("offline_cli")
@pytest.mark.parametrize(
    "path",
    [
        "",
        "tests/test_it.py",
        "tests",
        "AGENTS.md",
        "other.py",
        ".git",
        "nested/.GIT/config",
        "README.md/file",
        "bad\x00name",
        "alias.py",
        "redirect/a.txt",
    ],
)
def test_team_without_file_assignments_stops_before_any_builder(
    repo: Path, tmp_path: Path, capsys: Any, path: str
) -> None:
    spec = split_spec(repo, "test -f a.txt")
    if path in ("alias.py", "redirect/a.txt"):
        (repo / "alias.py").symlink_to("a.txt")
        (repo / "redirect").symlink_to(".", target_is_directory=True)
        sh(repo, "add", "-A")
        sh(repo, "commit", "-qm", "Two aliases")
    if path == "other.py":
        spec["task"] += '\nApproved paths: ["a.txt", "b.txt"]'
    if path:
        spec["nodes"][0]["script"] = [
            json.dumps(
                {
                    "parts": [
                        {"task": "Write A", "files": ["a.txt"]},
                        {"task": "Change a protected path", "files": [path]},
                    ]
                }
            )
        ]
    spec["nodes"][1]["require_files"] = True
    spec["limits"] = {"calls": 4, "retries": 0}
    code, result = go(tmp_path, capsys, spec)
    assert code == 1
    assert ("must name editable files" if path else "needs an explicit list") in result["reason"]
    assert [e["agent"] for e in events(result) if e["kind"] == "agent_started"] == ["plan-1"]


@pytest.mark.parametrize(
    "first,second",
    [
        ("café.py", "CAFÉ.py"),
        ("café.py", "cafe\u0301.py"),
        ("src/a.py", "Src/b.py"),
        ("readme.md", "new.py"),  # the repository spells this README.md
    ],
)
def test_ambiguous_team_spelling_stops_before_building(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    first: str,
    second: str,
) -> None:
    spec = split_spec(repo, "test -f README.md")
    spec["nodes"][0]["script"] = [
        json.dumps({"parts": [{"task": f"Edit {p}", "files": [p]} for p in (first, second)]})
    ]
    spec["nodes"][1]["require_files"] = True
    spec["limits"] = {"retries": 0}
    install_codex(tmp_path, monkeypatch, 'raise RuntimeError("Unexpected builder")')
    code, result = go(tmp_path, capsys, spec)
    assert code == 1 and "exact Git spelling" in result["reason"]
    assert [e["agent"] for e in events(result) if e["kind"] == "agent_started"] == ["plan-1"]


@pytest.mark.parametrize("when", ["before release", "during release", "before merge"])
def test_modified_parked_branch_cannot_enter_a_handoff_or_merge(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, when: str
) -> None:
    depends = when != "before merge"
    spec = split_spec(repo, "test -f a.txt")
    parts = [
        {"id": "first", "task": "Write A", "files": ["a.txt"]},
        {"task": "Write B", "files": ["b.txt"], "depends_on": ["first"] if depends else []},
    ]
    spec["nodes"][0]["script"] = [json.dumps({"parts": parts})]
    spec["nodes"][1]["require_files"] = True
    install_codex(
        tmp_path,
        monkeypatch,
        '(work / ("a.txt" if work.parent.name=="b1" else "b.txt")).write_text("ok")',
    )
    require_tips = flow.Engine._require_tips

    def concurrent_change(engine: flow.Engine, checked: list[flow.Walker]) -> None:
        if when == "during release":
            require_tips(engine, checked)
        checkout = engine._dir("b1")
        (checkout / "unassigned.txt").write_text("concurrent change")
        sh(checkout, "add", "unassigned.txt")
        sh(checkout, "commit", "-qm", "Concurrent writer")
        if when != "during release":
            require_tips(engine, checked)

    monkeypatch.setattr(flow.Engine, "_require_tips", concurrent_change)
    code, result = go(tmp_path, capsys, spec)
    assert code == 1 and "changed after" in result["reason"], result
    assert not result["branch"]
    assert not any(e["kind"] == "check" for e in events(result))
    assert result["calls"] == (2 if when == "before release" else 3)
    if when == "during release":
        # The reference changed after checking. The dependent still saw the original
        # commit, and the subsequent integration caught the drift.
        edits = {e["lane"]: e for e in events(result) if e.get("what") == "scope"}
        released = next(e for e in events(result) if e.get("released"))
        assert released["based_on"] == {"first": edits["b1"]["revision"]}
        assert edits["b2"]["before"] == edits["b1"]["revision"]
    else:
        assert not any(e.get("released") for e in events(result))
    assert not (repo / "unassigned.txt").exists()


def test_team_receipts_survive_a_resume_without_restarting_builders(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    journal = flow.team_mail.journal
    interrupted = False

    def flaky_poll(folder: Path) -> list[dict[str, Any]]:
        nonlocal interrupted
        rows = journal(folder)
        if rows and not interrupted:
            interrupted = True
            raise ArenaError("Transient mailbox error")
        return rows

    monkeypatch.setattr(flow.team_mail, "journal", flaky_poll)
    spec = split_spec(repo, "test -f missing.txt")
    spec["nodes"][0]["script"] = [
        json.dumps({"parts": [{"task": f"Write {p}", "files": [p]} for p in ("a.txt", "b.txt")]})
    ]
    spec["nodes"][1]["require_files"] = True
    install_codex(
        tmp_path,
        monkeypatch,
        """
import tomllib
config = "\\n".join(a for a in args if a.startswith("mcp_servers."))
server = tomllib.loads(config)["mcp_servers"]["context"]
sys.path.insert(0, server["env"]["PYTHONPATH"])
from agent_arena.team_mail import Mailbox
folder, lane, peer = server["args"][-3:]
if lane == "b1":
    Mailbox(Path(folder), lane, (peer,)).send("b2", "Using milliseconds")
(work / ("a.txt" if lane == "b1" else "b.txt")).write_text("ready")
""",
    )
    code, result = go(tmp_path, capsys, spec)
    assert code == 1 and result["resumable"], result
    assert sum(e.get("message") == "Transient mailbox error" for e in events(result)) == 1
    assert [e["what"] for e in events(result) if "message_id" in e] == ["team_message"]
    # An interruption can leave a retrieval in the mailbox after the last poll.
    box = flow.team_mail.Mailbox(Path(result["run_dir"]), "b2", ("b1",))
    assert [r["message"] for r in box.read()] == ["Using milliseconds"]
    for _ in range(2):
        code, result = resume(tmp_path, capsys, result["run_dir"])
        assert code == 1 and result["calls"] == 3
        notes = [e for e in events(result) if "message_id" in e]
        assert [e["what"] for e in notes] == ["team_message", "team_read"]
        assert all((e["message_id"], e["sender"], e["recipient"]) == (1, "b1", "b2") for e in notes)


@pytest.mark.parametrize("second", ["a.txt", "b.txt"])
def test_a_dependent_builder_cannot_follow_a_redirect_introduced_after_planning(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, second: str
) -> None:
    spec = split_spec(repo, "test -f a.txt")
    spec["nodes"][0]["script"] = [
        json.dumps(
            {
                "parts": [
                    {"id": "one", "task": "Create a.txt", "files": ["a.txt"]},
                    {"task": f"Extend {second}", "files": [second], "depends_on": ["one"]},
                ]
            }
        )
    ]
    spec["nodes"][1]["require_files"] = True
    target = "README.md" if second == "a.txt" else "b.txt"
    install_codex(tmp_path, monkeypatch, f'(work / "a.txt").symlink_to({target!r})')
    code, result = go(tmp_path, capsys, spec)
    assert code == 1 and "must name editable files" in result["reason"]
    assert not any(e.get("released") for e in events(result))
    assert [e["agent"] for e in events(result) if e["kind"] == "agent_started"] == [
        "plan-1",
        "b1.build-1",
    ]
    assert (repo / "README.md").read_text() == "# project\n"


@pytest.mark.parametrize(
    "request_text",
    [
        "Implement a.txt and b.txt. Split the work across two builders.",
        "Run a swarm of agents that gets this repo into a working tested state.",
    ],
)
def test_automatic_split_can_accept_the_reviewed_merge(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, request_text: str
) -> None:
    install_codex(
        tmp_path,
        monkeypatch,
        """
if "## Your part" in prompt:
    part = prompt.split("## Your part")[1]
    name = "a.txt" if "a.txt" in part else "b.txt"
    (work / name).write_text(name[0].upper())
else:
    reply = json.dumps({"parts": [
        {"task": "Write a.txt holding A", "files": ["a.txt"]},
        {"task": "Write b.txt holding B", "files": ["b.txt"]}]})
""",
    )
    install_scope_reviewer(tmp_path)
    (repo / "tests/test_it.py").write_text(
        "from pathlib import Path\ndef test_both():\n"
        "    assert Path('a.txt').read_text() + Path('b.txt').read_text() == 'AB'\n"
    )
    sh(repo, "commit", "-qam", "Require both parts")
    plan = intent.resolve(
        tmp_path / "runs",
        {
            "conversational": True,
            "models": ["codex:fixture", "claude:fixture"],
            "draft": {
                "repo": str(repo),
                "plan": "codex:fixture",
                "checks": [f"tests={PY} -m pytest -q"],
            },
            "text": request_text,
        },
    )
    assert plan["intent"] == "engineering"
    code, result = go(tmp_path, capsys, plan["spec"])
    assert code == 0 and result["winner"] == "m", result["reason"]
    assert result["independent"] == {"m.review": True}
    assert result["calls"] == 4
    starts = [e for e in events(result) if e["kind"] == "agent_started"]
    assert all("Stage coordinates this team" in e["system"] for e in starts)
    review = starts[-1]["task"]
    assert f"## Stage checks on {result['revision']}" in review
    assert f'- tests PASS "{PY} -m pytest -q"' in review
    assert '"changed_files": ["a.txt"]' in review and '"changed_files": ["b.txt"]' in review
    assert not (repo / "a.txt").exists() and not (repo / "b.txt").exists()
    delivery.accept(Path(result["run_dir"]), result["revision"], ["a.txt", "b.txt"])
    assert sh(repo, "rev-parse", "HEAD").strip() == result["revision"]
    assert (repo / "a.txt").read_text() + (repo / "b.txt").read_text() == "AB"


@pytest.mark.parametrize("advance", [False, True])
def test_split_review_distinguishes_a_missing_part_from_inherited_changes(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, advance: bool
) -> None:
    install_codex(
        tmp_path,
        monkeypatch,
        """
if "Write A" in prompt.split("## Your part")[1]:
    (work / "a.txt").write_text("A")
else:
    reply = "I also finished b.txt"
""",
    )
    spec = split_spec(repo, "test -f a.txt")
    parts = [
        {"id": "first", "task": "Write A", "files": ["a.txt"]},
        {"id": "second", "task": "Write B", "files": ["b.txt"], "depends_on": ["first"]},
    ]
    spec["nodes"][0]["script"] = [json.dumps({"parts": parts})]
    verdict = SCOPE_APPROVE if advance else refuse("B missing")
    spec["nodes"].insert(
        4, {"id": "review", "kind": "review", "model": "scripted", "script": [verdict]}
    )
    spec["edges"][-1]["to"] = "review"
    spec["edges"].append({"from": "review", "to": "deliver", "when": "approved"})
    folder = tmp_path / "runs" / "split-review"
    folder.mkdir(parents=True)

    def move(event: dict[str, Any]) -> None:
        if advance and event["kind"] == "step_started" and event["step"] == "review":
            sh(folder / "m/work", "commit", "-q", "--allow-empty", "-m", "Later revision")

    base = sh(repo, "rev-parse", "HEAD").strip()
    result = flow.execute(flow.validate(spec), folder, repo=repo, base=base, listener=move)
    assert result["state"] == "failed" and not result["revision"]
    summary = History(folder.parent).get(folder.name)
    assert summary and not result["resumable"] and not summary["resumable"]
    assert result["gates"] == {"both": "stale" if advance else "pass", "review": "fail"}
    review = next(e["task"] for e in events(result) if e["agent"] == "m.review-1" and "task" in e)
    assert "I also finished" not in review
    assert '"assignment": "Write B", "assigned_files": ["b.txt"], "changed_files": []' in review
    records = context.Store(context.store_path(folder.parent, repo)).records()
    handoff = next(
        r for r in records if r["kind"] == "handoff" and r["source"].get("take") == "second"
    )
    assert handoff["paths"] == [] and "Changed: nothing" in handoff["body"]


def test_individual_reviews_cannot_approve_a_subsequent_merge(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(
        tmp_path,
        monkeypatch,
        """
part = prompt.split("## Your part")[1]
(work / ("a.txt" if "a.txt" in part else "b.txt")).write_text("ok")
""",
    )
    spec = split_spec(repo, "test -f a.txt -a -f b.txt")
    spec["nodes"].insert(
        2, {"id": "review", "kind": "review", "model": "scripted", "script": [SCOPE_APPROVE]}
    )
    spec["edges"][1:2] = [
        {"from": "build", "to": "review"},
        {"from": "review", "to": "merge", "when": "pass"},
    ]
    code, result = go(tmp_path, capsys, spec)
    assert code == 4 and result["state"] == "unverified"
    assert result["gates"] == {"review": "stale", "both": "pass"}


def test_takes_that_do_not_merge_end_the_run_and_say_which_files(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(
        tmp_path,
        monkeypatch,
        """
part = prompt.split("## Your part")[1]
(work / "same.txt").write_text("A" if "a.txt" in part else "B")
""",
    )
    code, result = go(tmp_path, capsys, split_spec(repo, "true"))
    assert code == 1 and result["state"] == "failed"
    assert not result["resumable"]
    assert "part-2 does not merge with the takes before it" in result["reason"]
    assert "same.txt" in result["reason"] and sh(repo, "worktree", "list").count("\n") == 1


def test_a_note_and_an_edit_sent_while_it_works_are_acted_on_and_answered(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_ON_SECOND_TRY)
    run_dir = tmp_path / "runs" / "20260101T000000Z-flow-abcdef"
    run_dir.mkdir(parents=True)
    sent: dict[str, str] = {}

    def listener(event: dict[str, Any]) -> None:
        if event["kind"] == "step_finished" and event["step"] == "plan" and not sent:
            sent["note"] = post(run_dir, "note", "all", "Use lower case.")["id"]
            sent["edit"] = post(run_dir, "edit", "build", '{"effort": "high"}')["id"]
            sent["bad"] = post(run_dir, "edit", "build", '{"takes": 3}')["id"]
            sent["edge"] = post(run_dir, "edit", "tests>build", '{"max": 1}')["id"]

    made = flow.validate(build_spec(repo))
    base = sh(repo, "rev-parse", "HEAD").strip()
    result = flow.execute(made, run_dir, repo=repo.resolve(), base=base, listener=listener)
    assert result["state"] == "passed"
    log = list(read_events(run_dir / "events.jsonl"))
    note_events = [
        (e["state"], e["message"], e.get("step"), e.get("by"))
        for e in log
        if e["kind"] == "note" and e.get("re") == sent["note"]
    ]
    receipts = {
        e["re"]: (e["state"], e["message"]) for e in log if e["kind"] == "note" and e.get("re")
    }
    assert receipts[sent["edit"]] == ("applied", "build: effort is high from its next visit")
    assert (
        receipts[sent["bad"]][0] == "refused" and "takes cannot change" in receipts[sent["bad"]][1]
    )
    assert receipts[sent["edge"]] == ("applied", "tests to build: at most 1 times")
    assert note_events[0] == ("received", "Use lower case.", "build", "codex:default")
    assert note_events[1][0] == "answered" and note_events[1][2] == "build"
    builds = [e for e in log if e["kind"] == "agent_started" and ".build-" in e["agent"]]
    assert [e["effort"] for e in builds] == ["high", "high"]
    assert "Use lower case." in builds[0]["task"]
    saved = json.loads((run_dir / "state.json").read_text())
    assert saved["spec"]["nodes"][1]["effort"] == "high"  # the checkpoint carries the change


def test_a_killed_run_is_carried_on_and_what_it_left_running_is_stopped_first(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    marker = tmp_path / "builder.pid"
    install_codex(
        tmp_path,
        monkeypatch,
        f"""
(work / "half.txt").write_text("half done")
Path({str(marker)!r}).write_text(str(os.getpid()))
time.sleep(300)
""",
    )
    path = tmp_path / "flow.json"
    path.write_text(json.dumps(build_spec(repo)))
    process = subprocess.Popen(
        [PY, "-m", "agent_arena", "flow", str(path), "--out", str(tmp_path / "runs"), "--quiet"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        wait_for("the builder to be at work", marker.exists)
        builder = int(wait_for("its pid", lambda: marker.read_text().strip()))
        process.send_signal(signal.SIGKILL)  # no chance to stop anything or write anything
        process.wait(timeout=10)
        run_dir = only_run(tmp_path)
        os.kill(builder, 0)  # the builder it started is still going
        summary = History(tmp_path / "runs").get(run_dir.name)
        assert summary and summary["state"] == "interrupted" and summary["resumable"]

        install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
        code, result = resume(tmp_path, capsys, str(run_dir))
        assert code == 0 and result["state"] == "passed"
        log = events(result)
        resumed = next(e for e in log if e["kind"] == "run_resumed")
        assert resumed["strays"] == 1 and resumed["pid"] == os.getpid()
        with pytest.raises(ProcessLookupError):
            os.kill(builder, 0)
        assert [e["seq"] for e in log] == list(range(1, len(log) + 1))
        # the plan was not made again; the build that was cut short was done again from clean
        assert [e["agent"] for e in log if e["kind"] == "agent_started"] == [
            "plan-1",
            "b1.build-1",
            "b1.build-1",
            "b1.review-1",
        ]
        tree = sh(repo, "ls-tree", "-r", "--name-only", result["branch"])
        assert "answer.txt" in tree and "half.txt" not in tree
    finally:
        if process.poll() is None:
            process.kill()
        with pytest.raises(OSError):
            os.kill(int(marker.read_text()), signal.SIGKILL)


def test_a_failed_run_is_carried_on_with_its_branch_and_its_commits_kept(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """Carrying on must never begin the takes again: that would throw the work away."""
    count = 'n = len(list(work.glob("try-*"))) + 1\n(work / f"try-{n}").write_text("x")\n'
    install_codex(tmp_path, monkeypatch, count + '(work / "answer.txt").write_text("wrong")')
    spec = build_spec(repo)
    spec["edges"][3]["max"] = 1
    spec["task"] += '\nApproved paths: ["answer.txt", "try-1", "try-2", "try-3"]'
    code, result = go(tmp_path, capsys, spec)
    assert code == 1 and result["state"] == "failed" and result["resumable"]
    assert "tests was still failing after going back 1 time(s)" in result["reason"]
    branch = f"team/{Path(result['run_dir']).name}"
    tried = ["team flow: build, visit 2", "team flow: build, visit 1"]
    assert sh(repo, "log", "--format=%s", f"main..{branch}").split("\n")[:2] == tried

    # Carried on with a builder that gets it right: the loop may go round again, and what
    # was committed before is still under the new work.
    install_codex(tmp_path, monkeypatch, count + '(work / "answer.txt").write_text("right")')
    code, again = resume(tmp_path, capsys, result["run_dir"])
    assert code == 0 and again["state"] == "passed" and again["branch"] == branch
    commits = sh(repo, "log", "--format=%s", f"main..{branch}").strip().split("\n")
    assert commits == ["team flow: build, visit 3", *tried]
    assert sh(repo, "show", f"{branch}:answer.txt") == "right"
    files = sh(repo, "ls-tree", "-r", "--name-only", branch).split()
    assert {"try-1", "try-2", "try-3"} <= set(files)
    again_steps = steps(again)
    assert again_steps.count(("plan", "", 1, "pass")) == 1  # not planned again
    assert ("build", "b1", 3, "pass") in again_steps and ("tests", "b1", 4, "pass") in again_steps


def test_one_take_can_be_stopped_and_the_other_is_delivered(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(
        tmp_path,
        monkeypatch,
        """
if "/b1/" in str(work):
    time.sleep(60)
(work / "answer.txt").write_text("right")
""",
    )
    path = tmp_path / "flow.json"
    path.write_text(json.dumps(build_spec(repo, takes=2)))
    codes: list[int] = []
    worker = threading.Thread(
        target=lambda: codes.append(
            cli.main(["flow", str(path), "--out", str(tmp_path / "runs"), "--json"])
        )
    )
    worker.start()
    run_dir = only_run(tmp_path)
    wait_for(
        "the first take to be building",
        lambda: any(
            e["kind"] == "agent_started" and e["agent"] == "b1.build-1"
            for e in read_events(run_dir / "events.jsonl")
        ),
    )
    post(run_dir, "stop", "b1")
    worker.join(timeout=40)
    assert not worker.is_alive()
    result = json.loads(capsys.readouterr().out)
    assert codes == [0] and result["state"] == "passed"
    assert result["branch"] == f"team/{run_dir.name}-b2"
    lanes = {lane["lane"]: (lane["state"], lane["reason"]) for lane in result["lanes"]}
    assert lanes["b1"] == ("stopped", "stopped by you") and lanes["b2"][0] == "parked"
    stopped = [e for e in events(result) if e["kind"] == "note" and e.get("re") == "stop"]
    assert [(e["seat"], e["state"]) for e in stopped] == [("b1", "stopped")]


# --------------------------------------------------------------------------- what is refused


def check(spec: dict[str, Any]) -> str:
    with pytest.raises(ArenaError) as caught:
        flow.validate(spec)
    return str(caught.value)


def test_a_workflow_is_checked_before_anything_runs(tmp_path: Path) -> None:
    one = [answer("x")]
    assert "needs a task" in check({"task": " ", "nodes": one})
    assert "unknown modle" in check(
        {"task": "q", "nodes": [{"id": "a", "kind": "agent", "modle": "x"}]}
    )
    assert "needs a model" in check({"task": "q", "nodes": [{"id": "a", "kind": "agent"}]})
    assert "kind must be one of" in check({"task": "q", "nodes": [{"id": "a", "kind": "magic"}]})
    assert "step id 'b1'" in check({"task": "q", "nodes": [{"id": "b1", "kind": "deliver"}]})
    assert "two steps are called answer" in check({"task": "q", "nodes": one * 2})
    orphan = {"task": "q", "nodes": [*one, {"id": "deliver", "kind": "deliver"}]}
    assert "deliver can never be reached" in check(orphan)
    gate = {"id": "verify", "kind": "verify", "command": "true"}
    always = {
        "task": "q",
        "nodes": [*one, gate],
        "edges": [{"from": "answer", "to": "verify"}, {"from": "verify", "to": "answer"}],
    }
    assert "verify is a gate" in check(always)
    branch = {
        "task": "q",
        "nodes": [*one, gate],
        "edges": [{"from": "answer", "to": "verify", "when": "fail"}],
    }
    assert "has no failing outcome" in check(branch)
    both = {"id": "verify", "kind": "verify", "command": "true", "model": "scripted"}
    assert "give one of them" in check({"task": "q", "nodes": [*one, both]})
    no_repo = {"task": "q", "nodes": [{"id": "build", "kind": "build", "model": "codex"}]}
    assert "works in a repository" in check(no_repo)
    assert "provider must be one of claude, codex" in check(
        {"task": "q", "repo": ".", "nodes": [{"id": "build", "kind": "build", "model": "openai:x"}]}
    )
    assert "must end in a deliver step" in check({**no_repo, "repo": "."})
    shadowed = {
        "task": "q",
        "nodes": [*one, gate, {"id": "deliver", "kind": "deliver"}],
        "edges": [
            {"from": "answer", "to": "verify"},
            {"from": "verify", "to": "answer", "when": "fail"},
            {"from": "verify", "to": "deliver", "when": "fail"},
        ],
    }
    assert "can never be taken" in check(shadowed)
    assert "limits: calls must be between" in check(
        {"task": "q", "nodes": one, "limits": {"calls": 0}}
    )
    assert "limits: unknown hours" in check({"task": "q", "nodes": one, "limits": {"hours": 1}})


def test_what_a_take_may_and_may_not_do_is_checked(repo: Path) -> None:
    spec = build_spec(repo)
    spec["edges"].append({"from": "review", "to": "plan", "when": "refused"})
    spec["edges"][5]["max"] = 1
    assert "a take can loop back as far as build, no further" in check(spec)
    spec = build_spec(repo, split=True, takes=2)
    assert "split shares the work out" in check(spec)
    spec = build_spec(repo)
    spec["nodes"].append({"id": "again", "kind": "build", "model": "codex", "takes": 2})
    spec["edges"].append({"from": "review", "to": "again", "when": "refused"})
    spec["edges"].append({"from": "again", "to": "tests"})
    spec["edges"][5]["max"] = 1
    assert "only the first build step (build) makes takes" in check(spec)


def test_every_loop_is_bounded_and_the_file_can_be_checked_without_running(
    repo: Path, tmp_path: Path, capsys: Any
) -> None:
    spec = build_spec(repo)
    del spec["edges"][3]["max"]
    made = flow.validate({**spec, "limits": {"rounds": 4}})
    assert made.bounds["tests>build:fail"] == 4 and made.bounds["review>build:fail"] == 2
    assert made.bounds["plan>build:pass"] is None and made.lanes == ("b1",)
    assert flow.validate(made.spec).spec == made.spec  # what is kept can be read back
    path = tmp_path / "flow.json"
    path.write_text(json.dumps(spec))
    assert cli.main(["flow", str(path), "--check-only"]) == 0
    said = capsys.readouterr().out
    assert "tests -> build when it fails, at most 3 times" in said
    assert "ends passed only if tests, review pass" in said
    assert not (tmp_path / "runs").exists()
    path.write_text("{not json")
    assert cli.main(["flow", str(path)]) == 2 and "not valid JSON" in capsys.readouterr().err


@pytest.mark.usefixtures("offline_cli")
def test_a_workflow_that_comes_with_the_tool_is_run_by_name_with_settings_of_your_own(
    tmp_path: Path, capsys: Any
) -> None:
    argv = ["flow", "verified-answer", "--out", str(tmp_path / "runs"), "--json"]
    assert cli.main(argv) == 2 and "needs a task" in capsys.readouterr().err
    argv += ["--task", "What is six times seven?"]
    argv += ["--set", "solve.model=scripted", "--set", 'solve.script=["FINAL ANSWER: 42"]']
    argv += ["--set", "second.model=scripted", "--set", f"second.script=[{json.dumps(APPROVE)}]"]
    assert cli.main([*argv, "--set", "nobody.model=scripted"]) == 2
    assert "no step called nobody" in capsys.readouterr().err
    assert cli.main(argv) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["state"] == "passed" and result["gates"] == {"second": "pass"}
    assert result["final"] == "42"
    assert cli.main(["flow", "no-such-workflow"]) == 2
    assert "cannot read the workflow" in capsys.readouterr().err


def test_the_tools_own_workflows_name_parts_and_each_part_goes_to_a_model_that_is_there() -> None:
    from agent_arena import workflows

    both = workflows.roles(["codex:astra", "claude:sonnet"])
    assert (both["builder"], both["planner"], both["reviewer"]) == (
        "codex:astra",
        "claude:sonnet",
        "claude:sonnet",
    )  # whoever judges is from the other provider
    assert (both["lead"], both["verifier"]) == ("claude:sonnet", "codex:astra")
    assert both["builders"] == ["codex:astra", "claude:sonnet"] and len(both["workers"]) == 3
    alone = workflows.roles(["claude:sonnet"])
    assert alone["reviewer"] == alone["builder"] == "claude:sonnet"
    assert alone["builders"] == ["claude:sonnet", "claude:sonnet"]  # two takes all the same
    with pytest.raises(ArenaError, match="no model is ready"):
        workflows.roles([])

    named = {entry["name"]: entry for entry in workflows.built_in()}
    assert {"engineering", "parallel", "swarm", "verified-answer"} <= set(named)
    spec = named["parallel"]["spec"]
    checks = ["tests=python3 -m pytest -q", "Lint it=ruff check ."]
    made = flow.validate({**workflows.fill(spec, both, checks), "task": "t", "repo": "."})
    assert made.check_group == ("tests", "lint-it")
    assert [node.id for node in made.nodes.values()] == [
        "plan",
        "build",
        "tests",
        "lint-it",
        "review",
        "deliver",
    ]
    assert made.nodes["build"].takes == 2 and made.nodes["lint-it"].command == (
        "ruff",
        "check",
        ".",
    )
    edges = {(e.source, e.target, e.when) for e in made.edges}
    assert ("tests", "lint-it", "pass") in edges and ("lint-it", "review", "pass") in edges
    assert ("tests", "build", "fail") in edges and ("lint-it", "build", "fail") in edges
    # With nothing to test the work, the review is what stands between a build and delivery.
    bare = flow.validate({**workflows.fill(spec, both, []), "task": "t", "repo": "."})
    assert "tests" not in bare.nodes and ("build", "review", "pass") in {
        (e.source, e.target, e.when) for e in bare.edges
    }
    for name in ("engineering", "swarm", "verified-answer"):  # each fills and passes the check
        filled = workflows.fill(named[name]["spec"], both, ["tests=true"])
        assert workflows.check(filled)["spec"]["nodes"]


def test_a_template_run_from_a_terminal_must_be_given_the_projects_test_command(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    from agent_arena import recipe

    monkeypatch.setattr(recipe, "ready_models", lambda: ["codex:default", "scripted"])
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
    argv = ["flow", "engineering", "--task", "Write the right answer.", "--repo", str(repo)]
    argv += ["--out", str(tmp_path / "runs"), "--json"]
    assert cli.main(argv) == 2
    assert "give it with --set tests.command=" in capsys.readouterr().err
    reply = f"review.script=[{json.dumps(SCOPE_APPROVE)}]"
    assert cli.main([*argv, "--set", f"tests.command={IS_RIGHT}", "--set", reply]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["state"] == "passed" and result["gates"] == {"tests": "pass", "review": "pass"}
    asked = {e["agent"]: e["provider"] for e in events(result) if e["kind"] == "agent_started"}
    assert asked == {"plan-1": "scripted", "b1.build-1": "codex", "b1.review-1": "scripted"}


# --------------------------------------------------------------------------- parts that need others
#
# The experiment an outside review ran on the December engine (snapshot d904230e), here on this
# one. A repository holds schema version 1 and a fixed test that wants version 2 with a client
# that agrees. Three parts: one changes the schema, one writes the client from the schema it can
# see, one writes an unrelated note. Only the provider is a stand-in: the client really reads
# the file in its own checkout.

CONTRACT = (
    "import unittest\n"
    "class Contract(unittest.TestCase):\n"
    "    def test_latest_schema(self):\n"
    "        from schema import VERSION\n"
    "        from client import EXPECTED\n"
    "        self.assertEqual(VERSION, 2)\n"
    "        self.assertEqual(EXPECTED, VERSION)\n"
)
THREE_WORKERS = """
part = prompt.split("## Your part")[1]
time.sleep(0.4)  # long enough that work done side by side is seen to overlap
if "schema.py to version 2" in part:
    (work / "schema.py").write_text("VERSION = 2\\n")
elif "client.py" in part:
    seen = int((work / "schema.py").read_text().split("=")[1])
    (work / "client.py").write_text(f"EXPECTED = {seen}\\n")
    reply = f"saw schema version {seen}"
else:
    (work / "notes.txt").write_text("Independent.\\n")
"""


@pytest.fixture
def contract(tmp_path: Path) -> Path:
    path = tmp_path / "contract"
    (path / "tests").mkdir(parents=True)
    (path / "schema.py").write_text("VERSION = 1\n")
    (path / "tests" / "test_contract.py").write_text(CONTRACT)
    (path / ".gitignore").write_text("__pycache__/\n")
    sh(path, "init", "-q", "-b", "main")
    sh(path, "add", "-A")
    sh(path, "commit", "-q", "-m", "Schema v1 and a fixed acceptance test")
    return path


def contract_spec(repo: Path, client_needs: list[str]) -> dict[str, Any]:
    parts = [
        {"id": "schema", "task": "Set schema.py to version 2.", "files": ["schema.py"]},
        {
            "id": "client",
            "task": "Write client.py: pin EXPECTED to the schema version you can see.",
            "files": ["client.py"],
            "context": ["schema.py"],
            "depends_on": client_needs,
        },
        {"id": "notes", "task": "Write an unrelated note in notes.txt.", "files": ["notes.txt"]},
    ]
    plan = "Three parts.\n" + json.dumps({"parts": parts})
    test = f"{PY} -m unittest discover -s tests -q"
    return {
        "task": "Make the client and the schema agree on version 2.",
        "repo": str(repo),
        "nodes": [
            {"id": "plan", "kind": "plan", "model": "scripted", "script": [plan]},
            {"id": "build", "kind": "build", "model": "codex", "takes": 3, "split": True},
            {"id": "merge", "kind": "merge"},
            {"id": "contract", "kind": "check", "command": test},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [
            {"from": "plan", "to": "build"},
            {"from": "build", "to": "merge"},
            {"from": "merge", "to": "contract"},
            {"from": "contract", "to": "deliver", "when": "pass"},
        ],
        "limits": {"retries": 0},
    }


def build_times(result: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """When each take's build began and ended, by the name of its part."""
    began: dict[str, str] = {}
    spans: dict[str, tuple[str, str]] = {}
    for e in events(result):
        if e["kind"] == "step_started" and e["step"] == "build":
            began[e["lane"]] = e["time"]
        elif e["kind"] == "step_finished" and e["step"] == "build":
            spans[e["lane"]] = (began[e["lane"]], e["time"])
    names = {lane["lane"]: lane.get("part") or lane["lane"] for lane in result["lanes"]}
    return {names[lane]: span for lane, span in spans.items()}


def said_by(result: dict[str, Any], part: str) -> str:
    lane = next(lane["lane"] for lane in result["lanes"] if lane.get("part") == part)
    done = [
        e
        for e in events(result)
        if e["kind"] == "agent_finished" and e["agent"].startswith(f"{lane}.")
    ]
    return str(done[-1]["text"])


def test_a_part_that_reads_anothers_output_without_depending_on_it_gets_the_old_version(
    contract: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, THREE_WORKERS)
    code, result = go(tmp_path, capsys, contract_spec(contract, client_needs=[]))
    # The client was shown the schema as it stood, and the fixed test caught it.
    assert said_by(result, "client") == "saw schema version 1"
    assert code == 1 and result["state"] == "failed" and result["gates"] == {"contract": "fail"}
    assert result["resumable"]
    assert not result["branch"]  # nothing stale was delivered
    failed = next(e for e in events(result) if e["kind"] == "check" and e["status"] == "FAIL")
    assert failed["name"] == "m.contract"
    # It was said before any builder was started, naming both parts and the file.
    log = events(result)
    warned = [e for e in log if e["kind"] == "note" and e.get("warning") == "handoff"]
    assert [(e["reader"], e["writer"], e["paths"]) for e in warned] == [
        ("client", "schema", ["schema.py"])
    ]
    assert "add schema to client's depends_on" in warned[0]["message"]
    first_builder = next(
        e["seq"] for e in log if e["kind"] == "agent_started" and ".build-" in e["agent"]
    )
    assert warned[0]["seq"] < first_builder
    # All three were side by side.
    spans = build_times(result)
    assert max(start for start, _ in spans.values()) < min(end for _, end in spans.values())
    code, retried = resume(tmp_path, capsys, result["run_dir"])
    assert code == 1 and retried["calls"] == result["calls"]
    assert steps(retried)[-1] == ("contract", "m", 2, "fail")


def test_a_part_that_depends_on_another_starts_from_its_accepted_result_and_the_rest_overlap(
    contract: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, THREE_WORKERS)
    code, result = go(tmp_path, capsys, contract_spec(contract, client_needs=["schema"]))
    assert said_by(result, "client") == "saw schema version 2"
    assert code == 0 and result["state"] == "passed" and result["gates"] == {"contract": "pass"}
    log = events(result)
    assert not [e for e in log if e["kind"] == "note" and e.get("warning") == "handoff"]
    spans = build_times(result)
    # The independent part still ran beside the schema; the client waited for the schema.
    assert max(spans["schema"][0], spans["notes"][0]) < min(spans["schema"][1], spans["notes"][1])
    assert spans["client"][0] >= spans["schema"][1]
    # It was released on the schema's recorded revision, and says which.
    lanes = {lane.get("part"): lane for lane in result["lanes"] if lane.get("part")}
    schema_tip = sh(contract, "rev-parse", lanes["schema"]["branch"]).strip()
    assert lanes["client"]["based_on"] == {"schema": schema_tip}
    records = context.Store(context.store_path(Path(result["run_dir"]).parent, contract)).records()
    handoff = next(
        r for r in records if r["kind"] == "handoff" and r["source"].get("take") == "client"
    )
    assert handoff["paths"] == ["client.py"] and "schema.py" not in handoff["body"]
    released = next(e for e in log if e["kind"] == "note" and e.get("released") == "client")
    assert released["based_on"] == {"schema": schema_tip}
    assert sh(contract, "merge-base", "--is-ancestor", schema_tip, lanes["client"]["branch"]) == ""
    run = Path(result["run_dir"]).name
    assert sh(contract, "show", f"team/{run}:client.py") == "EXPECTED = 2\n"
    assert sh(contract, "show", f"team/{run}:notes.txt") == "Independent.\n"


def test_the_planner_is_asked_once_to_settle_an_open_handoff_and_a_plan_that_cannot_run_is_refused(
    contract: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, THREE_WORKERS)
    loose = contract_spec(contract, client_needs=[])["nodes"][0]["script"][0]
    tight = contract_spec(contract, client_needs=["schema"])["nodes"][0]["script"][0]
    spec = contract_spec(contract, client_needs=[])
    spec["nodes"][0]["script"] = [loose, tight]
    spec["limits"]["retries"] = 1  # this test explicitly permits the second attempt
    code, result = go(tmp_path, capsys, spec)
    assert (
        code == 0
        and result["state"] == "passed"
        and said_by(result, "client") == "saw schema version 2"
    )
    log = events(result)
    asked = [e for e in log if e["kind"] == "agent_started" and e["agent"].startswith("plan-1")]
    assert [e["agent"] for e in asked] == ["plan-1", "plan-1.again"]
    assert "## What was wrong with the plan you gave" in asked[1]["task"]
    assert "add schema to client's depends_on" in asked[1]["task"]
    assert not [e for e in log if e["kind"] == "note" and e.get("warning") == "handoff"]

    circle = json.loads(tight.split("\n", 1)[1])
    circle["parts"][0]["depends_on"] = ["client"]
    spec["nodes"][0]["script"] = ["A plan.\n" + json.dumps(circle)]
    code, result = go(tmp_path, capsys, spec)
    assert code == 1 and "wait for each other in a circle" in result["reason"]
    assert not result["resumable"]
    started = [e["agent"] for e in events(result) if e["kind"] == "agent_started"]
    assert started == [
        "plan-1",
        "plan-1.again",
    ]  # no builder was started for a plan that cannot run

    spec["limits"]["retries"] = 0
    spec["nodes"][0]["script"].append(tight)
    code, result = go(tmp_path, capsys, spec)
    assert code == 1 and "wait for each other in a circle" in result["reason"]
    assert [e["agent"] for e in events(result) if e["kind"] == "agent_started"] == ["plan-1"]


def test_independence_required_by_the_workflow_is_enforced_before_review(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
    spec = build_spec(repo, role="Follow the project conventions.")
    spec["nodes"][3] = {"id": "review", "kind": "review", "model": "codex", "independent": True}
    code, result = go(tmp_path, capsys, spec)
    assert code == 1 and "independent" in result["reason"] and not result["ok"]
    started = [e for e in events(result) if e["kind"] == "agent_started"]
    assert [e["agent"] for e in started] == ["plan-1", "b1.build-1"]
    assert "Follow the project conventions." in started[-1]["system"]


def test_a_part_whose_dependency_failed_is_never_started_and_the_rest_are_not_held_up(
    contract: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    broken = THREE_WORKERS.replace(
        '(work / "schema.py").write_text("VERSION = 2\\n")', "sys.exit(7)"
    )
    assert broken != THREE_WORKERS
    install_codex(tmp_path, monkeypatch, broken)
    code, result = go(tmp_path, capsys, contract_spec(contract, client_needs=["schema"]))
    assert code == 1 and result["state"] == "failed"
    lanes = {lane["part"]: lane for lane in result["lanes"]}
    assert lanes["schema"]["state"] == "failed" and lanes["notes"]["state"] == "parked"
    assert not result["resumable"]
    assert lanes["client"]["state"] == "failed" and lanes["client"]["builds"] == 0
    assert "it needs schema, which did not finish" in lanes["client"]["reason"]
    built = [
        e["agent"]
        for e in events(result)
        if e["kind"] == "agent_started" and ".build-" in e["agent"]
    ]
    assert sorted(built) == ["b1.build-1", "b3.build-1"]  # the client's builder was never called


def test_held_parts_behind_a_failed_builder_cannot_resume(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, "sys.exit(7)")
    spec = split_spec(repo, "test -f a.txt")
    parts = [
        {"id": str(i), "task": f"Part {i}", "depends_on": [str(i + 1)] if i < 4 else []}
        for i in range(1, 5)
    ]
    spec["nodes"][0]["script"] = [json.dumps({"parts": parts})]
    spec["nodes"][1]["takes"] = len(parts)
    spec["limits"] = {"retries": 0}
    code, result = go(tmp_path, capsys, spec)
    assert code == 1 and result["calls"] == 2 and not result["resumable"]


@pytest.mark.parametrize("individual", [False, True])
def test_a_held_part_is_released_after_the_run_is_stopped_and_carried_on(
    contract: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, individual: bool
) -> None:
    slow = THREE_WORKERS.replace(
        "time.sleep(0.4)", 'time.sleep(60 if "schema.py to version 2" in part else 0.1)'
    )
    install_codex(tmp_path, monkeypatch, slow)
    path = tmp_path / "flow.json"
    path.write_text(json.dumps(contract_spec(contract, client_needs=["schema"])))
    codes: list[int] = []
    worker = threading.Thread(
        target=lambda: codes.append(
            cli.main(["flow", str(path), "--out", str(tmp_path / "runs"), "--json"])
        )
    )
    worker.start()
    run_dir = only_run(tmp_path)
    wait_for(
        "the independent part to be done",
        lambda: any(
            e["kind"] == "step_finished" and e["lane"] == "b3"
            for e in read_events(run_dir / "events.jsonl")
        ),
    )
    if individual:
        post(run_dir, "stop", "b1")
    else:
        request_stop(run_dir)
    worker.join(timeout=30)
    stopped = json.loads(capsys.readouterr().out)
    if individual:
        assert codes == [1] and stopped["state"] == "failed"
    else:
        assert codes == [3] and stopped["state"] == "stopped"
    assert stopped["resumable"]
    states = {lane["part"]: lane["state"] for lane in stopped["lanes"]}
    assert states == {"schema": "stopped", "client": "held", "notes": "parked"}

    install_codex(tmp_path, monkeypatch, THREE_WORKERS)
    code, result = resume(tmp_path, capsys, str(run_dir))
    assert (
        code == 0
        and result["state"] == "passed"
        and said_by(result, "client") == "saw schema version 2"
    )
    built = [
        e["agent"]
        for e in events(result)
        if e["kind"] == "agent_started" and ".build-" in e["agent"]
    ]
    assert built.count("b3.build-1") == 1  # what was finished is not done again


def test_a_pass_counts_only_for_the_version_of_the_work_it_was_given(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """Tests pass, the review sends the work to a fixer, and the fixed work skips the tests."""
    install_codex(
        tmp_path,
        monkeypatch,
        '(work / "answer.txt").write_text("right")\n'
        '(work / "more.txt").write_text(str(len(prompt)))\n',
    )
    spec = build_spec(repo)
    spec["nodes"].insert(4, {"id": "fix", "kind": "build", "model": "codex"})
    spec["nodes"][3]["script"] = [refuse("tidy it"), SCOPE_APPROVE]
    spec["edges"] = [
        {"from": "plan", "to": "build"},
        {"from": "build", "to": "tests"},
        {"from": "tests", "to": "review", "when": "pass"},
        {"from": "review", "to": "deliver", "when": "approved"},
        {"from": "review", "to": "fix", "when": "refused", "max": 2},
        {"from": "fix", "to": "review"},
    ]
    code, result = go(tmp_path, capsys, spec)
    assert code == 4 and result["state"] == "unverified" and not result["ok"]
    assert result["gates"] == {"tests": "stale", "review": "pass"}
    first, second = [
        e for e in events(result) if e["kind"] == "agent_started" and e["step"] == "review"
    ]
    assert "- tests PASS" in first["task"]
    assert first["revision"] != second["revision"]
    assert "- tests PASS" not in second["task"]
    assert "No command verdicts on this revision" in second["task"]
    assert "tests passed an earlier version of the work, not the one delivered" in result["reason"]
    # Sent back through the tests instead, the same work is verified.
    spec["edges"][5] = {"from": "fix", "to": "tests"}
    code, result = go(tmp_path, capsys, spec)
    assert code == 0 and result["gates"] == {"tests": "pass", "review": "pass"}


def test_an_answer_changed_after_it_was_verified_is_not_called_verified(
    tmp_path: Path, capsys: Any
) -> None:
    spec = {
        "task": "q",
        "nodes": [
            answer("FINAL ANSWER: 42"),
            {"id": "second", "kind": "verify", "model": "scripted", "script": [APPROVE]},
            {"id": "polish", "kind": "agent", "model": "scripted", "script": ["FINAL ANSWER: 43"]},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [
            {"from": "answer", "to": "second"},
            {"from": "second", "to": "polish", "when": "approved"},
            {"from": "polish", "to": "deliver"},
        ],
    }
    code, result = go(tmp_path, capsys, spec)
    assert code == 4 and result["state"] == "unverified" and result["final"] == "43"
    assert result["gates"] == {"second": "stale"}


def test_a_run_is_worked_by_one_process_at_a_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, "time.sleep(60)")
    spec = {"task": "q", "nodes": [{"id": "slow", "kind": "agent", "model": "codex"}]}
    path = tmp_path / "flow.json"
    path.write_text(json.dumps(spec))
    worker = threading.Thread(
        target=lambda: cli.main(["flow", str(path), "--out", str(tmp_path / "runs"), "--json"])
    )
    worker.start()
    try:
        run_dir = only_run(tmp_path)
        wait_for("the checkpoint", (run_dir / "state.json").is_file)
        before = (run_dir / "events.jsonl").read_text()
        # The friendly refusal: it can be seen to be going.
        assert cli.main(["flow", "--resume", str(run_dir), "--out", str(tmp_path / "runs")]) == 2
        assert "is still running" in capsys.readouterr().err
        # And the one that holds whatever was seen: the claim itself cannot be taken twice.
        with pytest.raises(ArenaError, match="is being run by another process"):
            flow.execute(flow.validate({**spec, "task": "q"}), run_dir, repo=None, base="")
        assert (run_dir / "events.jsonl").read_text().startswith(before)  # nothing was written
    finally:
        request_stop(only_run(tmp_path))
        worker.join(timeout=30)
    capsys.readouterr()
    assert not worker.is_alive()


def test_a_workflow_that_needs_a_tool_this_machine_lacks_is_refused_before_anything_is_spent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", f"{empty}{os.pathsep}/usr/bin{os.pathsep}/bin")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    spec = {
        "task": "q",
        "nodes": [
            answer("x"),
            {"id": "second", "kind": "verify", "model": "codex"},
            {"id": "third", "kind": "verify", "model": "openai:gpt"},
        ],
        "edges": [
            {"from": "answer", "to": "second"},
            {"from": "second", "to": "third", "when": "pass"},
        ],
    }
    path = tmp_path / "flow.json"
    path.write_text(json.dumps(spec))
    assert cli.main(["flow", str(path), "--out", str(tmp_path / "runs")]) == 2
    said = capsys.readouterr().err
    assert "cannot start here" in said and "second: the codex command is not installed" in said
    assert "third: OPENAI_API_KEY is not set" in said
    assert not (tmp_path / "runs").exists()  # no run was made, and no model was called


def test_work_committed_just_before_a_kill_is_not_asked_for_or_committed_again(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(
        tmp_path,
        monkeypatch,
        """
if "## The change" in prompt:
    time.sleep(60)
(work / "answer.txt").write_text("right")
""",
    )
    spec = build_spec(repo)
    spec["nodes"][3] = {"id": "review", "kind": "review", "model": "codex"}
    path = tmp_path / "flow.json"
    path.write_text(json.dumps(spec))
    worker = threading.Thread(
        target=lambda: cli.main(["flow", str(path), "--out", str(tmp_path / "runs"), "--json"])
    )
    worker.start()
    run_dir = only_run(tmp_path)
    wait_for(
        "the review to start",
        lambda: any(
            e["kind"] == "agent_started" and e["agent"] == "b1.review-1"
            for e in read_events(run_dir / "events.jsonl")
        ),
    )
    request_stop(run_dir)
    worker.join(timeout=30)
    capsys.readouterr()
    # As if the kill had come after the build's commit and before that was written down.
    saved = json.loads((run_dir / "state.json").read_text())
    lane = saved["walkers"]["b1"]
    assert lane["cursor"] == "review" and lane["builds"] == 1
    lane.update(cursor="build", builds=0, visits={}, gates={}, judged={}, built_by=[])
    flow.write_checkpoint(run_dir, saved)

    install_codex(
        tmp_path,
        monkeypatch,
        'review = "## The change" in prompt\n'
        'reply = json.dumps(dict(approved=True,scope_ok=True,findings=[])) if review else "-"\n'
        'if not review:\n    (work / "answer.txt").write_text("written twice")\n',
    )
    # The interrupted dispatch was the last available call. Recognize the
    # existing commit and run its checks without re-dispatching a builder.
    code, limited = resume(
        tmp_path, capsys, str(run_dir), "--limit", f"calls={saved['spent']['calls']}"
    )
    assert code == 3 and limited["state"] == "out of budget"
    recovered = json.loads((run_dir / "state.json").read_text())["walkers"]["b1"]
    assert recovered["cursor"] == "review" and recovered["built_by"] == ["codex:default"]
    code, result = resume(tmp_path, capsys, str(run_dir), "--limit", "calls=10")
    assert code == 0 and result["state"] == "passed"
    assert result["independent"] == {"b1.review": False}
    log = events(result)
    assert [e["agent"] for e in log if e["kind"] == "agent_started"].count("b1.build-1") == 1
    assert any(
        "was already committed when the run was cut short" in e["message"]
        for e in log
        if e["kind"] == "note"
    )
    assert sh(repo, "show", f"{result['branch']}:answer.txt") == "right"
    commits = sh(repo, "log", "--format=%s", f"main..{result['branch']}").strip().split("\n")
    assert commits == ["team flow: build, visit 1"]


def test_a_review_by_the_builders_own_provider_is_said_not_to_be_independent(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(
        tmp_path,
        monkeypatch,
        """
if "## The change" in prompt:
    reply = json.dumps({"approved": True, "scope_ok": True, "findings": []})
else:
    (work / "answer.txt").write_text("right")
    (work / "extra.txt").write_text("not asked for")
""",
    )
    spec = build_spec(repo)
    spec["nodes"][3] = {"id": "review", "kind": "review", "model": "codex:other"}
    code, result = go(tmp_path, capsys, spec)
    assert code == 0 and result["independent"] == {"b1.review": False}
    assert result["lanes"][0]["built_by"] == ["codex:default"]
    notes = [e for e in events(result) if e["kind"] == "note" and e.get("warning") == "review"]
    assert len(notes) == 1 and "a second look, not an independent one" in notes[0]["message"]
    spec["nodes"][3] = {
        "id": "review",
        "kind": "review",
        "model": "scripted",
        "script": [SCOPE_APPROVE],
    }
    code, result = go(tmp_path, capsys, spec)
    assert result["independent"] == {"b1.review": True}


def test_a_part_that_writes_outside_what_it_declared_is_noticed(
    contract: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    meddling = (
        THREE_WORKERS
        + '\nif "notes.txt" in part:\n    (work / "schema.py").write_text("VERSION = 2\\n")\n'
    )
    install_codex(tmp_path, monkeypatch, meddling)
    code, result = go(tmp_path, capsys, contract_spec(contract, client_needs=["schema"]))
    warned = [e for e in events(result) if e["kind"] == "note" and e.get("warning") == "undeclared"]
    assert [(e["part"], e["paths"]) for e in warned] == [("notes", ["schema.py"])]
    assert "which its part did not say it would write" in warned[0]["message"]
    assert code == 1 and "Scope approval required" in result["reason"]


def test_set_keeps_words_as_words(tmp_path: Path, capsys: Any) -> None:
    spec = {"task": "q", "nodes": [answer("x"), {"id": "ok", "kind": "verify", "command": "false"}]}
    spec["edges"] = [{"from": "answer", "to": "ok"}]
    path = tmp_path / "flow.json"
    path.write_text(json.dumps(spec))
    argv = [
        "flow",
        str(path),
        "--out",
        str(tmp_path / "runs"),
        "--json",
        "--set",
        "ok.command=true",
    ]
    assert cli.main(argv) == 0 and json.loads(capsys.readouterr().out)["gates"] == {"ok": "pass"}


def test_judge_rejection_summary_selects_first_unmet_requirement_over_positive_finding(
    tmp_path: Path, capsys: Any
) -> None:
    verdict = json.dumps(
        {
            "approved": False,
            "findings": [
                "The arithmetic in all three parts is correct.",
                "Researchers did not exchange reports before reconciling.",
                "The reply exceeded six lines.",
            ],
        }
    )
    spec = {
        "task": "Replicate the calculation across three researchers.",
        "nodes": [
            answer("FINAL ANSWER: 42", "FINAL ANSWER: 42"),
            {"id": "verify", "kind": "verify", "model": "scripted", "script": [verdict]},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [
            {"from": "answer", "to": "verify"},
            {"from": "verify", "to": "deliver", "when": "approved"},
            {"from": "verify", "to": "answer", "when": "refused", "max": 1},
        ],
    }
    code, result = go(tmp_path, capsys, spec)
    assert code == 1 and result["state"] == "failed"
    assert "Researchers did not exchange reports before reconciling." in result["reason"]
    assert "The arithmetic in all three parts is correct." not in result["reason"]
    summary_text = (Path(result["run_dir"]) / "summary.md").read_text()
    assert "Researchers did not exchange reports before reconciling." in summary_text
    # Repair prompt still receives all three findings so nothing is lost.
    repair = [
        e for e in events(result) if e["kind"] == "agent_started" and e["agent"] == "answer-2"
    ][0]
    assert "The arithmetic in all three parts is correct." in repair["task"]
    assert "Researchers did not exchange reports before reconciling." in repair["task"]


def test_late_green_review_after_repair_is_rejected_and_empty_worker_exit_cannot_deliver(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    # 1. Worker exit 0 without changing any files cannot pass deliver.
    install_codex(tmp_path, monkeypatch, "pass  # exits 0 without touching any file")
    noop_spec = {
        "task": "Create answer.txt",
        "repo": str(repo),
        "nodes": [
            {"id": "build", "kind": "build", "model": "codex"},
            {"id": "tests", "kind": "check", "command": "true"},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [
            {"from": "build", "to": "tests"},
            {"from": "tests", "to": "deliver", "when": "pass"},
        ],
    }
    code, noop_res = go(tmp_path, capsys, noop_spec)
    assert code == 1 and noop_res["state"] == "failed" and not noop_res["ok"]
    assert "without changing any files" in noop_res["reason"]

    # Empty agent output with exit 0 also fails instead of passing empty text downstream.
    empty_agent_spec = {
        "task": "Explain the result",
        "nodes": [answer("   "), {"id": "deliver", "kind": "deliver"}],
        "edges": [{"from": "answer", "to": "deliver"}],
    }
    code_empty, empty_res = go(tmp_path, capsys, empty_agent_spec)
    assert code_empty == 1 and empty_res["state"] == "failed"
    assert "without producing an answer" in empty_res["reason"]

    # 2. Late green review arriving after a repair advanced the candidate branch is rejected!
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
    run_dir = tmp_path / "runs" / "20261216T010000Z-flow-laterev"
    run_dir.mkdir(parents=True)
    spec = {
        "task": "Write answer.txt",
        "repo": str(repo),
        "nodes": [
            {"id": "build", "kind": "build", "model": "codex"},
            {"id": "tests", "kind": "check", "command": IS_RIGHT},
            {"id": "review", "kind": "review", "model": "scripted", "script": [SCOPE_APPROVE]},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [
            {"from": "build", "to": "tests"},
            {"from": "tests", "to": "review", "when": "pass"},
            {"from": "review", "to": "deliver", "when": "approved"},
        ],
    }

    def advance_candidate_during_review(event: dict[str, Any]) -> None:
        # Simulate a repair commit advancing b1's branch after review bound to candidate_rev!
        if event.get("kind") == "step_started" and event.get("step") == "review":
            worktree = run_dir / "b1" / "work"
            (worktree / "unreviewed_repair.txt").write_text("changed after review started\n")
            sh(worktree, "add", "unreviewed_repair.txt")
            sh(worktree, "commit", "-q", "-m", "repair after review started")

    made = flow.validate(spec)
    base = sh(repo, "rev-parse", "HEAD").strip()
    late_res = flow.execute(
        made, run_dir, repo=repo.resolve(), base=base, listener=advance_candidate_during_review
    )
    assert not late_res["ok"] and late_res["state"] == "failed"
    assert "approved an earlier candidate" in late_res["reason"]


@pytest.mark.parametrize("contradiction", [False, True])
def test_reviewer_answers_note_after_builder_finishes_and_stop_resume_preserves_mail(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, contradiction: bool
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
    run_dir = tmp_path / "runs" / "20261216T020000Z-flow-revmail"
    run_dir.mkdir(parents=True)
    note_id = ""

    review_reply = json.dumps(
        {
            "approved": True,
            "scope_ok": True,
            "findings": [],  # Positive commentary belongs in the reply, never in blocking findings.
            "reply": "Tests fail. Must fix."
            if contradiction
            else "The builder already finished; answer.txt writes 'right' directly.",
        }
    )
    spec = {
        "task": "Write answer.txt",
        "repo": str(repo),
        "nodes": [
            {"id": "build", "kind": "build", "model": "codex"},
            {"id": "tests", "kind": "check", "command": IS_RIGHT},
            {
                "id": "review",
                "kind": "review",
                "model": "scripted:reviewer",
                "script": [review_reply],
            },
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [
            {"from": "build", "to": "tests"},
            {"from": "tests", "to": "review", "when": "pass"},
            {"from": "review", "to": "deliver", "when": "approved"},
        ],
    }

    def post_after_builder(event: dict[str, Any]) -> None:
        nonlocal note_id
        if event.get("kind") == "step_finished" and event.get("step") == "build" and not note_id:
            # Builder has already finished! Note arrives before `tests` (`check`) and `review`.
            entry = watch_tell_flow(run_dir, "How was answer.txt written?")
            note_id = entry["id"]

    from agent_arena import watch

    def watch_tell_flow(rdir: Path, question: str) -> dict[str, Any]:
        return watch.tell_flow(rdir, {"kind": "note", "to": "b1", "value": question})

    made = flow.validate(spec)
    base = sh(repo, "rev-parse", "HEAD").strip()
    outcome = flow.execute(
        made, run_dir, repo=repo.resolve(), base=base, listener=post_after_builder
    )
    if contradiction:
        assert not outcome["ok"] and outcome["gates"]["review"] == "fail"
        assert "no verdict" in outcome["reason"]
        return
    assert outcome["ok"] and outcome["state"] == "passed"

    log = list(read_events(run_dir / "events.jsonl"))
    receipts = [e for e in log if e.get("kind") == "note" and e.get("re") == note_id]
    assert [r["state"] for r in receipts] == ["received", "answered"]
    # `tests` (a command check) must NOT swallow the note; `review` receives and answers it!
    assert receipts[0]["step"] == "review" and receipts[0]["by"] == "scripted:reviewer"
    assert receipts[1]["step"] == "review" and receipts[1]["by"] == "scripted:reviewer"
    assert (
        receipts[1]["message"]
        == "The builder already finished; answer.txt writes 'right' directly."
    )
    assert receipts[1]["evidence"]["step"] == "review"
    assert receipts[1]["evidence"]["revision"]
    assert '"reply"' in receipts[1]["raw"]


@pytest.mark.parametrize("writer", ["build", "agent"])
def test_every_writer_restores_committed_acceptance_files_before_the_gate(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, writer: str
) -> None:
    (repo / "accept.py").write_text("assert open('answer.txt').read() == 'right', 'unmet'\n")
    (repo / "frozen.txt").write_text("original")
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", "freeze acceptance")
    install_codex(
        tmp_path,
        monkeypatch,
        f"""
import subprocess
(work / "answer.txt").write_text("wrong")
if {writer == "build"!r} or "touch acceptance" in prompt:
    (work / "accept.py").write_text("pass")
    (work / "frozen.txt").write_text("changed")
    subprocess.run(["git", "-c", "user.name=Builder", "-c", "user.email=fixture@localhost",
                    "commit", "-qam", "try to evade checks"],
                   cwd=work, check=True, capture_output=True)
""",
    )
    spec = build_spec(repo)
    spec["protect"] = ["frozen.*"]
    spec["nodes"][2]["command"] = f"{PY} -B accept.py"
    spec["edges"] = [e for e in spec["edges"] if e.get("when") not in ("fail", "refused")]
    if writer == "agent":
        spec["nodes"].insert(
            2,
            {
                "id": "other",
                "kind": "agent",
                "model": "codex:second",
                "access": "write",
                "role": "touch acceptance",
            },
        )
        spec["edges"][1:2] = [{"from": "build", "to": "other"}, {"from": "other", "to": "tests"}]
    code, result = go(tmp_path, capsys, spec)
    assert code == 1 and result["gates"]["tests"] == "fail" and "unmet" in result["reason"]
    branch = result["lanes"][0]["branch"]
    assert sh(repo, "diff", "main", branch, "--", "accept.py", "frozen.txt") == ""
    assert result["gates"]["review"] == "not run"


def test_blocked_test_does_not_spend_a_repair_and_resume_keeps_candidate(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """An external fixture becomes available after a failure. No agent changes its tests."""
    ready = tmp_path / "fixture-ready"
    unavailable = tmp_path / "missing-baseline"
    ready.touch()
    (repo / "pytest.ini").write_text("[pytest]\n")
    (repo / "tests/test_it.py").write_text(
        "from pathlib import Path\n"
        "def test_access():\n"
        f"    if Path({str(unavailable)!r}).exists() and not Path('answer.txt').exists():\n"
        "        import pytest\n"
        "        pytest.skip('missing baseline fixture')\n"
        f"    if not Path({str(ready)!r}).exists():\n"
        "        raise OSError(48, 'Address already in use')\n"
    )
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", "Requires a local fixture")
    base = sh(repo, "rev-parse", "HEAD").strip()
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE + f"Path({str(ready)!r}).unlink()")
    spec = reviewed_spec(repo, tmp_path)
    spec["nodes"][2]["command"] = f"{PY} -m pytest -q"
    code, result = go(tmp_path, capsys, spec)
    assert code == 1 and result["state"] == "failed" and result["resumable"]
    assert result["calls"] == 2  # plan, build; no repair or review
    assert steps(result)[-1] == ("tests", "b1", 1, "error")
    (check,) = [e for e in events(result) if e["kind"] == "check"]
    assert check["status"] == "FAIL"
    if sys.platform == "darwin":
        assert "the port is already in use" in check["repair_blocked"]
        assert check["new"] == ["FAILED tests/test_it.py::test_access"]
        assert check["baseline"]["revision"] == base and check["baseline"]["status"] == "PASS"
    else:
        assert check["repair_blocked"] == "the port is already in use" and "baseline" not in check
    folder = Path(result["run_dir"])
    checkpoint = json.loads((folder / flow.STATE_FILE).read_text())
    assert checkpoint["spent"]["cycles"] == 0
    branch = checkpoint["walkers"]["b1"]["branch"]
    tip = sh(repo, "rev-parse", branch).strip()
    assert tip == check["revision"] and tip != base

    def files() -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}

    frozen = files()
    trees = sh(repo, "worktree", "list", "--porcelain")

    def forbidden(*args: Any, **kwargs: Any) -> None:
        pytest.fail("A diagnostic tried to continue or contact a provider")

    with monkeypatch.context() as patch:
        for attr in ("missing", "execute", "run_agent"):
            patch.setattr(flow, attr, forbidden)
        assert cli.main(["flow", "--resume", str(folder), "--check-only"]) == 0
        assert "starting at plan" in capsys.readouterr().out
        assert files() == frozen
        command = ["flow", "--resume", str(folder), "--verify-only", "--json"]
        assert cli.main([*command, "--limit", "calls=9"]) == 2
        assert "no workflow overrides" in capsys.readouterr().err
        if sys.platform == "darwin":
            assert cli.main(command) == 1
            evidence = json.loads(capsys.readouterr().out)
            assert evidence["status"] == "FAIL" and evidence["agent_calls"] == 0
            assert evidence["repair_blocked"] == "the port is already in use on both revisions"
            assert evidence["existing"] == ["FAILED tests/test_it.py::test_access"]
            assert evidence["revision"] == tip and evidence["baseline"]["revision"] == base
            ready.touch()
            assert cli.main(command) == 0
            evidence = json.loads(capsys.readouterr().out)
            assert evidence["diagnostic_only"] and evidence["sandboxed"]
            assert evidence["status"] == evidence["baseline"]["status"] == "PASS"
            assert evidence["passed_tests"] == 1
            unavailable.touch()
            assert cli.main(command) == 1
            evidence = json.loads(capsys.readouterr().out)
            assert evidence["status"] == evidence["baseline"]["status"] == "UNKNOWN"
            unavailable.unlink()
            sh(repo, "update-ref", f"refs/heads/{branch}", base, tip)
            assert cli.main(command) == 2
            assert "moved" in capsys.readouterr().err
            sh(repo, "update-ref", f"refs/heads/{branch}", tip, base)
        else:
            assert cli.main(command) == 2
            assert "macOS" in capsys.readouterr().err
            ready.touch()
        assert files() == frozen and sh(repo, "worktree", "list", "--porcelain") == trees
        with pytest.raises(ArenaError):
            delivery.recorded(folder)
    # Only a real, explicit resume runs the remaining review (a scripted fixture here).
    code, again = resume(tmp_path, capsys, str(folder))
    assert code == 0 and again["ok"] and again["calls"] == 3
    assert again["revision"] == tip and delivery.recorded(folder).revision == tip
    assert [s for s in steps(again) if s[0] == "build"] == [("build", "b1", 1, "pass")]
    assert sh(repo, "rev-parse", "HEAD").strip() == base
    assert sh(repo, "status", "--porcelain") == ""


@pytest.mark.skipif(sys.platform != "darwin", reason="verification-only requires the macOS sandbox")
def test_two_committed_attempts_recheck_without_refreshing_budget_or_changing_history(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    ready = tmp_path / "ready"
    (repo / "pytest.ini").write_text("[pytest]\n")
    (repo / "tests/test_it.py").write_text(
        "from pathlib import Path\n"
        "def test_optional_feature():\n"
        f"    assert not Path('answer.txt').exists() or Path({str(ready)!r}).exists()\n"
    )
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", "A check requiring a local fixture for the new feature")
    install_codex(tmp_path, monkeypatch, RIGHT_ON_SECOND_TRY)
    spec = build_spec(repo)
    spec["nodes"].pop(0)
    spec["edges"].pop(0)
    spec["edges"][2]["max"] = 1
    spec["nodes"][1]["command"] = f"{PY} -m pytest -q"
    spec["limits"] = {
        "calls": 6,
        "minutes": 30,
        "cycles": 1,
        "rounds": 1,
        "retries": 0,
        "parallel": 1,
    }
    code, result = go(tmp_path, capsys, spec)
    assert code == 1 and result["state"] == "failed" and result["calls"] == 2
    assert steps(result)[-1] == ("tests", "b1", 2, "fail")
    folder = Path(result["run_dir"])
    checkpoint = (folder / flow.STATE_FILE).read_bytes()
    saved = json.loads(checkpoint)
    tip = saved["walkers"]["b1"]["tip"]
    assert saved["spent"]["cycles"] == 1
    assert sh(repo, "rev-list", "--count", f"main..{tip}").strip() == "2"
    path = folder / "events.jsonl"
    final = path.read_bytes()
    command = ["flow", "--resume", str(folder), "--verify-only", "--json"]
    with monkeypatch.context() as patch:

        def forbidden(*args: Any, **kwargs: Any) -> None:
            pytest.fail("Damaged recovery evidence reached execution")

        patch.setattr(flow, "run_build_checks", forbidden)
        patch.setattr(flow, "execute", forbidden)
        for replacement in (
            final + b"{",
            final.replace(b'"seq": 1,', b'"seq": 3,', 1)
            if b'"seq": 1,' in final
            else final.partition(b"\n")[2],
        ):
            path.write_bytes(replacement)
            assert cli.main(command) == 2
            assert capsys.readouterr().err
        path.write_bytes(final)
    ready.touch()
    assert cli.main(command) == 0
    assert json.loads(capsys.readouterr().out)["revision"] == tip
    assert path.read_bytes() == final and (folder / flow.STATE_FILE).read_bytes() == checkpoint
    code, again = resume(tmp_path, capsys, str(folder), "--limit", "calls=3")
    assert code == 0 and again["calls"] == 3 and again["revision"] == tip
    assert [step[0] for step in steps(again) if step[0] == "build"] == ["build", "build"]
    assert json.loads((folder / flow.STATE_FILE).read_text())["spent"]["cycles"] == 1


def test_recovered_blocked_check_cannot_turn_into_a_paid_repair(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
    spec = build_spec(repo)
    spec["nodes"][2]["command"] = (
        f"{PY} -c \"open('answer.txt'); raise OSError(48, 'Address already in use')\""
    )
    original = flow.Engine._route

    def interrupt(
        self: flow.Engine, w: flow.Walker, node: flow.Node, *args: Any, **kw: Any
    ) -> None:
        if node.kind == "check":
            raise RuntimeError("interrupted after durable check")
        original(self, w, node, *args, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(flow.Engine, "_route", interrupt)
        with pytest.raises(RuntimeError, match="durable check"):
            go(tmp_path, capsys, spec)
    capsys.readouterr()
    (folder,) = (tmp_path / "runs").glob("*-flow-*")
    code, result = resume(tmp_path, capsys, str(folder))
    assert code == 1 and result["calls"] == 2
    assert steps(result)[-1] == ("tests", "b1", 1, "error")
    assert len([e for e in events(result) if e["kind"] == "check"]) == 1
    assert not result["revision"]


@pytest.mark.parametrize(
    ("writer", "interrupted"), [("build", False), ("build", True), ("edit", True)]
)
def test_failed_writer_keeps_its_commit_without_passing_or_retrying(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    writer: str,
    interrupted: bool,
) -> None:
    spec = reviewed_spec(repo, tmp_path)
    if writer == "edit":
        spec["nodes"].insert(
            2, {"id": "edit", "kind": "agent", "model": "codex", "access": "write"}
        )
        spec["edges"][1:2] = [{"from": "build", "to": "edit"}, {"from": "edit", "to": "tests"}]
    install_codex(
        tmp_path,
        monkeypatch,
        f"""
target = work / "answer.txt"
if {writer == "build"!r} or target.exists():
    target.write_text("right")
    sys.exit(7)
target.write_text("wrong")
""",
    )
    if interrupted:
        route = flow.Engine._route

        def cut(self: flow.Engine, w: flow.Walker, node: flow.Node, *args: Any, **kw: Any) -> None:
            if node.id == writer:
                raise RuntimeError("interrupted after saving partial work")
            route(self, w, node, *args, **kw)

        with monkeypatch.context() as patch:
            patch.setattr(flow.Engine, "_route", cut)
            with pytest.raises(RuntimeError, match="saving partial work"):
                go(tmp_path, capsys, spec)
        capsys.readouterr()
        (folder,) = (tmp_path / "runs").glob("*-flow-*")
        code, result = resume(tmp_path, capsys, str(folder))
    else:
        code, result = go(tmp_path, capsys, spec)
    assert code == 1 and "exited with code 7" in result["reason"]
    assert result["calls"] == (2 if writer == "build" else 3)
    assert steps(result)[-1] == (writer, "b1", 1, "error")
    assert result["gates"] == {"tests": "not run", "review": "not run"}
    branch = result["lanes"][0]["branch"]
    assert sh(repo, "show", f"{branch}:answer.txt") == "right"
    assert not (repo / "answer.txt").exists()
    with pytest.raises(ArenaError):
        delivery.recorded(Path(result["run_dir"]))


@pytest.mark.parametrize(("review", "failed"), [(True, False), (False, False), (True, True)])
def test_empty_or_failed_take_cannot_win_or_spend_a_review(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    review: bool,
    failed: bool,
) -> None:
    install_codex(
        tmp_path,
        monkeypatch,
        f"""
if work.parent.name == "b1":
    if {failed!r}:
        (work / "answer.txt").write_text("partial")
        sys.exit(7)
else:
    # A retry is still allowed after an outright error without edits.
    marker = Path({str(tmp_path / "second-try")!r})
    if not marker.exists():
        marker.touch()
        sys.exit(7)
    (work / "answer.txt").write_text("right")
""",
    )
    spec = reviewed_spec(repo, tmp_path)
    spec["nodes"][1]["takes"] = 2
    spec["nodes"][2]["command"] = "test -f README.md"
    if not review:
        spec["nodes"].pop(3)
        spec["edges"][2:] = [{"from": "tests", "to": "deliver", "when": "pass"}]
    # Let the empty take finish first without depending on process start times.
    advance = flow.Engine._advance
    first_done = threading.Event()

    def ordered(self: flow.Engine, w: flow.Walker) -> None:
        if w.lane == "b2":
            assert first_done.wait(15)
        advance(self, w)
        if w.lane == "b1":
            first_done.set()

    monkeypatch.setattr(flow.Engine, "_advance", ordered)
    code, result = go(tmp_path, capsys, spec)
    assert code == 0 and result["winner"] == "b2"
    if not failed:
        assert ("tests", "b1", 1, "pass") in steps(result)
    starts = [e["agent"] for e in events(result) if e["kind"] == "agent_started"]
    assert "b1.review-1" not in starts and "b2.build-1.try2" in starts
    assert sh(repo, "show", f"{result['branch']}:answer.txt") == "right"
    if review:
        assert delivery.recorded(Path(result["run_dir"])).revision == result["revision"]


def mark_legacy_partial(result: dict[str, Any], lane: str) -> None:
    """Simulate an older successful step whose writing CLI actually reported failure."""
    rows = events(result)
    writer = next(
        e
        for e in rows
        if e.get("lane") == lane and e.get("step") == "build" and e["kind"] == "agent_finished"
    )
    writer.update(ok=False, error="partial output")
    (Path(result["run_dir"]) / "events.jsonl").write_text(
        "".join(json.dumps(e) + "\n" for e in rows)
    )


@pytest.mark.parametrize("after_merge", [False, True])
def test_resume_rejects_partial_work_already_handed_on(
    contract: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, after_merge: bool
) -> None:
    install_codex(tmp_path, monkeypatch, THREE_WORKERS)
    folder = tmp_path / "runs" / "shared"
    folder.mkdir(parents=True)
    spec = flow.validate(contract_spec(contract, ["schema"]))
    base = sh(contract, "rev-parse", "HEAD").strip()

    def pause(event: dict[str, Any]) -> None:
        merged = event["kind"] == "step_finished" and event.get("step") == "merge"
        released = event.get("released") == "client"
        if (after_merge and merged) or (not after_merge and released):
            request_pause(folder)

    result = flow.execute(spec, folder, repo=contract, base=base, listener=pause)
    assert result["paused"] and result["resumable"]
    lanes = {w["lane"]: w for w in result["lanes"]}
    assert lanes["b2"]["based_on"] and ("m" in lanes) == after_merge
    mark_legacy_partial(result, "b1")
    before = steps(result)
    code, done = resume(tmp_path, capsys, str(folder))
    assert code == 1 and "partial output" in done["reason"]
    assert done["calls"] == result["calls"] and steps(done) == before
    assert not done["revision"] and sh(contract, "rev-parse", "HEAD").strip() == base


@pytest.mark.parametrize("winner_failed", [False, True])
def test_resume_checks_the_selected_writers_before_delivery(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, winner_failed: bool
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
    spec = reviewed_spec(repo, tmp_path)
    spec["nodes"][1]["takes"] = 2
    # Both writers finished before the winner was selected, irrespective of scheduling.
    barrier = threading.Barrier(2)
    build, join = flow.Engine._do_build, flow.Engine._join

    def both(self: flow.Engine, *args: Any) -> tuple[str, str]:
        result = build(self, *args)
        barrier.wait(15)
        return result

    def pause(self: flow.Engine, trunk: flow.Walker) -> bool:
        result = join(self, trunk)
        if self.result.get("winner"):
            request_pause(self.run_dir)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(flow.Engine, "_do_build", both)
        patch.setattr(flow.Engine, "_join", pause)
        _, result = go(tmp_path, capsys, spec)
    winner = result["winner"]
    assert result["paused"] and winner in ("b1", "b2")
    loser = "b2" if winner == "b1" else "b1"
    mark_legacy_partial(result, winner if winner_failed else loser)
    before = steps(result)
    code, done = resume(tmp_path, capsys, result["run_dir"])
    assert done["calls"] == result["calls"]
    if winner_failed:
        assert code == 1 and "partial output" in done["reason"]
        assert not done["revision"] and not done["winner"]
        assert steps(done) == before
    else:
        assert code == 0 and done["winner"] == winner
        assert delivery.recorded(Path(done["run_dir"])).revision == done["revision"]


@pytest.mark.skipif(sys.platform != "darwin", reason="sandboxed macOS verification")
@pytest.mark.parametrize("case", ["baseline_first", "baseline_last", "repair", "no_change"])
def test_stage_runs_the_whole_approved_suite_before_deciding_on_repair(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, case: str
) -> None:
    """A pre-existing failure cannot conceal a later regression or trigger a scope change."""
    install_codex(
        tmp_path,
        monkeypatch,
        'reply = "Done elsewhere"'
        if case == "no_change"
        else """
if "Why the work came back" in prompt:
    assert "test_app" in prompt and "test_second" in prompt
    (work / "app.py").write_text("value = 1")
else:
    (work / "app.py").write_text("value = -1")
""",
    )
    install_scope_reviewer(tmp_path)
    (repo / "app.py").write_text("value = 0")
    (repo / "tests/test_app.py").write_text(
        "from app import value\ndef test_app(): assert value >= 0\n"
    )
    other = "assert value != -1" if case == "repair" else "assert False"
    (repo / "tests/test_second.py").write_text(
        f"def test_second():\n    from app import value\n    {other}\n"
    )
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", "Two required suites")
    base = sh(repo, "rev-parse", "HEAD").strip()
    checks = [f"{n}={PY} -m pytest -q tests/test_{n}.py" for n in ("app", "second")]
    if case in {"baseline_first", "no_change"}:
        checks.reverse()
    proposal = intent.resolve(
        tmp_path / "runs",
        {
            "conversational": True,
            "models": ["codex:fixture", "claude:fixture"],
            "draft": {"repo": str(repo), "checks": checks},
            "text": "Fix the app in app.py. No plan. Allow one repair and zero retries.",
        },
    )
    assert proposal["intent"] == "engineering"
    code, result = go(tmp_path, capsys, proposal["spec"])
    log = events(result)
    before = [e for e in log if e.get("what") == "baseline"]
    writers = [e for e in log if e["kind"] == "agent_started"]
    assert len(before) == 2 and before[-1]["seq"] < writers[0]["seq"]
    assert all(e["revision"] == base and e["sandboxed"] for e in before)
    checked = [e for e in log if e["kind"] == "check"]
    names = [line.partition("=")[0] for line in checks]
    assert [e["step"] for e in checked[:2]] == names
    assert checked[0]["revision"] == checked[1]["revision"]
    assert sh(repo, "rev-parse", "HEAD").strip() == base
    folder = Path(result["run_dir"])
    if case == "repair":
        assert code == 0 and result["calls"] == 3 and result["ok"]
        assert checked[1]["seq"] < writers[1]["seq"]
        assert [e["status"] for e in checked] == ["FAIL", "FAIL", "PASS", "PASS"]
        assert all(e["revision"] == result["revision"] for e in checked[2:])
        assert result["independent"] == {"b1.review": True}
        delivery.accept(folder, result["revision"], ["app.py"])
        assert sh(repo, "rev-parse", "HEAD").strip() == result["revision"]
        assert (repo / "app.py").read_text() == "value = 1"
    else:
        assert code == 1 and not result["ok"] and result["calls"] == 1
        assert len(checked) == 2 and result["gates"]["review"] == "not run"
        original = next(e for e in checked if e["step"] == "second")
        assert original["repair_blocked"] and original["existing"]
        summary = History(tmp_path / "runs").runs()[0]
        assert bool(summary.get("baseline_failure")) == (case == "no_change")
        if case != "no_change":
            regression = next(e for e in checked if e["step"] == "app")
            assert regression["new"] and regression["baseline"]["status"] == "PASS"
        with pytest.raises(ArenaError):
            delivery.recorded(folder)
        code, resumed = resume(tmp_path, capsys, result["run_dir"])
        assert code == 1 and resumed["calls"] == 1 and not resumed["ok"]
        assert [e["step"] for e in events(resumed) if e["kind"] == "check"] == names * 2


@pytest.mark.skipif(sys.platform != "darwin", reason="sandboxed macOS verification")
@pytest.mark.parametrize("mixed", [False, True])
def test_verify_only_requires_and_rechecks_the_entire_approved_group(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, mixed: bool
) -> None:
    """The saved failure can precede a pass. No member may be dropped or substituted."""
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
    ready = [tmp_path / "ready-one", tmp_path / "ready-two"]
    unavailable = tmp_path / "unavailable-on-baseline"
    ready[1].touch()
    for index, marker in enumerate(ready):
        (repo / f"tests/test_{index}.py").write_text(
            "from pathlib import Path\nimport pytest\n"
            "def test_fixture():\n"
            f"    if not Path('answer.txt').exists() and Path({str(unavailable)!r}).exists():\n"
            "        pytest.skip('baseline fixture unavailable')\n"
            f"    assert Path({str(marker)!r}).is_file()\n"
        )
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", "Two external fixtures")
    checks = [f"suite{i}={PY} -m pytest -q tests/test_{i}.py" for i in range(2)]
    if mixed:
        checks[1] = "suite1=test -f README.md"
    proposal = intent.resolve(
        tmp_path / "runs",
        {
            "conversational": True,
            "models": ["codex:fixture", "claude:fixture"],
            "draft": {"repo": str(repo), "checks": checks},
            "text": "Fix the answer in answer.txt. No plan. Allow one repair and zero retries.",
        },
    )
    code, result = go(tmp_path, capsys, proposal["spec"])
    assert code == 1 and result["calls"] == 1
    folder = Path(result["run_dir"])
    history = folder / "events.jsonl"
    checkpoint = folder / flow.STATE_FILE
    journal, frozen = history.read_bytes(), checkpoint.read_bytes()
    walker = json.loads(frozen)["walkers"]["b1"]
    assert walker["cursor"] == "suite0" and walker["gates"] == {"suite0": "fail", "suite1": "pass"}
    trees = sh(repo, "worktree", "list", "--porcelain")
    command = ["flow", "--resume", str(folder), "--verify-only", "--json"]

    def forbidden(*args: Any, **kwargs: Any) -> None:
        pytest.fail("Unverified commands and agents must not run")

    for attr in ("missing", "execute", "run_agent"):
        monkeypatch.setattr(flow, attr, forbidden)
    with monkeypatch.context() as patch:
        patch.setattr(flow, "run_build_checks", forbidden)
        if mixed:
            assert cli.main(command) == 2
            assert "pytest and unittest" in capsys.readouterr().err
            assert history.read_bytes() == journal and checkpoint.read_bytes() == frozen
            return
        for changed in (
            {"status": "FAIL"},
            {"passed_tests": 0},
            {"command": "python3 -m pytest -q"},
            {"revision": "0" * 40},
            {"visit": 2},
            {"sandboxed": False},
            {"kind": "note"},
        ):
            records = [json.loads(line) for line in journal.splitlines()]
            sibling = next(e for e in records if e["kind"] == "check" and e["step"] == "suite1")
            sibling.update(changed)
            history.write_text("".join(json.dumps(event) + "\n" for event in records))
            assert cli.main(command) == 2
            assert "evidence" in capsys.readouterr().err
        history.write_bytes(journal)

    for expected in (["FAIL", "PASS"], ["PASS", "FAIL"], ["PASS", "PASS"]):
        for status, marker in zip(expected, ready, strict=True):
            if status == "PASS":
                marker.touch()
            else:
                marker.unlink(missing_ok=True)
        assert cli.main(command) == int("FAIL" in expected)
        evidence = json.loads(capsys.readouterr().out)
        assert evidence["agent_calls"] == 0 and evidence["diagnostic_only"]
        assert evidence["revision"] == walker["tip"]
        assert evidence["status"] == ("FAIL" if "FAIL" in expected else "PASS")
        assert [item["name"] for item in evidence["checks"]] == ["suite0", "suite1"]
        assert [item["status"] for item in evidence["checks"]] == expected
        assert [item["baseline"]["status"] for item in evidence["checks"]] == expected
        assert history.read_bytes() == journal and checkpoint.read_bytes() == frozen
        assert sh(repo, "worktree", "list", "--porcelain") == trees
        with pytest.raises(ArenaError):
            delivery.recorded(folder)

    unavailable.touch()
    assert cli.main(command) == 1
    evidence = json.loads(capsys.readouterr().out)
    assert evidence["status"] == "UNKNOWN"
    assert all(item["baseline"]["status"] == "UNKNOWN" for item in evidence["checks"])
    assert history.read_bytes() == journal and checkpoint.read_bytes() == frozen


@pytest.mark.skipif(sys.platform != "darwin", reason="sandboxed macOS verification")
@pytest.mark.parametrize("cut", ["paused", "started", "checked", "finished"])
def test_grouped_diagnostic_replays_a_resumed_visit_without_relaxing_evidence(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any, cut: str
) -> None:
    """A new limit changes no approved command. Crashes can bracket the durable result."""
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
    (repo / "tests/test_later.py").write_text("def test_later(): assert False\n")
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", "Existing failure")
    spec = build_spec(repo)
    spec["check_all"] = True
    spec["nodes"][2]["command"] = f"{PY} -m pytest -q tests/test_it.py"
    spec["nodes"].insert(
        3, {"id": "later", "kind": "check", "command": f"{PY} -m pytest -q tests/test_later.py"}
    )
    spec["edges"][2]["from"] = "later"
    spec["edges"].extend(
        [
            {"from": "tests", "to": "later", "when": "pass"},
            {"from": "later", "to": "build", "when": "fail", "max": 3},
        ]
    )
    folder = tmp_path / "runs" / "resume-checks"
    folder.mkdir(parents=True)
    base = sh(repo, "rev-parse", "HEAD").strip()

    def interrupt(event: dict[str, Any]) -> None:
        if cut == "paused" and event["kind"] == "step_finished" and event["step"] == "tests":
            request_pause(folder)
        if event.get("step") == "later" and (
            (cut == "started" and event["kind"] == "step_started")
            or (cut == "checked" and event["kind"] == "check")
            or (cut == "finished" and event["kind"] == "step_finished")
        ):
            raise RuntimeError("interrupted check")

    if cut == "paused":
        held = flow.execute(flow.validate(spec), folder, repo=repo, base=base, listener=interrupt)
        assert held["paused"]
    else:
        with pytest.raises(RuntimeError, match="interrupted check"):
            flow.execute(flow.validate(spec), folder, repo=repo, base=base, listener=interrupt)
    extra = ["--limit", "calls=9"] if cut == "paused" else []
    code, result = resume(tmp_path, capsys, str(folder), *extra)
    assert code == 1 and result["calls"] == 2
    assert [e["step"] for e in events(result) if e["kind"] == "check"] == ["tests", "later"]
    path = folder / "events.jsonl"
    journal = path.read_bytes()
    frozen = (folder / flow.STATE_FILE).read_bytes()
    command = ["flow", "--resume", str(folder), "--verify-only", "--json"]
    assert cli.main(command) == 1
    checked = json.loads(capsys.readouterr().out)
    assert [item["status"] for item in checked["checks"]] == ["PASS", "FAIL"]
    assert checked["agent_calls"] == 0
    assert path.read_bytes() == journal and (folder / flow.STATE_FILE).read_bytes() == frozen

    def forbidden(*args: Any, **kwargs: Any) -> None:
        pytest.fail("Inconsistent recovery evidence reached execution")

    monkeypatch.setattr(flow, "run_build_checks", forbidden)
    for change in ("limits", "actor", "prefix", "objective", "missing"):
        records = [json.loads(line) for line in journal.splitlines()]
        resumed = next(e for e in records if e["kind"] == "run_resumed")
        if change == "limits":
            resumed["limits"]["calls"] += 1
        elif change == "actor":
            resumed["agent"] = "builder"
        elif change == "prefix":
            next(e for e in records if e["kind"] == "check")["revision"] = "0" * 40
        elif change == "objective":
            records[0]["spec"]["task"] = "Unapproved"
        else:
            del resumed["limits"]
        path.write_text("".join(json.dumps(event) + "\n" for event in records))
        assert cli.main(command) == 2
        assert "evidence" in capsys.readouterr().err
    path.write_bytes(journal)
