"""Deterministic local intent resolution, role-conflict detection, and proposal binding.

This module makes **zero provider calls**. Both the HTTP server and Stage use it so that
routing, role-instruction safety, graph edits, local run Q&A, and proposal revision checks
have one source of truth.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from . import (
    catalog,
    controls,
    ending,
    events,
    owner,
    project_intent,
    projects,
    registry,
    team_followup,
    workflows,
)
from .ask import folder_identity, format_usd
from .build import NO_BRANCH, destination, git, offline_git
from .errors import ArenaError
from .history import History
from .runs import EVENTS_FILE
from .workflow import (
    GATES,
    LIMIT_RANGES,
    MAX_TAKES,
    TEAM_PLANNERS,
    Node,
    affordable_repairs,
    open_limits,
    recovery_calls,
)

_STOPWORDS = frozenset(
    {
        "a",
        "about",
        "above",
        "after",
        "again",
        "all",
        "also",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "before",
        "between",
        "both",
        "but",
        "by",
        "can",
        "check",
        "clear",
        "clearly",
        "concise",
        "do",
        "does",
        "done",
        "each",
        "end",
        "every",
        "exact",
        "for",
        "from",
        "give",
        "given",
        "how",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "just",
        "keep",
        "line",
        "make",
        "may",
        "model",
        "more",
        "must",
        "never",
        "no",
        "not",
        "of",
        "on",
        "one",
        "only",
        "or",
        "other",
        "our",
        "out",
        "output",
        "pad",
        "person",
        "plain",
        "plainly",
        "please",
        "put",
        "question",
        "rely",
        "reply",
        "result",
        "results",
        "right",
        "role",
        "run",
        "say",
        "should",
        "show",
        "so",
        "some",
        "someone",
        "starts",
        "step",
        "steps",
        "such",
        "task",
        "team",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "through",
        "to",
        "tool",
        "tools",
        "up",
        "use",
        "using",
        "verify",
        "very",
        "was",
        "way",
        "we",
        "were",
        "what",
        "when",
        "where",
        "whether",
        "which",
        "while",
        "who",
        "will",
        "with",
        "without",
        "work",
        "working",
        "works",
        "write",
        "you",
        "your",
    }
)

# Framing phrases characteristic of reusable persona / method guidance rather than a one-off task.
_ROLE_FRAMING = re.compile(
    r"\b("
    r"you are|your role|your job is to review|"
    r"as a (?:reviewer|verifier|planner|researcher|engineer|lead)|"
    r"when (?:answering|reviewing|verifying|checking|solving|building|planning)|"
    r"end (?:your reply )?with|format (?:your|each) (?:reply|answer|report)|"
    r"focus on (?:correctness|clarity|edge cases|security|evidence|assumptions)|"
    r"show (?:each|your|all) [\w\s]{0,24}(?:step|working|reasoning)|"
    r"always (?:check|cite|include|verify|state|show)|"
    r"never (?:guess|invent|assume|pad|modify)"
    r")\b",
    re.IGNORECASE,
)

# Imperative task starters or concrete problem forms (equations, file commands, direct questions).
_TASK_IMPERATIVE = re.compile(
    r"^\s*(?:please\s+)?"
    r"(solve|calculate|compute|evaluate|derive|prove|find|determine|integrate|differentiate|"
    r"implement|add|create|build|fix|patch|refactor|migrate|update|port|remove|delete|rename|"
    r"convert|translate|summarize|summarise|draft|generate|explain|compare|list|analyze|analyse)\b",
    re.IGNORECASE,
)

# Symbolic equations / arithmetic expressions such as x-1=0, 2x+5=11, f(x)=x^2, 17*23.
_EQUATION = re.compile(
    r"(?:[a-zA-Z0-9_)\]]\s*[+\-*/^]\s*[a-zA-Z0-9_(\[]+\s*=\s*[-+]?[a-zA-Z0-9_.]+)"
    r"|(?:(?<![a-zA-Z])[a-zA-Z]\s*=\s*[-+]?\d+(?:\.\d+)?)"
    r"|(?:\b\d+\s*[+\-*/^]\s*\d+\b)"
)

_BUILTIN_GUIDANCE: frozenset[str] = frozenset(
    str(node.get("instructions") or "").strip()
    for entry in workflows.built_in()
    for node in (entry["spec"].get("nodes") or [])
    if isinstance(node, dict) and str(node.get("instructions") or "").strip()
)


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def content_tokens(text: str) -> set[str]:
    """Salient domain tokens and symbolic expressions for comparing a role against a task."""
    lowered = text.lower()
    words = {
        tok
        for tok in re.findall(r"[a-z][a-z0-9_./-]{1,39}|\d+(?:\.\d+)?", lowered)
        if tok not in _STOPWORDS and len(tok) > 1
    }
    for match in _EQUATION.finditer(lowered):
        expr = re.sub(r"\s+", "", match.group(0))
        if expr:
            words.add(expr)
    return words


def classify_instruction(
    instruction: str,
    task: str = "",
    *,
    builtin: bool = False,
    retained: bool = False,
) -> dict[str, Any]:
    """Classify a step's ``instructions`` as reusable, ambiguous, or conflicting with ``task``.

    Uses structural and lexical overlap checks rather than any banned-string list:
    - A genuine algebra task ("Solve x-1=0") with empty or algebra-aligned role guidance is clean.
    - Any stale task ("Solve x-1=0", "Implement OAuth login in auth.py") left inside a saved step
      when the user asks an unrelated task ("Test whether the swarm interface works.",
      "Summarize the queue state") is flagged as a blocking conflict.
    - Non-empty custom saved instructions that are not built-in boilerplate require an explicit
      visible choice (retain, edit, or remove) when loaded from a saved template.
    """
    clean = instruction.strip()
    if not clean:
        return {"status": "empty", "blocking": False, "reason": ""}
    if builtin or clean in _BUILTIN_GUIDANCE:
        return {"status": "reusable", "blocking": False, "reason": "built-in role guidance"}

    has_role_framing = bool(_ROLE_FRAMING.search(clean))
    has_equation = bool(_EQUATION.search(clean))
    starts_imperative = bool(_TASK_IMPERATIVE.match(clean))
    ends_question = clean.endswith("?")
    looks_like_task = (starts_imperative or has_equation or ends_question) and not has_role_framing

    inst_tokens = content_tokens(clean)
    task_clean = task.strip()
    task_tokens = content_tokens(task_clean) if task_clean else set()
    overlap = inst_tokens & task_tokens

    if task_clean:
        # Diagnostic meta-requests ("Test whether the swarm interface works") conflict with any
        # concrete domain problem embedded in a saved step's instructions.
        diag_request = is_diagnostic_request(task_clean)
        if looks_like_task and not overlap:
            return {
                "status": "conflict",
                "blocking": True,
                "reason": (
                    "This step contains a specific task instruction that conflicts with the "
                    "requested objective."
                ),
            }
        if diag_request and (
            looks_like_task or (inst_tokens and not has_role_framing and not overlap)
        ):
            return {
                "status": "conflict",
                "blocking": True,
                "reason": (
                    "This saved step carries an unrelated task instruction while you asked for "
                    "an interface diagnostic."
                ),
            }
        # Even with minor framing, an explicit equation or concrete file/module target absent
        # from the new task is a stale objective conflict.
        if has_equation and not (_EQUATION.search(task_clean) or overlap):
            return {
                "status": "conflict",
                "blocking": True,
                "reason": (
                    "This step embeds a specific equation/problem absent from the current goal."
                ),
            }

    if retained:
        return {"status": "reusable", "blocking": False, "reason": "explicitly retained"}

    if looks_like_task:
        return {
            "status": "ambiguous",
            "blocking": True,
            "reason": (
                "This saved instruction reads like a task rather than reusable role guidance. "
                "Choose whether to retain, edit, or remove it."
            ),
        }

    return {
        "status": "ambiguous",
        "blocking": True,
        "reason": (
            "Saved custom instructions were carried over from the template. "
            "Confirm whether to retain, edit, or remove them for this run."
        ),
    }


def analyze_workflow_roles(
    spec: dict[str, Any],
    task: str = "",
    *,
    source_name: str = "",
    builtin: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return ``(conflicts, ambiguous)`` across all steps of ``spec``."""
    effective_task = (task or str(spec.get("task") or "")).strip()
    decisions = _as_dict(spec.get("role_decisions"))
    workflow_label = source_name or str(spec.get("name") or "workflow")
    conflicts: list[dict[str, Any]] = []
    ambiguous: list[dict[str, Any]] = []
    nodes = _as_list(spec.get("nodes"))
    for raw in nodes:
        if not isinstance(raw, dict):
            continue
        step_id = str(raw.get("id") or "")
        kind = str(raw.get("kind") or "")
        # Check legacy/editable `instructions` AND `role` (in case a task was pasted into role).
        for field_name in ("instructions", "role"):
            text = str(raw.get(field_name) or "").strip()
            if not text:
                continue
            retained = field_name == "role" or decisions.get(step_id) in ("retain", "retained")
            verdict = classify_instruction(text, effective_task, builtin=builtin, retained=retained)
            entry = {
                "workflow": workflow_label,
                "step": step_id,
                "kind": kind,
                "field": field_name,
                "text": text,
                "source": f'{workflow_label} · step "{step_id}" ({field_name})',
                "reason": verdict["reason"],
            }
            if verdict["status"] == "conflict":
                conflicts.append(entry)
            elif verdict["status"] == "ambiguous":
                ambiguous.append(entry)
    return conflicts, ambiguous


def check_step_conflict(
    task: str, node: Node, decisions: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    """Runtime check right before dispatching a workflow step."""
    decisions = decisions or {}
    for field_name, text in (("instructions", node.instructions), ("role", node.role)):
        if not text.strip():
            continue
        retained = field_name == "role" or decisions.get(node.id) in ("retain", "retained")
        verdict = classify_instruction(text, task, builtin=False, retained=retained)
        if verdict["status"] == "conflict":
            return {
                "step": node.id,
                "field": field_name,
                "text": text.strip(),
                "reason": verdict["reason"],
            }
    return None


def assert_no_workflow_conflicts(
    spec: dict[str, Any], task: str = "", *, source_name: str = ""
) -> None:
    """Raise ``ArenaError`` if ``spec`` has any objective-vs-role conflict."""
    conflicts, _ = analyze_workflow_roles(spec, task, source_name=source_name, builtin=False)
    if conflicts:
        first = conflicts[0]
        raise ArenaError(
            f'Conflicting instruction in {first["source"]}: "{first["text"]}". '
            "Remove or edit the conflicting step instruction before starting."
        )


# --------------------------------------------------------------------------- proposal revision


def repo_head_of(repo: str) -> str:
    path = repo.strip()
    if not path:
        return ""
    resolved = projects.repository_root(Path(path).expanduser())
    if resolved is None:
        return ""
    return (projects.git_read(resolved, "rev-parse", "--verify", "HEAD") or "").strip()


def _project(request: dict[str, Any]) -> str:
    if request.get("mode") == "ask" and request.get("cwd"):
        return str(request["cwd"]).strip()
    return str(request.get("repo") or _as_dict(request.get("spec")).get("repo") or "").strip()


def question_destination(repo: str, head: str) -> dict[str, str] | None:
    """Bind read access to the chosen folder even when there is no Git checkout."""
    if not repo:
        return None
    folder = Path(repo).expanduser().resolve()
    if head:
        return destination(folder)
    return {"folder": str(folder), "identity": folder_identity(folder)}


def canonical_proposal_payload(request: dict[str, Any], repo_head: str = "") -> dict[str, Any]:
    """Include the complete approved graph, including check sandboxing and scripted inputs."""
    mode, repo = str(request.get("mode") or "").strip(), _project(request)
    base: dict[str, Any] = {
        "mode": mode,
        "text": str(request.get("text") or "").strip(),
        "repo": str(Path(repo).expanduser()) if repo else "",
        "repo_head": repo_head,
        "destination": (
            question_destination(repo, repo_head)
            if mode == "ask"
            else destination(Path(repo).expanduser())
            if repo and repo_head
            else None
        ),
    }
    if mode == "flow":
        base["graph"] = request.get("spec")
    else:
        for key in (
            "agent",
            "agents",
            "plan",
            "review",
            "builders",
            "rounds",
            "checks",
            "protect",
            "effort",
            "efforts",
            "layers",
            "protocol",
            "models",
            "code",
            "code_rounds",
            "parallel",
            "max_calls",
            "continue",
            "continuation_digest",
            "cwd",
        ):
            if key in request and request[key] not in (None, "", [], {}):
                base[key] = request[key]
    return base


def _revision(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return "rev-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def proposal_revision(request: dict[str, Any], repo_head: str | None = None) -> str:
    head = repo_head_of(_project(request)) if repo_head is None else repo_head
    return _revision(canonical_proposal_payload(request, head))


def branch_notice(folder: Path, head: str, branch: str) -> str:
    """Compare the checkout with the main branch saved on this Mac. Never fetch or block."""
    remote, local = "refs/remotes/origin/", "refs/heads/main"
    places = (remote + "main", remote + "HEAD", local, remote + branch)
    try:
        with offline_git():
            rows = git(
                folder,
                "for-each-ref",
                "--format=%(refname) %(symref) %(committerdate:short)",
                *places,
            )
            refs = {row.split(" ")[0]: row.split(" ")[1:] for row in rows.splitlines()}
            saved = next((ref for ref in places if ref in refs), local)
            if saved not in refs:
                return ""  # nothing here says which branch is the main one
            target, day = refs[saved]
            new = git(folder, "rev-list", "--count", f"{head}..{saved}")
            shallow = git(folder, "rev-parse", "--is-shallow-repository").strip() != "false"
    except ArenaError:
        return "Stage could not compare this checkout with the saved main branch."
    missing = int(new)
    main = (target or saved).removeprefix(remote).removeprefix("refs/heads/")
    source = main if saved == local else f"The saved origin/{main}"
    notice = ""
    if branch == "detached HEAD":
        notice = f"No branch is checked out, so this is not {main}. "
    elif branch != main:
        notice = f"{branch} is checked out, not {main}. "
    if missing and shallow:
        notice += (
            "This is a shallow clone, so Stage cannot count the commits it lacks "
            f"from {source.replace('The', 'the', 1)}."
        )
    elif missing:
        notice += (
            f"{source} (last commit {day}) has {missing} "
            f"commit{'s' if missing > 1 else ''} that this checkout lacks. "
            + ("There may be more since your last fetch. " if saved != local else "")
            + "To include them, update this checkout before you approve."
        )
    return notice.strip()


def proposal_stamp(request: dict[str, Any], head: str) -> dict[str, str]:
    """Show the exact branch that contributes to the approved revision."""
    payload = canonical_proposal_payload(request, head)
    stamp = {"revision": _revision(payload)}
    if head:
        stamp["checkout_id"] = _revision(_as_dict(payload["destination"]))
        ref = _as_dict(payload["destination"]).get("ref", "")
        branch = ref.removeprefix("refs/heads/") or "detached HEAD"
        stamp.update(repo_head=head, repo_branch=branch)
        folder = _project(request)
        if why := no_branch(request, head):
            stamp["no_branch"] = why
        elif folder and (notice := branch_notice(Path(folder).expanduser(), head, branch)):
            stamp["branch_notice"] = notice
    return stamp


def bind_proposal(proposal: dict[str, Any]) -> dict[str, Any]:
    """Attach ``revision`` (and ``repo_head`` when applicable) to ``proposal`` and ``request``."""
    request = proposal.get("request")
    if not isinstance(request, dict):
        return proposal
    repo = _project(request) or str(proposal.get("repo") or "").strip()
    head = repo_head_of(repo) if repo else ""
    stamp = proposal_stamp(request, head)
    bound_request = {**request, "revision": stamp["revision"]}
    if head:
        bound_request["repo_head"] = head
    return {**proposal, **stamp, "repo_head": head, "request": bound_request}


def builds(request: dict[str, Any]) -> bool:
    """Whether this request writes a change that has to be kept on a branch."""
    steps = _as_dict(request.get("spec")).get("nodes") or []
    made = any(_as_dict(step).get("kind") == "build" for step in steps)
    return request.get("mode") == "build" or (request.get("mode") == "flow" and made)


def no_branch(request: dict[str, Any], head: str) -> str:
    """Why a build cannot start from here. Without a branch its result could not be kept."""
    if not head or not builds(request):
        return ""
    target = _as_dict(canonical_proposal_payload(request, head)["destination"])
    return "" if target.get("ref") else NO_BRANCH


def verify_bound_request(request: dict[str, Any]) -> dict[str, Any]:
    """Reject stale requests and return the same snapshot for the worker to check."""
    repo = _project(request)
    head = repo_head_of(repo)
    if why := no_branch(request, head):
        raise ArenaError(why)
    if request.get("repo_head") and request["repo_head"] != head:
        raise ArenaError(
            "The target repository moved to a new commit since this proposal was approved. "
            "Re-validate the proposal before starting."
        )
    if repo and not head and request.get("mode") in {"build", "flow"}:
        raise ArenaError("Choose a Git project with a commit before running changes or workflows.")
    payload = canonical_proposal_payload(request, head)
    if ("repo_head" in request or "launch_key" in request or "revision" in request) and (
        request.get("revision") != _revision(payload)
    ):
        raise ArenaError(
            "Stale start request: the proposal changed after it was validated "
            "(task, graph, roles, checks, limits or target repository differs)."
        )
    return payload


# --------------------------------------------------------------------------- intent patterns

_DIAG_RE = re.compile(
    r"\b("
    r"(?:test|check|verify|diagnose|probe|smoke[- ]test|confirm|validate)\s+"
    r"(?:whether|if|that|how)?\s*(?:the\s+|this\s+|our\s+|my\s+)?"
    r"(?:saved\s+|custom\s+|local\s+)?"
    r"(?:stage|app|application|interface|ui|swarm|team|workflow|runner|orchestrator|"
    r"build\s+mode|models?)"
    r"(?:\s+(?:interface|mode|ui|view|runner|workflow|pipeline|setup|connection)){0,3}\s+"
    r"(?:is\s+|are\s+)?(?:work(?:s|ing)?|respond(?:s|ing)?|healthy|ready|ok|configured|broken|failing)"
    r"|(?:does|is)\s+(?:the\s+|our\s+)?(?:saved\s+)?(?:swarm|stage|workflow|team|interface|app)"
    r"(?:\s+(?:interface|mode|runner|workflow)){0,2}\s+(?:work(?:ing)?|healthy|ready)"
    r"|^(?:test|check|verify)\s+(?:the\s+)?(?:swarm|stage|workflow|team)\s+(?:interface|ui|mode)(?=[.?!]?$)"
    r"|(?:smoke[- ]test)\s+(?:the\s+|our\s+)?(?:saved\s+)?(?:swarm|stage|workflow|interface|team)"
    r"|(?:diagnose|debug)\s+(?:why\s+)?(?:the\s+|our\s+)?(?:saved\s+)?(?:swarm|workflow|team|stage)"
    r")\b",
    re.IGNORECASE,
)

_CREATE_RE = re.compile(
    r"^\s*(?:please\s+|can\s+you\s+|could\s+you\s+)?"
    r"(?:design|create|compose|build|assemble|set\s+up|propose|make|draft|configure|construct|define)\s+"
    r"(?:a\s+|an\s+|the\s+|new\s+|custom\s+)?"
    r"(?:(?:\w+[- ]){0,3})?"
    r"(?:workflow|pipeline|flow|graph|research\s+protocol|"
    r"multi[- ]agent\s+workflow|team\s+workflow)\b",
    re.IGNORECASE,
)

_CONVERSATION_RE = re.compile(
    r"^\s*(?:"
    r"(?:why|how\s+come|what)\s+(?:did|was|were|is|went|made|caused)\s+"
    r"(?:the\s+|this\s+|that\s+|it\s+|our\s+|last\s+|previous\s+|latest\s+)?"
    r"(?:last\s+|previous\s+|latest\s+|final\s+)?"
    r"(?:check|checks|test|tests|gate|gates|review|reviewer|verifier|verify|"
    r"build|run|workflow|take|merge|step|attempt)"
    r"|(?:explain|summarize|summarise|describe|inspect|show|tell\s+me)\s+"
    r"(?:why|what|how|the)\s+"
    r"(?:"
    r"(?:(?:last|previous|latest|this|that|selected|delivered)\s+)?"
    r"(?:run|build|result|check|test|tests|failure|rejection|verdict|diff|"
    r"change|changes|branch|summary|gates?|outcome)"
    r"|(?:failed|broke|changed|happened|went\s+wrong|was\s+delivered|was\s+verified)"
    r")"
    r"|(?:what\s+(?:failed|broke|changed|happened|was\s+delivered|was\s+verified|is\s+still\s+wrong))"
    r"|(?:which\s+(?:check|test|gate|step|take|model|reviewer)\s+"
    r"(?:failed|passed|rejected|approved|ran|answered))"
    r"|(?:how\s+much\s+did\s+(?:it|this|that|the\s+(?:last\s+)?(?:run|build))\s+(?:cost|spend|take))"
    r"|(?:what\s+did\s+(?:it|that|this|the\s+(?:last\s+)?run)\s+cost)"
    r"|(?:what\s+(?:is|was)\s+(?:the\s+)?(?:cost|usage)(?=\s*[?.!]*$))"
    r"|(?:how\s+many\s+(?:model\s+)?calls\s+(?:did\s+(?:you|it|we)\s+make|were\s+(?:made|used)))"
    r"|(?:show\s+(?:me\s+)?(?:the\s+)?(?:last|latest|previous|selected)\s+run)"
    r"|(?:did\s+(?:the\s+)?(?:tests?|checks?|review|gates?)\s+pass)"
    r")\b",
    re.IGNORECASE,
)

_CODE_TARGET_RE = re.compile(
    r"(\b[a-z0-9_-]+\.(?:py|mjs|js|ts|rs|go|swift|toml|json|css|html)\b|"
    r"\b(?:repo|repository|branch|commit|cli|api|endpoint|module|function|class|refactor|pytest|unittest|ruff|mypy)\b)",
    re.IGNORECASE,
)

_FOLLOW_THROUGH = re.compile(
    r"(?:(?:please|just) )?(?:go ahead(?: and (?:do|fix|implement|build) it)?"
    r"|do it|handle it|take care of it)"
    r"(?: for me)?[.!]?",
    re.I,
)
_PROJECT_TOPIC = re.compile(
    r"\b(?:project|code|source|codebase|parser|file|tests?|server|app|widget|ui|handler|component"
    r"|implementation|bug|package|directory|folder|database|diff|script|config|architecture)\b",
    re.IGNORECASE,
)
_VAGUE_TARGET = re.compile(
    r"(?:fix|run|test|check|do|try|repair)\s+(?:it|that|this)\.?", re.IGNORECASE
)


def _ask_reading(repo: str, *, plan: bool = False) -> dict[str, Any]:
    """One local question instead of a guess. A read-only answer could not do the work."""
    question = f"Should the agents change {Path(repo).expanduser().name}, or just answer?"
    change = "Change the project"
    if plan:  # an answer replaces the plan, so a guess here could lose it
        question = "Add this to the open plan, or just answer? An answer closes the plan."
        change = "Add it to the plan"
    return {
        "intent": "clarify",
        "mutate_draft": False,
        "question": f"{question} Nothing has started.",
        "choices": [
            {"act": "reading", "reading": "change", "label": change},
            {"act": "reading", "reading": "answer", "label": "Just answer"},
        ],
    }


def _ask_owner(code: list[dict[str, Any]]) -> dict[str, Any]:
    """Words such as "go ahead" are not permission. Only his choice here opens that plan."""
    return {
        "intent": "clarify",
        "mutate_draft": False,
        "question": f"Allow the agents to write {owner.words(code)} for one run? "
        "Your notes keep this for you. Nothing is allowed yet.",
        "choices": [
            {"act": "owner", "label": "Allow for one run"},
            {"act": "dismiss", "label": "I will write it"},
        ],
    }


def _repository_limit(text: str, repo: str, *, fresh: bool = False) -> dict[str, Any]:
    """Explain the actual target using local refs only. Never fetch or switch branches."""
    context = ""
    head = repo_head_of(repo)
    choices = []
    if head:
        folder = Path(repo).expanduser()
        branch = projects.git_read(folder, "symbolic-ref", "--short", "-q", "HEAD")
        branch = (branch or "detached HEAD").strip()
        context = f"Stage would work on {branch} at {head[:8]}. "
        if re.search(r"\bmain\b", text, re.I):
            for ref, label in (
                ("heads/main", "Local main"),
                ("remotes/origin/main", "The saved origin/main"),
            ):
                tip = projects.git_read(folder, "rev-parse", "--verify", f"refs/{ref}")
                if tip and tip.strip() != head:
                    context += f"{label} is at {tip[:8]}. "
        if fresh and (local := project_intent.local_part(text)):
            choices.append(
                {
                    "act": "preview-local",
                    "label": "Preview local work only",
                    "text": local,
                    "path": repo,
                }
            )
    limit = (
        "Stage cannot merge or switch repository branches, push changes, "
        "or open or merge GitHub pull requests. "
    )
    option = (
        "I can prepare and test the local part in an isolated checkout. Nothing has started."
        if choices
        else "I can test and prepare local changes in an isolated checkout."
    )
    return {
        "intent": "clarify",
        "mutate_draft": False,
        "question": context + limit + option,
        "choices": choices,
    }


def recoverable_request(start: dict[str, Any]) -> str:
    """Only the user's own actionable opening message can seed a fresh proposal."""
    question, cwd = start.get("question"), start.get("cwd")
    if (
        start.get("kind") != "run_started"
        or start.get("agent") != events.RUN
        or start.get("mode") != "ask"
        or start.get("continues")
        or not isinstance(cwd, str)
        or not cwd
        or not isinstance(question, str)
    ):
        return ""
    text = question.strip()
    if (
        project_intent.repository_action(text)
        or not project_intent.work_request(text)
        or project_intent.action(text, cwd) != "change"
    ):
        return ""
    return text


def _chat_answer(text: str, draft: dict[str, Any], models: list[str]) -> dict[str, Any]:
    repo = str(draft.get("repo") or "").strip()
    previous = _as_dict(_as_dict(draft.get("flow")).get("spec"))
    if _as_dict(previous.get("limits")).get("usd") not in (None, ""):
        raise controls.Clarify(
            "Direct questions have no dollar limit. Start a separate conversation to ask one?"
        )
    if not models:
        raise controls.Clarify("No model is ready for this question. Check the models in Advanced.")
    prior_models = None
    if previous:
        prior_models = controls.parse(str(previous.get("task") or ""), models).restricted
    options = controls.answer_controls(text, prior_models or models)
    result: dict[str, Any] = {
        "intent": "task",
        "mutate_draft": True,
        "text": text,
        "answer": True,
        "cwd": repo,
        "repo": repo,
    }
    candidates = options.restricted or prior_models
    if candidates:
        result["models"] = candidates[:1]
    if (
        repo
        and not draft.get("repo_explicit")
        and project_intent.PURE_QUESTION.search(text)
        and not _CODE_TARGET_RE.search(text)
        and not _PROJECT_TOPIC.search(text)
    ):
        return {**result, "cwd": "", "repo": "", "detached_repo": repo}
    return result


def is_diagnostic_request(text: str) -> bool:
    return bool(_DIAG_RE.search(text.strip()))


def _available_models(root: Path, given: list[str] | None = None) -> list[str]:
    if given is not None:
        return [str(m).strip() for m in given if str(m).strip()]
    found = registry.listing(root)
    ready_providers = {p["id"] for p in catalog.providers() if p["ready"]}
    failed = {
        m["id"]
        for m in found["models"]
        if isinstance(m.get("check"), dict) and not m["check"].get("ok")
    }
    listed = [
        m["id"]
        for m in found["models"]
        if m["id"].partition(":")[0] in ready_providers and m["id"] not in failed
    ]
    return listed


def _word_number(text: str, pattern: str, default: int) -> int:
    words = {
        "zero": 0,
        "no": 0,
        "none": 0,
        "one": 1,
        "single": 1,
        "a": 1,
        "two": 2,
        "three": 3,
        "four": 4,
        "five": 5,
    }
    match = re.search(pattern, text, re.IGNORECASE)
    if not match:
        return default
    raw = match.group(1).lower()
    if raw.isdigit():
        return int(raw)
    return words.get(raw, default)


# --------------------------------------------------------------------------- 1. Conversation


def _failure_events(log: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A command and its matching failed step describe one event. Keep later errors."""
    results = []
    commands: dict[tuple[str, str], dict[str, Any]] = {}
    for event in log:
        key = (event.get("lane", ""), event.get("step", ""))
        kind = event.get("kind")
        if kind == "run_resumed":
            commands.clear()
        elif kind == "step_started":
            commands.pop(key, None)
        elif kind == "check":
            if event.get("step"):
                commands[key] = event
            if event.get("status") != "PASS":
                results.append(event)
        elif kind == "step_finished":
            command = commands.pop(key, None)
            if event.get("outcome") not in ("fail", "error"):
                continue
            if (
                command
                and command.get("status") == "FAIL"
                and (
                    event["outcome"] == "fail"
                    or (
                        command.get("repair_blocked")
                        and event.get("detail") == command.get("detail")
                    )
                )
                and command.get("visit") == event.get("visit")
                and command.get("revision") == event.get("revision")
            ):
                continue
            results.append(event)
    return results


def _check_explanation(
    failed: dict[str, Any], checks: list[dict[str, Any]], end: dict[str, Any], reviewed: bool
) -> str:
    """Quote the most relevant diagnostic, then report a verified result if one exists."""
    if not failed.get("repair_blocked"):  # one blocked suite stops the repair of every other
        same = {c.get("step"): c for c in checks if c.get("revision") == failed.get("revision")}
        failed = next((c for c in same.values() if c.get("repair_blocked")), failed)
    label = str(failed.get("step") or failed.get("name") or "Check")
    label = re.sub(r"^b\d+\.", "", label).replace("_", " ")
    attempt = failed.get("round") or failed.get("visit")
    when = f" on attempt {attempt}" if attempt else ""
    outcome = "failed" if failed.get("status") == "FAIL" else "did not pass"
    sentence = f"{label[:1].upper()}{label[1:]} {outcome}{when}."
    output = str(failed.get("feedback") or "").splitlines()
    error = next(
        (
            line.strip()
            for line in reversed(output)
            if re.match(
                r"^\s*(?:[\w.]+(?:Error|Exception):|E\s+(?:assert|[\w.]+Error)|FAILED\s+\S+::)",
                line,
            )
        ),
        str(failed.get("detail") or "").strip(),
    )
    if failed.get("comparison"):
        sentence += f" {failed['comparison']}."
    if failed.get("repair_blocked"):
        sentence += f" Automatic repair stopped because {failed['repair_blocked']}."
    elif error:
        sentence += " " + error[:300]
    revision = end.get("revision")
    if not (revision and end.get("ok") and not end.get("stopped")):
        return sentence
    passed = next(
        (
            c
            for c in reversed(checks)
            if c.get("name") == failed.get("name")
            and c.get("revision") == revision
            and c.get("status") == "PASS"
            and c.get("seq", 0) > failed.get("seq", 0)
        ),
        None,
    )
    if not passed:
        return sentence
    name = str(passed.get("step") or passed.get("name") or "")
    gates = _as_dict(end.get("gates"))
    if name in gates and gates[name] != "pass":
        return sentence
    count = passed.get("passed_tests")
    what = f"{count} test{'s' if count != 1 else ''} passed" if count else "the check passed"
    review = " and the reviewer approved it" if reviewed else ""
    return f"{sentence}\nOn the final commit, {what}{review}."


def _answer_from_run(root: Path, run_summary: dict[str, Any], question: str) -> dict[str, Any]:
    """Synthesize a direct, factual answer from a recorded run's local files (0 provider calls)."""
    name = str(run_summary.get("name") or "")
    run_dir = root / name
    log_events = (
        list(events.read_events(run_dir / EVENTS_FILE)) if (run_dir / EVENTS_FILE).is_file() else []
    )
    q_low = question.lower()

    checks = [e for e in log_events if e.get("kind") == "check"]
    failures = _failure_events(log_events)
    finished: dict[str, Any] = next(
        (
            e
            for e in reversed(log_events)
            if e.get("agent") == "run"
            and e.get("kind") in {"run_started", "run_resumed", "run_finished"}
        ),
        {},
    )
    if finished.get("kind") != "run_finished":
        finished = {}

    state = str(run_summary.get("outcome") or run_summary.get("state") or "unknown")
    reason = str(finished.get("reason") or run_summary.get("reason") or "").strip()
    branch = str(finished.get("branch") or run_summary.get("branch") or "").strip()
    if finished and run_summary.get("mode") == "flow":
        branch = str(finished.get("branch") or "").strip()
    gates = _as_dict(finished.get("gates"))
    independent = _as_dict(finished.get("independent"))
    facts = _as_list(finished.get("facts"))

    links: list[dict[str, Any]] = []
    lines: list[str] = []
    display = ""

    asking_fail = any(
        w in q_low for w in ("fail", "failed", "wrong", "reject", "refus", "error", "why", "stop")
    )
    asking_cost = any(
        w in q_low for w in ("cost", "spend", "spent", "token", "call", "budget", "price", "usage")
    )
    asking_diff = any(
        w in q_low for w in ("diff", "change", "changed", "file", "branch", "commit", "deliver")
    )

    if asking_fail and (failures or state in ("failed", "stopped", "out of budget", "interrupted")):
        # A step called "review" may be an arbitrary command. Only a recorded review
        # on the delivered revision can justify saying a reviewer approved it.
        revision = finished.get("revision")
        last_reviews = {
            (event.get("lane"), event.get("step")): event
            for event in log_events
            if event.get("kind") == "step_finished" and event.get("type") == "review"
        }
        approved = [
            step
            for step in last_reviews.values()
            if revision
            and finished.get("ok")
            and not finished.get("stopped")
            and step.get("revision") == revision
            and step.get("outcome") == "pass"
            and gates.get(str(step.get("step"))) == "pass"
        ]
        if state in ("stopped", "out of budget", "interrupted") and reason:
            display = reason
        if finished.get("stop"):
            display = ending.message(finished["stop"])
        for failed in reversed(failures[-3:]):
            command = failed.get("kind") == "check"
            stype = "check" if command else str(failed.get("type") or "step")
            step_name = str(failed.get("name" if command else "step") or stype)
            detail = str(failed.get("detail") or "").strip()
            if command:
                if not display:
                    display = _check_explanation(failed, checks, finished, bool(approved))
                attempt = failed.get("round") or failed.get("visit")
                where = f" (round {attempt})" if attempt else ""
                lines.append(
                    f"Check `{step_name}`{where} {failed.get('status') or 'failed'}: {detail}"
                )
            else:
                if not display:
                    action = (
                        "requested changes"
                        if stype == "review" and failed.get("outcome") == "fail"
                        else "did not pass"
                    )
                    label = step_name.replace("_", " ").replace("-", " ")
                    display = f"{label[:1].upper()}{label[1:]} {action}. {detail}".strip()
                    if any(
                        step.get("step") == step_name
                        and step.get("lane") == failed.get("lane")
                        and step.get("seq", 0) > failed.get("seq", 0)
                        for step in approved
                    ):
                        display += "\nThe reviewer approved the final commit."
                lines.append(
                    f"Step `{step_name}` ({stype}) ended `{failed.get('outcome')}`: "
                    f"{detail or 'not approved'}."
                )
            links.append(
                {
                    "label": f"Inspect failing check `{step_name}`"
                    if command
                    else f"Inspect `{step_name}` verdict",
                    "run": name,
                    "open": "tests" if command else "step-evidence",
                    "type": stype,
                    "seq": failed.get("seq"),
                    "target": step_name,
                    "detail": detail,
                }
            )
        display = display or ending.message(run_summary.get("stop") or {})
        if reason and not any(reason in line for line in lines):
            lines.append(f"Run `{name}` ended `{state}`: {reason.rstrip('.')}.")
    else:
        headline = (
            f"Run `{name}` ({run_summary.get('title') or run_summary.get('mode')}) ended `{state}`"
        )
        if reason:
            headline += f": {reason}"
        lines.append(headline + ".")

    if gates:
        gate_summary = ", ".join(f"{g}={how}" for g, how in gates.items())
        lines.append(f"Gates: {gate_summary}.")
    elif checks:
        check_summary = ", ".join(f"{c.get('name')}={c.get('status')}" for c in checks[-4:])
        lines.append(f"Checks: {check_summary}.")

    if independent:
        rev_bits = [
            f"{gid} ({'independent provider' if ok else 'same provider as builder'})"
            for gid, ok in independent.items()
        ]
        lines.append("Review independence: " + ", ".join(rev_bits) + ".")

    baseline_failure = run_summary.get("baseline_failure") or run_summary.get("team_failure")
    if baseline_failure and (asking_fail or asking_diff or not asking_cost):
        display = baseline_failure
        if gates.get("review") == "not run":
            display += " Review did not run."
        if re.search(r"\b(?:app|demo|server|running|available)\b", q_low):
            display += " There is no verified running service in the recorded checks."
        if run_summary.get("resumable"):
            display += f" {ending.outlook(finished)['say']}"
        lines.insert(0, display)
    elif not baseline_failure and (branch or asking_diff):
        if branch:
            files = finished.get("files_changed")
            fword = f" ({files} file(s) changed)" if files is not None else ""
            lines.append(f"Result branch: `{branch}`{fword}.")
            links.append(
                {
                    "label": f"View diff on `{branch}`",
                    "run": name,
                    "open": "change",
                    "target": "",
                    "detail": branch,
                }
            )
        elif (run_dir / "answer.md").is_file():
            preview = (
                (run_dir / "answer.md").read_text(encoding="utf-8", errors="replace").strip()[:260]
            )
            if preview:
                lines.append(f"Recorded answer: {preview}")
            links.append(
                {
                    "label": "Open full answer.md",
                    "run": name,
                    "open": "answer",
                    "target": "answer.md",
                    "detail": "",
                }
            )

    stop: dict[str, Any] = next(
        (e for e in reversed(log_events) if e.get("what") == "team_blocked"), {}
    )
    if stop.get("owner") and state == "failed":
        display = f"{stop['message']} Nothing is allowed yet."
        lines = [display]

    if asking_cost or not lines:
        calls = int(run_summary.get("calls") or 0)
        amount = None if run_summary.get("cost_unknown") else run_summary.get("cost_usd")
        cost = format_usd(amount, bool(run_summary.get("cost_estimated")))
        secs = run_summary.get("seconds")
        if asking_cost:
            count = (
                f"{calls} model call{'s' if calls != 1 else ''}"
                if calls
                else "No model calls reported"
            )
            usage = f"{count} · {cost}" + (f" · {secs}s elapsed" if secs else "")
            display = f"{display}\n{usage}" if display else usage
        reported = f"{calls} model call(s)" if calls else "no model calls reported"
        lines.append(
            f"Usage: {reported}, {cost}" + (f", {secs}s elapsed." if secs is not None else ".")
        )

    if facts and run_summary.get("mode") == "flow":
        links.append(
            {
                "label": "Open workflow summary",
                "run": name,
                "open": "summary",
                "target": "",
                "detail": "\n".join(str(f) for f in facts),
            }
        )
    if not any(link["open"] == "run" for link in links):
        links.append(
            {
                "label": f"Open run `{name}`",
                "run": name,
                "open": "run",
                "target": name,
                "detail": "",
            }
        )

    return {
        "intent": "conversation",
        "mutate_draft": False,
        "run": name,
        "question": question,
        "answer": "\n".join(lines),
        **({"display": display} if display else {}),
        "links": links,
    }


def _pick_evidence_run(
    runs: list[dict[str, Any]], selected_run: str, question: str
) -> dict[str, Any] | None:
    if selected_run:
        found = next((r for r in runs if r.get("name") == selected_run), None)
        if found:
            return found
    q_low = question.lower()
    if any(w in q_low for w in ("fail", "failed", "wrong", "reject", "error")):
        bad = next(
            (
                r
                for r in runs
                if r.get("state") in ("failed", "stopped", "interrupted")
                or r.get("outcome") in ("failed", "out of budget")
                or any(v != "PASS" for v in (r.get("checks") or {}).values())
            ),
            None,
        )
        if bad:
            return bad
    if "check" in q_low or "test" in q_low:
        with_checks = next(
            (r for r in runs if r.get("checks") or r.get("mode") in ("build", "flow")), None
        )
        if with_checks:
            return with_checks
    return runs[0] if runs else None


# --------------------------------------------------------------------------- 2. Create


_SWARM_QUESTION = re.compile(
    r"^(?:use|ask|run|launch|start|spin up|have|get|assemble|deploy|spawn)\s+"
    r"(?:(?:an? |the )?(?:agent )?swarm"
    rf"(?: of (?:{controls.SWARM_NUMBER} )?(?:independent )?(?:agents|researchers|workers|models))?"
    rf"|{controls.SWARM_NUMBER} independent "
    r"(?:researchers|investigators|analysts|workers|agents|models))"
    r"(?:\s+to|\s+for|\s*[:,])?\s+"
    r"(?P<task>(?:compare|investigate|answer|research|explain|evaluate|analyse|analyze|solve|"
    r"calculate|estimate|derive|summari[sz]e|discuss|explore|study|assess|critique|debate|"
    r"what|why|where|when|how|which|whether)\b.+)$",
    re.IGNORECASE | re.DOTALL,
)


def _extract_topic_from_create(text: str) -> str:
    """Extract an explicit subject/task if one follows the topology request; otherwise empty."""
    match = re.search(
        r"\b(?:to\s+(?:investigate|answer|research|evaluate|analyze|analyse|solve|implement|build)|"
        r"for\s+answering|on\s+the\s+question)\s+(.+)$",
        text.strip(),
        re.IGNORECASE,
    )
    if match:
        candidate = match.group(1).strip().rstrip(".")
        # Ignore pure protocol clauses like "to exchange findings and agree".
        if not re.match(
            r"^(?:independently|exchange|challenge|critique|reconcile|agree|verify|review)\b",
            candidate,
            re.IGNORECASE,
        ):
            return candidate
    return ""


def _create_workflow(
    root: Path,
    text: str,
    repo: str,
    models: list[str],
    prior_task: str = "",
    *,
    swarm_task: str = "",
) -> dict[str, Any]:
    low = text.lower()
    divided = bool(swarm_task or re.search(r"\bswarm[ -](?:workflow|pipeline|flow|graph)\b", low))

    independent_research = controls.independent_research(text)
    extracted_task = swarm_task or _extract_topic_from_create(text) or prior_task.strip()
    if divided and not extracted_task:
        subject = re.search(
            r"\bto\s+((?:compare|explain|calculate|derive|study)\s+.+)$", text, re.I
        )
        if subject:
            extracted_task = subject[1].strip()
    needs_code_build = re.search(
        r"\b(engineering|repository|checkout|branch|merge\s+takes|build\s+step|builders?|"
        r"implementation|builds?|implements?|unit\s+tests?|pytest)\b",
        low,
    )
    if (
        not swarm_task
        and needs_code_build
        and not re.search(r"\b(?:researchers?|investigat\w*|analysts?)\b", low)
    ):
        return _engineering_proposal(root, text, repo, models, objective=extracted_task)
    choices = controls.parse(text, models)
    models = choices.restricted or models
    parts = workflows.roles(models)
    max_repairs = _word_number(
        low, r"\b(zero|no|one|two|three|\d+)\s+(?:repairs?|retries|loops?|returns?)\b", 1
    )
    no_retry = bool(re.search(r"\b(no|zero|without)\s+(?:retr(?:y|ies)|repairs?|loops?)\b", low))
    if no_retry:
        max_repairs = 0

    if independent_research or divided:
        choices.swarm_team(text, models, parts, default_count=3)
        count = len(parts["workers"])
        code = bool(controls.swarm_code(text))
        if choices.repairs is not None:
            max_repairs = choices.repairs
        step = "research" if independent_research else "team"
        edges: list[dict[str, Any]] = [
            {"from": step, "to": "verify"},
            {"from": "verify", "to": "deliver", "when": "approved"},
        ]
        if max_repairs > 0:
            edges.append({"from": "verify", "to": step, "when": "refused", "max": max_repairs})
        nodes: list[dict[str, Any]] = [
            {
                "id": step,
                "kind": "swarm",
                "model": parts["lead"],
                "workers": parts["workers"],
                "layers": [1, count],
                "code": code,
            },
            {"id": "verify", "kind": "verify", "model": parts["verifier"]},
            {"id": "deliver", "kind": "deliver"},
        ]
        if independent_research:
            controls.independent_roles(nodes[0], nodes[1])
        if "summary" in low or "summarise" in low or "summarize" in low:
            nodes.append({"id": "summary", "kind": "summary", "model": parts["lead"]})
            edges.append({"from": "deliver", "to": "summary"})
        per_visit = workflows.swarm_calls(nodes[0]) + 1  # include the verifier
        summary_calls = int(nodes[-1]["kind"] == "summary")
        call_limit = per_visit * (1 + max_repairs) + summary_calls
        if choices.limits.get("calls", call_limit) < per_visit + summary_calls:
            raise controls.Clarify(
                f"This swarm and its checks need room for {per_visit + summary_calls} calls "
                "on the first pass. Use fewer workers or raise the call limit?"
            )
        spec: dict[str, Any] = {
            "name": "Independent research" if independent_research else "Swarm",
            "task": extracted_task,
            "nodes": nodes,
            "edges": edges,
            "limits": {
                "minutes": 45,
                "calls": max(8, call_limit),
                "parallel": min(4, count),
                "rounds": max(1, max_repairs),
                "cycles": max(1, max_repairs),
                "retries": 0 if no_retry else 1,
            },
        }
        spec["limits"].update(choices.limits)
        checked = workflows.check(spec, extracted_task, "")
        return {
            "intent": "create",
            "mutate_draft": True,
            "mode": "custom",
            "spec": checked["spec"],
            "checked": checked,
            "summary": (
                f"Proposed editable independent-research graph: {count} isolated first reports → "
                f"1 bounded peer challenge → reconciliation ({parts['lead']}) → "
                f"verification gate ({parts['verifier']})."
                if independent_research
                else f"{parts['lead']} divides the question among {count} workers and combines "
                f"their reports. {parts['verifier']} checks the answer."
            ),
            "needs_task": not bool(extracted_task),
        }

    # General verified-answer / custom analysis workflow
    nodes = [
        {"id": "solve", "kind": "agent", "model": parts["lead"], "access": "read"},
        {"id": "verify", "kind": "verify", "model": parts["verifier"]},
        {"id": "deliver", "kind": "deliver"},
    ]
    edges = [
        {"from": "solve", "to": "verify"},
        {"from": "verify", "to": "deliver", "when": "approved"},
    ]
    if max_repairs > 0:
        edges.append({"from": "verify", "to": "solve", "when": "refused", "max": max_repairs})
    if "summary" in low or "summarise" in low or "summarize" in low:
        nodes.append({"id": "summary", "kind": "summary", "model": parts["lead"]})
        edges.append({"from": "deliver", "to": "summary"})
    spec = {
        "name": "Verified workflow",
        "task": extracted_task,
        "nodes": nodes,
        "edges": edges,
        "limits": {
            "minutes": 30,
            "calls": 10,
            "parallel": 2,
            "rounds": max(1, max_repairs),
            "cycles": max(1, max_repairs),
            "retries": 0 if no_retry else 1,
        },
    }
    spec["limits"].update(choices.limits)
    checked = workflows.check(spec, extracted_task, "")
    return {
        "intent": "create",
        "mutate_draft": True,
        "mode": "custom",
        "spec": checked["spec"],
        "checked": checked,
        "summary": (
            f"Proposed editable workflow: solve ({parts['lead']}) → "
            f"verify ({parts['verifier']}) → deliver."
        ),
        "needs_task": not bool(extracted_task),
    }


# --------------------------------------------------------------------------- 3. Modify


def draft_to_flow_spec(draft: dict[str, Any], models: list[str]) -> dict[str, Any] | None:
    """Lift an existing draft (either ``flow`` or build/ask/swarm) into a ``flow`` spec."""
    flow_box = _as_dict(draft.get("flow"))
    raw_spec = flow_box.get("spec")
    if isinstance(raw_spec, dict):
        spec: dict[str, Any] = copy.deepcopy(raw_spec)
        if draft.get("text") and not spec.get("task"):
            spec["task"] = str(draft["text"])
        if draft.get("repo") and not spec.get("repo"):
            spec["repo"] = str(draft["repo"])
        return spec

    proposal = _as_dict(draft.get("proposal"))
    request = _as_dict(proposal.get("request"))
    text = str(draft.get("text") or request.get("text") or "").strip()
    repo = str(draft.get("repo") or request.get("repo") or "").strip()
    mode = str(request.get("mode") or "")
    if mode == "ask" and "cwd" in request:
        repo = str(request["cwd"] or "")
    if not mode and not text and not repo:
        return None

    parts = workflows.roles(models)
    if mode == "build" or (repo and mode != "ask"):
        builder = (
            str(request.get("agent") or parts["builder"]).split(",")[0].strip() or parts["builder"]
        )
        planner = str(request.get("plan") or "").strip()
        reviewer = str(request.get("review") or "").split(",")[0].strip()
        rounds = int(request.get("rounds") or 3)
        raw_checks = [
            line.strip()
            for line in str(request.get("checks") or "").splitlines()
            if line.strip() and line.strip() != "untested=true"
        ]
        nodes: list[dict[str, Any]] = []
        edges: list[dict[str, Any]] = []
        if planner:
            nodes.append({"id": "plan", "kind": "plan", "model": planner})
        nodes.append({"id": "build", "kind": "build", "model": builder})
        if planner:
            edges.append({"from": "plan", "to": "build"})
        prev = "build"
        check_ids: list[str] = []
        for step in workflows.check_nodes(raw_checks):
            cid = step["id"]
            nodes.append(step)
            edges.append(
                {"from": prev, "to": cid, **({"when": "pass"} if prev in check_ids else {})}
            )
            edges.append({"from": cid, "to": "build", "when": "fail", "max": rounds})
            check_ids.append(cid)
            prev = cid
        if reviewer:
            nodes.append({"id": "review", "kind": "review", "model": reviewer})
            edges.append(
                {"from": prev, "to": "review", **({"when": "pass"} if prev in check_ids else {})}
            )
            edges.append({"from": "review", "to": "build", "when": "refused", "max": rounds})
            prev = "review"
        nodes.append({"id": "deliver", "kind": "deliver"})
        when = "approved" if prev == "review" else ("pass" if prev in check_ids else "always")
        edges.append(
            {"from": prev, "to": "deliver", **({"when": when} if when != "always" else {})}
        )
        value = request.get("protect") or []
        protect = value if isinstance(value, list) else str(value).split()
        return {
            "name": "Engineering",
            "task": text,
            **({"check_all": True} if len(check_ids) > 1 else {}),
            **({"repo": repo} if repo else {}),
            **({"protect": protect} if protect else {}),
            "nodes": nodes,
            "edges": edges,
            "limits": {"minutes": 90, "calls": 30, "rounds": rounds},
        }

    if mode == "swarm":
        return {
            "name": "Swarm",
            "task": text,
            "nodes": [
                {
                    "id": "team",
                    "kind": "swarm",
                    "model": parts["lead"],
                    "workers": parts["workers"],
                    "code": True,
                },
                {"id": "deliver", "kind": "deliver"},
            ],
            "edges": [{"from": "team", "to": "deliver"}],
            "limits": {"minutes": 60, "calls": 40},
        }

    if not text:
        return None
    answerer = (str(request.get("agents") or "").split() or [parts["lead"]])[0]
    answer = {"id": "answer", "kind": "agent", "model": answerer}
    if request.get("effort"):
        answer["effort"] = request["effort"]
    return {
        "name": "Custom",
        "task": text,
        **({"repo": repo} if repo else {}),
        "nodes": [
            answer,
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [{"from": "answer", "to": "deliver"}],
        "limits": {"minutes": 30, "calls": 1, "retries": 0}
        if mode == "ask"
        else {"minutes": 30, "calls": 12},
    }


def _edge_label(edge: dict[str, Any]) -> str:
    when = str(edge.get("when") or "always")
    suffix = f" (on {when})" if when != "always" else ""
    bound = f" [max {edge['max']}]" if edge.get("max") is not None else ""
    return f"{edge.get('from')} → {edge.get('to')}{suffix}{bound}"


def compute_graph_diff(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Compute a structured, human-readable diff and affected gates between two workflow specs."""
    b_nodes = {
        str(n["id"]): n for n in (before.get("nodes") or []) if isinstance(n, dict) and n.get("id")
    }
    a_nodes = {
        str(n["id"]): n for n in (after.get("nodes") or []) if isinstance(n, dict) and n.get("id")
    }

    added_steps = []
    for nid in a_nodes:
        if nid not in b_nodes:
            target = a_nodes[nid].get("model") or a_nodes[nid].get("command")
            extra = f": {target}" if target else ""
            added_steps.append(f"+ {nid} ({a_nodes[nid].get('kind')}{extra})")
    removed_steps = [
        f"− {nid} ({b_nodes[nid].get('kind')})" for nid in b_nodes if nid not in a_nodes
    ]
    changed_steps = []
    for nid in a_nodes:
        if nid in b_nodes and a_nodes[nid] != b_nodes[nid]:
            changed_steps.append(f"~ {nid} updated")

    b_edges = {_edge_label(e): e for e in (before.get("edges") or []) if isinstance(e, dict)}
    a_edges = {_edge_label(e): e for e in (after.get("edges") or []) if isinstance(e, dict)}
    added_edges = [f"+ {label}" for label in a_edges if label not in b_edges]
    removed_edges = [f"− {label}" for label in b_edges if label not in a_edges]

    b_lim = dict(before.get("limits") or {})
    a_lim = dict(after.get("limits") or {})
    changed_limits = [
        f"{k}: {b_lim.get(k, 'default')} → {a_lim.get(k, 'default')}"
        for k in sorted(set(b_lim) | set(a_lim))
        if b_lim.get(k) != a_lim.get(k)
    ]

    affected_checks: list[str] = []
    for nid, node in a_nodes.items():
        if node.get("kind") not in GATES:
            continue
        b_out = [
            e for e in (before.get("edges") or []) if isinstance(e, dict) and e.get("from") == nid
        ]
        a_out = [
            e for e in (after.get("edges") or []) if isinstance(e, dict) and e.get("from") == nid
        ]
        if nid not in b_nodes:
            targets = ", ".join(_edge_label(e) for e in a_out) or "end"
            affected_checks.append(f"Added gate `{nid}` ({node.get('kind')}): {targets}")
        elif b_out != a_out:
            has_fail = any(e.get("when") in ("fail", "refused") for e in a_out)
            pass_to = next(
                (e.get("to") for e in a_out if e.get("when") not in ("fail", "refused")), "end"
            )
            if not has_fail and any(e.get("when") in ("fail", "refused") for e in b_out):
                affected_checks.append(
                    f"Gate `{nid}` now advances to `{pass_to}` on pass "
                    "and fails immediately without looping back"
                )
            else:
                affected_checks.append(
                    f"Gate `{nid}` routing updated: {', '.join(_edge_label(e) for e in a_out)}"
                )
    for nid, node in b_nodes.items():
        if nid not in a_nodes and node.get("kind") in GATES:
            affected_checks.append(f"Removed gate `{nid}` ({node.get('kind')})")

    return {
        "objective_preserved": str(before.get("task") or "") == str(after.get("task") or ""),
        "task": str(after.get("task") or ""),
        "added_steps": added_steps,
        "removed_steps": removed_steps,
        "changed_steps": changed_steps,
        "added_edges": added_edges,
        "removed_edges": removed_edges,
        "changed_limits": changed_limits,
        "affected_checks": affected_checks,
    }


def _set_overnight(
    spec: dict[str, Any],
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    limits: dict[str, Any],
    text: str,
    models: list[str],
    choices: controls.Controls,
) -> None:
    """Turn an open plan into an overnight run or back. Limits he named earlier still hold."""
    build = next((n for n in nodes if n.get("kind") == "build"), None)
    night = project_intent.overnight(text)
    if build is None or night == bool(spec.get("overnight")):
        return
    earlier = str(spec.get("task") or "").removesuffix(text)
    named, number = _named_so_far(spec, limits, text, models, choices)
    builders, planned = build.get("takes", 1), any(n.get("kind") == "plan" for n in nodes)
    plan = {**spec, "nodes": nodes, "edges": edges}
    guided = any(n.get("recovery") for n in nodes)
    if not night and not guided:
        _remove_recovery(plan)  # by day, merged work is not repaired without a planner
    back = [e for e in edges if e.get("when") == "fail"]
    if night:
        spec["overnight"] = True
        limits.update(_night_limits(text, named, builders, number))
        limits["retries"] = max(1, limits.get("retries") or 0)
        for edge in back:
            if number is None:
                edge.pop("max", None)
            elif number and not (guided and edge["from"] == "review"):
                edge["max"] = number
        if not back and _merges(nodes) and number != 0:
            _add_recovery(plan, "", build, number)
        return
    spec.pop("overnight")
    for node in nodes:
        node.pop("other_tool", None)
    repairs = WHOLE_PROJECT_REPAIRS if guided else 2
    if guided and project_intent.failure_scope(earlier) != "all":
        repairs = 1
    repairs = number or repairs
    calls = recovery_calls(builders, repairs, planned=planned)
    limits.update(minutes=90, calls=calls, cycles=repairs, retries=0 if guided else 1)
    limits.update(named)
    for edge in back:
        edge.setdefault("max", 1 if guided and edge["from"] == "review" else repairs)


def _new_end(
    spec: dict[str, Any],
    limits: dict[str, Any],
    text: str,
    models: list[str],
    choices: controls.Controls,
) -> None:
    """Other hours for an open overnight plan. The calls follow them until he sets a number."""
    minutes = choices.limits.get("minutes") or project_intent.new_end(text)
    if not minutes:
        return
    builders = next((n.get("takes", 1) for n in spec["nodes"] if n.get("kind") == "build"), 1)
    calls, named = limits.get("calls"), _named_so_far(spec, limits, text, models, choices)[0]
    usual = _night_calls(limits.get("minutes") or NIGHT_MINUTES, builders)
    if calls == usual and "calls" not in named:
        if (limits.get("cycles") or 0) >= calls:
            limits.pop("cycles", None)
        limits["calls"] = _night_calls(minutes, builders)
    limits["minutes"] = minutes


def _named_so_far(
    spec: dict[str, Any],
    limits: dict[str, Any],
    text: str,
    models: list[str],
    choices: controls.Controls,
) -> tuple[dict[str, Any], int | None]:
    """The limits and the number of repairs that his messages name. A later message wins."""
    said = []
    for message in str(spec.get("task") or "").removesuffix(text).split("\n\n"):
        with contextlib.suppress(controls.Clarify):
            said.append(controls.parse(message, models))
    named: dict[str, Any] = {}
    number = None
    for one in said:
        named.update(one.limits)
        if (found := _named_repairs(one)) is not None:
            number = found
    # A message that only sets a limit is not part of the task. A form can have changed it since.
    kept = _as_dict(spec.get("named_limits"))
    named.update({k: v for k, v in kept.items() if k != "repairs" and limits.get(k) == v})
    named.update(choices.limits)
    found = _named_repairs(choices)
    return named, kept.get("repairs", number) if found is None else found


def _named_repairs(choices: controls.Controls) -> int | None:
    """The number of repairs that a message names. Loop cycles cap the whole run instead."""
    if choices.repairs is not None:
        return choices.repairs
    return choices.limits.get("rounds")


def _other_tools(spec: dict[str, Any], models: list[str]) -> None:
    """Overnight, name the other tool for each step that can get stuck. The plan shows it.

    It gets one try after a plan or repair that got nowhere. A review names it as well, because
    by then both tools can have written part of the work.
    """
    nodes = [n for n in spec.get("nodes") or [] if n.get("kind") in ("plan", "build", "review")]
    team = any(n.get("require_files") for n in nodes)
    writing = [m for n in nodes if n["kind"] == "build" for m in n.get("models") or [n["model"]]]
    judging = [n["model"] for n in nodes if n["kind"] == "review"]
    planning = [m for m in TEAM_PLANNERS if m in models]
    for node in nodes:
        node.pop("other_tool", None)
        own = {m.partition(":")[0] for m in node.get("models") or [node["model"]]}
        pool = {"build": judging + models, "review": writing + models}.get(node["kind"], planning)
        if node["kind"] == "plan" and not (team or node.get("recovery")):
            pool = planning + writing + models
        other = next(
            (m for m in pool if m.partition(":")[0] in {"claude", "codex"} - own and m in models),
            "",
        )
        if other and spec.get("overnight"):
            node["other_tool"] = other


def _modify_workflow(
    before_spec: dict[str, Any],
    text: str,
    models: list[str],
    choices: controls.Controls | None = None,
) -> dict[str, Any]:
    """Apply one message to an open plan.

    Overnight, shared-out work has a planner for its repairs if that is possible. If the change
    leaves no room for one, such as "No review", the builder repairs without it.
    """
    try:
        return _changed_workflow(before_spec, text, models, choices)
    except ArenaError:
        plain = copy.deepcopy(before_spec)
        if not _unguide(plain):
            raise
    changed = _changed_workflow(plain, text, models, choices)
    changed["before_spec"] = before_spec
    changed["diff"] = compute_graph_diff(before_spec, changed["spec"])
    return changed


def _changed_workflow(
    before_spec: dict[str, Any],
    text: str,
    models: list[str],
    choices: controls.Controls | None,
) -> dict[str, Any]:
    spec = copy.deepcopy(before_spec)
    choices = choices or controls.parse(text, models)
    models = choices.restricted or models
    low = controls.edit_text(text)
    parts = workflows.roles(models)
    nodes: list[dict[str, Any]] = [
        dict(n) for n in (spec.get("nodes") or []) if isinstance(n, dict)
    ]
    edges: list[dict[str, Any]] = [
        dict(e) for e in (spec.get("edges") or []) if isinstance(e, dict)
    ]
    limits: dict[str, Any] = dict(spec.get("limits") or {})

    # 1. Explicit objective replacement only if explicitly asked ("set objective to ...").
    explicit_task = re.search(
        r"\b(?:change|set|replace|update)\s+(?:the\s+)?(?:objective|goal|task)\s+to\s+"
        r"[\"']?(.+?)[\"']?\s*$",
        text.strip(),
        re.IGNORECASE,
    )
    if explicit_task and "keep the objective" not in low and "keep the goal" not in low:
        spec["task"] = explicit_task.group(1).strip()

    if project_intent.overnight(text) or project_intent.not_overnight(text):
        _set_overnight(spec, nodes, edges, limits, text, models, choices)
    if before_spec.get("overnight") and spec.get("overnight"):
        _new_end({**spec, "nodes": nodes}, limits, text, models, choices)

    # 2. Remove retry / return / repair loops.
    remove_retry = bool(
        re.search(
            r"\b(?:remove|drop|delete|disable|eliminate)\s+"
            r"(?:the\s+|all\s+|any\s+)?(?:failure\s+)?"
            r"(?:retr(?:y|ies)(?:\s+loop)?|return(?:\s+path|\s+edge|\s+loop)?|repair(?:\s+loop|\s+edge|s)?|loop(?:s|ing)?)\b",
            low,
        )
    )
    if remove_retry or choices.repairs == 0:
        _remove_recovery({**spec, "nodes": nodes, "edges": edges})
    if remove_retry:
        order = {str(n.get("id")): idx for idx, n in enumerate(nodes)}
        edges = [
            e
            for e in edges
            if e.get("when") not in ("fail", "refused")
            and not (
                e.get("from") in order
                and e.get("to") in order
                and order[str(e.get("to"))] <= order[str(e.get("from"))]
            )
        ]
        limits["retries"] = 0

    # 3. Remove named step kinds if requested ("remove review", "remove plan", "remove summary").
    for removable in ("review", "plan", "summary", "verify"):
        if (
            (removable == "review" and choices.review is False)
            or (removable == "plan" and choices.plan is False)
            or re.search(
                rf"\b(?:remove|drop|delete)\s+(?:the\s+)?{removable}(?:er|\s+step|\s+gate)?\b", low
            )
        ):
            gone_ids = {str(n["id"]) for n in nodes if n.get("kind") == removable}
            for gid in gone_ids:
                incoming = [e for e in edges if e.get("to") == gid]
                outgoing_pass = next(
                    (
                        e
                        for e in edges
                        if e.get("from") == gid and e.get("when") not in ("fail", "refused")
                    ),
                    None,
                )
                edges = [e for e in edges if e.get("from") != gid and e.get("to") != gid]
                if outgoing_pass:
                    for inc in incoming:
                        edges.append({**inc, "to": outgoing_pass["to"]})
            nodes = [n for n in nodes if str(n.get("id")) not in gone_ids]

    # 4. Add review / verify gate before deliver (or at the end).
    wants_review = choices.review is True or bool(
        re.search(
            r"\b(?:add|insert|include|require|with)\s+(?:a\s+|an\s+|independent\s+)?review(?:er|\s+step|\s+gate)?\b",
            low,
        )
    )
    wants_verify = bool(
        re.search(
            r"\b(?:add|insert|include|require)\s+(?:a\s+|an\s+)?verif(?:y|ier|ication)(?:\s+step|\s+gate)?\b",
            low,
        )
    )
    has_build = any(n.get("kind") == "build" for n in nodes) and bool(
        spec.get("repo") or workflows.needs_repo({"nodes": nodes})
    )

    if (wants_review or wants_verify) and not any(
        n.get("kind") in (("review",) if has_build and wants_review else ("review", "verify"))
        for n in nodes
    ):
        gate_kind = "review" if has_build else "verify"
        gate_id = gate_kind
        suffix = 1
        existing_ids = {str(n.get("id")) for n in nodes}
        while gate_id in existing_ids:
            suffix += 1
            gate_id = f"{gate_kind}{suffix}"

        # Pick a provider distinct from whoever builds/solves!
        work_models = [
            str(n.get("model") or "")
            for n in nodes
            if n.get("kind") in ("build", "agent", "swarm") and n.get("model")
        ]
        work_provider = work_models[0].partition(":")[0] if work_models else ""
        judge_model = next(
            (m for m in models if m.partition(":")[0] != work_provider),
            parts["reviewer" if gate_kind == "review" else "verifier"],
        )
        gate_node = {"id": gate_id, "kind": gate_kind, "model": judge_model}

        deliver_idx = next((i for i, n in enumerate(nodes) if n.get("kind") == "deliver"), -1)
        if deliver_idx >= 0:
            deliver_id = str(nodes[deliver_idx]["id"])
            nodes.insert(deliver_idx, gate_node)
            rewired = False
            for e in edges:
                if e.get("to") == deliver_id and e.get("when") not in ("fail", "refused"):
                    e["to"] = gate_id
                    rewired = True
            if not rewired and deliver_idx > 0:
                prev_node = nodes[deliver_idx - 1]
                prev_when = "pass" if prev_node.get("kind") in GATES else "always"
                edges.append(
                    {
                        "from": str(prev_node["id"]),
                        "to": gate_id,
                        **({"when": prev_when} if prev_when != "always" else {}),
                    }
                )
            edges.append({"from": gate_id, "to": deliver_id, "when": "approved"})
        else:
            tail_node = nodes[-1] if nodes else None
            nodes.append(gate_node)
            nodes.append({"id": "deliver", "kind": "deliver"})
            if tail_node is not None:
                prev_when = "pass" if tail_node.get("kind") in GATES else "always"
                edges.append(
                    {
                        "from": str(tail_node["id"]),
                        "to": gate_id,
                        **({"when": prev_when} if prev_when != "always" else {}),
                    }
                )
            edges.append({"from": gate_id, "to": "deliver", "when": "approved"})

        ways = [e for e in edges if e.get("when") in ("fail", "refused")]
        if ways and not remove_retry and spec.get("overnight"):
            edges.append({**ways[0], "from": gate_id})  # as open as the way back from the checks
        elif ways and not remove_retry:
            return_target = next(
                (str(n["id"]) for n in nodes if n.get("kind") in ("build", "agent", "swarm")),
                "",
            )
            if return_target:
                edges.append(
                    {
                        "from": gate_id,
                        "to": return_target,
                        "when": "refused",
                        "max": int(limits.get("rounds") or 2),
                    }
                )

    # 5. Add plan at start or summary at end if asked.
    if (
        choices.plan
        or re.search(r"\b(?:add|insert|include)\s+(?:a\s+)?plan(?:ner|\s+step)?\b", low)
    ) and not any(n.get("kind") == "plan" for n in nodes):
        first_id = str(nodes[0]["id"]) if nodes else ""
        nodes.insert(0, {"id": "plan", "kind": "plan", "model": parts["planner"]})
        if first_id:
            edges.insert(0, {"from": "plan", "to": first_id})

    if re.search(r"\b(?:add|insert|include)\s+(?:a\s+)?summary(?:\s+step)?\b", low) and not any(
        n.get("kind") == "summary" for n in nodes
    ):
        # The repair step of an overnight plan stands behind the last one. Nothing follows it.
        line = [n for n in nodes if not (spec.get("overnight") and n.get("id") == "repair")]
        last_id, last_kind = (str(line[-1]["id"]), line[-1].get("kind")) if line else ("", "")
        nodes.append({"id": "summary", "kind": "summary", "model": parts["lead"]})
        if last_id:
            edges.append(
                {
                    "from": last_id,
                    "to": "summary",
                    **({"when": "pass"} if last_kind in GATES else {}),
                }
            )

    if choices.repairs is not None or "rounds" in choices.limits:
        repairs = choices.repairs if choices.repairs is not None else choices.limits["rounds"]
        if repairs == 0:
            edges = [e for e in edges if e.get("when") not in ("fail", "refused")]
        else:
            night = bool(spec.get("overnight"))
            if night and choices.repairs and _merges(nodes) and not _repairs(nodes):
                build = next(n for n in nodes if n["kind"] == "build")
                _add_recovery({"nodes": nodes, "edges": edges}, "", build, repairs)
            guides = {n["id"] for n in nodes if n.get("recovery")}
            for edge in edges:
                if edge.get("when") in ("fail", "refused"):
                    once = edge["to"] in guides and edge["from"] == "review"
                    edge["max"] = 1 if once else repairs
            if choices.repairs is not None and has_build and not (night and _repairs(nodes)):
                if any(n["kind"] == "merge" for n in nodes):
                    raise controls.Clarify("Which step should repair a failed merged build?")
                builder = next(n["id"] for n in nodes if n["kind"] == "build")
                for node in nodes:
                    if node["kind"] in ("check", "review") and not any(
                        e["from"] == node["id"] and e.get("when") in ("fail", "refused")
                        for e in edges
                    ):
                        edges.append(
                            {"from": node["id"], "to": builder, "when": "fail", "max": repairs}
                        )
            if guides and not night:  # by day he approves a number of calls, so the two must agree
                builders = next((n.get("takes", 1) for n in nodes if n["kind"] == "build"), 1)
                planned = any(n["kind"] == "plan" and not n.get("recovery") for n in nodes)
                calls = choices.limits.get("calls") or limits.get("calls") or 0
                usual = recovery_calls(builders, limits.get("cycles") or 1, planned=planned)
                named, _ = _named_so_far(spec, limits, text, models, choices)
                if calls == usual and "calls" not in named:
                    limits["calls"] = recovery_calls(builders, repairs, planned=planned)
                elif calls:
                    fits = affordable_repairs(calls, builders, repairs, planned=planned)
                    repairs = max(1, fits)
                for edge in edges:
                    if edge.get("when") == "fail" and (edge.get("max") or 0) > repairs:
                        edge["max"] = repairs
            limits.update(rounds=repairs, cycles=repairs)
    named = {**choices.limits}
    if (number := _named_repairs(choices)) is not None:
        named["repairs"] = number
    named = {k: v for k, v in named.items() if isinstance(v, (int, float))}
    if named:
        spec["named_limits"] = {**_as_dict(spec.get("named_limits")), **named}
    limits = {**open_limits({**spec, "limits": limits}), **choices.limits}
    if {"calls", "parallel"}.intersection(choices.limits) and any(
        n.get("require_files") or n.get("recovery") for n in nodes
    ):
        spec["suggested_limits"] = False
    for node in nodes:
        if node.get("require_files"):
            _team_budget(node["takes"], limits)
    choices.apply_roles(nodes, models)
    spec["nodes"] = nodes
    spec["edges"] = edges
    spec["limits"] = limits
    if spec.get("overnight"):
        _other_tools(spec, choices.restricted or models)

    repo = str(spec.get("repo") or "")
    checked = workflows.check(spec, str(spec.get("task") or ""), repo)
    return _workflow_edit(before_spec, checked)


def _workflow_edit(before_spec: dict[str, Any], checked: dict[str, Any]) -> dict[str, Any]:
    diff = compute_graph_diff(before_spec, checked["spec"])
    return {
        "intent": "modify",
        "mutate_draft": True,
        "before_spec": before_spec,
        "spec": checked["spec"],
        "checked": checked,
        "diff": diff,
    }


# --------------------------------------------------------------------------- 4. Engineering


def _checks_proposal(root: Path, text: str, repo: str, settings: dict[str, Any]) -> dict[str, Any]:
    """Use ordinary revision-bound workflows for diagnostics, without a writer."""
    from . import recipe

    top = projects.repository_root(Path(repo).expanduser()) if repo else None
    if repo and top is None:
        raise controls.Clarify("Choose a Git project with a commit to run isolated checks.")
    current = _as_dict(settings.get("flow"))
    existing = _as_dict(current.get("spec"))
    minutes = 15
    if current.get("mode") == "checks" and top and existing.get("repo") == str(top):
        settings = {**settings, "checks": _plan_checks(existing)}
        minutes = _as_dict(existing.get("limits")).get("minutes", minutes)
    checks, source = recipe._checks_for(root, top, settings) if top else ([], "none")
    if checks and re.search(r"\bpytest\b", text, re.I):
        command = checks[0].partition("=")[2]
        quiet = bool(re.search(r"\bpytest\s+-q\b", text, re.I))
        if len(checks) != 1 or not re.search(
            r"(?:^|[\s/])pytest" + (r"\s+-q" if quiet else r"(?:\s+-q)?") + "$", command
        ):
            raise controls.Clarify(
                "The configured checks differ from this pytest request. Run all project checks?"
            )
    nodes = workflows.check_nodes(checks) or [{"id": "tests", "kind": "check", "command": ""}]
    spec: dict[str, Any] = {
        "name": "Project checks",
        "task": text,
        **({"repo": str(top)} if top else {}),
        "limits": {"minutes": minutes, "parallel": 1, "calls": 0, "retries": 0},
        "nodes": nodes,
        "edges": [
            {"from": before["id"], "to": after["id"], "when": outcome}
            for before, after in zip(nodes, nodes[1:], strict=False)
            for outcome in ("pass", "fail")
        ],
    }
    checked = workflows.check(spec) if checks else {}
    return {
        "intent": "checks",
        "mutate_draft": True,
        "repo": str(top) if top else "",
        "checks": {"lines": checks, "source": source},
        "spec": checked.get("spec", spec),
        "checked": checked,
    }


def _plan_checks(spec: dict[str, Any]) -> list[str]:
    return [
        f"{node['id']}={node['command']}"
        for node in spec.get("nodes", [])
        if isinstance(node, dict)
        and node.get("kind") == "check"
        and node.get("id")
        and node.get("command")
    ]


def _team_budget(workers: int, limits: dict[str, Any]) -> None:
    minimum = workers + 2
    if limits.get("calls", minimum) < minimum:
        raise controls.Clarify(
            f"A planner, {workers} builders and an independent reviewer need at least "
            f"{minimum} calls. Raise the limit or use fewer agents?"
        )


def _requests_recovery(task: str) -> bool:
    return bool(
        re.search(
            r"\b(?:for (?:the )?recovery|to recover|automatically recover|recover automatically|"
            r"(?:enable|use|with) (?:automatic )?recovery)\b",
            task,
            re.I,
        )
    )


# A request for a whole working project can need more than one repair. Each has to be progress.
WHOLE_PROJECT_REPAIRS = 3
# An overnight run is long enough to finish by the morning. No agent answers every two minutes
# all night, so the calls do not end the run before the time does.
NIGHT_MINUTES = 480
MINUTES_PER_CALL = 2


def _night_calls(minutes: int, builders: int) -> int:
    calls = max(minutes // MINUTES_PER_CALL, recovery_calls(builders, 1, planned=True))
    return int(min(calls, LIMIT_RANGES["calls"][1]))


def _night_limits(
    text: str, named: dict[str, Any], builders: int, repairs: int | None
) -> dict[str, int]:
    """The hours and calls of an overnight run, unless he names his own.

    Without a number of repairs or loop cycles there are as many as calls, which caps nothing.
    """
    minutes = named.get("minutes") or project_intent.minutes_until(text) or NIGHT_MINUTES
    calls = named.get("calls") or _night_calls(minutes, builders)
    cycles = named.get("cycles") or repairs or min(calls, LIMIT_RANGES["cycles"][1])
    return {"minutes": minutes, "calls": calls, "cycles": cycles}


def _guided_repairs(task: str, choices: controls.Controls) -> int | None:
    """How many guided repairs to propose. Other requests keep a single one.

    None is an overnight run: as many as make progress, unless he names a number.
    """
    if project_intent.overnight(task):
        return _named_repairs(choices) or None
    if project_intent.failure_scope(task) != "all":
        return 1
    return choices.repairs or WHOLE_PROJECT_REPAIRS


def _repair_limits(
    limits: dict[str, Any],
    choices: controls.Controls,
    repairs: int | None,
    builders: int,
    *,
    planned: bool,
    default_calls: bool,
) -> int | None:
    """Set the calls these repairs need, or fit the repairs into the limits that were asked for."""
    if repairs is None:
        return None if affordable_repairs(limits["calls"], builders, 1, planned=planned) > 0 else 0
    if default_calls:
        limits["calls"] = recovery_calls(builders, repairs, planned=planned)
    repairs = affordable_repairs(limits["calls"], builders, repairs, planned=planned)
    repairs = min(repairs, choices.limits.get("cycles", repairs))
    if repairs > 0 and "cycles" not in choices.limits:
        limits["cycles"] = repairs
    return repairs


def _single_recovery(spec: dict[str, Any], models: list[str], choices: controls.Controls) -> None:
    """Replace a direct retry with guided repairs on eligible new builds only."""
    nodes, limits = spec["nodes"], spec["limits"]
    build = next(n for n in nodes if n["kind"] == "build")
    review = next((n for n in nodes if n["kind"] == "review"), None)
    plan = next((n for n in nodes if n["kind"] == "plan"), None)
    task = spec["task"]
    requested = _requests_recovery(task)
    if choices.repairs == 0:
        return
    repairs = _guided_repairs(task, choices)
    if (
        choices.plan is False
        or choices.repairs not in (None, repairs)
        or not review
        or review["model"].partition(":")[0] == build["model"].partition(":")[0]
    ):
        if requested:
            raise controls.Clarify(
                "Guided recovery needs a planner, one repair and an independent reviewer."
            )
        return
    preferred = team_followup.planner_for_task(task)
    planner = preferred or next((name for name in TEAM_PLANNERS if name in models), "")
    if planner not in models:
        if requested or preferred:
            raise controls.Clarify("Which available planner can recover, Fable 5.2 or Astra 6.3?")
        return
    planned = bool(plan)
    # writer, failure, read-only plan, repair, fresh review
    minimum = recovery_calls(1, 1, planned=planned) - 1
    if limits["calls"] < minimum:
        if requested:
            raise controls.Clarify(f"Guided recovery needs at least {minimum} calls.")
        return
    if plan and "plan" not in choices.roles and team_followup.planner_role(task) != "recover":
        plan["model"] = planner
    review["independent"] = True
    night = bool(spec.get("overnight"))
    repairs = _repair_limits(
        limits,
        choices,
        repairs,
        1,
        planned=planned,
        default_calls="calls" not in choices.limits and not night,
    )
    for key, value in (("rounds", 1), ("retries", int(night))):
        if key not in choices.limits:
            limits[key] = value
    spec["edges"] = [e for e in spec["edges"] if e.get("when") not in ("fail", "refused")]
    _add_recovery(spec, planner, build, repairs)


def _team_recovery(
    spec: dict[str, Any],
    models: list[str],
    choices: controls.Controls,
    *,
    preferred: str = "",
    default_calls: bool,
    adaptive: bool = False,
    recovery_only: bool = False,
) -> None:
    """Reserve one plan, the in-scope repairs and a second review in the proposal only."""
    nodes, limits = spec["nodes"], spec["limits"]
    build = next(n for n in nodes if n.get("require_files"))
    plan = next(n for n in nodes if n["id"] == "plan")
    needs_recovery = _requests_recovery(spec["task"])
    if preferred and preferred not in models:
        raise controls.Clarify(f"{preferred} is unavailable. Which listed planner should be used?")
    planner = preferred or next((name for name in TEAM_PLANNERS if name in models), "")
    # Overnight, merged work is repaired without a planner as well, so nothing has to be asked.
    wanted = (needs_recovery or choices.repairs) and not spec.get("overnight")
    if not planner:
        if wanted:
            raise controls.Clarify(
                "Automatic team recovery needs Fable 5.2 or Astra 6.3 for planning."
            )
        return
    if not recovery_only and ("plan" not in choices.roles or preferred):
        plan["model"] = planner
    if adaptive:
        build["adaptive"] = True
    if choices.repairs == 0:
        return
    repairs = _repair_limits(
        limits,
        choices,
        _guided_repairs(spec["task"], choices),
        build["takes"],
        planned=True,
        default_calls=default_calls and not spec.get("overnight"),
    )
    if repairs is not None and repairs < 1:
        if wanted:
            minimum = recovery_calls(build["takes"], 1, planned=True) - 1
            raise controls.Clarify(
                f"One team repair needs at least {minimum} calls including verification review."
            )
        return
    _remove_recovery(spec)
    _add_recovery(spec, planner, build, repairs)


def _add_recovery(
    spec: dict[str, Any], planner: str, build: dict[str, Any], repairs: int | None
) -> None:
    """Send failed work to a repair step and from there back to the first check.

    A planner guides each repair. Without one, which only merged work overnight can have, the
    builder gets the failure itself.
    """
    nodes, edges = spec["nodes"], spec["edges"]
    checks = [n["id"] for n in nodes if n["kind"] == "check"]
    judges = [n["id"] for n in nodes if n["kind"] == "review"]
    if not checks or _repairs(nodes):
        return  # a plan of his own can have no check, or its own step with this name
    first, model = "recover" if planner else "repair", (build.get("models") or [build["model"]])[0]
    if planner:
        nodes.append({"id": "recover", "kind": "plan", "model": planner, "recovery": True})
    nodes.append({"id": "repair", "kind": "build", "model": model})
    most = {"max": repairs} if repairs else {}
    once = {"max": 1} if repairs and planner else most
    edges.extend({"from": key, "to": first, "when": "fail", **most} for key in checks)
    edges.extend({"from": key, "to": first, "when": "fail", **once} for key in judges)
    if planner:
        edges.append({"from": "recover", "to": "repair"})
    edges.append({"from": "repair", "to": checks[0]})


def _unguide(spec: dict[str, Any]) -> bool:
    """Turn overnight repairs of shared-out work into those of a plan without a planner.

    A team that he asked for keeps its planner and its independent review.
    """
    nodes, edges = spec.get("nodes") or [], spec.get("edges") or []
    guides = {n["id"] for n in nodes if n.get("recovery")}
    task = str(spec.get("task") or "")
    if not (spec.get("overnight") and guides and _merges(nodes)):
        return False
    if project_intent.team_size(task) is not None:
        return False
    # The planner needs these. An independent review can also be his own wish.
    needed = {"require_files", "adaptive"}
    if not controls.independent_review(task.lower()):
        needed.add("independent")
    nodes[:] = [
        {key: value for key, value in n.items() if key not in needed}
        for n in nodes
        if n["id"] not in guides
    ]
    edges[:] = [
        {**e, "to": "repair"} if e["to"] in guides else e for e in edges if e["from"] not in guides
    ]
    return True


def _merges(nodes: list[dict[str, Any]]) -> bool:
    return any(n.get("kind") == "merge" for n in nodes)


def _repairs(nodes: list[dict[str, Any]]) -> bool:
    return any(n.get("id") == "repair" for n in nodes)


def _remove_recovery(spec: dict[str, Any]) -> None:
    unguided = spec.get("overnight") and _merges(spec["nodes"])
    if unguided or any(n.get("recovery") for n in spec["nodes"]):
        extra = {"recover", "repair"}
        spec["nodes"][:] = [n for n in spec["nodes"] if n["id"] not in extra]
        ends = [e for e in spec["edges"] if not extra.intersection((e["from"], e["to"]))]
        spec["edges"][:] = ends


def _reconfigure_team(
    spec: dict[str, Any],
    text: str,
    models: list[str],
    notice: str,
    *,
    from_run: bool,
) -> dict[str, Any]:
    task, repo = spec.get("task"), spec.get("repo")
    if not task or not repo or not _plan_checks(spec) or not spec.get("limits", {}).get("calls"):
        raise controls.Clarify(
            "Select a project, objective and required checks before editing the team."
        )
    choices = controls.parse(task, models)
    eligible = choices.restricted or models
    build = next(n for n in spec["nodes"] if n["id"] == "build")
    team = bool(build.get("require_files"))
    old_calls = spec["limits"]["calls"]
    old_size = project_intent.team_size(task) or build.get("takes", 1)
    original = next((n for n in spec["nodes"] if n.get("recovery")), None)
    default = (
        from_run
        and team
        and not original
        and spec.get("suggested_limits") is not False
        and "calls" not in choices.limits
        and old_calls == old_size + 2
    )
    preferred = team_followup.requested_model(text)
    role = team_followup.planner_role(text)
    plan = next((n for n in spec["nodes"] if n["id"] == "plan"), None)
    if role == "plan" and not plan:
        raise controls.Clarify(
            "This build has no initial plan. Use that model for recovery or add a planner?"
        )
    if re.search(r"\b(?:smarter|better|stronger|more capable) models?\b", text, re.I):
        preferred = next((name for name in TEAM_PLANNERS if name in eligible), "")
        if not preferred:
            raise controls.Clarify(
                "Neither Fable 5.2 nor Astra 6.3 is available to plan this team."
            )
        selected = [n for n in (plan, original) if n and (not role or role == n["id"])]
        if selected and all(n["model"] == preferred for n in selected):
            raise controls.Clarify(
                "Planning already uses the strongest model available, so nothing was changed."
            )
        if plan and role != "recover":
            plan["model"] = preferred
    if original:
        if preferred and role != "plan":
            original["model"] = preferred
        if original["model"] not in eligible:
            raise controls.Clarify("The selected recovery planner is unavailable or excluded.")
    elif (from_run and role != "plan") or role == "recover":
        _team_recovery(
            spec,
            eligible,
            choices,
            preferred=preferred,
            default_calls=default,
            adaptive=(text == "Preview recovery" and project_intent.adaptive_team(task)),
            recovery_only=role == "recover",
        )
        if (
            default
            and "parallel" not in choices.limits
            and any(n.get("recovery") for n in spec["nodes"])
        ):
            spec["suggested_limits"] = True
    required = (
        build["takes"] + 4 if team else 4 + int(any(n["id"] == "plan" for n in spec["nodes"]))
    )
    if role == "recover" and (
        not any(n.get("recovery") for n in spec["nodes"]) or spec["limits"]["calls"] < required
    ):
        raise controls.Clarify(
            "The current limits do not allow automatic recovery. Change them first?"
        )
    if team:
        _team_budget(build["takes"], spec["limits"])
    if spec.get("overnight"):
        _other_tools(spec, eligible)
    checked = workflows.check(spec, task, repo)
    if (new_calls := spec["limits"]["calls"]) != old_calls:
        notice += f" This proposal changes the maximum from {old_calls} to {new_calls} calls."
    return {
        "intent": "engineering",
        "reconfigured": True,
        "from_team_run": from_run,
        "mutate_draft": True,
        "mode": "engineering",
        "repo": repo,
        "checks": {"lines": _plan_checks(spec), "source": "from original request"},
        "spec": checked["spec"],
        "checked": checked,
        "rechecked": notice,
    }


def _engineering_proposal(
    root: Path,
    text: str,
    repo: str,
    models: list[str],
    *,
    objective: str | None = None,
    settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    settings = settings or {}
    workers = project_intent.team_size(text)
    if workers is not None:
        team_followup.check_delegation(text)
    if workers is not None or any(m in TEAM_PLANNERS for m in models):
        # Catalogue order can include many versions from one provider. Use the
        # normal CLI choices unless the request assigns a specific role.
        from .recipe import usual_model

        defaults = {usual_model("claude"), usual_model("codex")}
        models = sorted(models, key=lambda m: m not in defaults)
    choices = controls.parse(text, models)
    models = choices.restricted or models
    choices.include_settings(settings, models)
    if not any(m.partition(":")[0] in ("claude", "codex") for m in models):
        raise controls.Clarify(
            "Which available Claude Code or Codex model may implement the change?"
        )
    parts = workflows.roles(models)
    low = text.lower()
    creating = objective is not None
    task = text.strip() if objective is None else objective

    # Check if user named a known project in their prompt when repo was blank.
    chosen_repo = repo.strip()
    top = projects.repository_root(Path(chosen_repo).expanduser()) if chosen_repo else None
    if chosen_repo and top is None and Path(chosen_repo).expanduser().is_dir():
        raise controls.Clarify(
            "Ask read-only questions here. Changes need a Git project with a commit."
        )
    known_projects = (
        [] if top else [p for p in projects.listing(root, History(root).runs()) if p.get("git")]
    )
    if not chosen_repo and not settings.get("repo_cleared"):
        # An earlier read-only question may have started in a subdirectory.
        # Builds always start at the Git root and need that checkout's protections.
        matches = {
            projects.repository_root(Path(p["path"]))
            for p in known_projects
            if len(p["name"]) > 2 and re.search(rf"\b{re.escape(p['name'].lower())}\b", low)
        }
        matches.discard(None)
        if len(matches) == 1:
            top = matches.pop()
    resolved_repo = str(top) if top else ""

    checks: list[str] = []
    checks_source = "none"
    explicit = settings.get("protect") or []
    protect = explicit if isinstance(explicit, list) else str(explicit).split()
    missing_prereqs: list[str] = []
    if top is not None:
        from . import recipe as recipe_mod

        checks, checks_source, protect = recipe_mod._project_settings(root, top, settings)
        if not checks:
            missing_prereqs.append(
                "Could not identify commands for every test suite. "
                "Supply all required checks as name=command."
            )
    else:
        if chosen_repo:
            missing_prereqs.append(f"{chosen_repo} is not a Git repository.")
        else:
            missing_prereqs.append("Choose a Git project for this engineering change.")

    wants_review = (
        bool(re.search(r"\b(review|reviewer|second\s+look|approve)\b", low))
        or len({m.partition(":")[0] for m in models}) > 1
    )
    if choices.review is not None:
        wants_review = choices.review

    team_request = re.sub(
        r"\b(?:do not|don't|never|without|avoid|no)\s+(?:us(?:e|ing)\s+)?"
        r"(?:split(?:ting)?|divid(?:e|ing)|shar(?:e|ing) parts|merg(?:e|ing) branches|"
        r"(?:two|three|\d+|parallel|competing)\s+(?:builders?|takes?|implementers?))\b",
        "",
        low.replace("’", "'"),
    )
    if workers is not None:
        if re.search(
            r"\b(?:(?:competing|different) (?:solutions?|takes|implementations|versions|attempts)|"
            r"(?:choose|pick|review) (?:the )?winner)\b",
            low,
        ):
            raise controls.Clarify(
                "Should the agents divide one change or build competing versions for comparison?"
            )
        if re.search(
            r"\b(?:one|another) (?:agent )?(?:to |for )?(?:implement|build|review|test)\b", low
        ):
            raise controls.Clarify(
                "How many builders should work on separate parts? Planning and review each "
                "take one additional call."
            )
        if not 2 <= workers <= MAX_TAKES:
            raise controls.Clarify(
                f"How many builders should share the work, from 2 to {MAX_TAKES}?"
            )
        if choices.review is False or re.search(
            r"\b(?:do not|don't|never|without|avoid|no) (?:split(?:ting)?|divid(?:e|ing))\b",
            low.replace("’", "'"),
        ):
            raise controls.Clarify(
                "An engineering team divides the work and reviews the combined changes. "
                "Use a single builder instead?"
            )
        choices.independent = wants_review = True
        _team_budget(workers, choices.limits)
    wants_parallel = bool(
        re.search(
            r"\b(two|three|\d+|parallel|competing)\s+(?:builders?|takes?|implementers?)\b",
            team_request,
        )
    )
    names, joint = controls.split_assignment(team_request)
    wants_split = (
        workers is not None
        or bool(names)
        or bool(
            re.search(
                r"\b((?:split|divide) (?:(?:the |this )?(?:work|task)|across|between)|"
                r"share\s+parts|merge\s+branches)\b",
                team_request,
            )
        )
    )
    takes = workers or (
        _word_number(
            team_request,
            r"\b(two|three|four|\d+)\s+(?:(?:parallel|competing)\s+)?(?:builders?|takes?|implementers?)\b",
            2,
        )
        if (wants_parallel or wants_split)
        else 1
    )

    builder = choices.builder(models, parts["builder"])
    reviewer = choices.roles.get("review") or next(
        (m for m in models if m.partition(":")[0] != builder.partition(":")[0]), builder
    )
    builders = parts["builders"]
    split_notice = ""
    if wants_split and takes > 1:
        # A leading "have Claude and Codex split the work and get the project working"
        # delegates the outcome. A separate assignment or "between" names the writers.
        if (
            joint
            and set(names) == {"claude", "codex"}
            and project_intent.OUTCOME.match(project_intent.goal(joint))
        ):
            names = ()
            available = {m.partition(":")[0] for m in builders}
            if missing := {"claude", "codex"} - available:
                split_notice = (
                    f"{missing.pop().title()} is unavailable or excluded. "
                    f"This split uses only {builder.partition(':')[0].title()}."
                )
        builders = choices.split_builders(
            names,
            builders,
            reviewer if wants_review else "",
            default=builder if workers is not None else "",
        )
        builder = builders[0]

    repairs = (
        choices.repairs
        if choices.repairs is not None
        else choices.limits.get("rounds", 1 if creating else 2)
    )
    night = project_intent.overnight(text)
    # Overnight, the number of repairs that he names, or None for as many as make progress.
    number = _guided_repairs(text, choices) if night else None
    if (
        choices.repairs
        and wants_split
        and not night
        and (workers is None or choices.repairs > (_guided_repairs(text, choices) or 0))
    ):
        raise controls.Clarify(
            "Split builds cannot return to a single builder. Use one builder for repairs?"
        )
    if choices.plan is False and wants_split:
        raise controls.Clarify("Splitting work requires a planner. Use one builder without a plan?")
    if workers is not None:
        repairs = 0  # Team recovery is a separate, approved path on the merged branch.
    # Only a planner can stop before a builder starts, so every build has one unless the
    # request refuses it or its own call limit leaves no room. The proposal then says so.
    asked = takes * (1 + int(wants_review)) + (choices.repairs or 0)
    planned = choices.plan is not False and bool(
        creating or wants_split or choices.plan or choices.limits.get("calls", asked + 1) > asked
    )
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []

    if planned:
        nodes.append({"id": "plan", "kind": "plan", "model": parts["planner"]})

    build_node: dict[str, Any] = {"id": "build", "kind": "build", "model": builder}
    if takes > 1:
        build_node["takes"] = takes
        # Extra registry entries cannot receive a part and must not affect the cost preflight.
        build_node["models"] = builders[:takes]
        if wants_split:
            build_node["split"] = True
        if workers is not None:
            build_node["require_files"] = True
    nodes.append(build_node)
    if planned:
        edges.append({"from": "plan", "to": "build"})

    prev = "build"
    if wants_split and takes > 1:
        nodes.append({"id": "merge", "kind": "merge"})
        edges.append({"from": "build", "to": "merge"})
        prev = "merge"

    # Integrated whole-project test gate(s).
    check_ids: list[str] = []
    most = {} if night and number is None else {"max": repairs}
    # Missing commands become empty, unlaunchable fields after graph validation below.
    for step in workflows.check_nodes(checks or ["tests=true"], reserved={"recover", "repair"}):
        cid = step["id"]
        nodes.append(step)
        edges.append({"from": prev, "to": cid, **({"when": "pass"} if prev in check_ids else {})})
        if repairs > 0 and not (wants_split and takes > 1):
            edges.append({"from": cid, "to": "build", "when": "fail", **most})
        check_ids.append(cid)
        prev = cid

    if wants_review:
        nodes.append({"id": "review", "kind": "review", "model": reviewer})
        edges.append({"from": prev, "to": "review", "when": "pass"})
        if repairs > 0 and not (wants_split and takes > 1):
            edges.append({"from": "review", "to": "build", "when": "refused", **most})
        prev = "review"

    nodes.append({"id": "deliver", "kind": "deliver"})
    edges.append(
        {"from": prev, "to": "deliver", "when": "approved" if prev == "review" else "pass"}
    )

    # Shared repair allowance: setting cycles = repairs enforces one shared repair pool across
    # both tests and review.
    base_calls = int(planned) + takes * (1 + int(wants_review)) * (1 + max(0, repairs))
    spec: dict[str, Any] = {
        "name": "Engineering",
        "task": task,
        **({"check_all": True} if len(check_ids) > 1 else {}),
        **({"repo": resolved_repo} if resolved_repo else {}),
        "nodes": nodes,
        "edges": edges,
        "limits": {
            "minutes": 90,
            "calls": workers + 2 if workers is not None else max(4, base_calls + 2),
            "parallel": min(4, max(1, takes)),
            "rounds": max(1, repairs),
            "cycles": max(1, repairs) if repairs > 0 else 1,
            "retries": 1 if repairs or night else 0,
            **(_night_limits(text, choices.limits, takes, number) if night else {}),
            **choices.limits,
        },
    }
    if night:
        spec["overnight"] = True
    if choices.repairs == 0:  # the box for overnight supervision must not add one
        spec["named_limits"] = {"repairs": 0}
    choices.apply_roles(nodes, models)
    review = next((n for n in nodes if n["kind"] == "review"), None)
    judge = review["model"].partition(":")[0] if review else ""
    providers = {m.partition(":")[0] for m in build_node.get("models") or [build_node["model"]]}
    second_look = judge in providers and (wants_split or len(providers) == 1)
    # Overnight, all shared-out work can be repaired once it is merged, as a team's can by day.
    shared = night and wants_split and takes > 1 and choices.repairs != 0
    if (
        shared
        and review
        and not second_look
        and not creating
        and any(m in TEAM_PLANNERS for m in models)
    ):
        build_node["require_files"] = review["independent"] = True
    if protect:
        spec["protect"] = protect
    if build_node.get("require_files"):
        preferred = team_followup.planner_for_task(text)
        recovery_only = team_followup.planner_role(text) == "recover"
        if preferred and not recovery_only and choices.roles.get("plan", preferred) != preferred:
            raise controls.Clarify(
                "The selected planner and your named model differ. Which should plan?"
            )
        _team_recovery(
            spec,
            models,
            choices,
            preferred=preferred,
            default_calls="calls" not in choices.limits,
            adaptive=workers is not None and project_intent.adaptive_team(text),
            recovery_only=recovery_only and "plan" in choices.roles,
        )
    elif takes == 1 and not creating and not wants_split:
        _single_recovery(spec, models, choices)
    if shared and not any(n.get("recovery") for n in nodes):
        _add_recovery(spec, "", build_node, number)
    if workers is not None or any(n.get("recovery") for n in nodes):
        spec["suggested_limits"] = not {"calls", "parallel"}.intersection(choices.limits)
    for node in nodes:
        if "model" in node:
            seat = "b1" if node["kind"] == "build" else node["kind"]
            effort = _as_dict(settings.get("efforts")).get(seat, settings.get("effort"))
            if effort:
                node["effort"] = effort
    if night:
        _other_tools(spec, models)
    if review and second_look and not review.get("other_tool"):
        missing_prereqs.append(
            f"Both roles use {judge}. This review is a second look by the builder's provider."
        )
    checked = workflows.check(spec, task, resolved_repo, checks_pending=not checks)
    # If checks were missing, remove the temporary 'true' command so Stage blocks honestly until
    # the user gives a real test command!
    if not checks:
        checked["spec"]["nodes"] = [
            {**n, "command": ""} if n.get("kind") == "check" else n
            for n in checked["spec"]["nodes"]
        ]
    notice = split_notice if planned else owner.NO_PLANNER
    return {
        "intent": "create" if creating else "engineering",
        "mutate_draft": True,
        "mode": "custom" if creating else "engineering",
        "needs_task": not bool(task),
        "summary": "Engineering workflow with project checks and bounded execution.",
        "repo": resolved_repo,
        "spec": checked["spec"],
        "checked": checked,
        "checks": {"lines": checks, "source": checks_source},
        "prerequisites": missing_prereqs,
        **({"rechecked": notice} if notice else {}),
        "projects": [
            {"name": p["name"], "path": p["path"], "branch": p.get("branch", "")}
            for p in known_projects[:8]
        ],
        "question": ""
        if resolved_repo
        else "Which Git project should this engineering workflow run in?",
    }


# --------------------------------------------------------------------------- 5. Diagnostics


def build_disposable_smoke_test(models: list[str], kind: str = "swarm") -> dict[str, Any]:
    """A clean, bounded disposable smoke test isolated from saved templates and projects."""
    parts = workflows.roles(models)
    if kind == "swarm":
        workers = [models[i % len(models)] for i in range(2)]
        spec: dict[str, Any] = {
            "name": "Disposable swarm smoke test",
            "task": (
                "Compute 19 + 23 using two different methods. Compare the results and end "
                "with FINAL ANSWER: followed by just the integer."
            ),
            "nodes": [
                {
                    "id": "team",
                    "kind": "swarm",
                    "model": parts["lead"],
                    "workers": workers,
                    "layers": [1, 2],
                    "code": False,
                },
                # The expected answer belongs to the checker, never the workers' prompt.
                {"id": "answer", "kind": "verify", "command": "grep -Fxq 42 final.txt"},
                {"id": "deliver", "kind": "deliver"},
            ],
            "edges": [
                {"from": "team", "to": "answer"},
                {"from": "answer", "to": "deliver", "when": "approved"},
            ],
            "limits": {
                "minutes": 5,
                "calls": 4,
                "parallel": 2,
                "rounds": 1,
                "cycles": 1,
                "retries": 0,
            },
            "context": "none",
        }
    else:
        spec = {
            "name": "Disposable agent smoke test",
            "task": 'Smoke test: reply with one line "FINAL ANSWER: ready".',
            "nodes": [
                {"id": "ping", "kind": "agent", "model": parts["lead"], "access": "none"},
                {"id": "deliver", "kind": "deliver"},
            ],
            "edges": [{"from": "ping", "to": "deliver"}],
            "limits": {
                "minutes": 3,
                "calls": 1,
                "parallel": 1,
                "rounds": 1,
                "cycles": 1,
                "retries": 0,
            },
            "context": "none",
        }
    return workflows.check(spec, spec["task"], "")


def _diagnostics_response(
    root: Path,
    text: str,
    draft: dict[str, Any],
    models: list[str],
) -> dict[str, Any]:
    """Inspect local saved workflows, draft roles, tools, and recent runs with zero dispatches."""
    conflicts: list[dict[str, Any]] = []
    ambiguous: list[dict[str, Any]] = []

    flow_box = draft.get("flow") if isinstance(draft.get("flow"), dict) else None
    if flow_box and isinstance(flow_box.get("spec"), dict):
        source = str(flow_box.get("saved") or flow_box["spec"].get("name") or "current draft")
        c_found, a_found = analyze_workflow_roles(
            flow_box["spec"], text, source_name=source, builtin=False
        )
        conflicts.extend(c_found)
        ambiguous.extend(a_found)

    # Also inspect saved templates on disk (especially saved swarm workflows when testing swarm!).
    mentions_swarm = "swarm" in text.lower() or "team" in text.lower()
    for saved_entry in workflows.saved(root):
        sname = str(saved_entry["name"])
        if flow_box and flow_box.get("saved") == sname:
            continue
        sspec = saved_entry["spec"]
        has_swarm = any(
            isinstance(n, dict) and n.get("kind") == "swarm" for n in (sspec.get("nodes") or [])
        )
        if mentions_swarm and not has_swarm and conflicts:
            continue
        c_found, a_found = analyze_workflow_roles(
            sspec, text, source_name=f'saved workflow "{sname}"', builtin=False
        )
        conflicts.extend(c_found)
        ambiguous.extend(a_found)

    providers = catalog.providers()
    ready_names = [p["name"] for p in providers if p["ready"]]
    missing_names = [
        f"{p['name']} ({p['detail']})"
        for p in providers
        if not p["ready"] and p["id"] in ("claude", "codex")
    ]
    recent_runs = History(root).runs()[:5]
    recent_failures = [
        {
            "name": r["name"],
            "title": r["title"],
            "outcome": r["outcome"],
            "reason": ending.message(r.get("stop") or {}) or r.get("reason") or "",
        }
        for r in recent_runs
        if r.get("state") in ("failed", "interrupted")
        or r.get("outcome") in ("failed", "out of budget")
    ]

    smoke_kind = (
        "swarm" if mentions_swarm or any(c.get("kind") == "swarm" for c in conflicts) else "agent"
    )
    smoke = build_disposable_smoke_test(models, kind=smoke_kind)

    findings: list[str] = []
    if conflicts:
        for item in conflicts:
            findings.append(
                f'Conflicting instruction found in {item["source"]}: "{item["text"]}". '
                "Launching with that saved role would send the conflicting problem to workers."
            )
    if ready_names:
        findings.append(f"Local tools detected (no probe calls made): {', '.join(ready_names)}.")
    if missing_names:
        findings.append(f"Unavailable CLI tools: {', '.join(missing_names)}.")
    if recent_failures:
        last_f = recent_failures[0]
        findings.append(
            f"Most recent failed run `{last_f['name']}` ({last_f['title']}): {last_f['outcome']}"
            + (f" — {last_f['reason'].rstrip('.')}" if last_f["reason"] else "")
            + "."
        )
    if not conflicts and not missing_names:
        findings.append("No conflicting saved role instructions were found in local workflows.")

    return {
        "intent": "diagnostics",
        "mutate_draft": False,
        "goal": text.strip(),
        "findings": findings,
        "conflicts": conflicts,
        "ambiguous": ambiguous,
        "ready_providers": ready_names,
        "recent_failures": recent_failures,
        "smoke_test": {
            "spec": smoke["spec"],
            "checked": smoke,
            "calls": smoke["spec"]["limits"]["calls"],
            "label": (
                f"Prepare disposable {smoke_kind} smoke test "
                f"(max {smoke['spec']['limits']['calls']} calls)"
            ),
        },
    }


# --------------------------------------------------------------------------- Main entry point


def resolve(root: Path, body: dict[str, Any]) -> dict[str, Any]:
    """Resolve user input locally into a structured intent before mutating any draft.

    Zero provider calls are ever made here.
    """
    try:
        return _resolve(root, body)
    except controls.Clarify as exc:
        return {"intent": "clarify", "mutate_draft": False, "question": str(exc), "choices": []}


_PROPOSAL_QUESTION = re.compile(
    r"(?:"
    r"(?:what|how much) (?:would|will|does|could) (?:this|it|that|this (?:plan|task|proposal)) cost"
    r"|how many (?:model )?calls (?:will|can|would|does) (?:it|this|you|we) (?:make|take|use|need)"
    r"|(?:what(?:'s| is| are)|show(?: me)?) (?:the |my |our |current )*"
    r"(?:(?:call|time|dollar|spending|cost|proposed) )?(?:limits?|budget|cost|usage)"
    r")(?: for (?:this|the) (?:plan|proposal|run))?[?!.]*",
    re.I,
)


def _proposal_reply(draft: dict[str, Any], text: str) -> dict[str, Any] | None:
    """Limit questions describe only the pending checked plan. They never change it."""
    if not _PROPOSAL_QUESTION.fullmatch(" ".join(text.replace("’", "'").split())):
        return None
    plan = _as_dict(draft.get("proposal"))
    spec = _as_dict(_as_dict(draft.get("flow")).get("spec"))
    if not (draft.get("text") or spec.get("task")):
        return None
    limits = _as_dict(spec.get("limits"))
    bounds = []
    calls = limits.get("calls", plan.get("calls"))
    if calls == 0 and _plan_checks(spec):
        return {
            "intent": "conversation",
            "source": "proposal",
            "mutate_draft": False,
            "question": text,
            "answer": (
                "These checks use 0 calls and no model allowance. "
                f"The time limit is {limits.get('minutes')} min."
            ),
            "links": [],
        }
    if calls:
        bounds.append(f"up to {calls} call{'s' if str(calls) != '1' else ''}")
    if limits.get("minutes"):
        bounds.append(f"{limits['minutes']} min")
    if not bounds:
        return None
    usd = limits.get("usd")
    ceiling = (
        f"The spending limit is ${usd} at API prices. An in-progress call can exceed it."
        if usd not in (None, "")
        else "No dollar limit."
    )
    return {
        "intent": "conversation",
        "source": "proposal",
        "mutate_draft": False,
        "question": text,
        "answer": "The proposal allows "
        + " and ".join(bounds)
        + ". "
        + ceiling
        + " Actual cost is unknown. Previewing this plan uses no model calls.",
        "links": [],
    }


# "Yes, please try again" and "do all of them" say nothing without the request before them.
_POINTS_BACK = re.compile(
    r"\b(?:it|this|that|them|these|those|the rest|the (?:first|second|third|last|other)(?: \w+)?)"
    r"\W*(?:please\W*)?$|\b(?:again|another go|carry on|keep going|different way|go ahead|"
    r"do all of|still (?:doesn't|does not|isn't|is not|not|broken|fails?))\b",
    re.I,
)


def _refined_task(previous: str, text: str, append: bool) -> str:
    if append and previous and not text.startswith(previous):
        return previous + "\n\n" + text
    return text


def _run_task(root: Path, target: dict[str, Any]) -> str:
    """The request that a finished run worked on, for a follow-up that names none."""
    start = next(events.read_events(root / target["name"] / EVENTS_FILE), {})
    return owner.withdraw(str(start.get("task") or start.get("question") or "").strip())


def _kept_for_owner(root: Path, target: dict[str, Any]) -> list[dict[str, Any]]:
    """The owner's functions that stopped this run before building, if that is why it ended."""
    kept: list[dict[str, Any]] = []
    if target["mode"] == "flow" and target["state"] == "failed":
        for event in events.read_events(root / target["name"] / EVENTS_FILE):
            if event.get("agent") == events.RUN and event.get("what") == "team_blocked":
                kept = _as_list(event.get("owner"))
    return kept


def _failure_plan(
    root: Path, target: dict[str, Any], action: str, models: list[str]
) -> dict[str, Any]:
    """Offer new work from an unchanged failed run. Never continue or edit its checkpoint."""
    unavailable = "That failure cannot be reopened safely. Start a new task in the project."
    if target["mode"] != "flow" or target["state"] != "failed" or not target.get("finished"):
        raise controls.Clarify(unavailable)
    log = iter(events.read_events(root / target["name"] / EVENTS_FILE))
    start = next(log, {})
    spec = _as_dict(start.get("spec"))
    path = (target.get("project") or {}).get("path")
    base = start.get("base")
    if (
        start.get("kind") != "run_started"
        or start.get("agent") != events.RUN
        or start.get("mode") != "flow"
        or not path
        or path != start.get("repo")
        or path != spec.get("repo")
        or not base
        or not start.get("task")
        or start["task"] != spec.get("task")
        or not spec.get("sandbox_checks", True)
        or not spec.get("limits")
        or not _plan_checks(spec)
    ):
        raise controls.Clarify(unavailable)
    if repo_head_of(path) != base or destination(Path(path)) != start.get("destination"):
        raise controls.Clarify(
            "The project, branch or commit changed. Start a new task to use the current checkout."
        )
    checks = {}
    for event in log:
        if event.get("agent") != events.RUN:
            continue
        if event["kind"] == "run_resumed":
            if action == "local" and event.get("limits") != spec["limits"]:
                raise controls.Clarify(unavailable)
        elif event["kind"] == "note" and event.get("state") == "applied":
            raise controls.Clarify(unavailable)
        elif event["kind"] == "check":
            checks[event.get("step") or event.get("name")] = event
    lines = _plan_checks(spec)
    if action == "owner" and (kept := _kept_for_owner(root, target)):
        task = owner.allow(start["task"], kept)
        checked = workflows.check(spec, task=task)
        plan = {
            "intent": "engineering",
            "mutate_draft": True,
            "repo": path,
            "checks": {"lines": lines, "source": "from the stopped run"},
            "spec": checked["spec"],
            "checked": checked,
        }
        note = (
            f"You are allowing the agents to write {owner.granted(task)}. "
            "Your notes keep this for you. This covers one run."
        )
    elif action == "local" and target.get("baseline_failure"):
        task = owner.withdraw(start["task"])
        if project_intent.repository_action(task):
            task = project_intent.local_part(task)
        if not task or project_intent.action(task, path) != "change":
            raise controls.Clarify(
                "Describe the local change separately from any repository actions."
            )
        checked = workflows.check(spec, task=task)
        plan = {
            "intent": "engineering",
            "mutate_draft": True,
            "repo": path,
            "checks": {"lines": lines, "source": "from the failed run"},
            "spec": checked["spec"],
            "checked": checked,
        }
        note = (
            "The original checks already failed. Edit the goal if it should include those defects. "
            "Only local work is included. The same limits apply to this new run."
        )
    elif action == "fix" and len(lines) == len(spec["nodes"]):
        if (
            set(checks) != {node["id"] for node in spec["nodes"]}
            or not any(c.get("status") == "FAIL" for c in checks.values())
            or any(
                c.get("revision") != base
                or not c.get("sandboxed")
                or c.get("status") not in ("PASS", "FAIL")
                or c.get("environment")
                or c.get("repair_blocked")
                for c in checks.values()
            )
        ):
            raise controls.Clarify(
                "Resolve the environment or rerun all checks before proposing a fix."
            )
        plan = _engineering_proposal(
            root,
            "Fix the underlying defects exposed by the failing project checks. "
            "Keep the required tests intact and respect work reserved for the owner.",
            path,
            models,
            settings={"checks": lines},
        )
        plan["checks"]["source"] = "from the failed checks"
        note = "The tests ran without agents. This new task can edit code and use model calls."
    else:
        raise controls.Clarify(unavailable)
    return {**plan, "rechecked": note + " Review the plan before approval."}


def _resolve(root: Path, body: dict[str, Any]) -> dict[str, Any]:
    text = str(body.get("text") or "").strip()
    if not text:
        raise ArenaError("say what you want to do")
    raw_room = body.get("room")
    room: dict[str, Any] = raw_room if isinstance(raw_room, dict) else {"kind": "draft"}
    draft = _as_dict(body.get("draft"))
    selected_run = str(body.get("selected_run") or room.get("name") or "").strip()
    raw_models = body.get("models")
    models = _available_models(root, raw_models if isinstance(raw_models, list) else None)
    runs = History(root).runs()
    chat = body.get("conversational") is True
    # His answer to "change or just answer?" about this same message.
    chosen = body.get("reading") if body.get("reading") in ("change", "answer") else ""

    def reading(repo: str) -> str:
        return chosen or project_intent.action(text, repo)

    if body.get("from_failure") == "again":
        # The same request from the current commit, as if typed again. Any permission that was
        # given for one run is left out.
        ended = next((r for r in runs if r["name"] == selected_run), None)
        if not chat or ended is None or ended["state"] == "running":
            raise controls.Clarify("Select the original failed conversation.")
        task = _run_task(root, ended)
        if not task:
            raise controls.Clarify("That run kept no request. Start a new task in the project.")
        return _resolve(root, {**body, "from_failure": "", "text": task, "reading": "change"})

    target_text = (
        project_intent.REQUEST_PREFIX.sub("", text.lower().replace("’", "'")) if chat else text
    )
    vague = _VAGUE_TARGET.fullmatch(target_text)
    # "What failed? Fix it" asks for more than the history can answer.
    about_run = bool(_CONVERSATION_RE.search(text))
    evidence = about_run and not (chat and project_intent.action(text, "") != "answer")
    diagnostic = is_diagnostic_request(text) and not (chat and project_intent.work_request(text))
    create_workflow = bool(_CREATE_RE.search(text)) and not (
        chat and re.search(r"\b(?:github actions|flow chart)\b", text, re.I)
    )
    if chat and selected_run and not any(r["name"] == selected_run for r in runs):
        raise controls.Clarify("That run is no longer available. Which conversation should I use?")
    reconfigure = chat and team_followup.requested(text)
    if not selected_run:
        active = _as_dict(_as_dict(draft.get("flow")).get("spec"))
        nodes = active.get("nodes", [])
        if reconfigure and any(n.get("require_files") or n.get("recovery") for n in nodes):
            spec = copy.deepcopy(active)
            notice = team_followup.adjust(spec, text, models)
            return _reconfigure_team(
                spec,
                text,
                models,
                "Check the updated roles before approval." + notice,
                from_run=False,
            )
        if (
            (active.get("task") or draft.get("text"))
            and not draft.get("replace")
            and any(n.get("kind") == "build" for n in nodes)
            and (team_followup.size_edit(text) or controls.split_assignment(text)[0])
        ):
            # An unsupported or mixed edit must never just append a size to the task.
            raise controls.Clarify(
                "The team size is unchanged. Request just the new count on a guided plan "
                "or start a new task with those roles."
            )
    if body.get("from_failure") or (selected_run and reconfigure):
        if (
            not chat
            or room.get("kind") != "run"
            or not selected_run
            or room.get("name") != selected_run
        ):
            raise controls.Clarify("Select the original failed conversation.")
        previous = next(r for r in runs if r["name"] == selected_run)
        if reconfigure or body.get("from_failure") == "team":
            spec, notice, checkout = team_followup.prepare(root, previous, text, models)
            proposal = _reconfigure_team(spec, text, models, notice, from_run=True)
            checked = proposal["checked"]
            if checked.get("repo_head") != previous.get("base") or checked.get(
                "checkout_id"
            ) != _revision(checkout):
                raise controls.Clarify(
                    "The original checkout moved. Start a new task in the current checkout."
                )
            return proposal
        return _failure_plan(root, previous, str(body["from_failure"]), models)
    if body.get("live_steering") and chat:
        if why := team_followup.undeliverable(text):
            raise controls.Clarify(why)
        if why := team_followup.about_run(text, models):
            return {
                "intent": "clarify",
                "mutate_draft": False,
                "question": why,
                "choices": [{"act": "send-note", "label": "Send it to the agents as a note"}],
            }
        return {"intent": "steer", "mutate_draft": False}
    if chat and project_intent.repository_action(text):
        project = str(draft.get("repo") or "")
        if selected_run:
            previous = next(r for r in runs if r["name"] == selected_run)
            project = str((previous.get("project") or {}).get("path") or "")
        fresh = not (selected_run or draft.get("text") or draft.get("flow"))
        return _repository_limit(text, project, fresh=fresh)

    if chat and project_intent.checks_only(text):
        if selected_run:
            previous = next(r for r in runs if r["name"] == selected_run)
            if previous["state"] == "running":
                raise controls.Clarify("Wait for this run to finish or start a separate task.")
            return _checks_proposal(root, text, (previous.get("project") or {}).get("path", ""), {})
        if (
            (draft.get("text") or draft.get("flow"))
            and not draft.get("replace")
            and _as_dict(draft.get("flow")).get("mode") != "checks"
        ):
            raise controls.Clarify(
                "This plan is still open. Start a new conversation to run just the checks."
            )
        return _checks_proposal(root, text, str(draft.get("repo") or ""), draft)

    team = project_intent.team_size(text) if chat and not create_workflow else None
    in_project = bool(draft.get("repo")) and not selected_run  # there the choice below is offered
    swarm_request = _SWARM_QUESTION.match(target_text) if chat and not selected_run else None
    if team is not None and not in_project and not swarm_request and not reading(""):
        raise controls.Clarify("What should the team change or get working in this project?")

    # 1. Viewing a finished run: default to local evidence conversation so an explanation request
    # never creates a new build draft or silently calls a model.
    if room.get("kind") == "run" and selected_run:
        target = _pick_evidence_run(runs, selected_run, text)
        if chat and target:
            # A different draft may be parked behind this run. None of its settings apply.
            path = (target.get("project") or {}).get("path", "")
            draft = {"repo": path, "repo_explicit": bool(path)}
            follow_through = _FOLLOW_THROUGH.fullmatch(text)
            if (
                target["state"] == "done"
                and target["mode"] == "ask"
                and (follow_through or project_intent.work_request(text))
            ):
                start = next(events.read_events(root / selected_run / EVENTS_FILE), {})
                if follow_through and project_intent.repository_action(
                    str(start.get("question") or "")
                ):
                    return _repository_limit(str(start["question"]), path)
                original = recoverable_request(start)
                if original and (original == text or follow_through):
                    folder = Path(path)
                    if (
                        path != start["cwd"]
                        or not folder.is_dir()
                        or (
                            start.get("folder_identity")
                            and start["folder_identity"] != folder_identity(folder)
                        )
                    ):
                        raise controls.Clarify(
                            "The original project folder changed. Choose a project for a new task."
                        )
                    return _engineering_proposal(root, original, path, models)
            if target["state"] != "running" and not (evidence or create_workflow or diagnostic):
                action = chosen or ("" if vague else project_intent.action(text, path))
                kept = [] if action == "answer" else _kept_for_owner(root, target)
                if kept and owner.mentioned(text, kept):
                    return _ask_owner(kept)
                short = len(text.split()) < 4
                if action == "change":
                    # "Fix it" and "try again" mean nothing without the request before them.
                    leans = (
                        about_run
                        or (chosen and _POINTS_BACK.search(text))
                        or (short and (chosen or re.search(r"\b(?:it|this|that|them)\W*$", text)))
                    )
                    task = _run_task(root, target) if vague or leans else ""
                    return _engineering_proposal(
                        root, _refined_task(task, text, True), path, models
                    )
                # "Option 3" after an answer continues that conversation. "Go ahead" does not.
                goes_on = target["mode"] == "ask" and not vague and project_intent.continues(text)
                if not action and path and not goes_on:
                    return _ask_reading(path)
        if (
            target
            and target.get("state") != "running"
            and not (create_workflow or diagnostic)
            and (
                evidence
                or target.get("mode") != "ask"
                or "?" in text
                or not project_intent.ENGINEERING.search(text)
            )
        ):
            result = _answer_from_run(root, target, text)
            if (
                chat
                and target["name"] == selected_run
                and target["mode"] == "ask"
                and target["state"] == "done"
                and target.get("ok")
                and target.get("finished")
                and not evidence
            ):
                options = controls.answer_controls(text, target["models"])
                result["offer_continuation"] = True
                if options.restricted:
                    result["models"] = options.restricted
            return result

    # 2. Explicit evidence / failure / history question from any room (leaves draft untouched!).
    repo = str(draft.get("repo") or "").strip()
    if chat and not selected_run:
        # A combined objective can start with a question and end with an edit.
        # Selecting its project should refresh checks, not reinterpret the first turn.
        if draft.get("rediscover") == "engineering":
            if project_intent.no_writes(text):
                raise controls.Clarify("The request excludes edits. Ask a read-only question?")
            return _engineering_proposal(root, text, repo, models, settings=draft)
        local = _proposal_reply(draft, text)
        if local:
            return local
        current = _as_dict(draft.get("flow"))
        if current.get("mode") == "checks" and not current.get("saved"):
            action = project_intent.action(text, repo)
            existing = _as_dict(current.get("spec"))
            if re.fullmatch(
                r"(?:(?:please )?(?:set|change|adjust|reduce|increase|limit) (?:the )?"
                r"(?:time(?: limit)? |timeout |it )?(?:to )?)?\d+ (?:min(?:ute)?s?|hours?)[.!]?",
                text,
                re.I,
            ):
                limit = controls.parse(text, []).limits["minutes"]
                limits = {**_as_dict(existing.get("limits")), "minutes": limit}
                checked = workflows.check({**existing, "limits": limits})
                return {
                    "intent": "modify",
                    "mutate_draft": True,
                    "before_spec": existing,
                    "spec": checked["spec"],
                    "checked": checked,
                    "diff": compute_graph_diff(existing, checked["spec"]),
                }
            if action == "change" and not project_intent.MODIFY_VERB.match(text):
                plan = _engineering_proposal(
                    root,
                    text,
                    repo,
                    models,
                    settings={"checks": _plan_checks(existing)},
                )
                plan["rechecked"] = (
                    "This replaces the test-only plan with an engineering task. "
                    "Review the new call limit before approval."
                )
                return plan
            raise controls.Clarify(
                "These checks use no agents and make no edits. Adjust the time or commands, "
                "approve the checks, or describe a change for a new engineering plan."
            )
    if chat and repo and not selected_run:
        # A question about the current project's tests need not refer to a previous run.
        if re.search(
            r"\b(?:this (?:project|repo(?:sitory)?)|test command)\b", text, re.I
        ) and not re.search(
            r"\b(?:last|latest|previous|fail\w*|pass\w*|reject\w*|delivered)\b", text, re.I
        ):
            evidence = False
        if evidence:
            top = projects.repository_root(Path(repo).expanduser())
            runs = [r for r in runs if (r["project"] or {}).get("path") == str(top or repo)]
    if evidence:
        target = _pick_evidence_run(runs, selected_run, text)
        if target is None:
            return {
                "intent": "conversation",
                "mutate_draft": False,
                "run": "",
                "question": text,
                "answer": (
                    "No recorded runs for this project yet."
                    if chat and repo
                    else "No recorded runs exist yet. There is no result to inspect."
                ),
                "links": [],
            }
        return _answer_from_run(root, target, text)

    # 3. Interface / workflow diagnostics (leaves draft untouched, offers disposable smoke test).
    if diagnostic:
        return _diagnostics_response(root, text, draft, models)

    # 4. Natural-language workflow creation.
    if create_workflow or re.search(
        r"^ask\s+(?:\d+|two|three|four|five)\s+models?\b.*\bindependently\b", text, re.I
    ):
        prior_task = str(draft.get("text") or "").strip()
        repo = str(draft.get("repo") or "").strip()
        return _create_workflow(root, text, repo, models, prior_task=prior_task)

    # 5. Natural-language modification of an existing workflow/proposal.
    draft_flow = _as_dict(draft.get("flow"))
    draft_spec = _as_dict(draft_flow.get("spec"))
    existing_task = str(draft.get("text") or draft_spec.get("task") or "").strip()
    if draft_flow.get("mode") == "swarm" and not draft_flow.get("saved") and not existing_task:
        # Advanced can open the template before a task exists. Replay preparation only
        # when the user has not changed the graph, roles or limits in the meantime.
        from . import recipe

        template = {
            "name": "swarm",
            "models": draft_flow.get("models", models),
            "available_models": models,
            "repo": draft_spec.get("repo", ""),
        }
        blank = recipe.prepare_workflow(root, template)["spec"]
        if draft_spec == blank:
            checked = recipe.prepare_workflow(root, {**template, "text": text})
            return _workflow_edit(draft_spec, checked)
        if (
            controls.parse(text, models).explicit
            or controls.SWARM_SIZE.search(text)
            or controls.independent_research(text)
            or controls.swarm_code(text) is not None
        ):
            raise controls.Clarify(
                "This Swarm has been edited. Set the team and limits in the editor "
                "or reopen Swarm to apply the request to a fresh plan."
            )
    action = reading(repo) if chat else ""
    refine = chat and not draft.get("replace")
    if (
        refine
        and existing_task
        and draft_spec
        and workflows.needs_repo(draft_spec)
        and re.match(
            r"^(?:please )?(?:don't|do not|never) "
            r"(?:modify|change|touch|edit|rename|remove|update)\b",
            text.lower().replace("’", "'"),
        )
        and not project_intent.no_writes(text)
        and not project_intent.goal(text)
    ):
        # "Don't change the API" adds a constraint, unlike "Don't change anything".
        action = "constraint"
    if (
        action == "answer"
        and draft_flow.get("mode") == "engineering"
        and not draft_flow.get("saved")
        and project_intent.no_writes(text)
    ):
        return _chat_answer(text, draft, models)
    explicit_graph_edit = bool(
        re.search(
            r"\b("
            r"(?:keep|preserve|retain|maintain)\s+the\s+(?:current\s+|existing\s+)?(?:objective|goal|task)"
            r"|(?:remove|drop|delete|disable)\s+(?:the\s+)?(?:failure\s+)?(?:retr(?:y|ies)(?:\s+loop)?|return(?:\s+path|\s+edge)?|repair(?:\s+loop|\s+edge)?|loop(?:s)?)"
            r"|(?:in|on)\s+this\s+(?:workflow|graph)"
            r")\b",
            text,
            re.IGNORECASE,
        )
    )
    pending = _as_dict(_as_dict(draft.get("proposal")).get("request"))
    if refine and pending.get("mode") == "ask" and existing_task:
        names = controls.answer_model_edit(text, models)
        if names:
            answer = _chat_answer(existing_task, draft, names)
            answer["models"] = names
            return answer
    control_edit = re.match(
        r"^(?:please\s+)?(?:use|have|require|cap|limit|set|allow|budget|do not|don't|keep|"
        r"skip|omit|never|at most|up to|no|without|zero)\b",
        text,
        re.I,
    )
    graph_only = not chat or (refine and not project_intent.goal(text))
    if graph_only and (
        (
            (control_edit or (refine and controls.limit_edit(text)))
            and existing_task
            and (draft_spec or draft.get("proposal"))
            and not (project_intent.ENGINEERING.search(text) and _CODE_TARGET_RE.search(text))
            and controls.parse(text, models).explicit
        )
        or (
            project_intent.MODIFY_VERB.search(text)
            and (
                explicit_graph_edit
                or (existing_task and not project_intent.ENGINEERING.search(text))
            )
        )
    ):
        if (
            chat
            and pending.get("mode") == "ask"
            and (pending.get("continue") or len(str(pending.get("agents") or "").split()) > 1)
        ):
            raise controls.Clarify(
                "A workflow cannot preserve these conversation sessions. Keep the current answer?"
            )
        if (
            chat
            and pending.get("mode") == "ask"
            and pending.get("cwd")
            and projects.repository_root(Path(pending["cwd"]).expanduser()) is None
        ):
            raise controls.Clarify(
                "This folder supports read-only questions. Choose a Git project for a workflow."
            )
        lifted = draft_to_flow_spec(draft, models)
        if lifted is None or not lifted.get("nodes"):
            return {
                "intent": "clarify",
                "mutate_draft": False,
                "question": (
                    "There is no active workflow on stage to modify yet. "
                    "Open a saved workflow or start from a template?"
                ),
                "choices": [
                    {"act": "mode-engineering", "label": "Start from Engineering"},
                    {"act": "mode-swarm", "label": "Start from Swarm"},
                    {"act": "load-flow", "label": "Open saved workflow"},
                ],
            }
        return _modify_workflow(lifted, text, models)

    # 6. Ambiguous bare pronoun / underspecified target with no context ("Fix it", "Run it").
    about_project = bool(chat and repo and not existing_task and not draft_flow) and bool(
        re.match(r"(?:fix|repair|do|try)\b", target_text)
    )
    if vague and about_project and not chosen:
        return _ask_reading(repo)
    if vague and not about_project:
        choices = []
        if runs:
            choices.append(
                {
                    "act": "inspect-last",
                    "run": runs[0]["name"],
                    "label": f"Inspect latest run ({runs[0]['title'] or runs[0]['name']})",
                }
            )
        for p in [p for p in projects.listing(root, runs) if p.get("git")][:3]:
            choices.append(
                {"act": "choose-repo", "path": p["path"], "label": f"Work in {p['name']}"}
            )
        return {
            "intent": "clarify",
            "mutate_draft": False,
            "question": (
                "What should this act on — inspect the latest run, "
                "or propose a change in a Git project?"
            ),
            "choices": choices,
        }

    # 7. Engineering task (with or without a remembered project!).
    raw_flow = draft.get("flow")
    flow_box: dict[str, Any] | None = raw_flow if isinstance(raw_flow, dict) else None
    if chat and flow_box is None:
        if action == "change":
            if refine and pending.get("mode") == "ask" and existing_task:
                if pending.get("continue") or project_intent.no_writes(existing_task):
                    raise controls.Clarify(
                        "This question is read-only. Start a separate conversation for changes?"
                    )
                prior = controls.answer_controls(existing_task, models)
                allowed = prior.restricted or models
                selected = _as_list(draft.get("answer_models"))
                models = [m for m in allowed if not selected or m in selected]
                text = _refined_task(existing_task, text, True)
            return _engineering_proposal(root, text, repo, models, settings=draft)
        if not action and repo:
            return _ask_reading(repo)
        # A fresh research question can explicitly ask for a team. Preserve project
        # questions, active drafts, continuations and engineering delegation above.
        # On opening a new room Stage preloads a solo proposal with no question.
        # Its default model and revision do not represent a conversation to preserve.
        empty_preview = pending.get("mode") == "ask" and not any(
            pending.get(key) for key in ("text", "continue", "continuation_digest", "cwd")
        )
        fresh = not (
            repo
            or selected_run
            or existing_task
            or (pending and not empty_preview)
            or draft.get("answer_models")
        )
        if fresh and swarm_request:
            task = text[-len(swarm_request["task"]) :]
            return _create_workflow(root, text, "", models, swarm_task=task)
        question = _refined_task(existing_task, text, refine and pending.get("mode") == "ask")
        return _chat_answer(question, draft, models)
    if not flow_box and (
        project_intent.ENGINEERING.search(text)
        or (
            repo
            and not project_intent.PURE_QUESTION.search(text)
            and controls.parse(text, models).explicit
        )
    ):
        return _engineering_proposal(root, text, repo, models, settings=draft)

    # 8. Active saved/custom flow already open on stage: check for conflicting or ambiguous roles
    # BEFORE mutating the draft's objective if there is a conflict!
    if flow_box is not None and isinstance(flow_box.get("spec"), dict):
        active_spec: dict[str, Any] = flow_box["spec"]
        if (
            team is not None
            and action == "change"
            and not any(
                node.get("split") and node.get("takes") == team
                for node in active_spec.get("nodes", [])
            )
        ):
            raise controls.Clarify(
                "This open plan assigns different roles. Start a new conversation for the team?"
            )
        source = str(flow_box.get("saved") or active_spec.get("name") or "workflow")
        builtin = bool(
            flow_box.get("mode") in ("engineering", "parallel", "swarm", "continuous")
            and not flow_box.get("saved")
        )
        objective = _refined_task(
            existing_task, text, refine and action != "answer" and not flow_box.get("saved")
        )
        conflicts, ambiguous = analyze_workflow_roles(
            active_spec, objective, source_name=source, builtin=builtin
        )
        if conflicts:
            return {
                "intent": "conflict",
                "mutate_draft": True,
                "text": objective,
                "conflicts": conflicts,
                "ambiguous": ambiguous,
            }
        if (
            action == "change"
            and existing_task
            and not workflows.needs_repo(active_spec)
            and repo
            and not any(n.get("access") == "write" for n in active_spec.get("nodes", []))
        ):
            raise controls.Clarify(
                "This workflow is read-only. Start a new conversation to change the code?"
            )
        if action == "answer" and (
            workflows.needs_repo(active_spec)
            or any(n.get("access") == "write" for n in active_spec.get("nodes", []))
        ):
            if flow_box.get("mode") == "engineering" and not flow_box.get("saved"):
                if not (chosen or project_intent.clear_question(text)):
                    return _ask_reading(repo, plan=True)
                return _chat_answer(text, draft, models)
            raise controls.Clarify(
                "This workflow changes code. Start a new conversation to ask read-only?"
            )
        if (chat or workflows.needs_repo(active_spec)) and not ambiguous:
            options = controls.parse(text, models)
            night = bool(active_spec.get("overnight"))
            hours = project_intent.overnight(text) != night and (
                project_intent.overnight(text) or project_intent.not_overnight(text)
            )
            hours = hours or (night and project_intent.new_end(text) is not None)
            if options.explicit or (
                hours and any(n.get("kind") == "build" for n in active_spec.get("nodes", []))
            ):
                edited = _modify_workflow({**active_spec, "task": objective}, text, models, options)
                edited["before_spec"] = active_spec
                edited["diff"] = compute_graph_diff(active_spec, edited["spec"])
                return edited
        return {
            "intent": "task",
            "mutate_draft": True,
            "text": objective,
            "repo": repo,
            "ambiguous": ambiguous,
        }

    # 9. Remembered project guard: if a project was remembered from an earlier session, do NOT
    # silently turn a non-repository research / math / general question into a Git code build!
    if (
        repo
        and not draft.get("repo_explicit")
        and project_intent.PURE_QUESTION.search(text)
        and not _CODE_TARGET_RE.search(text)
    ):
        return {
            "intent": "task",
            "mutate_draft": True,
            "text": text,
            "repo": "",
            "detached_repo": repo,
        }

    return {
        "intent": "task",
        "mutate_draft": True,
        "text": text,
        "repo": repo,
    }


def failing_tests_note(task: str, repairs: int, night: bool = False) -> str:
    """Say before approval whether tests that already fail belong to this request."""
    again = " Another repair starts only if the last one made more of them pass and broke nothing."
    repairs = 1 if night else repairs  # the plan itself says how an overnight run goes on
    return {
        "all": f"Tests that already fail are part of this job.{again if repairs > 1 else ''}",
        "related": "If tests already fail, the agents repair those that this request covers. "
        "Other old failures stop the run.",
        "none": "Tests that already fail are not part of this job. If a required check still "
        "fails, the run stops and says so.",
    }[project_intent.failure_scope(task)]


def enrich_checked_workflow(
    checked: dict[str, Any],
    *,
    task: str = "",
    source_name: str = "",
    builtin: bool = False,
) -> dict[str, Any]:
    """Attach role conflict / ambiguity analysis and proposal revision to a checked workflow."""
    spec = _as_dict(checked.get("spec"))
    effective_task = task or str(spec.get("task") or "")
    conflicts, ambiguous = analyze_workflow_roles(
        spec, effective_task, source_name=source_name, builtin=builtin
    )
    out = dict(checked)
    # Apply the same up-front reservation as Engine._do_swarm to edited templates too.
    start = _as_dict(checked.get("shape")).get("start")
    first = next((n for n in spec.get("nodes", []) if n["id"] == start), None)
    if first and first["kind"] == "swarm" and not out.get("budget_issue"):
        needed = workflows.swarm_calls(first)
        # Reserve mandatory model calls on the success path, including the verifier.
        # A local command check (as in the disposable smoke test) costs no calls.
        by_id = {node["id"]: node for node in spec["nodes"]}
        step = start
        seen = {start}
        while True:
            onward = [
                edge["to"]
                for edge in spec["edges"]
                if edge["from"] == step and edge.get("when") not in ("fail", "refused")
            ]
            if len(onward) != 1 or onward[0] in seen:
                break
            step = onward[0]
            seen.add(step)
            node = by_id[step]
            if node["kind"] not in ("verify", "deliver", "summary"):
                break
            needed += int(bool(node.get("model")))
        if needed > spec["limits"]["calls"]:
            out["budget_issue"] = (
                f"The swarm and its checks need room for {needed} calls. "
                "Reduce the swarm size or raise the call limit before starting."
            )
    if conflicts:
        out["conflicts"] = conflicts
    if ambiguous:
        out["ambiguous_roles"] = ambiguous
    repo = str(spec.get("repo") or "")
    req = {"mode": "flow", "spec": spec, "text": effective_task, "repo": repo}
    head = repo_head_of(repo) if repo else ""
    if repo and not head and Path(repo).expanduser().is_dir():
        raise ArenaError("Choose a Git project with a commit for this workflow.")
    out.update(proposal_stamp(req, head))
    kinds = {node.get("id"): node.get("kind") for node in spec.get("nodes") or []}
    if effective_task.strip() and {"build", "check"} <= set(kinds.values()):
        most = int(_as_dict(spec.get("limits")).get("cycles") or 1)
        back = [
            int(edge.get("max") or most)
            for edge in spec.get("edges") or []
            if edge.get("when") == "fail" and kinds.get(edge.get("from")) == "check"
        ]
        out["failing_tests"] = failing_tests_note(
            effective_task, min(most, max(back, default=0)), spec.get("overnight") is True
        )
    return out
