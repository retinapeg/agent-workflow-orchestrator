"""`team app`: the page in its own window, and an icon to start it without a terminal.

The page is still served from this machine to this machine only. This module only changes how
it is opened: in a window of its own with no tabs or address bar, and, after
``team app --install``, from an icon in ~/Applications.
"""

from __future__ import annotations

import argparse
import json
import plistlib
import subprocess
import sys
import urllib.request
import webbrowser
from pathlib import Path

from . import watch
from .errors import ArenaError
from .runs import DEFAULT_RUN_ROOT

APP_NAME = "Team"
BROWSERS = ("Google Chrome", "Microsoft Edge", "Brave Browser", "Chromium")


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--root", help=f"where runs are kept (default {DEFAULT_RUN_ROOT})")
    parser.add_argument("--port", type=int, default=watch.DEFAULT_PORT)
    parser.add_argument(
        "--install", action="store_true", help="add a Team icon to ~/Applications (macOS)"
    )


def is_ours(port: int) -> bool:
    """Is this tool's page already being served on that port?"""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/runs", timeout=2) as reply:
            return "runs" in json.loads(reply.read())
    except (OSError, ValueError):
        return False


def window_command(url: str, applications: Path = Path("/Applications")) -> list[str] | None:
    """The command that opens ``url`` in a window of its own, if a suitable browser is there."""
    if sys.platform != "darwin":
        return None
    for name in BROWSERS:
        if (applications / f"{name}.app").exists():
            return ["open", "-na", name, "--args", f"--app={url}", "--new-window"]
    return None


def open_window(url: str) -> None:
    command = window_command(url)
    if command is None or subprocess.run(command, check=False).returncode != 0:
        webbrowser.open(url)


def install(python: str, folder: Path, log: Path) -> Path:
    """Write a small application that starts `team app` with no terminal."""
    bundle = folder / f"{APP_NAME}.app"
    macos = bundle / "Contents" / "MacOS"
    macos.mkdir(parents=True, exist_ok=True)
    script = macos / APP_NAME
    quoted = python.replace("'", "'\\''")
    script.write_text(
        "#!/bin/sh\n"
        f"mkdir -p '{log.parent}'\n"
        'export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"\n'
        f"exec '{quoted}' -m agent_arena app >> '{log}' 2>&1\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    info = {
        "CFBundleName": APP_NAME,
        "CFBundleDisplayName": APP_NAME,
        "CFBundleIdentifier": "local.team.app",
        "CFBundleExecutable": APP_NAME,
        "CFBundlePackageType": "APPL",
        "CFBundleVersion": "1",
        "LSUIElement": True,  # the visible thing is the window, not this helper
    }
    (bundle / "Contents" / "Info.plist").write_bytes(plistlib.dumps(info))
    return bundle


def run(args: argparse.Namespace) -> int:
    if args.install:
        if sys.platform != "darwin":
            raise ArenaError("--install makes a macOS application; on this system run `team app`")
        home = Path.home()
        bundle = install(sys.executable, home / "Applications", home / ".team" / "app.log")
        print(f"Installed {bundle}")
        print("Open it from Spotlight (type Team) or Finder > Applications in your home folder.")
        return 0
    url = f"http://127.0.0.1:{args.port}/"
    if is_ours(args.port):  # already running: just bring up a window
        open_window(url)
        return 0
    root = Path(args.root or DEFAULT_RUN_ROOT).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    try:
        server = watch.make_server(root, args.port)
    except OSError as exc:
        raise ArenaError(f"cannot listen on port {args.port}: {exc.strerror or exc}") from exc
    print(f"Team is running at {url}   (Ctrl-C to close)")
    open_window(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        server.server_close()
    return 0
