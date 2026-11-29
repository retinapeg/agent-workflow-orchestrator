"""``team watch``: a local page that shows a run live.

A small HTTP server bound to this machine only. It serves one page and three endpoints, all of
which read the run directories on disk; it holds no state of its own, so it can be started and
stopped at any time without affecting a run.

    GET  /                      the page
    GET  /api/runs              the runs under the run root, newest first
    GET  /api/events?run=&offset=   new events from byte ``offset`` of that run's log
    POST /api/stop?run=         ask that run to stop (creates its STOP file)
    GET  /api/plan?layers=&models=  what a swarm of that shape would be
    POST /api/start             start a run described by a JSON body
"""

from __future__ import annotations

import argparse
import json
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import launch
from .errors import ArenaError
from .runs import DEFAULT_RUN_ROOT, EVENTS_FILE, request_stop, stop_requested

DEFAULT_PORT = 8765
MAX_CHUNK_BYTES = 2_000_000  # per poll; the page asks again straight away if there is more
STOP_HEADER = "X-Team-Watch"
MAX_BODY_BYTES = 300_000


def list_runs(root: Path) -> list[dict[str, Any]]:
    if not root.is_dir():
        return []
    runs = []
    for path in root.iterdir():
        log = path / EVENTS_FILE
        if path.is_dir() and log.is_file():
            runs.append({"name": path.name, "modified": log.stat().st_mtime})
    return sorted(runs, key=lambda run: run["name"], reverse=True)


def resolve_run(root: Path, name: str) -> Path:
    """A direct child of ``root`` that holds an event log; nothing else is reachable."""
    if not name or name in {".", ".."} or "/" in name or "\\" in name or "\x00" in name:
        raise ArenaError("bad run name")
    path = root / name
    if not (path / EVENTS_FILE).is_file():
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
        "offset": offset + end,
        "more": offset + end < size,
        "stop_requested": stop_requested(run_dir),
    }


def _page() -> bytes:
    return resources.files("agent_arena").joinpath("watch.html").read_bytes()


def make_handler(root: Path, port: int) -> type[BaseHTTPRequestHandler]:
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        server_version = "team-watch"

        def log_message(self, *_: Any) -> None:  # keep the terminal quiet
            return

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
            )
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

        def do_GET(self) -> None:  # noqa: N802 - name fixed by http.server
            if not self._local():
                return
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            try:
                if url.path == "/":
                    self._send(HTTPStatus.OK, _page(), "text/html; charset=utf-8")
                elif url.path == "/api/runs":
                    self._json({"root": str(root), "runs": list_runs(root)})
                elif url.path == "/api/events":
                    run_dir = resolve_run(root, query.get("run", [""])[0])
                    offset = int(query.get("offset", ["0"])[0])
                    self._json(read_chunk(run_dir, offset))
                elif url.path == "/api/plan":
                    body: dict[str, Any] = {key: values[0] for key, values in query.items()}
                    body["code"] = body.get("code") == "1"
                    self._json(launch.plan(body))
                else:
                    self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
            except (ArenaError, ValueError) as exc:
                self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)

        def do_POST(self) -> None:  # noqa: N802 - name fixed by http.server
            if not self._local():
                return
            url = urlsplit(self.path)
            # A plain cross-site form cannot set a custom header, so requiring one means only
            # this page's own script can stop a run or start one.
            if url.path not in {"/api/stop", "/api/start"} or self.headers.get(STOP_HEADER) != "1":
                self._json({"error": "not allowed"}, HTTPStatus.FORBIDDEN)
                return
            if url.path == "/api/start":
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    if not 0 < length <= MAX_BODY_BYTES:
                        raise ArenaError("the request is empty or too large")
                    body = json.loads(self.rfile.read(length))
                    if not isinstance(body, dict):
                        raise ArenaError("the request must be a JSON object")
                    self._json(launch.start(root, body))
                except (ArenaError, ValueError) as exc:
                    self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            try:
                run_dir = resolve_run(root, parse_qs(url.query).get("run", [""])[0])
            except ArenaError as exc:
                self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            request_stop(run_dir)
            self._json({"stop_requested": True})

    return Handler


def make_server(root: Path, port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    """Bound to the loopback address only: nothing off this machine can reach it."""
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(root, port))
    if port == 0:  # an OS-chosen port (tests): rebuild the handler with the real number
        server.RequestHandlerClass = make_handler(root, server.server_address[1])
    server.daemon_threads = True
    return server


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("run", nargs="?", help="run directory to open; defaults to the latest")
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
