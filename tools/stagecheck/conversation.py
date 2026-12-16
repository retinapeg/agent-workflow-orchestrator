"""Drive the conversational UI against isolated CLI stand-ins and a real local Git destination."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

from engineering import PRICING, PROVIDERS, REQUEST, TESTS, original_tests, wait_for
from workflows import HERE, app_server, environment, git

from agent_arena.events import being_written
from agent_arena.runs import request_stop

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
        text = "A multiple of 400 qualifies, including 2000."
    else:
        assert "read-only" in sys.argv and str(home / "project") in sys.argv
        text = "The `leap` function checks divisibility by 4, 100 and 400."
    print(json.dumps({"type":"thread.started", "thread_id":session}), flush=True)
    if "slow example" in prompt:
        (home / "slow").touch()
        time.sleep(45)
        raise RuntimeError("Stop did not interrupt the call")
    print(json.dumps({"type":"item.completed","item":{"type":"agent_message","text":text}}))
    print(json.dumps({"type":"turn.completed","model":"fixture",
                      "usage":{"input_tokens":1000, "output_tokens":500}}))
    raise SystemExit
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
    env = environment(home, PROVIDERS.replace(marker, marker + CONTROL))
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
    (state_file,) = (home / "runs").glob("*/state.json")
    state = json.loads(state_file.read_text())
    assert state["ended"]["state"] == "passed"
    assert state["spent"]["calls"] == 3 and (home / "steered").is_file()
    assert state["result"]["independent"] == {"b1.review": True}
    accepted = git(repo, "rev-parse", "HEAD")
    assert accepted == state["result"]["revision"] and accepted != base
    assert git(repo, "diff", "--name-only", base, "HEAD") == "calendar_math.py"
    assert git(repo, "status", "--porcelain") == git(other, "status", "--porcelain") == ""
    result = original_tests(repo, env)
    assert result.returncode == 0 and "Ran 4 tests" in result.stderr
    assert (home / "dispatches").read_text().split() == ["codex", "codex", "claude"] + ["codex"] * 3
    print("Offline conversation passed. Accepted the reviewed commit and re-ran all four tests.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="stage-chat-") as scratch:
        exercise(
            Path(scratch).resolve(), Path(sys.argv[1]).absolute() if len(sys.argv) > 1 else None
        )
