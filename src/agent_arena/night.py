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
# progress. After this many in a row without any other sign it no longer counts. The same number
# holds for reviews that settle one objection and raise another.
GUESSES = 5
# What a build can do to a whole check that ran at the start: it hangs, or cannot start at all.
_CANNOT_RUN = {
    "check timed out",
    "check invocation or test discovery failed",
    "test command missing or not executable",
    "no confirmed test passes",
}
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


def _broken(attempts: Mapping[str, Mapping[str, Any]]) -> set[str]:
    """The checks that ran at the start and cannot run any more. So the work did that."""
    return {
        name
        for name, one in attempts.items()
        if one.get("ran_at_start") and one.get("repair_blocked") in _CANNOT_RUN
    }


def left(attempts: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Each failure that a repair could still clear, in the order of the checks."""
    found: list[str] = []
    broken = _broken(attempts)
    for check, one in attempts.items():
        stuck = one.get("repair_blocked") and not one.get("evidence_lost")
        if one["status"] == "PASS" or (stuck and check not in broken):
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
    best = state.get("good", {}).get("attempts") or {}
    now, before = _broken(attempts), _broken(best)
    if now < before and not lost:
        return ""  # a check runs again. What it finds now was hidden until then
    if new := sorted((now - before) & best.keys()):
        return f"the {new[0]} check cannot run any more ({attempts[new[0]]['repair_blocked']})"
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


def _gist(objection: str) -> set[str]:
    """The files, names and longer words of an objection. Line numbers move with each repair."""
    words = re.findall(r"[a-z_][\w./-]*\w", objection.lower())
    telling = {word for word in words if len(word) > 3 or re.search(r"[\d._/]", word)}
    return telling - {"does", "line", "still", "that", "there", "this", "when", "with"}


def _same(one: str, other: str) -> bool:
    """Whether two objections say the same, for the most part in the same words."""
    a, b = _gist(one), _gist(other)
    return one == other or 3 * len(a & b) >= 2 * max(1, min(len(a), len(b)))


def answered(state: dict[str, Any], good: Mapping[str, Any]) -> bool:
    """Whether a repair settled an objection to the best version and the reviewer found another.

    A reviewer can find something new for ever, so only ``GUESSES`` such rounds count in a run.
    """
    old, new = good.get("objections") or [], state.get("objections") or []
    if not new or all(any(_same(one, other) for other in new) for one in old):
        return False
    state["rounds"] = state.get("rounds", 0) + 1
    return bool(state["rounds"] <= GUESSES)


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


def _listed(names: Collection[str], limit: int) -> str:
    """Names from ``left``, whose outcome labels are gone. ``named`` would take off a word more."""
    return named([f"FAILED {name}" for name in names], limit)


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
        lines.append(f"Leave these for later, two tries did not help: {_listed(aside, 10)}.")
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


def open_steps(gates: Sequence[str]) -> str:
    """The steps that a version still has to pass."""
    *most, last = gates or [""]
    listed = f"{', '.join(most)} and {last} steps have" if most else f"{last} step has"
    return f"the {listed} not passed for this version" if last else ""


def unfinished(names: Sequence[str], aside: Mapping[str, Mapping[str, Any]], rest: str = "") -> str:
    """What is left, with who has already tried it."""
    tried: dict[str, list[str]] = {}
    for name in names:
        by = tools(aside[name]["by"]) if name in aside else ""
        tried.setdefault(by, []).append(name)
    parts = []
    for by, group in tried.items():
        listed = _listed(group, 5)
        them = "it" if len(group) == 1 else "them"
        parts.append(f"{listed} ({by} could not repair {them})" if by else listed)
    return "; ".join([*parts, rest] if rest else parts) + "." if parts or rest else ""
