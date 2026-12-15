"""Which model providers this machine can use, and model names worth offering in a form.

Nothing here restricts what can be typed: any ``provider:model`` the command line accepts still
works. This only saves the user from having to remember names.
"""

from __future__ import annotations

import os
import shutil
from importlib import resources
from typing import Any

from .pricing import load_price_table

# Offered first, in this order. The Claude names are the Claude Code CLI's own aliases.
BUILT_IN = (
    "claude:sonnet",
    "claude:opus",
    "claude:haiku",
    "codex:gpt-6.2-astra",
    "codex:gpt-6.2-sol",
    "codex:default",
)

# Asked for and not here yet, each with the reason, so the page never implies otherwise.
# Take an entry out in the same change that makes it work and has been checked with a real run.
NOT_YET = (
    (
        "Cloud runs with Codex",
        "Codex Cloud answers from this Mac (checked 14 December 2026). It works on the copy of "
        "a project that is on GitHub and gives back text, not a branch, so code can only come "
        "back if the cloud pushes a branch to GitHub. That needs your go-ahead first.",
    ),
    (
        "Cloud runs with Claude",
        "The installed CLI rejected starting a new cloud session in print mode "
        '("--cloud cannot be combined with --print"). This app launches local sessions.',
    ),
    (
        "Gemini",
        "Left out for now. Its command-line tool was installed but not signed in when last "
        "checked (14 December 2026).",
    ),
    (
        "Composing a workflow from a description",
        "Use Custom to connect steps or edit a template. The task text sets the objective.",
    ),
    (
        "Automatic restart after a reboot",
        "Overnight mode can recover a lost worker while its supervisor stays alive. "
        "Use Resume after a reboot or a manual stop.",
    ),
)

_CLI = {"claude": "Claude Code", "codex": "Codex"}
_API = {
    "anthropic": ("Anthropic API", "ANTHROPIC_API_KEY"),
    "openai": ("OpenAI API", "OPENAI_API_KEY"),
}


def providers() -> list[dict[str, Any]]:
    """Each provider, and whether a run started from here could reach it."""
    found: list[dict[str, Any]] = []
    for name, title in _CLI.items():
        where = shutil.which(name)
        found.append(
            {
                "id": name,
                "name": title,
                "kind": "subscription",
                "ready": where is not None,
                "detail": where or f"the `{name}` command is not installed or not on the PATH",
            }
        )
    for name, (title, variable) in _API.items():
        ready = bool(os.environ.get(variable))
        found.append(
            {
                "id": name,
                "name": title,
                "kind": "billed per token",
                "ready": ready,
                "detail": f"{variable} is set" if ready else f"needs {variable} (not set here)",
            }
        )
    return found


def not_yet() -> list[dict[str, str]]:
    """What has been asked for and does not work yet, and why."""
    return [{"name": name, "why": why} for name, why in NOT_YET]


def priced_models() -> list[str]:
    """The Codex models the shipped price table knows, as ``codex:model`` names."""
    try:
        with resources.as_file(resources.files("agent_arena").joinpath("prices.toml")) as path:
            table = load_price_table(path)
    except Exception:  # noqa: BLE001 - a broken table must not take the page down
        return []
    return [f"codex:{model}" for model in sorted(table.models)]


def suggestions(runs: list[dict[str, Any]]) -> list[str]:
    """Names to offer: the usual ones, then anything past runs were started with."""
    ordered: dict[str, None] = dict.fromkeys(BUILT_IN)
    ordered.update(dict.fromkeys(priced_models()))
    for run in runs:
        ordered.update(dict.fromkeys(run.get("models") or []))
    return [name for name in ordered if not name.startswith("scripted")]
