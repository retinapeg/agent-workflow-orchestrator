"""Bounded, offline endurance check for app-launched builds on macOS.

Run once in the foreground. Use only a newly created fixture's two stand-in CLIs.
Crash the disposable worker during a sandboxed command after the build has committed.
Observe the supervisor, then reconnect through a fresh app server and verify delivery.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import signal
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

from workflows import app_server, fixture, git

from agent_arena.events import being_written, read_events
from agent_arena.runs import request_stop

CONTRACT = """\
import sys, time
from base import number
until = time.monotonic() + float(sys.argv[1])
samples = 0
while True:
    if number() != 42:
        raise ValueError("wrong answer")
    samples += 1
    left = until - time.monotonic()
    if left <= 0:
        break
    time.sleep(min(left, 15))
print(samples, "samples passed")
"""


def api(url: str, name: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    if not url.startswith("http://127.0.0.1:"):
        raise ValueError("expected a scratch server on loopback")
    req = Request(
        url + "api/" + name,
        data=json.dumps(payload).encode() if payload else None,
        headers={"Content-Type": "application/json", "X-Team-Watch": "1"},
    )
    with urlopen(req, timeout=20) as response:
        return json.load(response)


def request(repo: Path, seconds: int) -> dict[str, Any]:
    count = max(2, math.ceil(seconds / 1800))
    interval = math.ceil(seconds / count)
    gates = [
        {
            "kind": "check",
            "id": f"gate{n + 1}",
            "timeout": interval + 60,
            "command": f"python3 -B test.py {interval}",
        }
        for n in range(count)
    ]
    nodes = [
        {"kind": "plan", "id": "plan", "model": "claude:haiku"},
        {"kind": "build", "id": "build", "model": "codex:fixture"},
        *gates,
        {"kind": "review", "id": "review", "model": "claude:haiku"},
        {"kind": "deliver", "id": "deliver"},
    ]
    edges = [
        {
            "from": a["id"],
            "to": b["id"],
            "when": "pass" if a["kind"] in ("check", "review") else "always",
        }
        for a, b in zip(nodes, nodes[1:], strict=False)
    ]
    return {
        "mode": "flow",
        "text": "Make number() return 42 and preserve the test.",
        "repo": str(repo),
        "spec": {
            "overnight": True,
            "protect": ["test.py"],
            "nodes": nodes,
            "edges": edges,
            "limits": {
                "calls": 3,
                "parallel": 1,
                "retries": 0,
                "minutes": math.ceil(seconds / 60) + 3,
            },
        },
    }


def checkpoint(folder: Path) -> dict[str, Any]:
    return json.loads((folder / "state.json").read_text())


def interrupt_fixture(folder: Path, supervisor: int) -> tuple[int, str]:
    """Signal only the current worker the scratch launch created, never an arbitrary PID."""
    limit = time.monotonic() + 20
    while time.monotonic() < limit:
        state = checkpoint(folder)
        processes = folder / "children.json"
        if state.get("ended"):
            raise RuntimeError(state["ended"])
        walker = state["walkers"].get("b1", {})
        if (
            walker.get("cursor") == "gate1"
            and processes.is_file()
            and json.loads(processes.read_text())
        ):
            break
        time.sleep(0.05)
    else:
        raise TimeoutError("first check did not start")
    owner = state["owner"]
    if type(owner) is not int or owner <= 1 or owner == supervisor:
        raise RuntimeError("bad worker identity")
    repo = folder.parent.parent / "project"
    revision = git(repo, "rev-parse", walker["branch"])
    command = (
        subprocess.check_output(
            ["ps", "-p", str(owner), "-o", "ppid=,command="], text=True, timeout=5
        )
        .strip()
        .split(maxsplit=1)
    )
    if (
        len(command) != 2
        or int(command[0]) != supervisor
        or f"-m agent_arena.detached --worker {folder} " not in command[1]
        or checkpoint(folder)["owner"] != owner
        or state["spent"]["calls"] != 2
        or state["spent"].get("pending") != 0
        or not being_written(folder / "events.jsonl")
    ):
        raise RuntimeError("refusing to interrupt an unverified process")
    os.kill(owner, signal.SIGKILL)
    print("Scratch app server closed. Interrupted the disposable worker during gate1.", flush=True)
    return owner, revision


def exercise(home: Path, seconds: int) -> None:
    env = fixture(home)
    repo, runs = home / "project", home / "runs"
    (repo / "test.py").write_text(CONTRACT)
    git(
        repo,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@localhost",
        "commit",
        "-qam",
        "contract",
    )
    base = git(repo, "rev-parse", "HEAD")
    payload = request(repo, seconds)
    start = time.monotonic()
    began = datetime.now(UTC).isoformat(timespec="seconds")
    deadline = start + seconds + 240
    folder = None
    try:
        with app_server(home, env) as url:
            empty = api(url, "runs")
            if empty["runs"] or Path(empty["root"]) != runs:
                raise RuntimeError("a disposable empty run root is required")
            version = api(url, "version")
            checked = api(url, "flow/check", payload)
            payload.update({k: checked[k] for k in ("spec", "revision", "repo_head")})
            reply = api(url, "start", payload)
            supervisor = reply["pid"]
            ready = time.monotonic() + 15
            while time.monotonic() < ready and not list(runs.glob("*-flow-*/state.json")):
                time.sleep(0.05)
            (file,) = runs.glob("*-flow-*/state.json")
            folder = file.parent
        worker, revision = interrupt_fixture(folder, supervisor)
        now = time.monotonic()
        seen = 0
        recovered = False
        while now < deadline:
            state = checkpoint(folder)
            if state["ended"]:
                break
            if not recovered and state["owner"] != worker:
                recovered = True
                print("New worker owns the run. Completed work remains committed.", flush=True)
            if not recovered and now - start > 90:
                raise TimeoutError("worker replacement did not take over")
            if now - start > 90 and not being_written(folder / "events.jsonl"):
                if checkpoint(folder)["ended"]:
                    break
                raise RuntimeError("lost event writer")
            passed = len(state["walkers"]["b1"]["gates"])
            if passed != seen:
                seen = passed
                print(
                    datetime.now(UTC).isoformat(timespec="seconds"),
                    "gates recorded",
                    seen,
                    "elapsed seconds",
                    int(now - start),
                    flush=True,
                )
            time.sleep(0.25 if not recovered or seconds < 90 else min(15, seconds / 60))
            now = time.monotonic()
        else:
            raise TimeoutError("endurance check exceeded its deadline")
        state = checkpoint(folder)
        assert state["ended"]["state"] == "passed", state["ended"]
        limit = time.monotonic() + 15
        while being_written(folder / "events.jsonl") and time.monotonic() < limit:
            time.sleep(0.1)
        assert not being_written(folder / "events.jsonl")
        events = list(read_events(folder / "events.jsonl"))
        assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
        (resumed,) = [e for e in events if e["kind"] == "run_resumed"]
        assert resumed["pid"] == supervisor and state["owner"] != worker
        assert resumed["implementation"]["python_source_sha256"] == version["python_source_sha256"]
        attempts = [e["step"] for e in events if e["kind"] == "agent_started"]
        assert attempts == ["plan", "build", "review"], attempts
        checks = [e for e in events if e["kind"] == "check"]
        assert sum(e["kind"] == "step_started" and e["step"] == "gate1" for e in events) == 2
        expected = [n["id"] for n in payload["spec"]["nodes"] if n["kind"] == "check"]
        assert [e["name"] for e in checks] == ["b1." + name for name in expected]
        assert all(e["status"] == "PASS" and e["sandboxed"] for e in checks)
        assert state["spent"]["calls"] == 3 and state["spent"]["pending"] == 0
        assert seconds <= state["spent"]["seconds"] <= payload["spec"]["limits"]["minutes"] * 60
        assert state["result"]["independent"] == {"b1.review": True}
        final = git(repo, "rev-parse", state["result"]["branch"])
        assert final == revision and git(repo, "rev-parse", final + "^") == base
        assert git(repo, "diff", "--name-only", base, final) == "base.py"
        assert git(repo, "rev-parse", "HEAD") == base and not git(repo, "status", "--porcelain")
        with app_server(home, env) as url:
            (summary,) = api(url, "runs")["runs"]
            assert summary["name"] == folder.name and summary["outcome"] == "passed"
        print(
            json.dumps(
                {
                    "began": began,
                    "finished": datetime.now(UTC).isoformat(timespec="seconds"),
                    "source": version["python_source_sha256"],
                    "revision": version["commit"],
                    "result": "passed",
                    "elapsed_seconds": round(time.monotonic() - start, 1),
                    "work_seconds": state["spent"]["seconds"],
                    "resumes": 1,
                    "checks": len(checks),
                    "stand_in_dispatches": attempts,
                    "provider_calls": 0,
                    "events": len(events),
                    "committed_build_reused": True,
                    "fresh_server_readback": True,
                }
            ),
            flush=True,
        )
    finally:
        if folder and not checkpoint(folder).get("ended"):
            request_stop(folder)
            until = time.monotonic() + 25
            while being_written(folder / "events.jsonl") and time.monotonic() < until:
                time.sleep(0.2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=20)
    args = parser.parse_args()
    if sys.platform != "darwin" or not 20 <= args.seconds <= 28800 or not __debug__:
        parser.error("Use macOS with assertions enabled and a duration of 20 to 28800 seconds.")
    with tempfile.TemporaryDirectory(prefix="stage-endurance-") as home:
        exercise(Path(home).resolve(), args.seconds)
