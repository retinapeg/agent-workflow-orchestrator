"""Pure verdict parsing, rejection finding selection, and live-note reply formatting."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence

from .agents import AgentResult
from .errors import ProviderError
from .replies import extract_json_object, unique_fields
from .swarm import extract_final

_POSITIVE_FINDING_RE = re.compile(
    r"\b(correct|accurate|right|valid|sound|clean|good|well[- ]structured|passes|passed|"
    r"matches|verified|confirmed|succeeded|clear|complete)\b",
    re.IGNORECASE,
)
_DEFECT_FINDING_RE = re.compile(
    r"\b(not|no|never|neither|nor|missing|lacks?|lacking|failed|fails?|failure|wrong|error|errors|"
    r"bug|bugs|leak|leaks|leaked|exceed\w*|excessive|without|instead|unmet|incomplete|must|should|"
    r"needs?|required?|requires|omit\w*|absent|broken|incorrect|inaccurate|invalid|unsound|"
    r"unclear|mismatch\w*|conflict\w*|cannot|can't|didn't|doesn't|isn't|aren't|wasn't|weren't|"
    r"won't|stale|unverified|untested|however|but|yet|although|though|except|only)\b",
    re.IGNORECASE,
)


def first_nonempty_line(text: str, limit: int = 300) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()[:limit]
    return ""


def primary_rejection_finding(findings: Sequence[str]) -> str:
    """Select the first unmet requirement rather than a leading positive acknowledgement."""
    cleaned = [str(item).strip() for item in findings if str(item).strip()]
    if not cleaned:
        return "It was not approved, and no reason was given."
    if len(cleaned) == 1:
        return cleaned[0]
    for item in cleaned:
        if _DEFECT_FINDING_RE.search(item) or not _POSITIVE_FINDING_RE.search(item):
            return item
    return cleaned[0]


def read_verdict(
    result: AgentResult, *, allow_reply: bool = False, require_scope: bool = False
) -> tuple[bool, list[str]] | None:
    """Only a successful, single, unambiguous verdict can grant approval.

    Findings are blocking by contract. Never try to infer approval from prose, a
    substring of a longer message, or the last occurrence of a duplicate key.
    """
    if result.ok is not True or result.error is not None or not isinstance(result.text, str):
        return None
    try:
        data = json.loads(result.text, object_pairs_hook=unique_fields)
    except (ValueError, TypeError, RecursionError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("approved"), bool):
        return None
    if require_scope:
        if "scope_ok" in data and type(data["scope_ok"]) is not bool:
            return None
        if not data.pop("scope_ok", False) and data["approved"]:
            return None
    if allow_reply and "reply" in data:
        reply = data.pop("reply")
        if not isinstance(reply, str) or not reply.strip():
            return None
        if data["approved"] and (
            _DEFECT_FINDING_RE.search(reply)
            or re.search(r"\b(reject\w*|refus\w*|unsafe)\b", reply, re.I)
        ):
            return None
    if data.keys() != {"approved", "findings"} or not isinstance(data["findings"], list):
        return None
    if any(not isinstance(item, str) or not item.strip() for item in data["findings"]):
        return None
    findings = [item.strip() for item in data["findings"]]
    if data["approved"] and findings:
        return None
    if not data["approved"] and not findings:
        findings = ["It was not approved, and no reason was given."]
    return data["approved"], findings


def format_note_reply(raw_text: str, detail: str, outcome: str) -> tuple[str, str]:
    """Extract ``(readable_reply, raw_json)`` from a responder step's output."""
    text = raw_text.strip()
    if text:
        try:
            data = extract_json_object(text)
        except ProviderError:
            data = None
        if isinstance(data, dict):
            raw_json = json.dumps(data, indent=2)
            if "approved" in data and outcome not in ("pass", "fail"):
                return detail or "No valid verdict.", raw_json
            explicit_reply = str(data.get("reply") or data.get("answer") or "").strip()
            if explicit_reply:
                return explicit_reply[:600], raw_json
            raw_findings = data.get("findings")
            findings = (
                [str(item).strip() for item in raw_findings if str(item).strip()]
                if isinstance(raw_findings, list)
                else []
            )
            if findings:
                if data.get("approved") is False:
                    return primary_rejection_finding(findings)[:600], raw_json
                return "; ".join(findings)[:600], raw_json
            if isinstance(data.get("approved"), bool):
                verdict_word = "Approved." if data["approved"] else "Did not approve."
                combined = f"{verdict_word} {detail}".strip() if detail else verdict_word
                return combined[:600], raw_json
            return (detail or first_nonempty_line(text, 400)), raw_json
        final = extract_final(text)
        if final:
            return final[:600], ""
        prose = re.sub(r"```[\s\S]*?```", "", text).strip()
        if prose:
            first_para = prose.split("\n\n")[0].strip()
            return " ".join(first_para.split())[:600], ""
    if detail:
        return detail[:600], ""
    return ("Completed step." if outcome == "pass" else f"Step ended ({outcome})."), ""
