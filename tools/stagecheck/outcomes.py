"""From one typed sentence to a delivered result, or to a stop in plain words.

Each case is a disposable Git project that starts with failing tests. The page is driven with
real pointer and keyboard input. Every model is a local stand-in that can only do what its case
says, so the exercise shows what Stage does with their work and never how good a model is.
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from engineering import original_tests, wait_for
from workflows import HERE, app_server, environment, git

from agent_arena.events import being_written, read_events
from agent_arena.runs import request_stop

WORK = {
    "double": "n * 2",
    "triple": "n * 3",
    "square": "n * n",
    "cube": "n ** 3",
    "half": "n / 2",
    "negate": "-n",
}
UNFINISHED = "".join(f"def {name}(n):\n    raise NotImplementedError\n\n\n" for name in WORK)
TESTS = (
    "import unittest\n\nimport numbers_kit\n\n\nclass NumbersTests(unittest.TestCase):\n"
    + "".join(
        f"    def test_{name}(self):\n"
        f"        self.assertEqual(numbers_kit.{name}(4), {eval(work, {'n': 4})})\n\n"
        for name, work in WORK.items()
    )
    + "    def test_import(self):\n        self.assertTrue(numbers_kit)\n"
)
KEPT = """# Handoff

The owner writes `double`, `triple` and `square` in numbers_kit.py. Agents do the rest.
"""
KEPT_WORDS = "double(), triple() and square() in numbers_kit.py"
STOP = [
    "Needs your decision",
    f"HANDOFF.md (line 3) keeps {KEPT_WORDS} for you.",
    "It stopped at the plan step, before building.",
    "Write them yourself and send the task again, or allow the agents to write them for one run.",
]
SAVES = """import unittest
from pathlib import Path


class SaveTests(unittest.TestCase):
    def test_save(self):
        (Path.home() / ".numbers-kit").mkdir()
"""
# steps.txt says how many functions the builder has finished after each of its turns.
PROVIDERS = (
    f"""
import json, re, subprocess, sys
from pathlib import Path

if "--help" in sys.argv:
    print("--model <model> e.g. 'fixture'")
    raise SystemExit
WORK = {WORK!r}
home, name = Path(sys.argv[0]).parent.parent, Path(sys.argv[0]).name
prompt = sys.stdin.read()
with (home / "dispatches").open("a") as calls:
    print(name, "write" if "workspace-write" in sys.argv else "read", file=calls)
"""
    + r"""
if name == "codex":
    assert "workspace-write" in sys.argv
    work = Path(sys.argv[sys.argv.index("--cd") + 1])
    log = subprocess.run(["git", "log", "--format=%s"], cwd=work, capture_output=True, text=True)
    turn = len(re.findall(r"^team flow: (?:build|repair)", log.stdout, re.M))
    done = [int(n) for n in (work / "steps.txt").read_text().split()]
    finished = done[min(turn, len(done) - 1)]
    (work / "numbers_kit.py").write_text("".join(
        f"def {key}(n):\n    " + (f"return {text}" if i < finished else "raise NotImplementedError")
        + "\n\n\n" for i, (key, text) in enumerate(WORK.items())) + f"# turn {turn}\n")
    text = f"{finished} of {len(WORK)} functions are finished."
    print(json.dumps({"type":"item.completed","item":{"type":"agent_message","text":text}}))
    print(json.dumps({"type":"turn.completed","model":"fixture",
                      "usage":{"input_tokens":1000, "output_tokens":500}}))
else:
    if "read-only recovery planner" in prompt:
        assert "part of this job" in prompt
        reply = {"action": "repair", "reason": "Some functions are still unfinished",
                 "task": "Finish the remaining functions", "files": ["numbers_kit.py"]}
    elif "You are planning a change" in prompt:
        if Path("HANDOFF.md").exists() and 'allowed in this run: ["' not in prompt:
            kept = ["double", "triple", "square"]
            reply = {"reserved": [{"file": "numbers_kit.py", "functions": kept,
                                   "source": "HANDOFF.md"}]}
        else:
            reply = "Finish the unfinished functions in numbers_kit.py."
    else:
        assert "## Scope check" in prompt and "part of this job" in prompt
        reply = {"approved": True, "scope_ok": True, "findings": []}
    print(json.dumps({"type":"system","subtype":"init","model":"claude-fixture"}))
    text = reply if isinstance(reply, str) else json.dumps(reply)
    print(json.dumps({"type":"result","result":text,"is_error":False,
                      "total_cost_usd":0.01}))
"""
)
CASES: list[dict[str, Any]] = [
    {
        "folder": "progress",
        "steps": "3 5 6",
        "say": "get it to the point where i can demo it",
        "ask": "Should the agents change progress, or just answer?",
        "choose": "Change the project",
        "plan": ["Up to 3 repairs within these limits", "part of this job"],
        "during": ["Repair 2"],
        "end": ["Ready to accept"],
        "accept": True,
    },
    {
        "folder": "stuck",
        "steps": "4 4 6",
        "say": "Get this project working and tested.",
        "plan": ["part of this job"],
        "during": [],
        "end": [
            "2 tests still fail",
            "the last repair fixed none of them",
            "4 of the 6 tests that failed at the start now pass",
            "It stopped at the tests step, on commit ",
            "Open a new plan to try again, or finish the rest yourself.",
            "Nothing in this run has changed since it stopped. Resume would run tests again",
        ],
        "accept": False,
        "resume": "Recheck",
        "again": True,
    },
    {
        "folder": "limited",
        "steps": "3 5 6",
        "say": "Get this project working and tested.",
        "calls": "5",
        "plan": ["part of this job"],
        "during": [],
        "end": [
            "1 test still fails",
            "Another repair needs 3 more agent calls, and 1 of 5 are left.",
            "It stopped at the tests step, on commit ",
            "Raise the limit to at least 7 agent calls, then resume.",
        ],
        "accept": False,
        "resume": "Raise the limit",
        "raise": ["6", "7"],
    },
    {
        "folder": "stuck",
        "say": "the triple function still looks wrong to me",
        "ask": "Should the agents change stuck, or just answer?",
        "choose": "Just answer",
        "plan": ["Read-only question", "No code changes"],
    },
    {
        "folder": "stuck",
        "say": "Add a login page.",
        "plan": ["not part of this job"],
        "add": "also can you centre the title?",
        "unsure": "check whether the login works",
    },
    {
        "folder": "stuck",
        "say": "what's left to do?",
        "plan": ["Read-only question", "No code changes"],
    },
    {
        "folder": "owned",
        "steps": "6",
        "files": {"HANDOFF.md": KEPT},
        "say": "Make all the tests pass.",
        "plan": ["part of this job"],
        "during": [],
        "end": STOP,
        "accept": False,
        "allow": f"You are allowing the agents to write {KEPT_WORDS}.",
    },
    {
        "folder": "owned_team",
        "steps": "6",
        "files": {"HANDOFF.md": KEPT},
        "say": "Use a team of agents to get this project working and tested.",
        "plan": ["part of this job"],
        "during": [],
        "end": STOP,
        "accept": False,
        "type": "go ahead",
        "asks": f"Allow the agents to write {KEPT_WORDS} for one run?",
    },
    {
        "folder": "refused",
        "steps": "3 6",
        "files": {"tests/test_save.py": SAVES},
        "say": "Get this project working and tested.",
        "plan": ["part of this job"],
        "during": ["One repair"],
        "end": [
            "The check sandbox blocked access to ~/.numbers-kit (test_save).",
            "It stopped at the tests step, on commit ",
            "Point the blocked tests at a temporary folder",
            "or leave them out of the test command, then start again",
        ],
        "accept": False,
    },
]


def make(repo: Path, case: dict[str, Any]) -> str:
    (repo / "tests").mkdir(parents=True)
    (repo / "numbers_kit.py").write_text(UNFINISHED)
    (repo / "steps.txt").write_text(case["steps"] + "\n")
    (repo / "tests" / "test_numbers.py").write_text(TESTS)
    (repo / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n")
    for path, text in case.get("files", {}).items():
        (repo / path).write_text(text)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@localhost", "commit", "-qm", "started")
    return git(repo, "rev-parse", "HEAD")


def planner(home: Path) -> None:
    """Guided repairs need a planning model, listed the way Claude Code's own cache lists it."""
    cache = home / "cache" / "model-catalog"
    cache.mkdir(parents=True)
    models = [{"id": "claude-fable-5-2", "name": "Fable 5.2", "section": "main"}]
    listing = {"catalog": {"config": {"models": models}}}
    (cache / "offline-cc.json").write_text(json.dumps(listing))


def exercise(home: Path, shots: Path | None) -> None:
    env = environment(home, PROVIDERS)
    planner(home)
    bases = {c["folder"]: make(home / c["folder"], c) for c in CASES if "steps" in c}
    before = original_tests(home / "progress", env)
    assert before.returncode == 1 and "errors=6" in before.stderr, before.stderr
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    try:
        with app_server(home, env) as url:
            subprocess.run(
                [
                    "node",
                    str(HERE / "outcomes.mjs"),
                    url,
                    str(home),
                    str(port),
                    str(shots or ""),
                    json.dumps(CASES),
                ],
                check=True,
                timeout=240,
            )
    finally:
        for log in (home / "runs").glob("*/events.jsonl"):
            if being_written(log):
                request_stop(log.parent)
                wait_for("worker cleanup", lambda log=log: not being_written(log))
    results: dict[str, list[Any]] = {}
    for state in sorted((home / "runs").glob("*/state.json")):
        saved = json.loads(state.read_text())
        log = list(read_events(state.parent / "events.jsonl"))
        results.setdefault(Path(saved["repo"]).name, []).append((saved, log))
    assert {name: len(runs) for name, runs in results.items()} == {
        "progress": 1,
        "stuck": 1,
        "limited": 1,
        "owned": 2,
        "owned_team": 1,
        "refused": 1,
    }

    [(saved, log)] = results["progress"]
    assert [e["status"] for e in log if e["kind"] == "check"] == ["FAIL", "FAIL", "PASS"]
    assert saved["result"]["independent"] == {"b1.review": True} and saved["spent"]["calls"] == 7
    repo = home / "progress"
    assert git(repo, "rev-parse", "HEAD") == saved["result"]["revision"] != bases["progress"]
    after = original_tests(repo, env)
    assert after.returncode == 0 and "Ran 7 tests" in after.stderr, after.stderr

    [(saved, log)] = results["stuck"]
    assert saved["ended"]["state"] == "failed" and saved["spent"]["calls"] == 4
    assert "original revision" not in log[-1]["reason"]
    assert git(home / "stuck", "rev-parse", "HEAD") == bases["stuck"]

    # Too few calls for the next repair. The same run went on once its limit was raised.
    [(saved, log)] = results["limited"]
    assert [e["state"] for e in log if e["kind"] == "run_finished"] == ["failed", "passed"]
    assert saved["spent"]["calls"] == 7
    assert saved["result"]["revision"] == git(home / "limited", "rev-parse", "HEAD")

    # Code kept for the owner. One planner ran, nothing was built, and only the button allowed it.
    stopped, allowed = results["owned"]
    for saved, log in (stopped, *results["owned_team"]):
        assert [e["step"] for e in log if e["kind"] == "agent_started"] == ["plan"]
        assert saved["ended"]["state"] == "failed" and "allowed in this run" not in log[0]["task"]
    assert 'allowed in this run: ["numbers_kit.py::double"' in allowed[1][0]["task"]
    assert allowed[0]["result"]["revision"] == git(home / "owned", "rev-parse", "HEAD")
    assert original_tests(home / "owned", env).returncode == 0
    assert git(home / "owned_team", "rev-parse", "HEAD") == bases["owned_team"]

    # Six real failures and one that only the sandbox caused. The six were repaired. Then the run
    # stopped, because the blocked test was never sent for repair and never counts as passed.
    [(saved, log)] = results["refused"]
    sent = [e for e in log if e["kind"] == "agent_started"]
    assert [e["step"] for e in sent] == ["plan", "build", "recover", "repair"], sent
    assert [e["status"] for e in log if e["kind"] == "check"] == ["FAIL", "FAIL"]
    assert saved["ended"]["state"] == "failed" and saved["spent"]["calls"] == 4
    made = git(home / "refused", "show", saved["walkers"]["b1"]["branch"] + ":numbers_kit.py")
    assert "NotImplementedError" not in made and not (home / ".numbers-kit").exists()
    assert git(home / "refused", "rev-parse", "HEAD") == bases["refused"]
    for name in bases:
        assert git(home / name, "status", "--porcelain") == ""
    print("Offline outcomes passed. A red project was finished, one without progress stopped,")
    print("one out of calls went on after its limit was raised, an open plan survived a polite")
    print("addition and an unclear one, an unclear sentence got one")
    print("question first, code kept for the owner was left alone, and")
    print("a failure that only the check sandbox caused did not hold up the repair of the others.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="stage-outcomes-") as scratch:
        exercise(
            Path(scratch).resolve(), Path(sys.argv[1]).absolute() if len(sys.argv) > 1 else None
        )
