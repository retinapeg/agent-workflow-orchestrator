"""Which models this machine can really use, read from the tools themselves.

Nothing here is a list somebody typed. Each provider is asked in the way it can be asked:

``codex``   its own catalogue (``~/.codex/models_cache.json``, which the CLI keeps fresh) and
            its configured default (``~/.codex/config.toml``). Each model there says which
            reasoning efforts it takes.
``claude``  The CLI's aliases and, when available, its on-disk model catalogue. Only a
            successful probe counts as proof of access. An alias can change over time.
``gemini``  reported as installed or not; it is not driven yet.

``refresh`` makes one tiny real call for each model that needs proving and writes what came
back beside the runs (``_models.json``), so the page can show a model as checked, and when.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import tomllib
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .agents import AgentSpec, run_agent
from .context import redact
from .errors import ArenaError
from .events import EventLog

FILE = "_models.json"
CLAUDE_EFFORTS = ("low", "medium", "high", "xhigh", "max")  # `claude --help`, --effort
CLAUDE_HELP_ALIASES = re.compile(r"'([a-z]+)'")
# Used only if `claude --help` cannot be read; the help text is the source otherwise.
CLAUDE_FALLBACK = ("fable", "opus", "sonnet", "haiku")
_LOCK = threading.Lock()


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def codex_models() -> tuple[list[dict[str, Any]], str]:
    """Codex's own list, in its order, and the model its configuration starts with."""
    try:
        data = json.loads((codex_home() / "models_cache.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    default = ""
    try:
        config = tomllib.loads((codex_home() / "config.toml").read_text(encoding="utf-8"))
        default = str(config.get("model") or "")
    except (OSError, tomllib.TOMLDecodeError):
        pass
    models = []
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        return [], default
    for item in data["models"]:
        if not isinstance(item, dict) or not item.get("slug") or item.get("visibility") != "list":
            continue
        efforts = [
            str(level.get("effort"))
            for level in item.get("supported_reasoning_levels") or []
            if isinstance(level, dict) and level.get("effort")
        ]
        models.append(
            {
                "id": f"codex:{item['slug']}",
                "provider": "codex",
                "name": str(item.get("display_name") or item["slug"]),
                "efforts": efforts,
                "default_effort": str(item.get("default_reasoning_level") or ""),
                "default": item["slug"] == default,
                "source": "Codex's own catalogue",
                "listed": str(data.get("fetched_at") or ""),
            }
        )
    return models, default


def claude_aliases() -> list[str]:
    """The aliases Claude Code's own help names for --model."""
    binary = shutil.which("claude")
    if binary is None:
        return []
    try:
        text = subprocess.run(
            [binary, "--help"], capture_output=True, text=True, timeout=20, check=False
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return list(CLAUDE_FALLBACK)
    start = text.find("--model <model>")
    block = text[start : start + 400] if start >= 0 else ""
    found = [name for name in CLAUDE_HELP_ALIASES.findall(block) if name.isalpha()]
    # The help gives examples ("e.g."), so the family's other aliases are offered too and
    # proved, like the rest, by calling them.
    return list(dict.fromkeys([*found, *CLAUDE_FALLBACK]))


def claude_catalogue() -> list[dict[str, Any]]:
    """Read the current CLI's visible names and effort choices, never its credentials."""
    home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    try:
        path = max(
            (home / "cache/model-catalog").glob("*-cc.json"), key=lambda p: p.stat().st_mtime_ns
        )
        data = json.loads(path.read_text(encoding="utf-8"))
        entries = data["catalog"]["config"]["models"]
    except (KeyError, TypeError, ValueError, OSError):
        return []
    results = []
    for item in entries if isinstance(entries, list) else []:
        if not isinstance(item, dict) or item.get("section") not in ("main", "overflow"):
            continue
        name = str(item.get("id") or "")
        if not re.fullmatch(r"claude-[a-z0-9.-]+", name):
            continue
        thinking = item.get("thinking")
        options = thinking.get("effort_options") if isinstance(thinking, dict) else []
        efforts = [
            str(opt["id"])
            for opt in (options if isinstance(options, list) else [])
            if isinstance(opt, dict) and opt.get("id") in CLAUDE_EFFORTS
        ]
        results.append(
            {
                "id": f"claude:{name}",
                "provider": "claude",
                "name": str(item.get("name") or name),
                "efforts": efforts,
                "default_effort": "",
                "default": False,
                "source": "Claude Code's local catalogue",
                "listed": str(data.get("fetchedAt") or ""),
            }
        )
    return results


def claude_models() -> list[dict[str, Any]]:
    aliases = claude_aliases()
    return [
        {
            "id": f"claude:{alias}",
            "provider": "claude",
            "name": f"Claude {alias.capitalize()}",
            "efforts": list(CLAUDE_EFFORTS),
            "default_effort": "",
            "default": alias == "sonnet",
            "source": "Claude Code alias",
            "listed": "",
        }
        for alias in aliases
    ] + (claude_catalogue() if aliases else [])


def providers() -> list[dict[str, Any]]:
    out = []
    for name, label in (("claude", "Claude Code"), ("codex", "Codex"), ("gemini", "Gemini CLI")):
        where = shutil.which(name)
        out.append(
            {
                "id": name,
                "name": label,
                "installed": where is not None,
                "path": where or "",
                "used": name != "gemini",
                "note": ""
                if name != "gemini"
                else "not installed"
                if where is None
                else "installed; this app does not drive it yet",
            }
        )
    return out


def load_checks(root: Path) -> dict[str, dict[str, Any]]:
    try:
        data = json.loads((root / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    checks = data.get("checked") if isinstance(data, dict) else None
    return (
        {k: v for k, v in checks.items() if isinstance(v, dict)} if isinstance(checks, dict) else {}
    )


def listing(root: Path) -> dict[str, Any]:
    """Every model the tools offer, each with what the last check of it found, if any."""
    listed, default = codex_models()
    models = [*claude_models(), *listed]
    checks = load_checks(root)
    for model in models:
        model["check"] = checks.get(model["id"])
    return {"providers": providers(), "models": models, "codex_default": default}


def _persist(root: Path, found: dict[str, Any], new: dict[str, dict[str, Any]]) -> None:
    """Commit a discovery snapshot and merge independent checks made by other windows."""
    root.mkdir(parents=True, exist_ok=True)
    with _LOCK, (root / "_models.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        checks = load_checks(root)
        checks.update(new)
        data = {
            "discovered": datetime.now(UTC).isoformat(timespec="seconds"),
            "catalog": [
                {k: v for k, v in model.items() if k != "check"} for model in found["models"]
            ],
            "codex_default": found["codex_default"],
            "checked": checks,
        }
        # Startup must never erase the last successful discovery during a CLI outage.
        if not data["catalog"] and not new:
            return
        with tempfile.NamedTemporaryFile(
            dir=root, prefix="_models-", mode="w", encoding="utf-8", delete=False
        ) as temp:
            json.dump(data, temp, indent=2)
            temp.write("\n")
        os.replace(temp.name, root / FILE)


def discover(root: Path) -> None:
    """Persist what is currently listed, without dispatching a model or inferring access."""
    _persist(root, listing(root), {})


def _probe(model: dict[str, Any], scratch: Path) -> dict[str, Any]:
    """One tiny real call. What the provider says the model is, or why it would not answer."""
    provider, _, name = model["id"].partition(":")
    folder = Path(tempfile.mkdtemp(dir=scratch))
    effort = "low" if "low" in model["efforts"] else None
    spec = AgentSpec(
        "probe",
        provider,
        name,
        "Reply with only: ok",
        effort=effort,
        timeout_seconds=90,
        cwd=folder,
    )
    with EventLog(folder / "events.jsonl") as log:
        result = run_agent(spec, log)
    reported = [
        str(call.get("model")) for call in result.calls if call.get("model_source") == "reported"
    ]
    return {
        "ok": result.ok,
        "when": datetime.now(UTC).isoformat(timespec="seconds"),
        "effective": reported[0] if reported else "",
        "error": "" if result.ok else redact(str(result.error or ""))[:300],
        "seconds": result.duration_seconds,
    }


def refresh(root: Path, only: list[str]) -> dict[str, Any]:
    """Probe only an explicit selection. Even a small real call consumes allowance."""
    found = listing(root)
    installed = {item["id"] for item in found["providers"] if item["installed"]}
    available = {m["id"]: m for m in found["models"] if m["provider"] in installed}
    if not only or any(name not in available for name in only):
        raise ArenaError("choose one or more models listed by installed tools")
    wanted = [available[name] for name in dict.fromkeys(only)]
    root.mkdir(parents=True, exist_ok=True)
    with (
        tempfile.TemporaryDirectory(dir=root, prefix="_probes-") as scratch,
        ThreadPoolExecutor(max_workers=4) as pool,
    ):
        results = list(pool.map(lambda model: _probe(model, Path(scratch)), wanted))
    _persist(
        root, found, {model["id"]: result for model, result in zip(wanted, results, strict=True)}
    )
    return listing(root)
