"""Explicit engineering choices shared by new proposals and edits. No model calls."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from .build import WRITERS
from .errors import ArenaError
from .workflow import LIMIT_RANGES, MAX_WORKERS, _limits


class Clarify(ArenaError):
    """No unambiguous workflow can honour the requested controls."""


NUMBERS = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "no": 0,
    "none": 0,
    "once": 1,
    "twice": 2,
    "single": 1,
}
SWARM_NUMBER = r"(?:\d+|" + "|".join(NUMBERS) + ")"
_NUMBER = r"(?:-?\d+(?:\.\d+)?|" + "|".join(NUMBERS) + ")"
_PROVIDER = r"(?:claude|codex|gemini|anthropic|openai)(?::[\w.+-]*[\w-])?"
_PROVIDERS = rf"{_PROVIDER}\b(?:\s*(?:,\s*(?:or|and)?|\bor\b|\band\b)\s*{_PROVIDER}\b)*"
_EXCLUDED = re.compile(
    rf"\b(?:(?:do not|don't|never|must not)\s+(?:use|ask|call|choose)|"
    rf"(?:without|avoid)(?:\s+(?:using|asking|calling|choosing))?|no|exclude)\s+"
    rf"({_PROVIDERS})"
)
_NO_CALLS = re.compile(
    r"\b(?:do not|don't|never|must not)\s+spend (?:any )?(?:money|credits?)\b|"
    r"\b(?:(?:do not|don't|never|must not)\s+(?:call|ask|use|make|run|send|initiate|start)|"
    r"(?:without|avoid)(?: (?:using|making|running|calling))?|no|zero|0)\s+"
    r"(?:(?:any|a|an|live|real|paid|external|api|model|agent|provider)\s+)*"
    r"(?:models?|providers?|agents?|calls?|inference)\b(?!\s+retr(?:y|ies)\b)"
)
_ROLES = {
    "build": r"(?:implementation|implement(?:er|ing|s)?|build(?:er|ing|s)?|coding|writer|fix)",
    "review": r"(?:review(?:er|ing|ed|s)?|verification|verify|verifier|judge)",
    "plan": r"(?:plan(?:ner|ning|s)?)",
}
_UNITS = {
    "calls": r"(?:(?:total|live|paid|external|agent|model|provider|api)\s+)*(?:calls?|cli starts?)",
    "minutes": r"(?:minutes?|mins?)",
    "hours": r"(?:hours?|hrs?)",
    "retries": r"(?:(?:agent|provider|model)\s+)?retr(?:y|ies)",
    "repairs": r"(?:automatic\s+)?(?:repairs?|recovery)(?:\s+(?:attempts?|rounds?))?",
    "cycles": r"cycles?",
    "rounds": r"rounds?",
    "parallel": r"(?:agents?\s+)?at (?:a time|once)",
}
_NEGATED_EDIT = re.compile(
    r"\b(?:do\s+not|don't|never|must\s+not|cannot)\s+"
    r"(?:remove|drop|delete|disable|eliminate|clear|skip|omit|add|insert|change|replace)\b"
)


def edit_text(text: str) -> str:
    return _NEGATED_EDIT.sub("", text.lower().replace("’", "'"))


def independent_review(low: str) -> bool:
    """Whether the words ask for a reviewer from a provider that built none of the work."""
    return bool(
        re.search(
            r"\b(?:independent(?:ly)?\s+(?:code\s+)?review|review\w*\s+independently|"
            r"(?:another|different|separate)\s+provider\s+(?:to|for)\s+review)",
            low,
        )
    )


def _one(values: set[Any], name: str) -> Any:
    if len(values) > 1:
        raise Clarify(f"Which {name} should I use? The request gives conflicting choices.")
    return next(iter(values), None)


@dataclass
class Controls:
    roles: dict[str, str] = field(default_factory=dict)
    limits: dict[str, Any] = field(default_factory=dict)
    repairs: int | None = None
    review: bool | None = None
    plan: bool | None = None
    independent: bool = False
    restricted: list[str] | None = None

    @property
    def explicit(self) -> bool:
        return self != Controls()

    def include_settings(self, settings: dict[str, Any], models: list[str]) -> None:
        """An explicit seat or limit in a form must also survive a text-based proposal."""
        for role, key in (("build", "agent"), ("plan", "plan"), ("review", "review")):
            if key not in settings or settings[key] is None:
                continue
            raw = settings[key]
            values = raw if isinstance(raw, list) else str(raw).replace(",", " ").split()
            if not values and role == "build":
                continue
            if len(values) > 1:
                raise Clarify(f"Which single {role} model should I use for this workflow?")
            name = values[0] if values else ""
            if role != "build" and getattr(self, role) not in (None, bool(name)):
                raise Clarify(f"The selected role and request differ. Should I include {role}?")
            if name and (name not in models or self.roles.get(role, name) != name):
                raise Clarify(
                    f"The {role} selection is unavailable or conflicts. Which model should I use?"
                )
            if name:
                self.roles[role] = name
            if role != "build":
                setattr(self, role, bool(name))
        limits = settings.get("limits", {})
        if not isinstance(limits, dict):
            raise Clarify("Which workflow limits should I use?")
        _, checked = _limits(limits)
        for key in limits:
            value = checked.get(key)
            if value is None:
                continue
            if key in self.limits and str(value) != str(self.limits[key]):
                raise Clarify(f"Which limit on {key} should I use?")
            self.limits[key] = value

    def swarm_team(
        self, text: str, models: list[str], parts: dict[str, Any], *, default_count: int
    ) -> None:
        """Apply the requested lead, verifier and team size before pricing the swarm."""
        lead = self.roles.get("plan")
        verifier = self.roles.get("review")

        def other(model: str, default: str) -> str:
            provider = model.partition(":")[0]
            return next((m for m in models if m.partition(":")[0] != provider), default)

        if lead:
            parts["lead"] = lead
            parts["verifier"] = verifier or other(lead, parts["verifier"])
        elif verifier:
            parts["verifier"] = verifier
            parts["lead"] = other(verifier, parts["lead"])
        if (
            self.independent
            and parts["lead"].partition(":")[0] == parts["verifier"].partition(":")[0]
        ):
            raise Clarify("Which different provider should independently verify the lead's answer?")

        # Anchor the count to the assignment so "compare two models" remains a topic.
        size = re.search(
            r"(?:^|[.!?;,]\s+|\b(?:of|with|use|ask|have|assign|using|run|launch|start|spin up|"
            r"get|assemble|deploy|spawn|where|a|the)\s+)"
            rf"({SWARM_NUMBER})[-\s]+(?:independent[-\s]+)?"
            r"(?:researchers?|investigators?|analysts?|workers?|agents?|models?)\b",
            text.lower(),
        )
        count = default_count
        if size:
            raw = size[1]
            count = int(raw) if raw.isdigit() and len(raw) <= 3 else NUMBERS.get(raw, 0)
        if not 2 <= count <= MAX_WORKERS:
            raise Clarify(f"How many swarm workers should I use, from 2 to {MAX_WORKERS}?")
        parts["workers"] = [models[i % len(models)] for i in range(count)]

    def builder(self, models: list[str], default: str) -> str:
        """When only the reviewer is named, leave that provider free to review."""
        if "build" in self.roles or "review" not in self.roles:
            return self.roles.get("build", default)
        judge = self.roles["review"].partition(":")[0]
        return next(
            (m for m in models if m.partition(":")[0] in WRITERS and m.partition(":")[0] != judge),
            default,
        )

    def split_builders(
        self, names: tuple[str, ...], writers: list[str], reviewer: str, *, default: str = ""
    ) -> list[str]:
        """Reserve a reviewer outside the merged work, respecting named builders."""
        if names:
            chosen = []
            for name in names:
                model = next((m for m in writers if name in (m.lower(), m.partition(":")[0])), None)
                if not model or self.roles.get("build", model) != model:
                    raise Clarify(f"Cannot assign {name}. Which builders should share the work?")
                chosen.append(model)
            return chosen
        if "build" in self.roles:
            return [self.roles["build"]]
        if default:
            return [default]
        judge = reviewer.partition(":")[0]
        return [m for m in writers if m.partition(":")[0] != judge] or writers

    def apply_roles(self, nodes: list[dict[str, Any]], models: list[str]) -> None:
        """An explicit role replaces all per-take and later model overrides for that role."""
        for node in nodes:
            role = node["kind"]
            selected = self.roles.get(role)
            if self.restricted and node.get("model"):
                if node.get("workers"):
                    node["workers"] = [
                        m if m in self.restricted else self.restricted[0] for m in node["workers"]
                    ]
                if any(m not in self.restricted for m in [node["model"], *node.get("models", [])]):
                    allowed = self.restricted
                    if role == "build" or node.get("access") == "write":
                        allowed = [m for m in allowed if m.partition(":")[0] in WRITERS]
                        if not allowed:
                            raise Clarify("Which available provider may write to the project?")
                    selected = selected or allowed[0]
            if selected:
                node["model"] = selected
                node.pop("models", None)
            for rule in node.pop("escalate", []):
                if selected or (self.restricted and rule.get("model") not in self.restricted):
                    rule.pop("model", None)
                if rule.get("model") or rule.get("effort"):
                    node.setdefault("escalate", []).append(rule)
        writers = {
            name.split(":")[0]
            for node in nodes
            if node["kind"] == "build" or node.get("access") == "write"
            for name in (node.get("models") or [node["model"]])[: node.get("takes", 1)]
        }
        for node in nodes:
            if node["kind"] != "review":
                continue
            if self.independent:
                node["independent"] = True
            if node.get("independent") and node["model"].split(":")[0] in writers:
                other = next((m for m in models if m.split(":")[0] not in writers), None)
                if not other or "review" in self.roles:
                    raise Clarify(
                        "Independent review needs another provider. Which reviewer can I use?"
                    )
                node["model"] = other
        for node in nodes:
            # The other tool of an overnight step has to be another one, and allowed.
            second = node.get("other_tool")
            own = [str(m).partition(":")[0] for m in node.get("models") or [node.get("model")]]
            if second and (
                all(second.partition(":")[0] == name for name in own)
                or (self.restricted and second not in self.restricted)
            ):
                del node["other_tool"]


def split_assignment(text: str) -> tuple[tuple[str, ...], str]:
    """The named builders and any joint objective following a leading team request."""
    request = " ".join(text.lower().replace("claude code", "claude").split())
    writers = re.search(
        rf"(?:^|[.!?;,] )(?:please )?(?:(?:use|have|ask|let|get) )?(?:both )?"
        rf"({_PROVIDER}) (?:and|&) ({_PROVIDER}) "
        r"(?:as (?:the )?builders|(?:(?:to|must|should|will) )?(?:both |each )?"
        r"(?:edit|modify|write|implement))\b",
        request,
    )
    if writers:
        return writers.groups(), ""
    pair = re.search(
        rf"\b(?:split|divide)(?: (?:the |this )?(?:work|task))? (?:across|between) "
        rf"({_PROVIDER}) and ({_PROVIDER})\b",
        request,
    )
    if pair:
        return pair.groups(), ""
    pair = re.search(
        rf"(?:^|[.!?;,] )(?:please )?(?:have|ask|let|get) ({_PROVIDER}) and "
        rf"({_PROVIDER}) (?:to )?(?:split|divide) (?:the |this )?(?:work|task)\b",
        request,
    )
    if not pair:
        return (), ""
    tail = request[pair.end() :]
    if (
        pair.start()
        or not tail.startswith(" and ")
        or re.search(
            r"\b(?:both|each) (?:(?:tools?|agents?|providers?|must|should|to) )*"
            r"(?:edit|write|modify|build|implement)\b",
            tail,
        )
    ):
        return pair.groups(), ""
    return pair.groups(), tail.removeprefix(" and ")


def answer_model_edit(text: str, models: list[str]) -> list[str] | None:
    """Only changing the answerer should not create a new workflow."""
    match = re.fullmatch(
        r"(?:please )?(?:(?:ask|use|have) |(?:switch|change)(?: (?:the )?model)? to )?"
        rf"(?:only )?({_PROVIDER})"
        r"(?: only| instead)?[.!]?",
        text.strip().lower().replace("claude code", "claude"),
    )
    if not match:
        return None
    return answer_controls("Use " + match[1], models).restricted


def limit_edit(text: str) -> bool:
    """Recognise a bare limit adjustment without mistaking a new task for a control."""
    return bool(
        re.fullmatch(
            rf"(?:(?:actually|please|just|only|make (?:it|that)|up to|at most)[, ]+)*"
            rf"(?:{_NUMBER}[\s-]*(?:{'|'.join(_UNITS.values())})|(?:\$|usd)\s*[\d.]+)"
            r"(?:\s+(?:total|maximum|max|please))?[.!]?",
            text,
            re.I,
        )
        or re.match(
            r"^(?:change|set|adjust|reduce|increase)\s+(?:the\s+)?(?:dollar )?budget\b", text, re.I
        )
    )


def _amounts(low: str, unit: str) -> list[str]:
    """Every number that the text gives for this unit, as written."""
    found = re.findall(rf"(?<![\w.-])({_NUMBER})[\s-]*{unit}\b", low)
    return found + re.findall(
        rf"\b{unit}(?:\s+(?:cap|limit|budget))?\s*(?:to|of|at|=|:|is)\s*({_NUMBER})\b", low
    )


def independent_research(text: str) -> bool:
    return bool(
        re.search(
            r"\b("
            r"independent[-\s]+(?:research(?:ers?)?|investigat(?:ors?|ions?)|analysts?|"
            r"reports?|workers?|agents?|models?)"
            r"|independently"
            r"|researchers?\b.*\b(?:exchange|challeng|peer|reconcil|independent)"
            r"|exchange\s+(?:findings|reports?)"
            r"|peer\s+challeng(?:e|es|ing)"
            r"|challeng(?:e|es|ing)\s+(?:each\s+other|peers?)"
            r"|reconcil(?:e|iation)|consensus"
            r")\b",
            text.lower(),
        )
    )


def independent_roles(team: dict[str, Any], verifier: dict[str, Any]) -> None:
    team["protocol"] = "independent"
    team["role"] = (
        "Coordinate independent replication: freeze all first reports before peer "
        "challenge, then reconcile with explicit evidence and any dissent."
    )
    verifier["role"] = (
        "Verify that every researcher reported independently before exchange, "
        "one bounded challenge ran, and reconciliation cites evidence and dissent."
    )


def swarm_code(text: str, *, default: bool = False) -> bool:
    """Only explicit requests enable Python. A ban also applies to the Advanced template."""
    words = " ".join(text.lower().replace("’", "'").replace("claude code", "claude").split())
    if re.search(
        r"\b(?:don't|do not|never|without|no|avoid|disable|must not|should not|shouldn't) "
        r"(?:(?:run|running|use|using|execute|executing|allow|allowing|enable|enabling|any|the) )*"
        r"(?:python|code)\b",
        words,
    ):
        return False
    return default or bool(
        re.search(
            r"\b(?:run|running|execute|executing|use|using|enable|allow|with|in) "
            r"(?:python|code execution|code tools?)\b|\b(?:run|execute) code\b",
            words,
        )
    )


def names_repairs(text: str) -> bool:
    """Whether the request itself says how often work may go back. A default does not."""
    low = text.lower().replace("’", "'")
    return any(_amounts(low, _UNITS[key]) for key in ("repairs", "rounds", "cycles"))


def parse(text: str, models: list[str]) -> Controls:
    """Parse explicit units and role assignments, keeping provider retries separate from repairs."""
    low = text.lower().replace("’", "'").replace("claude code", "claude")
    choices = Controls()
    if _NO_CALLS.search(low):
        raise Clarify("The proposed work would use a model. Keep it as a preview?")
    for key, unit in _UNITS.items():
        amounts = _amounts(low, unit)
        if key == "repairs" and re.search(
            r"\b(?:(?:do not|don't|must not|never) (?:automatically )?"
            r"(?:(?:use|attempt|enable|allow|run|try) )?|disable |without |avoid )"
            r"(?:any )?(?:automatic |guided )?(?:repairs?|recover|recovery)\b",
            low,
        ):
            amounts.append("0")
        if key == "retries":
            amounts += re.findall(r"\bretry\s+(once|twice)\b", low)
            if re.search(r"\b(?:do not|don't|never)\s+retry\b", low):
                amounts.append("0")
        if not amounts:
            continue
        value = _one({Decimal(str(NUMBERS.get(a, a))) for a in amounts}, key)
        if key == "hours":
            key, value = "minutes", 60 * value
        if value != int(value):
            raise Clarify(f"What whole number of {key} should I use?")
        n = int(value)
        if key == "repairs":
            if not 0 <= n <= LIMIT_RANGES["rounds"][1]:
                raise Clarify("How many repairs should I allow, from 0 to 50?")
            choices.repairs = n
            continue
        lo, hi = LIMIT_RANGES[key]
        if not lo <= n <= hi:
            raise Clarify(f"What limit on {key} should I use, from {lo} to {hi}?")
        if key in choices.limits and choices.limits[key] != n:
            raise Clarify("What total time limit should I use in minutes?")
        choices.limits[key] = n
    dollars = re.findall(r"(?:\$|\busd)\s*(-?(?:\d+\.?\d*|\.\d+))", low)
    dollars += re.findall(r"(?<![\w.])(-?\d+(?:\.\d+)?)\s*(?:usd|dollars?)\b", low)
    budget = _one({Decimal(amount) for amount in dollars}, "dollar budget")
    if budget is not None:
        if budget <= 0:
            raise Clarify(
                "A zero or negative dollar budget prevents dispatch. Keep this as a preview?"
            )
        choices.limits["usd"] = str(budget)

    def matches(model: str, name: str) -> bool:
        return name in (model.lower(), model.partition(":")[0].lower())

    blocked = [name for group in _EXCLUDED.findall(low) for name in re.findall(_PROVIDER, group)]
    low = _EXCLUDED.sub("", low)
    only = _one(
        set(
            re.findall(rf"\bonly\s+(?:use\s+)?({_PROVIDER})\b", low)
            + re.findall(rf"\b({_PROVIDER})\s+only\b", low)
        ),
        "provider",
    )
    if blocked or only:
        models = [
            m
            for m in models
            if (not only or matches(m, only)) and not any(matches(m, name) for name in blocked)
        ]
        if not models:
            raise Clarify(
                "No selected model meets the provider restrictions. Which model can I use?"
            )
        choices.restricted = models
    qualifier = r"(?:(?:an?|the|independent|independently|code|primary|final)\s+)*"
    for role, names in _ROLES.items():
        chosen = re.findall(
            rf"\b({_PROVIDER})\s+(?:(?:to|for|as|will|should|must|does|handles)\s+)?"
            rf"{qualifier}{names}\b",
            low,
        )
        chosen += re.findall(
            rf"\b{names}\s*(?:(?:by|from|with|using|to|is|=|:)\s*)({_PROVIDER})\b", low
        )
        if role == "build":
            chosen += re.findall(
                rf"\b(?:use|using|have)\s+(?:only\s+)?({_PROVIDER})(?:\s+only)?"
                r"(?=\s*[,;.!?]|\s*$|\s+(?:to\s+)?(?:add|change|edit|update|refactor|write|modify)\b)",
                low,
            )
            chosen += re.findall(
                rf"\b(?:use|using|have|ask)\s+(?:only\s+)?({_PROVIDER})(?:\s+only)?"
                r"\s+(?:to\s+)?(?:get|make)\b",
                low,
            )
        if not chosen:
            continue
        requested = _one(set(chosen), role)
        selected = next((m for m in models if matches(m, requested)), None)
        if not selected or (role == "build" and selected.partition(":")[0] not in WRITERS):
            raise Clarify(
                f"{requested} is unavailable for {role}. Which available model should I use?"
            )
        choices.roles[role] = selected

    choices.independent = independent_review(low)
    edits = edit_text(low)
    for role in ("review", "plan"):
        name = r"(?:code\s+)?review(?:er)?" if role == "review" else r"plan(?:ner|ning)?"
        negative = re.search(
            rf"\b(?:no|without|skip|omit|remove|disable|do not|don't|never)\s+"
            rf"(?:the\s+|a\s+)?{name}\b",
            edits,
        )
        required = (
            role in choices.roles
            or (role == "review" and choices.independent)
            or re.search(
                rf"\b(?:require|include|add|keep|must)\s+(?:(?:an?|the|independent)\s+)*{name}\b",
                edits,
            )
            or re.search(
                rf"\b(?:do not|don't|never)\s+(?:skip|omit)\s+(?:the\s+)?{name}\b",
                low,
            )
        )
        if negative and required:
            raise Clarify(
                f"Should this workflow include {role}? The request both requires and excludes it."
            )
        if negative or required:
            setattr(choices, role, bool(required))
    return choices


def answer_controls(text: str, models: list[str]) -> Controls:
    """A direct answer has no workflow budget. Never discard a requested cap or provider."""
    low = text.lower().replace("’", "'").replace("claude code", "claude")
    if _NO_CALLS.search(low):
        raise Clarify("This question would use a model. Keep it as a preview?")
    # Avoid treating dollar amounts inside ordinary maths and pricing questions as caps.
    if not re.search(
        rf"\b{_PROVIDER}\b|\b(?:budget|spend|limit|cap|at most|up to|maximum|no more than|"
        rf"under|within|do not exceed|retries|max|usd)\b|for\s*\$|\$\s*0(?:\.0+)?(?![\d.])|"
        rf"\b{_NUMBER}[\s-]*(?:{_UNITS['calls']}|minutes?|hours?)\b|"
        rf"\b(?:{_UNITS['calls']}|minutes?|hours?)\s*(?:to|of|at|=|:|is)\s*{_NUMBER}\b",
        low,
    ):
        return Controls()
    choices = parse(text, models)
    if choices.limits.keys() - {"calls", "retries"} or choices.limits.get("retries"):
        raise Clarify(
            "A direct answer cannot enforce that limit. Use a read-only workflow in Advanced?"
        )
    allowed = choices.restricted or models
    # The control parser handles builder, planner and reviewer roles. A direct question
    # can also name the answering model, for example "Ask Claude to explain app.py".
    positive = _EXCLUDED.sub("", low)
    groups = re.findall(rf"\b(?:ask|use|using|have|with)\s+(?:only\s+)?({_PROVIDERS})", positive)
    named = [name for group in groups for name in re.findall(_PROVIDER, group)]
    named += re.findall(rf"^(?:please\s+)?({_PROVIDER})\s*[:,]", low)
    if named:
        name = _one(set(named), "answering model")
        selected = next(
            (m for m in allowed if name in (m.lower(), m.partition(":")[0].lower())), None
        )
        if not selected:
            raise Clarify("That model is unavailable for this question. Which model may answer?")
        choices.restricted = [selected]
    return choices
