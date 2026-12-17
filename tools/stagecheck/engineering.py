"""Exercise Stage's engineering APIs and two CLI adapters on a disposable offline project."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.error import HTTPError

from endurance import api, checkpoint
from workflows import app_server, environment, git

from agent_arena.events import being_written, read_events
from agent_arena.history import History
from agent_arena.runs import request_stop

REQUEST = (
    "Fix leap year detection in calendar_math.py. "
    "Use Codex for implementation and Claude for independent review. "
    "Limit to 5 minutes, 3 calls and $0.30. Allow one repair and zero retries."
)
PRICING = """\
version = "offline-fixture"
[models.fixture]
source = "synthetic"
retrieved = "2026-12-16"
input_per_mtok = 50
output_per_mtok = 100
"""
TESTS = """\
import unittest
from calendar_math import leap


class CalendarTests(unittest.TestCase):
    def test_ordinary_year(self):
        self.assertFalse(leap(2023))

    def test_leap_year(self):
        self.assertTrue(leap(2024))

    def test_century(self):
        self.assertFalse(leap(1900), "1900 is not a leap year")

    def test_four_centuries(self):
        self.assertTrue(leap(2000))
"""
# These are separate processes. The reviewer checks against a standard library oracle.
PROVIDERS = r"""
import calendar, json, runpy, sys
from decimal import Decimal
from pathlib import Path

if "--help" in sys.argv:
    print("--model <model> e.g. 'fixture'")
    raise SystemExit
prompt = sys.stdin.read()
if Path(sys.argv[0]).name == "codex":
    assert "workspace-write" in sys.argv
    work = Path(sys.argv[sys.argv.index("--cd") + 1])
    feedback = prompt.partition("Why the work came back")[2]
    rule = "year % 4 == 0"
    if feedback:
        assert "1900 is not a leap year" in feedback
        rule += " and (year % 100 != 0 or year % 400 == 0)"
    (work / "calendar_math.py").write_text(f"def leap(year):\n    return {rule}\n")
    text = "Handled Gregorian centuries." if feedback else "Handled multiples of four."
    print(json.dumps({"type":"item.completed","item":{"type":"agent_message","text":text}}))
    usage = {"input_tokens":1000, "output_tokens":500, "cached_input_tokens":0,
             "cache_write_input_tokens":0, "reasoning_output_tokens":0}
    print(json.dumps({"type":"turn.completed","model":"fixture","usage":usage}))
else:
    assert Path(sys.argv[0]).name == "claude"
    assert Decimal(sys.argv[sys.argv.index("--max-budget-usd")+1]) == Decimal("0.10")
    assert "## Scope check" in prompt and "scope_ok" in prompt
    assert 'Account for every path in ["calendar_math.py"]' in prompt
    assert "## The change" in prompt and "calendar_math.py" in prompt
    leap = runpy.run_path("calendar_math.py")["leap"]
    bad = [str(y) for y in range(1600,2400) if leap(y) != calendar.isleap(y)]
    verdict = json.dumps({"approved": not bad, "findings": bad, **({"scope_ok":True} if not bad else {})})
    print(json.dumps({"type":"system","subtype":"init","model":"claude-fixture"}))
    print(json.dumps({"type":"result","result":verdict,"is_error":False,"total_cost_usd":0.10}))
"""
# Hold Git inside the *disposable* project after the second commit has landed. No
# instrumentation or special provider branch in the application under test.
HOOK = """
import subprocess, time
from pathlib import Path

here = Path(__file__).resolve().parent
title = subprocess.check_output(["git", "log", "-1", "--format=%s"], text=True)
if title.strip() == "team flow: build, visit 2":
    (here / "repaired").touch()
    end = time.monotonic() + 45
    while not (here / "release").exists() and time.monotonic() < end:
        time.sleep(.025)
    (here / "released").touch()
"""


def wait_for(label: str, done: Callable[[], bool]) -> None:
    end = time.monotonic() + 45
    while time.monotonic() < end:
        if done():
            return
        time.sleep(0.05)
    raise TimeoutError(label)


def original_tests(repo: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-q"],
        cwd=repo,
        capture_output=True,
        text=True,
        env=env,
        timeout=20,
    )


def interrupt(folder: Path, owner: int, hook: Path) -> str:
    def ready() -> bool:
        current = checkpoint(folder)
        if current.get("ended"):
            raise RuntimeError(current["ended"])
        return (hook / "repaired").exists()

    wait_for("the post-commit hook", ready)
    state = checkpoint(folder)
    log = folder / "events.jsonl"
    candidate = git(Path(state["repo"]), "rev-parse", state["walkers"]["b1"]["branch"])
    command = subprocess.check_output(
        ["ps", "-p", str(owner), "-o", "command="], text=True, timeout=5
    )
    if (
        owner <= 1
        or owner != state["owner"]
        or next(read_events(log))["pid"] != owner
        or "-m agent_arena flow " not in command
        or str(folder.parent) not in command
        or state["spent"]["calls"] != 2
        or state["spent"]["pending"]
        or not being_written(log)
        or (hook / "released").exists()
    ):
        raise RuntimeError("refusing to interrupt an unverified worker")
    os.kill(owner, signal.SIGKILL)
    (hook / "release").touch()
    wait_for("worker exit", lambda: (hook / "released").exists() and not being_written(log))
    assert History(folder.parent).get(folder.name)["state"] == "interrupted"
    return candidate


def exercise(home: Path) -> dict[str, Any]:
    env = environment(home, PROVIDERS)
    table = home / "pricing.toml"
    table.write_text(PRICING)
    env["AGENT_PRICING_FILE"] = str(table)
    repo, runs = home / "project", home / "runs"
    tests = repo / "tests" / "test_calendar.py"
    tests.parent.mkdir()
    tests.write_text(TESTS)
    (repo / "calendar_math.py").write_text("def leap(year):\n    return False\n")
    (repo / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(
        repo, "-c", "user.name=Test", "-c", "user.email=test@localhost", "commit", "-qm", "contract"
    )
    base = git(repo, "rev-parse", "HEAD")
    original = original_tests(repo, env)
    assert original.returncode == 1 and "failures=2" in original.stderr, original.stderr
    hook = repo / ".git" / "hooks"
    hook.mkdir(exist_ok=True)
    git(repo, "config", "core.hooksPath", str(hook))
    (hook / "post-commit").write_text(f"#!{sys.executable}\n{HOOK}")
    (hook / "post-commit").chmod(0o700)
    folder = None
    try:
        with app_server(home, env) as url:
            decision = api(
                url,
                "intent",
                {
                    "text": REQUEST,
                    "draft": {"repo": str(repo)},
                    "models": ["claude:fixture", "codex:fixture"],
                },
            )
            assert decision["intent"] == "engineering", decision
            checked = api(url, "flow/check", {"spec": decision["spec"]})
            spec = checked["spec"]
            assert spec == decision["spec"] and checked["repo_head"] == base
            build, test, review, deliver = spec["nodes"]
            assert build["model"] == "codex:fixture" and review["model"] == "claude:fixture"
            assert (
                review["independent"] and test["kind"] == "check" and deliver["kind"] == "deliver"
            )
            limits = spec["limits"]
            assert [limits[k] for k in ("minutes", "calls", "cycles", "retries")] == [5, 3, 1, 0]
            assert Decimal(limits["usd"]) == Decimal("0.30")
            assert not list(runs.glob("*/events.jsonl"))
            launch = api(
                url,
                "start",
                {
                    "mode": "flow",
                    "text": REQUEST,
                    "repo": str(repo),
                    **{k: checked[k] for k in ("spec", "revision", "repo_head")},
                },
            )
            wait_for("the initial checkpoint", lambda: any(runs.glob("*-flow-*/state.json")))
            folder = next(runs.glob("*-flow-*/state.json")).parent
            assert spec == checkpoint(folder)["spec"]
            repaired = interrupt(folder, launch["pid"], hook)
            before = checkpoint(folder)["spent"]
            assert before["calls"] == 2 and before["cycles"] == 1
            assert Decimal(before["usd"]) == Decimal("0.20")
            assert git(repo, "rev-parse", "HEAD") == base
        # A new application instance has only the durable record.
        with app_server(home, env) as url:
            api(url, f"resume?run={folder.name}", {"limits": {}})
            log = folder / "events.jsonl"
            wait_for(
                "resume completion",
                lambda: bool(checkpoint(folder)["ended"]) and not being_written(log),
            )
            state = checkpoint(folder)
            events = list(read_events(log))
            assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
            assert [e["kind"] for e in events if e["kind"].startswith("run_")] == [
                "run_started",
                "run_resumed",
                "run_finished",
            ]
            calls = [e for e in events if e["kind"] == "agent_started"]
            assert [(e["provider"], e["model"]) for e in calls] == [
                ("codex", "fixture"),
                ("codex", "fixture"),
                ("claude", "fixture"),
            ]
            assert (
                "1900 is not a leap year" in calls[1]["task"].partition("Why the work came back")[2]
            )
            checks = [e for e in events if e["kind"] == "check"]
            assert [e["status"] for e in checks] == ["FAIL", "PASS"]
            first, passed = checks
            reviewed = next(
                e for e in events if e["kind"] == "step_finished" and e["type"] == "review"
            )
            end = events[-1]
            assert end["ok"] and end["independent"] == {"b1.review": True}, end
            assert state["spec"] == spec and state["spent"]["seconds"] >= before["seconds"]
            assert state["spent"]["unpriced"] == state["spent"]["pending"] == 0
            assert Decimal(state["spent"]["usd"]) == Decimal(end["cost_usd"]) == Decimal("0.30")
            assert end["calls"] == 3 and state["spent"]["cycles"] == 1
            assert reviewed["outcome"] == "pass"
            assert repaired == reviewed["revision"] == passed["revision"] == end["revision"]
            assert git(repo, "rev-parse", repaired + "^") == first["revision"]
            assert git(repo, "rev-parse", repaired + "^^") == base
            assert git(repo, "rev-parse", "HEAD") == base
            accept = f"accept?run={folder.name}"
            try:
                api(url, accept, {"revision": first["revision"]})
            except HTTPError as refused:
                assert refused.code == 400 and "differs" in json.load(refused)["error"]
            else:
                raise AssertionError("accepted the failed candidate")
            assert git(repo, "rev-parse", "HEAD") == base
            kept = api(url, accept, {"revision": repaired, "paths": ["calendar_math.py"]})
            assert (
                kept["accepted"] and kept["revision"] == git(repo, "rev-parse", "HEAD") == repaired
            )
        assert git(repo, "diff", "--name-only", base, repaired) == "calendar_math.py"
        assert tests.read_text() == TESTS
        final = original_tests(repo, env)
        assert final.returncode == 0 and "Ran 4 tests" in final.stderr, final.stderr
        assert not git(repo, "status", "--porcelain")
        assert len(git(repo, "worktree", "list").splitlines()) == 1
        return {
            "offline": True,
            "request": REQUEST,
            "base": base,
            "original_failures": 2,
            "test_sha256": hashlib.sha256(tests.read_bytes()).hexdigest(),
            "workflow": [n["kind"] for n in spec["nodes"]],
            "command": test["command"],
            "limits": limits,
            "dispatches": [e["agent"] for e in calls],
            "failed": first["revision"],
            "feedback": "1900 is not a leap year",
            "interruption": "SIGKILL after the repair commit, before Git returned",
            "calls_before": before["calls"],
            "calls_after": end["calls"],
            "simulated_usd_before": before["usd"],
            "simulated_usd_after": end["cost_usd"],
            "cycles": state["spent"]["cycles"],
            "seconds": end["seconds"],
            "review_comparisons": 800,
            "stale_acceptance_refused": True,
            "recovered": repaired,
            "tested": passed["revision"],
            "approved": reviewed["revision"],
            "delivered": kept["revision"],
            "tests_after_delivery": 4,
            "clean": True,
        }
    finally:
        (hook / "release").touch(exist_ok=True)
        if folder and being_written(folder / "events.jsonl"):
            request_stop(folder)
            wait_for("cleanup", lambda: not being_written(folder / "events.jsonl"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--keep", type=Path, help="Create a new directory to retain the project and run evidence."
    )
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run with assertions enabled.")
    if args.keep:
        args.keep.mkdir(mode=0o700)
        summary = exercise(args.keep.resolve())
    else:
        with tempfile.TemporaryDirectory(prefix="engineering-") as scratch:
            summary = exercise(Path(scratch).resolve())
    print(json.dumps(summary, indent=2))
