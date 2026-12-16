"""Regression tests for intent routing, conflicting saved roles, and launch protection."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from agent_arena import flow, intent, jobs, launch, recipe, watch, workflows
from agent_arena.agents import AgentResult, AgentSpec
from agent_arena.errors import ArenaError
from agent_arena.events import EventLog, read_events
from agent_arena.history import History
from agent_arena.runs import EVENTS_FILE, post

from .conftest import git

PAGE = {"X-Team-Watch": "1", "Content-Type": "application/json"}


def _recording_provider(records: list[AgentSpec]):
    """Stand-in recording provider that follows the prompt it actually receives."""

    def fake_run_agent(spec: AgentSpec, log: EventLog, **_: Any) -> AgentResult:
        records.append(spec)
        log.emit(
            spec.agent_id,
            "agent_started",
            provider=spec.provider,
            model=spec.model,
            parent=spec.parent,
            task=spec.task,
            system=spec.system,
        )
        prompt = f"{spec.system}\n{spec.task}"
        if spec.agent_id.startswith("second-"):
            text = json.dumps(
                {
                    "approved": False,
                    "findings": [
                        "The answer solves x-1=0 instead of testing whether "
                        "the swarm interface works."
                    ],
                }
            )
        elif spec.agent_id.endswith(":plan"):
            text = json.dumps({"subtasks": [f"Part {i}: follow instructions" for i in range(1, 6)]})
        elif "Solve x-1=0" in prompt:
            text = "Solving x - 1 = 0 gives x = 1.\nFINAL ANSWER: x = 1"
        else:
            text = "FINAL ANSWER: x = 1" if "x-1=0" in spec.task else "FINAL ANSWER: ok"
        log.emit(
            spec.agent_id,
            "agent_finished",
            ok=True,
            text=text,
            error=None,
            calls=[{"provider": spec.provider, "model": spec.model, "input": 10, "output": 6}],
            cost_usd="0",
            cost_source="cli",
            duration_seconds=0.01,
        )
        return AgentResult(
            agent_id=spec.agent_id,
            ok=True,
            text=text,
            error=None,
            calls=[{"provider": spec.provider, "model": spec.model, "input": 10, "output": 6}],
            cost_usd="0",
            cost_source="cli",
        )

    return fake_run_agent


@pytest.fixture
def sample_repo(tmp_path: Path) -> Path:
    path = tmp_path / "project"
    (path / "tests").mkdir(parents=True)
    (path / "app.py").write_text("def parse(x: str) -> int:\n    return int(x)\n")
    (path / "tests" / "test_app.py").write_text(
        "import unittest\n\n"
        "class T(unittest.TestCase):\n"
        "    def test_ok(self):\n"
        "        assert True\n"
    )
    git(path, "init", "-q", "-b", "main")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "initial")
    return path


@pytest.fixture
def api_server(tmp_path: Path) -> Iterator[tuple[str, Path]]:
    root = tmp_path / "runs"
    root.mkdir(parents=True, exist_ok=True)
    httpd = watch.make_server(root, port=0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}", root
    finally:
        httpd.shutdown()
        httpd.server_close()


def _http_post(url: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers=PAGE)
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read())


def test_saved_swarm_conflicting_algebra_role_is_flagged_and_blocked_before_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Original regression: saved swarm retains 'Solve x-1=0' in step instructions while user asks
    'Test whether the swarm interface works.' Preview must flag the conflict with zero provider
    calls, and both launch and engine execution must block before any team or verifier dispatch.
    """
    root = tmp_path / "runs"
    records: list[AgentSpec] = []
    monkeypatch.setattr(flow, "run_agent", _recording_provider(records))

    saved_template = {
        "name": "saved-swarm",
        "nodes": [
            {
                "id": "team",
                "kind": "swarm",
                "model": "scripted:lead",
                "workers": [
                    "scripted:w1",
                    "scripted:w2",
                    "scripted:w3",
                    "scripted:w4",
                    "scripted:w5",
                ],
                "layers": [1, 5],
                "instructions": "Solve x-1=0",
            },
            {"id": "second", "kind": "verify", "model": "scripted:verifier"},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [
            {"from": "team", "to": "second"},
            {"from": "second", "to": "deliver", "when": "approved"},
            {"from": "second", "to": "team", "when": "refused", "max": 1},
        ],
        "limits": {"minutes": 30, "calls": 40},
    }
    workflows.save(root, "saved-swarm", saved_template)

    request_text = "Test whether the swarm interface works."
    prepared = recipe.prepare_workflow(root, {"name": "saved-swarm", "text": request_text})
    assert len(records) == 0, "Preview/prepare must make zero provider calls"

    blocked = False
    try:
        spec = launch.flow_spec({"mode": "flow", "text": request_text, "spec": prepared["spec"]})
        run_dir = root / "20261215T000000Z-flow-repro"
        run_dir.mkdir(parents=True, exist_ok=True)
        flow.execute(flow.validate(spec), run_dir, repo=None, base="")
    except ArenaError:
        blocked = True

    inherited_team_calls = [
        s for s in records if s.agent_id.startswith("team-") and "Solve x-1=0" in s.task
    ]
    verifier_calls = [s for s in records if s.agent_id.startswith("second-")]

    assert prepared.get("conflicts"), (
        f"Expected conflict flagged on preview; instead ran {len(inherited_team_calls)} team "
        f"calls inheriting 'Solve x-1=0' and {len(verifier_calls)} verifier rejections"
    )
    assert prepared["conflicts"][0]["text"] == "Solve x-1=0"
    assert "saved-swarm" in prepared["conflicts"][0]["source"]
    assert blocked
    assert len(inherited_team_calls) == 0
    assert len(verifier_calls) == 0


def test_another_stale_goal_is_blocked_while_genuine_algebra_request_is_allowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No banned-string list: another stale goal ('Implement OAuth token refresh in auth.py') is
    blocked against an unrelated task, while a genuine algebra request ('Solve x-1=0') passes.
    """
    root = tmp_path / "runs"
    records: list[AgentSpec] = []
    monkeypatch.setattr(flow, "run_agent", _recording_provider(records))

    stale_oauth = {
        "name": "oauth-helper",
        "nodes": [
            {
                "id": "solve",
                "kind": "agent",
                "model": "scripted:lead",
                "instructions": "Implement OAuth token refresh in auth.py",
            },
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [{"from": "solve", "to": "deliver"}],
    }
    workflows.save(root, "oauth-helper", stale_oauth)
    checked_stale = recipe.prepare_workflow(
        root, {"name": "oauth-helper", "text": "Summarize how queue locks work."}
    )
    assert checked_stale.get("conflicts")
    with pytest.raises(ArenaError, match="Conflicting instruction"):
        launch.flow_spec(
            {
                "mode": "flow",
                "text": "Summarize how queue locks work.",
                "spec": checked_stale["spec"],
            }
        )
    assert len(records) == 0

    # Ambiguous non-conflicting saved instruction requires explicit retain/edit/remove decision.
    ambiguous_saved = {
        "name": "custom-tone",
        "nodes": [
            {
                "id": "solve",
                "kind": "agent",
                "model": "scripted:lead",
                "instructions": "Keep terminology aligned with Q4 treasury ledgers.",
            },
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [{"from": "solve", "to": "deliver"}],
    }
    workflows.save(root, "custom-tone", ambiguous_saved)
    amb = recipe.prepare_workflow(
        root, {"name": "custom-tone", "text": "Summarize Q4 treasury variance."}
    )
    assert not amb.get("conflicts")
    assert amb.get("ambiguous_roles")
    retained_spec = {**amb["spec"], "role_decisions": {"solve": "retain"}}
    resolved = workflows.check(
        retained_spec, "Summarize Q4 treasury variance.", "", source_name="custom-tone"
    )
    assert not resolved.get("ambiguous_roles") and not resolved.get("conflicts")

    # Genuine algebra request with reusable role guidance runs cleanly!
    algebra_spec = {
        "name": "algebra",
        "task": "Solve x-1=0",
        "nodes": [
            {
                "id": "solve",
                "kind": "agent",
                "model": "scripted:lead",
                "role": "You are a careful mathematics tutor. Show each algebraic step clearly.",
            },
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [{"from": "solve", "to": "deliver"}],
    }
    checked_alg = workflows.check(algebra_spec, "Solve x-1=0")
    assert not checked_alg.get("conflicts") and not checked_alg.get("ambiguous_roles")
    validated = launch.flow_spec(
        {"mode": "flow", "text": "Solve x-1=0", "spec": checked_alg["spec"]}
    )
    run_dir = root / "20261215T000100Z-flow-alg"
    run_dir.mkdir(parents=True, exist_ok=True)
    outcome = flow.execute(flow.validate(validated), run_dir, repo=None, base="")
    assert outcome["final"] == "x = 1" and len(records) == 1


@pytest.mark.parametrize("with_remembered_repo", [False, True])
def test_all_five_usability_intents_and_paraphrases_make_zero_provider_calls(
    tmp_path: Path,
    sample_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    with_remembered_repo: bool,
) -> None:
    """All five acceptance cases in docs/USABILITY.md + paraphrases make zero provider calls."""
    root = tmp_path / "runs"
    root.mkdir(parents=True, exist_ok=True)

    def forbidden(*_: Any, **__: Any) -> Any:
        raise AssertionError("Preview/intent resolution must never call a provider or probe!")

    monkeypatch.setattr(flow, "run_agent", forbidden)
    monkeypatch.setattr(watch.registry, "refresh", forbidden)

    # Seed one failed run for Conversation evidence lookup, and one conflicting saved swarm.
    failed_run = root / "20261215T010000Z-flow-failed"
    with EventLog(failed_run / EVENTS_FILE) as log:
        log.emit(
            "run", "run_started", mode="flow", task="Add duration parser", repo=str(sample_repo)
        )
        log.emit(
            "run",
            "check",
            name="b1.tests",
            status="FAIL",
            round=1,
            detail="AssertionError: expected 60, got 0",
        )
        log.emit(
            "run",
            "run_finished",
            ok=False,
            stopped=False,
            state="failed",
            reason=(
                "tests was still failing after going back 1 time(s): "
                "AssertionError: expected 60, got 0"
            ),
            gates={"tests": "fail"},
            facts=["State: failed", "Still wrong: b1.tests failed"],
        )

    workflows.save(
        root,
        "saved-swarm",
        {
            "name": "saved-swarm",
            "nodes": [
                {
                    "id": "team",
                    "kind": "swarm",
                    "model": "claude:sonnet",
                    "workers": ["codex:gpt-6.2-astra", "claude:sonnet"],
                    "instructions": "Solve x-1=0",
                },
                {"id": "deliver", "kind": "deliver"},
            ],
            "edges": [{"from": "team", "to": "deliver"}],
        },
    )

    models = ["codex:gpt-6.2-astra", "claude:sonnet"]
    rem_repo = str(sample_repo) if with_remembered_repo else ""
    base_draft = {"text": "Existing draft goal", "repo": rem_repo, "repo_explicit": False}

    # 1. Conversation (raw + paraphrase + finished build room)
    for prompt in ("Why did the last check fail?", "Explain what failed in the previous test run"):
        conv = intent.resolve(
            root, {"text": prompt, "room": {"kind": "draft"}, "draft": base_draft, "models": models}
        )
        assert conv["intent"] == "conversation" and conv["mutate_draft"] is False
        assert "AssertionError: expected 60, got 0" in conv["answer"]
        assert any(link["run"] == failed_run.name for link in conv["links"])

    on_done = intent.resolve(
        root,
        {
            "text": "Summarize what happened on this build.",
            "room": {"kind": "run", "name": failed_run.name},
            "selected_run": failed_run.name,
            "draft": base_draft,
            "models": models,
        },
    )
    assert on_done["intent"] == "conversation" and on_done["mutate_draft"] is False

    # 2. Create (raw + paraphrase)
    for prompt in (
        "Design a workflow with three independent researchers who exchange findings.",
        "Create a research pipeline where 3 independent analysts investigate, "
        "challenge each other and reconcile.",
        "Build a three-researcher workflow where everyone reports independently "
        "before challenging peers.",
    ):
        created = intent.resolve(
            root,
            {
                "text": prompt,
                "room": {"kind": "draft"},
                "draft": {"repo": rem_repo},
                "models": models,
            },
        )
        assert created["intent"] == "create"
        spec = created["spec"]
        assert spec["nodes"][0]["kind"] == "swarm" and spec["nodes"][0]["protocol"] == "independent"
        assert len(spec["nodes"][0]["workers"]) == 3
        assert any(n["kind"] == "verify" for n in spec["nodes"])
        assert spec["task"] == ""  # topology prompt does not pollute the research question

    # 3. Modify (raw + paraphrase)
    seed_flow = {
        "name": "Engineering",
        "task": "Keep parser error messages stable",
        "repo": str(sample_repo),
        "nodes": [
            {"id": "build", "kind": "build", "model": "codex:gpt-6.2-astra"},
            {"id": "tests", "kind": "check", "command": "python3 -m unittest"},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [
            {"from": "build", "to": "tests"},
            {"from": "tests", "to": "deliver", "when": "pass"},
            {"from": "tests", "to": "build", "when": "fail", "max": 3},
        ],
        "limits": {"minutes": 60, "calls": 20, "retries": 2},
    }
    for prompt in (
        "Keep the objective, remove the retry and add review.",
        "Preserve the goal, drop the repair loop and insert a review gate.",
        "Preserve the current goal, drop the failure retry loop and insert a review gate.",
    ):
        mod = intent.resolve(
            root,
            {
                "text": prompt,
                "room": {"kind": "draft"},
                "draft": {
                    "text": seed_flow["task"],
                    "repo": str(sample_repo),
                    "flow": {"spec": seed_flow, "mode": "engineering"},
                },
                "models": models,
            },
        )
        assert mod["intent"] == "modify"
        assert mod["spec"]["task"] == "Keep parser error messages stable"
        assert mod["diff"]["objective_preserved"] is True
        assert not any(e.get("when") in ("fail", "refused") for e in mod["spec"]["edges"])
        assert mod["spec"]["limits"]["retries"] == 0
        rev_node = next(n for n in mod["spec"]["nodes"] if n["kind"] == "review")
        assert rev_node["model"] == "claude:sonnet"  # different provider from codex builder!
        assert mod["diff"]["affected_checks"]

    # 4. Engineering (raw + paraphrase)
    for prompt in (
        "Add a parser, update the CLI, test and review it. Allow one repair.",
        "Implement a flag parser, wire the CLI command, run unit tests and review with 1 repair.",
    ):
        eng = intent.resolve(
            root,
            {
                "text": prompt,
                "room": {"kind": "draft"},
                "draft": {"repo": rem_repo},
                "models": models,
            },
        )
        assert eng["intent"] == "engineering"
        build_node = next(n for n in eng["spec"]["nodes"] if n["kind"] == "build")
        review_node = next(n for n in eng["spec"]["nodes"] if n["kind"] == "review")
        assert build_node.get("takes", 1) == 1  # one implementer by default
        assert build_node["model"].partition(":")[0] != review_node["model"].partition(":")[0]
        assert eng["spec"]["limits"]["cycles"] == 1  # one shared repair allowance
        if with_remembered_repo:
            assert eng["repo"] == str(sample_repo.resolve())
            assert not eng["question"]
        else:
            assert eng["question"] and eng["prerequisites"]

    # 5. Diagnostics (raw + paraphrase)
    for prompt in (
        "Test whether the swarm interface works.",
        "Check if our saved swarm workflow mode is working.",
    ):
        diag = intent.resolve(
            root, {"text": prompt, "room": {"kind": "draft"}, "draft": base_draft, "models": models}
        )
        assert diag["intent"] == "diagnostics" and diag["mutate_draft"] is False
        assert diag["conflicts"] and diag["conflicts"][0]["text"] == "Solve x-1=0"
        assert diag["smoke_test"]["calls"] <= 4
        assert not any(n.get("instructions") for n in diag["smoke_test"]["spec"]["nodes"])

    # Remembered project guard: a pure conceptual question does not become a repo code build.
    if with_remembered_repo:
        q_only = intent.resolve(
            root,
            {
                "text": "What is the escape velocity of Europa?",
                "room": {"kind": "draft"},
                "draft": base_draft,
                "models": models,
            },
        )
        assert (
            q_only["intent"] == "task"
            and q_only["repo"] == ""
            and q_only.get("detached_repo") == rem_repo
        )


def test_proposal_revision_binding_rejects_stale_starts_duplicate_starts_and_moved_repo(
    api_server: tuple[str, Path], sample_repo: Path
) -> None:
    url, root = api_server
    status, plan = _http_post(
        f"{url}/api/propose",
        {
            "text": "Add CLI help test",
            "repo": str(sample_repo),
            "models": ["codex:gpt-6.2-astra", "claude:sonnet"],
        },
    )
    assert status == 200 and plan["revision"].startswith("rev-") and plan["repo_head"]

    # Tampering with task, limits, checks, or protection invalidates the revision.
    stale_task = {
        **plan["request"],
        "text": "Different unapproved task",
        "revision": plan["revision"],
    }
    code, err = _http_post(f"{url}/api/start", stale_task)
    assert code == 400 and "Stale start request" in err["error"]

    # Moving the target repository HEAD invalidates repo_head binding.
    (sample_repo / "app.py").write_text("def parse(x: str) -> int:\n    return int(x.strip())\n")
    git(sample_repo, "commit", "-qam", "concurrent commit")
    moved_req = {**plan["request"], "revision": plan["revision"], "repo_head": plan["repo_head"]}
    code, err = _http_post(f"{url}/api/start", moved_req)
    assert code == 400 and "moved to a new commit" in err["error"]

    # Duplicate start with the same revision/launch_key is rejected.
    _, ask_plan = _http_post(
        f"{url}/api/propose", {"text": "What is 2 + 2?", "models": ["scripted:ok"]}
    )
    bound_ask = {
        **ask_plan["request"],
        "revision": ask_plan["revision"],
        "launch_key": f"room1:{ask_plan['revision']}",
    }
    code1, _ = _http_post(f"{url}/api/start", bound_ask)
    assert code1 == 200
    code2, dup_err = _http_post(f"{url}/api/start", bound_ask)
    assert code2 == 400 and "Duplicate start refused" in dup_err["error"]


def test_recheck_blocks_conflicts_on_queue_resume_live_edits_and_repeated_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "runs"
    root.mkdir(parents=True, exist_ok=True)
    records: list[AgentSpec] = []

    def scripted_mismatch(spec: AgentSpec, log: EventLog, **_: Any) -> AgentResult:
        records.append(spec)
        if spec.agent_id.startswith("verify-"):
            text = json.dumps(
                {
                    "approved": False,
                    "findings": ["Answered an unrelated problem instead of the task that was set."],
                }
            )
        else:
            text = "Unrelated answer"
        return AgentResult(spec.agent_id, True, text, None, [{}], "0", "cli")

    monkeypatch.setattr(flow, "run_agent", scripted_mismatch)

    bad_spec = {
        "nodes": [
            {"id": "solve", "kind": "agent", "model": "scripted", "instructions": "Solve x-1=0"},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [{"from": "solve", "to": "deliver"}],
    }
    # 1. Queue add rejects conflicting role.
    with pytest.raises(ArenaError, match="Conflicting instruction"):
        jobs.add(
            root, {"mode": "flow", "text": "Test whether the interface works.", "spec": bad_spec}
        )

    # 2. Queue execution rechecks if _queue.json was mutated on disk before worker runs it.
    clean_spec = {
        "nodes": [
            {"id": "solve", "kind": "agent", "model": "scripted"},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [{"from": "solve", "to": "deliver"}],
    }
    jobs.hold(root, True)
    jobs.add(
        root, {"mode": "flow", "text": "Test whether the interface works.", "spec": clean_spec}
    )
    q_data = json.loads((root / "_queue.json").read_text())
    q_data["items"][0]["body"]["spec"] = bad_spec
    (root / "_queue.json").write_text(json.dumps(q_data))
    jobs.hold(root, False)
    jobs.work(root, patience=0.2)
    settled = jobs.snapshot(root, History(root))
    assert settled["items"][0]["state"] == "failed"
    assert "Conflicting instruction" in (settled["items"][0]["note"] or "")

    # 3. Resume rejects a checkpoint containing a conflicting instruction.
    ckpt_dir = root / "20261215T020000Z-flow-ckpt"
    ckpt_dir.mkdir(parents=True)
    (ckpt_dir / EVENTS_FILE).write_text("")
    (ckpt_dir / "state.json").write_text(
        json.dumps(
            {
                "version": 2,
                "run": ckpt_dir.name,
                "spec": {**bad_spec, "task": "Test whether the interface works."},
                "walkers": {"": {"lane": "", "cursor": "solve", "status": "stopped"}},
                "spent": {"calls": 0, "seconds": 0.0, "usd": "0", "unpriced": 0, "cycles": 0},
                "ended": {"state": "stopped", "reason": "stopped"},
            }
        )
    )
    with pytest.raises(ArenaError, match="Conflicting instruction"):
        launch.resume(root, ckpt_dir)

    # 4. Live edit trying to inject a conflicting instruction is refused, and repeated objective
    # conflict on repair stops immediately (before max=5 loops!).
    loop_spec = {
        "task": "Explain the queue lock invariant",
        "nodes": [
            {"id": "solve", "kind": "agent", "model": "scripted"},
            {"id": "verify", "kind": "verify", "model": "scripted"},
            {"id": "deliver", "kind": "deliver"},
        ],
        "edges": [
            {"from": "solve", "to": "verify"},
            {"from": "verify", "to": "deliver", "when": "approved"},
            {"from": "verify", "to": "solve", "when": "refused", "max": 5},
        ],
    }
    live_dir = root / "20261215T030000Z-flow-live"
    live_dir.mkdir(parents=True)
    injected: list[str] = []

    def inject_bad_edit(ev: dict[str, Any]) -> None:
        if ev.get("kind") == "step_finished" and ev.get("step") == "solve" and not injected:
            entry = post(live_dir, "edit", "solve", json.dumps({"instructions": "Solve x-1=0"}))
            injected.append(entry["id"])

    records.clear()
    outcome = flow.execute(
        flow.validate(loop_spec), live_dir, repo=None, base="", listener=inject_bad_edit
    )
    log_events = list(read_events(live_dir / EVENTS_FILE))
    refused_receipts = [
        e
        for e in log_events
        if e.get("kind") == "note" and e.get("re") in injected and e.get("state") == "refused"
    ]
    assert (
        len(refused_receipts) == 1 and "Conflicting instruction" in refused_receipts[0]["message"]
    )
    # Stopped immediately after the 2nd objective-conflict rejection instead of looping 5 times!
    assert outcome["state"] == "failed"
    assert "repeated objective conflict" in outcome["reason"]
    assert len([s for s in records if s.agent_id.startswith("solve-")]) == 2
