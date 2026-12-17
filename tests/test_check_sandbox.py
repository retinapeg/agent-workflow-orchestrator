"""Real test processes and private fixtures only. Never contact an external host."""

from __future__ import annotations

import socket
import sys
import threading
from pathlib import Path

import pytest

from agent_arena import build, loopback
from agent_arena.events import EventLog, read_events
from agent_arena.process import ProcessRunner

darwin = pytest.mark.skipif(sys.platform != "darwin", reason="macOS check sandbox")


def job(project: Path, *options: str) -> build.BuildJob:
    return build.BuildJob(
        repo=project,
        task="",
        agent=("scripted", "fixture"),
        check_timeout=20,
        checks=(build.CheckSpec("test", (sys.executable, *options, "-m", "pytest", "-q")),),
    )


@darwin
def test_real_loopback_and_private_tmp_without_broader_access(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    place = home / ".team" / "runs" / "fixture" / "work"
    place.mkdir(parents=True)
    (place / "pytest.ini").write_text("[pytest]\n")  # This fixture owns its root.
    secret = place.parent / "private.txt"
    secret.write_text("private")
    outside = home / "outside"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("TEAM_LIVE", "forbidden")
    monkeypatch.setenv("OPENAI_API_KEY", "forbidden")
    with socket.socket() as unrelated:
        unrelated.bind(("127.0.0.1", 0))
        unrelated.listen()
        port = unrelated.getsockname()[1]
        (place / "test_local.py").write_text(f"""
import http.client, os, socket, tempfile, threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import pytest

def test_secure_directory_walk(tmp_path):
    assert ".team" not in tmp_path.parts
    assert not any(key in os.environ for key in ("TEAM_LIVE","OPENAI_API_KEY","TEAM_CHECK_FD"))
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for part in tmp_path.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        os.close(os.open("ok",os.O_WRONLY | os.O_CREAT | os.O_EXCL,0o600,dir_fd=fd))
    finally:
        os.close(fd)
    Path("scratch").write_text(tempfile.gettempdir())
    with pytest.raises(PermissionError): Path({str(secret)!r}).read_bytes()
    with pytest.raises(PermissionError): Path({str(outside)!r}).write_bytes(b"x")
    with pytest.raises(PermissionError): list(Path.home().joinpath(".team").iterdir())

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(self.path.encode())

def test_self_http():
    with HTTPServer(("127.0.0.1",0), Handler) as server:
        assert server.socket.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR)
        server.timeout = 3
        thread = threading.Thread(target=server.handle_request)
        thread.start()
        client = http.client.HTTPConnection(*server.server_address, timeout=3)
        try:
            client.request("GET","/ok")
            assert client.getresponse().read() == b"/ok"
        finally:
            client.close()
            thread.join(4)
        assert not thread.is_alive()
        port = server.server_port
    with socket.socket() as c, pytest.raises(PermissionError):
        c.connect(("127.0.0.1",port))

def test_socket_policy():
    with socket.socket() as s, pytest.raises(PermissionError):
        s.bind(("0.0.0.0",0))
    with socket.socket() as s, pytest.raises(PermissionError):
        s.bind(("127.0.0.1",{port}))
    with socket.socket(type=socket.SOCK_DGRAM) as s, pytest.raises(PermissionError):
        s.bind(("127.0.0.1",0))
    with socket.socket() as s, pytest.raises(PermissionError):
        s.connect(("127.0.0.1",{port}))
    # Bypass the Python adapter to prove the OS still enforces the boundary.
    import _socket
    with socket.socket() as s, pytest.raises(PermissionError):
        _socket.socket.connect(s, ("127.0.0.1",{port}))
    with socket.socket() as s, pytest.raises(PermissionError):
        s.bind(("127.0.0.1",0))
        _socket.socket.connect(s, ("127.0.0.1",{port}))

def test_ipv6():
    with socket.socket(socket.AF_INET6) as server:
        server.bind(("::1",0))
        server.listen(1)
        with socket.create_connection(("::1",server.getsockname()[1]),timeout=2) as client:
            conn, _ = server.accept()
            with conn:
                conn.sendall(b"ok")
                assert client.recv(2) == b"ok"
""")
        with EventLog(tmp_path / "events.jsonl") as log:
            result, output = build.run_build_checks(job(place), place, log, ProcessRunner(), 1)[0]
        assert result.status == "PASS", (result.detail, output)
        assert not Path((place / "scratch").read_text()).exists()
        assert not outside.exists()
        event = list(read_events(log.path))[-1]
        assert event["test_loopback"] == 2 and event["passed_tests"] == 4 and event["sandboxed"]
        unrelated.setblocking(False)
        with pytest.raises(BlockingIOError):
            unrelated.accept()


@darwin
@pytest.mark.parametrize("flag", ["-I", "-E"])
def test_isolated_python_flags_stay_isolated(tmp_path: Path, flag: str) -> None:
    place = tmp_path / "work"
    place.mkdir()
    (place / "test_flags.py").write_text("""
import os, socket, sys, pytest

def test_flags():
    assert sys.flags.ignore_environment
    assert "TEAM_CHECK_FD" not in os.environ and "PYTEST_PLUGINS" not in os.environ
    with socket.socket() as server, pytest.raises(PermissionError):
        server.bind(("127.0.0.1",0))
""")
    result, output = build.run_build_checks(job(place, flag), place, None, ProcessRunner(), 1)[0]
    assert result.status == "PASS", (result.detail, output)


def test_missing_mac_sandbox_prevents_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(build.sys, "platform", "darwin")
    monkeypatch.setattr(build, "SANDBOX_EXEC", str(tmp_path / "missing"))
    with pytest.raises(build.ArenaError, match="sandbox is unavailable"):
        build.probe_sandbox(job(tmp_path), tmp_path, ProcessRunner())
    result, _ = build.run_build_checks(job(tmp_path), tmp_path, None, ProcessRunner(), 1)[0]
    assert result.status == "FAIL" and "sandbox is unavailable" in result.detail


def test_loopback_worker_failure_is_not_silent(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: object) -> None:
        raise RuntimeError("fixture")

    monkeypatch.setattr(loopback.Loopback, "_request", fail)
    service = loopback.Loopback()
    parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
    with parent, child:
        child.send(b"fixture")
        service.serve(parent, threading.Event())
        assert service.failed and not service.listeners


@darwin
def test_sandbox_probe_does_not_import_project_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    place = tmp_path / "work"
    place.mkdir()
    (place / "sitecustomize.py").write_text("raise SystemExit(22)")
    (place / "socket.py").write_text("raise SystemExit(23)")
    (place / "conftest.py").write_text("raise SystemExit(24)")
    runner = ProcessRunner()
    build.probe_sandbox(job(place), place, runner)
    assert not runner.active_count()
    with monkeypatch.context() as patch:

        def denied(*args: object) -> None:
            raise PermissionError(1, "denied")

        patch.setattr(loopback.Loopback, "_request", denied)
        with pytest.raises(build.ArenaError, match="local test sockets"):
            build.probe_sandbox(job(place), place, runner)
    missing = build.BuildJob(
        repo=place,
        task="",
        agent=("scripted", "fixture"),
        checks=(build.CheckSpec("test", (str(place / "python"), "-m", "pytest")),),
    )
    with pytest.raises(build.ArenaError, match="not executable"):
        build.probe_sandbox(missing, place, runner)


@darwin
def test_broker_denies_another_checks_port_and_tears_down_after_interruption() -> None:
    import errno
    import os
    import struct

    env: dict[str, str] = {}
    with (
        pytest.raises(InterruptedError),
        loopback.pytest_loopback(env) as (fd, broker),
        socket.socket(fileno=os.dup(fd)) as test,
    ):
        test.settimeout(2)
        test.sendall(struct.pack("!ccHH", b"B", b"4", 0, 0))
        reply, fds, _, _ = socket.recv_fds(test, 1, 1)
        assert reply == b"\0" and len(fds) == 1
        with socket.socket(fileno=fds[0]) as server:
            port = server.getsockname()[1]
            test.sendall(struct.pack("!ccHH", b"L", b"4", port, 1))
            assert test.recv(1) == b"\0"
            with (
                loopback.pytest_loopback({}) as (other, _service),
                socket.socket(fileno=os.dup(other)) as foreign,
            ):
                foreign.settimeout(2)
                for msg in (
                    struct.pack("!ccHH", b"C", b"4", port, 0),
                    struct.pack("!ccHH", b"B", b"4", port, 0),
                    b"too long",
                    b"X",
                ):
                    foreign.sendall(msg)
                    assert foreign.recv(1) == bytes([errno.EPERM])
        raise InterruptedError
    assert not broker.listeners and not broker.failed
    with socket.socket() as later:
        later.bind(("127.0.0.1", port))
