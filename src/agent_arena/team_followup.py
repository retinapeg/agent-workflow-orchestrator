"""Fresh proposals from the original team request. Never edit or resume a run here."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from . import controls, project_intent
from .build import changed_paths, destination, git, is_test, offline_git
from .errors import ArenaError
from .events import RUN, read_events
from .runs import EVENTS_FILE, read_inbox
from .workflow import MAX_TAKES, TEAM_PLANNERS, validate

FABLE, ASTRA = TEAM_PLANNERS

_MODEL = (
    r"(?:(?:claude:)?claude[- ])?fable(?:[- ]\d+(?:[.-]\d+)*)?"
    r"|(?:(?:codex:)?gpt[- ]\d+(?:[.-]\d+)*[- ])?astra(?:[- ]\d+(?:[.-]\d+)*)?"
)
_MODELS = re.compile(
    r"(?:use|add|include|switch to|upgrade(?: (?:the )?(?:models?|team|agents?))? to) (?:the )?"
    rf"(?:(?:{_MODEL})|(?:smarter|better|stronger|more capable) models?)"
    r"(?: too| as well| to plan| (?:for|as) (?:the )?(?:planner|planning|recovery))?"
)
_TEAM = re.compile(
    r"(?:use|get|add|have|spin up|run|bring in) (?:the )?"
    rf"(?P<count>more|another|(?:optimal|best) number of|\d+|{'|'.join(controls.NUMBERS)})"
    r" (?:coding )?(?:agents?|builders?)"
    r"(?: working)?(?: on (?:this(?: work)?|it))?(?: together)?(?: as a swarm)?"
)
_UNSAFE = (
    "That team cannot be copied safely. Start a new project task with the desired constraints."
)


def _words(text: str) -> str:
    words = " ".join(text.lower().replace("’", "'").split()).rstrip(".!?")
    return project_intent.REQUEST_PREFIX.sub("", words).removesuffix(" please")


def requested(text: str) -> bool:
    """Keep ordinary steering, questions and changes to the objective out of this path."""
    if re.search(r"\bonly\b", text, re.I):
        return False
    words = _words(text)
    return bool(_MODELS.fullmatch(words) or _TEAM.fullmatch(words))


def control_like(text: str) -> bool:
    """Mixed control requests must not become builder instructions."""
    words = _words(text)
    return bool(
        _MODELS.match(words)
        or _TEAM.match(words)
        or re.match(
            r"^(?:(?:do not|don't|never|only|avoid) (?:use )?(?:fable|astra)|"
            r"(?:switch to|use|add) (?:codex|claude|gemini|gpt|more agents?)|"
            r"(?:change|set|reduce|increase|adjust|raise|lower|limit) (?:the )?"
            r"(?:budget|calls?|models?|limits?|parallelism|team size|agents?))\b",
            words,
        )
    )


def requested_model(text: str) -> str:
    """Map only the supported explicit names. Never substitute a different version."""
    choices = set()
    words = text.lower().replace("’", "'")
    for match in re.finditer(rf"\b(?:{_MODEL})\b", words):
        if re.search(
            r"\b(?:don't|not|never|avoid|without) (?:use |using )?$", words[: match.start()]
        ):
            raise controls.Clarify("Which available planner should replace the excluded model?")
        name = match[0]
        model = FABLE if "fable" in name else ASTRA
        version = re.findall(r"\d+", name)
        if version and version != re.findall(r"\d+", model):
            raise controls.Clarify(
                f"Use {model} for planning, or specify a different available model?"
            )
        choices.add(model)
    if len(choices) > 1 and re.search(rf"\b(?:{_MODEL}) or (?:{_MODEL})\b", words):
        return ""
    if len(choices) > 1:
        raise controls.Clarify("Which model should plan this team, Fable 5.2 or Astra 6.3?")
    return next(iter(choices), "")


def planner_for_task(text: str) -> str:
    """A model named in a control clause is different from a project called Astra."""
    words = text.lower().replace("’", "'")
    if re.search(rf"\b(?:(?:only use|use only|no) (?:{_MODEL})|(?:{_MODEL}) only)\b", words):
        raise controls.Clarify("Which separate provider can independently review this team's work?")
    if re.search(
        rf"\b(?:(?:use|using|choose|with|via|avoid|without|switch to|planner is) "
        rf"(?:the )?(?:{_MODEL})"
        rf"|(?:{_MODEL}) (?:for (?:planning|recovery)|as (?:the )?planner|to plan))\b",
        words,
    ):
        if re.search(
            rf"(?:{_MODEL}) (?:as|for|to) (?:the )?(?:build|review|implementation)", words
        ):
            raise controls.Clarify(
                "Choose the builder or reviewer in the plan, then confirm the planner."
            )
        return requested_model(words)
    return ""


def _original(start: dict[str, Any], target: dict[str, Any]) -> dict[str, Any]:
    raw = start.get("spec")
    if (
        not isinstance(raw, dict)
        or not raw.get("limits")
        or start.get("agent") != RUN
        or start.get("kind") != "run_started"
        or start.get("mode") != "flow"
        or start.get("seq") != 1
        or not start.get("repo")
        or start["repo"] != (target.get("project") or {}).get("path")
        or start["repo"] != raw.get("repo")
        or start.get("task") != raw.get("task")
    ):
        raise controls.Clarify(_UNSAFE)
    flow = validate(raw)
    nodes = flow.nodes
    build, review = nodes.get("build"), nodes.get("review")
    kinds = {key: node.kind for key, node in nodes.items() if node.kind != "check"}
    standard = {
        "plan": "plan",
        "build": "build",
        "merge": "merge",
        "review": "review",
        "deliver": "deliver",
    }
    if "recover" in nodes or "repair" in nodes:
        standard.update(recover="plan", repair="build")
        if not any(n["id"] == "recover" and n.get("recovery") is True for n in raw["nodes"]):
            raise controls.Clarify(_UNSAFE)
    if (
        raw != flow.spec
        or not flow.sandbox_checks
        or not flow.repo
        or kinds != standard
        or not build
        or not build.split
        or not build.require_files
        or build.takes < 2
        or not review
        or not review.independent
        or not flow.checks
        or not all(is_test(c.name, c.argv) for c in flow.checks)
        or (len(flow.checks) > 1 and not flow.check_group)
        or project_intent.repository_action(flow.task)
        or project_intent.action(flow.task, str(flow.repo)) != "change"
    ):
        raise controls.Clarify(_UNSAFE)
    if (
        not flow.repo.is_absolute()
        or not start.get("base")
        or git(flow.repo, "rev-parse", "--show-toplevel").strip() != str(flow.repo)
        or git(flow.repo, "rev-parse", "--verify", "HEAD").strip() != start["base"]
        or destination(flow.repo) != start.get("destination")
    ):
        raise controls.Clarify(
            "The project, branch or commit changed. Start a new task in the current checkout."
        )
    if target.get("state") == "done" and changed_paths(flow.repo):
        raise controls.Clarify(
            "The project has uncommitted changes. Start a new task in the current checkout."
        )
    return flow.spec


def _steering(message: str) -> None:
    if not requested(message):
        raise controls.Clarify(
            "The original run has additional instructions. Include those constraints in a new task."
        )


def prepare(
    root: Path, target: dict[str, Any], text: str, models: list[str]
) -> tuple[dict[str, Any], str, dict[str, Any]]:
    """Recheck the source, checkout, limits and steering before suggesting a separate run."""
    state = target.get("state")
    name = target.get("name")
    if (
        target.get("mode") != "flow"
        or state not in ("running", "failed", "done")
        or not isinstance(name, str)
        or not name
        or Path(name).name != name
        or name == ".."
        or not (requested(text) or (text == "Preview recovery" and state == "failed"))
    ):
        raise controls.Clarify(_UNSAFE)
    folder = root / name
    log = iter(read_events(folder / EVENTS_FILE))
    start = next(log, {})
    try:
        with offline_git():
            spec = _original(start, target)
    except controls.Clarify:
        raise
    except (ArenaError, OSError, TypeError, ValueError) as exc:
        raise controls.Clarify(_UNSAFE) from exc
    previous = False
    ended = None
    for seq, event in enumerate(log, 2):
        if event.get("seq") != seq:
            raise controls.Clarify(_UNSAFE)
        if event.get("agent") != RUN:
            continue
        kind = event.get("kind")
        if kind == "run_started" or (kind == "note" and event.get("state") == "applied"):
            raise controls.Clarify(_UNSAFE)
        if kind == "run_resumed":
            if event.get("limits") != spec["limits"]:
                raise controls.Clarify(
                    "The run limits changed. Start a new task with the intended limits."
                )
            ended = None
        elif kind == "run_finished":
            ended = event
        elif kind == "note" and event.get("what") == "note" and event.get("state") == "received":
            _steering(str(event.get("message") or ""))
            previous = True
    if (
        (ended is None) != (state == "running")
        or ended
        and (
            ended.get("time") != target.get("finished")
            or ended.get("state") != ("passed" if state == "done" else "failed")
        )
    ):
        raise controls.Clarify(_UNSAFE)
    for entry in read_inbox(folder):
        if entry.get("kind") not in ("note", "stop"):
            raise controls.Clarify(_UNSAFE)
        if entry["kind"] == "note":
            _steering(str(entry.get("value") or ""))
            previous = True
    adjust(spec, text, models)
    notice = (
        f"This is a separate run from the original commit {start['base'][:8]}. "
        "No saved result is applied. The original run and checkpoint are unchanged. "
        "Review the new limits and approve separately before any calls."
    )
    if previous:
        notice += " Earlier model and team-size notes are not replayed. Check the proposed roles."
    if state == "running":
        notice += (
            " The original team is still running and can use its existing allowance. "
            "Approving this plan starts a separate run."
        )
    return spec, notice, start["destination"]


def adjust(spec: dict[str, Any], text: str, models: list[str]) -> None:
    """Apply a single user edit to a fresh copy of a team proposal."""
    nodes = {n["id"]: n for n in spec["nodes"]}
    if (
        not {"plan", "build", "merge", "review", "deliver"} <= nodes.keys()
        or not nodes["build"].get("require_files")
        or not nodes["review"].get("independent")
    ):
        raise controls.Clarify(_UNSAFE)
    if planner := requested_model(text):
        if planner not in models:
            raise controls.Clarify(f"{planner} is unavailable. Select an available planner.")
        nodes["plan"]["model"] = planner
    if size := _TEAM.fullmatch(_words(text)):
        build = nodes["build"]
        count = size["count"]
        if count.endswith("number of"):
            build["adaptive"] = True
        else:
            takes = (
                build["takes"] + 1 if count in ("more", "another") else controls.NUMBERS.get(count)
            )
            if takes is None:
                takes = int(count) if len(count) <= 3 else 0
            if not 2 <= takes <= MAX_TAKES:
                raise controls.Clarify(f"Choose between 2 and {MAX_TAKES} builders for a team.")
            build["takes"] = takes
            build.pop("adaptive", None)
            if build.get("models"):
                build["models"] = build["models"][:takes]
