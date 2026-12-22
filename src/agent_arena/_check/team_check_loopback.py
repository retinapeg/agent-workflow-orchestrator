"""Test-side socket activation for a single sandboxed pytest process.

Only synchronous TCP on a fresh loopback port is delegated. Listen, accept and
data transfer use real kernel sockets. Other operations retain the OS policy.
It also lists the tests that passed and the files that loaded, which pytest's summary leaves out.
This module has no dependencies on the orchestrator or the project under test.
"""

from __future__ import annotations

import errno
import json
import os
import socket
import struct
import sys
import threading
import weakref
from typing import Any

_passes = ""
_outcomes: dict[str, bool] = {}
_loaded: list[str] = []


def pytest_collectreport(report: Any) -> None:
    """A test file that loads. One that cannot be loaded keeps every other test from running.

    It may hold no tests, or skip them all. A builder cannot edit it, so that is the project's own.
    """
    if not report.failed and report.nodeid.endswith(".py"):
        _loaded.append(report.nodeid)


def pytest_runtest_logreport(report: Any) -> None:
    """A test passed if its own call did and no phase failed. An expected failure proves nothing."""
    if report.failed or report.skipped or hasattr(report, "wasxfail"):
        _outcomes[report.nodeid] = False
    elif report.when == "call":
        _outcomes.setdefault(report.nodeid, True)


def pytest_sessionfinish(session: Any) -> None:
    """Name each pass as the summary names a failure: from the folder where the command ran."""
    config = session.config
    if not _passes or hasattr(config, "workerinput"):  # parallel workers report to one session
        return
    try:
        start, root = str(config.invocation_params.dir), str(config.rootpath)
        names = []
        for name in [*_loaded, *(test for test, passed in _outcomes.items() if passed)]:
            path, separator, test = name.partition("::")
            if start != root:
                path = os.path.relpath(os.path.join(root, path), start)
            names.append(path + separator + test)
        with open(_passes, "w", encoding="utf-8") as file:
            json.dump(names, file)
    except (AttributeError, OSError, ValueError):
        return  # an unusual pytest: the reader falls back to the totals


def _install() -> None:
    global _passes
    _passes = os.environ.pop("TEAM_CHECK_PASSES", "")
    channel = socket.socket(fileno=int(os.environ.pop("TEAM_CHECK_FD")))
    channel.set_inheritable(False)
    channel.settimeout(3)
    os.register_at_fork(after_in_child=channel.close)
    os.environ.pop("PYTEST_PLUGINS")
    plugin_dir, _, source = os.environ.pop("PYTHONPATH").partition(os.pathsep)
    if source:
        os.environ["PYTHONPATH"] = source
    if plugin_dir in sys.path:
        sys.path.remove(plugin_dir)
    lock = threading.Lock()
    owner = os.getpid()
    bound: weakref.WeakKeyDictionary[socket.socket, int] = weakref.WeakKeyDictionary()
    original_bind = socket.socket.bind
    original_listen = socket.socket.listen
    original_connect = socket.socket.connect
    original_close = socket.socket.close

    def request(op: bytes, sock: socket.socket, port: int, value: int = 0) -> None:
        if os.getpid() != owner:
            raise PermissionError(errno.EPERM, "Socket service is private to the test process")
        version = b"6" if sock.family == socket.AF_INET6 else b"4"
        with lock:
            channel.sendall(struct.pack("!ccHH", op, version, port, value))
            code, fds, _, _ = socket.recv_fds(channel, 1, 1)
        try:
            if code != b"\0":
                error = code[0] if code else errno.EIO
                raise OSError(error, os.strerror(error))
            if op in (b"B", b"C"):
                if len(fds) != 1:
                    raise OSError(errno.EIO, "Missing test socket")
                # Restore common stream options in the *child*. The broker never
                # takes arbitrary socket options or descriptors from the check.
                options = (
                    (socket.SOL_SOCKET, socket.SO_REUSEADDR),
                    (socket.SOL_SOCKET, socket.SO_KEEPALIVE),
                    (socket.IPPROTO_TCP, socket.TCP_NODELAY),
                )
                saved = [(level, key, sock.getsockopt(level, key)) for level, key in options]
                timeout = sock.gettimeout()
                os.dup2(fds[0], sock.fileno(), inheritable=False)
                sock.settimeout(timeout)
                for level, key, enabled in saved:
                    if enabled:
                        sock.setsockopt(level, key, enabled)
        finally:
            for fd in fds:
                os.close(fd)

    def eligible(sock: socket.socket, address: Any) -> bool:
        hosts = {socket.AF_INET: "127.0.0.1", socket.AF_INET6: "::1"}
        return (
            sock.family in hosts
            and sock.type == socket.SOCK_STREAM
            and sock.proto in (0, socket.IPPROTO_TCP)
            and isinstance(address, tuple)
            and (len(address) == 2 or sock.family == socket.AF_INET6 and address[2:] == (0, 0))
            and address[0] in (hosts[sock.family], "localhost")
            and type(address[1]) is int
            and 0 <= address[1] <= 65535
            and sock.getsockname()[1] == 0
        )

    def bind(sock: socket.socket, address: Any) -> None:
        if not eligible(sock, address) or address[1] != 0:
            return original_bind(sock, address)
        request(b"B", sock, 0)
        bound[sock] = sock.getsockname()[1]

    def listen(sock: socket.socket, backlog: int = socket.SOMAXCONN) -> None:
        if sock not in bound:
            return original_listen(sock, backlog)
        request(b"L", sock, bound[sock], min(max(backlog, 0), 65535))

    def connect(sock: socket.socket, address: Any) -> None:
        if not eligible(sock, address) or sock.gettimeout() == 0:
            return original_connect(sock, address)
        request(b"C", sock, address[1])

    def close(sock: socket.socket) -> None:
        port = bound.pop(sock, None)
        try:
            if port is not None and os.getpid() == owner:
                request(b"X", sock, port)
        finally:
            original_close(sock)

    request(b"H", channel, 0)
    socket.socket.bind = bind  # type: ignore[method-assign, assignment]
    socket.socket.listen = listen  # type: ignore[method-assign, assignment]
    socket.socket.connect = connect  # type: ignore[method-assign, assignment]
    socket.socket.close = close  # type: ignore[method-assign, assignment]


def _probe() -> None:
    """Check the actual capabilities before a builder starts, without importing project code."""
    from pathlib import Path

    scratch = Path(os.environ["TMPDIR"])
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open(scratch.anchor, flags)
    try:
        for part in scratch.parts[1:]:
            child = os.open(part, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        os.close(os.open(".probe", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=directory))
    finally:
        os.close(directory)
    with socket.socket() as server:
        server.settimeout(2)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        with socket.create_connection(server.getsockname(), timeout=2) as client:
            connection, _ = server.accept()
            with connection:
                connection.sendall(b"1")
                if client.recv(1) != b"1":
                    raise OSError("Local test connection failed")


if "TEAM_CHECK_FD" in os.environ:
    _install()
    if __name__ == "__main__":
        _probe()
