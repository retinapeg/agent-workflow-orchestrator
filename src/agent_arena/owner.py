"""Code that a project's notes keep for its owner.

A planner reads the notes before any builder starts and names the kept functions that a request
needs. Stage then stops and asks. Permission is one line in the request that the owner approves.
It names exact functions and covers one run. Agent text, notes and mail never count.
"""

from __future__ import annotations

import contextlib
import json
import re
from pathlib import Path, PurePosixPath
from typing import Any

from . import handoffs
from .errors import ArenaError

ALLOWED = "Owner work allowed in this run:"
EXCEPT = f'except names on a task line starting "{ALLOWED}"'
NO_PLANNER = (
    "The builder starts straight away. No planner checks first whether your notes keep some of "
    "this code for you."
)
PLAN = f"""

Read the project's notes first (AGENTS.md, HANDOFF.md, the README and files they name) for
code kept for the owner. If the request cannot be finished without writing that code, do not
plan the rest. Reply with this object alone, naming every such function the request needs:
{{"reserved":[{{"file":"src/example.py","functions":["name"],"source":"HANDOFF.md"}}]}}
"source" is the project file that says so. Stage then stops before building and asks the owner.
Only a line in the task starting "{ALLOWED}" gives permission, for the names on it alone.
A broad goal, a failing test or your own judgement never does."""


def allowed(task: str) -> list[str]:
    """The exact functions that the approved request allows, as ``file::function``."""
    lines = [s.strip() for s in task.splitlines() if s.strip().startswith(ALLOWED)]
    if not lines:
        return []
    try:
        names = json.loads(lines[0].removeprefix(ALLOWED))
    except ValueError:
        names = None
    if (
        len(lines) != 1
        or not isinstance(names, list)
        or not names
        or not all(isinstance(name, str) and name.count("::") == 1 for name in names)
    ):
        raise ArenaError(f'Write permission on one line: {ALLOWED} ["relative/file.py::function"]')
    return names


def withdraw(task: str) -> str:
    """A request copied from an earlier run has to ask again."""
    if ALLOWED not in task:
        return task
    kept = [line for line in task.splitlines() if not line.strip().startswith(ALLOWED)]
    return "\n".join(kept).strip()


def allow(task: str, code: list[dict[str, Any]]) -> str:
    """The same request with the owner's permission written into it."""
    names = [*allowed(task), *(f"{item['file']}::{n}" for item in code for n in item["functions"])]
    return f"{withdraw(task)}\n\n{ALLOWED} {json.dumps(list(dict.fromkeys(names)))}"


# A list that names code without the agreed keys, such as {"reserved": ["core.py::value"]}.
_NAMES_CODE = re.compile(
    r'::|"functions?"|\w\.(?:py|pyi|[cm]?jsx?|[cm]?tsx?|go|rs|rb|java|kt|swift|c|cc|cpp|h|hpp|cs|php|'
    r"sh|sql|r|jl|lua|scala|ipynb)\b"
)


def _unnamed() -> ArenaError:
    return ArenaError(
        "The planner says this needs code kept for you, but did not name the file and functions."
    )


_STRAIGHT = str.maketrans("“”„‘’", '"""\'\'')  # curly quotes are not JSON
# The same claim without JSON, such as "reserved:" with a list of files under it.
_LOOSE = re.compile(r"\breserved\w*[\"']?\s*:\s*(?:-\s*)?[\[{\s]*(?:file|functions?)\s*:", re.I)
# A reply that opens with one of these words as a key or a heading is a blocker and no plan.
_REFUSES = re.compile(r"reserved|blocked|owner|kept", re.I)
_OPENS = re.compile(r"\s*(?:```\w*\s*)?[\[{\s\"']*(?:reserved|blocked)\w*[\"']?\s*:", re.I)


def _alone(text: str) -> Any:
    """The data that a reply consists of, or None for a reply in words."""
    whole = re.sub(r"\A\s*```\w*\s|```\s*\Z", "", text)
    for said in (whole, whole.translate(_STRAIGHT)):
        with contextlib.suppress(ValueError, RecursionError):
            return json.loads(said)
    return None


def _claim(text: str) -> Any:
    """What the planner says is kept. Sample data inside a plan in prose is not a claim.

    Other braces may come before it. One that cannot be read stops the run too, because a
    missed claim would hand the owner's code to a builder.
    """
    answer = _alone(text)
    # The agreed list under another key or under none.
    for items in answer.values() if isinstance(answer, dict) else [answer]:
        if (
            isinstance(items, list)
            and items
            and all(
                isinstance(item, dict)
                and {"file", "functions"} <= item.keys() <= {"file", "functions", "source"}
                for item in items
            )
        ):
            return items
    if claim := _stated(text):
        return claim
    return _stated(text.translate(_STRAIGHT))


def _stated(text: str) -> Any:
    for brace in re.finditer(r"\{", text):
        try:
            answer, end = json.JSONDecoder().raw_decode(text, brace.start())
        except (ValueError, RecursionError):
            continue
        claim = answer.get("reserved")
        parts = answer.get("parts")
        planned = isinstance(parts, list) and any(isinstance(part, dict) for part in parts)
        alone = re.fullmatch(r"\s*(?:```\w*\s*)?", text[: brace.start()]) and not text[end:].strip(
            "` \n"
        )
        named = all(
            isinstance(item, dict) and {"file", "functions"} <= item.keys()
            for item in (claim if isinstance(claim, list) else [claim])
        )
        if claim and (named or planned or alone):
            return claim
        if claim and _NAMES_CODE.search(json.dumps(claim)):
            raise _unnamed()
    if _LOOSE.search(text) or re.search(
        r"""(["'])reserved\1\s*:\s*[\[{][^\]}]*(["'])(?:functions?|file)\2""", text, re.I
    ):
        raise _unnamed()
    return None


def refusal(text: str) -> str:
    """Why a planner sent a blocker instead of a plan, or nothing if it sent a plan.

    A single builder would be handed any reply as its plan, so a blocker in an unexpected shape
    has to be noticed by that shape. Prose alone never decides.
    """
    answer = _alone(text)
    if isinstance(answer, dict):
        if answer.get("blocked"):
            return blocker(answer["blocked"])
        if "parts" not in answer and any(v and _REFUSES.search(k) for k, v in answer.items()):
            raise _unnamed()
    elif answer is None and _OPENS.match(text.translate(_STRAIGHT)):
        raise _unnamed()
    return ""


def blocker(value: object) -> str:
    if isinstance(value, dict):
        value = value.get("reason")
    if isinstance(value, str) and value.strip():
        return value.strip()[:1200]
    return "The planner reported a blocker without a usable reason."


def keeps(reason: str) -> bool:
    """Whether a blocker is about code kept for the owner. No other agent may overrule that."""
    return bool(re.search(r"\b(?:owner|reserved|kept (?:for|by)|keeps?|by hand)\b", reason, re.I))


def reserved(text: str, task: str) -> list[dict[str, Any]]:
    """The kept code that a planner's reply says the request needs, less what it allows."""
    claim = _claim(text)
    if not claim:
        return []
    given = allowed(task)
    found = []
    for item in claim if isinstance(claim, list) else [claim]:
        names = item.get("functions") if isinstance(item, dict) else None
        if not isinstance(names, list) or not names:
            raise _unnamed()
        file = handoffs._paths([item.get("file")], "The planner's list of kept code")[0]
        names = [str(name).partition("(")[0].strip() for name in names]
        if not file.isprintable() or not all(
            re.fullmatch(r"[^\W\d][\w.$]{0,79}", name) for name in names
        ):
            raise _unnamed()
        if left := [name for name in dict.fromkeys(names) if f"{file}::{name}" not in given]:
            found.append({"file": file, "functions": left, "source": str(item.get("source") or "")})
    return found


def _listed(item: dict[str, Any]) -> str:
    names = [f"{name}()" for name in item["functions"][:12]]
    if len(item["functions"]) > 12:
        names.append(f"{len(item['functions']) - 12} more")
    return " and ".join(filter(None, [", ".join(names[:-1]), names[-1]])) + f" in {item['file']}"


def words(code: list[dict[str, Any]]) -> str:
    return " and ".join(_listed(item) for item in code)


def granted(task: str) -> str:
    """The permission in a request, in words, for the screen that asks for approval."""
    files: dict[str, list[str]] = {}
    for name in allowed(task):
        file, _, function = name.partition("::")
        files.setdefault(file, []).append(function)
    return words([{"file": file, "functions": names} for file, names in files.items()])


# "Go ahead", "let the agents do it" and "make the tests pass" would meet the same stop again.
_SAME_AGAIN = re.compile(
    r"(?:\W*\b(?:yes|ok(?:ay)?|sure|fine|please|just|go|ahead|on|do|it|this|that|them|these|those|"
    r"all|both|let|allow|permit|approve|the|my|agents?|to|can|you|i|may|write|fix|finish|complete|"
    r"build|implement|make|get|run|try|again|retry|continue|carry|proceed|for|one|time|once|me|and|"
    r"now|then|so|functions?|code|tests?|pass(?:ing)?|work(?:ing)?|green|done|project|app|repo|"
    r"everything|rest|failing|broken|missing|yeah|yep|yup|they|codex|claude|anyway|allowed|have|"
    r"permission|happy|are|be|good|s|re|m)\b)+\W*",
    re.I,
)
_ABOUT_IT = re.compile(
    r"\b(?:allow\w*|let|permi\w+|may|write|implement|finish|complete|fix|do)\b", re.I
)


def _whole(names: list[str]) -> re.Pattern[str]:
    return re.compile(rf"(?<![\w.])(?:{'|'.join(map(re.escape, names))})(?!\w)")


def mentioned(text: str, code: list[dict[str, Any]]) -> bool:
    """Whether a message in the stopped run is about the kept code and not another task."""
    # With log() kept, "change the logo" is another task. With add() kept, "add a page" is too.
    names = [name for item in code for name in item["functions"]]
    exact = [*(item["file"] for item in code), *(f"{name}(" for name in names)]
    return (
        any(name in text for name in exact)
        or bool(_whole(names).search(text) and _ABOUT_IT.search(text))
        or bool(_SAME_AGAIN.fullmatch(text))
    )


def _said_at(item: dict[str, Any], root: Path) -> int:
    """The line of the project's notes that mentions this code, or 0. Links never count."""
    source = item["source"]
    if not source or not handoffs.editable_path(root, source):
        return 0
    try:
        notes = (root / source).read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return 0
    function, file = _whole(item["functions"]), _whole([PurePosixPath(item["file"]).name])
    keeps = re.compile(
        r"\b(?:owner|i|my|mine|myself|keeps?|kept|reserved?|leave|do not|don't)\b", re.I
    )
    # The line that keeps the function comes first, then any that names it, then the file.
    found = [
        (not function.search(line), not keeps.search(line), n)
        for n, line in enumerate(notes, 1)
        if function.search(line) or file.search(line)
    ]
    return min(found)[-1] if found else 0


def message(code: list[dict[str, Any]], root: Path) -> str:
    """What stopped, where and what next, in Stage's words. A model's words are not evidence."""
    said = []
    for item in code:
        if line := _said_at(item, root):
            said.append(f"{item['source']} (line {line}) keeps {_listed(item)} for you.")
        else:
            said.append(
                f"The planner says your notes keep {_listed(item)} for you. "
                "Stage could not find the line that says so."
            )
    it = "it" if sum(len(item["functions"]) for item in code) == 1 else "them"
    return (
        f"Stopped before building. {' '.join(said)} Write {it} yourself and send the task again, "
        f"or allow the agents to write {it} for one run."
    )
