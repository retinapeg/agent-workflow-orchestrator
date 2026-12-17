"""Continuation approval and dispatch use the same recorded project and sessions."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import Any

import pytest

from agent_arena import ask, cli, jobs, launch, recipe
from agent_arena.agents import AgentResult, AgentSpec
from agent_arena.errors import ArenaError
from agent_arena.events import EventLog, read_events
from agent_arena.runs import EVENTS_FILE

from .conftest import git

MODELS = ["codex:fixture", "claude:fixture"]
FOLLOW = {"answer": True, "continue": "prior", "text": "Show an example.", "models": MODELS}


@pytest.fixture(autouse=True)
def dispatched(monkeypatch: pytest.MonkeyPatch) -> list[AgentSpec]:
    sent: list[AgentSpec] = []

    def record(specs: list[AgentSpec], log: EventLog, **_: Any) -> list[AgentResult]:
        sent.extend(specs)
        for spec in specs:
            log.emit(spec.agent_id, "agent_started", provider=spec.provider, model=spec.model)
            log.emit(
                spec.agent_id, "agent_finished", ok=True, session=spec.session, duration_seconds=0
            )
        return [AgentResult(s.agent_id, True, "Example", None) for s in specs]

    monkeypatch.setattr(ask, "run_agents", record)
    monkeypatch.setattr(launch, "spawn", lambda *_: pytest.fail("unexpected launch"))
    return sent


@pytest.fixture
def log(tmp_path: Path) -> Path:
    path = tmp_path / "prior" / EVENTS_FILE
    with EventLog(path) as writer:
        writer.emit("run", "run_started", mode="ask", question="Explain.", cwd=None)
        for model in MODELS:
            provider, _, tag = model.partition(":")
            writer.emit(provider, "agent_started", provider=provider, model=tag)
            writer.emit(provider, "agent_finished", ok=True, session=f"private-{provider}")
        writer.emit("run", "run_finished", ok=True)
    return path


def change(path: Path, field: str) -> None:
    rows = list(read_events(path))
    if field == "unfinished":
        rows.pop()
    elif field == "failed":
        rows[-1]["ok"] = False
    elif field == "stopped":
        rows[-1]["stopped"] = True
    elif field == "paused":
        rows[-1]["state"] = "paused"
    elif field == "project":
        rows[0]["cwd"] = str(path.parent)
    elif field == "mode":
        rows[0]["mode"] = "flow"
    elif field == "missing":
        del rows[-2]["session"]
    elif field == "session":
        rows[-2]["session"] = "private-other"
    elif field == "question":
        rows[0]["question"] = "Different conversation"
    elif field == "bad_seq":
        rows[1]["seq"] = "not a number"
    else:
        raise AssertionError(field)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


@pytest.mark.parametrize(
    "field", ["unfinished", "failed", "stopped", "paused", "project", "mode", "missing"]
)
def test_only_completed_successful_questions_can_be_continued(
    tmp_path: Path, log: Path, field: str
) -> None:
    change(log, field)
    with pytest.raises(ArenaError):
        recipe.propose(tmp_path, FOLLOW)


@pytest.mark.parametrize(
    "field", ["project", "missing", "session", "failed", "question", "bad_seq"]
)
def test_changed_conversation_fails_before_queue_start_or_dispatch(
    tmp_path: Path,
    log: Path,
    dispatched: list[AgentSpec],
    capsys: pytest.CaptureFixture[str],
    field: str,
) -> None:
    request = recipe.propose(tmp_path, FOLLOW)["request"]
    queued = jobs.add(tmp_path, request)
    argv, _ = launch.prepare(tmp_path, request)
    assert "private-" not in json.dumps([request, queued, argv])
    change(log, field)
    for validate in (launch.check, launch.prepare, jobs.add):
        with pytest.raises(ArenaError):
            validate(tmp_path, request)
    assert jobs.work(tmp_path, patience=0.01) == 0
    [item] = jobs.snapshot(tmp_path)["items"]
    assert item["state"] == "failed" and "private-" not in item["note"]
    assert cli.main(argv[3:]) == 2
    assert "private-" not in capsys.readouterr().err
    assert not dispatched and not list(tmp_path.glob("*-ask-*"))


def test_changed_digest_requires_fresh_approval(tmp_path: Path, log: Path) -> None:
    before = recipe.propose(tmp_path, FOLLOW)["request"]
    change(log, "session")
    after = recipe.propose(tmp_path, FOLLOW)["request"]
    assert before["revision"] != after["revision"]
    with pytest.raises(ArenaError):
        launch.check(tmp_path, {**after, "revision": before["revision"]})
    for field in ("continuation_digest", "revision"):
        with pytest.raises(ArenaError):
            launch.check(tmp_path, {k: v for k, v in after.items() if k != field})
    launch.check(tmp_path, after)


def test_worker_and_cli_use_only_the_selected_sessions(
    tmp_path: Path, log: Path, dispatched: list[AgentSpec]
) -> None:
    change(log, "project")
    cwd = log.parent
    plan = recipe.propose(tmp_path, {**FOLLOW, "cwd": str(cwd)})
    argv, _ = launch.prepare(tmp_path, plan["request"])
    assert cli.main(argv[3:]) == 0
    assert [s.session for s in dispatched] == ["private-codex", "private-claude"]
    assert all(s.cwd == cwd and s.access == "read" for s in dispatched)
    dispatched.clear()
    base = ["ask", "Next?", "--cwd", str(cwd), "--out", str(tmp_path), "--continue"]
    [second] = tmp_path.glob("*-ask-*")
    assert cli.main([*base, second.name, "--agent", MODELS[1]]) == 0
    [third] = set(tmp_path.glob("*-ask-*")) - {second}
    assert cli.main([*base, str(third), "--agent", "codex:missing"]) == 2
    assert cli.main([*base, str(third), "--agent", MODELS[1]]) == 0
    assert cli.main([*base, "", "--agent", MODELS[1]]) == 2
    assert [s.session for s in dispatched] == ["private-claude", "private-claude"]


def test_selected_subset_can_continue_when_another_model_has_no_session(
    tmp_path: Path, log: Path, dispatched: list[AgentSpec]
) -> None:
    change(log, "missing")
    plan = recipe.propose(tmp_path, {**FOLLOW, "models": MODELS[:1]})
    argv, _ = launch.prepare(tmp_path, plan["request"])
    assert cli.main(argv[3:]) == 0
    assert [s.session for s in dispatched] == ["private-codex"]
    assert (dispatched[0].cwd or tmp_path).name == "scratch"


def test_worker_rechecks_approved_question_and_checkout(
    tmp_path: Path, log: Path, dispatched: list[AgentSpec]
) -> None:
    change(log, "project")
    cwd = log.parent
    git(cwd, "init", "-q", "-b", "main")
    git(cwd, "commit", "--allow-empty", "-qm", "fixture")
    plan = recipe.propose(tmp_path, {**FOLLOW, "cwd": str(cwd)})
    argv, log_path = launch.prepare(tmp_path, plan["request"])
    log_path.with_suffix(".md").write_text("Changed question\n")
    assert cli.main(argv[3:]) == 2
    argv, _ = launch.prepare(tmp_path, plan["request"])
    git(cwd, "checkout", "-qb", "changed")
    assert cli.main(argv[3:]) == 2
    assert not dispatched and not list(tmp_path.glob("*-ask-*"))


def test_superseded_turn_is_rejected_from_preview_through_queued_and_prepared_work(
    tmp_path: Path, log: Path, dispatched: list[AgentSpec]
) -> None:
    original = recipe.propose(tmp_path, FOLLOW)["request"]
    jobs.add(tmp_path, original)
    queued_argv, _ = launch.prepare(tmp_path, original)
    subset = {**FOLLOW, "models": MODELS[:1]}
    newer = recipe.propose(tmp_path, subset)["request"]
    argv, _ = launch.prepare(tmp_path, newer)
    assert cli.main(argv[3:]) == 0
    [child] = tmp_path.glob("*-ask-*")
    with pytest.raises(ArenaError, match="latest"):
        recipe.propose(tmp_path, subset)
    with pytest.raises(ArenaError, match="latest"):
        launch.prepare(tmp_path, original)
    assert jobs.work(tmp_path, patience=0.01) == 0
    assert jobs.snapshot(tmp_path)["items"][0]["state"] == "failed"
    assert cli.main(queued_argv[3:]) == 2
    assert len(dispatched) == 1
    for follow in ({**subset, "continue": child.name}, {**FOLLOW, "models": MODELS[1:]}):
        current = recipe.propose(tmp_path, follow)["request"]
        argv, _ = launch.prepare(tmp_path, current)
        assert cli.main(argv[3:]) == 0
    assert [s.session for s in dispatched] == ["private-codex", "private-codex", "private-claude"]


def test_active_and_failed_turns_may_have_changed_provider_context(
    tmp_path: Path, log: Path
) -> None:
    with EventLog(tmp_path / "child" / EVENTS_FILE) as child:
        child.emit("run", "run_started", mode="ask", continues="prior", models=MODELS[:1])
        with pytest.raises(ArenaError, match="latest"):
            recipe.propose(tmp_path, FOLLOW)
        assert recipe.propose(tmp_path, {**FOLLOW, "models": MODELS[1:]})["ready"]
        child.emit("run", "run_finished", ok=False)
    with pytest.raises(ArenaError, match="latest"):
        recipe.propose(tmp_path, FOLLOW)


def test_two_workers_cannot_advance_the_same_turn(
    tmp_path: Path, log: Path, dispatched: list[AgentSpec], monkeypatch: pytest.MonkeyPatch
) -> None:
    requests = [recipe.propose(tmp_path, {**FOLLOW, "text": text}) for text in ("One", "Two")]
    commands = [launch.prepare(tmp_path, plan["request"])[0][3:] for plan in requests]
    read = ask.earlier_sessions
    ready = Barrier(2)

    def together(*args: Any, **kwargs: Any) -> ask.Conversation:
        prior = read(*args, **kwargs)
        ready.wait(timeout=5)
        return prior

    monkeypatch.setattr(ask, "earlier_sessions", together)
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(cli.main, commands)) == [0, 2]
    assert len(dispatched) == len(MODELS)
    assert len(list(tmp_path.glob("*-ask-*"))) == 1


def test_cli_ambiguous_run_name_needs_an_explicit_path(
    tmp_path: Path, log: Path, dispatched: list[AgentSpec], monkeypatch: pytest.MonkeyPatch
) -> None:
    other = tmp_path / "other" / "prior"
    other.mkdir(parents=True)
    (other / EVENTS_FILE).write_bytes(log.read_bytes())
    monkeypatch.chdir(other.parent)
    base = ["ask", "Next?", "--out", str(tmp_path), "--agent", MODELS[0], "--continue"]
    assert cli.main([*base, "prior"]) == 2 and not dispatched
    assert cli.main([*base, str(log.parent)]) == 0


def test_plain_folder_questions_are_read_only_and_bound_to_the_approved_directory(
    tmp_path: Path, dispatched: list[AgentSpec]
) -> None:
    folder = tmp_path / "Desktop" / "Folder & notes"
    folder.mkdir(parents=True)
    (folder / "notes.md").write_text("unchanged")
    root = tmp_path / "history"
    body = {"answer": True, "cwd": str(folder), "text": "Explain notes.md.", "models": MODELS[:1]}
    first = recipe.propose(root, body)["request"]
    assert first["mode"] == "ask" and first["cwd"] == str(folder.resolve())
    assert not first.get("repo_head")
    unbound = {key: value for key, value in first.items() if key != "revision"}
    for validate in (launch.check, launch.prepare, jobs.add):
        with pytest.raises(ArenaError, match="Stale start request"):
            validate(root, unbound)
    argv, _ = launch.prepare(root, first)
    assert cli.main(argv[3:]) == 0
    assert [(s.cwd, s.access) for s in dispatched] == [(folder.resolve(), "read")]
    dispatched.clear()
    assert cli.main([*argv[3:], "--agent", MODELS[1]]) == 2 and not dispatched
    [previous] = root.glob("*-ask-*")
    assert {p.name for p in folder.iterdir()} == {"notes.md"}
    assert (folder / "notes.md").read_text() == "unchanged"
    dispatched.clear()
    jobs.add(root, first)
    folder.rename(tmp_path / "original")
    folder.mkdir()
    for validate in (launch.check, launch.prepare, jobs.add):
        with pytest.raises(ArenaError, match="Stale start request"):
            validate(root, first)
    assert jobs.work(root, patience=0.01) == 0
    assert jobs.snapshot(root)["items"][0]["state"] == "failed"
    assert cli.main(argv[3:]) == 2 and not dispatched
    assert recipe.propose(root, body)["revision"] != first["revision"]
    with pytest.raises(ArenaError, match="original project"):
        recipe.propose(root, {**body, "continue": previous.name})
    assert not list(folder.iterdir())
