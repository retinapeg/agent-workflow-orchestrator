"""Fresh drafts and evidence from synthetic team logs, without launching a provider."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agent_arena import intent
from agent_arena import team_followup as team
from agent_arena.build import destination
from agent_arena.controls import Clarify
from agent_arena.events import EventLog
from agent_arena.history import History
from agent_arena.runs import EVENTS_FILE, post
from agent_arena.workflow import validate

from .conftest import git

pytestmark = pytest.mark.usefixtures("offline_cli")
MODELS = [team.ASTRA, team.FABLE, "codex:builder", "claude:reviewer"]
MORE = "Also let’s get more agents working on this work together as a swarm."
OPTIMAL = "Also use the optimal number of agents"
SELECT = "use fable too"


@pytest.fixture
def start(tmp_path: Path) -> dict[str, Any]:
    repo = tmp_path / "sample"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "practice")
    git(repo, "commit", "--allow-empty", "-qm", "original")
    nodes = [
        dict(id="plan", kind="plan", model="codex:planner"),
        dict(
            id="build", kind="build", model="codex:builder", takes=2, split=True, require_files=True
        ),
        dict(id="merge", kind="merge"),
        dict(id="tests", kind="check", command="pytest -q"),
        dict(id="web", kind="check", command="make web"),
        dict(id="review", kind="review", model="claude:reviewer", independent=True),
        dict(id="deliver", kind="deliver"),
    ]
    edges = [
        {
            "from": a["id"],
            "to": b["id"],
            "when": "pass" if a["kind"] in ("check", "review") else "always",
        }
        for a, b in zip(nodes, nodes[1:], strict=False)
    ]
    spec = validate(
        {
            "name": "Engineering",
            "repo": str(repo),
            "task": "Run a swarm to fix the parser.",
            "check_all": True,
            "protect": ["acceptance/**"],
            "nodes": nodes,
            "edges": edges,
            "limits": {"calls": 9, "usd": "3.25", "parallel": 2, "minutes": 25, "retries": 0},
        }
    ).spec
    return dict(
        mode="flow",
        base=git(repo, "rev-parse", "HEAD"),
        destination=destination(repo),
        repo=str(repo),
        task=spec["task"],
        spec=spec,
        branch="team/fixture",
    )


def test_old_merged_baseline_evidence_survives_replay_without_false_delivery(
    tmp_path: Path, start: dict[str, Any]
) -> None:
    root = tmp_path / "runs"
    history = History(root)
    base = start["base"]
    detail = "23 tests failed on both revisions"
    failures = {f"test_{i}": "assert" for i in range(23)}
    check = dict(
        name="m.tests",
        lane="m",
        step="tests",
        command="pytest -q",
        sandboxed=True,
        revision="b" * 40,
        baseline={"revision": base, "status": "FAIL"},
        existing=sorted(failures)[:20],
        repair_blocked="same tests",
        status="FAIL",
        detail=detail,
    )
    web = dict(
        name="m.web",
        lane="m",
        step="web",
        command="make web",
        sandboxed=True,
        revision="b" * 40,
        status="PASS",
    )
    end = dict(
        ok=False, state="failed", reason=f"after the merge: tests: {detail}", branch="", revision=""
    )
    with EventLog(root / "first" / EVENTS_FILE) as log:
        log.emit("run", "run_started", **start)
        log.emit(
            "run",
            "note",
            what="baseline",
            name="tests",
            command="pytest -q",
            revision=base,
            status="FAIL",
            sandboxed=True,
            failures=failures,
        )
        for lane, paths in (("b1", ["README.md"]), ("b2", [])):
            log.emit(
                "run", "note", what="scope", lane=lane, paths=paths, before=base, revision=base
            )
        log.emit("run", "step_finished", type="merge", outcome="pass")
        for update in (
            None,
            {},
            {"revision": "c" * 40},
            {"lane": "b1"},
            {"environment": "no permission"},
            {"new": ["regression"]},
            {"changed": ["test_1"]},
            {"cleared": ["test_3"]},
            {"sandboxed": False},
            {"evidence_lost": True},
            {"existing": ["wrong test"]},
            {"command": "pytest -k subset"},
        ):
            if update is not None:
                log.emit("run", "run_resumed", limits=start["spec"]["limits"])
                assert "team_failure" not in history.runs()[0]
            log.emit("run", "check", **{**check, **(update or {})})
            log.emit("run", "check", **web)
            log.emit("run", "run_finished", **end)
            summary = history.runs()[0]
            if update:
                assert "team_failure" not in summary
            else:
                assert "baseline_failure" not in summary
                notice = summary["team_failure"]
                assert all(
                    s in notice for s in ("23 tests", base[:8], "README.md", "changed no files")
                )
                assert "team/fixture" not in notice
                assert not summary["branch"]
                assert History(root).runs()[0]["team_failure"] == notice
                assert team.prepare(root, summary, "Preview recovery", MODELS)[0] == start["spec"]
        for last in ({"revision": "b" * 40}, {"branch": "team/result"}, {"reason": "later error"}):
            log.emit("run", "run_resumed", limits=start["spec"]["limits"])
            log.emit("run", "check", **check)
            log.emit("run", "check", **web)
            log.emit("run", "run_finished", **{**end, **last})
            assert "team_failure" not in history.runs()[0]


def test_questions_and_new_objectives_do_not_reconfigure() -> None:
    for text in (
        "Why did the team fail?",
        "Which agents used Fable?",
        "Can we see the model costs?",
        "Do not use Fable.",
        "Only use Fable.",
        "Keep this read only.",
        "Add logging to the parser.",
        "Use Fable and edit the reserved functions.",
        "I approve work on reserved code.",
        "Use more agents with a $1 cap.",
    ):
        assert not team.requested(text)
    for text in (
        MORE,
        "upgrade to smarter models",
        OPTIMAL,
        SELECT,
        "Please switch to Astra 6.3",
        "Use three builders",
        "Can you use Fable 5.2 for planning?",
        "Use Astra 6.3 for recovery.",
    ):
        assert team.requested(text)
    assert team.requested_model("Use claude:claude-fable-5-2") == team.FABLE
    assert team.requested_model("Use codex:gpt-6.3-astra") == team.ASTRA
    assert not team.requested_model("Upgrade to smarter models")
    for text in ("Use Fable 5.1", "Use Fable and Astra", "Do not use Fable"):
        with pytest.raises(Clarify):
            team.requested_model(text)


def test_team_requests_copy_only_the_original_approved_spec(
    tmp_path: Path, start: dict[str, Any]
) -> None:
    root = tmp_path / "runs"
    path = root / "first" / EVENTS_FILE
    with EventLog(path) as log:
        log.emit("run", "run_started", **start)
        for message in (MORE, "Upgrade to smarter models", OPTIMAL):
            post(path.parent, "note", "all", message)
            log.emit("run", "note", what="note", state="received", message=message)
        log.emit("run", "note", what="note", state="answered", message="private agent reply")
        target = History(root).runs()[0]
        assert target["state"] == "running"
        before = path.read_bytes()
        for text, model in ((SELECT, team.FABLE), ("Use Astra 6.3", team.ASTRA)):
            spec, notice, _ = team.prepare(root, target, text, MODELS)
            assert spec["nodes"][0]["model"] == model
            spec["nodes"][0]["model"] = "codex:planner"
            assert spec == start["spec"]
            assert all(
                s in notice for s in ("approve separately", "No saved result", "not replayed")
            )
        for text, key, expected in (
            (MORE, "takes", 3),
            ("use four builders", "takes", 4),
            (OPTIMAL, "adaptive", True),
        ):
            spec, _, _ = team.prepare(root, target, text, MODELS)
            assert spec["nodes"][1][key] == expected
            assert spec["limits"] == start["spec"]["limits"]
        assert path.read_bytes() == before
        with pytest.raises(Clarify, match="unavailable"):
            team.prepare(root, target, SELECT, [team.ASTRA])
        log.emit("run", "run_finished", ok=True, state="passed", revision="a" * 40)
    target = History(root).runs()[0]
    assert team.prepare(root, target, "upgrade to smarter models", MODELS)[0] == start["spec"]
    (Path(start["repo"]) / "draft").write_text("unsaved")
    with pytest.raises(Clarify, match="uncommitted"):
        team.prepare(root, target, MORE, MODELS)


@pytest.mark.parametrize(
    "issue",
    [
        "branch",
        "base",
        "applied",
        "inbox",
        "received",
        "limits",
        "sandbox",
        "review",
        "scope",
        "check",
        "repo",
        "old",
    ],
)
def test_stale_or_unsafe_followups_do_not_replay(
    tmp_path: Path, start: dict[str, Any], issue: str
) -> None:
    root = tmp_path / "runs"
    path = root / "first" / EVENTS_FILE
    repo = Path(start["repo"])
    spec = start["spec"]
    if issue == "sandbox":
        spec["sandbox_checks"] = False
    elif issue == "review":
        spec["nodes"][-2]["independent"] = False
    elif issue == "scope":
        spec["nodes"][1].pop("require_files")
    elif issue == "check":
        spec["nodes"][3]["command"] = "true"
    elif issue == "repo":
        spec["repo"] = str(tmp_path)
    elif issue == "old":
        start.pop("destination")
    with EventLog(path) as log:
        log.emit("run", "run_started", **start)
        if issue == "applied":
            log.emit("run", "note", state="applied", what="edit")
        if issue == "inbox":
            post(path.parent, "note", "all", "Do not edit the parser.")
        if issue == "received":
            log.emit("run", "note", what="note", state="received", message="Never edit the parser.")
        if issue == "limits":
            log.emit("run", "run_resumed", limits={**spec["limits"], "calls": 1})
        log.emit("run", "run_finished", ok=False, state="failed", reason="planner blocked")
    target = History(root).runs()[0]
    if issue == "branch":
        assert team.prepare(root, target, "Preview recovery", MODELS)[0] == spec
        git(repo, "checkout", "-qb", "elsewhere")
    elif issue == "base":
        git(repo, "commit", "--allow-empty", "-qm", "later")
    with pytest.raises(Clarify):
        team.prepare(root, target, "Preview recovery", MODELS)


def test_preserved_team_to_fresh_recovery_proposal(
    tmp_path: Path,
    start: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "runs"
    path = root / "first" / EVENTS_FILE
    start["spec"]["limits"]["calls"] = 4
    start["spec"]["limits"].pop("usd")
    body = {"conversational": True, "room": {"kind": "run", "name": "first"}, "models": MODELS}
    with EventLog(path) as log:
        log.emit("run", "run_started", **start)
        for message in [OPTIMAL, "Upgrade to smarter models", SELECT]:
            post(path.parent, "note", "all", message)
        for text in [
            SELECT + " Limit to 4 calls.",
            "Use more agents with a $1 cap.",
            "Do not use Fable.",
            "Push the branch to GitHub.",
            "Switch to Codex only.",
        ]:
            assert (
                intent.resolve(root, {**body, "live_steering": True, "text": text})["intent"]
                == "clarify"
            )
        live = intent.resolve(root, {**body, "live_steering": True, "text": SELECT})
        assert live["intent"] == "engineering" and "still running" in live["rechecked"]
        assert (
            intent.resolve(
                root, {**body, "live_steering": True, "text": "Keep the public signatures."}
            )["intent"]
            == "steer"
        )
        log.emit("run", "run_finished", ok=False, state="failed", reason="stopped after tests")
    before = path.read_bytes()
    change = intent.resolve(root, {**body, "text": MORE})
    assert change["intent"] == "engineering", change.get("question")
    assert change["from_team_run"] and "from 4 to 8" in change["rechecked"]
    spec = change["spec"]
    flow = validate(spec)
    assert flow.limits.calls == 8 and flow.limits.parallel == 2
    assert flow.nodes["build"].takes == 3 and flow.nodes["recover"].recovery
    assert flow.checks == validate(start["spec"]).checks
    assert spec["protect"] == start["spec"]["protect"]
    assert change["checked"]["repo_head"] == start["base"]
    assert path.read_bytes() == before
    assert intent.resolve(root, {**body, "text": "Why did it fail?"})["intent"] == "conversation"

    # No stale source between checking the saved branch and validating the new proposal.
    prepare = team.prepare

    def move(*args: Any, **kwargs: Any) -> Any:
        prepared = prepare(*args, **kwargs)
        git(Path(start["repo"]), "checkout", "-qb", "different")
        return prepared

    monkeypatch.setattr(team, "prepare", move)
    assert intent.resolve(root, {**body, "text": MORE})["intent"] == "clarify"


def test_team_draft_edits_keep_explicit_limits_disablement_and_custom_roles(
    tmp_path: Path,
    start: dict[str, Any],
) -> None:
    spec = start["spec"]

    def adjust(text: str) -> dict[str, Any]:
        return intent.resolve(
            tmp_path,
            {
                "text": text,
                "conversational": True,
                "models": MODELS,
                "draft": {
                    "flow": {"spec": spec, "mode": "engineering"},
                    "text": spec["task"],
                    "repo": spec["repo"],
                },
            },
        )

    assert not any(n.get("recovery") for n in adjust(SELECT)["spec"]["nodes"])
    spec = adjust("Use Fable 5.2 for recovery.")["spec"]
    recovery = next(n for n in spec["nodes"] if n.get("recovery"))
    recovery.update(role="Inspect contracts before proposing fixes.", timeout=120)
    spec["nodes"][0]["model"] = team.ASTRA
    edited = adjust(MORE)["spec"]
    assert edited["nodes"][0]["model"] == team.ASTRA
    assert recovery in edited["nodes"]
    spec["limits"]["calls"] = 4
    assert adjust(SELECT)["spec"]["limits"]["calls"] == 4
    assert adjust("Use Fable 5.2 for recovery.")["intent"] == "clarify"
    assert adjust(MORE)["intent"] == "clarify"
