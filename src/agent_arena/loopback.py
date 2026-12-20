"""Per-check TCP capabilities for macOS pytest. No changes to sandbox network policy.

Only the harness can create an endpoint. A check can listen on a new loopback port
or connect to one of its own live listeners. No hostnames, arbitrary addresses,
file descriptors from the child, or ambient local services are trusted.
"""

from __future__ import annotations

import contextlib
import errno
import os
import socket
import struct
import threading
from collections.abc import Iterator
from pathlib import Path

from .errors import ArenaError

# A private datagram socketpair carries fixed-size messages. A retained socket pins
# each ephemeral port until the test releases it or the check ends.
_REQUEST = struct.Struct("!ccHH")
_FAMILIES = {b"4": (socket.AF_INET, "127.0.0.1"), b"6": (socket.AF_INET6, "::1")}


class Loopback:
    def __init__(self) -> None:
        self.listeners: dict[tuple[bytes, int], socket.socket] = {}
        self.listening: set[tuple[bytes, int]] = set()
        self.ready = False
        self.connections = 0
        self.failed = False

    def _request(self, data: bytes, channel: socket.socket) -> None:
        if len(data) != _REQUEST.size:
            raise PermissionError(errno.EPERM, "Invalid request")
        op, version, port, value = _REQUEST.unpack(data)
        if version not in _FAMILIES:
            raise PermissionError(errno.EPERM, "Invalid address family")
        family, host = _FAMILIES[version]
        key = version, port
        if op == b"H":
            self.ready = True
        elif op == b"B" and port == 0:
            if len(self.listeners) >= 64:
                raise OSError(errno.ENOBUFS, "Too many test listeners")
            server = socket.socket(family, socket.SOCK_STREAM)
            try:
                server.bind((host, 0))
                socket.send_fds(channel, [b"\0"], [server.fileno()])
                self.listeners[version, server.getsockname()[1]] = server
            except BaseException:
                server.close()
                raise
            return
        elif key not in self.listeners:
            raise PermissionError(errno.EPERM, "Not a listener owned by this check")
        elif op == b"L":
            self.listeners[key].listen(min(value, socket.SOMAXCONN))
            self.listening.add(key)
        elif op == b"C" and key in self.listening:
            with socket.socket(family, socket.SOCK_STREAM) as client:
                client.settimeout(1)
                client.connect(self.listeners[key].getsockname())
                client.setblocking(True)
                socket.send_fds(channel, [b"\0"], [client.fileno()])
                self.connections += 1
            return
        elif op == b"X":
            self.listening.discard(key)
            self.listeners.pop(key).close()
        else:
            raise PermissionError(errno.EPERM, "Unsupported test socket operation")
        channel.sendall(b"\0")

    def serve(self, channel: socket.socket, stop: threading.Event) -> None:
        try:
            channel.settimeout(0.1)
            requests = 0
            while not stop.is_set():
                try:
                    data = channel.recv(_REQUEST.size + 1)
                except TimeoutError:
                    continue
                if stop.is_set():
                    return
                requests += 1
                if requests > 8192:
                    self.failed = True
                    channel.close()
                    return
                try:
                    self._request(data, channel)
                except OSError as exc:
                    channel.sendall(bytes([exc.errno or errno.EIO]))
        except Exception:
            # Failure of a helper thread must never count as a successful check.
            self.failed = True
        finally:
            for server in self.listeners.values():
                server.close()
            self.listeners.clear()
            self.listening.clear()


@contextlib.contextmanager
def pytest_loopback(env: dict[str, str]) -> Iterator[tuple[int, Loopback]]:
    """Lifetime is exactly one command, including timeout or cancellation."""
    parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
    with parent, child:
        env.update(
            TEAM_CHECK_FD=str(child.fileno()),
            PYTHONPATH=os.pathsep.join(
                filter(None, (str(Path(__file__).with_name("_check")), env.get("PYTHONPATH")))
            ),
            PYTEST_PLUGINS="team_check_loopback",
        )
        broker, stop = Loopback(), threading.Event()
        thread = threading.Thread(target=broker.serve, args=(parent, stop), daemon=True)
        thread.start()
        try:
            yield child.fileno(), broker
        finally:
            stop.set()
            # Wake the reader. A check must not be able to stall teardown.
            with contextlib.suppress(OSError):
                child.send(b"", socket.MSG_DONTWAIT)
            thread.join(2)
            if thread.is_alive() or broker.failed:
                raise ArenaError("The isolated pytest socket service failed or exceeded its limit.")
