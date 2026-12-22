"""Project requests in conversation. Recognise operator instructions without executing them.

Keep questions, explicit write restrictions and unsupported repository operations separate
from approved local work. Match normalised clauses but always propose the user's original text.
"""

from __future__ import annotations

import re

from . import controls

MODIFY_VERB = re.compile(
    r"\b("
    r"(?:keep|preserve|retain|maintain)\s+the\s+(?:current\s+|existing\s+)?(?:objective|goal|task)"
    r"|(?:remove|drop|delete|disable|eliminate|clear)\s+(?:the\s+|all\s+|any\s+)?(?:failure\s+)?"
    r"(?:retr(?:y|ies)(?:\s+loop)?|return(?:\s+path|\s+edge|\s+loop)?|repair(?:\s+loop|\s+edge)?|loop(?:s|ing)?|"
    r"review(?:er)?|plan(?:ner)?|summary|verify|verifier|merge)"
    r"|(?:add|insert|include|append|attach|wire\s+in)\s+(?:a\s+|an\s+|another\s+|the\s+)?"
    r"(?:review(?:er|\s+step|\s+gate)?|verif(?:y|ier|\s+gate)|plan(?:ner|\s+step)?|"
    r"summary(?:\s+step)?|merge(?:\s+step)?|check(?:\s+step|\s+gate)?|lint(?:\s+check)?)"
    r"|(?:change|switch|set|cap|limit|reduce|increase)\s+(?:the\s+)?"
    r"(?:call\s+limit|calls|retries|rounds|cycles|minutes|hours|timeout|reviewer|builder|planner|takes)"
    r")\b",
    re.IGNORECASE,
)

ENGINEERING = re.compile(
    r"\b("
    r"(?:add|implement|write|update|fix|patch|refactor|wire|expose|support|change|modify|extend)\s+"
    r"(?:a\s+|an\s+|the\s+)?"
    r"(?:[a-z0-9_./-]+\.(?:py|mjs|js|ts|tsx|rs|go|swift|toml|json|css|html)\b|"
    r"parser|cli|command|endpoint|route|module|function|class|method|handler|flag|option|"
    r"adapter|schema|validator|serializer|cache|worker|queue|api|server|component|feature|bug)"
    r"|^(?:please\s+)?(?:fix|repair|patch|implement|refactor)\s+\w+"
    r"|(?:run|pass|add|write|update)\s+(?:the\s+)?(?:unit\s+|integration\s+)?tests?\s+and\s+review"
    r"|allow\s+(?:one|1|two|2|\d+)\s+repairs?"
    r")\b",
    re.IGNORECASE,
)

PURE_QUESTION = re.compile(
    r"^\s*(?:what|why|how|when|where|who|which|is|are|can|could|does|do|calculate|compute|solve|derive|prove)\b",
    re.IGNORECASE,
)

# The same for a project in chat, where people also ask "did it work" and "should I use this".
# "Should be 3" has no subject, and "when the cart is empty, show a message" is a condition.
_SUBJECT = (
    r"(?:i|we|you|he|she|it|they|this|that|these|those|the|an?|my|our|your|its|their|there|"
    r"any\w*|every\w*|some\w*|no(?:body|thing)|all|both|each|codex|claude|pytest|"
    r"(?!always\b|sometimes\b|less\b)[\w-]{2,}s)"
)
_MODAL = r"(?:is|are|was|were|does|did|do|can|could|should|shall|must|will|would|has|had|have)"
_OPENER = re.compile(
    r"^(?:(?:what|why|how|where|who|whose|which|is|are|does|do|can|could|calculate|compute|solve|"
    r"derive|prove)\b"
    rf"|(?!have\b)(?:{_MODAL}(?:n't)?|can't|won't|am|may) {_SUBJECT}\b"
    r"|have (?:(?:i|we|you|they|there|any\w*)\b|(?:[\w-]+ ){1,4}?been\b)"
    r"|(?:would|will|could|does|did)(?:n't)? \w+ing\b"
    rf"|when(?:$|\?|'s\b| (?:{_MODAL}|to|exactly)\b)"
    r"|(?:in|on|at|by|for|from|to|with|of|about) (?:what|which|whose)\b"
    r"|(?:got )?any(?:thing|one|body)? (?!chance\b|way\b))"
)

# A chat question in a project is an ask with read tools. Only an instruction to
# change code should propose a writer. Graph commands and saved roles are handled
# separately, before this default is consulted.
REQUEST_PREFIX = re.compile(
    r"^(?:(?:please|actually|also|only|just|let's|lets|let us|"
    r"(?:can|could|would|will) you(?! (?:say|think|agree|recommend|prefer)\b)|"
    r"so|and|but|now|ok|okay|yes|well|oh|hmm|hey|hi|hello|thanks|thank you|"
    r"(?:(?:can|could) we|i (?:want|need) to|i'd like to)(?= get )|"
    r"i(?:'d like| want| need) you to),?\s+)+"
)
# A ban on every edit ends with its object. "Don't change anything else", "don't touch the
# project structure" and "no changes to the tests" go on, and only limit the work.
_ANY_CODE = (
    r"(?:(?:any|the|my|this|our) )?(?:source )?"
    r"(?:files?|code(?:base)?|anything|a thing|it|source|repo(?:sitory)?|project|disk)"
)
_BAN_ENDS = (
    r"(?=$|[.,!?:;)]| (?:yet|at all|whatsoever|please|now|just|only|or|and|until|before|while|"
    r"for now|here|today|this time|right now|in (?:the|this|my|our) (?:project|repo(?:sitory)?|"
    r"folder|code(?:base)?)|but (?!(?:the|an?|that|this|these|those|my|our|its)\b))\b)"
)
NO_WRITES = re.compile(
    r"\b(?:read[- ]only(?=$|[.,!?:;]|\s+"
    r"(?:please|instead|review|inspection|analysis|question|audit))"
    r"|(?:^|in |use |stay in )read[- ]only mode\b"
    r"|(?:no|without|(?:don't|do not) want) (?:any )?(?:code |file )?"
    rf"(?:changes|edits|modifications|writes)(?: (?:to|in) {_ANY_CODE})?{_BAN_ENDS}"
    r"|(?:no|without) (?:doing )?(?:any )?coding\b"
    r"|(?:change|edit|fix|modify|implement|write|build|touch) nothing\b"
    r"|(?:plan|advice|analysis|review|inspection|audit|research) only\b"
    r"|only (?:plan|advise|explain|describe|inspect|review|audit|report|outline)\b"
    r"|(?:^|[.,;!] |but )(?:just|only) (?:explain how|show me how|tell me how)\b"
    r"|(?:do not|don't|never) (?:change|modify|edit|write|touch|update|implement|build|fix)"
    r"(?=$|[.,;:!?]| (?:yet|at all)\b)"
    r"|(?:do not|don't) want (?:you )?to (?:modify|change|fix|edit|update|write)\b"
    r"|(?:do not|don't|never|without|stop before)\s+(?:"
    rf"mak(?:e|ing)\s+(?:any )?(?:code |file )?(?:changes?|edits?)(?: (?:to|in) {_ANY_CODE})?"
    r"|(?:edit(?:ing)?|chang(?:e|ing)|writ(?:e|ing)|modify(?:ing)?|touch(?:ing)?|"
    rf"alter(?:ing)?|implement(?:ing)?|fix(?:ing)?)\s+(?:to )?{_ANY_CODE}){_BAN_ENDS})"
)
_CHANGE = re.compile(
    r"^(?:add|build|change|create|delete|edit|extend|fix|implement|integrate|make|migrate|"
    r"modify|move|patch|refactor|remove|rename|repair|replace|rewrite|support|update|wire|"
    r"finish|complete (?:the|this|that|it|all|my|our|every)|sort (?:[\w-]+ ){1,4}?out|sort out|"
    r"resolve (?:the |these |all )?(?:issues?|bugs?|errors?|failures?)|"
    r"slim (?:it|this|the \w+) down|clean up|improve|optimi[sz]e)\b"
)
# Users often specify the desired state instead of naming an edit. Keep "get"
# narrow: fetching a list of running services is still a question.
_APP = (
    r"(?:(?:the|this|that|our|my|a) )?(?:(?:existing|current|local|web|desktop) ){0,2}"
    r"(?:app|application|demo|project|repo(?:sitory)?|codebase|server|service|site|tool|prototype|ui|"
    r"frontend|backend|website|dashboard|harness)"
)
_PROJECT_TARGET = rf"(?:(?:the code in )?{_APP}|(?:the )?tests?|all (?:of )?this|this|that|it)"
_WORKING_STATE = (
    r"(?:running|working|passing|to (?:run|work|start)|use?able|functional|done|finished|completed)"
)
OUTCOME = re.compile(
    r"^(?:(?:get|i (?:need|want|would like)|i'd like) (?:me |to see )?(?:"
    r"(?:a |the )?(?:use?able|working|functional|runnable) "
    rf"(?:version|app|demo|build|prototype|project)(?: of {_PROJECT_TARGET})?"
    rf"(?: {_WORKING_STATE})?|(?:(?:a|the) version of )?{_PROJECT_TARGET} {_WORKING_STATE})"
    r"|get (?:all )?(?:the )?(?:tests|test suite) (?:passing|to pass|green)"
    rf"|(?:get|bring|put|take) {_PROJECT_TARGET} (?:back )?(?:into|in|to) (?:a )?"
    r"(?:fully )?(?:working|running|functional|use?able|passing|green) "
    r"(?:state|shape|order|condition)"
    rf"|(?:start(?: up)?|launch|run|spin up|bring up) {_APP}"
    rf"|(?:bring|spin|start) {_PROJECT_TARGET} up"
    rf"|(?:go|continue|keep (?:going|working)) until (?:{_PROJECT_TARGET}|everything) "
    rf"(?:works|runs|starts|passes|is (?:working|running|(?:a )?working (?:engineering )?{_APP})))"
    r"(?=$|[.,;:!?]| (?:again|locally|properly|now|here|for|on|in|with|without|using|so|please|"
    r"by(?! (?:me|us|them)\b)|today|tonight|tomorrow|overnight|end[- ]to[- ]end)\b)"
)
# "Create a report" asks for text. "Create a report page" and "show the total on the cart page"
# describe the app, and "review page is blank" only looks like a verb.
_PAGE = (
    r"(?:page|screen|view|header|footer|sidebar|menu|nav(?:bar)?|button|form|table|dashboard|card|"
    r"row|column|dialog|popup|modal|panel|toolbar|tab|box|ui)"
)
_QUESTION = re.compile(
    r"^(?:(?:explain|describe|inspect|review|summari[sz]e|audit|suggest|propose|explore|"
    r"show|tell|find|compare|analyse|analyze|list|outline|investigate|research|"
    r"help (?:me|us) (?:to )?(?:understand|choose|decide)|discuss|clarify|elaborate|recommend|"
    r"(?:walk|talk|run|take) (?:me|us) through|(?:teach|advise|update) (?:me|us)|"
    r"(?:finish|start|begin|keep)(?: by)? (?:explain|describ|summari[sz]|list)ing|"
    r"(?:search|scan) (?:(?:the|this|my|our) )?(?:code(?:base)?|repo(?:sitory)?|project|docs|logs?)"
    rf")\b(?! {_PAGE}\b)"
    r"|(?:create|make|draft|write|prepare|get|give|spin up|come up with) (?:me |us )?"
    r"(?:(?:an?|the|some|another|more) )?"
    r"(?:implementation |engineering |short |quick |rough |detailed |full |complete )?"
    r"(?:plan|outline|recommendations?|suggestions?|summary|report|list|examples?|overview|"
    r"details?|explanation|description|rundown|breakdown|walkthrough|ideas?|estimate)"
    r"(?=$|[.,;:!?]| (?:of|for|on|about|to|that|which|with|from|in|by|how|why|what|where|who|when|"
    r"whether|if|showing|covering|explaining|describing|please|and|or|so|before|after|first|now|"
    r"today|based|as|without|using|then|instead|only)\b))"
)


# Words that show a message asks something although it opens with none of the above.
_ASKING = re.compile(
    r"\b(?:see|check|look(?:ing)?(?: at| into| up)?|(?:figure|work|find) out|know|understand|learn|"
    r"wonder(?:ing)?|curious|tell me|remind me|(?:any|no) idea|(?:not |un)sure|confused)"
    r"(?: [\w-]+){0,2} (?:why|what|whether|if|how|which|where|who|when|about)\b"
    r"|\b(?:i|we)(?: don't| do not| can't| cannot| need help| want to| need to| would like to|"
    r"'d like to) (?:\w+ly |quite )?understand(?:ing)?\b"
    r"|^(?:(?:i|we)(?:'d like| want| need| would like) )?"
    r"(?:(?:an?|the|some|my|quick|short|brief|full|complete|project|current) )*"
    r"(?:summary|overview|explanation|recap|status|question|thoughts|opinions|list(?= of\b))"
    r"(?=$|[.,:!?]| (?:of|on|for|about|please)\b)"
)
# A question inside a sentence: "the cart: how does it work", "if I add a page will it break".
_EMBEDDED = re.compile(
    r"\b(?:what|why|how|where|when)(?: many| much| long| often)? "
    rf"(?:do|does|did|can|could|should|will|would) {_SUBJECT}\b"
    r"|^(?:if|when|suppose) .+ (?:will|would|does|do|can|could|should) (?:it|this|that|they|i|we)\b"
)
# These describe the app, not the answer: "users should see how many items there are", "show an
# error when the cart is empty", "show the total on the cart page".
_REQUIRES = re.compile(
    r"^(?!(?:i|we|you)\b)(?:(?!(?:what|why|how|which|that|whether|if)\b)[\w'/.-]+ ){1,5}?"
    r"(?:should|must|needs? (?:to|an?|the|some|more|another|its)|ha(?:s|ve) to|ought to)\b"
)
_PEOPLE = r"(?:(?:the|all|our|new) )?(?:users?|people|customers?|visitors?|members?|admins?)"
_BEHAVES = re.compile(
    rf"^(?:when|whenever|if|once|after|before|while) (?!(?:{_MODAL}|to|exactly)\b)"
    rf"|^(?:let|tell|show|ask|remind|help) {_PEOPLE}\b"
    rf"|^(?:explain|describe|show)\b.* to {_PEOPLE}\b"
    r"|^(?:show|display|list|tell|calculate|compute) (?!(?:me|us)\b)"
    r"(?:(?!(?:what|why|how(?! many| much)|which|that|whether|who|where)\b)[\w'/.-]+ )+?"
    r"(?:when|whenever|if|while|once|unless|until|after|before|during"
    rf"|(?:on|in|at|under|above|below|beside|inside) (?:\w+ ){{0,3}}?{_PAGE})\b"
    r"|^(?:show|display) an? (?!(?:quick |short |brief )?"
    r"(?:list|summary|overview|example|diagram|table|breakdown|graph|tree|snippet|sample)\b)"
)
_DOCUMENT = re.compile(r"\b(?:in|into|to|as|called|named) [\w./-]+\.(?:md|txt|rst|html|csv|json)\b")
# "Do" and "solve" can open an instruction. "Can we" and "why don't you" can suggest one.
_DO_ASKS = re.compile(
    r"^do (?:i|we|you|they|people|any)\b"
    r"|^do (?:(?:(?:the|these|those|our|my|its|all|both) )+|(?=[\w-]+s ))"
    r"(?:(?!(?:i|we|you|that|which|it)\b)[\w-]+ ){1,3}?(?:pass|run|work|need|have|use|cover|fail|"
    r"exist|match|support|depend|require|explain|describe|say|mention|show|contain|include|handle|"
    r"allow|affect|break|add|get|do|make|look|seem|agree|overlap|share|"
    r"still|all|actually|always|even|really)\b"
)
_NO_SUM = re.compile(r"^(?:calculate|compute|derive) (?:the|an?|each|every|all) [^\d=]*$")
_SOLVE_WORK = re.compile(
    r"^solve (?:[\w-]+ ){0,4}?"
    r"(?:tests?|failures?|bugs?|issues?|errors?|conflicts?|it|this|that|them)\b"
)
_SUGGESTION = re.compile(
    r"^(?:(?:can|could|shall)(?:n't)? we|can't we|why (?:don't|can't) (?:you|we)|why not|won't you|"
    r"(?:is|would) it (?:be )?possible(?: for you)? to|"
    r"(?:is there )?any chance (?:you|we) (?:can|could)) "
    r"(?:(?:just|also|please|now) )*"
)
_MEND_THEN = re.compile(
    r"^(?:(?:fix|repair|resolve|finish|solve|sort|do|handle|implement|build|correct|stop)"
    r" (?:it|them|that|this|those|these|everything)"
    r"|get (?:it|them|that|this) (?:fixed|sorted|solved|working|running|passing|done|finished))\b"
)
# "Stop it crashing", "hide them", "add one". These words come before a pronoun without telling
# anyone to do anything, or they only shape the answer: "keep it short", "show me an example".
_TELLS = re.compile(
    r"^(?!(?:is|are|was|were|be|do(?=es|n't)|does|did|has|have|had|can|could|will|would|should|may|might|"
    r"must|if|because|but|and|or|nor|when|while|since|for|with|on|in|at|of|to|from|by|about|than|"
    r"so|as|maybe|perhaps|though|although|unless|until|after|before|like|not|i|we|you|they|it|he|"
    r"she|that|this|thanks?|hope|guess|think|thought|assume|keep|leave|check|see|read|call|"
    r"explain|describe|show|tell|list|compare|find|review|summari[sz]e|give|say)\b)"
    r"[a-z]+ (?:it|this|that|them|these|those|one|everything)\b"
)
_ABOUT_ANSWER = re.compile(
    r"^(?:(?:keep|make) (?:it|this|that|(?:the|your) answer) (?:very |as )?"
    r"(?:short|brief|quick|concise)"
    r"|(?:add|include|use) (?:an? |the |some |any |more |your )?(?:\w+ )?"
    r"(?:examples?|details?|diagrams?|links?|sources?|references?|bullet points|line numbers|"
    r"snippets?))\b"
)
# "Why isn't this working fix it" tells someone to fix it. "Did the builder fix it" asks.
_LAST_WORDS = re.compile(
    r"^(?P<before>.*\S) (?:(?:please|just|then|now) )*(?:fix|repair|solve|sort|finish|correct) "
    r"(?:it|this|that|them)(?: (?:out|please|now|for me))*[.!]*$"
)
_AUXILIARY = r"(?:can|could|do|does|did|will|would|should|must|may|might|shall)(?:n't)?"
_GOVERNS = re.compile(
    r"\b(?:to|and|or|not|never|i|we|you|they|it|he|she|who|that|which|if|"
    rf"{_AUXILIARY}(?: (?:(?:the|an?|my|our|your|any|no) )?[\w-]+)?)$"
)


# A group is a way to carry out an instruction, never permission to write by
# itself. Interpret the underlying verb for questions, checks and Git actions too.
_COUNT = r"(?:\d+|" + "|".join(controls.NUMBERS) + ")"
_AGENTS = r"(?:(?:coding|engineering|parallel|ai) )?agents"
_TEAM = re.compile(
    r"(?:^(?:run|use|launch|start|spin up|spawn|assemble|deploy|get|have|ask|assign) "
    r"|\b(?:using|with) )"
    r"(?:(?:an? |the )?(?:agent swarm|swarm|team|group)"
    rf"(?: of (?:(?P<group>{_COUNT}) )?{_AGENTS}|(?= (?:to|that|which|who) |[.!?:,]|$))"
    rf"|(?P<count>{_COUNT}|multiple|several|parallel) {_AGENTS}"
    rf"|(?:the )?(?:optimal|best) number of {_AGENTS}"
    rf"|as many {_AGENTS} as (?:you )?(?:need|want|needed))\b"
)
_NEGATED = re.compile(r"\b(?:not|don't|never|without|avoid|no|instead of)(?: \w+)? $")
_RELATIVE_VERB = re.compile(
    r"^(?:(get|bring|put|take|run|make|start|build|implement|update|repair|improve|refactor|"
    r"merge|open|create|explain|review|inspect|check|test|audit|propose)s|(fix|push|publish)es)\b"
)


def _words(text: str) -> str:
    words = " ".join(text.lower().replace("’", "'").split())
    # People leave the apostrophe out. Each of these means nothing else without it.
    words = re.sub(r"\b(what|who|where|how|why|that|there)s\b", r"\1's", words)
    words = re.sub(
        r"\b(do|does|did|is|are|was|were|has|have|had|could|would|should|ca|wo)nt\b",
        r"\1n't",
        words,
    )
    words = re.sub(r"\bup (?:and|&) running\b", "running", words)
    return re.sub(r"\bworking,? (?:(?:and|&) )?(?:fully |well[- ])?tested\b", "working", words)


_CLI = r"(?:claude(?: code)?|codex)"


def _clauses(text: str) -> list[str]:
    words = re.sub(rf"\b{_CLI} (?:and|&) {_CLI}\b", "both agents", _words(text))  # one actor
    return [
        REQUEST_PREFIX.sub("", clause)
        for clause in re.split(r"(?:[;,.!]\s+| (?:then|and|but|&) )(?:then |and |but )?", words)
    ]


def team_size(text: str) -> int | None:
    """Return the requested number of builders. Validate limits only at proposal time."""
    delegated = False
    counts = set()
    for clause in _clauses(text):
        assigned = re.match(rf"^(?:use|have|assign) ({_COUNT}) (?:parallel )?builders?\b", clause)
        if assigned:
            counts.add(_count(assigned[1]))
        for match in _TEAM.finditer(clause):
            if _NEGATED.search(clause[: match.start()]):
                continue
            if match.start() and not re.match(
                r"^(?:$|[.!?,;:]| (?:to|that|who|which|please|now|in parallel)\b)",
                clause[match.end() :],
            ):
                continue
            delegated = True
            raw = match["group"] or match["count"]
            if raw and raw not in ("multiple", "parallel", "several"):
                counts.add(_count(raw))
    if not delegated:
        return None
    return next(iter(counts), 2) if len(counts) <= 1 else 0


def adaptive_team(text: str) -> bool:
    """Let the planner use fewer people when no specific count or pair was requested."""
    return not re.search(
        rf"\b{_COUNT} (?:(?:coding|engineering|parallel|ai) )?(?:agents|builders)\b"
        r"|\b(?:across|between) (?:codex|claude)\b",
        _words(text),
    )


def _count(raw: str) -> int:
    if raw.isdigit():
        return int(raw) if len(raw) <= 3 else 0
    return controls.NUMBERS[raw]


def _objective(clause: str) -> str:
    if team := _TEAM.match(clause):
        goal = re.sub(r"^(?:to|that|who|which) ", "", clause[team.end() :].lstrip(" :,"))
        return _RELATIVE_VERB.sub(r"\1\2", goal)
    return re.sub(
        rf"^(?:get|let) (?:{_CLI}(?::\S+)?|both agents) to "
        rf"|^(?:ask|use|have) (?:only )?(?:{_CLI}(?::\S+)?|both agents"
        r"|(?:an|another|the|one) agent|it|them) "
        r"(?:only )?(?:to )?",
        "",
        clause,
    )


def _requests(text: str) -> list[str]:
    """Remove actor prefixes only for routing. The approved task stays verbatim."""
    requests = []
    delegated = False
    for clause in _clauses(text):
        delegated |= bool(_TEAM.match(clause))
        request = _objective(clause)
        requests.append(_RELATIVE_VERB.sub(r"\1\2", request) if delegated else request)
    return requests


def checks_only(text: str) -> bool:
    """Only a complete request to run project checks, never an implied repair."""
    words = REQUEST_PREFIX.sub("", _words(text))
    if _TEAM.match(words):
        words = _objective(words)
    elif (team := _TEAM.search(words)) and not words[team.end() :].strip(" .!?"):
        words = words[: team.start()].rstrip()
    command = re.match(
        r"^(?:run (?:(?:all|only) )?(?:the |our |my )?(?:project |unit |integration )?"
        r"(?:tests|checks|test suite|pytest)"
        r"|test (?:it out|this project|the project))\b",
        words,
    )
    if not command:
        return False
    tail = words[command.end() :].strip(" .,!?;")
    if tail == "only" and re.search(r"\b(unit|integration) tests", command[0]):
        raise controls.Clarify(
            "Run all project checks? You can edit the commands before approval to select one suite."
        )
    if command[0].endswith("pytest") and tail.startswith("-"):
        if tail == "-q":
            return True
        raise controls.Clarify(
            "Run the configured tests? You can enter exact pytest options before approval."
        )
    tail = re.sub(r"^(?:on (?:the current|this) branch|for this project|for me)\b", "", tail).strip(
        " .,"
    )
    return tail in ("", "only") or bool(
        re.fullmatch(
            r"(?:and )?(?:see what fails|tell me what (?:failed|fails)"
            r"|report (?:the )?(?:failures|results|back|what failed)"
            r"|please|now|without (?:using )?(?:any )?(?:agents?|models?))",
            tail,
        )
        or NO_WRITES.fullmatch(tail.removeprefix("but "))
    )


_MERGE_ITEMS = (
    r"(?:(?:all|any|of|the|my|our|these|other|open|approved|remote|local|remaining|feature|"
    r"safe|passing|github) )*"
    r"(?:branches|branch\b|pull requests?|pr'?s?|#\d+)\b"
)
_MERGE_END = r"(?=$|[.?!,;:]| (?:into|to|if|once|after|when|that|which|from|please|now|#?\d+)\b)"
_REPOSITORY_ACTION = re.compile(
    rf"^(?:merge {_MERGE_ITEMS}{_MERGE_END}|(?:get|have) {_MERGE_ITEMS} merged\b"
    rf"|merge (?:[\w./-]+ )?(?:into|to) [\w./-]+{_MERGE_END}"
    r"|(?:run )?(?:git (?:push|merge|pull|rebase|switch|checkout)|gh pr (?:merge|create))\b"
    r"|(?:create|open|raise|submit|publish) (?:a |the |another )?(?:new |draft )?"
    r"(?:pr|pull request)"
    r"(?=$|[.?!,;:]| (?:for|on|in|to|from|against|with|once|after|if|when|please|titled|called)\b)"
    r"|(?:push|publish)(?=$|[.?!,;:]| (?:to|origin|upstream|it|this|now|please|when)\b"
    r"| (?:(?:all|the|our|my|these|those|your) )*"
    r"(?:changes?|commits?|branches|branch|code|fix(?:es)?|patch)\b)"
    r"|(?:switch to|check out|checkout) (?:the |latest )*(?:branch \S+|main|master|testing|"
    r"staging|develop|[\w./-]+ branch|[\w.-]+/[\w./-]+)\b)"
)


def repository_action(text: str) -> bool:
    requests = _requests(text)
    lead = requests[0]
    if (_OPENER.match(lead) and not lead.startswith("do not ")) or re.match(
        r"^(?:explain|show|tell|describe|outline|suggest|help me understand)\b", lead
    ):
        return False
    if any(_REPOSITORY_ACTION.match(request) for request in requests) or re.search(
        r"\b(?:on|from) (?:the )?(?:branch [\w./-]+|main|master|staging|develop|"
        r"[\w.-]+/[\w./-]+|(?!(?:this|current|same|checked-out) )[\w./-]+ branch)"
        r"(?=$|[.,;!?]| (?:then|and|before|after|please|now|with)\b)",
        text.lower(),
    ):
        return True
    return bool(re.search(r"\b(?:pr'?s?|pull requests?|branches)\b", text, re.I)) and any(
        re.match(r"^merge (?:them|the ones|those|any|all)\b", request) for request in requests
    )


_MERGE_ONLY = re.compile(
    rf"(?:merge {_MERGE_ITEMS}|(?:get|have) {_MERGE_ITEMS} merged)"
    r"(?: (?:into|to) (?:main|master))?"
    r"(?: if (?:they are |it is )?(?:approved|green|ok|okay|safe|ready)(?: to merge)?)?"
)


def local_part(text: str) -> str:
    """Only offer a verbatim local objective when the rest is entirely merge work."""
    parts = re.split(
        r"(?<=\b(?:running|working))(?:[.,;!]\s+|\s+(?:and|then)\s+)",
        text,
        maxsplit=1,
        flags=re.I,
    )
    local = _requests(parts[0])
    if len(parts) != 2 or len(local) != 1 or not OUTCOME.fullmatch(local[0]):
        return ""
    rest = " ".join(parts[1].lower().replace("’", "'").split()).rstrip(".!?")
    clauses = re.split(r"[;,.!] | and | then ", rest.replace("review and merge ", "merge "))
    return parts[0] if all(_MERGE_ONLY.fullmatch(c) for c in clauses) else ""


def goal(text: str) -> str:
    """Recognise task clauses even when a provider or limit is named first."""
    inspection = ""
    for request in _requests(text):
        if _OPENER.match(request) and not request.startswith("do not "):
            return request
        if MODIFY_VERB.match(request) or controls.limit_edit(request):
            continue
        # "Investigate and fix" includes work. "Explain how to fix" asks for advice.
        if re.match(r"^(?:review .|(?:inspect|audit|investigate|find|analy[sz]e)\b)", request):
            inspection = inspection or request
        elif (
            _QUESTION.match(request)
            and request != "review"
            or (_CHANGE.match(request) and " " in request)
            or OUTCOME.match(request)
        ):
            return request
    return inspection


# ----------------------------------------------------------------- failures at the start

# Tests can fail before any work begins. Whether they belong to a request depends on what it
# talks about: the project as a whole, what is wrong or unfinished in it, or one other thing.
_GOOD = (
    r"(?:work(?:s|ing)?|run(?:s|ning)?|start(?:s|ing)?|pass(?:es|ed|ing)?|green|done|"
    r"finish(?:ed)?|completed?|tested|use?able|functional|ready|demo)"
)
_BAD = (
    r"(?:broken|fail(?:s|ed|ing|ures?)?|red|missing|unfinished|incomplete|unimplemented|"
    r"remaining|outstanding|left|bugs|errors|issues|problems|crash(?:es|ing)?|"
    r"not (?:working|done|finished|passing|implemented)|"
    r"(?:do|does)(?:n't| not) (?:work|run|start|pass))"
)
_WHOLE = rf"(?:everything|anything|nothing|the rest|the whole thing|all of (?:it|this)|{_APP})"
_PRONOUN = r"(?:it|this|that|them|these|those)"
_LINK = (
    r"(?: (?:all|actually|really|properly|just|fully|finally|completely|still|even|should|must|"
    r"will|can|to|be|is|are|gets?|into|in|a|an|the|point|state|where|i|we|you|that))*"
)
_SUITE = r"(?:tests?|checks?|suites?|ci)"
_SUITE_PASSES = re.compile(
    rf"\b{_SUITE}(?: [\w-]+){{0,4}}? (?:pass(?:es|ing)?|green|succeed|work(?:ing)?)\b"
)
_SUITE_FAILS = re.compile(
    rf"\b(?:{_BAD}(?: [\w-]+){{0,3}}? {_SUITE}|{_SUITE}(?: [\w-]+){{0,3}}? {_BAD})\b"
)
_MEND = (
    r"(?:fix|repair|resolve|finish|complete|sort(?: out)?|solve|implement|clean(?: up)?|build|"
    r"work through|go through|deal with|address|correct|debug|patch|tackle|do)"
)
_AFTER_PRONOUN = (
    r"(?=$|[.!?,;:]| (?:up|out|off|all|together|now|today|tonight|overnight|properly|please|by|"
    r"for|so|until|with|using|in|on|at|completely)\b)"
)
_MEND_ALL = re.compile(
    rf"\b{_MEND}(?: (?:all|out|up|through|the|these|those|any|every|my|our|of))*"
    rf" (?:{_WHOLE}\b|what(?:ever)? (?:is |are )?{_BAD}\b"
    rf"|{_BAD}(?: [\w-]+){{0,2}}? (?:\w+s|work|code|functionality)\b|(?:bugs|errors|issues|"
    r"problems|failures)\b)"
)
_MEND_IT = re.compile(rf"\b{_MEND} {_PRONOUN}{_AFTER_PRONOUN}")
_OTHER_WORK = re.compile(
    r"^(?:add|change|convert|create|delete|document|edit|extend|improve|integrate|make|migrate|"
    r"modify|move|optimi[sz]e|port|redesign|refactor|remove|rename|replace|restyle|rewrite|style|"
    r"support|translate|update|upgrade|wire|write)\b|^(?:build|implement) (?:an?|another|new) "
)
_FILE = re.compile(
    r"\b[\w/-]+\.(?:py|mjs|cjs|jsx?|tsx?|rs|go|rb|java|kt|swift|c|cc|cpp|h|css|html|sql|sh)\b"
)
_LEAVE_FAILURES = re.compile(
    r"\b(?:only (?:fix|address) (?:new |the )?regressions"
    r"|(?:ignore|except(?: for)?|excluding|(?<!n't )(?<!not )(?<!never )leave)(?: [\w-]+){0,4} "
    r"(?:baseline|pre[- ]?existing|existing|old|failing|broken|failures?|regressions?)"
    r"|(?:do not|don't|never|without|avoid) (?:(?:fix|repair|resolve|address|touch)(?:ing)?|"
    r"worry(?:ing)? about|bother(?:ing)? with)(?: [\w-]+){0,4} "
    r"(?:baseline|pre[- ]?existing|old|failing|broken|failures?|regressions?|tests?))\b"
)


# The same said with a pronoun, or as a remark, after the failing tests were mentioned.
_LEAVE_THEM = re.compile(
    r"\b(?:(?<!n't )(?<!not )(?<!never )(?:ignore|skip|leave)"
    r"|(?:do not|don't|never) (?:fix|repair|mind|worry about|bother (?:with|fixing)))"
    rf" {_PRONOUN}\b"
)
_LEFT_ALONE = re.compile(
    rf"\b(?:do not|don't|never|without) (?:touch|chang)(?:e|ing)? {_PRONOUN}\b"
    r"|(?:^|[.,;!] |\b(?:and|but|which) )(?:that's|that is|is|are) (?:fine|ok|okay)\b(?! to\b)"
    r"|\b(?:are|they're|that's) (?:known|expected|intentional|unrelated|"
    r"not (?:related|important|part of this|your (?:job|problem)))\b"
)
# "A page that shows which checks are green" describes a page.
_DESCRIBED = re.compile(
    r"\b(?:show|display|list|report|tell|say|indicate)(?:s|ing)?\b|\b(?:whether|which|if)\b"
)


def failure_scope(text: str) -> str:
    """Which failures at the start belong to a request for work: all, related or none.

    ``all`` needs a working, tested or finished project. ``related`` repairs or finishes one
    thing, so a failure counts once the work starts to clear them. ``none`` is other work, or
    a request that leaves old failures alone. A pronoun refers to the clause before it.
    """
    words = _words(text)
    red = _SUITE_FAILS.search(words)
    if _LEAVE_FAILURES.search(words) or (red and _LEAVE_THEM.search(words, red.start())):
        return "none"
    left_alone = red and _LEFT_ALONE.search(words, red.start())
    found: list[str] = []
    last = "all"
    for clause in _requests(text):
        request = re.sub(r"\b(it|that|what|whatever|everything|nothing)'?s\b", r"\1 is", clause)
        other = _OTHER_WORK.match(request)
        if other and re.match(rf"^\w+ {_PRONOUN}{_LINK}(?: |$)", request):
            other = None  # "make it work" and "change this until it runs" name no new thing
        pronoun = re.search(rf"\b{_PRONOUN}{_LINK} (?:{_GOOD}|{_BAD})\b", request)
        passes = _SUITE_PASSES.search(request)
        if passes and other and _DESCRIBED.search(request[: passes.start()]):
            passes = None
        fails = not other and _SUITE_FAILS.search(request)
        if fails and left_alone and not re.search(rf"\b{_MEND}\b", request):
            continue  # a remark about failures that he wants left alone
        if (
            passes
            or fails
            or re.search(rf"\b(?:everything|the rest){_LINK} (?:{_GOOD}|{_BAD})\b", request)
        ):
            scope = "all"
        elif not other and (pronoun or _MEND_IT.search(request)):
            scope = last
        elif OUTCOME.match(request) or (
            (not other or request.startswith("make "))
            and (
                _MEND_ALL.search(request)
                or re.search(rf"\b{_WHOLE}{_LINK} (?:{_GOOD}|{_BAD})\b", request)
            )
        ):
            scope = "related" if _FILE.search(request) else "all"  # one file is not the project
        elif other:
            scope = "none"
        elif re.search(rf"\b(?:{_MEND}|{_BAD})\b", request):
            scope = "related"
        else:
            continue
        found.append(scope)
        last = scope
    return next((scope for scope in ("all", "related", "none") if scope in found), "related")


def work_request(text: str) -> bool:
    """A project outcome or an explicit delegation. Check write intent separately."""
    return bool(OUTCOME.match(goal(text))) or team_size(text) is not None


def no_writes(text: str) -> bool:
    """Whether a message rules out every edit. Leaving one thing alone does not."""
    return bool(NO_WRITES.search(_words(text)))


def _instructs(sentence: str) -> bool:
    """Whether a sentence tells the agents to change the project. "Keep it short" does not."""
    said = re.sub(r"^if (?:not|so|(?:it|there) \S+(?: one| any)?),? ", "", sentence)
    said = _objective(REQUEST_PREFIX.sub("", said))
    if NO_WRITES.search(said) or _ABOUT_ANSWER.match(said) or _QUESTION.match(said):
        return False
    needs = r"^(?:it|this|that|they|the [\w-]+(?: [\w-]+)?) (?:needs? to|must|ha(?:s|ve) to)\b"
    rules = (_CHANGE, OUTCOME, _MEND_THEN, _TELLS)
    return any(rule.match(said) for rule in rules) or bool(re.match(needs, said))


def _asks_for_work(words: str, lead: str) -> bool:
    """A question that also asks for work, such as "can we finish this?" or "what broke? Fix it."

    The answer alone would not do what it asks, and the work alone might not be wanted.
    """
    if lead.startswith("how about "):
        return True
    if suggestion := _SUGGESTION.match(lead):
        return action(lead[suggestion.end() :], "") != "answer"
    first, *rest = re.split(r"(?<=[.!?;:])\s+", words)
    if any(_instructs(sentence) for sentence in rest):
        return True
    # Inside one sentence, "how do I find the bug and fix it" asks for advice. "Why does it fail,
    # fix it" and "tell me what is wrong and fix the cart" ask for work.
    opener = _OPENER.match(lead)
    advice = bool(re.search(r"\b(?:how(?! come)|way|steps)\b", first))
    advice |= bool(opener and re.search(r"\bto\b", first))
    last = _LAST_WORDS.match(first)
    if last and not _GOVERNS.search(last["before"]) and (not advice or last["before"][-1] == ","):
        return True
    later = _requests(first)[1:]
    if advice:
        return any(re.match(r"do (?:it|that|this|so)\b", clause) for clause in later)
    if any(_MEND_THEN.match(clause) for clause in later):
        return True
    if opener:
        return first[-1] != "?" and any(_instructs(part) for part in first.split(", ")[1:])
    thing = r"^\w+ (?:the|an?|all|any|every|each|my|our|this|that|these|those|what|whatever)\b"
    return any(
        _TELLS.match(clause) or (_CHANGE.match(clause) and re.match(thing, clause))
        for clause in later
    )


def action(text: str, repo: str) -> str:
    """Read a message as a question ("answer"), as work ("change"), or as neither ("").

    With a project selected, the caller asks about a message that is neither. It never assumes.
    A message that asks a question and also tells the agents to change something is neither.
    """
    words = _words(text)
    lead = REQUEST_PREFIX.sub("", words)
    request = goal(text) or lead
    question = bool(_OPENER.match(lead)) and not lead.startswith("do not ")
    if question and lead.startswith("do ") and "?" not in words and not _DO_ASKS.match(lead):
        question = False
    edits = _CHANGE.match(request) or (repo and re.match(r"^(?:write|redesign|style)\b", request))
    works = bool(_CHANGE.match(request) or OUTCOME.match(request))
    inquiry = question or bool(_QUESTION.match(request))
    embedded = bool(_EMBEDDED.search(words))
    asking = inquiry or embedded or bool(_ASKING.search(words))
    describes = _BEHAVES.match(lead) or (not inquiry and _REQUIRES.match(lead))
    if describes and not (works or embedded or "?" in words):
        return ""  # it says what the app should do, although it may sound like a question
    if question and (_SOLVE_WORK.match(lead) or (repo and _NO_SUM.match(lead))):
        return ""
    asks_too = inquiry or _OPENER.match(request) or (not works and (asking or "?" in words))
    if asks_too and _asks_for_work(words, lead):
        return ""
    if question:
        return "answer"
    if ban := NO_WRITES.search(words):
        # "Add tests, no code changes" can mean either. "Fix it, read-only" and "plan only" cannot.
        thing = edits and not re.match(rf"^\w+ (?:{_PRONOUN}|nothing|no)\b", request)
        mode = re.search(r"\b(?:only|just|yet|at all|coding)\b", ban[0])
        return "" if thing and not mode and not _QUESTION.match(request) else "answer"
    if _QUESTION.match(request):
        # A summary can be the answer, or a file that he wants in the project.
        written = re.match(r"^(?:create|make|draft|write|prepare)\b", request)
        return "" if written and _DOCUMENT.search(request) else "answer"
    if (request != lead and _OPENER.match(request) and not request.startswith("do ")) or re.match(
        r"^add \d+ (?:and|to) \d+\b", lead
    ):
        return "answer"
    if works:
        return "change"
    if re.match(r"^(?:don't|do not|never)\b", request):
        # "Don't stop until the tests pass" asks for work. "Do not run the tests" does not.
        going = r"^\S+ (?:not )?(?:stop|quit|give up|rest|wait|ask|forget|hesitate)\b"
        return "" if re.match(going, request) else "answer"
    if ENGINEERING.search(words) or edits:
        return "change"
    # "Can you handle the search bug?" asks for work, so its question mark proves nothing.
    polite = re.match(r"^(?:(?:please|so|ok|hey),? )*(?:can|could|would|will) you\b", words)
    return "answer" if asking or ("?" in words and not polite) else ""
