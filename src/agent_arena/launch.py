"""Start runs from the watch page, so nothing has to be typed into a terminal.

The page sends a small JSON description of what to run. This module checks it with the same
parsers the commands use, then starts the command as its own process. Overnight workflows
have a supervisor that can carry on an interrupted worker from its checkpoint.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .agents import PROVIDERS
from .ask import earlier_sessions
from .build import EFFORTS, approval, parse_agent, parse_agents, parse_efforts
from .errors import ArenaError
from .events import being_written
from .runs import EVENTS_FILE, sign_of_life
from .swarm import build_tree, count_calls, describe, parse_check, parse_layers, parse_models, walk
from .workflow import LIMIT_RANGES, validate

INBOX = "_inbox"  # under the run root; holds each request's text and its launch log
MAX_TEXT_CHARS = 100_000
MODES = ("ask", "swarm", "build", "flow")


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


def _models(body: dict[str, Any], key: str, default: str = "") -> str:
    """One model or several, as the commands take them: separated by commas."""
    value = body.get(key, default)
    if isinstance(value, list):
        value = ",".join(str(item) for item in value)
    if not isinstance(value, str):
        raise ArenaError(f"{key} must be text")
    return ",".join(part.strip() for part in value.replace(" ", ",").split(",") if part.strip())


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
    rounds = _int(body, "code_rounds", 2, 1, 5) if body.get("code") else 0
    protocol = _text(body, "protocol", "divide")
    calls = count_calls(root, rounds, protocol=protocol)
    tree = [row for row in describe(root, protocol=protocol) if row["role"] != "plan"]
    return {"agents": len(walk(root)), "calls": calls, "tree": tree, "protocol": protocol}


def flow_spec(body: dict[str, Any]) -> dict[str, Any]:
    """The workflow a request carries, with what was asked and where filled in, and checked."""
    spec = body.get("spec")
    if not isinstance(spec, dict):
        raise ArenaError("a workflow request carries the workflow itself, as spec")
    text = _text(body, "text")
    if "research" in spec and (
        not body.get("revision") or text != spec.get("task") or body.get("cwd")
    ):
        raise ArenaError("Preview this Research session before starting it.")
    filled = {**spec, "task": text}
    repo = _text(body, "repo")
    if repo:
        if not Path(repo).expanduser().is_dir():
            raise ArenaError(f"repository folder not found: {repo}")
        filled["repo"] = str(Path(repo).expanduser())
    checked_spec = validate(filled).spec
    from . import intent

    intent.assert_no_workflow_conflicts(checked_spec, text)
    return checked_spec


def _flow_command(spec: dict[str, Any]) -> list[str]:
    if spec.get("overnight") is True:
        return [sys.executable, "-P", "-m", "agent_arena.detached"]
    return [sys.executable, "-m", "agent_arena", "flow"]


def command(root: Path, body: dict[str, Any], request: Path) -> list[str]:
    """The exact command line this request means. Raises ArenaError if it is not valid."""
    mode = _text(body, "mode")
    if mode not in MODES:
        raise ArenaError(f"mode must be one of {', '.join(MODES)}")
    if mode == "flow":  # the workflow is written beside the request's text (see ``prepare``)
        spec = flow_spec(body)
        if "research" in spec:
            from . import research

            research.check_models(root, spec["research"])
        spec_file = str(request.with_suffix(".json"))
        now = ["--on-battery"] if spec.get("overnight") and body.get("on_battery") is True else []
        return [*_flow_command(spec), spec_file, *now, "--out", str(root), "--quiet"]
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
        folder = _text(body, "cwd")
        if folder:
            if not body.get("revision"):
                raise ArenaError("Stale start request: preview the question and folder again.")
            if not Path(folder).expanduser().is_dir():
                raise ArenaError(f"folder not found: {folder}")
            argv += ["--cwd", str(Path(folder).expanduser())]
        earlier = _text(body, "continue")
        if body.get("continue") or body.get("continuation_digest"):
            if not earlier or not body.get("revision"):
                raise ArenaError("Stale conversation. Preview the follow-up again.")
            prior = earlier_sessions(root, earlier, folder)
            if prior.digest_for(agents) != body.get("continuation_digest"):
                raise ArenaError("Stale conversation. Preview the follow-up again.")
            argv += ["--continue", earlier]
    elif mode == "swarm":
        if body.get("limits") or "usd" in body:
            raise ArenaError("Use an Advanced workflow to enforce spending or time limits.")
        shape = plan(body)
        limit = _int(body, "max_calls", 60, 1, 5000)
        if shape["calls"] > limit:
            raise ArenaError(
                f"this shape can make {shape['calls']} model calls, over the limit of {limit}. "
                "Raise the call limit to run it."
            )
        layers = _text(body, "layers", "1")
        argv += ["--layers", layers, "--models", *_words(body, "models")[: len(layers.split(","))]]
        argv += ["--protocol", shape["protocol"]]
        argv += ["--parallel", str(_int(body, "parallel", 3, 1, 16)), "--max-calls", str(limit)]
        if body.get("code"):
            argv += ["--code", "--code-rounds", str(_int(body, "code_rounds", 2, 1, 5))]
        for check in _lines(body, "checks"):
            parse_check(check)
            argv += ["--check", check]
    else:
        if any(
            k in body
            for k in ("limits", "calls", "max_calls", "minutes", "usd", "retries", "cycles")
        ):
            raise ArenaError("Build limits require a checked engineering workflow.")
        repo = Path(_text(body, "repo")).expanduser()
        if not _text(body, "repo") or not repo.is_dir():
            raise ArenaError(f"repository folder not found: {_text(body, 'repo') or '(empty)'}")
        checks = _lines(body, "checks")
        if not checks:
            raise ArenaError("a build needs at least one check, written as name=command")
        agent = _models(body, "agent", "codex")  # several: the builders take them in turn
        if not parse_agents(agent, "agent"):
            raise ArenaError("name the model that builds, for example codex:gpt-6.2-astra")
        argv += ["--repo", str(repo), "--agent", agent]
        argv += ["--rounds", str(_int(body, "rounds", 4, 1, 20))]
        argv += ["--builders", str(_int(body, "builders", 1, 1, 16))]
        for check in checks:
            parse_check(check)
            argv += ["--check", check]
        planner = _text(body, "plan")
        if planner:
            parse_agent(planner, "planner", PROVIDERS[:4])
            argv += ["--plan", planner]
        reviewer = _models(body, "review")
        if reviewer:
            parse_agents(reviewer, "reviewer", PROVIDERS[:4])
            argv += ["--review", reviewer]
        for pattern in _words(body, "protect"):
            argv += ["--protect", pattern]
        seats = body.get("efforts") or {}
        if not isinstance(seats, dict):
            raise ArenaError("efforts must name a seat for each level, for example plan: high")
        for seat, level in parse_efforts(seats, "efforts"):
            argv += ["--effort-for", f"{seat}={level}"]
    effort = _text(body, "effort")
    if effort:
        if effort not in EFFORTS:
            raise ArenaError(f"effort must be one of {', '.join(EFFORTS)}")
        argv += ["--effort", effort]
    return [*argv, "--out", str(root), "--quiet"]


def build_settings(body: dict[str, Any]) -> dict[str, Any]:
    """What a build request chose for its project, in the form the project list keeps."""
    return {
        "checks": _lines(body, "checks"),
        "agent": _models(body, "agent"),
        "review": _models(body, "review"),
        "protect": " ".join(_words(body, "protect")),
    }


def _validated(root: Path, body: dict[str, Any], request: Path) -> tuple[list[str], dict[str, Any]]:
    text = _text(body, "text")
    if not text:
        raise ArenaError("say what the agents should do")
    if len(text) > MAX_TEXT_CHARS:
        raise ArenaError("that request is too long")
    from . import intent

    return command(root, body, request), intent.verify_bound_request(body)


def check(root: Path, body: dict[str, Any]) -> str:
    """Raise ArenaError unless this request could be started. Returns its text."""
    _, validated = _validated(root, body, root / INBOX / "request.md")
    return str(validated["text"])


def prepare(root: Path, body: dict[str, Any]) -> tuple[list[str], Path]:
    """Check the request and write its text down. Returns its command and its launch log."""
    inbox = root / INBOX
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    request = inbox / f"{stamp}.md"
    argv, validated = _validated(root, body, request)
    text = str(validated["text"])
    spec = flow_spec(body) if body.get("mode") == "flow" else None
    if spec or body.get("mode") == "build":
        digest = approval(spec or text, validated["repo_head"], validated["destination"])
        argv += ["--approved", digest]
    elif validated["mode"] == "ask" and (
        validated.get("cwd") or validated.get("continuation_digest")
    ):
        content = [
            text,
            validated.get("continuation_digest"),
            _words(body, "agents"),
            _text(body, "effort"),
        ]
        argv += ["--approved", approval(content, validated["repo_head"], validated["destination"])]
    inbox.mkdir(parents=True, exist_ok=True)
    request.write_text(text + "\n", encoding="utf-8")
    if spec:
        workflow = json.dumps(spec, indent=1) + "\n"
        request.with_suffix(".json").write_text(workflow, encoding="utf-8")
    return argv, inbox / f"{stamp}.log"


def spawn(argv: list[str], log_path: Path) -> subprocess.Popen[bytes]:
    """Start the command as a process of its own, so it outlives this page and this server."""
    with log_path.open("wb") as log:
        return subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            cwd=Path.home(),
            start_new_session=True,
        )


def log_tail(log_path: Path, lines: int = 3) -> str:
    """The last few lines a command printed: why it refused to start, when it did."""
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return " ".join(text.strip().splitlines()[-lines:])


def start(root: Path, body: dict[str, Any], *, settle_seconds: float = 1.5) -> dict[str, Any]:
    """Validate the request and start it. Returns once the process is running."""
    argv, log_path = prepare(root, body)
    process = spawn(argv, log_path)
    deadline = time.monotonic() + settle_seconds
    while time.monotonic() < deadline and process.poll() is None:
        time.sleep(0.05)
    code = process.poll()
    if code == 2:  # the command refused its arguments: show why, there is no run
        raise ArenaError(log_tail(log_path) or "the run could not start")
    return {
        "started": True,
        "mode": _text(body, "mode"),
        "log": log_path.name,
        "pid": process.pid,  # the run's `run_started` event carries the same number
        "exit": code,  # None while it is still going
    }


def resume(
    root: Path, run_dir: Path, limits: dict[str, Any] | None = None, *, settle_seconds: float = 1.5
) -> dict[str, Any]:
    """Carry on a workflow run that stopped, was killed, failed or ran out of budget.

    ``limits`` replaces the run's own, which is how one that ran out is given more.
    """
    if not (run_dir / "state.json").is_file():
        raise ArenaError("only a workflow keeps its place; this run cannot be carried on")
    if being_written(run_dir / EVENTS_FILE):
        raise ArenaError("this run is still going")
    saved = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
    if not isinstance(saved, dict) or not isinstance(saved.get("spec"), dict):
        raise ArenaError("the workflow checkpoint has no specification")
    from . import ending, flow, intent

    validated_saved = validate(saved["spec"]).spec
    if "research" in validated_saved:
        from . import research

        research.check_models(root, validated_saved["research"])
    if "research" in validated_saved and (
        limits or (saved.get("ended") and not saved["ended"].get("paused"))
    ):
        raise ArenaError(
            "Only paused or interrupted Research sessions can resume, with their original limits."
        )
    intent.assert_no_workflow_conflicts(validated_saved)
    flow.check_checkpoint(run_dir, saved)
    if why := ending.unchanged({**saved, "alive": sign_of_life(run_dir)}, limits):
        raise ArenaError(why)
    argv = [*_flow_command(saved["spec"]), "--resume", str(run_dir)]
    for name, value in (limits or {}).items():
        if name not in (*LIMIT_RANGES, "usd") or isinstance(value, bool):
            raise ArenaError(f"{name} is not a limit")
        if name == "usd" and isinstance(value, str):
            value = value.strip()
            if not value:
                continue
        elif not isinstance(value, (int, float)):
            raise ArenaError(f"the limit on {name} must be a number")
        argv += ["--limit", f"{name}={value}"]
    inbox = root / INBOX
    inbox.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    log_path = inbox / f"{stamp}.log"
    process = spawn([*argv, "--out", str(root), "--quiet"], log_path)
    deadline = time.monotonic() + settle_seconds
    while time.monotonic() < deadline and process.poll() is None:
        time.sleep(0.05)
    if process.poll() == 2:  # it refused: say why (it had finished, say)
        raise ArenaError(log_tail(log_path) or "the run could not be carried on")
    return {"started": True, "run": run_dir.name, "pid": process.pid, "log": log_path.name}
