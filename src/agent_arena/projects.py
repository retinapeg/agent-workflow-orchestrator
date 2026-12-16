"""The repositories builds work in, as the page lists them.

A project is a Git repository on this machine, nothing more. The list is made of the folders
added from the page (kept in ``_projects.json`` under the run root, with the checks last used
there) and every repository a past build ran in. Removing a project from the list forgets
those saved settings; it never touches the repository.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .build import destination
from .errors import ArenaError

STORE = "_projects.json"
GIT_SECONDS = 5
RESULT_BRANCHES = 8  # how many of a project's newest `team/...` branches to show
SETTINGS = ("checks", "agent", "review", "protect")  # what a build form remembers per project


def git_read(folder: Path, *args: str) -> str | None:
    """Output of a read-only git command there, or None if it cannot be run."""
    try:
        done = subprocess.run(
            ["git", "-C", str(folder), *args],
            capture_output=True,
            text=True,
            timeout=GIT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def repository_root(folder: Path) -> Path | None:
    top = git_read(folder, "rev-parse", "--show-toplevel") if folder.is_dir() else None
    return Path(top.strip()) if top and top.strip() else None


def load(root: Path) -> list[dict[str, Any]]:
    try:
        data = json.loads((root / STORE).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    saved = data.get("projects") if isinstance(data, dict) else None
    return [item for item in saved or [] if isinstance(item, dict) and item.get("path")]


def _save(root: Path, saved: list[dict[str, Any]]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    scratch = root / (STORE + ".tmp")
    scratch.write_text(json.dumps({"projects": saved}, indent=2) + "\n", encoding="utf-8")
    os.replace(scratch, root / STORE)  # readers see the old list or the new one, never half


def add(root: Path, folder: str, name: str = "") -> dict[str, Any]:
    """Put a repository on the list. Any folder inside it will do; the repository is listed."""
    if not folder.strip():
        raise ArenaError("choose the project's folder")
    chosen = Path(folder.strip()).expanduser()
    if not chosen.is_dir():
        raise ArenaError(f"folder not found: {chosen}")
    top = repository_root(chosen)
    if top is None:
        raise ArenaError(
            f"{chosen} is not a Git repository. A build needs one, because every attempt is "
            "kept on its own branch. Run `git init` in that folder and commit once, then add it."
        )
    saved = load(root)
    for item in saved:
        if item["path"] == str(top):
            return item
    item = {
        "path": str(top),
        "name": name.strip() or top.name,
        "added": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    _save(root, [*saved, item])
    return item


def remove(root: Path, path: str) -> None:
    _save(root, [item for item in load(root) if item["path"] != path])


def _same_checkout(project: dict[str, Any], repo: Path) -> bool:
    """Older settings have a path. New ones also identify the checkout at that path."""
    if not project.get("checkout"):
        return True
    try:
        return bool(project["checkout"] == destination(repo)["checkout"])
    except (OSError, ArenaError):
        return False


def settings_for(root: Path, repo: Path) -> dict[str, Any]:
    project = next((item for item in load(root) if item["path"] == str(repo)), {})
    if not _same_checkout(project, repo):
        return {}
    return {key: project[key] for key in SETTINGS if key in project}


def remember(root: Path, repo: str, settings: dict[str, Any]) -> None:
    """Keep what a build in ``repo`` was started with, so the form can offer it next time."""
    top = repository_root(Path(repo).expanduser())
    if top is None:
        return
    # Exactly what was used, empty fields included: "no reviewer" is a choice to remember too.
    kept = {key: settings[key] for key in SETTINGS if settings.get(key) is not None}
    try:
        kept["checkout"] = destination(top)["checkout"]
    except (OSError, ArenaError):
        return  # the project disappeared after the launch
    saved = load(root)
    for item in saved:
        if item["path"] == str(top):
            if item.get("checkout", kept["checkout"]) != kept["checkout"]:
                for key in SETTINGS:
                    item.pop(key, None)
            item.update(kept)
            break
    else:
        saved.append({"path": str(top), "name": top.name, **kept})
    with contextlib.suppress(OSError):  # remembering is a convenience; the build has started
        _save(root, saved)


def describe(path: str) -> dict[str, Any]:
    """What Git says about the repository now: its branch, loose changes, recent results."""
    folder = Path(path)
    if repository_root(folder) is None:
        return {"exists": folder.is_dir(), "git": False, "branch": "", "changes": 0, "results": []}
    branch = (git_read(folder, "rev-parse", "--abbrev-ref", "HEAD") or "").strip()
    status = git_read(folder, "status", "--porcelain") or ""
    listed = git_read(
        folder,
        "for-each-ref",
        "--sort=-committerdate",
        f"--count={RESULT_BRANCHES}",
        "--format=%(refname:short)%09%(committerdate:iso8601-strict)%09%(subject)",
        "refs/heads/team/",
    )
    results = []
    for line in (listed or "").splitlines():
        name, _, rest = line.partition("\t")
        when, _, subject = rest.partition("\t")
        # A build's branch is `team/<run name>`, or `team/<run name>-b2` for a second builder.
        results.append({"branch": name, "when": when, "subject": subject[:120]})
    return {
        "exists": True,
        "git": True,
        "branch": branch,
        "changes": len([line for line in status.splitlines() if line.strip()]),
        "results": results,
    }


def listing(root: Path, runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Saved projects first, then repositories only known from past builds; newest work first."""
    projects: dict[str, dict[str, Any]] = {}
    for item in load(root):
        if not _same_checkout(item, Path(item["path"])):
            for key in SETTINGS:
                item.pop(key, None)
        item.pop("checkout", None)
        projects[item["path"]] = {**item, "saved": True, "runs": 0, "last": None}
    for run in reversed(runs):  # oldest first, so `last` ends on the newest
        project = run.get("project")
        if not project:
            continue
        entry = projects.setdefault(  # named after its folder: a job may have called it anything
            project["path"],
            {
                "path": project["path"],
                "name": Path(project["path"]).name,
                "saved": False,
                "runs": 0,
                "last": None,
            },
        )
        entry["runs"] += 1
        entry["last"] = {key: run[key] for key in ("name", "state", "started", "title")}
    for entry in projects.values():
        entry.update(describe(entry["path"]))
    return sorted(
        projects.values(),
        key=lambda entry: (entry["last"] or {}).get("started") or entry.get("added") or "",
        reverse=True,
    )
