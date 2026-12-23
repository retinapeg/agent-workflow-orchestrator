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

from agent_arena import cli, delivery, flow, intent, jobs, watch
from agent_arena.agents import STOPPED, AgentSpec, run_agents
from agent_arena.build import destination
from agent_arena.errors import ArenaError
from agent_arena.events import EventLog, read_events
from agent_arena.history import History
from agent_arena.process import ProcessRunner
from agent_arena.runs import EVENTS_FILE, request_stop, stoppable
from agent_arena.watch import make_server, read_chunk, resolve_run

from .conftest import git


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
    assert status == 200 and "<title>Agent Workflow Orchestrator</title>" in page
    status, runs = call(server + "/api/runs")
    assert status == 200 and runs["root"] == str(root)
    assert (runs["app"], runs["api"]) == (watch.APP_ID, watch.API_VERSION)
    [run] = runs["runs"]  # each run arrives already summarised
    assert (run["name"], run["mode"], run["title"]) == ("20261129T150000Z-ask-aaaaaa", "ask", "q")
    assert run["state"] == "interrupted" and run["models"] == ["scripted"]  # its writer is gone


def test_events_are_read_incrementally_by_offset(server: str, root: Path) -> None:
    name = "20261129T150000Z-ask-aaaaaa"
    status, first = call(f"{server}/api/events?run={name}&offset=0")
    assert status == 200 and [e["kind"] for e in first["events"]] == [
        "run_started",
        "agent_started",
        "text",
    ]
    assert first["events"][2]["text"] == "héllo </script>" and first["more"] is False
    assert first["has_answer"] is False
    (root / name / "answer.md").write_text("Ready")
    _, again = call(f"{server}/api/events?run={name}&offset={first['offset']}")
    assert again["events"] == [] and again["offset"] == first["offset"]
    assert again["has_answer"] is True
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


def approved(request: dict[str, Any]) -> dict[str, Any]:
    return {**request, "revision": intent.proposal_revision(request)}


@pytest.mark.parametrize("endpoint", ["start", "queue"])
def test_http_requires_the_approved_revision_before_launch_or_queue(
    endpoint: str, server: str, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workers: list[Path] = []
    monkeypatch.setattr(jobs, "ensure_worker", workers.append)
    for request in (
        {"mode": "flow", "text": "q", "spec": answer_flow("ok")},
        {"mode": "ask", "text": "q", "agents": "scripted"},
    ):
        for unapproved in (
            request,
            {**request, "revision": ""},
            {**approved(request), "text": "changed"},
        ):
            body = {"action": "add", "request": unapproved} if endpoint == "queue" else unapproved
            status, reply = post(f"{server}/api/{endpoint}", body, PAGE)
            assert status == 400 and "Stale start request" in reply["error"]
    assert not workers and not (root / "_inbox").exists()
    assert call(f"{server}/api/queue")[1]["items"] == []


def test_evaluation_api_never_starts_live_or_accepts_arbitrary_inputs(
    server: str, offline_cli: None
) -> None:
    url = server + "/api/evals"
    code, dashboard = call(url)
    assert code == 200 and dashboard["history"] == [] and dashboard["mode"] == "offline"
    assert not dashboard["gemini"]["available"]
    assert call(url + "?mode=live")[1]["history"] == []
    assert call(url + "?mode=all")[0] == 400
    assert call(url + "?id=../queue")[0] == 400
    body = {"action": "offline", "options": dashboard["defaults"]}
    assert post(url, body)[0] == 403
    for invalid in (
        {"action": "live", "options": dashboard["defaults"]},
        {**body, "mode": "live"},
        {**body, "options": {**dashboard["defaults"], "repo": "/tmp"}},
        {"action": "stop", "mode": "offline", "id": ".."},
    ):
        assert post(url, invalid, PAGE)[0] == 400
    assert call(url)[1]["history"] == []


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
    status, body = post(f"{server}/api/start", approved(request), PAGE)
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


def wait_for(what: str, test: Any, seconds: float = 30) -> Any:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        found = test()
        if found:
            return found
        time.sleep(0.1)
    raise AssertionError(f"timed out waiting for {what}")


def test_a_started_run_is_found_by_its_pid_and_its_answer_can_be_read(server: str) -> None:
    request = {"mode": "swarm", "text": "What is 2 + 2?", "layers": "1", "models": ["scripted"]}
    status, started = post(f"{server}/api/start", approved(request), PAGE)
    assert status == 200 and isinstance(started["pid"], int)

    def finished() -> Any:
        runs = call(f"{server}/api/runs")[1]["runs"]
        return next((r for r in runs if r["pid"] == started["pid"] and r["state"] == "done"), None)

    run = wait_for("the run to finish", finished)
    assert (run["mode"], run["title"], run["agents"]) == ("swarm", "What is 2 + 2?", 1)
    status, answer = call(f"{server}/api/file?run={run['name']}&name=answer.md")
    assert status == 200 and "scripted answer" in answer["text"] and not answer["truncated"]
    for name in ("events.jsonl", "../secret", ""):
        status, body = call(f"{server}/api/file?run={run['name']}&name={name}")
        assert status == 400 and "readable files" in body["error"]
    assert call(f"{server}/api/diff?run={run['name']}")[0] == 400  # not a build


def test_diff_shows_what_a_build_changed_and_trusts_nothing_odd(
    server: str, root: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    repo = tmp_path_factory.mktemp("project")
    (repo / "a.txt").write_text("one\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "start")
    base = git(repo, "rev-parse", "HEAD")
    name = "20261201T100000Z-build-aaaaaa"
    git(repo, "checkout", "-q", "-b", f"team/{name}")
    (repo / "a.txt").write_text("one\ntwo\n")
    git(repo, "commit", "-q", "-am", "round 1")
    git(repo, "checkout", "-q", "main")

    def log_build(run: str, **fields: Any) -> None:
        with EventLog(root / run / EVENTS_FILE) as log:
            log.emit("run", "run_started", mode="build", repo=str(repo), **fields)

    log_build(name, branch=f"team/{name}", base=base)
    log_build("20261201T110000Z-build-bbbbbb", branch="--output=/tmp/x", base=base)
    log_build("20261201T120000Z-build-cccccc", branch="team/deleted-since", base=base)

    status, body = call(f"{server}/api/diff?run={name}")
    assert status == 200 and "1 file changed" in body["stat"] and "+two" in body["diff"]
    assert not body["accept"] and base in body["look"]  # no completed verification evidence
    status, body = call(f"{server}/api/diff?run=20261201T110000Z-build-bbbbbb")
    assert status == 400 and "only a build" in body["error"]  # not a branch name we made
    status, body = call(f"{server}/api/diff?run=20261201T120000Z-build-cccccc")
    assert status == 400 and "no longer there" in body["error"]


def test_queue_can_be_filled_held_and_run_from_the_page(server: str) -> None:
    ask = {"mode": "ask", "agents": "scripted"}
    assert post(f"{server}/api/queue", {"action": "hold"}, PAGE)[1]["held"] is True
    for text in ("first", "second"):
        status, queue = post(
            f"{server}/api/queue",
            {"action": "add", "request": approved({**ask, "text": text})},
            PAGE,
        )
        assert status == 200
    assert [item["state"] for item in queue["items"]] == ["waiting", "waiting"]
    status, body = post(
        f"{server}/api/queue", {"action": "add", "request": {**ask, "agents": "claude"}}, PAGE
    )
    assert status == 400 and "say what" in body["error"]
    second = queue["items"][1]["id"]
    queue = post(f"{server}/api/queue", {"action": "move", "id": second, "steps": -1}, PAGE)[1]
    assert [item["title"] for item in queue["items"]] == ["second", "first"]
    assert post(f"{server}/api/queue", {"action": "dance"}, PAGE)[0] == 400

    assert post(f"{server}/api/queue", {"action": "resume"}, PAGE)[1]["held"] is False

    def drained() -> Any:
        state = call(f"{server}/api/queue")[1]
        done = all(item["state"] == "done" for item in state["items"]) and not state["worker"]
        return state if done else None

    queue = wait_for("the queue to empty", drained)
    assert all(item["run"] for item in queue["items"])
    assert post(f"{server}/api/queue", {"action": "clear"}, PAGE)[1]["items"] == []


def test_projects_can_be_added_listed_and_taken_off(
    server: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    repo = tmp_path_factory.mktemp("shop")
    (repo / "README.md").write_text("# shop\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "start")
    status, body = post(f"{server}/api/projects", {"action": "add", "path": str(repo)}, PAGE)
    assert status == 200
    [project] = body["projects"]
    assert (project["saved"], project["git"], project["branch"]) == (True, True, "main")
    assert call(f"{server}/api/projects")[1]["projects"] == body["projects"]
    desktop = tmp_path_factory.mktemp("Desktop folder")
    status, body = post(f"{server}/api/projects", {"action": "add", "path": str(desktop)}, PAGE)
    assert status == 200 and body["path"] == str(desktop.resolve())
    plain = next(p for p in body["projects"] if p["path"] == body["path"])
    assert plain["exists"] and not plain["git"]
    status, body = post(f"{server}/api/projects", {"action": "remove", "path": plain["path"]}, PAGE)
    assert status == 200 and body["projects"] == [project] and not list(desktop.iterdir())
    status, body = post(
        f"{server}/api/projects", {"action": "remove", "path": project["path"]}, PAGE
    )
    assert status == 200 and body["projects"] == [] and repo.is_dir()


@pytest.mark.usefixtures("offline_cli")
def test_models_lists_providers_and_names_to_offer(server: str) -> None:
    status, body = call(f"{server}/api/models")
    assert status == 200
    assert [provider["id"] for provider in body["providers"]] == [
        "claude",
        "codex",
        "anthropic",
        "openai",
    ]
    assert all(isinstance(provider["ready"], bool) for provider in body["providers"])
    # What does not work yet is said on the page, each with its reason.
    planned = {item["name"]: item["why"] for item in body["not_yet"]}
    assert {"Cloud runs with Codex", "Cloud runs with Claude", "Gemini"} <= set(planned)
    assert all(len(why) > 20 for why in planned.values())
    assert "claude:sonnet" in body["models"] and "scripted" not in body["models"]


def test_only_the_page_can_change_things_and_only_listed_folders_open(
    server: str, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[Path] = []
    monkeypatch.setattr(watch, "reveal", opened.append)
    for path in ("/api/queue", "/api/projects", "/api/open"):
        assert post(server + path, {"action": "hold"})[0] == 403  # no page header
        assert post(server + path, {}, {**PAGE, "Host": "evil.example"})[0] == 403
    assert call(f"{server}/api/queue")[1]["held"] is False
    name = "20261129T150000Z-ask-aaaaaa"
    assert post(f"{server}/api/open", {"run": name}, PAGE) == (200, {"opened": True})
    assert opened == [root / name]
    for target in ({"project": "/etc"}, {"run": "../.."}, {"project": str(root)}):
        status, body = post(f"{server}/api/open", target, PAGE)
        assert status == 400 and body["error"]
    assert opened == [root / name]


def test_a_run_that_dies_before_it_starts_is_reported_with_its_reason(
    server: str, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def crash(root: Path, body: dict[str, Any], **_: Any) -> dict[str, Any]:
        inbox = root / "_inbox"
        inbox.mkdir(exist_ok=True)
        (inbox / "crash.log").write_text("Traceback (most recent call last):\nBoom: it broke\n")
        return {"started": True, "mode": "ask", "log": "crash.log", "pid": 999_999, "exit": 1}

    monkeypatch.setattr(watch.launch, "start", crash)
    status, body = post(
        f"{server}/api/start", approved({"mode": "ask", "text": "q", "agents": "scripted"}), PAGE
    )
    assert status == 400 and "Boom: it broke" in body["error"]


@pytest.mark.usefixtures("offline_cli")
def test_an_objective_becomes_a_proposal_that_can_be_started_as_it_is(server: str) -> None:
    status, plan = post(
        f"{server}/api/propose", {"text": "What is 2 + 2?", "models": ["scripted"]}, PAGE
    )
    assert status == 200 and plan["ready"] and plan["kind"] == "ask"
    assert [stage["title"] for stage in plan["stages"]] == ["Answer"] and plan["calls"] == 1
    assert plan["request"]["revision"] == plan["revision"]
    status, started = post(f"{server}/api/start", plan["request"], PAGE)  # accepted unchanged
    assert status == 200

    def finished() -> Any:
        runs = call(f"{server}/api/runs")[1]["runs"]
        return next((r for r in runs if r["pid"] == started["pid"] and r["state"] == "done"), None)

    assert wait_for("the run to finish", finished)["title"] == "What is 2 + 2?"
    assert post(f"{server}/api/propose", {"text": "x"})[0] == 403  # only the page may ask
    status, body = post(f"{server}/api/propose", {"text": "x", "team": "crowd"}, PAGE)
    assert status == 400 and "team must be" in body["error"]


def test_diff_can_show_one_attempt_of_its_own_run_and_says_when_a_result_is_kept(
    server: str, root: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    repo = tmp_path_factory.mktemp("attempts")
    (repo / "a.txt").write_text("one\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "start")
    base = git(repo, "rev-parse", "HEAD")
    name, other = "20261201T100000Z-build-aaaaaa", "20261201T110000Z-build-bbbbbb"
    for branch, line in ((f"{name}-b1", "first"), (f"{name}-b2", "second"), (other, "theirs")):
        git(repo, "checkout", "-q", "-b", f"team/{branch}", base)
        (repo / "a.txt").write_text(f"one\n{line}\n")
        git(repo, "commit", "-q", "-am", "round 1")
    git(repo, "checkout", "-q", "main")
    _record_build(root, name, repo, base, label="b1")

    git(repo, "branch", f"team/{name}-b3", base)
    status, empty = call(f"{server}/api/diff?run={name}&branch=team/{name}-b3")
    assert status == 200 and not empty["stat"] and not empty["kept"] and not empty["accept"]
    status, body = call(f"{server}/api/diff?run={name}")
    assert status == 200 and "+first" in body["diff"] and body["kept"] is False
    revision = body["revision"]
    assert body["accept"].endswith(f"--revision {revision}") and "team accept" in body["accept"]
    status, body = call(f"{server}/api/diff?run={name}&branch=team/{name}-b2")
    assert status == 200 and "+second" in body["diff"] and body["branch"].endswith("-b2")
    # Another run's branch, or anything that is not a branch of this run, is refused.
    for odd in (f"team/{other}", "main", f"team/{name}x", "--output=/tmp/x"):
        status, body = call(f"{server}/api/diff?run={name}&branch={odd}")
        assert status == 400 and "does not belong to this run" in body["error"]
    assert post(f"{server}/api/accept?run={name}", {"revision": revision}, PAGE)[0] == 400
    pin = {"revision": revision, "paths": ["a.txt"]}
    assert post(f"{server}/api/accept?run={name}", pin, PAGE)[0] == 200
    assert call(f"{server}/api/diff?run={name}")[1]["kept"] is True
    assert call(f"{server}/api/diff?run={name}&branch=team/{name}-b2")[1]["kept"] is False


def test_a_working_build_can_be_told_things_and_only_things_it_can_act_on(
    server: str, root: Path
) -> None:
    name = "20261201T100000Z-build-aaaaaa"
    tell = f"{server}/api/tell"
    with EventLog(root / name / EVENTS_FILE) as log:  # held open: the run is alive
        log.emit("run", "run_started", mode="build", builders=2)
        assert post(tell, {"run": name, "value": "hello"})[0] == 403  # only the page may
        status, body = post(tell, {"run": name, "to": "b1", "value": "Use http.client."}, PAGE)
        assert status == 200 and body["entry"]["kind"] == "note" and body["entry"]["to"] == "b1"
        said = [
            {"kind": "effort", "to": "b2", "value": "high"},
            {"kind": "model", "to": "b1", "value": "claude:opus"},
            {"kind": "reviewer", "to": "all", "value": "codex:gpt-6.2-astra"},
            {"kind": "stop", "to": "b2"},
        ]
        for item in said:
            assert post(tell, {"run": name, **item}, PAGE)[0] == 200, item
        refused = [
            ({"value": ""}, "nothing to say"),
            ({"value": "x" * 5000}, "under 4000"),
            ({"to": "plan", "value": "x"}, "who it is for"),
            ({"to": "../b1", "value": "x"}, "who it is for"),
            ({"kind": "shout", "value": "x"}, "kind must be"),
            ({"kind": "effort", "to": "b1", "value": "enormous"}, "effort is one of"),
            ({"kind": "model", "to": "b1", "value": "nobody:x"}, "provider must be"),
            ({"kind": "model", "to": "all", "value": "claude:opus"}, "name the builder"),
            ({"kind": "stop", "to": "all"}, "stop the run"),
        ]
        for item, why in refused:
            status, body = post(tell, {"run": name, **item}, PAGE)
            assert status == 400 and why in body["error"], (item, body)
        status, body = call(f"{server}/api/inbox?run={name}")
        kinds = [(entry["kind"], entry["to"], entry["value"]) for entry in body["entries"]]
        assert status == 200 and kinds[0] == ("note", "b1", "Use http.client.")
        assert [kind for kind, _, _ in kinds] == ["note", "effort", "model", "reviewer", "stop"]
    # Once the run has gone there is nobody to tell, and an answer has no next round at all.
    status, body = post(tell, {"run": name, "value": "x"}, PAGE)
    assert status == 400 and "has finished" in body["error"]
    answering = "20261201T110000Z-ask-bbbbbb"
    with EventLog(root / answering / EVENTS_FILE) as log:
        log.emit("run", "run_started", mode="ask")
        status, body = post(tell, {"run": answering, "value": "x"}, PAGE)
        assert status == 400 and "only a build" in body["error"]
    assert call(f"{server}/api/inbox?run={answering}")[1] == {"entries": []}


def test_a_working_workflow_takes_a_note_a_stop_for_one_take_or_an_edit_to_a_step(
    server: str, root: Path
) -> None:
    name = "20261201T120000Z-flow-cccccc"
    tell = f"{server}/api/tell"
    with EventLog(root / name / EVENTS_FILE) as log:  # held open: the run is alive
        log.emit("run", "run_started", mode="flow", task="x", lanes=["b1", "b2"])
        said = [
            {"value": "Use lower case."},
            {"kind": "note", "to": "b2", "value": "Only you."},
            {"kind": "stop", "to": "b1"},
            {"kind": "edit", "to": "build", "value": '{"effort": "high"}'},
            {"kind": "edit", "to": "tests>build", "value": '{"max": 1}'},
        ]
        for item in said:
            assert post(tell, {"run": name, **item}, PAGE)[0] == 200, item
        refused = [
            ({"value": ""}, "nothing to say"),
            ({"to": "../b1", "value": "x"}, "who it is for"),
            ({"kind": "stop", "to": "all"}, "stop the run"),
            ({"kind": "edit", "to": "build", "value": "effort high"}, "an edit is a JSON object"),
            ({"kind": "edit", "to": "all", "value": '{"effort": "high"}'}, "names a step"),
            ({"kind": "effort", "to": "b1", "value": "high"}, "a workflow takes a note"),
        ]
        for item, why in refused:
            status, body = post(tell, {"run": name, **item}, PAGE)
            assert status == 400 and why in body["error"], (item, body)
        entries = call(f"{server}/api/inbox?run={name}")[1]["entries"]
        assert [(e["kind"], e["to"]) for e in entries] == [
            ("note", "all"),
            ("note", "b2"),
            ("stop", "b1"),
            ("edit", "build"),
            ("edit", "tests>build"),
        ]


def test_a_run_can_be_named_grouped_pinned_and_put_away_without_touching_it(
    server: str, root: Path
) -> None:
    name = "20261129T150000Z-ask-aaaaaa"
    log = (root / name / EVENTS_FILE).read_bytes()
    mark = f"{server}/api/session"

    def listed() -> dict[str, Any]:
        (run,) = call(f"{server}/api/runs")[1]["runs"]
        return {key: run[key] for key in ("label", "group", "pinned", "archived")}

    assert listed() == {"label": "", "group": "", "pinned": False, "archived": False}
    assert post(mark, {"run": name, "pinned": True})[0] == 403  # only the page may
    status, body = post(mark, {"run": name, "label": "  Sky   colour ", "pinned": True}, PAGE)
    assert status == 200 and body["session"]["label"] == "Sky colour"
    assert post(mark, {"run": name, "group": "Physics"}, PAGE)[0] == 200
    assert listed() == {
        "label": "Sky colour",
        "group": "Physics",
        "pinned": True,
        "archived": False,
    }
    # Putting a run away takes it off the working strip as well; nothing is deleted.
    assert post(mark, {"run": name, "archived": True}, PAGE)[1]["session"]["pinned"] is False
    assert listed()["archived"] is True and (root / name / EVENTS_FILE).read_bytes() == log
    for odd, why in (
        ({"run": name, "label": "x" * 200}, "under 140"),
        ({"run": name, "pinned": "yes"}, "true or false"),
        ({"run": name, "group": 7}, "must be text"),
        ({"run": "../" + name, "pinned": True}, "bad run name"),
        ({"run": "no-such-run", "pinned": True}, "no such run"),
    ):
        status, body = post(mark, odd, PAGE)
        assert status == 400 and why in body["error"], odd
    # Clearing everything leaves no trace of the run in the file, and a damaged file is survivable.
    post(mark, {"run": name, "label": "", "group": "", "archived": False}, PAGE)
    assert json.loads((root / "_sessions.json").read_text()) == {"sessions": {}}
    (root / "_sessions.json").write_text("not json")
    assert listed() == {"label": "", "group": "", "pinned": False, "archived": False}


def test_the_stage_is_served_as_its_own_files_and_nothing_else(server: str) -> None:
    def fetch(path: str) -> tuple[int, str, str, str]:
        try:
            with urllib.request.urlopen(server + path, timeout=5) as response:
                headers = response.headers
                policy = headers["Content-Security-Policy"]
                return response.status, headers["Content-Type"], policy, response.read().decode()
        except urllib.error.HTTPError as error:
            return error.code, error.headers["Content-Type"], "", error.read().decode()

    status, kind, policy, page = fetch("/")
    assert status == 200 and kind.startswith("text/html") and "/stage/app.mjs" in page
    assert fetch("/stage")[3] == page  # the same screen under its own name
    # Scripts come only from this server: nothing inline, nothing from anywhere else.
    assert "script-src 'self'" in policy and "script-src 'unsafe-inline'" not in policy
    assert "default-src 'none'" in policy and "connect-src 'self'" in policy
    assert fetch("/stage/")[0] == 200
    for name, expected in watch.STAGE_FILES.items():
        status, kind, _, body = fetch(f"/stage/{name}")
        assert status == 200 and kind == expected and body.strip(), name
    for odd in ("/stage/watch.py", "/stage/../watch.py", "/stage/%2e%2e/cli.py", "/stage/nope.mjs"):
        assert fetch(odd)[0] == 404, odd
    status, kind, compat_policy, compat_page = fetch("/classic")
    assert status == 200 and kind.startswith("text/html") and compat_page == page
    assert (
        "script-src 'self'" in compat_policy
        and "'unsafe-inline'" not in compat_policy.split(";")[1]
    )
    assert (
        "<script>" not in compat_page
        and 'from "./panels.mjs"' in fetch("/stage/app.mjs")[3]
        and fetch("/stage/panels.mjs")[0] == 200
    )


def _record_build(
    root: Path, name: str, repo: Path, base: str, *, label: str = "", passed: bool = True
) -> None:
    branch = f"team/{name}" + (f"-{label}" if label else "")
    revision = git(repo, "rev-parse", branch)
    check = f"{label}.tests" if label else "tests"
    with EventLog(root / name / EVENTS_FILE) as log:
        log.emit(
            "run",
            "run_started",
            mode="build",
            repo=str(repo),
            base=base,
            branch=branch,
            destination=destination(repo),
            builders=2 if label else 1,
            checks=["tests"],
            commands={"tests": "test -s a.txt"},
            reviewers=["claude:fixture"],
        )
        prefix = label + "." if label else ""
        log.emit(
            prefix + "round-1", "agent_started", access="write", provider="codex", model="fixture"
        )
        log.emit(prefix + "round-1", "agent_finished", ok=True, error=None, text="edited")
        log.emit(
            "run",
            "check",
            name=check,
            command="test -s a.txt",
            round=1,
            status="PASS" if passed else "FAIL",
            revision=revision,
        )
        reviewer = prefix + "review-1"
        review = log.tagged(visit=1, revision=revision)
        review.emit(reviewer, "agent_started", access="read", provider="claude", model="fixture")
        review.emit(
            reviewer,
            "agent_finished",
            ok=True,
            error=None,
            text='{"approved":true,"scope_ok":true,"findings":[]}',
        )
        review.emit(reviewer, "review", model="claude:fixture", approved=True, findings=[])
        log.emit(
            "run",
            "run_finished",
            ok=passed,
            stopped=False,
            branch=branch,
            revision=revision,
            rounds=1,
            state="passed" if passed else "failing",
        )


@pytest.fixture
def candidate(root: Path) -> delivery.Delivery:
    repo = root / "working"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "file").write_text("untouched")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "base")
    base = git(repo, "rev-parse", "HEAD")
    name = "20261201T100000Z-build-aaaaaa"
    git(repo, "checkout", "-q", "-b", f"team/{name}")
    (repo / "file").write_text("change")
    (repo / "new").write_text("new")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "candidate")
    git(repo, "checkout", "-q", "main")
    _record_build(root, name, repo, base)
    return delivery.recorded(root / name)


@pytest.mark.parametrize(
    "drift",
    [
        "branch",
        "detached",
        "candidate",
        "deleted",
        "dirty",
        "staged",
        "untracked",
        "ignored",
        "checkout",
    ],
)
def test_accept_refuses_drift_without_touching_local_work(
    root: Path, candidate: delivery.Delivery, drift: str
) -> None:
    repo, branch = candidate.repo, candidate.branch
    if drift == "branch":
        git(repo, "checkout", "-q", "-b", "other")
    elif drift == "detached":
        git(repo, "checkout", "-q", "--detach")
    elif drift == "candidate":
        git(repo, "update-ref", f"refs/heads/{branch}", candidate.base)
    elif drift == "deleted":
        git(repo, "branch", "-m", branch, "renamed")
    elif drift == "checkout":
        repo.rename(root / "original")
        git(root, "clone", "-q", str(root / "original"), str(repo))
        git(repo, "branch", branch, candidate.revision)
    elif drift == "ignored":
        (repo / ".git/info/exclude").write_text("/new\n")
        (repo / "new").write_text("private")
    else:
        (repo / ("private" if drift == "untracked" else "file")).write_text("private")
        if drift == "staged":
            git(repo, "add", "file")
    status = git(repo, "status", "--porcelain")
    before = {f.name: f.read_bytes() for f in repo.iterdir() if f.is_file()}
    with pytest.raises(ArenaError):
        delivery.accept(root / branch.split("/")[1], candidate.revision, candidate.paths)
    assert git(repo, "rev-parse", "HEAD") == candidate.base
    assert git(repo, "status", "--porcelain") == status
    assert {f.name: f.read_bytes() for f in repo.iterdir() if f.is_file()} == before


def test_drift_after_first_check_is_refused_under_locks(
    root: Path, candidate: delivery.Delivery, monkeypatch: pytest.MonkeyPatch
) -> None:
    validate = delivery.Delivery.check
    calls = 0

    def switch(result: delivery.Delivery) -> None:
        nonlocal calls
        calls += 1
        validate(result)
        if calls == 1:
            git(result.repo, "checkout", "-q", "-b", "changed")

    monkeypatch.setattr(delivery.Delivery, "check", switch)
    with pytest.raises(ArenaError, match="branch"):
        delivery.accept(root / candidate.branch.split("/")[1], candidate.revision, candidate.paths)
    assert calls == 2
    assert git(candidate.repo, "rev-parse", "HEAD") == candidate.base
    assert git(candidate.repo, "status", "--porcelain") == ""
    assert not list((candidate.repo / ".git").rglob("*.lock"))


def test_accept_reloads_proof_and_diff_stays_on_the_commit_it_displays(
    server: str, root: Path, candidate: delivery.Delivery
) -> None:
    repo, branch = candidate.repo, candidate.branch
    name = branch.split("/")[1]
    diff = f"{server}/api/diff?run={name}"
    with EventLog(root / name / EVENTS_FILE):
        finishing = call(diff)[1]
        assert finishing["finalizing"] and not finishing["accept"]
    ready = call(diff)[1]
    assert ready["accept"] and not ready["finalizing"] and ready["paths"] == candidate.paths
    git(repo, "update-ref", f"refs/heads/{branch}", candidate.base)
    status, shown = call(diff)
    assert status == 200 and "+change" in shown["diff"] and not shown["accept"]
    git(repo, "update-ref", f"refs/heads/{branch}", candidate.revision)
    log = root / name / EVENTS_FILE
    rows = list(read_events(log))
    for key in ("check", "destination", "reviewers", "revision", "duplicate"):
        edited = [row.copy() for row in rows]
        start, check, end = edited[0], next(e for e in edited if e["kind"] == "check"), edited[-1]
        if key == "check":
            check["status"] = "FAIL"
        elif key == "revision":
            end.pop("revision")
        elif key == "duplicate":
            start["checks"] = ["tests", "tests"]
        else:
            start.pop(key)
        log.write_text("".join(json.dumps(row) + "\n" for row in edited))
        assert (
            post(
                f"{server}/api/accept?run={name}",
                {"revision": candidate.revision, "paths": candidate.paths},
                PAGE,
            )[0]
            == 400
        )
        assert git(repo, "rev-parse", "HEAD") == candidate.base


def test_accept_moves_a_project_forward_only_when_that_is_all_it_takes(
    server: str, root: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    repo = tmp_path_factory.mktemp("accepting")
    (repo / "a.txt").write_text("one\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "start")
    base = git(repo, "rev-parse", "HEAD")

    def build(name: str, passed: bool) -> str:
        git(repo, "checkout", "-q", "-b", f"team/{name}", base)
        (repo / "a.txt").write_text(f"one\n{name}\n")
        git(repo, "commit", "-q", "-am", "round 1")
        git(repo, "checkout", "-q", "main")
        _record_build(root, name, repo, base, passed=passed)
        return name

    failed = build("20261201T100000Z-build-aaaaaa", passed=False)
    first = build("20261201T110000Z-build-bbbbbb", passed=True)
    second = build("20261201T120000Z-build-cccccc", passed=True)

    assert post(f"{server}/api/accept?run={first}", {})[0] == 403  # only the page may accept
    status, body = post(f"{server}/api/accept?run={failed}", {}, PAGE)
    assert status == 400 and "did not pass" in body["error"]
    revision = git(repo, "rev-parse", f"team/{first}")
    for unpinned in ({}, {"revision": ""}, {"revision": revision[:10]}, {"revision": base}):
        assert post(f"{server}/api/accept?run={first}", unpinned, PAGE)[0] == 400
        assert git(repo, "rev-parse", "HEAD") == base
    status, body = post(
        f"{server}/api/accept?run={first}", {"revision": revision, "paths": ["a.txt"]}, PAGE
    )
    assert status == 200 and body["accepted"] and body["branch"] == "main"
    assert body["revision"] == revision
    assert (repo / "a.txt").read_text() == f"one\n{first}\n"  # the project now has the work
    assert git(repo, "rev-parse", "HEAD") == git(repo, "rev-parse", f"team/{first}")
    # The project has moved on, so the other result is no longer just a step forward.
    pin = {"revision": git(repo, "rev-parse", f"team/{second}")}
    status, body = post(f"{server}/api/accept?run={second}", pin, PAGE)
    assert status == 400 and "moved on" in body["error"] and "nothing was changed" in body["error"]
    assert (repo / "a.txt").read_text() == f"one\n{first}\n"
    name = "20261129T150000Z-ask-aaaaaa"
    assert post(f"{server}/api/accept?run={name}", {}, PAGE)[0] == 400  # not a build


def test_a_workflow_result_is_kept_only_if_it_passed(
    server: str, root: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    repo = tmp_path_factory.mktemp("flowing")
    (repo / "a.txt").write_text("one\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "start")
    base = git(repo, "rev-parse", "HEAD")

    def flow(name: str, state: str) -> str:
        branch = f"team/{name}-b2"  # the take that was delivered, not the run's first branch
        git(repo, "checkout", "-q", "-b", branch, base)
        (repo / "a.txt").write_text(f"one\n{name}\n")
        git(repo, "commit", "-q", "-am", "team flow: build, visit 1")
        git(repo, "checkout", "-q", "main")
        revision = git(repo, "rev-parse", branch)
        with EventLog(root / name / EVENTS_FILE) as log:
            spec = {"nodes": [{"id": "tests", "kind": "check", "command": "test -s a.txt"}]}
            log.emit(
                "run",
                "run_started",
                mode="flow",
                repo=str(repo),
                base=base,
                branch=f"team/{name}",
                destination=destination(repo),
                spec=spec,
                lanes=["b1", "b2"],
            )
            if state == "passed":
                step = log.tagged(lane="b2", step="tests", visit=1, revision=revision)
                step.emit("run", "step_started", type="check")
                step.emit(
                    "run",
                    "check",
                    name="b2.tests",
                    status="PASS",
                    round=1,
                    command="test -s a.txt",
                )
                step.emit("run", "step_finished", type="check", outcome="pass")
            ended = {"ok": state == "passed", "stopped": False, "state": state, "branch": branch}
            log.emit(
                "run",
                "run_finished",
                reason="because",
                winner="b2",
                revision=revision,
                gates={"tests": "pass" if state == "passed" else "not run"},
                **ended,
            )
        return name

    unverified = flow("20261201T100000Z-flow-aaaaaa", "unverified")
    passed = flow("20261201T110000Z-flow-bbbbbb", "passed")
    listed = {run["name"]: run for run in call(f"{server}/api/runs")[1]["runs"]}
    assert (listed[unverified]["state"], listed[unverified]["outcome"]) == (
        "unverified",
        "unverified",
    )
    assert (listed[passed]["state"], listed[passed]["outcome"]) == ("done", "passed")
    # Finished is not enough: nothing had to pass, so there is nothing to accept from here.
    status, body = post(f"{server}/api/accept?run={unverified}", {}, PAGE)
    assert status == 400 and "did not pass" in body["error"]
    assert (repo / "a.txt").read_text() == "one\n"
    pin = {"revision": git(repo, "rev-parse", f"team/{passed}-b2")}
    pin["paths"] = ["a.txt"]
    status, body = post(f"{server}/api/accept?run={passed}", pin, PAGE)
    assert status == 400 and "independent review" in body["error"]
    assert (repo / "a.txt").read_text() == "one\n"
    status, body = call(f"{server}/api/diff?run={passed}")  # its change can be looked at
    assert status == 200 and body["branch"] == f"team/{passed}-b2" and not body["kept"]


def test_checks_are_tried_once_for_each_state_of_the_project(
    server: str, monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    repo = tmp_path_factory.mktemp("trying")
    (repo / "a.txt").write_text("one\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "start")
    calls: list[list[str]] = []

    def tried(where: str, checks: list[str]) -> list[dict[str, str]]:
        calls.append(checks)
        return [{"name": "tests", "status": "PASS", "detail": "ok"}]

    monkeypatch.setattr(watch.recipe, "try_checks", tried)
    ask = {"repo": str(repo), "checks": ["tests=true"]}
    for _ in range(2):
        status, body = post(f"{server}/api/preflight", ask, PAGE)
        assert status == 200 and body["checks"][0]["status"] == "PASS"
    assert len(calls) == 1  # the second answer came from memory
    (repo / "a.txt").write_text("two\n")
    git(repo, "commit", "-q", "-am", "moved")
    post(f"{server}/api/preflight", ask, PAGE)
    assert len(calls) == 2  # the project changed: tried again
    assert post(f"{server}/api/preflight", ask)[0] == 403


def test_a_build_request_can_name_a_planner_several_builders_and_reviewers(root: Path) -> None:
    from agent_arena import launch

    body = {
        "mode": "build",
        "text": "t",
        "repo": str(root),
        "checks": "a=true",
        "agent": "codex:x, claude:y",
        "plan": "claude:z",
        "review": ["claude:y", "codex:x"],
        "builders": 2,
    }
    argv = launch.command(root, body, root / "request.md")
    for flag, value in (("--agent", "codex:x,claude:y"), ("--plan", "claude:z")):
        assert argv[argv.index(flag) + 1] == value
    assert argv[argv.index("--review") + 1] == "claude:y,codex:x"
    with pytest.raises(ArenaError, match="provider must be one of"):
        launch.command(root, {**body, "agent": "openai:gpt"}, root / "request.md")
    assert launch.build_settings(body)["agent"] == "codex:x,claude:y"


# --------------------------------------------------------------------------- workflows


def answer_flow(*replies: str, verdicts: tuple[str, ...] = ()) -> dict[str, Any]:
    """A small workflow of stand-in agents: one answers, and optionally another must approve."""
    nodes: list[dict[str, Any]] = [
        {"id": "answer", "kind": "agent", "model": "scripted", "script": list(replies)}
    ]
    edges: list[dict[str, Any]] = []
    if verdicts:
        judge = {"id": "second", "kind": "verify", "model": "scripted", "script": list(verdicts)}
        nodes += [judge, {"id": "deliver", "kind": "deliver"}]
        edges = [
            {"from": "answer", "to": "second"},
            {"from": "second", "to": "answer", "when": "refused", "max": 2},
            {"from": "second", "to": "deliver", "when": "approved"},
        ]
    return {"nodes": nodes, "edges": edges}


YES = '{"approved": true, "findings": []}'
NO = '{"approved": false, "findings": ["show the working"]}'


def ended(server: str, pid: int) -> Any:
    def found() -> Any:
        runs = call(f"{server}/api/runs")[1]["runs"]
        return next((r for r in runs if r["pid"] == pid and r["state"] != "running"), None)

    return wait_for("the run to end", found)


def test_pause_is_only_for_active_workflows_with_checkpoints(server: str, root: Path) -> None:
    folder = root / "workflow"
    url = f"{server}/api/pause?run={folder.name}"
    assert call(url, method="POST")[0] == 403
    assert call(url, method="POST", headers={**PAGE, "Host": "evil.example"})[0] == 403
    assert call(url, headers=PAGE)[0] == 404
    assert post(f"{server}/api/pause?run=..", {}, PAGE)[0] == 400
    with EventLog(folder / EVENTS_FILE) as log:
        log.emit("run", "run_started", mode="flow", can_pause=True)
        assert post(url, {}, PAGE)[0] == 400  # no checkpoint yet
        (folder / flow.STATE_FILE).write_text("{}")
        assert post(url, {}, PAGE)[0] == 400  # invalid checkpoint
    assert post(url, {}, PAGE)[0] == 400  # no longer running
    assert not (folder / "PAUSE").exists()
    for mode in ("build", "ask", "swarm", "flow"):  # including an older workflow worker
        with EventLog(root / mode / EVENTS_FILE) as log:
            log.emit("run", "run_started", mode=mode)
            flow.write_checkpoint(root / mode, {"run": mode})
            assert post(f"{server}/api/pause?run={mode}", {}, PAGE)[0] == 400
            assert not (root / mode / "PAUSE").exists()


@pytest.mark.parametrize(
    ("recorded", "pid", "held"),
    [("active", 42, True), (None, 42, True), ("other", 42, False), (None, 43, False)],
)
def test_pause_holds_only_the_owning_queue_even_if_the_worker_dies(
    server: str, root: Path, recorded: str | None, pid: int, held: bool
) -> None:
    history = History(root)
    spec = answer_flow("42", verdicts=(YES,))
    item = jobs.add(root, {"mode": "flow", "text": "first", "spec": spec})
    jobs.add(root, {"mode": "ask", "text": "second", "agents": "scripted"})
    jobs._take(root, history)
    jobs._update(root, item["id"], pid=pid, run=recorded)
    folder = root / "active"
    with EventLog(folder / EVENTS_FILE) as log:
        log.emit("run", "run_started", mode="flow", pid=42, can_pause=True)
        flow.write_checkpoint(folder, {"run": folder.name, "spec": spec})
        assert post(f"{server}/api/pause?run={folder.name}", {}, PAGE)[0] == 200
    # Neither the queue worker nor the run wrote a terminal status before exiting.
    queue = jobs.snapshot(root, history)
    assert queue["held"] is held
    if held:
        assert jobs._take(root, history) == (None, False)
        assert queue["items"][1]["state"] == "waiting"


@pytest.mark.parametrize(("pid", "held"), [(222, True), (333, False)])
def test_his_stop_holds_the_queue_of_a_run_that_went_on_after_a_restart(
    server: str, root: Path, pid: int, held: bool
) -> None:
    """The worker that would hold the queue afterwards ended with the restart."""
    before = "2026-12-01T00:00:00+00:00"
    items = [{"id": "a", "mode": "flow", "state": "stopped", "pid": 111, "started": before}]
    items.append({"id": "b", "mode": "flow", "state": "waiting", "pid": None, "started": None})
    (root / jobs.STORE).write_text(json.dumps({"held": False, "items": items}))
    folders = {222: root / "ours", 333: root / "another"}
    history = History(root)
    with (
        EventLog(folders[222] / EVENTS_FILE) as ours,
        EventLog(folders[333] / EVENTS_FILE) as other,
    ):
        other.emit("run", "run_started", mode="flow", pid=333)
        ours.emit("run", "run_started", mode="flow", pid=111)
        ours.emit("run", "run_resumed", pid=222, why="restart", automatic=1, message="It went on.")
        assert jobs._take(root, history) == (None, True)
        assert post(f"{server}/api/stop?run={folders[pid].name}", {}, PAGE)[0] == 200
        assert (folders[pid] / "STOP").exists()
        ours.emit("run", "run_finished", stopped=True, state="stopped", ok=False)
    assert jobs.snapshot(root, history)["held"] is held
    assert (jobs._take(root, history)[0] is None) is held


def test_his_stop_works_even_if_the_queue_cannot_be_held(
    server: str, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: Any) -> None:
        raise PermissionError("the queue file cannot be written")

    monkeypatch.setattr(jobs, "hold_for_pause", broken)
    with EventLog(root / "workflow" / EVENTS_FILE) as log:
        log.emit("run", "run_started", mode="flow", pid=42)
        assert post(f"{server}/api/stop?run=workflow", {}, PAGE)[0] == 200
    assert (root / "workflow" / "STOP").exists()


def test_pause_finishes_current_step_and_resumes_with_pending_mail(server: str, root: Path) -> None:
    folder = root / "workflow"
    folder.mkdir()
    url = f"{server}/api/pause?run={folder.name}"
    spec = {
        **answer_flow("42", verdicts=(YES,)),
        "task": "Six times seven?",
        "limits": {"calls": 2},
    }

    def summary() -> dict[str, Any]:
        runs = call(f"{server}/api/runs")[1]["runs"]
        return next(r for r in runs if r["name"] == folder.name)

    def pause(event: dict[str, Any]) -> None:
        if event["kind"] == "agent_started" and event["step"] == "answer":
            assert summary()["can_pause"]
            note = {"run": folder.name, "value": "Double-check the multiplication."}
            assert post(f"{server}/api/tell", note, PAGE)[0] == 200
            assert call(url, method="POST", headers=PAGE) == (200, {"pause_requested": True})
            progress = call(f"{server}/api/events?run={folder.name}")[1]
            assert progress["pause_requested"] and not progress["stop_requested"]

    result = flow.execute(flow.validate(spec), folder, repo=None, base="", listener=pause)
    assert result["paused"] and result["stopped"] and result["calls"] == 1
    assert not result["ok"] and not result["revision"]
    paused = summary()
    assert paused["state"] == "stopped" and paused["resumable"] and paused["paused"]
    assert not paused["can_pause"] and post(url, {}, PAGE)[0] == 400
    before = list(read_events(folder / EVENTS_FILE))
    assert [(e["step"], e["outcome"]) for e in before if e["kind"] == "step_finished"] == [
        ("answer", "pass")
    ]
    assert not any(e.get("state") == "missed" for e in before)

    status, started = post(f"{server}/api/resume?run={folder.name}", {}, PAGE)
    assert status == 200
    finished = ended(server, started["pid"])
    assert finished["outcome"] == "passed" and not finished["paused"]
    progress = call(f"{server}/api/events?run={folder.name}")[1]
    assert not progress["pause_requested"]
    events = progress["events"]
    assert [e["step"] for e in events if e["kind"] == "agent_started"] == ["answer", "second"]
    assert events[-1]["calls"] == 2
    assert [(e["state"], e["step"]) for e in events if e.get("re")] == [("received", "second")]


def test_a_workflow_is_checked_and_its_steps_placed_before_it_is_started(server: str) -> None:
    check = f"{server}/api/flow/check"
    assert post(check, {"spec": answer_flow("x")})[0] == 403  # only the page may
    status, body = post(check, {"spec": answer_flow("x", verdicts=(YES,))}, PAGE)
    assert status == 200 and body["spec"]["task"] == "" and not body["needs_repo"]
    shape = body["shape"]
    assert shape["before"] == ["answer", "second"] and shape["deliver"] == "deliver"
    assert shape["gates"] == ["second"] and shape["bounds"] == {"second>answer:fail": 2}
    assert shape["lanes"] == [] and shape["fork"] == ""
    builds = {
        "nodes": [
            {"id": "build", "kind": "build", "model": "codex", "takes": 2},
            {"id": "tests", "kind": "check", "command": "true"},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [
            {"from": "build", "to": "tests"},
            {"from": "tests", "to": "build", "when": "fail"},
            {"from": "tests", "to": "deliver", "when": "pass"},
        ],
    }
    status, body = post(check, {"spec": builds, "text": "Fix it"}, PAGE)  # no repository yet
    assert status == 200 and body["needs_repo"] and body["spec"]["task"] == "Fix it"
    assert "repo" not in body["spec"] and body["shape"]["lanes"] == ["b1", "b2"]
    assert body["shape"]["each"] == ["build", "tests"] and body["shape"]["fork"] == "build"
    assert body["shape"]["bounds"] == {"tests>build:fail": 3}  # the loop's limit, by default
    assert "budget_issue" not in body
    status, body = post(check, {"spec": {**builds, "limits": {"usd": 1}}}, PAGE)
    assert status == 200 and "Unknown cost for codex:default" in body["budget_issue"]
    builds["edges"][1]["when"] = "always"
    status, body = post(check, {"spec": builds}, PAGE)
    assert status == 400 and "tests is a gate" in body["error"]
    assert post(check, {"spec": "nonsense"}, PAGE)[0] == 400


def test_workflows_are_listed_and_your_own_can_be_kept_and_taken_away(
    server: str, root: Path
) -> None:
    listed = call(f"{server}/api/workflows")[1]["workflows"]
    named = {entry["name"]: entry for entry in listed}
    assert named["verified-answer"]["builtin"] and not named["verified-answer"]["needs_repo"]
    assert named["verified-answer"]["title"] == "Verified answer"
    keep = f"{server}/api/workflows"
    mine = answer_flow("x", verdicts=(YES,))
    assert post(keep, {"name": "mine", "spec": mine})[0] == 403
    status, body = post(keep, {"name": "mine", "spec": mine}, PAGE)
    assert status == 200 and [e["name"] for e in body["workflows"] if not e["builtin"]] == ["mine"]
    kept = json.loads((root / "_workflows" / "mine.json").read_text())
    assert kept["task"] == "" and [node["id"] for node in kept["nodes"]][0] == "answer"
    refused = [
        ({"name": "Mine!", "spec": mine}, "name a workflow"),
        ({"name": "verified-answer", "spec": mine}, "comes with the tool"),
        ({"name": "bad", "spec": {"nodes": [{"id": "a", "kind": "agent"}]}}, "needs a model"),
        ({"name": "nobody", "action": "remove"}, "no workflow of yours"),
    ]
    for item, why in refused:
        status, body = post(keep, item, PAGE)
        assert status == 400 and why in body["error"], (item, body)
    assert not (root / "_workflows" / "bad.json").exists()
    status, body = post(keep, {"name": "mine", "action": "remove"}, PAGE)
    assert status == 200 and all(entry["builtin"] for entry in body["workflows"])


def test_a_workflow_is_started_from_the_page_and_one_out_of_budget_is_carried_on(
    server: str, root: Path
) -> None:
    spec = answer_flow("first try", "second try", verdicts=(NO, YES))
    request = {"mode": "flow", "text": "What is 2 + 2?", "spec": spec}
    assert post(f"{server}/api/start", {**request, "text": ""}, PAGE)[0] == 400
    status, body = post(f"{server}/api/start", {**request, "spec": {"nodes": []}}, PAGE)
    assert status == 400 and "needs nodes" in body["error"]
    limited = {**spec, "limits": {"calls": 2}}
    status, started = post(f"{server}/api/start", approved({**request, "spec": limited}), PAGE)
    assert status == 200 and started["mode"] == "flow"
    run = ended(server, started["pid"])
    assert (run["mode"], run["title"]) == ("flow", "What is 2 + 2?")
    assert (run["state"], run["outcome"], run["resumable"]) == ("stopped", "out of budget", True)
    written = json.loads(next((root / "_inbox").glob("*.json")).read_text())
    assert written["task"] == "What is 2 + 2?" and written["limits"]["calls"] == 2

    carry = f"{server}/api/resume?run={run['name']}"
    assert post(carry, {})[0] == 403
    status, again = post(carry, {"limits": {"calls": 9}}, PAGE)
    assert status == 200 and again["run"] == run["name"]
    done = ended(server, again["pid"])  # the same run, under the process that carried it on
    assert (done["name"], done["state"], done["outcome"]) == (run["name"], "done", "passed")
    assert not done["resumable"] and done["final"] == "second try"
    status, body = post(carry, {}, PAGE)  # it has finished: there is nothing to carry on
    assert status == 400 and "nothing to carry on" in body["error"]
    ask = call(f"{server}/api/runs")[1]["runs"][-1]
    status, body = post(f"{server}/api/resume?run={ask['name']}", {}, PAGE)
    assert status == 400 and "only a workflow keeps its place" in body["error"]


def test_a_workflow_can_wait_its_turn_in_the_queue(server: str) -> None:
    request = {"mode": "flow", "text": "q", "spec": answer_flow("FINAL ANSWER: 4")}
    status, queue = post(
        f"{server}/api/queue", {"action": "add", "request": approved(request)}, PAGE
    )
    assert status == 200 and queue["items"][0]["mode"] == "flow"

    def drained() -> Any:
        state = call(f"{server}/api/queue")[1]
        over = all(
            item["state"] != "waiting" and item["state"] != "running" for item in state["items"]
        )
        return state if over and not state["worker"] else None

    queue = wait_for("the queue to empty", drained)
    assert queue["items"][0]["state"] == "unverified" and queue["items"][0]["run"]


def test_version_is_frozen_when_the_backend_loads(
    server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    status, first = call(server + "/api/version")
    assert status == 200 and first["commit"] and len(first["python_source_sha256"]) == 64
    assert not first["revision"] or first["commit"] == first["revision"][:8]
    monkeypatch.setattr(watch, "implementation_stamp", lambda: {"commit": "different"})
    assert call(server + "/api/version")[1] == first
    assert call(server + "/stage/composer.mjs")[0] == 200


def test_preparing_a_template_keeps_every_gate_and_saved_models(server: str, root: Path) -> None:
    url = server + "/api/workflows/prepare"
    body = {
        "name": "continuous",
        "text": "Build a feature",
        "models": ["codex:test", "claude:test"],
    }
    assert post(url, body)[0] == 403
    assert post(url, body, PAGE)[0] == 400
    assert post(url, {**body, "checks": ["missing command"]}, PAGE)[0] == 400
    assert post(url, {**body, "name": "absent"}, PAGE)[0] == 400
    status, ready = post(
        url, {**body, "checks": ["unit=python3 test.py", "lint=ruff check ."]}, PAGE
    )
    assert status == 200, ready
    spec = ready["spec"]
    assert spec["overnight"] and spec["limits"]["minutes"] == 480
    assert ready["needs_repo"] and set(ready["shape"]["gates"]) == {"tests", "lint", "review"}
    assert [n.get("model") for n in spec["nodes"] if "model" in n] == [
        "claude:test",
        "codex:test",
        "claude:test",
    ]
    assert post(server + "/api/workflows", {"name": "mine", "spec": spec}, PAGE)[0] == 200
    code, loaded = post(
        url, {"name": "mine", "models": ["claude:replace"], "checks": ["try=false"]}, PAGE
    )
    assert code == 200 and loaded == ready
    code, swarm = post(url, {**body, "name": "swarm"}, PAGE)
    assert code == 200 and not swarm["needs_repo"] and swarm["shape"]["gates"] == ["second"]


def test_model_checks_only_run_on_explicit_selection(
    server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = server + "/api/models/refresh"
    requested = []

    def checked(root: Path, only: list[str]) -> dict[str, Any]:
        requested.append(only)
        return {"models": [{"id": "one"}, {"id": "two"}]}

    monkeypatch.setattr(watch.registry, "refresh", checked)
    assert post(url, {"only": ["one"]})[0] == 403
    for body in ({}, {"only": []}, {"only": [""]}, {"only": None}, {"only": "one"}):
        assert post(url, body, PAGE)[0] == 400
    code, data = post(url, {"only": ["one"]}, PAGE)
    assert code == 200 and requested == [["one"]] and len(data["registry"]["models"]) == 2


def test_stage_shows_only_shared_current_records_for_that_project(server: str, root: Path) -> None:
    from agent_arena import context

    project = root / "project"
    store = context.Store(context.store_path(root, project))
    old = store.add("decision", "obsolete")
    store.add("decision", "current", source={"by": "reviewer"}, supersedes=old["id"])
    store.add("note", "mine", scope="private")
    store.add("note", "latest", "two")
    code, data = call(server + "/api/context?repo=" + str(project))
    assert code == 200
    assert [r["title"] for r in data["records"]] == ["latest", "current"]
    assert data["records"][1]["source"] == "reviewer"
    assert call(server + "/api/context?repo=" + str(project) + "-other")[1] == {"records": []}
    assert call(server + "/api/context")[0] == 400
