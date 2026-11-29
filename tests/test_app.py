from __future__ import annotations

import plistlib
import threading
from pathlib import Path

from agent_arena import app
from agent_arena.watch import make_server


def test_install_writes_a_runnable_bundle(tmp_path: Path) -> None:
    bundle = app.install("/opt/it's/python", tmp_path / "Applications", tmp_path / "t" / "app.log")
    script = bundle / "Contents" / "MacOS" / "Team"
    assert script.stat().st_mode & 0o111
    text = script.read_text()
    assert "-m agent_arena app" in text and "it'\\''s" in text
    info = plistlib.loads((bundle / "Contents" / "Info.plist").read_bytes())
    assert info["CFBundleExecutable"] == "Team"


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
