from __future__ import annotations

import plistlib
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from agent_arena import app
from agent_arena.errors import ArenaError
from agent_arena.watch import make_server

needs_swift = pytest.mark.skipif(
    sys.platform != "darwin" or shutil.which("swiftc") is None,
    reason="the native window is built with Apple's Swift compiler",
)


def info_of(bundle: Path) -> dict[str, object]:
    return plistlib.loads((bundle / "Contents" / "Info.plist").read_bytes())


def test_install_without_a_compiler_writes_a_launcher_that_opens_the_page(tmp_path: Path) -> None:
    bundle = app.install(
        "/opt/it's/python", tmp_path / "Applications", tmp_path / "t" / "app.log", native=False
    )
    assert bundle.name == "Agent Workflow Orchestrator.app" and not app.is_native(bundle)
    script = bundle / "Contents" / "MacOS" / app.EXECUTABLE
    assert script.stat().st_mode & 0o111
    text = script.read_text()
    assert "-m agent_arena app >&2" in text and "it'\\''s" in text  # everything to the log
    info = info_of(bundle)
    assert info["CFBundleExecutable"] == app.EXECUTABLE and info["CFBundleName"] == app.APP_NAME
    assert info["LSUIElement"] is True  # the visible thing is the browser window


def test_install_replaces_its_own_bundle_and_nothing_else(tmp_path: Path) -> None:
    folder, log = tmp_path / "Applications", tmp_path / "app.log"
    first = app.install("/usr/bin/python3", folder, log, native=False)
    (first / "Contents" / "left-over").write_text("from the earlier install")
    second = app.install("/usr/bin/python3", folder, log, native=False)
    assert second == first and not (second / "Contents" / "left-over").exists()
    # Something else that happens to have the same name is not ours to delete.
    (second / "Contents" / "Info.plist").write_bytes(
        plistlib.dumps({"CFBundleIdentifier": "com.example.other"})
    )
    with pytest.raises(ArenaError, match="not this application"):
        app.install("/usr/bin/python3", folder, log, native=False)


def test_failed_rebuild_preserves_installed_native_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = tmp_path / f"{app.APP_NAME}.app"
    contents = bundle / "Contents"
    (contents / "Resources").mkdir(parents=True)
    (contents / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": app.BUNDLE_ID}))
    previous = contents / "Resources" / "backend"
    previous.write_text("previous")
    monkeypatch.setattr(app, "build_window", lambda program: False)
    with pytest.raises(ArenaError, match="native"):
        app.install(sys.executable, tmp_path, tmp_path / "app.log")
    assert previous.read_text() == "previous"


def test_install_keeps_a_different_app_that_appears_during_compilation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = tmp_path / f"{app.APP_NAME}.app"

    def collision(*args: object) -> None:
        bundle.mkdir()
        (bundle / "private").write_text("untouched")

    monkeypatch.setattr(app, "_build_bundle", collision)
    with pytest.raises(ArenaError, match="not this application"):
        app.install(sys.executable, tmp_path, tmp_path / "app.log")
    assert (bundle / "private").read_text() == "untouched"


def test_install_restores_the_previous_bundle_on_a_failed_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "app.log"
    bundle = app.install(sys.executable, tmp_path, log, native=False)
    (bundle / "previous").write_text("intact")
    rename = Path.rename

    def fail_candidate(path: Path, dest: Path) -> Path:
        if path.name == bundle.name and path != bundle:
            raise OSError("failed swap")
        return rename(path, dest)

    monkeypatch.setattr(Path, "rename", fail_candidate)
    with pytest.raises(OSError, match="failed swap"):
        app.install(sys.executable, tmp_path, log, native=False)
    assert (bundle / "previous").read_text() == "intact"


def test_serve_gives_the_window_its_own_server_even_when_the_page_is_already_up(
    tmp_path: Path,
) -> None:
    taken = make_server(tmp_path, port=0)  # stands for `team app` open in a terminal
    threading.Thread(target=taken.serve_forever, daemon=True).start()
    command = [sys.executable, "-m", "agent_arena", "app", "--serve", "--root", str(tmp_path)]
    server = subprocess.Popen(
        [*command, "--port", str(taken.server_address[1])],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert server.stdout is not None and server.stdin is not None
        port = int(server.stdout.readline().strip().rsplit(":", 1)[1].strip("/"))
        assert port != taken.server_address[1] and app.is_ours(port)
        assert server.poll() is None  # it stays up for its window; it did not borrow the other
        server.stdin.close()
        assert server.wait(timeout=15) == 0
    finally:
        server.kill()
        server.wait()
        taken.shutdown()
        taken.server_close()


def test_launcher_carries_the_installing_shells_path_and_keeps_output_apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    odd = tmp_path / "odd place"
    odd.mkdir()
    monkeypatch.setenv("PATH", f"{odd}:relative:{tmp_path}/missing:{odd}")
    assert app.shell_path() == [str(odd)]  # folders that exist, each once
    served = app.launcher("/py", tmp_path / "app.log", "app --serve", ["/odd place/bin"])
    assert "export PATH='/odd place/bin':\"$HOME/.local/bin:/opt/homebrew/bin" in served
    # The window reads the server's output, so only errors may go to the log.
    lines = served.rstrip().splitlines()
    # Errors go to the log from the first moment; the server's own output stays for the window.
    assert lines[3].startswith(f"exec 2>> '{tmp_path}/app.log'")
    assert lines[-1] == "exec '/py' -m agent_arena app --serve"
    assert '. "$HOME/.team/env"' in served


@needs_swift
def test_install_builds_a_real_window_with_an_icon(tmp_path: Path) -> None:
    bundle = app.install(sys.executable, tmp_path / "Applications", tmp_path / "app.log")
    assert app.is_native(bundle)
    program = bundle / "Contents" / "MacOS" / app.EXECUTABLE
    assert program.read_bytes()[:4] in (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe")  # a Mach-O binary
    backend = bundle / "Contents" / "Resources" / "backend"
    assert backend.stat().st_mode & 0o111
    assert backend.read_text().rstrip().endswith("-m agent_arena app --serve")
    info = info_of(bundle)
    assert "LSUIElement" not in info  # a normal application: Dock icon, menu bar, window
    assert info["CFBundleIconFile"] == "AppIcon"
    assert info["CFBundleDocumentTypes"] == [
        {
            "CFBundleTypeName": "Project Folder",
            "CFBundleTypeRole": "Viewer",
            "LSItemContentTypes": ["public.folder"],
            "LSHandlerRank": "Alternate",
        }
    ]
    assert info["StageRevision"] == app.implementation_stamp()["revision"]
    icon = bundle / "Contents" / "Resources" / "AppIcon.icns"
    assert icon.stat().st_size > 10_000
    data = icon.read_bytes()
    assert data[:4] == b"icns" and int.from_bytes(data[4:8], "big") == len(data)
    size = subprocess.check_output(["sips", "-g", "pixelWidth", str(icon)], text=True)
    assert "pixelWidth: 1024" in size


def test_serve_says_where_the_page_is_and_stops_when_its_window_goes(tmp_path: Path) -> None:
    command = [sys.executable, "-m", "agent_arena", "app", "--serve", "--port", "0"]
    server = subprocess.Popen(
        [*command, "--root", str(tmp_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert server.stdout is not None and server.stdin is not None
        ready = server.stdout.readline().strip()
        assert ready.startswith("READY http://127.0.0.1:") and ready.endswith("/")
        port = int(ready.rsplit(":", 1)[1].strip("/"))
        assert app.is_ours(port)
        server.stdin.close()  # what the window closing looks like from here
        assert server.wait(timeout=15) == 0
        assert not app.is_ours(port)
    finally:
        server.kill()
        server.wait()


def test_window_command_needs_macos_and_a_browser(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(app.sys, "platform", "linux")
    assert app.window_command("http://127.0.0.1:1/", tmp_path) is None
    monkeypatch.setattr(app.sys, "platform", "darwin")
    assert app.window_command("http://127.0.0.1:1/", tmp_path) is None
    (tmp_path / "Google Chrome.app").mkdir()
    command = app.window_command("http://127.0.0.1:1/", tmp_path)
    assert command is not None and "--app=http://127.0.0.1:1/" in command


def test_is_ours_recognises_a_running_page(tmp_path: Path) -> None:
    httpd = make_server(tmp_path, port=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        assert app.is_ours(httpd.server_address[1])
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert not app.is_ours(httpd.server_address[1])
