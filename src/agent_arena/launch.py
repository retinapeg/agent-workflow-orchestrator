"""Start runs from the watch page, so nothing has to be typed into a terminal.

The page sends a small JSON description of what to run. This module checks it with the same
parsers the commands use, then starts the ordinary command (``team ask``, ``team swarm`` or
``team build``) as its own process. The page then watches that run like any other.

Nothing here adds a capability the command line lacks; it only removes the typing.
"""

from __future__ import annotations

import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .agents import PROVIDERS
from .build import parse_agent
from .errors import ArenaError
from .swarm import build_tree, count_calls, describe, parse_check, parse_layers, parse_models, walk

INBOX = "_inbox"  # under the run root; holds each request's text and its launch log
MAX_TEXT_CHARS = 100_000
MODES = ("ask", "swarm", "build")


def _text(body: dict[str, Any], key: str, default: str = "") -> str:
    value = body.get(key, default)
    if not isinstance(value, str):
        raise ArenaError(f"{key} must be text")
    return value.strip()


def _words(body: dict[str, Any], key: str) -> list[str]:
    """A field given either as a list or as text split on whitespace or new lines."""
    value = body.get(key, [])
    if isinstance(value, str):
        return value.split()
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return [item.strip() for item in value if item.strip()]
    raise ArenaError(f"{key} must be a list of text")


def _lines(body: dict[str, Any], key: str) -> list[str]:
    value = body.get(key, "")
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return [line.strip() for line in str(value).splitlines() if line.strip()]


def _int(body: dict[str, Any], key: str, default: int, low: int, high: int) -> int:
    value = body.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ArenaError(f"{key} must be a whole number")
    try:
        number = int(value)
    except ValueError as exc:
        raise ArenaError(f"{key} must be a whole number") from exc
    if not low <= number <= high:
        raise ArenaError(f"{key} must be between {low} and {high}")
    return number


def plan(body: dict[str, Any]) -> dict[str, Any]:
    """What a swarm of this shape would be: its agents and the most model calls it can make."""
    layers = parse_layers(_text(body, "layers", "1"))
    models = _words(body, "models")
    root = build_tree(layers, parse_models(models[: len(layers)], len(layers)))
    rounds = _int(body, "code_rounds", 2, 0, 5) if body.get("code") else 0
    tree = [row for row in describe(root) if row["role"] != "plan"]
    return {"agents": len(walk(root)), "calls": count_calls(root, rounds), "tree": tree}


def command(root: Path, body: dict[str, Any], request: Path) -> list[str]:
    """The exact command line this request means. Raises ArenaError if it is not valid."""
    mode = _text(body, "mode")
    if mode not in MODES:
        raise ArenaError(f"mode must be one of {', '.join(MODES)}")
    argv = [sys.executable, "-m", "agent_arena", mode, str(request)]
    if mode == "ask":
        agents = _words(body, "agents")
        if not agents:
            raise ArenaError("name at least one agent, for example claude:sonnet")
        for agent in agents:
            provider, _, model = agent.partition(":")
            if provider not in PROVIDERS or (provider != "scripted" and not model):
                raise ArenaError(f"{agent!r}: write each agent as provider:model")
            argv += ["--agent", agent]
        argv += ["--parallel", str(_int(body, "parallel", 3, 1, 16))]
    elif mode == "swarm":
        shape = plan(body)
        limit = _int(body, "max_calls", 60, 1, 5000)
        if shape["calls"] > limit:
            raise ArenaError(
                f"this shape can make {shape['calls']} model calls, over the limit of {limit}. "
                "Raise the call limit to run it."
            )
        layers = _text(body, "layers", "1")
        argv += ["--layers", layers, "--models", *_words(body, "models")[: len(layers.split(","))]]
        argv += ["--parallel", str(_int(body, "parallel", 3, 1, 16)), "--max-calls", str(limit)]
        if body.get("code"):
            argv += ["--code", "--code-rounds", str(_int(body, "code_rounds", 2, 1, 5))]
        for check in _lines(body, "checks"):
            parse_check(check)
            argv += ["--check", check]
    else:
        repo = Path(_text(body, "repo")).expanduser()
        if not _text(body, "repo") or not repo.is_dir():
            raise ArenaError(f"repository folder not found: {_text(body, 'repo') or '(empty)'}")
        checks = _lines(body, "checks")
        if not checks:
            raise ArenaError("a build needs at least one check, written as name=command")
        agent = _text(body, "agent", "codex")
        parse_agent(agent, "agent")
        argv += ["--repo", str(repo), "--agent", agent]
        argv += ["--rounds", str(_int(body, "rounds", 4, 1, 20))]
        argv += ["--builders", str(_int(body, "builders", 1, 1, 16))]
        for check in checks:
            parse_check(check)
            argv += ["--check", check]
        reviewer = _text(body, "review")
        if reviewer:
            parse_agent(reviewer, "reviewer", PROVIDERS[:4])
            argv += ["--review", reviewer]
        for pattern in _words(body, "protect"):
            argv += ["--protect", pattern]
    return [*argv, "--out", str(root), "--quiet"]


def start(root: Path, body: dict[str, Any], *, settle_seconds: float = 1.5) -> dict[str, Any]:
    """Validate the request and start it. Returns once the process is running."""
    text = _text(body, "text")
    if not text:
        raise ArenaError("say what the agents should do")
    if len(text) > MAX_TEXT_CHARS:
        raise ArenaError("that request is too long")
    inbox = root / INBOX
    inbox.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    request = inbox / f"{stamp}.md"
    argv = command(root, body, request)  # validate before anything is written
    request.write_text(text + "\n", encoding="utf-8")
    log_path = inbox / f"{stamp}.log"
    with log_path.open("wb") as log:
        process = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            cwd=Path.home(),
            start_new_session=True,  # the run outlives this page and this server
        )
    deadline = time.monotonic() + settle_seconds
    while time.monotonic() < deadline and process.poll() is None:
        time.sleep(0.05)
    code = process.poll()
    if code == 2:  # the command refused its arguments: show why, there is no run to watch
        tail = log_path.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-3:]
        raise ArenaError(" ".join(tail) or "the run could not start")
    return {"started": True, "mode": _text(body, "mode"), "log": log_path.name}
