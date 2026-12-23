"""One overnight run that nobody looks after, from the typed sentence to a tested result.

A throwaway project starts with six failing tests. The page is driven with real input until the
plan is approved, and nothing touches the run after that. The builder finishes one function per
turn, so the run needs five repairs. On the way Claude and Codex each report a usage limit and the
worker is killed during a test. Later its replacement and the supervisor are killed in the middle
of a builder's turn, and the app closes. Then this Mac says that it has started again, and the app
is opened. Every model is a local stand-in, and so are the programs that name the power source and
the time of the last start. The Mac itself is not restarted.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from endurance import api, checkpoint
from engineering import original_tests, wait_for
from outcomes import WORK, make, planner
from workflows import HERE, app_server, environment, git

from agent_arena import flow
from agent_arena.events import being_written, read_events
from agent_arena.runs import request_stop, sign_of_life

SLOW = """import time
import unittest


class SlowTests(unittest.TestCase):
    def test_slow(self):
        time.sleep(1.5)
"""
# steps.txt says how many functions the builder has finished after each of its turns.
PROVIDERS = (
    f"""
import json, os, re, subprocess, sys, time
from pathlib import Path

if "--help" in sys.argv:
    print("--model <model> e.g. 'fixture'")
    raise SystemExit
WORK = {WORK!r}
home, name = Path(sys.argv[0]).parent.parent, Path(sys.argv[0]).name
prompt = sys.stdin.read()
with (home / "dispatches").open("a") as calls:
    print(name, file=calls)
assert not [key for key in os.environ if key.endswith("API_KEY")]
"""
    + r"""
def once(what):  # true the first time only, also after a restart
    mark = home / what
    first = not mark.exists()
    mark.touch()
    return first


if name == "codex":
    assert "workspace-write" in sys.argv
    work = Path(sys.argv[sys.argv.index("--cd") + 1])
    log = subprocess.run(["git", "log", "--format=%s"], cwd=work, capture_output=True, text=True)
    turn = 1 + len(re.findall(r"^team flow: (?:build|repair)", log.stdout, re.M))
    half = work / "half.txt"
    if turn == 4 and once("codex-limit"):
        half.write_text("The unfinished work of a refused turn.\n")
        text = "You've hit your usage limit. Upgrade to Pro or try again in 6 seconds."
        print(json.dumps({"type":"turn.failed","error":{"message":text}}))
        raise SystemExit(1)
    if turn == 4:
        assert half.exists() and "## Go on from here" in prompt
        half.unlink()
    if turn == 5 and once("mid-turn"):
        (work / "numbers_kit.py").write_text("def half(:\n")
        half.write_text("Lost with the power.\n")
        time.sleep(90)
    assert not half.exists()
    finished = [int(n) for n in (work / "steps.txt").read_text().split()][turn - 1]
    (work / "numbers_kit.py").write_text("".join(
        f"def {key}(n):\n    " + (f"return {text}" if i < finished else "raise NotImplementedError")
        + "\n\n\n" for i, (key, text) in enumerate(WORK.items())))
    text = f"{finished} of {len(WORK)} functions are finished."
    print(json.dumps({"type":"item.completed","item":{"type":"agent_message","text":text}}))
    print(json.dumps({"type":"turn.completed","model":"fixture",
                      "usage":{"input_tokens":1000, "output_tokens":500}}))
else:
    print(json.dumps({"type":"system","subtype":"init","model":"claude-fixture"}))
    if "read-only recovery planner" in prompt:
        if once("claude-limit"):
            info = {"status":"rejected", "resetsAt":time.time() + 8}
            print(json.dumps({"type":"rate_limit_event","rate_limit_info":info}))
            print(json.dumps({"type":"result","result":"You've hit your limit","is_error":True}))
            raise SystemExit(1)
        reply = {"action":"repair", "reason":"Some functions are still unfinished",
                 "task":"Finish the next function", "files":["numbers_kit.py"]}
    elif "You are planning a change" in prompt:
        reply = "Finish the unfinished functions in numbers_kit.py."
    else:
        assert "## Scope check" in prompt and "part of this job" in prompt
        reply = {"approved":True, "scope_ok":True, "findings":[]}
    text = reply if isinstance(reply, str) else json.dumps(reply)
    print(json.dumps({"type":"result","result":text,"is_error":False,"total_cost_usd":0.01}))
"""
)


def events(folder: Path) -> list[dict[str, Any]]:
    return list(read_events(folder / "events.jsonl"))


def going(folder: Path) -> dict[str, Any]:
    state = checkpoint(folder)
    if state["ended"]:
        raise RuntimeError(state["ended"])
    return state


def processes(folder: Path) -> tuple[int, int]:
    """The supervisor and the worker of this run. Nothing else is ever signalled."""
    supervisor, worker = sign_of_life(folder)["pid"], going(folder)["owner"]
    said = {}
    for pid in (supervisor, worker):
        line = subprocess.check_output(["ps", "-p", str(pid), "-o", "ppid=,command="], text=True)
        said[pid] = line.strip().split(maxsplit=1)
    if (
        min(supervisor, worker) <= 1
        or int(said[worker][0]) != supervisor
        or f"-m agent_arena.detached --worker {folder} " not in said[worker][1]
        or "-m agent_arena.detached " not in said[supervisor][1]
        or str(folder.parent) not in said[supervisor][1]
    ):
        raise RuntimeError("refusing to interrupt an unverified process")
    return supervisor, worker


def lose_worker(folder: Path) -> None:
    """Kill the worker in the middle of its third test run. Its supervisor replaces it."""
    (tests,) = (n["id"] for n in going(folder)["spec"]["nodes"] if n["kind"] == "check")
    children = folder / flow.CHILDREN_FILE

    def testing() -> bool:
        going(folder)
        steps = [e["step"] for e in events(folder) if e["kind"] == "step_started"]
        if steps.count(tests) < 3 or steps[-1] != tests or not children.is_file():
            return False
        return bool(json.loads(children.read_text()))

    wait_for("the third test run", testing)
    _, worker = processes(folder)
    os.kill(worker, signal.SIGKILL)
    wait_for("another worker", lambda: going(folder)["owner"] != worker)
    print("The worker was killed during a test. Its supervisor replaced it.", flush=True)


def cut_power(home: Path, folder: Path) -> None:
    """Kill the supervisor and the worker in the middle of a builder's turn."""
    wait_for("the turn that is cut off", lambda: bool(going(folder)) and (home / "mid-turn").exists())
    for pid in processes(folder):
        os.kill(pid, signal.SIGKILL)
    wait_for("both to go", lambda: not being_written(folder / "events.jsonl"))
    assert not sign_of_life(folder).get("over") and not checkpoint(folder)["ended"]


def exercise(home: Path, shots: Path | None) -> None:
    env = environment(home, PROVIDERS)
    planner(home)
    started = home / "started"  # when this Mac last started, as far as the app can tell
    started.write_text(str(int(time.time()) - 3600))
    tool = home / "bin" / "sysctl"
    tool.write_text(f"#!/bin/sh\necho \"{{ sec = $(cat '{started}'), usec = 0 }}\"\n")
    tool.chmod(0o700)
    repo, runs = home / "night", home / "runs"
    base = make(repo, {"steps": "1 2 3 4 5 6", "files": {"tests/test_slow.py": SLOW}})
    before = original_tests(repo, env)
    assert before.returncode == 1 and "errors=6" in before.stderr, before.stderr

    def page(url: str, part: str) -> None:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        command = ["node", str(HERE / "overnight.mjs"), url, str(home), str(port), str(shots or "")]
        subprocess.run([*command, part], check=True, timeout=150)

    began, folder = time.monotonic(), None
    try:
        with app_server(home, env) as url:
            page(url, "evening")
            (state,) = runs.glob("*/state.json")
            folder = state.parent
            lose_worker(folder)
            cut_power(home, folder)
        started.write_text(str(int(time.time()) + 1))
        print("The supervisor and its worker were killed during a repair. The app closed.", flush=True)
        with app_server(home, env) as url:
            page(url, "morning")
    finally:
        for log in runs.glob("*/events.jsonl"):
            if being_written(log):
                request_stop(log.parent)
                wait_for("worker cleanup", lambda log=log: not being_written(log))
            flow.Ledger(log.parent / flow.CHILDREN_FILE).stop_strays()
    elapsed = round(time.monotonic() - began)

    # One run did it all, and it went on by itself twice.
    assert folder and [state.parent for state in runs.glob("*/state.json")] == [folder]
    saved, log = checkpoint(folder), events(folder)
    assert saved["ended"]["state"] == "passed", saved["ended"]
    assert [e["seq"] for e in log] == list(range(1, len(log) + 1))
    assert sum(e["kind"] == "run_started" for e in log) == 1
    went_on = [(e["why"], e["automatic"]) for e in log if e["kind"] == "run_resumed"]
    assert went_on == [("worker", 1), ("restart", 2)], went_on
    # Each tool's limit was waited for once. Refused and lost calls count like any other.
    waits = [
        (e["what"], e["provider"])
        for e in log
        if e["kind"] == "note" and e.get("what") in ("waiting", "waited")
    ]
    assert waits == [(w, p) for p in ("claude", "codex") for w in ("waiting", "waited")], waits
    calls = (home / "dispatches").read_text().split()
    assert saved["spent"]["calls"] == len(calls), (saved["spent"], calls)
    # A build and five repairs, each tested. Only the last test run passed.
    checks = [e["status"] for e in log if e["kind"] == "check"]
    assert checks == ["FAIL"] * 5 + ["PASS"], checks
    final, branch = saved["result"]["revision"], saved["result"]["branch"]
    assert git(repo, "rev-parse", branch) == final
    turns = git(repo, "log", "--format=%s", f"{base}..{final}").splitlines()
    assert sum(t.startswith(("team flow: build", "team flow: repair")) for t in turns) == 6, turns
    # The result passes the project's own tests. His checkout is as he left it.
    assert git(repo, "diff", "--name-only", base, final) == "numbers_kit.py"
    assert git(repo, "rev-parse", "HEAD") == base and not git(repo, "status", "--porcelain")
    git(home, "clone", "-q", "-b", branch, str(repo), str(home / "delivered"))
    after = original_tests(home / "delivered", env)
    assert after.returncode == 0 and "Ran 8 tests" in after.stderr, after.stderr
    # Opening the app once more starts nothing.
    with app_server(home, env) as url:
        (run,) = api(url, "runs")["runs"]
        time.sleep(1.5)
    assert run["outcome"] == "passed" and events(folder) == log
    print(
        json.dumps(
            {
                "result": "passed",
                "elapsed_seconds": elapsed,
                "runs": 1,
                "failing_tests_at_the_start": 6,
                "repairs": 5,
                "usage_limits": 2,
                "went_on_by_itself": [why for why, _ in went_on],
                "stand_in_calls": len(calls),
                "provider_calls": 0,
            }
        )
    )
    print("One sentence became a tested result overnight, and nobody touched the run.")


if __name__ == "__main__":
    if sys.platform != "darwin" or not __debug__:
        raise SystemExit("Use macOS with assertions enabled.")
    with tempfile.TemporaryDirectory(prefix="stage-overnight-") as scratch:
        exercise(
            Path(scratch).resolve(), Path(sys.argv[1]).absolute() if len(sys.argv) > 1 else None
        )
