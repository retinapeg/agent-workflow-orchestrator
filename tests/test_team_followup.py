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
        "can we have more agents",
        "could we use a smarter model?",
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


def test_an_overnight_team_that_repaired_alone_can_get_a_planner(
    tmp_path: Path, start: dict[str, Any]
) -> None:
    """Overnight, merged work is repaired without a planner too. Its next plan can have one."""
    spec = start["spec"]
    spec["overnight"] = True
    spec["limits"] = {"minutes": 480, "calls": 240, "parallel": 2, "retries": 1}
    spec["nodes"].append({"id": "repair", "kind": "build", "model": "codex:builder"})
    ways = [{"from": key, "to": "repair", "when": "fail"} for key in ("tests", "web", "review")]
    spec["edges"] += [*ways, {"from": "repair", "to": "tests"}]
    start["spec"] = validate(spec).spec
    root = tmp_path / "runs"
    with EventLog(root / "first" / EVENTS_FILE) as log:
        log.emit("run", "run_started", **start)
        log.emit("run", "run_finished", ok=False, state="failed", reason="stopped after tests")
    room = {"kind": "run", "name": "first"}
    for models, planner in ((MODELS, team.FABLE), (["codex:builder", "claude:reviewer"], "")):
        body = {"conversational": True, "room": room, "models": models}
        again = {**body, "text": "Preview recovery", "from_failure": "team"}
        found = intent.resolve(root, again)
        assert found["intent"] == "engineering", found.get("question")
        flow = validate(found["spec"])
        assert [n for n in flow.nodes if n in ("recover", "repair")] == (
            ["recover", "repair"] if planner else ["repair"]
        )
        first = "recover" if planner else "repair"
        assert {e.target for e in flow.edges if e.when == "fail"} == {first}
        if planner:
            assert flow.spec["nodes"][-2]["model"] == planner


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


@pytest.mark.parametrize("initial_plan", [True, False])
def test_single_builder_can_propose_a_swarm_without_editing_live_work(
    tmp_path: Path, start: dict[str, Any], initial_plan: bool
) -> None:
    root = tmp_path / "runs"
    draft = {
        "repo": start["repo"],
        "protect": ["locked/**"],
        "checks": ["tests=pytest -q", "web=make test"],
    }
    task = "Fix the parser."
    common = {"models": MODELS, "conversational": True}
    original = intent.resolve(root, {**common, "text": task, "draft": draft})["spec"]
    if not initial_plan:  # an older run, from before every build had a planner
        original["nodes"] = [n for n in original["nodes"] if n["id"] != "plan"]
        original["edges"] = [e for e in original["edges"] if e["from"] != "plan"]
        original["limits"]["calls"] -= 1
    start.update(task=task, spec=original)
    path = root / "original" / EVENTS_FILE
    with EventLog(path) as log:
        log.emit("run", "run_started", **start)
        before = path.read_bytes()
        live = {**common, "room": {"kind": "run", "name": "original"}, "live_steering": True}
        reply = intent.resolve(root, {**live, "text": "Use Astra 6.3 for recovery."})
        assert reply["intent"] == "engineering", reply.get("question")
        revised = validate(reply["spec"])
        assert revised.nodes["recover"].model == ("codex", "gpt-6.3-astra")
        if initial_plan:
            assert revised.nodes["plan"].model == validate(original).nodes["plan"].model
        else:
            absent = intent.resolve(root, {**live, "text": "Use Astra for planning."})
            assert absent["intent"] == "clarify"
        assert not revised.merge and revised.limits == validate(original).limits
        assert "still running" in reply["rechecked"]
        for message in (MORE, "Spin up a swarm of agents.", "Use the optimal number of agents"):
            proposal = intent.resolve(root, {**live, "text": message})
            assert proposal["intent"] == "engineering", proposal.get("question")
            flow = validate(proposal["spec"])
            assert flow.merge and flow.nodes["build"].takes == 2
            assert flow.nodes["build"].require_files and flow.nodes["review"].independent
            assert flow.task == task and flow.checks == validate(original).checks
            assert flow.protect == validate(original).protect
            assert flow.limits.calls == 7 and flow.limits.parallel == 2
            assert flow.nodes["recover"].model == flow.nodes["plan"].model
            assert "to 7 calls" in proposal["rechecked"]
        assert path.read_bytes() == before
        log.emit("run", "run_finished", ok=False, state="failed", reason="failed review")
    via_draft = {**draft, "text": task, "flow": {"mode": "engineering", "spec": original}}
    reply = intent.resolve(root, {**common, "draft": via_draft, "text": "Use three agents."})
    assert validate(reply["spec"]).nodes["build"].takes == 3
    assert validate(original).nodes["build"].takes == 1
    via_draft["flow"]["spec"] = reply["spec"]
    more = intent.resolve(root, {**common, "draft": via_draft, "text": MORE})
    assert validate(more["spec"]).nodes["build"].takes == 4
    assert more["spec"]["limits"]["calls"] == 9
    assert not list(path.parent.glob("inbox*"))


@pytest.mark.parametrize(
    "constraint",
    [
        "Use one builder.",
        "Limit to five calls.",
        "At most 5 CLI starts.",
        "Do not split.",
        "Do not use subagents.",
        "No extra agents.",
    ],
)
def test_single_builder_delegation_respects_explicit_constraints(
    tmp_path: Path, start: dict[str, Any], constraint: str
) -> None:
    task = "Fix the parser. " + constraint
    draft = {"repo": start["repo"], "checks": ["tests=pytest -q"]}
    base = {"models": MODELS, "conversational": True, "draft": draft}
    first = intent.resolve(tmp_path, {**base, "text": task})
    assert first["intent"] == "engineering"
    draft.update(text=task, flow={"mode": "engineering", "spec": first["spec"]})
    reply = intent.resolve(tmp_path, {**base, "text": MORE})
    assert reply["intent"] == "clarify" and not reply.get("spec")


def test_explicit_form_limits_equal_to_defaults_remain_fixed(
    tmp_path: Path, start: dict[str, Any]
) -> None:
    task = "Fix the parser."
    settings = {
        "repo": start["repo"],
        "checks": ["tests=pytest -q"],
        "limits": {"calls": 5, "parallel": 1, "minutes": 9, "usd": "2"},
    }
    body = {"conversational": True, "draft": settings, "models": MODELS}
    spec = intent.resolve(tmp_path, {**body, "text": task})["spec"]
    assert not spec.get("suggested_limits")
    settings.update(text=task, flow={"mode": "engineering", "spec": spec})
    result = intent.resolve(tmp_path, {**body, "text": "Use 3 builders."})
    assert result["intent"] == "clarify" and not result.get("spec")
    assert spec["limits"]["calls"] == 5 and spec["limits"]["parallel"] == 1


@pytest.mark.parametrize(
    "original", ["Fix the parser. Plan first.", "Run a swarm to fix the parser."]
)
def test_planner_edits_change_only_the_requested_role(
    tmp_path: Path, start: dict[str, Any], original: str
) -> None:
    settings = {"repo": start["repo"], "checks": ["tests=pytest -q"]}
    body = {"conversational": True, "models": MODELS, "draft": settings}
    spec = intent.resolve(tmp_path, {**body, "text": original})["spec"]

    def update(message: str) -> tuple[str, str]:
        nonlocal spec
        draft = {**settings, "text": original, "flow": {"mode": "engineering", "spec": spec}}
        result = intent.resolve(tmp_path, {**body, "draft": draft, "text": message})
        assert result["intent"] == "engineering", result
        spec = result["spec"]
        models = {n["id"]: n["model"] for n in spec["nodes"] if n["kind"] == "plan"}
        return models["plan"], models["recover"]

    assert update("Use Astra for planning.") == (team.ASTRA, team.FABLE)
    assert update("Use Astra for the recovery.") == (team.ASTRA, team.ASTRA)
    assert update("Use smarter models for recovery.") == (team.ASTRA, team.FABLE)
    assert update("Use Fable for planning.") == (team.FABLE, team.FABLE)
    assert update("Use Astra for the recovery.") == (team.FABLE, team.ASTRA)


def test_new_team_with_explicit_four_call_cap_cannot_inherit_a_legacy_default(
    tmp_path: Path, start: dict[str, Any]
) -> None:
    task = "Run a swarm to fix the parser."
    settings = {
        "repo": start["repo"],
        "checks": ["tests=pytest -q"],
        "limits": {"calls": 4, "parallel": 1},
    }
    root = tmp_path / "runs"
    proposal = intent.resolve(
        root, {"conversational": True, "models": MODELS, "draft": settings, "text": task}
    )
    spec = proposal["spec"]
    assert spec["suggested_limits"] is False
    with EventLog(root / "capped" / EVENTS_FILE) as log:
        log.emit("run", "run_started", **{**start, "task": task, "spec": spec})
        log.emit("run", "run_finished", ok=False, state="failed", reason="failed tests")
    for message in ["Use Astra 6.3 for planning.", "Use Fable too.", "Preview recovery"]:
        reply = intent.resolve(
            root,
            {
                "conversational": True,
                "models": MODELS,
                "room": {"kind": "run", "name": "capped"},
                "text": message,
                **({"from_failure": "team"} if message == "Preview recovery" else {}),
            },
        )
        updated = validate(reply["spec"])
        assert updated.limits.calls == 4 and updated.limits.parallel == 1
        assert "recover" not in updated.nodes
