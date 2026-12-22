"""How a run ended: what stopped it, where, and what to do next, always in that order.

It also says what Resume would do differently. These functions only word facts that the engine
recorded, so the page, the command line and the saved summary all say the same thing.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

from .verification import SANDBOX_BLOCKED, SANDBOX_HELP

AGAIN = "Open a new plan to try again, or finish the rest yourself."
SETTLE = "Ask for that to be settled in a new request, or change it yourself."
NO_PRICE = "Nothing has changed: Stage has no price for this model, so Resume would stop again."
_LESS = "Start again with one builder, or with parts that share no files."
_MORE = "Say more exactly what should change, then send the request again."
_LOST = "Bring the missing tests back, then start again."
_SETUP = "Fix the test environment, then start again."
_NAME_THEM = "If those files should change, name them in a new request."
_OUTSIDE = re.compile(r"Scope approval required outside this part: (\[.*\])", re.S)

# The next useful step for each cause. The first phrase found in the cause decides.
_NEXT = (
    (SANDBOX_BLOCKED, f"{SANDBOX_HELP}."),
    (
        "already failed before this run",
        "Ask for those tests to be fixed as well, or fix them yourself, then start again.",
    ),
    ("no longer run", _LOST),
    ("Check test discovery", _LOST),
    ("differed on the same commit", "Make that test reliable, then start again."),
    ("timed out", "Make that step faster or give it more time, then start again."),
    ("Scope approval required", _NAME_THEM),
    ("protected acceptance files", "If those files should change, stop protecting them first."),
    ("does not merge with", _LESS),
    ("does not go together", _LESS),
    ("lanner reported", "Settle that, then send the request again with your decision."),
    ("no verdict", "Start again, or choose another reviewer."),
    ("changing any files", _MORE),
    ("no files changed", _MORE),
    ("changed no files", _MORE),
    ("nknown cost", "Start again without a dollar limit, or with a model that Stage can price."),
    ("dollar limit", "Start again without a dollar limit, or with a model that Stage can price."),
    ("exited with code", "Check that this agent works in a terminal, then start again."),
    (
        "could not import",
        "Install what is missing where the tests run. "
        "If an agent should write it, name its file in the request.",
    ),
    ("environment", _SETUP),
    ("baseline was unavailable", _SETUP),
    ("access was denied", _SETUP),
    ("port is already in use", _SETUP),
    ("host resource was exhausted", _SETUP),
    ("runner could not start", _SETUP),
)
_NAMES = re.compile(r"\S*(?:::|/|\btest_)\S*")  # a test or a file says nothing about the cause
# Some causes already end with their own next step.
_OWN_NEXT = re.compile(
    r"(?:Stopped before building\. )?(?P<what>.+?[.)]) (?P<next>(?:Write (?:it|them) yourself|"
    r"Resume after|Start a new session|Use claude auth login|Point the blocked tests)\b.+)",
    re.S,
)
_BASELINE = re.compile(
    r"Baseline (?P<step>.+?) blocked before building(?:: (?P<said>.+)| \((?P<short>.+)\)\..*)", re.S
)
# The words that the engine puts between a step and what went wrong there.
_AFTER = re.compile(
    r"(?: failed| was still failing after going back (?P<times>\d+) time\(s\)|"
    r" still refused the change after (?P<repairs>[^:]+))?[:.] (?P<detail>.+)",
    re.S,
)
_LIMITS = (
    ("calls", re.compile(r"limit of (\S+) agent calls"), "agent calls"),
    ("minutes", re.compile(r"limit of (\S+) minutes"), "minutes"),
    ("cycles", re.compile(r"limit of (\S+) loop cycles"), "loop cycles"),
    ("usd", re.compile(r"limit of \$(\S+) was"), "dollars"),
)


def sentence(text: str) -> str:
    """One readable sentence. A name such as ``core.py`` keeps its own spelling."""
    text = " ".join(text.split())
    if re.match(r"[a-z]+[ ,:]", text):
        text = text[0].upper() + text[1:]
    return text if not text or text[-1] in ".!?" else text + "."


def message(stop: Mapping[str, Any]) -> str:
    return " ".join(str(stop[key]) for key in ("what", "where", "next") if stop.get(key))


def detail_of(step: str, reason: str) -> tuple[str, str]:
    """What went wrong at a step, and how many repairs had been tried, from the engine's words."""
    if reason.startswith(step) and (found := _AFTER.fullmatch(reason.removeprefix(step))):
        times = found["times"]
        spent = f"{times} repair{'' if times == '1' else 's'}" if times else found["repairs"] or ""
        return found["detail"], spent
    return reason, ""


def baseline_stop(reason: str) -> tuple[str, str]:
    """The check that could not run before building, and why."""
    found = _BASELINE.fullmatch(reason)
    return (found["step"], found["said"] or found["short"]) if found else ("", reason)


def at(step: str) -> str:
    return f"the {step.replace('_', ' ')} step" if step else "the last checkpoint"


def place(
    step: str,
    *,
    part: str = "",
    merged: bool = False,
    before: bool = False,
    commit: str = "",
    done: bool = False,
) -> str:
    """Where it stopped: the step, the part of the work and the commit that it judged."""
    if not step:
        return f"It stopped {'after the last' if done else 'before the first'} step."
    where = f"It stopped at {at(step)}"
    where += f" of {part}" if part else ""
    where += " after the parts were merged" if merged else ""
    where += ", before building" if before else ""
    return where + (f", on commit {commit[:8]}." if commit else ".")


def stop(cause: str, where: str, advice: str = "", *, usual: str = AGAIN) -> dict[str, str]:
    """One ending in three parts. ``advice`` replaces the next step that fits this cause."""
    if outside := _OUTSIDE.fullmatch(cause):
        advice = _NAME_THEM
        cause = f"This part changed {', '.join(json.loads(outside[1]))} outside its assignment"
    if own := _OWN_NEXT.fullmatch(cause.strip()):
        cause, advice = own["what"], advice or own["next"]
    said = _NAMES.sub("", cause)
    advice = advice or next((step for phrase, step in _NEXT if phrase in said), usual)
    return {"what": sentence(cause), "where": where, "next": sentence(advice)}


def limit_reached(reason: str) -> tuple[str, str] | None:
    """The limit that stopped a run, as its key and in words."""
    for key, pattern, unit in _LIMITS:
        if found := pattern.search(reason):
            return key, f"${found[1]}" if key == "usd" else f"{found[1]} {unit}"
    return None


def outlook(ended: Mapping[str, Any] | None) -> dict[str, Any]:
    """What Resume would do, from the run's own record or, for older runs, from its state."""
    ended = ended or {}
    if ended.get("resume"):
        return dict(ended["resume"])
    limit = limit_reached(str(ended.get("reason") or ""))
    if limit and ended.get("state") == "out of budget":
        return limited(*limit)
    if ended.get("state") == "failed":
        return {
            "same": True,
            "say": "Nothing in this run has changed since it stopped. "
            "Resume would run the last check again on the same commit.",
        }
    return {
        "same": False,
        "say": "Resume goes on from the last checkpoint. An unfinished step starts again.",
    }


def _to(key: str, least: float) -> str:
    said = f"${least:.2f}" if key == "usd" else f"{least:g}"
    return f" to at least {said}" if least else ""


def raised(key: str, least: float = 0) -> str:
    return f"Raise that limit{_to(key, least)}, then resume to go on from there."


def limited(key: str, amount: str, least: float = 0) -> dict[str, Any]:
    """Resuming under the same limit stops again. ``least`` is the lowest one that would not."""
    return {
        "same": True,
        "limit": key,
        **({"least": least} if least else {}),
        "say": f"Nothing has changed: the limit is still {amount}. "
        f"Raise it{_to(key, least)} to go on.",
    }


def unchanged(saved: Mapping[str, Any], limits: Mapping[str, Any] | None) -> str:
    """Why resuming this checkpoint would only stop again. Empty when something is different."""
    resume = outlook(saved.get("ended"))
    key = resume.get("limit")
    if not key:
        return ""
    try:
        new, old = float((limits or {}).get(key) or 0), float(saved["spec"]["limits"][key])
        if new > old and new >= float(resume.get("least") or 0):
            return ""
    except (KeyError, TypeError, ValueError):
        return ""  # the launcher words an unusable limit itself
    return str(resume["say"])


def before_resume(saved: Mapping[str, Any], limits: Mapping[str, Any]) -> str:
    """One line to print before a run is carried on."""
    resume = outlook(saved.get("ended"))
    if resume.get("limit") and not unchanged(saved, limits):
        return "The limit is higher now, so this run can go on."
    return str(resume["say"])


def recorded(ended: Mapping[str, Any] | None, step: str = "", said: str = "") -> dict[str, str]:
    """How a flow run ended, also for one that was cut off or that an older version recorded.

    ``step`` is the last step it began. ``said`` is what its history already found out.
    """
    if ended is None:
        cause = "The worker ended without recording a result"
        return stop(cause, place(step), "Resume to go on from there")
    if ended.get("stop"):
        return {key: str(ended["stop"].get(key) or "") for key in ("what", "where", "next")}
    reason = str(ended.get("reason") or "").removeprefix("after the merge: ")
    if alone := re.fullmatch(r"no take got to [\w-]+ \(b\d+: (.+)\)", reason, re.S):
        reason = reason if "; b2: " in reason else alone[1]
    gates = ended.get("gates") or {}
    step = next((gate for gate, how in gates.items() if how == "fail"), step)
    cause = said or detail_of(step, reason)[0].partition(" · ")[0]
    advice = ""
    if ended.get("resumable"):
        limit = limit_reached(reason) if ended.get("state") == "out of budget" else None
        advice = raised(limit[0]) if limit else ""
        if ended.get("state") == "stopped":
            advice = "Resume to go on from there"
    return stop(cause or "It ended without a reason", place(step, done=True), advice)


def unanswered(lost: Sequence[tuple[str, str | None]]) -> dict[str, str]:
    """A question whose agents did not all answer, as pairs of an agent and its error."""
    cause = "; ".join(
        f"{agent} did not answer: {error or 'no reason given'}" for agent, error in lost
    )
    who = " and ".join(agent for agent, _ in lost)
    where = f"It stopped while {who} {'was' if len(lost) == 1 else 'were'} answering."
    return stop(cause, where, usual="Ask again, or choose another model.")
