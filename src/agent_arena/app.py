"""`team app`: the page as an application, started from Spotlight or the Dock with no terminal.

The page is still served from this machine to this machine only. This module only changes how
it is opened:

``team app --install``  builds *Agent Workflow Orchestrator* in ~/Applications. It is a small
                        native window (``macapp.swift``, compiled once with Apple's Command
                        Line Tools) that starts the page server and shows the page. Where the
                        Swift compiler is missing, the icon opens the page in a browser window.
``team app --serve``    what that window runs: the page server alone. It prints ``READY <url>``
                        and stops when the window that started it goes away.
``team app``            the page in a browser window of its own, from a terminal.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import plistlib
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import urllib.request
import webbrowser
from http.server import ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any

from . import detached, registry, watch
from .errors import ArenaError
from .runs import DEFAULT_PORT, DEFAULT_RUN_ROOT
from .version import implementation_stamp

APP_NAME = "Agent Workflow Orchestrator"
BUNDLE_ID = "local.agent-workflow-orchestrator"
EXECUTABLE = "AgentWorkflowOrchestrator"  # the file in Contents/MacOS; no spaces on purpose
LEGACY_NAME, LEGACY_ID = "Team", "local.team.app"  # what --install made before the rename
BROWSERS = ("Google Chrome", "Microsoft Edge", "Brave Browser", "Chromium")
TOOL_FOLDERS = ("$HOME/.local/bin", "/opt/homebrew/bin", "/usr/local/bin")  # always searched
# Standard and Retina PNG representations in a modern macOS icon family.
ICON_SIZES = {
    16: (b"icp4", b"ic11"),
    32: (b"icp5", b"ic12"),
    128: (b"ic07", b"ic13"),
    256: (b"ic08", b"ic14"),
    512: (b"ic09", b"ic10"),
}
LSREGISTER = (
    "/System/Library/Frameworks/CoreServices.framework/Frameworks/"
    "LaunchServices.framework/Support/lsregister"
)


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--root", help=f"where runs are kept (default {DEFAULT_RUN_ROOT})")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument(
        "--install", action="store_true", help=f"build {APP_NAME} in ~/Applications (macOS)"
    )
    parser.add_argument(
        "--dock", action="store_true", help="with --install: also keep the icon in the Dock"
    )
    parser.add_argument(
        "--serve", action="store_true", help="serve the page only; the application runs this"
    )


def is_ours(port: int, root: Path | None = None) -> bool:
    """Only reuse a compatible server that owns the requested run directory."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/runs", timeout=2) as reply:
            data = json.loads(reply.read())
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    return (
        data.get("app") == watch.APP_ID
        and data.get("api") == watch.API_VERSION
        and (root is None or data.get("root") == str(root))
    )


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


# --------------------------------------------------------------------------- the server alone


def _stop_with_parent(server: ThreadingHTTPServer) -> None:
    """Block until standard input closes (the window has gone), then stop serving."""
    with contextlib.suppress(OSError, ValueError):
        sys.stdin.buffer.read()
    server.shutdown()


def _parent_holds_stdin() -> bool:
    try:
        return stat.S_ISFIFO(os.fstat(sys.stdin.fileno()).st_mode)
    except (OSError, ValueError, AttributeError):
        return False


def serve(root: Path, port: int) -> int:
    """The page server behind the application's window.

    Prints ``READY <url>`` once the page can be loaded. If its standard input is a pipe, it
    stops when the pipe closes: the window holds the other end, so the server never outlives it.
    The window always gets a server of its own, even when the page is already being served
    (say by `team app` in a terminal), so that nothing else decides how long its page lives.
    """
    root.mkdir(parents=True, exist_ok=True)
    try:
        server = watch.make_server(root, port)
    except OSError:  # something else has the usual port: any free one will do
        server = watch.make_server(root, 0)
    # Local discovery only. Starting the installed app must never spend a model call.
    try:
        registry.discover(root)
    except OSError as exc:
        print(f"Model discovery could not be saved: {exc}", file=sys.stderr)
    detached.carry_on(root)
    print(f"READY http://127.0.0.1:{server.server_address[1]}/", flush=True)
    if _parent_holds_stdin():
        threading.Thread(target=_stop_with_parent, args=(server,), daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


# --------------------------------------------------------------------------- the application


def _quote(text: str) -> str:
    return "'" + text.replace("'", "'\\''") + "'"


def launcher(python: str, log: Path, command: str, path: list[str]) -> str:
    """The shell script that starts ``python -m agent_arena <command>`` with no terminal."""
    inherited = "".join(f"{_quote(folder)}:" for folder in path)
    usual = ":".join(TOOL_FOLDERS)
    # The window reads the server's standard output, so there only errors go to the log.
    output = "" if "--serve" in command else " >&2"
    return (
        "#!/bin/sh\n"
        "# Written by `team app --install`; run that again rather than editing this.\n"
        f"mkdir -p {_quote(str(log.parent))}\n"
        f"exec 2>> {_quote(str(log))}  # from here on, whatever goes wrong is in the log\n"
        "# A program started from the Dock gets a bare PATH. This is the PATH of the terminal\n"
        "# that installed the application, so runs and checks find the same tools (claude,\n"
        "# codex, python3) as they do when started from that terminal.\n"
        f'export PATH={inherited}"{usual}:$PATH"\n'
        'export LANG="${LANG:-en_US.UTF-8}"\n'
        "# Optional: put API keys for the billed providers in this file, as `export NAME=value`.\n"
        '[ -f "$HOME/.team/env" ] && . "$HOME/.team/env"\n'
        f"exec {_quote(python)} -m agent_arena {command}{output}\n"
    )


def shell_path() -> list[str]:
    """The folders on this shell's PATH that exist, in order, each once."""
    folders: dict[str, None] = {}
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if folder.startswith("/") and os.path.isdir(folder):
            folders[folder] = None
    return list(folders)


def _quietly(command: list[str], **options: Any) -> bool:
    """Run a helper program; True if it worked. Its absence is not an error."""
    try:
        done = subprocess.run(command, capture_output=True, timeout=600, check=False, **options)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def build_window(target: Path) -> bool:
    """Compile the native window. False where there is no Swift compiler or it fails."""
    compiler = shutil.which("swiftc")
    if sys.platform != "darwin" or compiler is None:
        return False
    with tempfile.TemporaryDirectory(prefix="team-app-") as scratch:
        source = Path(scratch) / "main.swift"
        source.write_bytes(resources.files("agent_arena").joinpath("macapp.swift").read_bytes())
        command = [compiler, "-O", "-swift-version", "5", "-o", str(target), str(source)]
        try:
            done = subprocess.run(
                command, capture_output=True, text=True, timeout=600, check=False, cwd=scratch
            )
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"The window could not be compiled: {exc}", file=sys.stderr)
            return False
    if done.returncode != 0:
        print("The window could not be compiled:", file=sys.stderr)
        print("\n".join(done.stderr.strip().splitlines()[-12:]), file=sys.stderr)
        return False
    return True


def make_icon(window: Path, folder: Path) -> bool:
    """Ask the compiled window to draw its icon, then pack the sizes macOS wants."""
    with tempfile.TemporaryDirectory(prefix="team-icon-") as scratch:
        drawing = Path(scratch) / "icon.png"
        iconset = Path(scratch) / "AppIcon.iconset"
        iconset.mkdir()
        if not _quietly([str(window), "--icon", str(drawing)]):
            return False
        representations = []
        for points, tags in ICON_SIZES.items():
            for tag, suffix, scale in zip(tags, ("", "@2x"), (1, 2), strict=True):
                size = points * scale
                out = iconset / f"icon_{points}x{points}{suffix}.png"
                if not _quietly(
                    ["sips", "-z", str(size), str(size), str(drawing), "--out", str(out)]
                ):
                    return False
                representations.append((tag, size, out))
        packed = folder / "AppIcon.icns"
        if _quietly(["iconutil", "-c", "icns", str(iconset), "-o", str(packed)]):
            return True
        # Some macOS hosts reject the iconset even when all ten PNGs are valid.
        # ICNS wraps each PNG in a four-byte tag and a big-endian inclusive length.
        body = bytearray()
        for tag, size, path in representations:
            data = path.read_bytes()
            if not data.startswith(b"\x89PNG\r\n\x1a\n") or data[16:24] != struct.pack(
                ">II", size, size
            ):
                return False
            body.extend(struct.pack(">4sI", tag, len(data) + 8))
            body.extend(data)
        packed.write_bytes(struct.pack(">4sI", b"icns", len(body) + 8) + body)
        return True


def _bundle_id(bundle: Path) -> str | None:
    try:
        info = plistlib.loads((bundle / "Contents" / "Info.plist").read_bytes())
    except (OSError, plistlib.InvalidFileException, ValueError):
        return None
    return str(info.get("CFBundleIdentifier")) if isinstance(info, dict) else None


def install(python: str, folder: Path, log: Path, *, native: bool = True) -> Path:
    """Build the application in ``folder``, replacing a copy this command made earlier."""
    bundle = folder / f"{APP_NAME}.app"

    def installed_copy() -> tuple[int, int] | None:
        if bundle.is_symlink() or (bundle.exists() and _bundle_id(bundle) != BUNDLE_ID):
            raise ArenaError(f"{bundle} exists and is not this application; move it away first")
        if not bundle.exists():
            return None
        info = bundle.stat()
        return info.st_dev, info.st_ino

    original = installed_copy()
    folder.mkdir(parents=True, exist_ok=True)
    # Build and sign before moving the installed app. A failed rebuild must
    # never replace a working native window with a browser launcher.
    with tempfile.TemporaryDirectory(dir=folder, prefix=".stage-install-") as scratch:
        candidate = Path(scratch) / bundle.name
        _build_bundle(candidate, python, log, native)
        if installed_copy() != original:
            raise ArenaError("The installed application changed during the build. Try again.")
        if native and is_native(bundle) and not is_native(candidate):
            raise ArenaError("Could not rebuild the native app. The installed copy is unchanged.")
        if original is None:
            candidate.rename(bundle)
            return bundle
        # Keep the previous copy outside automatic cleanup until the swap succeeds.
        backup = Path(tempfile.mkdtemp(dir=folder, prefix=".stage-previous-"))
        previous = backup / "previous"
        try:
            bundle.rename(previous)
            candidate.rename(bundle)
        except BaseException:
            if previous.exists() and not bundle.exists():
                previous.rename(bundle)
            raise
        finally:
            if not previous.exists():
                backup.rmdir()
        shutil.rmtree(backup)
    return bundle


def _build_bundle(bundle: Path, python: str, log: Path, native: bool) -> None:
    macos, extras = bundle / "Contents" / "MacOS", bundle / "Contents" / "Resources"
    macos.mkdir(parents=True)
    extras.mkdir()
    program = macos / EXECUTABLE
    plist = bundle / "Contents" / "Info.plist"
    info: dict[str, Any] = {
        "CFBundleName": APP_NAME,
        "CFBundleDisplayName": APP_NAME,
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleExecutable": EXECUTABLE,
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": "1.0",
        "CFBundleVersion": "1",
        "NSHighResolutionCapable": True,
        "LSApplicationCategoryType": "public.app-category.developer-tools",
        # The page is plain http on this machine's own address; allow exactly that.
        "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
    }
    folders = shell_path()
    if native and build_window(program):
        info["StageRevision"] = implementation_stamp()["revision"]
        info["CFBundleDocumentTypes"] = [
            {
                "CFBundleTypeName": "Project Folder",
                "CFBundleTypeRole": "Viewer",
                "LSItemContentTypes": ["public.folder"],
                "LSHandlerRank": "Alternate",
            }
        ]
        info["NSDesktopFolderUsageDescription"] = "Open your selected Desktop project folder."
        backend = extras / "backend"
        backend.write_text(launcher(python, log, "app --serve", folders), encoding="utf-8")
        backend.chmod(0o755)
        if make_icon(program, extras):
            info["CFBundleIconFile"] = "AppIcon"
    else:  # no Swift compiler: the icon opens the page in a browser window instead
        program.write_text(launcher(python, log, "app", folders), encoding="utf-8")
        program.chmod(0o755)
        info["LSUIElement"] = True  # the visible thing is the browser window, not this helper
    plist.write_bytes(plistlib.dumps(info))
    _quietly(["codesign", "--force", "--sign", "-", str(bundle)])  # ad hoc; tidy, not required


def is_native(bundle: Path) -> bool:
    return (bundle / "Contents" / "Resources" / "backend").is_file()


def register(bundle: Path) -> None:
    """Tell macOS the application is there now, rather than when it next looks."""
    _quietly([LSREGISTER, "-f", str(bundle)])  # Launch Services: the Dock, Finder, `open -a`
    _quietly(["mdimport", str(bundle)])  # Spotlight


def pin_to_dock(bundle: Path) -> bool:
    """Keep the icon in the Dock: the same as dragging it there. Restarts the Dock."""
    try:
        shown = subprocess.run(
            ["defaults", "read", "com.apple.dock", "persistent-apps"],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    if bundle.name in shown or bundle.name.replace(" ", "%20") in shown:
        return True  # already there
    path = str(bundle).replace("&", "&amp;").replace("<", "&lt;")
    tile = (
        "<dict><key>tile-data</key><dict><key>file-data</key><dict>"
        f"<key>_CFURLString</key><string>{path}</string>"
        "<key>_CFURLStringType</key><integer>0</integer>"
        "</dict></dict></dict>"
    )
    added = _quietly(["defaults", "write", "com.apple.dock", "persistent-apps", "-array-add", tile])
    return added and _quietly(["killall", "Dock"])


def run(args: argparse.Namespace) -> int:
    root = Path(args.root or DEFAULT_RUN_ROOT).expanduser().resolve()
    if args.install:
        if sys.platform != "darwin":
            raise ArenaError("--install makes a macOS application; on this system run `team app`")
        home = Path.home()
        bundle = install(sys.executable, home / "Applications", home / ".team" / "app.log")
        register(bundle)
        print(f"Installed {bundle}")
        if not is_native(bundle):
            print("No Swift compiler was found, so its icon opens the page in a browser window.")
            print("For a window of its own: xcode-select --install, then run this again.")
        print(f'Open it from Spotlight (type "{APP_NAME}") or from Applications in your home.')
        if args.dock:
            print("Added to the Dock." if pin_to_dock(bundle) else "Could not add it to the Dock.")
        legacy = home / "Applications" / f"{LEGACY_NAME}.app"
        if _bundle_id(legacy) == LEGACY_ID:
            print(f"The earlier {LEGACY_NAME} icon is still at {legacy} and can be deleted.")
        return 0
    if args.serve:
        return serve(root, args.port)
    if args.port and is_ours(args.port, root):
        open_window(f"http://127.0.0.1:{args.port}/")
        return 0
    root.mkdir(parents=True, exist_ok=True)
    try:
        server = watch.make_server(root, args.port)
    except OSError as exc:
        raise ArenaError(
            f"cannot listen on port {args.port}: {exc.strerror or exc}. If an older copy of "
            "this page is still open, close it and try again."
        ) from exc
    detached.carry_on(root)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"{APP_NAME} is running at {url}   (Ctrl-C to close)")
    open_window(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        server.server_close()
    return 0
