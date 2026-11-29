from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from agent_arena import cli
from agent_arena.agents import STOPPED, AgentSpec, run_agents
from agent_arena.errors import ArenaError
from agent_arena.events import EventLog, read_events
from agent_arena.process import ProcessRunner
from agent_arena.runs import EVENTS_FILE, request_stop, stoppable
from agent_arena.watch import make_server, read_chunk, resolve_run


@pytest.fixture
def root(tmp_path: Path) -> Path:
    run = tmp_path / "20261129T150000Z-ask-aaaaaa"
    with EventLog(run / EVENTS_FILE) as log:
        log.emit("run", "run_started", mode="ask")
        log.emit("a1", "agent_started", provider="scripted", model="", parent=None, task="q")
        log.emit("a1", "text", text="héllo </script>")
    (tmp_path / "not-a-run").mkdir()
    return tmp_path


@pytest.fixture
def server(root: Path) -> Iterator[str]:
    httpd = make_server(root, port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def call(url: str, *, method: str = "GET", headers: dict[str, str] | None = None) -> Any:
    request = urllib.request.Request(url, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            body = response.read()
            kind = response.headers["Content-Type"]
            return response.status, json.loads(body) if "json" in kind else body.decode()
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def test_page_and_run_list(server: str, root: Path) -> None:
    status, page = call(server + "/")
    assert status == 200 and "<title>team</title>" in page
    status, runs = call(server + "/api/runs")
    assert status == 200 and runs["root"] == str(root)
    assert [run["name"] for run in runs["runs"]] == ["20261129T150000Z-ask-aaaaaa"]


def test_events_are_read_incrementally_by_offset(server: str, root: Path) -> None:
    name = "20261129T150000Z-ask-aaaaaa"
    status, first = call(f"{server}/api/events?run={name}&offset=0")
    assert status == 200 and [e["kind"] for e in first["events"]] == [
        "run_started",
        "agent_started",
        "text",
    ]
    assert first["events"][2]["text"] == "héllo </script>" and first["more"] is False
    _, again = call(f"{server}/api/events?run={name}&offset={first['offset']}")
    assert again["events"] == [] and again["offset"] == first["offset"]
    with (root / name / EVENTS_FILE).open("a") as handle:
        handle.write('{"seq": 4, "agent": "a1", "kind": "text", "text": "more"}\n')
        handle.write('{"seq": 5, "agent": "a1", "kind": "te')  # half-written
    _, later = call(f"{server}/api/events?run={name}&offset={first['offset']}")
    assert [e["seq"] for e in later["events"]] == [4]


def test_only_runs_under_the_root_are_reachable(server: str, root: Path) -> None:
    for name in ("..", "../etc", "not-a-run", "", "a/b", "%2e%2e"):
        status, body = call(f"{server}/api/events?run={name}")
        assert status == 400 and "error" in body
    with pytest.raises(ArenaError):
        resolve_run(root, "..")


def test_stop_needs_the_page_header_and_a_local_host(server: str, root: Path) -> None:
    name = "20261129T150000Z-ask-aaaaaa"
    stop = root / name / "STOP"
    assert call(f"{server}/api/stop?run={name}", method="POST")[0] == 403  # cross-site form
    assert call(f"{server}/api/stop?run={name}", headers={"X-Team-Watch": "1"})[0] == 404  # GET
    assert not stop.exists()
    rebound = {"X-Team-Watch": "1", "Host": "evil.example"}
    assert call(f"{server}/api/stop?run={name}", method="POST", headers=rebound)[0] == 403
    assert call(server + "/api/runs", headers={"Host": "evil.example"})[0] == 403
    assert not stop.exists()
    status, body = call(
        f"{server}/api/stop?run={name}", method="POST", headers={"X-Team-Watch": "1"}
    )
    assert status == 200 and body == {"stop_requested": True} and stop.exists()
    assert read_chunk(root / name, 0)["stop_requested"] is True


def test_stop_file_cancels_running_and_waiting_agents(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    specs = [
        AgentSpec(f"w{i}", "scripted", "", "q", script=("a", "b", "c"), script_delay_seconds=5)
        for i in range(4)
    ]
    runner = ProcessRunner()
    started = time.monotonic()
    with EventLog(run_dir / EVENTS_FILE) as log, stoppable(run_dir, runner) as cancel:
        threading.Timer(0.3, request_stop, [run_dir]).start()
        results = run_agents(specs, log, parallel=2, runner=runner, cancel=cancel)
    assert time.monotonic() - started < 4  # did not wait out the 15s of scripted delays
    assert [r.error for r in results] == [STOPPED] * 4 and not any(r.ok for r in results)
    finished = [e for e in read_events(run_dir / EVENTS_FILE) if e["kind"] == "agent_finished"]
    assert len(finished) == 4  # every agent is accounted for in the log, including the unstarted


def test_watch_rejects_a_directory_that_is_not_a_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["watch", str(tmp_path), "--no-open"]) == 2
    assert "not a run directory" in capsys.readouterr().err


def post(url: str, body: Any, headers: dict[str, str] | None = None) -> Any:
    request = urllib.request.Request(
        url, data=json.dumps(body).encode(), method="POST", headers=headers or {}
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


PAGE = {"X-Team-Watch": "1"}


def test_plan_reports_agents_and_calls_for_a_shape(server: str) -> None:
    status, body = call(f"{server}/api/plan?layers=1,3&models=scripted+scripted&code=0")
    assert status == 200
    assert body["agents"] == 4
    assert [row["id"] for row in body["tree"]][0] == "lead"
    with_code = call(f"{server}/api/plan?layers=1,3&models=scripted+scripted&code=1")[1]
    assert with_code["calls"] > body["calls"]
    status, body = call(f"{server}/api/plan?layers=1,x")
    assert status == 400 and body["error"]


def test_start_runs_a_swarm_that_then_appears_in_the_run_list(server: str, root: Path) -> None:
    before = {run["name"] for run in call(f"{server}/api/runs")[1]["runs"]}
    request = {"mode": "swarm", "text": "What is 2 + 2?", "layers": "1", "models": ["scripted"]}
    status, body = post(f"{server}/api/start", request, PAGE)
    assert (status, body["started"]) == (200, True)
    deadline = time.monotonic() + 20
    new: set[str] = set()
    while time.monotonic() < deadline and not new:
        new = {run["name"] for run in call(f"{server}/api/runs")[1]["runs"]} - before
        time.sleep(0.1)
    assert new, (root / "_inbox" / body["log"]).read_text()
    assert "What is 2 + 2?" in next((root / "_inbox").glob("*.md")).read_text()


def test_start_needs_the_page_header_and_says_what_is_wrong(server: str, root: Path) -> None:
    good = {"mode": "swarm", "text": "q", "layers": "1", "models": ["scripted"]}
    assert post(f"{server}/api/start", good)[0] == 403
    assert post(f"{server}/api/start", good, {**PAGE, "Host": "evil.example"})[0] == 403
    for change, words in [
        ({"text": " "}, "say what"),
        ({"mode": "shell"}, "mode must be"),
        ({"layers": "1,3,9", "models": ["scripted"] * 3, "max_calls": 5}, "call limit"),
        ({"mode": "build", "repo": str(root / "missing"), "checks": "t=true"}, "not found"),
        ({"mode": "build", "repo": str(root), "checks": ""}, "at least one check"),
        ({"mode": "ask", "agents": "claude"}, "provider:model"),
    ]:
        status, body = post(f"{server}/api/start", {**good, **change}, PAGE)
        assert status == 400 and words in body["error"], (change, body)
    assert not list((root / "_inbox").glob("*.md")) if (root / "_inbox").exists() else True
