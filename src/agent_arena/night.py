"""What an overnight run works on next.

It takes one failure at a time. While repairs make progress, the usual tool goes on. After a
repair that made none, the other tool gets one try. If that fails too, the failure is set aside
and the run goes on with the rest. A failure that was set aside gets another look only if the
code has changed since. These functions read and write plain data. The engine keeps that data
with each walk, so a restart goes on from the same decision.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from typing import Any

from .verification import named, stalled

# Some commands name and count no tests. Then a repair that changes what they print may be
# progress. After this many in a row without any other sign it no longer counts.
GUESSES = 5
_PROGRESS = re.compile(r"(\d+|None) of the (\d+) (tests that failed at the start) now pass")


def tool(model: str) -> str:
    """The tool behind a model, as people call it."""
    name = model.partition(":")[0]
    return {"claude": "Claude", "codex": "Codex"}.get(name, name)


def tools(models: Collection[str]) -> str:
    return " and ".join(sorted({tool(model) for model in models}))


def _is_blocked(test: str, blocked: Collection[str]) -> bool:
    """Reports head a failure with 'Class.test_x' where a summary says 'file.py::Class::test_x'."""
    short = test.partition("::")[2].replace("::", ".") or test
    return any(short == name or test.partition(" ")[0] == name for name in blocked)


def left(attempts: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Each failure that a repair could still clear, in the order of the checks."""
    found: list[str] = []
    for check, one in attempts.items():
        if one["status"] == "PASS" or (one.get("repair_blocked") and not one.get("evidence_lost")):
            continue
        blocked = one.get("blocked_tests", ())
        tests = {failure.partition(" ")[2] for failure in one.get("failures") or ()}
        names = sorted(test for test in tests if not _is_blocked(test, blocked))
        names += sorted(one.get("unloaded", ()))
        found += [name for name in names or [f"the {check} check"] if name not in found]
    return found


def setback(state: dict[str, Any], attempts: Mapping[str, Mapping[str, Any]]) -> str:
    """Why the last repair was no progress. Empty if it was."""
    lost = [one for one in attempts.values() if one.get("evidence_lost")]
    why = str(lost[0].get("repair_blocked") or "") if lost else stalled(attempts)
    if why:
        blocked = (one.get("repair_blocked") for one in attempts.values())
        return next((str(reason) for reason in blocked if reason), why)
    moves = [one["since_repair"] for one in attempts.values() if "since_repair" in one]
    if moves and not any(move["cleared"] for move in moves):
        state["guesses"] = state.get("guesses", 0) + 1
        if state["guesses"] > GUESSES:
            return f"the last {GUESSES} repairs only changed what the check prints"
    elif moves:
        state["guesses"] = 0
    return ""


def partly(attempts: Mapping[str, Mapping[str, Any]]) -> bool:
    """Whether a repair that is no progress cleared something. The next try can build on it."""
    moves = [one.get("since_repair", {}) for one in attempts.values()]
    lost = any(one.get("evidence_lost") for one in attempts.values())
    return not lost and any(move.get("cleared") for move in moves)


def aim(state: dict[str, Any], names: Sequence[str]) -> bool:
    """Choose the failure to work on. False if both tools have tried all that is left."""
    aside = {name: one for name, one in state.get("aside", {}).items() if name in names}
    fresh = [name for name in names if name not in aside]
    if not fresh:
        fresh = [name for name in names if aside[name]["version"] != state["version"]]
        aside = {name: one for name, one in aside.items() if name not in fresh}
    state["aside"] = aside
    if state.get("focus") not in fresh:
        state["focus"] = fresh[0] if fresh else ""
    return bool(fresh)


def set_aside(state: dict[str, Any]) -> dict[str, Any]:
    """Two tries at one failure helped nothing. Remember who tried and what came of it."""
    record = {
        "version": state["version"],
        "by": [one["by"] for one in state["tried"]],
        "why": state["tried"][-1]["why"],
    }
    state.setdefault("aside", {})[state["focus"]] = record
    state["tried"] = []
    return record


def brief(state: Mapping[str, Any]) -> str:
    """What the next agent is told: where to start, what was tried and what to leave alone."""
    focus, tried, aside = state.get("focus"), state.get("tried") or [], state.get("aside") or {}
    if not focus and not tried:
        return ""
    lines = ["\n## Where to start"]
    if focus:
        lines.append(
            f"Work on this first: {focus}. A repair may clear other failures as well, but it must "
            "break nothing that passes."
        )
    for one in tried:
        after = (
            "Its changes are still here. Keep what they fixed and repair what they broke."
            if state.get("mixed")
            else "That try was undone. Look for another cause instead of repeating it."
        )
        lines.append(f"{tool(one['by'])} tried before you. {one['why']} {after}")
    if aside:
        lines.append(f"Leave these for later, two tries did not help: {named(aside, 10)}.")
    return "\n".join(lines) + "\n"


def works(progress: str, passing: Sequence[str]) -> str:
    """What works now, from the checks that ran on the best version."""
    if found := _PROGRESS.fullmatch(progress):
        cleared, failed, which = found.groups()
        if cleared == failed:
            progress = f"All {failed} {which} now pass"
        elif cleared == "None":
            progress = f"None of the {failed} {which} pass yet"
    gates = ""
    if passing:
        *most, last = passing
        listed = f"{', '.join(most)} and {last} steps pass" if most else f"{last} step passes"
        gates = f"The {listed}"
    return " ".join(f"{part}." for part in (progress, gates) if part) or "No check passes yet."


def unfinished(names: Sequence[str], aside: Mapping[str, Mapping[str, Any]], rest: str = "") -> str:
    """What is left, with who has already tried it."""
    tried: dict[str, list[str]] = {}
    for name in names:
        by = tools(aside[name]["by"]) if name in aside else ""
        tried.setdefault(by, []).append(name)
    parts = []
    for by, group in tried.items():
        listed = named(group, 5)
        them = "it" if len(group) == 1 else "them"
        parts.append(f"{listed} ({by} could not repair {them})" if by else listed)
    return "; ".join([*parts, rest] if rest else parts) + "." if parts or rest else ""
