"""``team watch``: the local page that starts runs, shows them live and keeps their results.

A small HTTP server bound to this machine only. Everything it answers is read from the run
directories on disk; it holds nothing that matters, so it can be started and stopped at any
time without affecting a run or the queue.

    GET  /                          the stage: the application's screen
    GET  /stage/<file>              the files the stage is made of
    GET  /classic                   compatibility alias serving the stage screen
    GET  /api/version               backend revision and source hash captured at server startup
    GET  /api/context?repo=         shareable records, newest first
    POST /api/workflows/prepare     fill a template or open a checked, saved workflow
    GET  /api/runs                  every run under the run root, summarised, newest first,
                                    with the name, group, pin and archive mark you gave it
    GET  /api/events?run=&offset=   new events from byte ``offset`` of that run's log
    GET  /api/plan?layers=&models=  what a swarm of that shape would be
    GET  /api/file?run=&name=       a run's answer.md, final.txt or question.md
    GET  /api/diff?run=&branch=     what a build changed: its branch (or one of its attempts'
                                    branches) against where it began
    GET  /api/inbox?run=            what has been said to that run while it works
    GET  /api/queue                 the runs lined up to start one after another
    GET  /api/evals                 one mode's local comparison history and selected results
    GET  /api/projects              the repositories builds work in
    GET  /api/models                providers this machine can reach, the models its tools
                                    really list, and what does not work yet
    POST /api/models/refresh        check explicitly selected models with one real call each
    POST /api/propose               the workflow that fits an objective, ready to start
    POST /api/research              preview a task-free, subscription-only session
    POST /api/preflight             try a project's checks now, with no agent
    POST /api/start                 start a run described by a JSON body
    POST /api/accept?run=           move the project forward to a build's result (never pushes)
    POST /api/pause?run=            finish active workflow steps and wait for explicit resume
    POST /api/stop?run=             ask that run to stop (creates its STOP file)
    POST /api/session               name a run, group it, pin it or put it away (never deletes)
    POST /api/tell                  say something to a build that is working: a note for a
                                    builder, its effort, model or reviewer, or stop that one
    POST /api/queue                 add to, reorder, hold or clear the queue
    POST /api/evals                 start an offline comparison or stop an active comparison
    POST /api/projects              put a project on the list, or take one off it
    POST /api/open                  show a run's or a project's folder in the file manager
    GET  /api/workflows             the workflows that can be started by name: the tool's, yours
    POST /api/workflows             keep a workflow under a name of your own, or take one away
    POST /api/flow/check            check a workflow and say where each of its steps stands
    POST /api/resume?run=           carry on a workflow run from where it stopped
"""

from __future__ import annotations

import argparse
import contextlib
import json
import re
import shlex
import shutil
import subprocess
import threading
import time
import webbrowser
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import (
    catalog,
    delivery,
    detached,
    flow,
    intent,
    jobs,
    launch,
    power,
    projects,
    recipe,
    registry,
    research,
    sessions,
    team_followup,
    workflows,
)
from . import context as shared
from .agents import PROVIDERS
from .build import EFFORTS, MAX_NOTE_CHARS, is_test, parse_agent
from .errors import ArenaError
from .evals import store as evals
from .events import being_written
from .history import History
from .runs import (
    DEFAULT_PORT,
    DEFAULT_RUN_ROOT,
    EVENTS_FILE,
    INBOX_KINDS,
    pause_requested,
    post,
    read_inbox,
    request_pause,
    request_stop,
    stop_requested,
)
from .version import implementation_stamp

APP_ID = "agent-workflow-orchestrator"
API_VERSION = 6  # Research preview and visible agent logs
MAX_CHUNK_BYTES = 2_000_000  # per poll; the page asks again straight away if there is more
STOP_HEADER = "X-Team-Watch"
MAX_BODY_BYTES = 300_000
RUN_FILES = ("answer.md", "final.txt", "question.md")
MAX_FILE_BYTES = 1_000_000
MAX_DIFF_CHARS = 300_000
_COMMIT = re.compile(r"[0-9a-f]{7,64}")
_BRANCH = re.compile(r"team/[A-Za-z0-9._/-]+")
_BUILDER = re.compile(r"b[1-9]\d?")
_SCRIPT = "text/javascript; charset=utf-8"
# Every file the stage is made of. Nothing else under the package can be asked for.
STAGE_FILES = {
    "index.html": "text/html; charset=utf-8",
    "stage.css": "text/css; charset=utf-8",
    "app.mjs": _SCRIPT,
    "conversation.css": "text/css; charset=utf-8",
    "conversation.mjs": _SCRIPT,
    "research.mjs": _SCRIPT,
    "agent-log.mjs": _SCRIPT,
    "research.css": "text/css; charset=utf-8",
    "timeline.mjs": _SCRIPT,
    "composer.mjs": _SCRIPT,
    "graph.mjs": _SCRIPT,
    "layout.mjs": _SCRIPT,
    "panels.mjs": _SCRIPT,
    "evals.mjs": _SCRIPT,
    "evals.css": "text/css; charset=utf-8",
    "people.mjs": _SCRIPT,
    "view.mjs": _SCRIPT,
}
# Scripts come only from this server and no inline script can run.
STAGE_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'none'"
)


def resolve_run(root: Path, name: str) -> Path:
    """A direct child of ``root`` that holds an event log; nothing else is reachable."""
    if not name or name in {".", ".."} or "/" in name or "\\" in name or "\x00" in name:
        raise ArenaError("bad run name")
    path = root / name
    log = path / EVENTS_FILE
    if path.is_symlink() or log.is_symlink() or not log.is_file():
        raise ArenaError(f"no such run: {name}")
    return path


def read_chunk(run_dir: Path, offset: int) -> dict[str, Any]:
    """Whole events from byte ``offset`` onward, and the offset to ask for next."""
    log = run_dir / EVENTS_FILE
    size = log.stat().st_size
    offset = offset if 0 <= offset <= size else 0
    with log.open("rb") as handle:
        handle.seek(offset)
        data = handle.read(MAX_CHUNK_BYTES)
    end = data.rfind(b"\n") + 1  # drop a half-written last line; it comes with the next poll
    events = []
    for line in data[:end].splitlines():
        try:
            event = json.loads(line)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if isinstance(event, dict):
            events.append(event)
    return {
        "events": events,
        "can_plan": bool(
            not offset
            and events
            and intent.recoverable_request(events[0])
            and intent.repo_head_of(events[0]["cwd"])
        ),
        "offset": offset + end,
        "more": offset + end < size,
        "stop_requested": stop_requested(run_dir),
        "pause_requested": pause_requested(run_dir),
        "has_answer": (run_dir / "answer.md").is_file(),
    }


def read_file(run_dir: Path, name: str) -> dict[str, Any]:
    """One of the few files a run writes for people to read."""
    if name not in RUN_FILES:
        raise ArenaError(f"a run's readable files are {', '.join(RUN_FILES)}")
    path = run_dir / name
    if not path.is_file():
        raise ArenaError(f"this run has no {name}")
    with path.open("rb") as handle:
        data = handle.read(MAX_FILE_BYTES + 1)
    return {
        "name": name,
        "text": data[:MAX_FILE_BYTES].decode("utf-8", errors="replace"),
        "truncated": len(data) > MAX_FILE_BYTES,
    }


def changes(run: dict[str, Any], attempt: str = "", folder: Path | None = None) -> dict[str, Any]:
    """What a build changed, straight from Git: its branch against the commit it began at.

    ``attempt`` names the branch of one of this run's builders, to look at an attempt that was
    not the one chosen. Only this run's own branches can be asked for.
    """
    project, branch, base = run.get("project"), str(run.get("branch") or ""), str(run.get("base"))
    if attempt:
        own = f"team/{run.get('name')}"
        if attempt != own and not attempt.startswith(own + "-"):
            raise ArenaError("that branch does not belong to this run")
        branch = attempt
    if not project or not _BRANCH.fullmatch(branch) or not _COMMIT.fullmatch(base):
        raise ArenaError("only a build has changes to show")
    repo = Path(project["path"])
    revision = str(run.get("revision") or "") if branch == run["branch"] else ""
    pinned = bool(delivery.OID.fullmatch(revision))
    ref = revision if pinned else f"refs/heads/{branch}"
    span = f"{base}..{ref}"
    accept_cmd = ""
    paths: list[str] = []
    # The terminal event can reach Stage while the writer is still closing its log.
    finalizing = bool(pinned and folder and being_written(folder / EVENTS_FILE))
    if pinned and folder and not finalizing:
        try:
            result = delivery.recorded(folder)
            if result.branch == branch and result.revision == revision and result.repo == repo:
                result.check()
                paths = result.paths
                accept_cmd = result.command(folder)
        except (ArenaError, OSError, KeyError, ValueError, TypeError, AttributeError):
            pass  # Historical changes remain inspectable even if they cannot be kept.
    # Git's own diff only: a repository's configured diff programs are not run for a look.
    plain = ("--no-replace-objects", "diff", "--no-ext-diff", "--no-textconv")
    stat = projects.git_read(repo, *plain, "--stat", span)
    if stat is None:
        raise ArenaError(
            f"cannot read {branch} in {repo}: the folder or the branch is no longer there"
        )
    patch = projects.git_read(repo, *plain, span) or ""
    where = shlex.quote(str(repo))
    # Kept already? True once the project's checked-out commit contains this branch's work.
    inside = projects.git_read(
        repo, "--no-replace-objects", "merge-base", "--is-ancestor", ref, "HEAD"
    )
    return {
        "repo": str(repo),
        "branch": branch,
        "base": base,
        "kept": bool(stat.strip()) and inside is not None,
        "revision": revision if pinned else "",
        "stat": stat,
        "diff": patch[:MAX_DIFF_CHARS],
        "truncated": len(patch) > MAX_DIFF_CHARS,
        "look": f"git -C {where} diff {span}",
        "accept": accept_cmd if stat.strip() else "",
        "finalizing": finalizing,
        "paths": paths,
    }


def tell(run_dir: Path, summary: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """Leave something for a build that is working. It acts on it before its next round.

    Checked here so that nothing unusable reaches the run: the engine would only refuse it
    later, out of sight.
    """
    if summary.get("state") != "running":
        raise ArenaError("this run has finished, so there is nobody to tell")
    if str(body.get("kind") or "note") == "note" and (
        why := team_followup.undeliverable(str(body.get("value") or ""))
    ):
        raise ArenaError(why)
    if summary.get("mode") == "flow":
        return {"entry": tell_flow(run_dir, body)}
    if summary.get("mode") != "build":
        raise ArenaError(
            "only a build can be spoken to while it works: an answer is one call, with no "
            "next round to read a note in"
        )
    kind, to = str(body.get("kind") or "note"), str(body.get("to") or "all")
    value = str(body.get("value") or "").strip()
    if kind not in INBOX_KINDS:
        raise ArenaError(f"kind must be one of {', '.join(INBOX_KINDS)}")
    if to != "all" and not _BUILDER.fullmatch(to):
        raise ArenaError("say who it is for: all, or a builder such as b1")
    if kind == "note":
        if not value:
            raise ArenaError("there is nothing to say")
        if len(value) > MAX_NOTE_CHARS:
            raise ArenaError(f"keep a note under {MAX_NOTE_CHARS} characters")
    elif kind == "effort":
        if value and value not in EFFORTS:
            raise ArenaError(f"effort is one of {', '.join(EFFORTS)}, or empty for the default")
    elif kind == "model":
        parse_agent(value, "model")
        if to == "all":
            raise ArenaError("name the builder whose model changes, such as b1")
    elif kind == "reviewer":
        if value:
            parse_agent(value, "reviewer", PROVIDERS[:4])
    elif to == "all":  # stop
        raise ArenaError("to stop everything, stop the run; this stops one builder")
    return {"entry": post(run_dir, kind, to, value)}


def tell_flow(run_dir: Path, body: dict[str, Any]) -> dict[str, Any]:
    """Leave something for a workflow: a note, a stop for one take, or an edit to a step.

    The run checks an edit like a workflow and answers for it in its log, so only its shape
    is checked here.
    """
    checkpoint = run_dir / flow.STATE_FILE
    if checkpoint.is_file() and "research" in json.loads(checkpoint.read_text()).get("spec", {}):
        raise ArenaError("Research is observation only. You can pause or stop the session.")
    kind, to = str(body.get("kind") or "note"), str(body.get("to") or "all")
    value = str(body.get("value") or "").strip()
    if kind == "note":
        if not value:
            raise ArenaError("there is nothing to say")
        if len(value) > MAX_NOTE_CHARS:
            raise ArenaError(f"keep a note under {MAX_NOTE_CHARS} characters")
        if to not in ("all", "trunk") and not _BUILDER.fullmatch(to):
            raise ArenaError("say who it is for: all, or a take such as b1")
    elif kind == "stop":
        if not _BUILDER.fullmatch(to):
            raise ArenaError("to stop everything, stop the run; this stops one take, such as b1")
    elif kind == "edit":
        try:
            change = json.loads(value)
        except ValueError as exc:
            raise ArenaError('an edit is a JSON object, such as {"effort": "high"}') from exc
        if not isinstance(change, dict) or not change or not to or to == "all":
            raise ArenaError("an edit names a step and what changes about it")
    else:
        raise ArenaError("a workflow takes a note, a stop for one take, or an edit to a step")
    return post(run_dir, kind, to, value)


def model_names(
    root: Path, runs: list[dict[str, Any]], discovered: dict[str, Any] | None = None
) -> list[str]:
    """Names to offer: what the tools list, then anything past runs were started with."""
    listed = [model["id"] for model in (discovered or registry.listing(root))["models"]]
    earlier = [name for name in catalog.suggestions(runs) if name not in catalog.BUILT_IN]
    return list(dict.fromkeys([*listed, *earlier]))


def reveal(path: Path) -> None:
    """Show a folder in the file manager, without ever running what is in it."""
    if not path.is_dir():
        raise ArenaError(f"cannot open {path}: it is no longer there")
    finder = shutil.which("open")  # macOS; -R selects the folder in Finder rather than opening it
    command = [finder, "-R", str(path)] if finder else [shutil.which("xdg-open") or "", str(path)]
    if not command[0]:
        raise ArenaError("there is no file manager to show that in")
    subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def stage_file(name: str) -> tuple[bytes, str]:
    """One of the stage's own files and its type. Read each time, so an edit shows on reload."""
    if name not in STAGE_FILES:
        raise ArenaError("not found")
    return resources.files("agent_arena").joinpath("stage", name).read_bytes(), STAGE_FILES[name]


def make_handler(root: Path, port: int) -> type[BaseHTTPRequestHandler]:
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    version = implementation_stamp()
    history = History(root)
    start_lock = threading.Lock()
    started_keys: set[str] = set()
    inflight_keys: set[str] = set()

    def started(body: dict[str, Any]) -> None:
        """A build was started or queued: keep its settings with its project."""
        if body.get("mode") == "build" and isinstance(body.get("repo"), str):
            settings = launch.build_settings(body)
            if isinstance(body.get("protect"), list):
                settings["protect"] = body["protect"]  # retain spaces inside each pattern
            projects.remember(root, body["repo"], settings)
        if body.get("mode") == "flow":
            spec = body["spec"]
            repo = body.get("repo") or spec.get("repo")
            if spec.get("name") != "Engineering" or not repo:
                return
            nodes = spec["nodes"]
            checks = [
                f"{step['id']}={step['command']}"
                for step in nodes
                if step["kind"] == "check" and is_test(step["id"], shlex.split(step["command"]))
            ]
            if checks and any(step["kind"] == "build" for step in nodes):
                projects.remember(
                    root, repo, {"checks": checks, "protect": spec.get("protect", [])}
                )

    def require_revision(request: dict[str, Any]) -> str:
        """HTTP requests must carry the preview revision. Launch verifies its exact value."""
        revision = request.get("revision")
        if not isinstance(revision, str) or not revision.strip():
            launch.check(root, request)  # Preserve specific errors for malformed requests.
            raise ArenaError("Stale start request: preview and approve the proposal first.")
        return revision

    def start(body: dict[str, Any]) -> dict[str, Any]:
        revision = require_revision(body)
        key = str(body.get("launch_key") or "").strip() or revision
        with start_lock:
            if key in started_keys or key in inflight_keys:
                raise ArenaError("Duplicate start refused: this proposal has already been started.")
            inflight_keys.add(key)
        try:
            asked = datetime.now(UTC).isoformat(timespec="milliseconds")
            reply = launch.start(root, body)
            # Ended already, badly, and left no run behind: it never got going. Say why.
            if reply["exit"] not in (None, 0) and history.by_pid(reply["pid"], asked) is None:
                tail = launch.log_tail(root / launch.INBOX / reply["log"], lines=4)
                raise ArenaError(tail or "the run stopped before it started; nothing was recorded")
            started(body)
        except Exception:
            with start_lock:
                inflight_keys.discard(key)
            raise
        with start_lock:
            inflight_keys.discard(key)
            started_keys.add(key)
        return {**reply, "asked_at": asked}

    tried: dict[tuple[str, str, tuple[str, ...]], list[dict[str, str]]] = {}

    def preflight(body: dict[str, Any]) -> dict[str, Any]:
        """Try the checks on the project as it stands. Remembered until the project moves."""
        repo = str(body.get("repo") or "")
        checks = tuple(str(line).strip() for line in body.get("checks") or [] if str(line).strip())
        head = (projects.git_read(Path(repo).expanduser(), "rev-parse", "HEAD") or "").strip()
        key = (repo, head, checks)
        if key not in tried:
            tried[key] = recipe.try_checks(repo, list(checks))
        return {"checks": tried[key]}

    looked: list[Any] = [0.0, {}]

    def power_now() -> dict[str, Any]:
        """An open plan for the night follows the charger. The page asks every few seconds."""
        if not looked[1] or time.monotonic() - looked[0] > 4:
            looked[:] = [time.monotonic(), power.source()._asdict()]
        return dict(looked[1])

    def queue_action(body: dict[str, Any]) -> None:
        action, item = body.get("action"), str(body.get("id") or "")
        if action == "add":
            request = body.get("request")
            if not isinstance(request, dict):
                raise ArenaError("nothing to add")
            require_revision(request)
            jobs.add(root, request)
            started(request)
            jobs.ensure_worker(root)
        elif action == "remove":
            jobs.remove(root, item)
        elif action == "move":
            jobs.move(root, item, -1 if body.get("steps") == -1 else 1)
        elif action == "hold":
            jobs.hold(root, True)
        elif action == "resume":
            jobs.hold(root, False)
            jobs.ensure_worker(root)
        elif action == "clear":
            jobs.clear(root)
        else:
            raise ArenaError("unknown queue action")

    def project_action(body: dict[str, Any]) -> str:
        action, path = body.get("action"), str(body.get("path") or "")
        if action == "add":
            return str(projects.add(root, path, str(body.get("name") or ""))["path"])
        elif action == "remove":
            projects.remove(root, path)
            return ""
        else:
            raise ArenaError("unknown project action")

    def open_folder(body: dict[str, Any]) -> None:
        if body.get("run"):
            reveal(resolve_run(root, str(body["run"])))
            return
        wanted = str(body.get("project") or "")
        listed = {entry["path"] for entry in projects.listing(root, history.runs())}
        if wanted not in listed:  # only folders the page already shows can be opened
            raise ArenaError("that folder is not one of the listed projects")
        reveal(Path(wanted))

    class Handler(BaseHTTPRequestHandler):
        server_version = "team-watch"

        def log_message(self, *_: Any) -> None:  # keep the terminal quiet
            return

        def _send(
            self, status: int, body: bytes, content_type: str, policy: str = STAGE_POLICY
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", policy)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
            self._send(status, json.dumps(payload).encode(), "application/json")

        def _local(self) -> bool:
            # A page on another site cannot make the browser send this Host for our address
            # unless DNS has been rebound to it; refusing other names closes that route.
            if self.headers.get("Host") in allowed_hosts:
                return True
            self._json({"error": "this server only answers on localhost"}, HTTPStatus.FORBIDDEN)
            return False

        def _body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 < length <= MAX_BODY_BYTES:
                raise ArenaError("the request is empty or too large")
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ArenaError("the request must be a JSON object")
            return body

        def do_GET(self) -> None:  # noqa: N802 - name fixed by http.server
            if not self._local():
                return
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            run_name = query.get("run", [""])[0]
            try:
                if url.path in ("/", "/stage", "/classic"):
                    body_bytes, kind = stage_file("index.html")
                    self._send(HTTPStatus.OK, body_bytes, kind, STAGE_POLICY)
                elif url.path.startswith("/stage/"):
                    try:
                        body_bytes, kind = stage_file(url.path[7:] or "index.html")
                    except ArenaError:
                        self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
                        return
                    self._send(HTTPStatus.OK, body_bytes, kind, STAGE_POLICY)
                elif url.path == "/api/version":
                    self._json(version)
                elif url.path == "/api/context":
                    repo = query.get("repo", [""])[0]
                    path = shared.store_path(root, Path(repo) if repo else None)
                    records = shared.Store(path).shared()
                    self._json(
                        {
                            "records": [
                                {
                                    "kind": record["kind"],
                                    "title": shared.redact(record["title"]),
                                    "body": shared.redact(record["body"]),
                                    "source": " · ".join(
                                        shared.redact(str(v))
                                        for v in record.get("source", {}).values()
                                    ),
                                }
                                for record in reversed(records[-100:])
                            ]
                        }
                    )
                elif url.path == "/api/runs":
                    self._json(
                        {
                            "app": APP_ID,
                            "api": API_VERSION,
                            "root": str(root),
                            "runs": sessions.decorate(history.runs(), root),
                            "power": power_now(),
                        }
                    )
                elif url.path == "/api/events":
                    offset = int(query.get("offset", ["0"])[0])
                    self._json(read_chunk(resolve_run(root, run_name), offset))
                elif url.path == "/api/plan":
                    body: dict[str, Any] = {key: values[0] for key, values in query.items()}
                    body["code"] = body.get("code") == "1"
                    self._json(launch.plan(body))
                elif url.path == "/api/file":
                    name = query.get("name", [""])[0]
                    self._json(read_file(resolve_run(root, run_name), name))
                elif url.path == "/api/diff":
                    folder = resolve_run(root, run_name)
                    attempt = query.get("branch", [""])[0]
                    self._json(changes(history.get(run_name) or {}, attempt, folder))
                elif url.path == "/api/inbox":
                    self._json({"entries": read_inbox(resolve_run(root, run_name))})
                elif url.path == "/api/queue":
                    self._json(jobs.snapshot(root, history))
                elif url.path == "/api/evals":
                    self._json(
                        evals.snapshot(
                            root, query.get("mode", ["offline"])[0], query.get("id", [""])[0]
                        )
                    )
                elif url.path == "/api/projects":
                    self._json({"projects": projects.listing(root, history.runs())})
                elif url.path == "/api/workflows":
                    self._json({"workflows": workflows.listing(root)})
                elif url.path == "/api/models":
                    found = registry.listing(root)
                    self._json(
                        {
                            "providers": catalog.providers(),
                            "models": model_names(root, history.runs(), found),
                            "not_yet": catalog.not_yet(),
                            # What the installed tools really offer, and what the last
                            # check of each model found.
                            "registry": found,
                        }
                    )
                else:
                    self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
            except (ArenaError, ValueError) as exc:
                self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            except OSError as exc:  # a file or folder went away mid-request: say so, stay up
                self._json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

        def do_POST(self) -> None:  # noqa: N802 - name fixed by http.server
            if not self._local():
                return
            url = urlsplit(self.path)
            # A plain cross-site form cannot set a custom header, so requiring one means only
            # this page's own script can start, stop or change anything.
            posts = {"/api/stop", "/api/start", "/api/queue", "/api/projects", "/api/open"}
            posts |= {"/api/propose", "/api/preflight", "/api/accept", "/api/tell", "/api/intent"}
            posts.add("/api/research")
            posts |= {"/api/session", "/api/models/refresh", "/api/pause", "/api/evals"}
            posts |= {"/api/workflows/prepare", "/api/workflows", "/api/flow/check", "/api/resume"}
            if url.path not in posts or self.headers.get(STOP_HEADER) != "1":
                self._json({"error": "not allowed"}, HTTPStatus.FORBIDDEN)
                return
            try:
                if url.path == "/api/stop":
                    name = parse_qs(url.query).get("run", [""])[0]
                    folder = resolve_run(root, name)
                    with contextlib.suppress(ArenaError, OSError):  # Stop must still work
                        # The queue worker, which holds the queue afterwards, may be gone by now.
                        jobs.hold_for_pause(root, history.get(name) or {"name": name})
                    request_stop(folder)
                    self._json({"stop_requested": True})
                elif url.path == "/api/pause":
                    name = parse_qs(url.query).get("run", [""])[0]
                    folder = resolve_run(root, name)
                    run = history.get(name) or {}
                    if not run.get("can_pause"):
                        raise ArenaError("Only a running workflow with a checkpoint can pause.")
                    saved = json.loads((folder / flow.STATE_FILE).read_text(encoding="utf-8"))
                    if not isinstance(saved, dict) or saved.get("ended") is not None:
                        raise ArenaError("No active workflow checkpoint was found.")
                    flow.check_checkpoint(folder, saved)
                    jobs.hold_for_pause(root, run)
                    request_pause(folder)
                    self._json({"pause_requested": True})
                elif url.path == "/api/start":
                    self._json(start(self._body()))
                elif url.path == "/api/models/refresh":
                    requested = self._body()
                    only = requested.get("only")
                    if (
                        not isinstance(only, list)
                        or not only
                        or not all(isinstance(m, str) and m for m in only)
                    ):
                        raise ArenaError("choose one or more model names to check")
                    self._json({"registry": registry.refresh(root, only=only)})
                elif url.path == "/api/session":
                    marked = self._body()
                    name = str(marked.get("run") or "")
                    resolve_run(root, name)
                    self._json({"session": sessions.update(root, name, marked)})
                elif url.path == "/api/tell":
                    said = self._body()
                    name = str(said.get("run") or "")
                    self._json(tell(resolve_run(root, name), history.get(name) or {}, said))
                elif url.path == "/api/intent":
                    self._json(intent.resolve(root, self._body()))
                elif url.path == "/api/research":
                    self._json(research.preview(root, self._body()))
                elif url.path == "/api/propose":
                    proposal = recipe.propose(root, self._body())
                    # The page also uses these fields to display the preview. Keep the
                    # nested request ready to submit unchanged, from the same snapshot.
                    for field in ("revision", "repo_head"):
                        if proposal.get(field):
                            proposal["request"][field] = proposal[field]
                    self._json(proposal)
                elif url.path == "/api/workflows/prepare":
                    self._json(recipe.prepare_workflow(root, self._body()))
                elif url.path == "/api/flow/check":
                    asked = self._body()
                    spec = asked.get("spec")
                    if not isinstance(spec, dict):
                        raise ArenaError("send the workflow as spec")
                    task, repo = str(asked.get("text") or ""), str(asked.get("repo") or "")
                    source = str(asked.get("saved") or spec.get("name") or "")
                    self._json(
                        workflows.check(
                            spec,
                            task,
                            repo,
                            source_name=source,
                            builtin=bool(asked.get("builtin")),
                        )
                    )
                elif url.path == "/api/workflows":
                    wanted = self._body()
                    name = str(wanted.get("name") or "")
                    if wanted.get("action") == "remove":
                        workflows.remove(root, name)
                    else:
                        workflows.save(root, name, wanted.get("spec"))
                    self._json({"workflows": workflows.listing(root)})
                elif url.path == "/api/resume":
                    name = parse_qs(url.query).get("run", [""])[0]
                    more = self._body() if int(self.headers.get("Content-Length") or 0) else {}
                    limits = more.get("limits") if isinstance(more.get("limits"), dict) else None
                    self._json(launch.resume(root, resolve_run(root, name), limits))
                elif url.path == "/api/preflight":
                    self._json(preflight(self._body()))
                elif url.path == "/api/accept":
                    name = parse_qs(url.query).get("run", [""])[0]
                    body = self._body()
                    self._json(
                        delivery.accept(
                            resolve_run(root, name),
                            str(body.get("revision", "")),
                            body.get("paths"),
                        )
                    )
                elif url.path == "/api/queue":
                    queue_action(self._body())
                    self._json(jobs.snapshot(root, history))
                elif url.path == "/api/evals":
                    request = self._body()
                    if (
                        set(request) == {"action", "options"}
                        and request["action"] == "offline"
                        and isinstance(request["options"], dict)
                    ):
                        if version != implementation_stamp():
                            raise ArenaError("Restart Stage to evaluate the current revision.")
                        self._json({"id": evals.start_offline(root, request["options"])})
                    elif set(request) == {"action", "mode", "id"} and request["action"] == "stop":
                        evals.stop(root, str(request["mode"]), str(request["id"]))
                        self._json({"stop_requested": True})
                    else:
                        raise ArenaError("Only offline evaluations can start from Stage.")
                elif url.path == "/api/projects":
                    chosen = project_action(self._body())
                    self._json({"projects": projects.listing(root, history.runs()), "path": chosen})
                else:
                    open_folder(self._body())
                    self._json({"opened": True})
            except (ArenaError, ValueError) as exc:
                self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            except OSError as exc:
                self._json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    return Handler


def make_server(root: Path, port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    """Bound to the loopback address only: nothing off this machine can reach it."""
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(root, port))
    if port == 0:  # Use the OS-assigned port when checking the Host header.
        server.RequestHandlerClass = make_handler(root, server.server_address[1])
    server.daemon_threads = True
    return server


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "run", nargs="?", help="run directory to open (default opens a new conversation)"
    )
    parser.add_argument("--root", help=f"where runs are kept (default {DEFAULT_RUN_ROOT})")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--no-open", action="store_true", help="do not open the browser")


def run(args: argparse.Namespace) -> int:
    selected = ""
    if args.run:
        run_dir = Path(args.run).expanduser().resolve()
        if not (run_dir / EVENTS_FILE).is_file():
            raise ArenaError(f"not a run directory (no {EVENTS_FILE}): {run_dir}")
        root, selected = run_dir.parent, run_dir.name
    else:
        root = Path(args.root or DEFAULT_RUN_ROOT).expanduser().resolve()
    try:
        server = make_server(root, args.port)
    except OSError as exc:
        raise ArenaError(f"cannot listen on port {args.port}: {exc.strerror or exc}") from exc
    detached.carry_on(root)
    url = f"http://127.0.0.1:{server.server_address[1]}/" + (f"#{selected}" if selected else "")
    print(f"Watching runs in {root}")
    print(f"Open {url}   (Ctrl-C to close)")
    if not args.no_open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        server.server_close()
    return 0
