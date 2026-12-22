"""Real test processes and private fixtures only. Never contact an external host."""

from __future__ import annotations

import shutil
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
@pytest.mark.parametrize("options", [(), ("-I",)])
def test_parent_configuration_cannot_hide_failing_tests(
    tmp_path: Path, options: tuple[str, ...]
) -> None:
    # A custom run folder may live inside an unrelated project. Keep its
    # discovery flags, hooks and cache out of our approved test command.
    parent = tmp_path / "other project"
    place = parent / "runs" / "sample" / "verification"
    tests = place / "contract"
    tests.mkdir(parents=True)
    (parent / "pytest.ini").write_text("[pytest]\naddopts = -k keep\n")
    (tests / "test_pair.py").write_text(
        "def test_keep(): pass\ndef test_required(): assert False\n"
    )
    check = job(place, *options).checks[0]
    observed = build._observe(check, place, ProcessRunner(), True, "", 20)
    assert observed.status == "FAIL" and not observed.blocked, observed
    assert (observed.passed, observed.failed, observed.excluded) == (1, 1, 0)
    assert "test_required" in observed.output and "PytestCacheWarning" not in observed.output

    # Project-local settings and hooks must still be read.
    (parent / "conftest.py").write_text("raise AssertionError('unrelated hook')\n")
    (place / "pytest.ini").write_text("[pytest]\ntestpaths = contract\n")
    (place / "test_excluded.py").write_text("def test_excluded(): assert False\n")
    (place / "conftest.py").write_text("import pytest\n@pytest.fixture\ndef expected(): return 1\n")
    (tests / "test_local.py").write_text("def test_local(expected): assert expected == 1\n")
    observed = build._observe(check, place, ProcessRunner(), True, "", 20)
    assert (observed.passed, observed.failed, observed.excluded) == (2, 1, 0)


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
    (place / "src").mkdir()
    (place / "test_flags.py").write_text("""
import os, socket, sys, pytest

def test_flags():
    assert sys.flags.ignore_environment and "PYTHONPATH" not in os.environ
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


@darwin
@pytest.mark.parametrize("runner", ["pytest", "unittest", "module", "inline", "script"])
def test_editable_venv_tests_the_checked_src_tree_even_after_a_rename(
    tmp_path: Path, runner: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An editable install must not silently load unchanged code from the user's checkout."""
    import venv

    from .conftest import git

    repo = tmp_path / "project with spaces"
    src = repo / "src"
    src.mkdir(parents=True)
    git(repo, "init", "-q")
    (repo / "pytest.ini").write_text("[pytest]\n")
    (repo / "test_app.py").write_text("""
import os
import unittest
from pathlib import Path
import widget_fixture

class App(unittest.TestCase):
    def test_widget(self):
        self.assertEqual(Path(widget_fixture.__file__).parent, Path.cwd() / "src")
        self.assertEqual(os.environ.get("PYTHONPATH"), str(Path.cwd() / "src"))
        self.assertNotIn("TEAM_CHECK_FD", os.environ)
        self.assertNotIn("PYTEST_PLUGINS", os.environ)
        self.assertEqual(widget_fixture.value, 7)
""")
    smoke = """
import os
import socket
import widget_fixture
assert "TEAM_CHECK_FD" not in os.environ and "PYTEST_PLUGINS" not in os.environ
with socket.socket() as server:
    try:
        server.bind(("127.0.0.1", 0))
    except PermissionError:
        pass
    else:
        raise AssertionError("non-pytest command received loopback access")
assert widget_fixture.value == 7, f"{widget_fixture.value} != 7"
"""
    (src / "smoke_fixture.py").write_text(smoke)
    (repo / "smoke.py").write_text(smoke)
    module = src / "widget_fixture.py"
    module.write_text("value = 7\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "original")
    base = git(repo, "rev-parse", "HEAD")
    module.write_text("value = 8\n")
    git(repo, "commit", "-qam", "candidate")
    changed = git(repo, "rev-parse", "HEAD")
    git(repo, "mv", "src/widget_fixture.py", "src/renamed.py")
    git(repo, "commit", "-qm", "moved module")
    renamed = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "--detach", "-q", base)

    # A local .pth models an editable install without pip, a network or third-party changes.
    env = repo / ".venv"
    venv.EnvBuilder(symlinks=True).create(env)
    site = next(env.glob("lib/python*/site-packages"))
    (site / "fixture.pth").write_text(f"{src}\n{Path(pytest.__file__).parents[1]}\n")
    args = {
        "module": ("-m", "smoke_fixture"),
        "inline": ("-c", smoke),
        "script": ("smoke.py",),
    }.get(runner, ("-m", runner, "-q"))
    command = (str(env / "bin" / "python"), *args)
    check = build.CheckSpec("tests", command)
    home = tmp_path / "private"
    monkeypatch.setenv("HOME", str(home))
    work = home / ".team" / "runs" / "example" / "work"
    git(repo, "worktree", "add", "--detach", "-q", str(work), base)
    with EventLog(work.parent / "events.jsonl") as log:
        baseline = build.capture_baseline(
            [check], work, base, ProcessRunner(), log, sandbox=True, timeout=20, repo=repo
        )
    assert baseline["tests"]["status"] == "PASS", baseline
    task = build.BuildJob(repo, "", ("scripted", "fixture"), (check,), baseline=baseline)
    for revision, failure in ((changed, "8 != 7"), (renamed, "ModuleNotFoundError")):
        ((result, output),) = build.run_build_checks(
            task, work, None, ProcessRunner(), 1, revision=revision, base=base
        )
        assert result.status == "FAIL" and failure in output, output
        assert result.evidence["baseline"]["status"] == "PASS"
    assert not work.with_name("verification").exists()
    assert module.read_text() == "value = 7\n"


@darwin
def test_flat_editable_install_cannot_supply_a_missing_module_or_shadow_a_script_import(
    tmp_path: Path,
) -> None:
    import venv

    project = tmp_path / "original project"
    candidate = tmp_path / "candidate"
    env = project / ".venv"
    venv.EnvBuilder(symlinks=True).create(env)
    site = next(env.glob("lib/python*/site-packages"))
    (site / "editable.pth").write_text(f"{project}\n")
    (project / "widget_fixture.py").write_text("value = 7\n")
    (candidate / "tools").mkdir(parents=True)
    (candidate / "tools/smoke.py").write_text("""
import shutil
import sys
from pathlib import Path
import widget_fixture
assert Path(sys.path[0]) == Path.cwd() / "tools"
assert widget_fixture.value == 8, widget_fixture.__file__
""")

    def check(*args: str) -> tuple[str, str]:
        spec = build.CheckSpec("smoke", (str(env / "bin/python"), *args))
        seen = build._observe(spec, candidate, ProcessRunner(), True, "", 10, project)
        return seen.status, seen.output

    isolated = "import os; assert 'PYTHONPATH' not in os.environ; import widget_fixture"
    for args in (
        ("-m", "widget_fixture"),
        ("-c", "import widget_fixture"),
        ("-I", "-c", isolated),
        ("-E", "-c", isolated),
    ):
        status, output = check(*args)
        assert status == "FAIL" and "widget_fixture" in output, output
    (candidate / "widget_fixture.py").write_text("value = 8\n")
    status, output = check("tools/smoke.py")
    assert status == "PASS", output


@darwin
@pytest.mark.parametrize("runner", ["pytest", "unittest"])
def test_missing_dependency_in_multiple_test_modules_stops_baseline(
    tmp_path: Path, runner: str
) -> None:
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    for module in ("api", "worker"):
        (tmp_path / f"test_{module}.py").write_text("import missing_fixture_dependency\n")
    check = build.CheckSpec("tests", (sys.executable, "-m", runner, "-q"))
    with EventLog(tmp_path / "events.jsonl") as log:
        records = build.capture_baseline(
            [check], tmp_path, "", ProcessRunner(), log, sandbox=True, timeout=20, repo=tmp_path
        )
    assert "missing_fixture_dependency" in build.baseline_blocker(records), records


@darwin
@pytest.mark.parametrize(
    ("command", "blocked"),
    [("missing_fixture_tool", True), ("./no_execute_bit", True), ("exit 127", False)],
)
def test_missing_test_executables_block_before_building(
    tmp_path: Path, command: str, blocked: bool
) -> None:
    (tmp_path / "no_execute_bit").write_text("#!/bin/sh\n")
    check = build.CheckSpec("tests", ("/bin/sh", "-c", command))
    with EventLog(tmp_path / "events.jsonl") as log:
        records = build.capture_baseline(
            [check], tmp_path, "", ProcessRunner(), log, sandbox=True, timeout=20, repo=tmp_path
        )
    assert bool(build.baseline_blocker(records)) == blocked, records


@pytest.mark.parametrize(
    "args", [("-m", "pytest"), ("-m", "unittest"), ("-m", "app"), ("-c", "pass"), ("smoke.py",)]
)
def test_adding_src_to_the_test_path_cannot_change_interpreter_startup(
    args: tuple[str, ...],
) -> None:
    checks = (build.CheckSpec("tests", (sys.executable, *args)),)
    for name in ("src/sitecustomize.py", "SRC/USERCUSTOMIZE.PYC", "src/usercustomize/__init__.py"):
        assert build._test_file(name, checks, added=True)
        assert build._test_file(name.partition("/")[2], checks, added=True)
    assert not build._test_file("src/app/sitecustomize.py", checks, added=True)


@pytest.mark.parametrize("args", [("-m", "app.smoke"), ("-Bmapp.smoke",)])
def test_named_smoke_entry_is_protected_without_freezing_its_imports(args: tuple[str, ...]) -> None:
    checks = (build.CheckSpec("smoke", (sys.executable, *args)),)
    for base in ("", "src/"):
        for entry in ("app/smoke.py", "app/smoke/__main__.py"):
            assert build._test_file(base + entry, checks)
        assert not build._test_file(base + "app/core.py", checks)
    assert not build._test_file(
        "src/app/smoke.py",
        (build.CheckSpec("smoke", (sys.executable, "script.py", "-m", "app.smoke")),),
    )


@pytest.mark.parametrize("flag", ["-I", "-E", "-BE", "-Is"])
def test_isolated_smoke_command_does_not_inherit_candidate_path(tmp_path: Path, flag: str) -> None:
    (tmp_path / "src").mkdir()
    command = build.CheckSpec("smoke", (sys.executable, flag, "-c", "pass"))
    env: dict[str, str] = {}
    build._python_sources(command, tmp_path, tmp_path, env)
    assert "PYTHONPATH" not in env


@darwin
@pytest.mark.parametrize("runner", ["pytest", "unittest"])
def test_a_mixed_suite_names_only_what_the_sandbox_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: str
) -> None:
    home, project = tmp_path / "home", tmp_path / "project"
    home.mkdir()
    project.mkdir()
    monkeypatch.setenv("HOME", str(home))
    (project / "test_app.py").write_text("""
import os, socket, tempfile, unittest
from pathlib import Path

class App(unittest.TestCase):
    def test_file_mode(self):
        path = Path(tempfile.mkdtemp()) / "notes"
        path.write_text("x")
        path.chmod(0)
        path.read_text()
    def test_lookup(self):
        socket.getaddrinfo("service.invalid", 80)
    def test_raised_by_hand(self):
        raise PermissionError(1, "Operation not permitted", "/etc/hosts")
    def test_remove_folder(self):
        os.remove(tempfile.mkdtemp())
    def test_save(self):
        (Path.home() / ".notes-app").mkdir()
    def test_serve(self):
        with socket.socket() as server:
            server.bind(("127.0.0.1", 48123))
    def test_sum(self):
        self.assertEqual(1, 2)
""")
    check = build.CheckSpec("tests", (sys.executable, "-m", runner, "-q"))
    seen = build._observe(check, project, ProcessRunner(), True, "", 20)
    lookup, save, serve = (
        ("App." if runner == "pytest" else "") + name
        for name in ("test_lookup", "test_save", "test_serve")
    )
    assert seen.issue == (
        f"the check sandbox blocked access to the network ({lookup} and {serve}) and "
        f"~/.notes-app ({save}), while 4 other tests failed for another reason"
    ), seen.output
    assert not (home / ".notes-app").exists()


@darwin
@pytest.mark.parametrize(
    ("body", "issue"),
    [
        (
            "subprocess.run(['ps'], check=True)",
            "the check sandbox blocked access to the program ps (test_it)",
        ),
        (
            "subprocess.run(['/bin/ps'], check=True)",
            "the check sandbox blocked access to /bin/ps (test_it)",
        ),
        # A file that this user may not read is not the sandbox's doing, nor the code's.
        (
            "open('/etc/master.passwd').read()",
            "access was denied to /etc/master.passwd (test_it)",
        ),
        ("assert str(1) == 'rm: /etc/hosts: Operation not permitted'", ""),
    ],
)
def test_one_refusal_is_named_and_a_quoted_one_is_not(
    tmp_path: Path, body: str, issue: str
) -> None:
    (tmp_path / "test_app.py").write_text(f"import subprocess\ndef test_it():\n    {body}\n")
    seen = build._observe(job(tmp_path).checks[0], tmp_path, ProcessRunner(), True, "", 20)
    assert (seen.status, seen.issue) == ("FAIL", issue), seen.output


@darwin
@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node")
def test_a_mixed_node_suite_names_only_what_the_sandbox_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Servers in JavaScript tests always need a port, and the sandbox gives them none."""
    home, project = tmp_path / "home", tmp_path / "project"
    home.mkdir()
    project.mkdir()
    monkeypatch.setenv("HOME", str(home))
    (project / "app.test.mjs").write_text("""
import { test } from "node:test";
import assert from "node:assert";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
const notes = os.homedir() + "/.notes-app";
test("serves", () => new Promise((done, fail) =>
  http.createServer().on("error", fail).listen(0, "127.0.0.1", done)));
test("saves", () => fs.mkdirSync(notes));
test("looks up", () => fetch("http://service.invalid/"));
test("logs a refusal and adds", () => {
  try { fs.mkdirSync(notes); } catch (error) { console.error(error); }
  assert.equal(1, 2);
});
test("removes a folder", () => fs.unlinkSync(fs.mkdtempSync(os.tmpdir() + "/x")));
test("passes", () => {});
""")
    node = str(shutil.which("node"))
    seen = build._observe(
        build.CheckSpec("tests", (node, "--test")), project, ProcessRunner(), True, "", 40
    )
    assert seen.issue == (
        "the check sandbox blocked access to the network (serves and looks up) and "
        "~/.notes-app (saves), while 2 other tests failed for another reason"
    ), seen.output
    assert not (home / ".notes-app").exists()
