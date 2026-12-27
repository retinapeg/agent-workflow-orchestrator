"""Fresh proposals from the original team request. Never edit or resume a run here."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from . import controls, owner, project_intent
from .build import changed_paths, destination, git, is_test, offline_git
from .errors import ArenaError
from .events import RUN, read_events
from .runs import EVENTS_FILE, read_inbox
from .workflow import (
    MAX_TAKES,
    TEAM_PLANNERS,
    affordable_repairs,
    recovery_calls,
    validate,
)

FABLE, ASTRA = TEAM_PLANNERS

_MODEL = (
    r"(?:(?:claude:)?claude[- ])?fable(?:[- ]\d+(?:[.-]\d+)*)?"
    r"|(?:(?:codex:)?gpt[- ]\d+(?:[.-]\d+)*[- ])?astra(?:[- ]\d+(?:[.-]\d+)*)?"
)
_MODELS = re.compile(
    r"(?:use|add|include|switch to|upgrade(?: (?:the )?(?:models?|team|agents?))? to) "
    r"(?:the |an? )?"
    rf"(?:(?:{_MODEL})|(?:smarter|better|stronger|more capable) models?)"
    r"(?: too| as well| to plan| (?:for|as) (?:the )?(?:planner|planning|recovery))?"
)
_COUNT = rf"(?:\d+|{'|'.join(controls.NUMBERS)})"
_TEAM = re.compile(
    r"(?:(?:use|get|add|have|spin up|run|bring in|make it|"
    r"(?:change|switch|resize)(?: (?:it|the plan|the team))? to) "
    rf"|(?={_COUNT} builders?\b))(?:the |only |a (?=single ))?(?:"
    rf"(?P<count>(?:{_COUNT} )?more|another|(?:optimal|best) number of|{_COUNT})"
    r" (?:coding |parallel )?(?:agents?|builders?)\b"
    r"|(?:a )?(?:swarm|team)(?: of (?:coding )?agents?)?)"
    r"(?: working)?(?: on (?:this(?: work)?|it))?(?: together)?(?: as a swarm)?(?: instead)?"
)
_UNSAFE = "This plan cannot be changed that way, so start a new task that asks for it."


# "Can we have more agents?" asks for them as much as "use more agents" does.
_WE = re.compile(
    r"^(?:(?:can|could|shall|should) we|let's|(?:we|i|you|it) (?:need|want|should (?:have|use))|"
    r"i(?:'d| would) (?:like|prefer))(?: to)? (?!(?:be|do|not|see|know)\b)"
)
_VERB = re.compile(
    r"^(?:use|get|add|have|run|bring|spin|switch|upgrade|make|put|start|create|tag)\b"
)


def _words(text: str) -> str:
    words = " ".join(text.lower().replace("’", "'").split()).rstrip(".!?")
    words = project_intent.REQUEST_PREFIX.sub("", words).removesuffix(" please")
    if (asked := _WE.match(words)) and (rest := words[asked.end() :]):
        return rest if _VERB.match(rest) else f"use {rest}"
    return words


def requested(text: str) -> bool:
    """Keep ordinary steering, questions and changes to the objective out of this path."""
    if re.search(r"\bonly\b", text, re.I):
        return False
    words = _words(text)
    return bool(_MODELS.fullmatch(words) or _TEAM.fullmatch(words))


def size_edit(text: str) -> bool:
    """Catch a requested builder count even alongside a limit or another instruction."""
    for clause in re.split(r"[.!?;,]\s+| and ", text, flags=re.I):
        team = _TEAM.match(_words(clause))
        if team and team["count"]:
            return True
    return False


def control_like(text: str) -> bool:
    """Mixed control requests must not become builder instructions."""
    words = _words(text)
    team = _TEAM.match(words)
    return bool(
        _MODELS.match(words)
        or (
            team
            and not re.match(
                r" (?!(?:and|to|for|on|so|with|if|when|now|instead)\b)", words[team.end() :]
            )
        )
        or _PACE.fullmatch(words)
        or re.match(
            r"^(?:(?:do not|don't|never|only|avoid) (?:use )?(?:fable|astra)|"
            r"(?:switch to|use|add) (?:codex|claude|gemini|gpt|more agents?)|"
            r"(?:change|set|reduce|increase|adjust|raise|lower|limit) (?:the )?"
            r"(?:budget|calls?|models?|limits?|parallelism|team size|agents?))\b",
            words,
        )
        or _ALLOWANCE.fullmatch(words)
    )


# What a run is made of. Agents at work can change none of it.
_RUN = re.compile(r"\b(?:agents?|builders?|reviewers?|planner|models?|effort|budget)\b", re.I)
_KNOWN = {"claude", "codex", "gemini", "gpt", "opus", "sonnet", "haiku", "fable", "astra"}
# "Use a cheaper model" would change the run. "Load the model from disk" is about the project.
_ALTERS = re.compile(
    r"\b(?:use|using|try|add|switch|swap|change|bring in|more|fewer|less|another|extra|remove|drop|"
    r"skip|raise|lower|increase|reduce|set (?!of\b)(?=\w+ \w)|no|better|smarter|cheaper|faster|"
    r"stronger|higher|max)\b",
    re.I,
)
_HALT = re.compile(
    r"(?:stop|pause|cancel|abort|kill|halt|quit|end|restart|start (?:over|again)|wait|hold on)"
    r"(?: (?:the|this|that|it|run|team|everything|all|agents?|after|current|step|now|here|for|a|"
    r"minute|moment|bit|sec|second))*"
)
# "Stop working" and "cancel the job" may be meant for the run or for something in the project.
_HALT_WORK = re.compile(
    r"(?:stop|pause|cancel|abandon|end|start (?:over|again)|restart|hang on|forget it|never mind)"
    r"(?: (?:the|this|that|it|all|build(?:ing)?|job|task|work(?:ing)?|what|you|you're|are|doing|"
    r"from|scratch|beginning|a|minute|moment|sec(?:ond)?|please|now))*"
)
# "Allow two more repairs" and "give it more time". "Add more time to the countdown" is a task.
_ALLOWANCE = re.compile(
    r"(?:allow|grant|add|take|increase|extend|raise|reduce|lower|(?:give|let) (?:it|them|this|the "
    r"(?:run|team|agents?|builders?))(?: have)?)"
    rf" (?:(?:the|an?|some|{_COUNT}) )*(?:(?:more|extra|another|further|less|fewer) )?"
    r"(?:(?:repair|call|round|time|dollar) )?(?:repairs?|retr(?:y|ies)|rounds?|attempts?|time|"
    r"minutes?|hours?|limits?|deadline|calls?|budget)|let (?:it|them) run longer"
    r"|(?:no more|fewer|less) (?:repairs?|retries|rounds?|calls?|time)"
)
# "Use at most 5 minutes" sets a limit. "Refresh every 5 minutes" is about the project.
_LIMITS = re.compile(
    r"\b(?:limits?|max(?:imum)?|(?:at|the) most|(?:no|not) more than|up to|within|cap|budget|spend|"
    r"stop after|use|using|allow|only|another|in total)\b"
)
# "Push it onto the stack" and "merge defaults into config" can be about the code.
_GIT = re.compile(
    r"\b(?:branch(?:es)?|pull requests?|pr'?s?|commits?|origin|upstream|remote|git(?:hub|lab)?)\b"
    r"|#\d+|^(?:merge|push|publish|switch|check ?out|rebase|pull)\b.*\b(?:main|master|staging|"
    r"testing|develop)\b(?!-)"
    r"|^(?:push|publish)(?: (?:it|this|that|them|now|when|done|everything|all|the|my|changes?|"
    r"code|fix(?:es)?))*$"
)
# "Finish by 5pm" and "make the agents cheaper". Neither is a change to the project.
_PACE = re.compile(
    r"(?:finish|wrap|hurry|get|be)(?: (?:it|this|everything|up|done|finished|ready))*"
    r" (?:by|before|in|within|under) (?:\d|the end of|midnight|noon|tonight|tomorrow|an hour).*"
    r"|(?:make|keep) (?:it|this|the (?:run|team|agents?|builders?|reviewers?)) (?:run |work )?"
    r"(?:cheap|quick|fast|smart)(?:er)?|hurry(?: up)?|(?:go|work|be) (?:faster|quicker|cheaper)"
)
_BRANCH = (
    r"(?:(?:an?|its|another|the|my|your|new|own|separate|different|other|feature) )+(?:[\w/-]+ )?"
    r"branch(?=$|[.,;]| (?:for|called|named|and|first|so|with|before|instead|then|to)\b)"
)
# What a run has to reach before "push it" or "merge it" can be about Git.
_ONCE = (
    r"(?:when|once|after|if|as soon as) (?:it|you|that|this|everything|all|"
    r"(?:the |your )?(?:tests?|checks?|build|review\w*|run|team|agents?|work|changes?|fix))"
)
# "When it's done push it to main", "merge it", "make a PR", "commit this" and "tag a release".
_THEN_GIT = re.compile(
    rf"\b(?:(?:make|create|start|open|use|switch|cut|check ?out)(?: to)?|on|to|into|in) {_BRANCH}"
    r"|^switch branch(?:es)?$|^rebase\b|^pull (?:the )?(?:latest|newest|new changes|from)\b"
    r"|^(?:tag|release|deploy|ship) (?:it|this|that)\b"
    r"|^(?:tag|make|cut|create|do|publish) (?:an? |the )?(?:new )?release"
    r"(?=$| (?:for|called|when|once)\b)"
    rf"|(?:^|\b(?:then|and) .*?|\b{_ONCE}\b.*?)\b(?:push|merge)"
    r"(?: (?:it|this|that|them|everything))?"
    r"(?= to (?:main|master|github|origin)\b| (?:when|once|if)\b|$)"
    r"|\b(?:make|open|raise|create) (?:an? |the )?(?:pr|pull request)\b"
    r"|^commit (?:it|this|that|everything|your|what|as|(?:the|my|all) (?:changes?|work|code))\b"
)
_NO_GIT = "Agents cannot push, merge or switch branches, so this was not sent."
_NO_STOP = "A note cannot stop a run, so use Pause or Stop above instead."


def undeliverable(text: str) -> str:
    """One sentence for a message no agent can ever act on, whichever route it came by."""
    if _HALT.fullmatch(_words(text)):
        return _NO_STOP
    if project_intent.repository_action(text) and _GIT.search(_words(text)):
        return _NO_GIT
    if requested(text):
        return "A run keeps the models and team you approved, so this was not sent."
    return ""


# "Opus please", "let codex do the css" and "the reviewer should be opus" name who does the work.
_HIRES = (
    r"\b(?:let|have|get|give|put|want|prefer|rather|make|use|using|try|with|to|on|be) "
    r"(?:[\w']+ ){{0,3}}?(?:{0})\b|\b(?:{0}) (?:please|instead|should|for|on)\b"
    r"|^(?:can|could|should) (?:{0})\b"
)
_TEAM_WISH = re.compile(
    r"\b(?:want|need|have|let|put|with|use|add) "
    rf"(?:an?|another|a second|(?:one )?more|fewer|{_COUNT}) (?:\w+ )?"
    r"(?:agents?|builders?|reviewers?)(?=$|[.,;]| (?:to|for|on|and|please|who|instead)\b)"
    r"|\b(?:high|higher|low|lower|max|maximum|medium|full|more|less) effort\b"
    r"|\beffort (?:should|to|at)\b|\bspend (?:less|more)\b"
    rf"|\b{_COUNT} (?:agents?|builders?|reviewers?) (?:is|are) (?:enough|plenty|fine)\b",
    re.I,
)


def about_run(text: str, models: list[str]) -> str:
    """Why a message may be about the run itself, in one sentence he can overrule.

    A project task or question goes through, so this returns nothing for it.
    """
    if project_intent.repository_action(text) or _THEN_GIT.search(_words(text)):
        return _NO_GIT
    halt = re.sub(r"^(?:you can|(?:ok(?:ay)?,? )?that's enough,?) ?", "", _words(text))
    if not halt or _HALT_WORK.fullmatch(halt):
        return _NO_STOP
    kept = "A run keeps the models, team, limits and steps you approved, so this was not sent."
    names = _KNOWN | {word for model in models for word in re.findall(r"[a-z]{4,}", model.lower())}
    said = re.sub(  # "the User model" is code
        r"(?<=\w )([A-Z]\w+) models?\b", lambda m: m[0] if m[1].lower() in names else m[1], text
    )
    named = _RUN.search(said) or names & set(re.findall(r"[a-z]+", said.lower()))
    if named and _ALTERS.search(said) and not project_intent.goal(text):
        return kept
    if _TEAM_WISH.search(said) or re.search(_HIRES.format("|".join(sorted(names))), said, re.I):
        return kept
    try:
        explicit = bool(controls.parse(text, models).explicit)
    except controls.Clarify:
        explicit = True
    explicit = explicit and (len(text.split()) < 4 or bool(_LIMITS.search(_words(text))))
    return kept if explicit or control_like(text) or controls.limit_edit(text) else ""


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


def planner_role(text: str) -> str:
    """A named role in a follow-up narrows the change to that step."""
    words = _words(text)
    if re.search(r"\b(?:for|as) (?:the )?recovery\b", words):
        return "recover"
    if re.search(r"\b(?:to plan|(?:for|as) (?:the )?(?:planner|planning))\b", words):
        return "plan"
    return ""


def planner_for_task(text: str) -> str:
    """A model named in a control clause is different from a project called Astra."""
    words = text.lower().replace("’", "'")
    if re.search(rf"\b(?:(?:only use|use only|no) (?:{_MODEL})|(?:{_MODEL}) only)\b", words):
        raise controls.Clarify("Which separate provider can independently review this team's work?")
    if re.search(
        rf"\b(?:(?:use|using|choose|with|via|avoid|without|switch to|planner is) "
        rf"(?:the )?(?:{_MODEL})"
        rf"|(?:{_MODEL}) (?:for (?:the )?(?:planning|recovery)|as (?:the )?planner|to plan))\b",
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
        if flow.merge and flow.spec.get("overnight") and "recover" not in nodes:
            del standard["recover"]  # overnight, merged work is repaired without a planner too
        elif not any(n["id"] == "recover" and n.get("recovery") is True for n in raw["nodes"]):
            raise controls.Clarify(_UNSAFE)
        if not flow.merge:  # validate() already requires the exact guided single-builder graph.
            del standard["merge"]
            if "plan" not in nodes:
                del standard["plan"]
    if (
        raw != flow.spec
        or not flow.sandbox_checks
        or not flow.repo
        or kinds != standard
        or not build
        or ("merge" in standard and not (build.split and build.require_files and build.takes >= 2))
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
    return {**flow.spec, "task": owner.withdraw(flow.task)}


def _steering(message: str) -> None:
    if not requested(message):
        raise controls.Clarify(
            "This run was given extra notes, so start a new task that includes them instead."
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
    change = adjust(spec, text, models)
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
    return spec, notice + change, start["destination"]


def check_delegation(task: str) -> None:
    if re.search(
        r"\b(?:solo\b|(?:one|single|1) (?:agent|builder)\b|"
        r"(?:no|do not|don't|must not|never|without|avoid) "
        r"(?:(?:use|using|start|add|spawn|spin up|create|run|involve) )?"
        r"(?:(?:the|a|any|new|more|extra|additional|other|parallel) )*"
        r"(?:split|divid|delegat|team|swarm|(?:sub[- ]?)?agent|builder))",
        task.replace("’", "'"),
        re.I,
    ):
        raise controls.Clarify("The current task restricts delegation. Start a new team task.")


def _share(spec: dict[str, Any], takes: int) -> None:
    """Convert a fresh copy of a guided build, preserving its exact task and gates."""
    flow = validate(spec)
    if flow.merge or not flow.nodes["recover"].recovery:
        raise controls.Clarify(_UNSAFE)
    nodes = spec["nodes"]
    build = next(n for n in nodes if n["id"] == "build")
    if flow.start == "build":
        recovery = next(n for n in nodes if n["id"] == "recover")
        nodes.insert(0, {"id": "plan", "kind": "plan", "model": recovery["model"]})
        spec["edges"].insert(0, {"from": "plan", "to": "build"})
    build.update(takes=takes, split=True, require_files=True)
    nodes.insert(nodes.index(build) + 1, {"id": "merge", "kind": "merge"})
    next(e for e in spec["edges"] if e["from"] == "build")["from"] = "merge"
    spec["edges"].append({"from": "build", "to": "merge"})


def adjust(spec: dict[str, Any], text: str, models: list[str]) -> str:
    """Apply a single user edit to a fresh copy of a team proposal."""
    nodes = {n["id"]: n for n in spec["nodes"]}
    single = nodes.get("recover", {}).get("recovery") and "merge" not in nodes
    if not {"build", "review", "deliver"} <= nodes.keys() or not nodes["review"].get("independent"):
        raise controls.Clarify(_UNSAFE)
    if not single and (
        not {"plan", "merge"} <= nodes.keys() or not nodes["build"].get("require_files")
    ):
        raise controls.Clarify(_UNSAFE)
    if planner := requested_model(text):
        if planner not in models:
            raise controls.Clarify(f"{planner} is unavailable. Select an available planner.")
        if "plan" in nodes and planner_role(text) != "recover":
            nodes["plan"]["model"] = planner
    change = ""
    if size := _TEAM.fullmatch(_words(text)):
        check_delegation(spec["task"])
        build = nodes["build"]
        count = size["count"] or "optimal number of"
        adaptive = count.endswith("number of")
        if adaptive and build.get("adaptive"):
            raise controls.Clarify(
                "This team already picks how many agents it needs, so nothing was changed."
            )
        if adaptive:
            takes = build.get("takes", 2)
        else:
            number, _, more = count.partition(" ")
            if count in ("more", "another"):
                number, more = "1", "more"
            takes = (
                int(number)
                if number.isdigit() and len(number) <= 3
                else controls.NUMBERS.get(number, 0)
            )
            if more and takes:
                takes += build.get("takes", 1)
            if not 2 <= takes <= MAX_TAKES:
                raise controls.Clarify(f"Choose between 2 and {MAX_TAKES} builders for a team.")
        limits = spec["limits"]
        old = limits["calls"]
        routes = [e for e in spec["edges"] if e["to"] == "recover" and e["from"] != "review"]
        # Overnight the repairs have no number, and their calls come with the hours.
        repairs = max((e.get("max") or 1 for e in routes), default=1)
        original = recovery_calls(build.get("takes", 1), repairs, planned="plan" in nodes)
        if spec.get("suggested_limits") and old == original:
            limits["calls"] = recovery_calls(takes, repairs, planned=True)
            if single:
                limits["parallel"] = min(takes, 4)
            if limits["calls"] != old:
                change = (
                    f" This proposal changes the maximum from {old} to {limits['calls']} calls."
                )
        if routes:
            repairs = affordable_repairs(limits["calls"], takes, repairs, planned=True)
            if repairs < 1:
                raise controls.Clarify(
                    "This team cannot fit a repair within the current call limit."
                )
            for route in routes:
                if "max" in route:
                    route["max"] = repairs
        if single:
            _share(spec, takes)
        if adaptive:
            build["adaptive"] = True
        else:
            build["takes"] = takes
            build.pop("adaptive", None)
            if build.get("models"):
                build["models"] = build["models"][:takes]
    return change
