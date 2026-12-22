"""Offline import task with a pre-existing planner failure and an unrelated repair."""

# ruff: noqa: F811 (shared fixtures are injected by name)
from __future__ import annotations

import sys
from pathlib import Path
from textwrap import indent
from typing import Any

import pytest

from agent_arena import build, cli, delivery
from agent_arena.errors import ArenaError
from agent_arena.history import History

from .test_build import install_scope_reviewer
from .test_flow import (  # noqa: F401
    APPROVE,
    PY,
    build_spec,
    events,
    go,
    install_codex,
    no_prices,
    repo,
    resume,
    sh,
)

IMPORT = '(work / "imports.py").write_text("batched")'
EXPAND = """
(work / "planner.py").write_text("fixed")
reply = 'Approved paths: ["imports.py","planner.py"]'
import subprocess
subprocess.run(["git","commit","-qam","fix unrelated issue"],cwd=work,check=True)
"""
PIN = "FAILED tests/test_it.py::test_pin"
MAC = pytest.mark.skipif(sys.platform != "darwin", reason="requires sandbox-exec")


@pytest.fixture
def spec(repo: Path) -> dict[str, Any]:
    (repo / "planner.py").write_text("old")
    (repo / "imports.py").write_text("single")
    (repo / "tests/test_it.py").write_text(
        "from pathlib import Path\n"
        "def test_pin(): assert Path('planner.py').read_text() == 'fixed'\n"
        "def test_import(): assert Path('imports.py').read_text() != 'broken'\n"
    )
    sh(repo, "add", "-A")
    sh(repo, "commit", "-qm", "base")
    spec = build_spec(repo)
    spec["task"] = "Batch large imports."
    spec["nodes"][2]["command"] = f"{PY} -m pytest -q"
    return spec


@MAC
def test_builder_reporting_success_without_edits_keeps_the_original_failed_gate(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    spec: dict[str, Any],
) -> None:
    install_codex(tmp_path, monkeypatch, 'reply = "It worked on another branch."')
    code, result = go(tmp_path, capsys, spec)
    assert code == 1 and not result["ok"] and result["calls"] == 2  # scripted plan and builder
    assert result["gates"] == {"tests": "fail", "review": "not run"}
    rows = events(result)
    (scope,) = [e for e in rows if e.get("what") == "scope"]
    (check,) = [e for e in rows if e["kind"] == "check"]
    base = sh(repo, "rev-parse", "HEAD").strip()
    assert scope["before"] == scope["revision"] == check["revision"] == base
    assert scope["paths"] == [] and scope["message"] == "No files changed"
    assert check["existing"] == [PIN] and check["repair_blocked"]
    folder = Path(result["run_dir"])
    saved = History(folder.parent).get(folder.name)
    assert saved and saved["resumable"] and not saved["revision"]
    assert "1 test still fails on main" in saved["baseline_failure"]
    assert saved["stop"]["what"].startswith("1 test ") and "original" not in saved["final"]
    with pytest.raises(ArenaError):
        delivery.recorded(folder)


@MAC
@pytest.mark.parametrize("mixed", [False, True])
def test_starting_failure_is_evidence_never_a_repair_order(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    spec: dict[str, Any],
    mixed: bool,
) -> None:
    action = IMPORT
    if mixed:
        action = (
            'if "Why the work came back" in prompt:\n'
            + indent(IMPORT + EXPAND, "    ")
            + 'else:\n    (work / "imports.py").write_text("broken")'
        )
    install_codex(tmp_path, monkeypatch, action)
    code, result = go(tmp_path, capsys, spec)
    assert code == 1 and not result["ok"]
    rows = events(result)
    (prior,) = [e for e in rows if e.get("what") == "baseline"]
    started = [e for e in rows if e["kind"] == "agent_started"]
    assert prior["seq"] < started[0]["seq"] and list(prior["failures"]) == [PIN]
    assert prior["revision"] == sh(repo, "rev-parse", "HEAD").strip()
    assert PIN in started[1]["task"] and "Never expand scope" in started[1]["system"]
    (check,) = [e for e in rows if e["kind"] == "check"]
    assert check["existing"] == [PIN] and check["status"] == "FAIL"
    assert result["gates"]["review"] == "not run"
    if not mixed:
        assert result["calls"] == 2 and check["repair_blocked"]  # plan, build
        assert "already fail" in result["reason"]
    else:
        assert result["calls"] == 3 and check["new"] == ["FAILED tests/test_it.py::test_import"]
        prompt = started[-1]["task"]
        assert (
            "Candidate-only failures" in prompt and "Pre-existing failures, do not repair" in prompt
        )
        assert "Scope approval required" in result["reason"] and "planner.py" in result["reason"]
        scope = [e for e in rows if e.get("what") == "scope"][-1]
        assert scope["outside"] == ["planner.py"]
        assert sh(repo, "show", scope["revision"] + ":planner.py") == "fixed"
        # A saved run with a wider second commit must also fail before reopening the lane.
        folder = Path(result["run_dir"])
        files = [folder / "events.jsonl", folder / "state.json"]
        original = [p.read_bytes() for p in files]
        assert cli.main(["flow", "--resume", str(folder), "--out", str(folder.parent)]) == 2
        assert "Scope approval required" in capsys.readouterr().err
        assert [p.read_bytes() for p in files] == original
    assert (repo / "planner.py").read_text() == "old"


@MAC
def test_environment_blocks_even_planning_and_can_be_rechecked(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    spec: dict[str, Any],
) -> None:
    ready = tmp_path / "ready"
    (repo / "tests/test_it.py").write_text(
        "from pathlib import Path\ndef test_access():\n"
        f"    if not Path({str(ready)!r}).exists(): Path({str(tmp_path / 'outside')!r}).touch()\n"
    )
    sh(repo, "commit", "-qam", "requires fixture")
    install_codex(tmp_path, monkeypatch, IMPORT)
    code, result = go(tmp_path, capsys, spec)
    assert code == 1 and result["calls"] == 0 and result["resumable"]
    assert "sandbox blocked access" in result["reason"] and "before building" in result["reason"]
    assert not any(e["kind"] in ("agent_started", "check") for e in events(result))
    ready.touch()
    code, again = resume(tmp_path, capsys, result["run_dir"])
    assert code == 0 and again["calls"] == 3
    assert [e["status"] for e in events(again) if e.get("what") == "baseline"] == ["FAIL", "PASS"]
    with pytest.raises(ArenaError, match="independent"):
        delivery.recorded(Path(again["run_dir"]))  # scripted approval


def test_explicit_paths_restrict_first_write_even_if_agent_commits_and_claims_permission(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    spec: dict[str, Any],
) -> None:
    spec["task"] += '\nApproved paths: ["imports.py"]'
    install_codex(tmp_path, monkeypatch, IMPORT + "\n" + EXPAND)
    code, result = go(tmp_path, capsys, spec)
    assert code == 1 and "Scope approval required" in result["reason"]
    assert not any(e["kind"] == "check" for e in events(result))
    with pytest.raises(ArenaError):
        build.approved_paths('Approved paths: ["../planner.py"]')


@pytest.mark.parametrize(
    "verdict",
    [
        APPROVE,
        '{"approved":true,"scope_ok":1,"findings":[]}',
        None,  # independent CLI stand-in inspects the diff
    ],
)
def test_green_tests_still_need_a_positive_scope_verdict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    spec: dict[str, Any],
    verdict: str | None,
) -> None:
    install_codex(tmp_path, monkeypatch, IMPORT + "\n" + EXPAND)
    if verdict is None:
        install_scope_reviewer(tmp_path)
        spec["nodes"][3] = dict(
            id="review", kind="review", model="claude:fixture", independent=True
        )
    else:
        spec["nodes"][3]["script"] = [verdict]
    spec["edges"].pop()  # no retry on rejection
    code, result = go(tmp_path, capsys, spec)
    assert code != 0 and result["gates"]["tests"] == "pass" and not result["ok"]
    reviewer = next(
        e for e in events(result) if e["kind"] == "agent_started" and e["step"] == "review"
    )
    if verdict is None:
        assert reviewer["provider"] == "claude" and reviewer["access"] == "read"
        assert "Unrelated planner change" in result["reason"]
    assert "Reject unrelated" in reviewer["system"]
    assert all(
        text in reviewer["task"]
        for text in (spec["task"], "imports.py", "planner.py", reviewer["revision"])
    )
    if sys.platform == "darwin":
        assert PIN in reviewer["task"]
    with pytest.raises(ArenaError):
        delivery.recorded(Path(result["run_dir"]))
