"""A preview from one linked checkout must never pick up another checkout's jobs."""

from __future__ import annotations

import argparse
import json
import os
import select
import shutil
import subprocess
import sys
import threading
import urllib.request
from contextlib import ExitStack
from pathlib import Path

import pytest

from agent_arena import app, jobs, runs, watch
from agent_arena.events import RUN, EventLog

from .conftest import git
from .test_flow import wait_for
from .test_watch import approved


def test_worktrees_keep_their_own_queue_across_restarts(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    main = tmp_path / "main"
    main.mkdir()
    git(main, "init", "-q")
    git(main, "commit", "--allow-empty", "-qm", "initial")
    children = [tmp_path / name for name in ("first checkout", "second checkout")]
    for folder in children:
        git(main, "worktree", "add", "-q", "--detach", str(folder))
    one, two = children
    primary = runs.runtime_defaults(main, main)
    first = runs.runtime_defaults(one, tmp_path)
    second = runs.runtime_defaults(two, tmp_path)
    assert primary == (Path("~/.team/runs"), 8765)
    assert first[1] == second[1] == 0
    assert len({primary[0], first[0], second[0]}) == 3
    assert first == runs.runtime_defaults(tmp_path, one / "nested")
    assert first == runs.runtime_defaults(one, two)
    nested = one / "standalone"
    nested.mkdir()
    git(nested, "init", "-q")
    assert runs.runtime_defaults(nested, nested) == primary
    jobs.hold(first[0].expanduser(), True)
    assert not jobs.snapshot(second[0].expanduser())["held"]
    assert not primary[0].expanduser().exists()
    git(one, "commit", "--allow-empty", "-qm", "new revision")
    reopened, _ = runs.runtime_defaults(one, one)
    assert jobs.snapshot(reopened.expanduser())["held"]


def test_gitfile_paths_do_not_decide_which_queue_is_ordinary(tmp_path: Path) -> None:
    main = tmp_path / "two\nlines"
    main.mkdir()
    git(main, "init", "-q")
    git(main, "commit", "--allow-empty", "-qm", "initial")
    preview = tmp_path / "preview"
    git(main, "worktree", "add", "-q", "--detach", str(preview))
    assert git(preview, "rev-parse", "--is-inside-work-tree") == "true"
    root, port = runs.runtime_defaults(preview, main)
    assert port == 0 and root.is_relative_to("~/.team/worktrees")


def test_standalone_git_directory_under_worktrees_keeps_ordinary_history(tmp_path: Path) -> None:
    project, metadata = tmp_path / "project", tmp_path / "worktrees"
    project.mkdir()
    metadata.mkdir()
    git(project, "init", "-q", "--separate-git-dir", str(metadata / "ordinary"))
    assert runs.runtime_defaults(project, project) == (Path("~/.team/runs"), 8765)


def test_three_previews_share_a_home_but_not_a_queue(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    main = tmp_path / "main"
    main.mkdir()
    git(main, "init", "-q")
    shutil.copytree(
        Path(runs.__file__).parent,
        main / "src/agent_arena",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    git(main, "add", "src")
    git(main, "commit", "-qm", "stage")

    def request(url: str, endpoint: str, data: bytes | None = None) -> dict:
        req = urllib.request.Request(url + endpoint, data, {"X-Team-Watch": "1"})
        with urllib.request.urlopen(req, timeout=5) as response:
            return json.load(response)

    def stop(process: subprocess.Popen) -> None:
        assert process.stdin is not None
        process.stdin.close()
        try:
            assert process.wait(timeout=10) == 0
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()

    def serve(stack: ExitStack, folder: Path, *options: str) -> str:
        process = subprocess.Popen(
            [sys.executable, "-m", "agent_arena", "app", "--serve", *options],
            cwd=folder,
            env=dict(
                os.environ,
                PYTHONPATH=str(folder / "src"),
                PATH="/usr/bin:/bin",
                PYTHONDONTWRITEBYTECODE="1",
            ),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        stack.callback(stop, process)
        assert process.stdout is not None and select.select([process.stdout], [], [], 10)[0]
        ready = process.stdout.readline().strip()
        assert ready.startswith("READY http://127.0.0.1:")
        return ready.removeprefix("READY ")

    folders = [tmp_path / f"preview {number}" for number in range(3)]
    for folder in folders:
        git(main, "worktree", "add", "-q", "--detach", str(folder))
    with ExitStack() as stack:
        urls = [serve(stack, folder) for folder in folders]
        assert len(set(urls)) == 3
        roots = [Path(request(url, "api/runs")["root"]) for url in urls]
        assert len(set(roots)) == 3
        assert all(root.is_relative_to(tmp_path.resolve() / ".team/worktrees") for root in roots)
        request(urls[1], "api/queue", b'{"action":"hold"}')
        assert [request(url, "api/queue")["held"] for url in urls] == [False, True, False]
        for number, url in enumerate(urls):
            body = approved({"mode": "ask", "text": f"task {number}", "agents": "scripted"})
            request(url, "api/queue", json.dumps({"action": "add", "request": body}).encode())

        def drained(url: str) -> bool:
            queue = request(url, "api/queue")
            return not queue["worker"] and queue["items"][0]["state"] == "done"

        wait_for("the two independent queues", lambda: drained(urls[0]) and drained(urls[2]))
        titles = [[r["title"] for r in request(url, "api/runs")["runs"]] for url in urls]
        assert titles == [["task 0"], [], ["task 2"]]
        assert not (tmp_path / ".team/runs").exists()
    with ExitStack() as stack:
        reopened = serve(stack, folders[1])
        assert Path(request(reopened, "api/runs")["root"]) == roots[1]
        queue = request(reopened, "api/queue")
        assert queue["held"] and not queue["worker"] and queue["items"][0]["state"] == "waiting"
        request(reopened, "api/queue", b'{"action":"resume"}')
        wait_for("explicit queue continuation", lambda: drained(reopened))
        assert [r["title"] for r in request(reopened, "api/runs")["runs"]] == ["task 1"]

        ordinary = tmp_path / ".team/runs"
        with EventLog(ordinary / "earlier" / runs.EVENTS_FILE) as log:
            log.emit(RUN, "run_started", mode="ask", question="Earlier question")
            log.emit(RUN, "run_finished", ok=True)
        port = urls[0].rsplit(":", 1)[1].strip("/")
        explicit = serve(stack, folders[0], "--root", str(ordinary), "--port", port)
        assert explicit == urls[0]
        assert [r["title"] for r in request(explicit, "api/runs")["runs"]] == ["Earlier question"]
    for folder in [main, *folders]:
        assert not git(folder, "status", "--porcelain")


@pytest.mark.parametrize("entry", ["watch", "app"])
def test_browser_opens_the_real_ephemeral_port(tmp_path: Path, monkeypatch, entry: str) -> None:
    opened: list[str] = []
    recovered: list[Path] = []
    bound: list[int] = []
    monkeypatch.setattr(watch.detached, "carry_on", recovered.append)
    monkeypatch.setattr(app, "open_window", opened.append)
    monkeypatch.setattr(watch.webbrowser, "open", opened.append)
    monkeypatch.setattr(
        watch.ThreadingHTTPServer, "serve_forever", lambda s: bound.append(s.server_address[1])
    )
    args = argparse.Namespace(
        root=str(tmp_path), port=0, run=None, no_open=False, install=False, serve=False
    )
    assert (app if entry == "app" else watch).run(args) == 0
    assert recovered == [tmp_path.resolve()]
    assert len(bound) == 1 and bound[0] > 0
    assert opened == [f"http://127.0.0.1:{bound[0]}/"]


def test_app_does_not_attach_to_another_queue(tmp_path: Path) -> None:
    active = tmp_path / "active"
    active.mkdir()
    with watch.make_server(active, 0) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            assert app.is_ours(port, active)
            assert not app.is_ours(port, tmp_path / "different")
        finally:
            server.shutdown()
            thread.join(timeout=5)
