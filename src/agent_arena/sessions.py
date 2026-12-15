"""What the person has made of their runs: a name of their own, a group, a pin, an archive mark.

Kept in one small file beside the runs (``_sessions.json``). Nothing here touches a run: its
folder and its log stay exactly as they were written, so archiving or renaming can never lose
history. Take the file away and every run is still there under the title it started with.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from .errors import ArenaError

FILE = "_sessions.json"
MAX_TITLE_CHARS = 140
MAX_GROUP_CHARS = 60
_LOCK = threading.Lock()
_BLANK: dict[str, Any] = {"label": "", "group": "", "pinned": False, "archived": False}


def load(root: Path) -> dict[str, dict[str, Any]]:
    """Run name -> what was set for it. A missing or damaged file means nothing was set."""
    try:
        data = json.loads((root / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    marks = data.get("sessions") if isinstance(data, dict) else None
    if not isinstance(marks, dict):
        return {}
    return {str(name): mark for name, mark in marks.items() if isinstance(mark, dict)}


def _text(value: object, limit: int, what: str) -> str:
    if not isinstance(value, str):
        raise ArenaError(f"{what} must be text")
    text = " ".join(value.split())
    if len(text) > limit:
        raise ArenaError(f"keep {what} under {limit} characters")
    return text


def _flag(value: object, what: str) -> bool:
    if not isinstance(value, bool):
        raise ArenaError(f"{what} is true or false")
    return value


def update(root: Path, name: str, changes: dict[str, Any]) -> dict[str, Any]:
    """Set some of a run's marks and return all of them. An empty name or group clears it."""
    with _LOCK:
        marks = load(root)
        mark = {**_BLANK, **{key: marks.get(name, {}).get(key, _BLANK[key]) for key in _BLANK}}
        if "label" in changes:
            mark["label"] = _text(changes["label"], MAX_TITLE_CHARS, "a name")
        if "group" in changes:
            mark["group"] = _text(changes["group"], MAX_GROUP_CHARS, "a group's name")
        if "pinned" in changes:
            mark["pinned"] = _flag(changes["pinned"], "pinned")
        if "archived" in changes:
            mark["archived"] = _flag(changes["archived"], "archived")
            if mark["archived"]:
                mark["pinned"] = False  # put away means off the working strip too
        if mark == _BLANK:
            marks.pop(name, None)
        else:
            marks[name] = mark
        scratch = root / (FILE + ".tmp")
        scratch.write_text(json.dumps({"sessions": marks}, indent=2) + "\n", encoding="utf-8")
        os.replace(scratch, root / FILE)
        return mark


def decorate(runs: list[dict[str, Any]], root: Path) -> list[dict[str, Any]]:
    """Each run's summary with the person's marks added. The summaries are not changed."""
    marks = load(root)
    out = []
    for run in runs:
        mark = marks.get(str(run.get("name")), {})
        out.append({**run, **{key: mark.get(key, blank) for key, blank in _BLANK.items()}})
    return out
