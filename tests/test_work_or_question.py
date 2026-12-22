"""An ordinary message is clearly a question, clearly work, or gets one question back.

A request for work must never turn into a read-only answer without saying so. A plain
question must not cost an extra step. Nothing here may call a provider.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from agent_arena import intent, project_intent, registry
from agent_arena.events import EventLog
from agent_arena.runs import EVENTS_FILE

MODELS = ["codex:gpt-6.3-astra", "claude:fable", "claude:sonnet"]

WORK = [
    "Let's get a useable version of this running.",
    "Get this app up and running and get all branches merged into main and review and merge "
    "all PR's if they are ok to merge.",
    "Run a swarm of agents that gets this repo into a working tested state.",
    "Fix the failing tests.",
    "Make all the tests pass.",
    "Get the app working.",
    "Finish this project.",
    "Make it work",
    "sort out the broken tests please",
    "Can you get this working?",
    "this is broken, fix it",
    "try and fix it",
    "look into this repo and try and fix it",
    "i want this finished by tomorrow",
    "get it to the point where i can demo it",
    "clean this up and make sure it runs",
    "the tests are red, make them green",
    "work through everything thats broken until its done",
    "make this actually usable",
    "can you just make it run",
    "please finish the search feature",
    "implement the missing functions",
    "keep going until everything passes",
    "build whats left and test it",
    "use as many agents as you need and get this done",
    "get codex and claude to finish this together",
    "wire the search into the app",
    "add a login page",
    "refactor the maths module",
    "sort this out overnight",
    "do the next thing on the handoff",
    "continue where the last run stopped",
]
QUESTIONS = [
    "why are the tests failing?",
    "what does this project do?",
    "how do I get this working?",
    "what's left to do?",
    "is this ready to demo?",
    "explain app/maths.py",
    "what would it take to finish this?",
    "which tests are failing and why",
]
# Work that no list of verbs foresees, or that comes in the shape of a question.
UNFORESEEN = [
    "the search page is still broken",
    "it crashes when the cart is empty",
    "can we finish this tonight?",
    "could we add a login page?",
    "why don't you just finish it",
    "how about fixing the search",
    "do the rest",
    "do the tasks in the notes",
    "do what's left",
    "solve the failing tests",
    "what is broken? fix it.",
    "tell me what is wrong and fix it",
    "work out what is left and do it",
    "can you handle the search bug?",
    "i need the search to work",
    "we need a dark mode",
    "tackle the open items in the readme",
    "take this over the finish line",
    "fix it",
    "try again",
    "tidy the parser",
    "dark mode",
]
# Work that reads like a question, a restriction or an inspection at first sight.
MISREAD = [
    "find and fix the bug",
    "can you find and fix all the bugs in the cart",
    "investigate and fix the crash",
    "analyse and improve the performance",
    "fix the cart but don't change anything else",
    "fix the cart without changing anything else",
    "add a login page, don't modify anything else",
    "add a login page and don't touch the project structure",
    "fix the bug, no changes to the tests",
    "add tests, no code changes",
    "what's missing? add it",
    "why isn't there a login page? add one",
    "why is this broken? please fix",
    "why isnt this working fix it",
    "the tests fail. why? fix it please",
    "is there a dark mode? if not add one",
    "why does it crash? stop it crashing",
    "why does it crash? it needs to handle empty carts",
    "what is left to do? do it",
    "work out how to finish this and do it",
    "how do i add dark mode? just do it for me",
    "i don't know how to fix this, please do it for me",
    "i want to know why it fails and get it fixed",
    "explain what is wrong and then fix the cart",
    "why did the tests fail? fix them",
    "what failed? fix it",
    "tell me what failed and fix it",
    "why did the build fail, fix it",
    "create a summary page",
    "create a report page for sales",
    "create an example config file",
    "write a report generator",
    "draft an explanation page for new users",
    "write a summary in docs/summary.md",
    "show the total on the cart page",
    "show an error when the cart is empty",
    "list the items on the home page",
    "calculate the delivery cost when the cart changes",
    "users should see how many items are in the cart",
    "the page should check whether the email is valid",
    "when the cart is empty show a message",
    "review page needs a submit button",
    "do not stop until the tests pass",
    "don't ask me anything just finish it",
    "hunt down the memory leak and kill it",
    "polish the landing page but leave the footer alone",
    "is the readme out of date? update it",
    "who broke the header? put it back",
    "every page needs a back link",
    "tell visitors when the shop is closed",
    "draft a contributing guide in CONTRIBUTING.md",
]
# Work that politeness, a missing apostrophe, a rule for the app or a question in front hides.
EASILY_LOST = [
    "Looks good. Can you do the same for the settings page?",
    "hi, can you centre the title?",
    "The site is slow. Can you speed up the home page?",
    "see if you can fix the failing tests",
    "I was wondering if you could add a dark mode",
    "can u add a dark mode",
    "could we have a dark mode?",
    "are you able to add spanish?",
    "any chance of a print button?",
    "can the logo be bigger",
    "is it possible to add a print button?",
    "find a way to get this working",
    "what i need is a login page",
    "the page /search?q=shoes is blank",
    "can't log in",
    "cant see the button on my phone",
    "won't process the payment",
    "does nothing when i click save",
    "is still broken",
    "must pass the linter",
    "do the settings page and add a back button",
    "do the rest and run the tests",
    "Why are there two save buttons? Drop the second one.",
    "What's with the huge gap at the top? Get rid of it.",
    "Why is it in dollars? I want pounds.",
    "Where is the dark mode? You were supposed to add it.",
    "how hard would it be to add dark mode? if it's easy just do it",
    "i want a dark mode. how hard would that be",
    "Is there a test for the cart? If not write a test.",
    "don't show the footer on mobile",
    "don't let people order more than ten",
    "never log the api key",
    "make the settings page read-only",
    "disable the save button when there are no changes",
    "Add an admin page with a list of orders. It should be read-only.",
    "show prices in pounds instead of dollars",
    "only show published posts",
    "show errors in red",
    "list the newest comments first",
    "suggest similar products under each item",
    "check if the email is valid before sending the form",
    "let me know when stock is low",
    "calculate shipping from the postcode",
    "solve the problem with the login",
    "write an overview of the project in the readme",
    "where it says log in change it to sign in",
    "use the colours from styles/theme.css",
    "copy the steps from .github/workflows/ci.yml",
    "merge header.css into style.css",
]
# Questions without a question mark, or that do not open with a question word.
PLAIN = [
    "do the tests pass",
    "do we have tests for the cart?",
    "do all the tests still pass?",
    "how do I find the bug and fix it?",
    "how would you finish this?",
    "should we add a login page?",
    "can this run on windows?",
    "i want to understand how the cart works",
    "i wonder why the total is wrong",
    "see why the tests fail",
    "check whether the tests cover the cart",
    "can you see why the tests fail?",
    "anything missing before the demo?",
    "the tests fail on my machine, any idea why?",
    "explain the cart and keep it short",
    "what is the best way to finish this and test it?",
    "tell me about the parser",
    "find the bug in the cart",
    "give me a summary",
    "solve x - 1 = 0",
    "don't change anything, just explain the cart",
    "can you give an example?",
    "get a list of the unfinished functions",
    "let's discuss how to finish this",
    "whats left to do",
    "whats broken",
    "wheres the entry point",
    "whys the test failing",
    "did the last run work",
    "has this been tested",
    "was the cart ever finished",
    "have we got tests for the cart",
    "should i use uv",
    "will it run on linux",
    "would this work on windows",
    "so what is this",
    "hey what does this do",
    "ok so how does the cart work",
    "i dont understand the cart",
    "summary please",
    "status of the project",
    "i want an overview",
    "do the docs explain this",
    "what changed? keep it short",
    "explain the cart. add some examples",
    "what happens if we fix it",
    "did the builder fix it",
    "why do the add and remove buttons overlap",
    "list the functions in cart.py",
    "show the failing tests",
    "list the tests that fail when the cart is empty",
    "i need to know why the total is wrong",
    "when does the cache expire",
    "how do i change the theme? is there a setting?",
    "create a list of the failing tests",
    "write a plan for the login page",
    "explain the parser, then the lexer",
    "don't change anything yet, tell me what is wrong",
    "what would you change? make no edits",
    "don't change anything, what's the plan",
    "should prices have two decimals",
    "anything left on the list",
    "have the tests been run",
    "no idea how this works",
    "where does the header get its name from",
    "if i add a page will it break",
    "theres two parsers. which one is used?",
    "What failed? Which one is the worst?",
    "I want to add a login page. Where should I start?",
    "if i rename the file will the tests still pass",
    "how old is this repo",
    "list the endpoints",
    "suggest three improvements",
    "check if the tests pass",
    "only show how to update the parser",
    "Use Claude to explain this.",
    "would sqlite be enough for this",
    "calculate 5% of 300",
    "do not run the tests",
    "read the code and tell me what it does",
    "look at the cart and explain how the discount works",
    "read the code and list the endpoints",
    "can this run in the browser?",
    "can it be used offline?",
    "safe to delete the old folder?",
    "difference between the two parsers?",
]
# Statements and complaints that open or end like a question.
SOUNDS_LIKE_A_QUESTION = [
    "fetch the weather and show it on the home page",
    "save the score and show the top ten",
    "get the prices from the api and show them on the page",
    "group the notes by month and show the total for each",
    "when I change the filter the results are the same",
    "When I click next, the pictures are the wrong size.",
    "no idea what happened but the header is gone",
    "users don't know if their message was sent",
    "Is it the css? Either way, fix it.",
    "dark mode?",
    "bigger text on the about page?",
    "possible to add a print button?",
    "what it needs is a search box",
    "shouldn't it save automatically?",
    "what if the list was sorted by date?",
    "can log in with the wrong password",
    "has a typo on the home page",
    "find a better font for the headings",
    "compare prices side by side on the product page",
    "review stars don't show up",
    "I can't see which notes are new",
    "I'd like to know when someone books a table",
    "Where's the logout button? I can't find it anywhere.",
    "Why is there a popup? Nobody likes it.",
    "The dates are wrong again. Didn't we fix this?",
]


@pytest.fixture
def sample_repo(tmp_path: Path) -> Path:
    path = tmp_path / "shop"
    (path / "tests").mkdir(parents=True)
    (path / "cart.py").write_text("def total(items):\n    raise NotImplementedError\n")
    (path / "tests" / "test_cart.py").write_text(
        "import unittest\n\nfrom cart import total\n\n\nclass T(unittest.TestCase):\n"
        "    def test_total(self):\n        self.assertEqual(total([1, 2]), 3)\n"
    )
    who = ["-c", "user.name=t", "-c", "user.email=t@localhost"]
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], [*who, "commit", "-qm", "base"]):
        subprocess.run(["git", "-C", str(path), *args], check=True)
    return path


@pytest.fixture(autouse=True)
def no_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    def called(*_: Any, **__: Any) -> None:
        raise AssertionError("resolving a message called a provider")

    monkeypatch.setattr(registry, "refresh", called)
    monkeypatch.setattr("agent_arena.flow.run_agent", called)


def read(root: Path, repo: Path | None, text: str, **extra: Any) -> dict[str, Any]:
    draft = {"repo": str(repo or ""), "repo_explicit": bool(repo), "text": ""}
    body = {"text": text, "conversational": True, "models": MODELS, "draft": draft, **extra}
    return intent.resolve(root, body)


def kind(found: dict[str, Any]) -> str:
    if any(node["kind"] == "build" for node in (found.get("spec") or {}).get("nodes", [])):
        return "work"
    if found["intent"] == "clarify":
        return "asks"
    return "answer" if found.get("answer") is True else found["intent"]


def login_plan(root: Path, repo: Path) -> dict[str, Any]:
    """The page's draft while a plan for a login page is open."""
    text = "Add a login page."
    spec = read(root, repo, text)["spec"]
    return {"repo": str(repo), "text": text, "flow": {"mode": "engineering", "spec": spec}}


def choices(found: dict[str, Any]) -> list[str]:
    return [choice.get("reading", "") for choice in found.get("choices", [])]


@pytest.mark.parametrize("text", WORK + UNFORESEEN + MISREAD + EASILY_LOST + SOUNDS_LIKE_A_QUESTION)
def test_work_is_proposed_or_asked_about_but_never_read_only(
    tmp_path: Path, sample_repo: Path, text: str
) -> None:
    found = read(tmp_path, sample_repo, text)
    assert kind(found) in ("work", "asks"), found
    assert not (kind(found) == "asks" and found["mutate_draft"])


@pytest.mark.parametrize("text", QUESTIONS + PLAIN)
def test_a_plain_question_goes_straight_to_a_read_only_answer(
    tmp_path: Path, sample_repo: Path, text: str
) -> None:
    found = read(tmp_path, sample_repo, text)
    assert kind(found) in ("answer", "conversation"), found
    assert "spec" not in found


@pytest.mark.parametrize(
    "text",
    ["Finish this project.", "please finish the search feature", "sort this out overnight"]
    + ["i want this finished by tomorrow", "get codex and claude to finish this together"]
    + ["find and fix the bug", "fix the cart but don't change anything else"]
    + ["create a summary page", "create a report page for sales"]
    + ["Add a gallery that loads the pictures from static/img."],
)
def test_an_ordinary_instruction_needs_no_extra_question(
    tmp_path: Path, sample_repo: Path, text: str
) -> None:
    assert kind(read(tmp_path, sample_repo, text)) == "work"


def test_the_one_question_has_two_answers_and_keeps_the_words(
    tmp_path: Path, sample_repo: Path
) -> None:
    text = "the search page is still broken"
    found = read(tmp_path, sample_repo, text)
    assert kind(found) == "asks" and not found["mutate_draft"]
    assert choices(found) == ["change", "answer"]
    assert sample_repo.name in found["question"]
    change = read(tmp_path, sample_repo, text, reading="change")
    assert kind(change) == "work" and change["spec"]["task"] == text
    answer = read(tmp_path, sample_repo, text, reading="answer")
    assert kind(answer) == "answer" and answer["text"] == text and answer["cwd"]
    # Only his click counts. Any other value is ignored, and explicit limits on writing still hold.
    assert kind(read(tmp_path, sample_repo, text, reading="yes")) == "asks"


def test_no_project_means_nothing_to_change(tmp_path: Path) -> None:
    assert kind(read(tmp_path, None, "the search page is still broken")) == "answer"


def test_an_open_plan_is_refined_without_the_question(tmp_path: Path, sample_repo: Path) -> None:
    draft = login_plan(tmp_path, sample_repo)
    found = read(tmp_path, sample_repo, "with a dark theme", draft=draft)
    assert found["intent"] == "task" and not found.get("answer")
    assert found["text"] == "Add a login page.\n\nwith a dark theme"


@pytest.mark.parametrize(
    "text",
    [
        "also can you centre the title?",
        "looks good, can you put the logo at the top?",
        "looks good. can you also use our colours?",
        "see if you can reuse the old form",
        "i was wondering if we could use google for this",
        "check whether the email exists first",
        "dont show it on mobile",
        "cant be slower than the old one",
        "must pass the linter",
        "any chance of a remember me box?",
        "the redirect goes to /home?from=login",
        "write an overview of it in the readme",
    ],
)
def test_an_addition_joins_the_open_plan_and_never_replaces_it(
    tmp_path: Path, sample_repo: Path, text: str
) -> None:
    draft = login_plan(tmp_path, sample_repo)
    found = read(tmp_path, sample_repo, text, draft=draft)
    assert found["intent"] == "task" and not found.get("answer"), found
    assert found["text"] == f"Add a login page.\n\n{text}"


@pytest.mark.parametrize(
    "text",
    [
        "maybe a captcha?",
        "with google login as well?",
        "it needs a logout button too, right?",
        "what about a remember me box?",
        "a bit bigger maybe?",
        "can use the old form",
        "which means it needs a session",
        "explain the rules under the password box",
    ],
)
def test_an_addition_that_sounds_like_a_question_keeps_the_open_plan(
    tmp_path: Path, sample_repo: Path, text: str
) -> None:
    found = read(tmp_path, sample_repo, text, draft=login_plan(tmp_path, sample_repo))
    assert not found.get("answer"), found
    joined = found.get("text") == f"Add a login page.\n\n{text}"
    assert joined or (choices(found) == ["change", "answer"] and not found["mutate_draft"])


def test_an_open_plan_is_closed_only_by_a_clear_question_or_his_choice(
    tmp_path: Path, sample_repo: Path
) -> None:
    draft = login_plan(tmp_path, sample_repo)
    for text in ("what does app.py do?", "explain how it works", "don't edit anything"):
        assert kind(read(tmp_path, sample_repo, text, draft=draft)) == "answer", text
    text = "check whether the login works"
    asked = read(tmp_path, sample_repo, text, draft=draft)
    assert choices(asked) == ["change", "answer"] and not asked["mutate_draft"]
    assert "An answer closes the plan." in asked["question"]
    assert asked["choices"][0]["label"] == "Add it to the plan"
    added = read(tmp_path, sample_repo, text, draft=draft, reading="change")
    assert added["text"] == f"Add a login page.\n\n{text}" and not added.get("answer")
    assert kind(read(tmp_path, sample_repo, text, draft=draft, reading="answer")) == "answer"


def test_a_pending_question_does_not_swallow_a_request_for_work(
    tmp_path: Path, sample_repo: Path
) -> None:
    draft = {
        "repo": str(sample_repo),
        "text": "What does this project do?",
        "proposal": {"request": {"mode": "ask", "cwd": str(sample_repo)}},
    }
    text = "take this over the finish line"
    assert choices(read(tmp_path, sample_repo, text, draft=draft)) == ["change", "answer"]
    answer = read(tmp_path, sample_repo, text, draft=draft, reading="answer")
    assert answer["text"] == "What does this project do?\n\n" + text


def run(root: Path, repo: Path, mode: str, ok: bool) -> Path:
    folder = root / f"20260101T000000Z-{mode}-aaaaaa"
    with EventLog(folder / EVENTS_FILE) as log:
        if mode == "flow":
            log.emit("run", "run_started", mode="flow", task="Get this working.", repo=str(repo))
            log.emit("run", "check", name="tests", step="tests", status="FAIL", detail="exit 1")
        else:
            log.emit("run", "run_started", mode="ask", question="What is left?", cwd=str(repo))
        log.emit("run", "run_finished", ok=ok, state="passed" if ok else "failed", reason="tests")
    return folder


@pytest.mark.parametrize(("mode", "ok"), [("flow", False), ("ask", True)])
def test_a_finished_run_asks_too_and_keeps_its_evidence_for_questions(
    tmp_path: Path, sample_repo: Path, mode: str, ok: bool
) -> None:
    folder = run(tmp_path, sample_repo, mode, ok)
    before = (folder / EVENTS_FILE).read_bytes()
    room = {"room": {"kind": "run", "name": folder.name}, "draft": {}}
    text = "take this over the finish line"
    assert choices(read(tmp_path, None, text, **room)) == ["change", "answer"]
    change = read(tmp_path, None, text, **room, reading="change")
    assert kind(change) == "work" and change["repo"] == str(sample_repo)
    answer = read(tmp_path, None, text, **room, reading="answer")
    assert answer["intent"] == "conversation" and not answer["mutate_draft"]
    for question in ("Why did it fail?", "What does that mean?"):
        assert read(tmp_path, None, question, **room)["intent"] == "conversation"
    assert (folder / EVENTS_FILE).read_bytes() == before


def test_a_short_follow_up_keeps_the_objective_of_its_run(
    tmp_path: Path, sample_repo: Path
) -> None:
    """ "Fix it" means nothing without the request that failed."""
    folder = run(tmp_path, sample_repo, "flow", False)
    room = {"room": {"kind": "run", "name": folder.name}, "draft": {}}
    for text in ("fix it", "why did the tests fail? fix them", "tell me what failed and fix it"):
        assert choices(read(tmp_path, None, text, **room)) == ["change", "answer"], text
    change = read(tmp_path, None, "fix it", **room, reading="change")
    assert change["spec"]["task"] == "Get this working.\n\nfix it"
    assert read(tmp_path, None, "finish it", **room)["spec"]["task"].startswith("Get this working.")
    again = read(tmp_path, None, "yes please try again", **room, reading="change")
    assert again["spec"]["task"].startswith("Get this working.")
    assert read(tmp_path, None, "Add a menu", **room)["spec"]["task"] == "Add a menu"


def test_a_short_reply_to_an_answer_continues_that_conversation(
    tmp_path: Path, sample_repo: Path
) -> None:
    folder = run(tmp_path, sample_repo, "ask", True)
    room = {"room": {"kind": "run", "name": folder.name}, "draft": {}}
    for text in (
        "Option 3",
        "go into more detail",
        "in plain english please",
        "can you expand on the second point",
        "too long, give me the short version",
        "you didn't mention the parser",
        "no i meant the parser in utils",
        "put it in bullet points please",
        "ok thanks that helps a lot",
        "so i should use the first one then",
    ):
        assert read(tmp_path, None, text, **room)["intent"] == "conversation", text
    # More text would do nothing for these.
    for text in (
        "fix it",
        "go ahead",
        "yes please",
        "do the rest",
        "still broken",
        "Looks good. Can you do the same for the settings page?",
        "thanks, now do the footer",
        "thanks, start with the parser",
        "thanks, the header is still too big",
        "the header is too big",
        "please do the first one",
        "go with the second option",
        "yes",
        "let's go",
        "centre the title",
        "you forgot to add the footer",
        "i get an error when i click save",
    ):
        assert choices(read(tmp_path, None, text, **room)) == ["change", "answer"], text


def test_the_reading_is_a_local_rule(sample_repo: Path) -> None:
    repo = str(sample_repo)
    assert project_intent.action("Finish this project.", repo) == "change"
    assert project_intent.action("what's left to do?", repo) == "answer"
    assert project_intent.action("the search page is still broken", repo) == ""
    assert project_intent.action("can we " * 500 + "add a menu", repo) == ""  # and it ends
    json.dumps(intent.resolve(sample_repo.parent, {"text": "hm", "models": MODELS}))
