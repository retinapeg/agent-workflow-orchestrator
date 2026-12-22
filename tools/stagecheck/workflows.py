"""Offline Stage exercise in a disposable application home, with stand-in CLIs."""

from __future__ import annotations

import json
import os
import select
import shutil
import socket
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent
FAKE = r"""
import json, sys
from pathlib import Path
args = sys.argv[1:]
if "--help" in args:
    print("--model <model> e.g. 'haiku' or 'sonnet'")
    raise SystemExit
task = sys.stdin.read()
reply = '{"approved":true,"findings":[]}'
if "## Scope check" in task:
    reply = '{"approved":true,"scope_ok":true,"findings":[]}'
if "--cd" in args:
    place = Path(args[args.index("--cd")+1])
    if (place/"base.py").exists() and "workspace-write" in args:
        (place/"base.py").write_text("def number(): return 42\n")
        (place/"test.py").write_text("raise SystemExit(1)\n")
        reply = "Implemented number."
    print(json.dumps({"type":"item.completed","item":{"type":"agent_message","text":reply}}))
    print(json.dumps({"type":"turn.completed","usage":{"input_tokens":5,"output_tokens":3}}))
else:
    print(json.dumps({"type":"system","subtype":"init","model":"claude-fixture"}))
    print(json.dumps({"type":"result","result":reply,"is_error":False,"total_cost_usd":0}))
"""


def git(repo: Path, *args: str) -> str:
    # Ignore Git hook environments pointing at the caller's index or project.
    env = {
        "HOME": str(repo.parent),
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "GIT_CEILING_DIRECTORIES": str(repo.parent),
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True, env=env).strip()


def environment(folder: Path, provider: str) -> dict[str, str]:
    tools, repo = folder / "bin", folder / "project"
    for path in (tools, repo):
        path.mkdir()
    for name in ("claude", "codex"):
        binary = tools / name
        binary.write_text(f"#!{sys.executable}\n{provider}")
        binary.chmod(0o700)
    charger = tools / "pmset"  # overnight runs wait for a charger that this Mac may not have in
    charger.write_text("#!/bin/sh\necho \"Now drawing from 'AC Power'\"\n")
    charger.chmod(0o700)
    (folder / "models_cache.json").write_text(
        json.dumps(
            {
                "models": [
                    {
                        "slug": "fixture",
                        "display_name": "Fixture",
                        "visibility": "list",
                        "supported_reasoning_levels": [{"effort": "low"}],
                    }
                ]
            }
        )
    )
    env = {
        "HOME": str(folder),
        "PATH": f"{tools}:/usr/bin:/bin:/usr/sbin:/sbin",
        "CODEX_HOME": str(folder),
        "CLAUDE_CONFIG_DIR": str(folder),
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@localhost",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@localhost",
        "GIT_CEILING_DIRECTORIES": str(folder),
        "GIT_CONFIG_NOSYSTEM": "1",
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
    }
    assert all(
        shutil.which(name, path=env["PATH"]) == str(tools / name) for name in ("claude", "codex")
    )
    return env


def fixture(folder: Path) -> dict[str, str]:
    env = environment(folder, FAKE)
    repo = folder / "project"
    (repo / "base.py").write_text("def number(): return 41\n")
    (repo / "test.py").write_text("from base import number\nassert number()==42\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "base.py", "test.py")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@localhost", "commit", "-qm", "fixture")
    return env


@contextmanager
def app_server(folder: Path, env: dict[str, str]) -> Iterator[str]:
    runs = folder / "runs"
    with subprocess.Popen(
        [
            sys.executable,
            "-P",
            "-m",
            "agent_arena",
            "app",
            "--serve",
            "--root",
            str(runs),
            "--port",
            "0",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env=env,
        cwd=folder,
    ) as server:
        assert server.stdout and server.stdin
        try:
            if not select.select([server.stdout], [], [], 25)[0]:
                raise TimeoutError("scratch server did not start")
            ready = server.stdout.readline().strip()
            assert ready.startswith("READY http://127.0.0.1:"), ready
            yield ready[6:]
        finally:
            server.stdin.close()
            try:
                server.wait(timeout=8)
            except subprocess.TimeoutExpired:
                server.terminate()
                server.wait(timeout=5)


def exercise(folder: Path, shots: Path | None) -> None:
    env = fixture(folder)
    repo, runs = folder / "project", folder / "runs"
    base = git(repo, "rev-parse", "HEAD")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with app_server(folder, env) as url:
        subprocess.run(
            [
                "node",
                str(HERE / "workflows.mjs"),
                url,
                str(folder),
                str(port),
                str(shots or ""),
            ],
            check=True,
            timeout=150,
        )
    assert git(repo, "status", "--porcelain") == "" and git(repo, "rev-parse", "HEAD") == base
    states = [json.loads(p.read_text()) for p in runs.glob("*/state.json")]
    assert len(states) == 3 and all(s["ended"]["state"] == "passed" for s in states)
    by_kind = {state["spec"]["nodes"][0]["kind"]: state for state in states}
    custom, swarm, engineering = by_kind["agent"], by_kind["swarm"], by_kind["plan"]
    assert custom["spec"]["context"] == "none"
    assert custom["spent"]["calls"] == 2
    assert swarm["spec"]["nodes"][0]["layers"] == [1, 2, 4] and swarm["spent"]["calls"] == 11
    assert engineering["spec"]["overnight"] and engineering["spent"]["calls"] == 3
    assert engineering["spec"]["protect"] == ["test.py"]
    assert engineering["result"]["independent"] == {"b1.review": True}
    assert git(repo, "show", f"{engineering['result']['branch']}:test.py") == git(
        repo, "show", "HEAD:test.py"
    )
    assert "return 42" in git(repo, "show", f"{engineering['result']['branch']}:base.py")
    print("Offline Stage checks passed. All providers in this exercise were stand-ins.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="stage-flows-") as scratch:
        exercise(
            Path(scratch).resolve(), Path(sys.argv[1]).absolute() if len(sys.argv) > 1 else None
        )
