"""Drive the conversational UI against isolated CLI stand-ins and a real local Git destination."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

from engineering import PRICING, PROVIDERS, TESTS, original_tests, wait_for
from workflows import HERE, app_server, environment, git

from agent_arena.events import being_written, read_events
from agent_arena.runs import request_stop
from agent_arena.version import implementation_stamp

# Specify the desired outcome without an explicit edit verb.
REQUEST = (
    "Let’s get the demo working. Leap years need the century rule in calendar_math.py. "
    "Use Codex for implementation and Claude for independent review. "
    "Limit to 5 minutes, 3 calls and $0.30. One repair and zero retries."
)
TEAM_REQUEST = "Run a swarm of agents that gets this repo into a working tested state."

# Pause the *fixture* on a repair, so steering and pausing are tested at a
# reproducible point. The real workflow still has to check and review the result.
CONTROL = r"""
import time
home = Path(sys.argv[0]).parent.parent
with (home / "dispatches").open("a") as calls:
    print(Path(sys.argv[0]).name, file=calls)
if Path(sys.argv[0]).name == "codex" and "workspace-write" not in sys.argv:
    session = "25a70521-1f21-4780-b567-2570dcd76314"
    if "resume" in sys.argv:
        assert session in sys.argv and 'sandbox_mode="read-only"' in sys.argv
        text = "A multiple of 400 qualifies, including 2000.\n\n```python\nleap(2000)  # True\n```"
    else:
        assert "read-only" in sys.argv and str(home / "project") in sys.argv
        text = ("## Calendar rules\n\nThe `leap` function checks divisibility by 4, 100 and 400."
                "\n\n- Years divisible by 4 qualify."
                "\n- Century years must also be divisible by **400**.")
    print(json.dumps({"type":"thread.started", "thread_id":session}), flush=True)
    if "slow example" in prompt:
        (home / "slow").touch()
        time.sleep(45)
        raise RuntimeError("Stop did not interrupt the call")
    print(json.dumps({"type":"item.completed","item":{"type":"agent_message","text":text}}))
    print(json.dumps({"type":"turn.completed","model":"fixture",
                      "usage":{"input_tokens":1000, "output_tokens":500}}))
    raise SystemExit
if (home / "negative-review").is_file():
    if Path(sys.argv[0]).name == "codex":
        assert "workspace-write" in sys.argv
        work = Path(sys.argv[sys.argv.index("--cd") + 1])
        with (work / "calendar_math.py").open("a") as source:
            source.write("\n\ndef century(year):\n    return year % 10 == 0\n")
        print(json.dumps({"type":"item.completed", "item":{"type":"agent_message",
                          "text":"Added a century helper."}}))
        print(json.dumps({"type":"turn.completed", "model":"fixture",
                          "usage":{"input_tokens":1000, "output_tokens":500}}))
    else:
        assert Path(sys.argv[0]).name == "claude" and "## The change" in prompt
        module = runpy.run_path("calendar_math.py")
        assert all(module["leap"](y) == calendar.isleap(y) for y in range(1600, 2400))
        assert module["century"](1990)
        verdict = json.dumps({"approved":False, "findings":[
            "The leap year rule is correct.",
            "The helper incorrectly treats 1990 as a century. Require divisibility by 100."]})
        print(json.dumps({"type":"system","subtype":"init","model":"claude-fixture"}))
        print(json.dumps({"type":"result","result":verdict,"is_error":False,"total_cost_usd":0.10}))
    raise SystemExit
if Path(sys.argv[0]).name == "codex":
    assert "Let’s get the demo working." in prompt
    assert "Respect tasks explicitly reserved for the owner" in prompt
if "Why the work came back" in prompt and Path(sys.argv[0]).name == "codex":
    (home / "repair").touch()
    end = time.monotonic() + 45
    while not (home / "release").is_file() and time.monotonic() < end:
        time.sleep(.05)
    assert (home / "release").is_file()
if Path(sys.argv[0]).name == "claude":
    assert "Check the century rule." in prompt
    (home / "steered").touch()
"""


def exercise(home: Path, shots: Path | None) -> None:
    marker = "prompt = sys.stdin.read()\n"
    assert PROVIDERS.count(marker) == 1
    verdict = '{"approved": not bad, "findings": bad, **({"scope_ok":True} if not bad else {})}'
    assert PROVIDERS.count(verdict) == 1
    providers = PROVIDERS.replace(
        verdict,
        '{"approved": not bad, "findings": bad, "scope_ok": True, '
        '"reply":"Compared 800 years. The century rule matches the calendar."}',
    )
    env = environment(home, providers.replace(marker, marker + CONTROL))
    table = home / "pricing.toml"
    table.write_text(PRICING)
    env["AGENT_PRICING_FILE"] = str(table)
    repo = home / "project"
    other = home / "other"
    other.mkdir()
    (other / "README.md").write_text("No test runner in this project.\n")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_calendar.py").write_text(TESTS)
    (repo / "calendar_math.py").write_text("def leap(year):\n    return False\n")
    (repo / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n")
    for project in (repo, other):
        git(project, "init", "-q", "-b", "main")
        git(project, "add", "-A")
        git(
            project,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@localhost",
            "commit",
            "-qm",
            "contract",
        )
    base = git(repo, "rev-parse", "HEAD")
    original = original_tests(repo, env)
    assert original.returncode == 1 and "failures=2" in original.stderr
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    try:
        with app_server(home, env) as url:
            subprocess.run(
                [
                    "node",
                    str(HERE / "conversation.mjs"),
                    url,
                    str(home),
                    str(port),
                    str(shots or ""),
                    REQUEST,
                    TEAM_REQUEST,
                ],
                check=True,
                timeout=300,
            )
    finally:
        # Clean up even if a pointer action fails in the middle of a live fixture.
        for log in (home / "runs").glob("*/events.jsonl"):
            if being_written(log):
                request_stop(log.parent)
                wait_for("worker cleanup", lambda log=log: not being_written(log))
    stamp = implementation_stamp()
    states = [json.loads(f.read_text()) for f in (home / "runs").glob("*/state.json")]
    workers = [
        e["implementation"]
        for s in states
        for e in read_events(home / "runs" / s["run"] / "events.jsonl")
        if e.get("kind") in ("run_started", "run_resumed")
    ]
    assert workers == [stamp] * 5, workers
    diagnostics = [s for s in states if not s["spent"]["calls"]]
    assert sorted(s["ended"]["state"] for s in diagnostics) == ["failed", "passed"]
    for diagnostic in diagnostics:
        log = list(read_events(home / "runs" / diagnostic["run"] / "events.jsonl"))
        assert not any(e["kind"] == "agent_started" for e in log)
        checks = [e for e in log if e["kind"] == "check"]
        assert len(checks) == 1 and checks[0]["sandboxed"]
        assert checks[0]["revision"] == log[0]["base"]
        if diagnostic["ended"]["state"] == "passed":
            assert log[0]["spec"]["limits"]["minutes"] == 11
            assert checks[0]["passed_tests"] == 4
    states = [s for s in states if s["spent"]["calls"]]
    assert sorted(s["ended"]["state"] for s in states) == ["failed", "passed"]
    outcomes = {s["ended"]["state"]: s for s in states}
    state, rejected = outcomes["passed"], outcomes["failed"]
    assert rejected["spent"]["calls"] == 2
    decision = next(
        e
        for e in read_events(home / "runs" / rejected["run"] / "events.jsonl")
        if e.get("kind") == "run_finished"
    )
    assert not decision["ok"] and not decision["revision"]
    assert decision["gates"] == {"tests": "pass", "review": "fail"}
    assert "1990" in decision["reason"]
    assert state["spent"]["calls"] == 3 and (home / "steered").is_file()
    assert state["result"]["independent"] == {"b1.review": True}
    accepted = git(repo, "rev-parse", "HEAD")
    assert accepted == state["result"]["revision"] and accepted != base
    assert git(repo, "diff", "--name-only", base, "HEAD") == "calendar_math.py"
    assert git(repo, "status", "--porcelain") == git(other, "status", "--porcelain") == ""
    result = original_tests(repo, env)
    assert result.returncode == 0 and "Ran 4 tests" in result.stderr
    assert (home / "dispatches").read_text().split() == (
        ["codex", "codex", "claude"] + ["codex"] * 3 + ["codex", "claude"]
    )
    print(
        "Offline conversation passed. Accepted the reviewed commit, blocked a rejected change "
        "and re-ran all four tests."
    )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="stage-chat-") as scratch:
        exercise(
            Path(scratch).resolve(), Path(sys.argv[1]).absolute() if len(sys.argv) > 1 else None
        )
