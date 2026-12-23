"""Project requests in conversation. Recognise operator instructions without executing them.

Keep questions, explicit write restrictions and unsupported repository operations separate
from approved local work. Match normalised clauses but always propose the user's original text.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from itertools import islice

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
# "Should be 3" and "is still broken" have no subject, and "when the cart is empty, show a
# message" is a condition.
_SUBJECT = (
    r"(?:i|we|you|he|she|it|they|this|that|these|those|the|an?|my|our|your|its|their|there|"
    r"any\w*|every\w*|some\w*|no(?:body|thing)|all|both|each|codex|claude|pytest|"
    r"(?!always\b|sometimes\b|\w+ss\b|focus\b)[\w-]{2,}s)"
)
_MODAL = r"(?:is|are|was|were|does|did|do|can|could|should|shall|must|will|would|has|had|have)"
_OPENER = re.compile(
    r"^(?:(?:what(?! (?:i|we) (?:need|want)\b)|why|how|where(?! it says\b)|who|whose|"
    r"which(?! is why\b)|calculate|compute|solve|derive|prove)\b"
    r"|(?:is|are|does|do|can|could)\b(?!')(?! (?:not|still|only|also|now|nothing|always|never|"
    r"too|very|really|broken|blank|missing|failing|stuck|wrong|do with|see|log|sign|use|edit|"
    r"delete|open|click|type|buy|order|send)\b)"
    r"|(?!have\b|does nothing\b|has (?:an?|no|some)\b|(?:should|must) (?:all|both) be\b)"
    rf"(?:{_MODAL}(?:n't)?|can't|won't|am|may) {_SUBJECT}\b"
    r"|have (?:(?:i|we|you|they|there|any\w*)\b|(?:[\w-]+ ){1,4}?been\b)"
    r"|(?:would|will|could|does|did)(?:n't)? (?!\w*thing\b)\w+ing\b"
    r"|would [\w.-]+ (?:be|work|help|break|fit)\b"
    rf"|when(?:$|\?|'s\b| (?:{_MODAL}|to|exactly)\b)"
    r"|(?:in|on|at|by|for|from|to|with|of|about) (?:what|which|whose)\b"
    r"|(?:got )?any(?:thing|one|body)? (?!chance\b|way\b)(?![^?]*\b(?:should|must|gets?)\b))"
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
    r"(?:(?:the|this|that|our|my|a) )?(?:(?:whole|entire|existing|current|local|web|desktop) ){0,2}"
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
    r"|get (?:every|each) (?:single )?test (?:passing|to pass|green)"
    r"|(?:go|continue|carry on|work|keep (?:going|working|at it|trying))"
    rf"(?: on (?:it|this|that|{_APP}))? until "
    rf"(?:{_PROJECT_TARGET}|everything|(?:all|every|each)(?: (?:of|the|my|our|single))* tests?) "
    r"(?:works?|runs?|starts?|pass(?:es)?|(?:is|are) (?:all )?(?:working|running|passing|green|"
    rf"done|finished|fixed|(?:a )?working (?:engineering )?{_APP})))"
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
# Statements keep their order: "users should see how many items there are".
_EMBEDDED = re.compile(
    r"\b(?:what|why|how|where|when)(?: many| much| long| often| old| big)? "
    rf"(?:is|are|was|were|do|does|did|can|could|should|will|would) {_SUBJECT}\b"
    r"|^(?:if|when|suppose|after|besides|other than) .+ "
    r"(?:(?:is|are) (?:it|they|there|we|any\w*)"
    r"|(?:will|would|does|do|can|could|should) (?:it|they|i|we|the|there|any\w*))\b"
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
    r"|^(?:show|display|list|tell|calculate|compute|compare|describe|explain|summari[sz]e) "
    r"(?!(?:me|us)\b)"
    r"(?:(?!(?:what|why|how(?! many| much)|which|that|whether|who|where)\b)[\w'/.-]+ )+?"
    r"(?:when|whenever|if|while|once|unless|until|after|before|during|instead of|rather than"
    rf"|(?:on|in|at|under|above|below|beside|inside) (?:\w+ ){{0,3}}?{_PAGE})\b"
    r"|^(?:show|display) an? (?!(?:quick |short |brief )?"
    r"(?:list|summary|overview|example|diagram|table|breakdown|graph|tree|snippet|sample)\b)"
)
# "Find a better font", "review stars don't show up" and "how the dates look is wrong".
_REPORTS_ON = re.compile(
    r"^find (?:an?|some) (?:better|nicer|new|different|\w+er)\b"
    r"|^(?:review|audit|report|search|list|plan|test) "
    r"(?!(?:the|this|that|my|our|if|what|why|how)\b)[\w-]+ "
    r"(?:is|are|isn't|aren't|don't|doesn't|won't|shows?)\b"
    r"|^(?:which \w+ (?:you|they|we|people|users)|who can|(?:how|where) (?:it|the|they)|what the) "
    r"[^?]*\b(?:should (?:be|depend)|is (?:wrong|confusing|broken|odd|weird|ugly|slow|off))\b[^?]*$"
)
_ONLY_SHOW = re.compile(
    r"^(?:only|always) (?:show|display|list) (?!(?:me|us|what|why|how|which|where|who)\b)"
)
_DOCUMENT = re.compile(
    r"\b(?:in|into|to|as|called|named) (?:[\w./-]+\.(?:md|txt|rst|html|csv|json)|"
    r"(?:(?:the|a|an|our|my) )?(?:readme|changelog|docs|wiki))\b"
)
# "Do" and "solve" can open an instruction. "Can we" and "why don't you" can suggest one.
_DO_ASKS = re.compile(
    r"^do (?:i|we|you|they|people|any)\b"
    r"|^do (?:(?:(?:the|these|those|our|my|its|all|both) )+|(?=[\w-]+s ))"
    r"(?:(?!(?:i|we|you|that|which|it|and|then|the|these|those|our|my)\b)[\w-]+ ){1,3}?"
    r"(?:pass|run|work|need|have|use|cover|fail|"
    r"exist|match|support|depend|require|explain|describe|say|mention|show|contain|include|handle|"
    r"allow|affect|break|add|get|do|make|look|seem|agree|overlap|share|"
    r"still|all|actually|always|even|really)\b"
)
_NO_SUM = re.compile(r"^(?:calculate|compute|derive) (?!(?:pi|e)\b)[^\d=]*$")
_SOLVE_WORK = re.compile(
    r"^solve (?:[\w-]+ ){0,4}?"
    r"(?:tests?|failures?|bugs?|issues?|errors?|conflicts?|problems?|it|this|that|them)\b"
)
_SUGGESTION = re.compile(
    r"^(?:(?:what about(?= (?:an?|some|more|\w+ing)\b)|what if (?:we|you)|can't we|"
    r"(?:can|could|shall)(?:n't)? (?:we|some(?:one|body)|i (?:have|get))|"
    r"why (?:don't|can't) (?:you|we)|why not|won't you|(?:are|would) you (?:be )?able to|"
    r"(?:is|would) it (?:be )?possible(?: for you)? to|do you mind|fancy(?= \w+ing\b)|"
    r"do you (?:think|reckon) you (?:can|could)|"
    r"(?:is there )?any (?:chance|way) (?:(?:you|we) (?:can|could)|of|to)|see if (?:you|we) can|"
    r"(?:i(?:'m| am| was)? )?(?:just )?wonder(?:ing)? if (?:you|we) (?:can|could|might)|"
    r"(?:find|work out|figure out) (?:a|some) way to|what (?:i|we) (?:need|want|'d like) is|"
    r"what (?:it|this|that|the \w+) (?:should|needs to|must) do is) "
    r"(?:(?:just|also|please|now) )*)+"
)
# "Can the logo be bigger?" can ask for it or ask about it. "Can it be used offline?" only asks.
_LOOKS = (
    r"(?:bigg|small|larg|wid|tall|short|long|dark|light|bold|bright|fast|slow|quick|high|low|clear|"
    r"simpl|nic|clean|clos|smooth|thinn|thick|soft|loud|quiet|bett|easi)er"
)
_WISH = re.compile(
    r"^(?:(?:can|could) (?!(?:i|we|you)\b)|(?:should|could|can|is|are)n't )(?:[\w-]+ ){1,4}?"
    r"(?:be(?! (?:caused|why|because|due|related|run|used|deployed|tested|hosted|installed|called|"
    r"built|in the|the (?:cause|reason|problem))\b)|include|have|meant|supposed)\b"
    rf"|^(?:can|could) (?!(?:i|we|you)\b)(?:[\w-]+ ){{2,5}}?(?:instead|{_LOOKS}|my \w+)(?=$|[?.!])"
    # "Shouldn't it save by itself?", "what if the list was sorted?" and "what it needs is a menu".
    r"|^(?:should|would|could)n't (?:it|this|that|they|the)\b|^what if .*\b(?:was|were|had)\b"
    r"|^what(?:'s missing| should happen| would \w+ \w+| (?:i|we|it|this|that|they|the \w+)"
    r"(?:'d| would)? (?:needs?|wants?|likes?|lacks?|prefers?)) is "
    r"(?:an?|the|that|for|to|some|more)\b"
)
# "Show errors in red" and "suggest similar products" describe the app. "List the endpoints" and
# "suggest three improvements" ask about the project.
_APP_RULE = re.compile(
    r"^(?:(?:show|display|list|suggest|recommend|"
    r"(?:create|make) (?:an? |the )?(?:list|report|summary))\b(?! (?:me|us)\b)"
    r"|check (?:if|whether) .+ (?:before|first|when|after|on)\b"
    r"|(?:let me know|tell me) (?:if|when)\b)"
)
_ABOUT_CODE = re.compile(
    r"\b(?:code\w*|files?|folders?|director\w+|tests?|functions?|class(?:es)?|modules?|methods?|"
    r"variables?|endpoints?|routes?|commands?|scripts?|imports?|packages?|dependenc\w+|librar\w+|"
    r"config\w*|settings|logs?|logic|commits?|branch\w*|changes?|diffs?|bugs?|issues?|problems?|"
    r"fail\w*|warnings?|todos?|steps?|options?|improvements?|ideas?|risks?|ways?|approach\w*|"
    r"alternatives?|tasks?|features?|docs?|readme|project|repo\w*|app|architecture|structure|"
    r"design|parser|database|schema|apis?|cli|work|builds?|runs?|agents?|plans?|handoff|should|"
    r"left|missing|done|next|what|why|how|which|where|who)\b"
    r"|\(\)|\w\.\w{1,4}\b|\w_\w"
)
_MEND_THEN = re.compile(
    r"^(?:(?:fix|repair|resolve|finish|solve|sort|do|handle|implement|build|correct|stop)"
    r" (?:it|them|that|this|those|these|everything)"
    r"|go (?:ahead|for it)|(?:get|crack|carry) on\b"
    r"|get (?:it|them|that|this) (?:fixed|sorted|solved|working|running|passing|done|finished))\b"
)
# "Stop it crashing", "shrink the logo", "add one". These words come before an object without
# telling anyone to do anything, or they only shape the answer: "keep it short".
_TELLS = re.compile(
    r"^(?!(?:is|are|was|were|be|do(?=es|n't)|does|did|has|have|had|can|could|will|would|should|may|might|"
    r"must|if|because|but|and|or|nor|when|while|since|for|with|on|in|at|of|to|from|by|about|than|"
    r"so|as|maybe|perhaps|though|although|unless|until|after|before|like|not|i|we|you|they|it|he|"
    r"she|that|this|thanks?|hope|guess|think|thought|assume|keep|leave|check|see|read|call|"
    r"explain|describe|show|tell|list|compare|find|review|summari[sz]e|give|say|which|what|why|"
    r"how|where|who|all|both|half|under|over|during|into|also|just|only|even|still|such|quite)\b)"
    r"[a-z]+ (?:it|this|that|them|these|those|one|everything|the|an?|all|some|another|my|our|up|"
    r"out|off|back|rid)\b"
)
# "I want pounds", "it should be pounds" and "you were supposed to add it" beside a question.
_STATES = re.compile(
    r"^(?:i|we)(?: want| need|'d like| would like|'d prefer) (?!to\b|you\b|help\b|"
    r"(?:an?|the|some|more) (?:\w+ )?(?:answer|idea|explanation|overview|summary|list|details?|"
    r"info\w*)\b)"
    r"|^you (?:were|are) (?:supposed|meant) to\b"
    r"|^(?:(?:it|this|that|they|the [\w-]+(?: [\w-]+)?) )?"
    rf"(?:needs? to|must|should(?:n't)?|ha(?:s|ve) to)(?:[.!]*$| (?!{_SUBJECT}\b))"
)
_ABOUT_ANSWER = re.compile(
    r"^(?:(?:keep|make) (?:it|this|that|(?:the|your) answer) (?:very |as )?"
    r"(?:short|brief|quick|concise|simple)"
    r"|(?:add|include|use) (?:an? |the |some |any |more |your )?(?:\w+ )?"
    r"(?:examples?|details?|diagrams?|links?|sources?|references?|bullet points|line numbers|"
    r"snippets?))\b"
)
# In the room of an answer: "in plain English", "you missed the parser", "the second one".
_REPLY = re.compile(
    r"\b(?:more details?|(?:plain|simple) english|(?:simpler|other|fewer) words|jargon|too long|"
    r"short version|(?:an|another|one more) example|bullet points|checklist|"
    r"in(?:to)? a (?:table|list)|by (?:importance|effort|priority)|"
    r"the (?:first|second|third|last|other|next) (?:one|point|part|bit|option|parser|file))\b"
    r"|^(?:(?:and|but|no|ok|please|can you|could you),? )*(?:expand on|elaborate|"
    r"say (?:that|it|more)|go (?:into|deeper|further)|dumb (?:it|this|that) down|shorter|"
    r"(?:shorten|rephrase|reword|repeat|translate|summari[sz]e|explain) (?:it|this|that)|"
    r"rank (?:them|these|those))\b"
    r"|^(?:no,? )?(?:i (?:meant|see|(?:get|got)(?! (?:an?|the) (?:\w+ )?(?:error|crash|warning)))|"
    r"you (?:missed|forgot(?! to (?:add|make|fix|change|put|remove)\b)|didn't|did not|said)|"
    r"that(?:'s| is) (?:wrong|not|clear|helpful)|that (?:doesn't|didn't|makes|helps))\b"
    r"|^(?:so|sounds like) (?:basically |then )?(?:i|we) (?:should|need|have|can|could|just)\b"
    r"|^(?:(?:ok(?:ay)?|great|good|nice),? )*"
    r"(?:thanks|thank you|cheers|interesting|great answer|got it)\b"
)
_GO_AHEAD = re.compile(
    r"(?:(?:yes|yeah|yep|yup|ok|okay|sure|please|just|then|now|great|perfect|sounds good),? )*"
    r"(?:go (?:ahead|for it)|do (?:it|that|this|so|them|both|all of (?:it|them)|the rest)|carry on|"
    r"let's (?:go|do it)|yes|yeah|yep|sounds good|alright,? go ahead|"
    r"(?:get|crack) on(?: with it)?|(?:finish|complete|build) (?:it|them|the rest)|yes please|"
    r"please do)(?: (?:then|now|please|for me|all))*[.!]*"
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
_CLI = r"(?:claude(?: code)?|codex)"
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


def _spelled(text: str) -> str:
    words = " ".join(text.lower().replace("’", "'").split())
    words = re.sub(r"\b(?:u|ya)\b", "you", re.sub(r"\b(?:pls|plz)\b", "please", words))
    # People leave the apostrophe out. Each of these means nothing else without it.
    words = re.sub(r"\b(what|who|where|how|why|that|there)s\b", r"\1's", words)
    words = re.sub(
        r"\b(do|does|did|is|are|was|were|has|have|had|could|would|should|ca|wo)nt\b",
        r"\1n't",
        words,
    )
    words = re.sub(r"\bup (?:and|&) running\b", "running", words)
    return re.sub(r"\bworking,? (?:(?:and|&) )?(?:fully |well[- ])?tested\b", "working", words)


def _words(text: str) -> str:
    words = _spelled(text)
    if not _NIGHT.search(words):
        return words
    # "Keep going all night until it works" asks for the same work as "keep going until it works".
    parts = [_spelled(part) for part in _PARAGRAPH.split(text)]
    words = " ".join(_by_day(part) for part in parts)
    return re.sub(r"\s+([,.;:!?])", r"\1", " ".join(words.split())).lstrip(" ,.;:")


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


# ------------------------------------------------------------------ working through the night

# "Fix this overnight" says when to work. "Add overnight shipping" and "a job that runs
# overnight" say what the project does at night.
_PARAGRAPH = re.compile(r"\n\s*\n")
_QUOTED = re.compile(r"\"[^\"]*\"|“[^”]*”|`[^`]*`|(?<!\w)'[^']*'(?!\w)")
_CLOCK = r"(?:about |around )?(?P<hour>\d{1,2})(?:[:.](?P<minute>\d\d))? ?"
_MORNING_CLOCK = re.sub(r"\?P<\w+>", "", _CLOCK) + (
    r"(?:(?:am|a\.m\.?)(?: tomorrow)?|(?:in the|tomorrow) morning)"
)
_NIGHT = re.compile(
    r"\b(?:over[ -]?night|tonight|all night(?: long)?"
    r"|(?:(?:all|right|straight) )?(?:through|throughout|during|for) "
    r"the (?:whole |entire |rest of the )?night|the (?:whole|entire) night"
    rf"|(?:until|till?|by|before) (?:(?:(?:the|tomorrow|tomorrow's) )?morning|{_MORNING_CLOCK}"
    r"|(?:the time )?i (?:wake|get) up|i(?:'m| am) (?:up|awake|back up))"
    r"|(?:for )?when i (?:wake|get) up"
    r"|while i(?:'m| am)? (?:asleep|sleep(?:ing)?|in bed))(?!\w)"
)
_NIGHT_RUN = re.compile(
    r"\b(?:(?:make|turn) (?:it|this|that) (?:into )?|(?:start|do|use|run|launch|want|set up|have) |"
    r"(?:as|in|with) )(?:an? )?overnight (?:run|session|mode|supervision)\b"
    r"(?: (?:that|to|which)\b)?"
)
_MENDS = (
    r"(?:fix|finish|complete|get|make|build|add|implement|create|write|rewrite|refactor|repair|"
    r"resolve|solve|sort|debug|correct|tackle|address|deal with|clean|tidy|polish|improve|"
    r"optimi[sz]e|update|upgrade|change|migrate|port|convert|integrate|wire|modify|patch|redesign|"
    r"restyle|remove|delete|replace|rename|move|extend|handle|work|do(?! not\b)|pass|succeed|try|"
    r"develop|code|prepare|wrap up|see to|take care of|look into|"
    r"keep (?:going|working|at it|trying|fixing|repairing|testing|building|improving))"
)
_SUITES = r"(?:tests|checks|test suite|pytest)"
_AT_WORK = re.compile(
    rf"^(?:{_MENDS}|go|carry on|continue|(?:crack|press|push|plough|stay|keep) on|iterate|test|"
    r"(?:don't|do not|never) (?:stop|give up|quit|pause|rest)|"
    r"(?:split|share|divide|spread) (?:up |out )?(?:(?:the|this|that|all) )*"
    r"(?:work|it|this|that|jobs?|tasks?|load|project|rest)|split (?:[\w'/.-]+ ){1,6}?into|"
    r"set up|bring|put|(?:run|keep running)(?=$| (?:on|until|for|with)\b)|"
    r"run (?:(?:the|both|all) )*(?:agents?|team|swarm|codex|claude)$|"
    rf"run (?:(?:all|the|our|my|project|unit|integration) )*{_SUITES}$)\b"
)
# The words just before the phrase that make it a name, a label or a date in the project.
_NAMED = re.compile(
    r"(?:^|\s)(?:an?|the|my|our|your|their|its|every|each|any|no|for|from|of|about|like|called|"
    r"named|labell?ed|titled|as|between|is|are|was|were|be|says?|said|saying|to|on|in|with|vs|per)$"
)
_GOES_ON = re.compile(r"\b(?:carry|keep|go|crack|press|push|plough|stay|work|working) on$")
# "Let the agents work on this" is about them. "Let people book" is about the project.
_LETS_AGENTS = re.compile(
    rf"^(?:let|have|get|leave|use|ask|tell) (?:(?:the|both|all|your|my) )*"
    rf"(?:agents?|team|swarm|them|{_CLI})"
    rf"(?: and {_CLI})?(?: to)? "
)
# "Add a countdown until morning" and "make alarms silent until 7am".
_UNTIL_THING = re.compile(
    r"^(?:add|create|build|make|implement|write|change|update|set up|put|bring|replace|move)\b"
)
_READY_FOR = re.compile(r"\b(?:ready|working|done|finished|running|passing|fixed) for$")
_FINISHED = (
    r"(?:done|finished|working|fixed|ready|completed?|passing|built|running|tested|sorted|green)"
)
_WANTS_DONE = re.compile(
    rf"^(?:(?:i|we)(?:'d like| want| need| would like)|have|get|see) .+ {_FINISHED}$"
)
_CLAUSE = re.compile(
    r"\b(?:that|which|who|whose|when|whenever|where|if|whether|how|why|because|unless|so)\b"
    r"(?P<said>.*)$"
)
_STILL_BAD = re.compile(
    r"(?:\b(?:is|are|was|were|be|been|still)|'s)(?: \w+)? (?:broken|failing|red|missing|"
    r"unfinished|incomplete|unimplemented|remaining|outstanding|left|wrong|open|"
    r"not (?:working|done|finished|passing|implemented))$"
)
_TO_DO = re.compile(r"\bto (?P<verb>\w+(?: \w+)?)(?: [\w'/.-]+){0,4}$")
_BEHAVES_SO = re.compile(
    r"^(?:make|get|have) .*\b(?:runs?|running|ship|stay(?: \w+)?|sleep|sync|start|stop|restart|"
    r"refresh|back up|send|open|close|charge|park|book|last|arrive|deliver|happen|play|trigger|"
    r"fire|rebuild|reload|expire|persist|(?:turn|switch) (?:on|off))$"
)
_NIGHT_THING = re.compile(
    r"^(?:add|create|build|make|implement|support|offer|write|change|update)\b.*"
    r"\b(?:shipping|deliver(?:y|ies)|parking|stays?|guests?|rates?|flights?|trains?|buses|jobs?|"
    r"backups?|charging|bookings?|fees?|hire|care)$"
)
# "Fix the server so it runs", "the crash we saw" and "a button to update prices", all of them
# overnight, say when the project does something or when it happened.
_HAPPENS_THEN = re.compile(
    r"\bso (?:that )?(?:it|this|they|(?:the|my|our) \w+) (?:\w+ly |always |still |also )?"
    r"(?:runs?|works?|stays?|keeps?|lasts?|survives?|starts?|stops?)(?: \w+){0,3}$"
    r"|\b(?:we|i|you|they|users?|people|customers?) (?:saw|had|got|found|noticed|hit|lost)$"
    r"|^(?:add|create|build|make|implement|write|support|offer)\b.* "
    r"(?:options?|settings?|buttons?|switch|toggle|jobs?|cron|tasks?|scripts?) to \w+"
)
_GIVEN = re.compile(
    r"^(?:(?:you|they|(?:the |both )?agents|codex|claude)(?: (?:both|all|also|still))? "
    r"(?:have|has|get|'ve)(?: got)?|(?:you|they)'ve(?: got)?|take|use|spend|have)$"
)
_MAY = re.compile(
    r"^(?:you|they|(?:the |both )?agents|codex|claude) "
    r"(?:can|may|should|could|will|must|need to|have to|get to) "
)
_LET_IT = re.compile(
    r"^(?:(?:let|leave|keep) (?:it|this|that|them|the (?:run|agents?|team))"
    r"(?: (?:run|running|go|going|work|working|carry on|keep (?:going|working|running)))?"
    r"|run (?:it|this|that))$"
)
_IT_SHOULD = re.compile(
    r"^(?:it|this|that|the run) (?:can|may|should|could|will|must|might|has to|needs to) "
    r"(?:run|go|work|take|continue|carry on|keep (?:going|running|working))(?: on)?$"
)
# "I have until midnight" and "my Mac is on until 11pm" limit the run.
_TIME_LEFT = re.compile(
    r"^(?:(?:i|we|you)(?:'ve| have| only have| have only)(?: got)?(?: time)?"
    r"|there(?:'s| is)(?: only)? time|use the time"
    r"|use (?:my|the|this) (?:mac|laptop|computer|machine)"
    r"|(?:my|the|this) (?:mac|laptop|computer|machine) (?:is|stays)(?: only)? (?:on|open|awake))$"
)
_OTHER_LEAD = re.compile(
    r"^(?:(?:let|show|display|list|send|email|notify|remind|support|allow|enable|offer|keep|hide|"
    r"open|close|charge|book|store|save|sync|back up|schedule|play|turn|switch|leave|tell|ask|"
    r"explain|describe|what|why|how|who|when|where|if|it|this|that|he|she|they|we|i|users?|people|"
    r"customers?|run)\b"
    r"|(?:the|my|our|an?|these|those|some|every|each)(?: [\w-]+){1,4}? (?:is|are|was|were|should|"
    r"must|needs?|has|have|can|will|would|does|do|don't|doesn't|breaks?|crash(?:es)?|fails?|stops?|"
    r"runs?|goes|dies|hangs?|loses|drops|restarts?|resets?|disappears?|expires?|slows?)\b)"
)
_AFTER_NIGHT = re.compile(
    r"\s*(?:$|[.,;:!?)\]]|[-–—]\s|(?:tonight|at the latest|"
    r"until|till?|and|or|so|then|please|if|while|when|with|without|"
    r"using|but|because|even|no matter|thanks?|cheers|again|now|unless|not|i|we|you|it|on|in|via|"
    r"like|max|only|sharp|rather|instead|starting|as (?:long|much|many|a)|at (?:most|least)|up to|"
    rf"for (?:me|us|up to|at|as|about|around|the next|an? |\d+|{'|'.join(controls.NUMBERS)})|"
    rf"to {_MENDS})\b)"
)
# "Not overnight" and "it must not run overnight". "Don't stop until morning" is the opposite.
_NOT_THEN = re.compile(
    r"^(?:(?:please|but|and|so|just|it|this|that|you|they|we|i|the run) )*"
    r"(?:(?:do|does|should|must|need|can|may|will)(?:n't| not)|not|never|no need to|without|rather "
    r"than|instead of)(?! (?:stop|give up|quit|pause|rest)\b)(?=$| )"
)


def _whole_project(words: str) -> bool:
    """Whether some clause asks for the whole project to work, or for its tests to pass."""
    good = rf"(?:{_GOOD}|green|fixed|sorted|built)"
    whole = re.compile(
        rf"^(?:(?:make|get|have|see|want|i (?:want|need)|we need|ensure)(?: sure)? )?(?:that )?"
        rf"(?:{_PRONOUN}|{_WHOLE}|(?:(?:all|every|each|the|my|our|single|of) )*{_SUITE})"
        rf"{_LINK} {good}$"
    )
    for clause in re.split(r"[;,.!?]\s*| (?:then|and|but) ", words):
        said = _objective(REQUEST_PREFIX.sub("", clause.strip()))
        if (
            OUTCOME.match(said)
            or whole.match(said)
            or any(rule.search(said) for rule in (_SUITE_PASSES, _MEND_SUITE, _MEND_ALL))
        ):
            return True
    return False


def _pieces(before: str) -> list[str]:
    """The clause that a phrase ends, first alone and then with more of its sentence."""
    sentence = re.split(r"[.!?;:](?:\s+|$)|[()]", before)[-1]
    parts = [part.strip() for part in re.split(r",\s*| (?:and|but|then|or) ", sentence)]
    # In a long list the last few clauses decide, or else the whole sentence.
    starts = [*range(len(parts) - 1, max(len(parts) - 9, 0), -1), 0]
    return [" and ".join(parts[start:]).strip() for start in starts]


def _besides(clause: str) -> str:
    """The clause without another night phrase at either end, as in "tonight you can work"."""
    return re.sub(rf"^(?:{_NIGHT.pattern})[, ]+|[, ]+(?:{_NIGHT.pattern})$", "", clause).strip()


def _asks_for_night(rest: str) -> bool:
    """Whether another sentence puts work at night, so that "let it run" is about the agents."""
    said = [REQUEST_PREFIX.sub("", one.strip(" ,")) for one in re.split(r"[.!?;]\s+", rest)]
    return any(_NIGHT.search(one) and _AT_WORK.match(_objective(one)) for one in said)


def _works_then(before: str, after: str, phrase: str, rest: str) -> bool:
    """Whether one night phrase says when the agents work."""
    if not _AFTER_NIGHT.match(after):
        opens = _pieces(before)[0] == "" and _AT_WORK.match(REQUEST_PREFIX.sub("", after.strip()))
        return bool(opens)
    for piece in _pieces(before):
        said = _SUGGESTION.sub("", REQUEST_PREFIX.sub("", piece + " ").strip())
        both = _LETS_AGENTS.match(said)  # "have Codex and Claude work on this"
        lead = _besides(said[both.end() :] if both else _objective(said).strip())
        if may := _MAY.match(lead) or _LETS_AGENTS.match(lead):
            lead = lead[may.end() :]
        if not lead or lead in ("please", "make that", "then"):
            # It opens the sentence. "Overnight, the server crashes" reports a fault.
            told = _besides(REQUEST_PREFIX.sub("", after.strip(" ,:")))
            told = re.sub(r"^(?:we|i|you) (?:need|want|have|should|must|can)(?: to)? ", "", told)
            alone = re.match(r"(?:please|thanks?)?\W*(?:$|[.!?])", told)
            if _AT_WORK.match(told) or alone:
                return True
            if piece or _OTHER_LEAD.match(told):
                return False
            continue  # "Fix the tests, until 11pm at most" has its verb in the clause before
        if _READY_FOR.search(lead):
            return _whole_project(re.sub(r" for$", "", lead))
        if phrase.startswith(("until", "til")) and _TIME_LEFT.match(lead):
            return True
        if _NAMED.search(lead) and not _GOES_ON.search(lead):
            return False
        if _GIVEN.match(lead):
            return True
        if _LET_IT.match(lead):
            return not rest or _whole_project(rest) or _asks_for_night(rest)
        if _IT_SHOULD.match(lead):
            return _whole_project(rest) or _asks_for_night(rest)
        if phrase.startswith(("over", "all night")) and _HAPPENS_THEN.search(lead):
            return False
        if clause := _CLAUSE.search(lead):
            return bool(_AT_WORK.match(lead)) and bool(
                _STILL_BAD.search(clause["said"]) or _whole_project(clause["said"].strip())
            )
        if OUTCOME.match(lead) or _whole_project(lead) or _WANTS_DONE.match(lead):
            return True
        if _AT_WORK.match(lead):
            to_do = _TO_DO.search(lead)
            return not (
                (to_do and not re.match(rf"{_MENDS}\b", to_do["verb"]))
                or _BEHAVES_SO.match(lead)
                or (phrase.startswith("over") and _NIGHT_THING.match(lead))
                or (phrase.startswith(("until", "til")) and _UNTIL_THING.match(lead))
            )
        if _OTHER_LEAD.match(lead):
            return False
    return False


def _nights(words: str, when: re.Pattern[str] = _NIGHT) -> list[tuple[int, int]]:
    """Where a paragraph tells the agents to work through the night, or ``when`` else."""
    said = _QUOTED.sub(lambda quoted: " " * len(quoted[0]), words)
    found = [match.span() for match in _NIGHT_RUN.finditer(said)] if when is _NIGHT else []
    for match in islice(when.finditer(said), 30):  # more of them are data, not a request
        if any(start <= match.start() < end for start, end in found):
            continue
        before, after = said[: match.start()], said[match.end() :]
        rest = re.sub(r"[^.!?;]*$", "", before) + re.sub(r"^[^.!?;]*", "", after)
        rest += " , " + " , ".join(_pieces(before)[1:])
        # "Do not push anything tonight" asks for nothing, and it does not forbid the night. A
        # limit such as "don't spend more than $10 overnight" is part of the request before it.
        ban = _refused(before.rstrip())
        asked = ban is None or bool(re.match(r"\w+ (?:any )?(?:more than|over|above)\b", ban))
        if asked and _works_then(before.rstrip(), after, match[0], rest.strip(" ,.!?;")):
            found.append(match.span())
    return sorted(found)


def _by_day(words: str) -> str:
    """The same request without the phrases that only say when to work."""
    for start, end in reversed(_nights(words)):
        kept = re.sub(r"\b(?:ready|working|done) for $", lambda m: m[0][:-4], words[:start])
        after = words[end:]
        if not kept.strip():  # "an overnight run that fixes the tests"
            after = _RELATIVE_VERB.sub(r"\1\2", after.lstrip())
        words = kept + after
    return words


# What a "not" has to be about to keep the agents from working at night. "Don't wake me before
# 7am" and "don't spend more than $10 overnight" are wishes for the night itself.
_OWN_WORK = re.compile(
    r"(?:(?:a|agents?|all|an|and|any|anything|at|attempt|awake|be|being|both|bother(?:ing)?|"
    r"build(?:ing)?|busy|by|computer|laptop|let(?:ting)? (?:claude|codex)|mac|machine|swarm|team|"
    r"carry|(?:change|touch) (?:it|this|that|them|anything)|continue|do|doing|done|ever|"
    r"everything|finish(?:ing)?|fix(?:ing)?|for|get|getting|go|going|have|having|in|into|it|its|"
    r"job|just|keep(?:ing)?|launch|leav(?:e|ing)|"
    r"let(?:ting)?|like|make|making|mode|my|need(?:ed)?|of|off|on|only|or|our|plan|please|project|"
    r"run(?:s|ning)?|schedule|session|spend|start(?:ed|ing)?|suite|supervision|switch|take|taking|"
    r"task|test(?:s|ing)?|that|the|them|these|this|those|through|to|try(?:ing)?|turn|"
    r"us(?:e|ing)|want(?:ing)?|we|with|work(?:s|ing)?|you)\b[^\w']*)*"
)


def _refused(before: str) -> str | None:
    """What a "not" or "without" is about if it reaches the phrase that follows, else None.

    A new clause stops it.
    """
    sentence = re.split(r"[.!?;:](?:\s+|$)|[()]", before)[-1]
    parts = (part.strip() for part in re.split(r",\s*| (?:and|but|then) ", sentence))
    *rest, last = [part for part in parts if part] or [""]
    if re.match(r"(?:\w+ )?or\b", last):  # "Do not build, test or deploy" denies all three
        while rest and re.fullmatch(r"\w+", rest[-1]):
            rest.pop()
        last = rest[-1] if rest else last
    # "Do not, under any circumstances, run this" has its verb in a later clause.
    alone = any(_NOT_THEN.fullmatch(part) for part in rest)
    found = _NOT_THEN.match(last)
    if not alone and not found:
        return None
    return (last[found.end() :] if found else last).strip()


def not_overnight(text: str) -> bool:
    """Whether he says that the agents must not work through the night."""
    for part in _PARAGRAPH.split(text):
        words = _QUOTED.sub("", _spelled(part))
        for match in islice(_NIGHT.finditer(words), 30):
            said = _refused(words[: match.start()].rstrip())
            if said is None or not _OWN_WORK.fullmatch(said):
                continue
            # "I don't need it until 9am" gives the night more time.
            patient = match[0].startswith(("until", "til", "before", "by"))
            if not (patient and re.search(r"\b(?:have|like|need|want)\b", said)):
                return True
    return False


def overnight(text: str) -> bool:
    """Whether a request asks the agents to work through the night."""
    parts = [_spelled(part) for part in _PARAGRAPH.split(text)]
    if any(_nights(part) for part in parts[1:]):
        return not not_overnight(parts[-1])  # his last word on it counts
    return bool(_nights(parts[0])) and not not_overnight(text)


# "Stop at 5am" and "it must be ready by 6:30 am". "New orders stop at 5pm" is about the project,
# and so are "it should end at 11pm" after "fix the banner" and "ready by 6am every day".
_MUST = r"(?:'d| would)? (?:must|should|has to|have to|needs? to|wants? to|like to) "
_MODAL = rf"(?:{_MUST}|(?:'d| would)? (?:(?:can|may|want it to|like it to) )?)"
_ANY_CLOCK = re.sub(r"\?P<\w+>", "", _CLOCK)
# "06:00" and "23:30" need no am or pm. "11:30" could be either, so it sets nothing.
_ITS_TIME = (
    rf"(?:(?:0\d|1[3-9]|2[0-3]):\d\d(?! ?[ap]\.?m)\b|{_ANY_CLOCK}(?:am|pm|a\.m|p\.m))"
    r"(?!\S* (?:every|each|daily|a day|on (?:\w+days|weekends))\b)"
)
# Only "06:00" and "5am".
_MORNING_TIME = _ITS_TIME.replace("|1[3-9]|2[0-3]", "").replace("(?:am|pm|a\\.m|p\\.m)", "a\\.?m")
_ENDS_AT = re.compile(
    r"(?:^|[.,;:!?(]\s+|\b(?:and|then|but) )(?:(?:please|just|and|then|but) )*"
    rf"(?:(?:(?:(?:you|the (?:run|agents?|work)){_MODAL}|(?:i|we){_MUST}"
    r"|(?:i|we)(?:'d| would)? (?:want|need|like) (?:it|you|them|the (?:run|agents?|work)) to )?"
    r"(?:stop|finish|end|wrap up)"
    rf"|(?:(?:it|this|that|you|they|everything|the (?:run|agents?|work)|i|we){_MODAL})?"
    r"(?:be (?:ready|done|finished|back)"
    r"|(?:have|get) (?:it|this|that|everything|the work) (?:ready|done|finished|working))) "
    rf"(?:at|by|before|around) {_ITS_TIME}"
    # "It" can be the project, which closes at 11pm. A night that ends in the morning is safe.
    rf"|(?:it|this|that){_MODAL}(?:stop|finish|end|be over) "
    rf"(?:at|by|before|around) {_MORNING_TIME})"
)
# "Until 10pm" and "until 06:00", which say when to stop but not that it is a night.
_UNTIL_CLOCK = re.compile(rf"\b(?:until|till?) (?:midnight|{_ITS_TIME})(?!\w)")


def _of_the_run(words: str, ends: re.Match[str]) -> bool:
    """Whether an end belongs to the run. "Shifts start at 9am and stop at 5pm" is the project."""
    if not re.match(r"[,(]|(?:and|then|but)\b", ends[0]) or re.search(
        r"\b(?:you|the (?:run|agents?|work)|i|we)\b", ends[0]
    ):
        return True
    clause = REQUEST_PREFIX.sub("", _pieces(words[: ends.start()])[0])
    return bool(_AT_WORK.match(_objective(clause)))


def minutes_until(text: str, now: datetime | None = None) -> int | None:
    """Minutes until the clock time that he names as the end of the run, if he names one."""
    now = now or datetime.now().astimezone()
    phrases = []
    for part in _PARAGRAPH.split(text):
        words = _spelled(part)
        phrases += [words[start:end] for start, end in _nights(words)]
        phrases += [words[start:end] for start, end in _nights(words, _UNTIL_CLOCK)]
        phrases += [found[0] for found in _ENDS_AT.finditer(words) if _of_the_run(words, found)]
    for phrase in phrases:
        hour = minute = 0
        if "midnight" not in phrase:
            clock = re.search(_CLOCK + r"(?P<half>\w?)", phrase)
            if not clock or int(clock["hour"]) > 23 or int(clock["minute"] or 0) > 59:
                continue
            hour, minute = int(clock["hour"]), int(clock["minute"] or 0)
            if clock["half"] or not clock["minute"]:  # else "06:00", which needs no half
                if not 1 <= hour <= 12:
                    continue
                hour = hour % 12 + 12 * (clock["half"] == "p")
        end = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        end += timedelta(days=end <= now)
        return max(1, int((end - now).total_seconds() // 60))
    return None


def new_end(text: str) -> int | None:
    """Minutes until the end that a message sets for an overnight plan, if it is about that."""
    words = _spelled(text).strip(" .!")
    only = _ENDS_AT.match(words) or _UNTIL_CLOCK.match(words)
    rest = words[only.end() :] if only else "more"
    alone = re.fullmatch(r"\W*(?:please|tomorrow|(?:in the|tomorrow) morning)?", rest)
    return minutes_until(text) if alone or overnight(text) else None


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
_BRANCH = r"(?![\w./-]*\w\.[a-z]{1,5}(?:$|[\s,;!?]))[\w./-]+"  # styles/theme.css is a file
_REPOSITORY_ACTION = re.compile(
    rf"^(?:merge {_MERGE_ITEMS}{_MERGE_END}|(?:get|have) {_MERGE_ITEMS} merged\b"
    rf"|merge (?:{_BRANCH} )?(?:into|to) {_BRANCH}{_MERGE_END}"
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
        rf"(?=(?:origin|upstream|feature|feat|fix|bugfix|hotfix|release|chore)/){_BRANCH}|"
        r"(?!(?:this|current|same|checked-out) )[\w./-]+ branch)"
        r"(?=$|[.,;!?](?!\w)| (?:then|and|before|after|please|now|with)\b)",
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


# "Fetch the weather and show it on the home page" is one job for the app, not a question. "Read
# the code and list the endpoints" is one.
_STEP = re.compile(
    r"^(?!(?:in|on|at|for|from|with|to|of|about|by|using|after|before|if|when|as|like)\b)"
    r"\w+ (?:(?:up|for|out|in) )?(?:the|an?|all|any|every|each|my|our|this|that|these|those)\b"
)
_SHOWS = re.compile(r"^(?:show|display|list) (?!(?:me|us|what|why|how|which|where|who)\b)")
_PLACES = re.compile(
    r"^(?:show|display|list) (?:it|them) (?:on|in|at|under|below|above|beside|next to|to the)\b"
)


def goal(text: str) -> str:
    """Recognise task clauses even when a provider or limit is named first."""
    inspection = step = ""
    for request in _requests(text):
        if _OPENER.match(request) and not request.startswith("do not "):
            return request
        if MODIFY_VERB.match(request) or controls.limit_edit(request):
            continue
        before = step or inspection
        if before and (
            _PLACES.match(request)
            or (step and not _ABOUT_CODE.search(step) and _SHOWS.match(request))
            or (step and not _ABOUT_CODE.search(step) and _BEHAVES.match(request))
        ):
            inspection = ""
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
        elif _STEP.match(request):
            step = request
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
    r"(?:(?:do|does|did|will|can)(?:n't| not)|won't|cannot) "
    r"(?:work|run|start|pass|open|load|build|compile))"
)
# "The code" and "my homework" mean the project as much as "the app" does.
_CODE = (
    r"(?:the|this|that|our|my|these) (?:whole |entire )?(?:code|program|script|game|library|"
    r"package|pipeline|notebook|thing|homework|assignment|coursework|exercises)"
)
_WHOLE = (
    rf"(?:everything|anything|nothing|things|(?:the )?rest(?: of (?:it|this|{_APP}|{_CODE}))?|"
    rf"the whole thing|all of (?:it|this)|{_CODE}|{_APP})"
)
_PRONOUN = r"(?:it|this|that|them|these|those)"
# Nothing more is named. In "fix the app icon" and "make the site work offline" something is.
_ENDS = (
    r"(?=$|[.!?,;:)]| (?:so|and|or|until|by|before|please|now|again|today|tonight|tomorrow|"
    r"overnight|properly|correctly|reliably|cleanly|fully|completely|first|"
    r"for (?:me|now|good|real)|with|using|if|because|as|like|the way|that|which|"
    r"without (?:any )?(?:errors?|crash\w*|problems?|issues?|warnings?|fail\w*|bugs|breaking)|"
    r"in this|in the|on (?:my|this)|locally|end to end|up|out|off|all|together|"
    r"at (?:all|last)|to make|to get)\b)"
)
_LINK = (
    r"(?: (?:all|actually|really|properly|just|fully|finally|completely|still|even|should|must|"
    r"will|can|to|be|is|are|gets?|into|in|a|an|the|point|state|where|i|we|you|that))*"
)
_SUITE = r"(?:tests?|checks?|suites?|ci|pytest|(?<=the )build)"
_SUITE_PASSES = re.compile(
    rf"\b{_SUITE}(?: [\w-]+){{0,4}}? (?:(?:pass(?:es|ing)?|green|succeed|work(?:ing)?|happy|"
    rf"stop failing)\b|(?:run|ok|okay)\b{_ENDS})"
)
# "Add a health check that passes" names a new thing.
_NEW_CHECK = re.compile(rf"\b(?:an?|another|new) (?:[\w-]+ ){{0,3}}{_SUITE}\b")
_SUITE_FAILS = re.compile(
    rf"\b(?:{_BAD}(?: [\w-]+){{0,3}}? {_SUITE}|{_SUITE}(?: [\w-]+){{0,3}}? {_BAD})\b"
)
_MEND = (
    r"(?:fix|repair|resolve|finish|complete|sort(?: out)?|solve|implement|clean(?: up)?|build|"
    r"work through|go through|deal with|address|correct|debug|patch|tackle|do|fill(?: in)?)"
)
_AFTER_PRONOUN = (
    r"(?=$|[.!?,;:]| (?:up|out|off|all|together|now|today|tonight|overnight|properly|please|by|"
    r"for|so|until|with|using|in|on|at|completely)\b)"
)
_MEND_ALL = re.compile(
    rf"\b{_MEND}(?: (?:all|out|up|through|the|these|those|any|every|my|our|of))*"
    rf" (?:{_WHOLE}{_ENDS}|what(?:ever)? (?:is |are )?(?:{_BAD}|wrong|breaks)\b"
    rf"|{_BAD}(?: (?!(?:when|if|on|in|at|as|after|before|while|for|to)\b)[\w-]+){{0,2}}? "
    r"(?:\w+s|work|code|functionality)\b|(?:bugs|errors|issues|"
    r"problems|failures|todos|stubs|placeholders|gaps|blanks)\b)"
)
_MEND_SUITE = re.compile(
    r"\b(?:fix|repair|sort(?: out)?|solve|debug|correct)(?: (?:all|the|these|those|my|our|every|of|"
    rf"unit|integration|test))* {_SUITE}{_ENDS}"
)
# Work on the code itself that names no feature: what is missing or broken in it, or a change
# to all of it until it works.
_UNFINISHED = (
    rf"(?:{_BAD}|placeholder|stubbed|empty) (?:code|functions?|methods?|parts?|pieces?|bits?|"
    r"modules?|files?|classes|functionality|implementations?|stuff|things)"
    rf"|(?:parts?|bits?|functions?|code) (?:that|which) (?:is |are )?(?:still )?{_BAD}"
    r"|stubs|todos|placeholders|gaps|blanks"
)
_GAPS = re.compile(
    r"^(?:write|add|create|make|rewrite|replace|update|change|finish off)"
    r"(?: (?:in|all|any|the|these|those|my|our|of))*"
    rf" (?:{_UNFINISHED}|what(?:ever)? (?:\w+ )?(?:is |are )?(?:still )?(?:{_BAD}|needed|necessary)"
    rf"|(?:the )?rest of (?:it|this|{_APP}|{_CODE}))\b"
    rf"|^write {_CODE}(?: for (?:it|this|me))?{_ENDS}"
)
_BUGS = re.compile(
    r"^(?:remove|delete|make|get rid of)(?: (?:all|any|the|these|those|my|our|of))* "
    rf"(?:bugs|errors|issues|problems|failures|{_BAD} {_SUITE})"
    rf"(?:{_ENDS}| (?:go away|disappear|stop)\b)"
)
_UNTIL_IT_WORKS = re.compile(
    rf"\b(?:so(?: that)?|until|to (?:make|get)) (?:{_PRONOUN}|{_WHOLE}){_LINK} {_GOOD}\b"
)
_ALL_OF_IT = re.compile(
    rf"^\w+(?: up)? (?:{_WHOLE}|{_PRONOUN}|code|whatever|what (?:you|we|i|is|it))\b"
)
_WORKING_COPY = re.compile(
    r"^(?:make|create|build|write) (?:me )?(?:something that works|(?:an?|the) (?:working|running|"
    r"finished|complete) (?:version|copy|app|demo|prototype|project))\b"
)
_MEND_IT = re.compile(rf"\b{_MEND} {_PRONOUN}{_AFTER_PRONOUN}")
_OTHER_WORK = re.compile(
    r"^(?:add|change|convert|create|delete|display|document|edit|extend|improve|integrate|make|"
    r"migrate|modify|move|optimi[sz]e|port|redesign|refactor|remove|rename|replace|restyle|"
    r"rewrite|show|style|support|translate|update|upgrade|wire|write)\b"
    r"|^(?:build|implement) (?:an?|another|new) "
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


_GO_ON = re.compile(
    rf"^(?:work|go|run|continue|carry on|try|do (?:as much as|what|all) you can|"
    rf"(?:keep|crack|press|push) (?:going|working|at it|trying|on))"
    rf"(?: on)?(?: (?:{_PRONOUN}|{_WHOLE}))?{_ENDS}"
)


def failure_scope(text: str) -> str:
    """Which failures at the start belong to a request for work: all, related or none.

    ``all`` needs a working, tested or finished project. ``related`` repairs or finishes one
    thing, so a failure counts once the work starts to clear them. ``none`` is other work, or
    a request that leaves old failures alone. A pronoun refers to the clause before it.
    """
    words = _words(text)
    red = _SUITE_FAILS.search(words)
    night = overnight(text)
    if _LEAVE_FAILURES.search(words) or (red and _LEAVE_THEM.search(words, red.start())):
        return "none"
    left_alone = red and _LEFT_ALONE.search(words, red.start())
    found: list[str] = []
    last = "all"
    for clause in _requests(text):
        request = re.sub(r"\b(it|that|what|whatever|everything|nothing)'?s\b", r"\1 is", clause)
        request, sure = re.subn(r"^make (?:sure|certain) (?:that )?", "", request)
        other = _OTHER_WORK.match(request)
        if other and re.match(rf"^\w+ {_PRONOUN}{_LINK}(?: |$)", request):
            other = None  # "make it work" and "change this until it runs" name no new thing
        pronoun = re.search(rf"\b{_PRONOUN}{_LINK} (?:{_GOOD}|{_BAD})\b", request)
        passes = _SUITE_PASSES.search(request)
        if (
            passes
            and other
            and (
                _DESCRIBED.search(request[: passes.start()])
                or _NEW_CHECK.search(request[: passes.end()])
            )
        ):
            passes = None
        fails = not other and _SUITE_FAILS.search(request)
        if fails and left_alone and not re.search(rf"\b{_MEND}\b", request):
            continue  # a remark about failures that he wants left alone
        if (
            passes
            or fails
            or _MEND_SUITE.search(request)
            or re.search(rf"\b(?:everything|the rest){_LINK} (?:{_GOOD}|{_BAD})\b", request)
        ):
            scope = "related" if _FILE.search(request) and not (passes or fails) else "all"
        elif not other and (pronoun or _MEND_IT.search(request)):
            scope = last
        elif (
            OUTCOME.match(request)
            or _GAPS.match(request)
            or _BUGS.match(request)
            or _WORKING_COPY.match(request)
            or (_UNTIL_IT_WORKS.search(request) and _ALL_OF_IT.match(request))
            or (
                (not other or request.startswith("make "))
                and (
                    _MEND_ALL.search(request)
                    or re.search(rf"\b{_WHOLE}{_LINK} (?:{_GOOD}{_ENDS}|{_BAD}\b)", request)
                )
            )
        ):
            scope = "related" if _FILE.search(request) else "all"  # one file is not the project
        elif re.match(rf"^make .*?\b(?:work|run|start|pass|load|build|compile){_ENDS}", request):
            scope = "related"  # "make the login page work" repairs one thing
        elif night and _GO_ON.match(request):
            scope = "all"  # "work on this until morning" names no single thing
        elif other or sure:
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


# "What about a captcha?", "with Google login too?" and "a bit bigger maybe?" add to a plan.
_ASKS_WITH = (
    r"^(?:what(?! (?:about|if)\b)|why(?! not\b)|how(?! about\b)|where|who|whose|which|when)"
)
_CLEARLY_ASKS = re.compile(
    rf"{_ASKS_WITH}(?:'s|'re)?(?: (?!(?:i|we|you|he|she|it|they|the|this|that)\b)[\w-]+){{0,2}}? "
    r"(?:is|are|was|were|does|do|did|can|could|should|will|would|has|have)\b"
    # "Explain the rules under the password box" describes the page. "Explain how it works" asks.
    r"|^(?:show|tell|walk|talk|help|remind) (?:me|us)\b"
    r"|^(?:explain|describe) (?:to me )?"
    r"(?:how|why|what|which|where|who|when|if|whether|it|this|that)\b"
)


def clear_question(text: str) -> bool:
    """Whether a message can only be a question or a ban on edits, so it may replace a plan."""
    words = _words(text)
    request = goal(text) or REQUEST_PREFIX.sub("", words)
    asks = _CLEARLY_ASKS.match(request)
    asks = asks or (re.match(rf"{_ASKS_WITH}\b", request) if _asks(words) else None)
    return bool(NO_WRITES.search(words) or (asks and not _DOCUMENT.search(request)))


# "Thanks, now do number 3" starts new work. "Thanks, that helps" does not.
_THANKS = re.compile(
    r"^(?:(?:ok(?:ay)?|great|good|nice|thanks|thank you|cheers|interesting|got it)[,.!]* )+"
)
_STARTS = re.compile(
    r"^(?:do|start|begin|tackle|sort|try|take|use|let's|go with|get started|carry on)\b(?!')"
)


def continues(text: str) -> bool:
    """Whether a message that is not clearly work goes on with the answer above it.

    "Option 3" and "in plain English please" do. After "go ahead" more text would not help.
    """
    words = _words(text)
    if _GO_AHEAD.fullmatch(words) or re.search(r"\b(?:broken|n't work|not work\w*)\b", words):
        return False
    rest = _SUGGESTION.sub("", REQUEST_PREFIX.sub("", _THANKS.sub("", words)))
    if _STARTS.match(rest) or (not _REPLY.search(rest) and _instructs(rest)):
        return False
    if any(_instructs(part) for part in re.split(r"(?<=[.!?;:,])\s+", words)[1:]):
        return bool(re.search(r"\b(?:too long|not that one|tell me more)\b", words))
    return len(words.split()) < 4 or bool(_REPLY.search(rest))


_THEIRS = re.compile(
    r"\b(?:users?|people|customers?|visitors?|players?|members?|guests?|admins?|nobody|no one|"
    r"everyone|someone|they|he|she|(?<!can )(?<!could )you|it|(?:the|my|our|a) \w+)"
    r"(?: (?!and\b|to\b)[\w']+){0,3} $"
)


# "I want to see which notes are new" and "I'd like to know when someone books" are about the app.
_SEES = re.compile(r"see (?:which|who|when|how many)\b|know when (?:some\w*|an?|people|users)\b")


def _wonders(words: str) -> bool:
    """Whether he wants to know something. "People don't know where to click" reports a fault."""
    found = _ASKING.search(words)
    if not found or _THEIRS.search(words[: found.start()]) or _SEES.match(words[found.start() :]):
        return False
    hedge = re.search(r"\bbut (?!why\b|how\b|what\b|can\b|could\b)", words[found.end() :])
    return not hedge or _asks(words)


def _asks(words: str) -> bool:
    """Whether a question mark ends a real question, not "can you ...?" or a web address."""
    return any(
        re.search(r"\?[)\"'?!]*$", sentence)
        and not re.search(r"\b(?:(?:can|could|would|will) you|you (?:can|could))\b", sentence)
        for sentence in re.split(r"(?<=[.!?])\s+", words)
    )


def _instructs(sentence: str) -> bool:
    """Whether a sentence tells the agents to change the project. "Keep it short" does not."""
    said = re.sub(
        r"^(?:if (?:not|so|(?:it|there) \S+(?: one| any)?)|otherwise|either way|any ?way|"
        r"regardless|in any case|whatever it is|"
        r"if [^,.?]{1,40}?(?=,? (?:(?:please|just|then) )*(?:do|go|add|fix|use|write)\b)),? ",
        "",
        sentence,
    )
    if _STATES.match(said):
        return True
    said = _objective(REQUEST_PREFIX.sub("", said))
    if NO_WRITES.search(said) or _ABOUT_ANSWER.match(said) or _QUESTION.match(said):
        return False
    rules = (_CHANGE, OUTCOME, _MEND_THEN, _TELLS, _SUGGESTION, _WISH)
    return any(rule.match(said) for rule in rules) or bool(re.match(r"^use \w", said))


_SHORT_QUESTION = re.compile(
    r"^(?:(?:the|your|any) )?(?:(?:best|easiest|quickest|right) way to|differences? between|"
    r"(?:opinions?|thoughts) on|worth|safe to|everything (?:ok|okay|fine|good))\b"
)
_COMPLAINS = re.compile(
    r"\b(?:(?!(?:what|which|why|who|how|where)\b)\w+ (?:is|are) (?:\w+ )?"
    r"(?:wrong|broken|a mess|ugly|annoying)|"
    r"it's (?:\w+ )?(?:wrong|broken|a mess|ugly|annoying)|(?:can't|cannot|couldn't) (?:find|see)|"
    r"(?:don't|do not) (?:want|like) (?:it|this|that|them)|nobody (?:likes|wants|uses)|there's no|"
    r"(?:looks|would be|works) (?:\w+ )?(?:better|nicer)|would be good|i asked for)\b"
)


def _asks_for_work(words: str, lead: str) -> bool:
    """A question that also asks for work, such as "can we finish this?" or "what broke? Fix it."

    The answer alone would not do what it asks, and the work alone might not be wanted.
    """
    if lead.startswith("how about "):
        return True
    if suggestion := _SUGGESTION.match(lead):
        return action(lead[suggestion.end() :].rstrip(" ?"), "") != "answer"
    first, *rest = re.split(r"(?<=[.!?;:])\s+", words)
    if any(_instructs(sentence) for sentence in rest):
        return True
    if any(_MEND_THEN.match(clause) for sentence in rest for clause in _requests(sentence)[1:]):
        return True
    parts = re.split(r"(?<=[.!?;:,])\s+", words)
    said = [part for part in parts if not part.endswith("?")] if len(parts) > 1 else []
    if any(_COMPLAINS.search(part) for part in said) and not NO_WRITES.search(words):
        return True  # "Where is the logout button? I can't find it anywhere."
    if rest and _STATES.match(first):
        return True  # "I want a dark mode. How hard would that be?"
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
    if question and lead.startswith("do ") and not _asks(words) and not _DO_ASKS.match(lead):
        question = False
    edits = _CHANGE.match(request) or (repo and re.match(r"^(?:write|redesign|style)\b", request))
    works = bool(_CHANGE.match(request) or OUTCOME.match(request))
    inquiry = question or bool(_QUESTION.match(request))
    embedded = bool(_EMBEDDED.search(words))
    asking = inquiry or embedded or _wonders(words)
    app_rule = bool(_APP_RULE.match(lead)) and not _ABOUT_CODE.search(lead)
    describes = app_rule or bool(_BEHAVES.match(lead) or _ONLY_SHOW.match(words))
    describes |= not inquiry and bool(_REQUIRES.match(lead))
    night = overnight(text)
    if describes and not (works or embedded or "?" in words):
        # It says what the app should do, although it may sound like a question.
        return "change" if night else ""
    if question and _SOLVE_WORK.match(lead) and night:
        return "change"
    if question and (
        _SOLVE_WORK.match(lead) or _WISH.match(lead) or (repo and _NO_SUM.match(lead))
    ):
        return ""
    if _REPORTS_ON.match(lead):
        return ""
    asks_too = inquiry or _OPENER.match(request) or (not works and (asking or "?" in words))
    if asks_too and _asks_for_work(words, lead):
        return ""
    if question:
        return "answer"
    # "Disable the button when there are no changes" bans nothing.
    ban = NO_WRITES.search(words)
    if ban and not re.search(r"\b(?:there (?:are|is)|ha(?:s|ve|d)|as|be) $", words[: ban.start()]):
        # "Add tests, no code changes" and "make the page read-only" can mean either. "Fix it,
        # read-only" and "plan only" cannot.
        thing = edits and not re.match(rf"^\w+ (?:{_PRONOUN}|nothing|no)\b", request)
        mode = re.search(r"(?<!read-)(?<!read )\bonly\b|\b(?:just|yet|at all|coding)\b", ban[0])
        return "" if thing and not mode and not _QUESTION.match(request) else "answer"
    if _QUESTION.match(request):
        # A summary can be the answer, or a file that he wants in the project.
        written = re.match(r"^(?:create|make|draft|write|prepare)\b", request)
        return "" if written and (app_rule or _DOCUMENT.search(request)) else "answer"
    opens = _OPENER.match(request) and (not request.startswith("do ") or _DO_ASKS.match(request))
    if (request != lead and opens) or re.match(r"^add \d+ (?:and|to) \d+\b", lead):
        return "answer"
    if works:
        return "change"
    if re.match(r"^(?:don't|do not|never)\b", request):
        # "Do not run the tests" asks for nothing. "Don't stop until the tests pass" and "don't
        # show the footer on phones" ask for work.
        nothing = (
            r"^(?:don't|do not|never) (?:do|run|start|launch|execute|code|tell|say|give(?! up))\b"
        )
        return "answer" if re.match(nothing, request) else "change" if night else ""
    if ENGINEERING.search(words) or edits:
        return "change"
    if night:
        return "change"  # nobody asks a question for the whole night
    # A question mark alone, as in "dark mode?", settles nothing. "Safe to delete this?" asks.
    return "answer" if asking or (_asks(words) and _SHORT_QUESTION.match(words)) else ""
