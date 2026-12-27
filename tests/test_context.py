"""The project's shared record: what is kept, what an agent is given, and what stays behind.

Agents here are stand-ins (see test_flow.py). The real tools are in test_live.py.
"""

# ruff: noqa: F811  (fixtures are imported by name and then asked for by name)
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_arena import cli, context, flow
from agent_arena.errors import ArenaError

from .test_flow import (  # noqa: F401  (fixtures used by name)
    APPROVE,
    IS_RIGHT,
    RIGHT_AT_ONCE,
    build_spec,
    events,
    go,
    install_codex,
    no_prices,
    repo,
    sh,
)


@pytest.fixture
def store(tmp_path: Path) -> context.Store:
    return context.Store(tmp_path / "_context" / "shop.jsonl")


def test_a_record_says_where_it_came_from_and_the_same_thing_is_not_kept_twice(
    store: context.Store,
) -> None:
    source = {"run": "r1", "step": "plan", "by": "claude:haiku"}
    first = store.add("decision", "Percentages outside 0 to 100 raise ValueError", source=source)
    again = store.add("decision", "Percentages outside 0 to 100 raise ValueError", source=source)
    assert first["id"] == again["id"] and len(store.records()) == 1
    assert first["source"] == source and first["scope"] == "project" and first["time"]
    assert store.get(first["id"]) == first and store.get("nope") is None
    newer = store.add(
        "decision", "Percentages outside 0 to 100 are clamped", supersedes=first["id"]
    )
    assert [record["id"] for record in store.shared()] == [newer["id"]]  # the old one is replaced
    with pytest.raises(ArenaError, match="a record is one of"):
        store.add("gossip", "x")
    with pytest.raises(ArenaError, match="needs a title"):
        store.add("note", "   ")


def test_secrets_are_taken_out_and_private_records_are_never_given_or_exported(
    store: context.Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEPLOY_TOKEN", "abcd1234efgh5678")
    kept = store.add(
        "note",
        "How to deploy",
        "Run deploy with token = sk-ant-REALLYSECRETKEY123456 or abcd1234efgh5678, "
        "password: hunter2hunter2 and key AKIAABCDEFGHIJKLMNOP.",
    )
    for secret in ("sk-ant-", "abcd1234efgh5678", "hunter2", "AKIAABCDEFGHIJKLMNOP"):
        assert secret not in json.dumps(store.records())
    assert kept["body"].count("[removed: it looked like a secret]") == 4
    store.add("note", "Leo's own reminder", scope="private")
    assert len(store.records()) == 2 and [r["title"] for r in store.shared()] == ["How to deploy"]
    assert context.select(store.shared(), words="reminder deploy") == store.shared()
    bundle = context.export_bundle(store)
    assert [r["title"] for r in bundle["records"]] == ["How to deploy"]


def test_an_agent_is_given_what_bears_on_its_work_not_the_whole_record(
    store: context.Store,
) -> None:
    decision = store.add(
        "decision", "Money is held in whole pence, never floats", paths=["shop.py"]
    )
    tests = store.add(
        "verification", "tests passed", "7 passed", paths=["shop.py"], revision="1a2b3c4d5e"
    )
    store.add("handoff", "docs: README rewritten", "Nothing to do with code.", paths=["README.md"])
    store.add("artifact", "Delivered the logo", paths=["logo.svg"], source={"run": "this-run"})
    for number in range(30):
        store.add("verification", f"lint passed, time {number}", "x" * 200, paths=["shop.py"])
    records = store.shared()
    chosen = context.select(
        records, words="Add tax to the shop totals", paths=["shop.py"], budget=900
    )
    ids = [record["id"] for record in chosen]
    assert decision["id"] in ids and len(chosen) < 8  # the decision, and only what fits
    assert sum(len(context.line_of(record)) for record in chosen) <= 900
    assert not any("README" in record["title"] or "logo" in record["title"] for record in chosen)
    # Something tied to nothing in the work is left out, unless it is a decision or the objective.
    unrelated = context.select(records, words="rewrite the changelog", paths=["CHANGES.md"])
    assert [record["id"] for record in unrelated] == [decision["id"]]
    assert context.select(records, words="logo", skip_run="this-run", kinds=("artifact",)) == []
    text = context.render([decision, tests], len(records))
    assert "2 of 34 entries" in text and "at 1a2b3c4d" in text and decision["id"] in text
    assert context.render([], 5) == ""


def test_instructions_and_skills_come_from_the_repository_as_the_standards_keep_them(
    tmp_path: Path,
) -> None:
    assert context.instructions(tmp_path) == "" and context.skills(tmp_path) == []
    (tmp_path / "AGENTS.md").write_text("# Rules\nAlways run the tests.\n")
    skill = tmp_path / ".agents" / "skills" / "release-notes"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: release-notes\ndescription: >\n  Write release notes from the commits\n"
        "  since the last tag.\n---\n\n# Release notes\nSteps...\n"
    )
    other = tmp_path / ".claude" / "skills" / "release-notes"
    other.mkdir(parents=True)
    (other / "SKILL.md").write_text("---\nname: release-notes\ndescription: A copy.\n---\n")
    (tmp_path / ".claude" / "skills" / "broken").mkdir()
    (tmp_path / ".claude" / "skills" / "broken" / "SKILL.md").write_text("no front matter\n")
    assert context.instructions(tmp_path) == "# Rules\nAlways run the tests."
    assert context.skills(tmp_path) == [
        {
            "name": "release-notes",
            "description": "Write release notes from the commits since the last tag.",
            "path": ".agents/skills/release-notes/SKILL.md",
        }
    ]
    assert ".agents/skills/release-notes/SKILL.md" in context.render_skills(
        context.skills(tmp_path)
    )
    bundle = context.export_bundle(context.Store(tmp_path / "s.jsonl"), tmp_path)
    assert bundle["instructions"] == {"file": "AGENTS.md", "text": "# Rules\nAlways run the tests."}
    assert bundle["skills"][0]["name"] == "release-notes" and bundle["version"] == 1


def test_a_bundle_carries_the_shared_record_to_another_store_and_keeps_where_it_came_from(
    store: context.Store, tmp_path: Path
) -> None:
    store.add("decision", "Use ISO dates", source={"run": "r1", "by": "claude:haiku"})
    store.add("note", "private thought", scope="private")
    bundle = json.loads(json.dumps(context.export_bundle(store)))
    other = context.Store(tmp_path / "elsewhere.jsonl")
    assert context.import_bundle(other, bundle) == 1 and context.import_bundle(other, bundle) == 0
    (carried,) = other.records()
    assert carried["title"] == "Use ISO dates" and carried["source"]["by"] == "claude:haiku"
    assert carried["source"]["imported"] == bundle["exported"] and carried["scope"] == "project"
    with pytest.raises(ArenaError, match="not a context bundle"):
        context.import_bundle(other, {"something": "else"})


PLAN = (
    "Write answer.txt.\n\n## Decisions\n"
    "- Answers are kept in answer.txt at the top of the repository.\n"
    "- An answer is one lower-case word with no newline.\n"
)


def test_a_run_writes_down_what_it_learned_and_the_next_run_on_the_project_is_given_it(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_AT_ONCE)
    (repo / "AGENTS.md").write_text("Keep every file ASCII.\n")
    skill = repo / ".agents" / "skills" / "answers"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: answers\ndescription: How answers are checked.\n---\n"
    )
    sh(repo, "add", "-A")
    sh(repo, "commit", "-q", "-m", "instructions and a skill")
    first = build_spec(repo)
    first["nodes"][0]["script"] = [PLAN]
    code, result = go(tmp_path, capsys, first)
    assert code == 0
    run = Path(result["run_dir"]).name
    store = context.Store(context.store_path(tmp_path / "runs", repo))
    records = store.records()
    kinds = [record["kind"] for record in records]
    assert kinds.count("decision") == 2 and kinds.count("verification") == 2
    assert {"objective", "plan", "handoff", "artifact"} <= set(kinds)
    tip = sh(repo, "rev-parse", result["branch"]).strip()
    by_kind = {record["kind"]: record for record in records}
    assert by_kind["handoff"]["revision"] == tip and "answer.txt" in by_kind["handoff"]["paths"]
    assert by_kind["artifact"]["revision"] == tip
    assert by_kind["decision"]["source"] == {"run": run, "step": "plan", "by": "scripted:default"}
    checked = [r for r in records if r["kind"] == "verification"]
    assert {(r["title"], r["source"]["by"], r["revision"]) for r in checked} == {
        ("tests passed", "a command", tip),
        ("review passed", "scripted:default", tip),
    }
    # The run that wrote them was not handed them back: its own steps were told directly.
    assert not [e for e in events(result) if e["kind"] == "step_started" and e.get("context")]
    # Every agent got the project's own instructions and skills, whatever its provider.
    for started in [e for e in events(result) if e["kind"] == "agent_started"]:
        # (a tool that reads AGENTS.md itself is not given it twice)
        assert ("Keep every file ASCII." in started["system"]) == (
            started["provider"] not in flow.LOADS_AGENTS_MD
        )
        assert (
            "answers: How answers are checked. (.agents/skills/answers/SKILL.md)"
            in started["system"]
        )

    second = build_spec(repo)
    second["task"] = "Write the right answer again, in answer.txt."
    code, again = go(tmp_path, capsys, second)
    assert code == 0
    told = {
        e["step"]: e["context"]
        for e in events(again)
        if e["kind"] == "step_started" and e.get("context")
    }
    assert set(told) == {"plan", "build", "review"}  # the agents; a command is told nothing
    decisions = {record["id"] for record in records if record["kind"] == "decision"}
    assert decisions <= set(told["build"]["ids"]) and told["build"]["of"] == len(records)
    builder = next(
        e for e in events(again) if e["agent"] == "b1.build-1" and e["kind"] == "agent_started"
    )
    assert "## What is already known about this project" in builder["task"]
    assert "An answer is one lower-case word with no newline." in builder["task"]
    # ... each with where it came from: who said it, and which commit it is about.
    assert "· by scripted:default]" in builder["task"] and f"at {tip[:8]}" in builder["task"]
    counted = context.measure(Path(again["run_dir"]))
    assert counted["state"] == "passed" and counted["steps_given_context"] == 3
    assert counted["context_chars"] == sum(step["chars"] for step in told.values())
    assert 0 < counted["repeated_chars"] < counted["context_chars"]

    # Given everything instead, the same run is told more; given nothing, it is told nothing
    # and writes nothing.
    code, everything = go(tmp_path, capsys, {**second, "context": "all"})
    assert context.measure(Path(everything["run_dir"]))["context_chars"] >= counted["context_chars"]
    before = len(store.records())
    code, nothing = go(tmp_path, capsys, {**second, "context": "none"})
    assert code == 0 and context.measure(Path(nothing["run_dir"]))["context_chars"] == 0
    assert len(store.records()) == before
    started = next(e for e in events(nothing) if e["kind"] == "agent_started")
    assert "Keep every file ASCII." not in started["system"]


def test_the_record_can_be_read_added_to_and_carried_from_a_terminal(
    repo: Path, tmp_path: Path, capsys: Any
) -> None:
    base = ["--repo", str(repo), "--out", str(tmp_path / "runs")]
    assert (
        cli.main(["context", "add", "decision", "Dates", "are", "ISO", "--path", "a.py", *base])
        == 0
    )
    assert "Recorded as c" in capsys.readouterr().out
    assert cli.main(["context", "add", "note", "mine", "--private", *base]) == 0
    capsys.readouterr()
    assert cli.main(["context", "show", *base]) == 0
    shown = capsys.readouterr().out
    assert "1 of 1 shared entries" in shown and "Dates are ISO" in shown and "mine" not in shown
    assert (
        cli.main(["context", "search", "ISO", *base]) == 0
        and "Dates are ISO" in capsys.readouterr().out
    )
    bundle = tmp_path / "bundle.json"
    assert cli.main(["context", "export", "--to", str(bundle), *base]) == 0
    capsys.readouterr()
    assert (
        cli.main(
            ["context", "import", str(bundle), "--name", "copy", "--out", str(tmp_path / "runs")]
        )
        == 0
    )
    assert "1 new entries." in capsys.readouterr().out
    assert cli.main(["context", "add", "gossip", "x", *base]) == 2
    assert "a record is one of" in capsys.readouterr().err
    assert cli.main(["context", "measure", "no-such-run", *base]) == 2


def test_a_builder_is_started_with_the_record_as_tools_where_they_are_known_to_work(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    monkeypatch.setattr(flow, "CONTEXT_TOOLS_WORK", frozenset({"codex"}))
    seen = tmp_path / "argv.txt"
    install_codex(
        tmp_path,
        monkeypatch,
        f'Path({str(seen)!r}).write_text(" ".join(sys.argv))\n' + RIGHT_AT_ONCE,
    )
    code, result = go(tmp_path, capsys, build_spec(repo))
    assert code == 0
    line = seen.read_text()
    path = context.store_path(tmp_path / "runs", repo)
    assert "mcp_servers.context.command" in line and str(path) in line
    builder = next(
        e for e in events(result) if e["agent"] == "b1.build-1" and e["kind"] == "agent_started"
    )
    assert "context_search and context_get tools" in builder["system"]


def test_import_skips_private_records_and_redacts_provenance(
    store: context.Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = "this-is-a-test-secret"
    monkeypatch.setenv("TEST_ACCESS_TOKEN", marker)
    records = [
        {"kind": "note", "title": "private", "scope": "private"},
        {
            "kind": "note",
            "title": "share",
            "paths": [marker],
            "revision": marker,
            "source": {"by": marker},
        },
    ]
    assert context.import_bundle(store, {"records": records}) == 1
    assert marker not in json.dumps(context.export_bundle(store))
    with pytest.raises(ArenaError, match="version"):
        context.import_bundle(store, {"version": 2, "records": records})


def test_import_rejects_conflicting_scopes_before_adding_anything(tmp_path: Path) -> None:
    bundle = tmp_path / "bundle.json"
    bundle.write_text(
        '{"records":[{"kind":"note","title":"First"},'
        '{"kind":"note","title":"Private","scope":"private","scope":"project"}]}'
    )
    args = ["--name", "copy", "--out", str(tmp_path)]
    assert cli.main(["context", "import", str(bundle), *args]) == 2
    assert context.Store(context.store_path(tmp_path, None, "copy")).records() == []
