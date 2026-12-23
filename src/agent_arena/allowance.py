"""What a tool says when it cannot take a call now, and when it can again.

Claude Code and Codex word a usage limit in many ways and change them often. The patterns come
from their documentation and from messages that people have reported. Only a failed call's own
error is read, never an agent's answer.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

JUST_NOW = 600.0  # a reset this many seconds ago is a late message, not tomorrow's reset
FURTHEST = 32 * 86400.0  # a later reset than this was misread

_REFUSED = re.compile(
    r"\b429\b|(?:rate|usage|session|weekly|monthly|daily|spend|\d+-hour)[_ -]?limit|"
    r"quota exceeded|hit your (?:\w+ ){0,3}limit|out of (?:\w+ ){0,2}(?:credits|usage)\b",
    re.IGNORECASE,
)
_UNREACHABLE = re.compile(
    r"\boverloaded\b|\berror:? 5\d\d\b|\b5\d\d (?:internal|bad|service|gateway)\b|"
    r"unable to connect|connection (?:error|refused|reset|closed)|could not (?:connect|resolve)|"
    r"\b(?:ENOTFOUND|ECONNREFUSED|ECONNRESET|ETIMEDOUT|EAI_AGAIN)\b|stream disconnected|"
    r"\breconnecting\b|"
    r"network (?:error|is unreachable)|(?:high|heavy) (?:load|demand)|"
    r"temporarily (?:unavailable|limiting)|service unavailable",
    re.IGNORECASE,
)
_UNIT = r"(d(?:ays?)?|h(?:(?:ou)?rs?)?|m(?:in(?:ute)?s?)?|s(?:ec(?:ond)?s?)?)(?![a-z])"
_SPAN = re.compile(rf"(\d+(?:\.\d+)?)\s*{_UNIT}", re.IGNORECASE)
_IN = re.compile(
    rf"\b(?:again|resets?|retry) in ((?:(?:,|\band\b|\s)*\d+(?:\.\d+)?\s*{_UNIT})+)", re.IGNORECASE
)
_ISO = re.compile(r"\bresets (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d))")
_STAMP = re.compile(r"limit reached\|(\d{10,13})\b")
_SECONDS = {"d": 86400, "h": 3600, "m": 60, "s": 1}
_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_AT = re.compile(
    r"\b(?:again(?: at| on)?|resets?(?: at| on)?|until)\s+"
    rf"(?:(?P<day>{'|'.join(_DAYS)})[a-z]*,?\s+(?:at\s+)?)?"
    rf"(?:(?P<month>{'|'.join(_MONTHS)})[a-z]*\.?\s+(?P<date>\d{{1,2}})(?:st|nd|rd|th)?,?\s+"
    r"(?:(?P<year>\d{4}),?\s+)?(?:at\s+)?)?"
    r"(?P<hour>\d{1,2})(?::(?P<minute>\d\d))?\s*(?P<half>[ap]m)?\b"
    r"(?:\s*\((?P<zone>[A-Za-z_]+(?:/[A-Za-z_+\-0-9]+)*)\))?",
    re.IGNORECASE,
)


def refused(message: str | None) -> bool:
    """The tool has used up its allowance for now."""
    return bool(message and _REFUSED.search(message))


def unreachable(message: str | None) -> bool:
    """The network or the provider's own service is down. That passes too."""
    return bool(message and _UNREACHABLE.search(message))


def epoch(value: Any) -> float | None:
    """A time from a tool's event stream, which counts in seconds or in milliseconds."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value / 1000 if value > 1e11 else float(value)


def iso(at: float) -> str:
    return datetime.fromtimestamp(at, UTC).isoformat(timespec="seconds")


def resets(message: str | None, now: float) -> float | None:
    """When calls work again, in seconds since 1970. None if the tool does not say."""
    try:
        at = _read(message or "", now)
    except (ValueError, KeyError, OverflowError, OSError):  # 31 February, or no such time zone
        return None
    return at if at is not None and now - JUST_NOW <= at <= now + FURTHEST else None


def _read(message: str, now: float) -> float | None:
    if found := _ISO.search(message):
        return datetime.fromisoformat(found[1]).timestamp()
    if found := _STAMP.search(message):
        return epoch(int(found[1]))
    if found := _IN.search(message):
        parts = _SPAN.findall(found[1])
        return now + sum(float(count) * _SECONDS[unit[0].lower()] for count, unit in parts)
    for found in _AT.finditer(message):
        if found["minute"] or found["half"]:  # "again 3" alone is not a time
            return _next(found, now)
    return None


def _next(found: re.Match[str], now: float) -> float:
    """The next time that the clock shows this. Without a time zone it is this Mac's clock."""
    here = datetime.fromtimestamp(now, ZoneInfo(found["zone"]) if found["zone"] else None)
    hour, half = int(found["hour"]), (found["half"] or "").lower()
    if half:
        if not 1 <= hour <= 12:
            raise ValueError("no such hour")
        hour = hour % 12 + (12 if half == "pm" else 0)
    at = here.replace(hour=hour, minute=int(found["minute"] or 0), second=0, microsecond=0)
    if found["month"]:
        month = _MONTHS.index(found["month"].lower()) + 1
        at = at.replace(year=int(found["year"] or here.year), month=month, day=int(found["date"]))
        if not found["year"] and at.timestamp() < now - JUST_NOW:
            at = at.replace(year=at.year + 1)
        return at.timestamp()
    if found["day"]:
        at += timedelta(days=(_DAYS.index(found["day"].lower()) - here.weekday()) % 7)
    if at.timestamp() < now - JUST_NOW:
        at += timedelta(days=7 if found["day"] else 1)
    return at.timestamp()


def clock(at: float, now: float) -> str:
    """The time as this Mac's clock shows it, with the day if it is not in the next 20 hours."""
    when = datetime.fromtimestamp(at)
    day = "" if at - now < 20 * 3600 else f"{when:%a} {when.day} {when:%b} at "
    return f"{day}{when:%H:%M}"
