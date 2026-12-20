from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agent_arena import launch, recipe
from agent_arena.errors import ArenaError

from .conftest import git

CODEX, CLAUDE = "codex:gpt-6.2-astra", "claude:sonnet"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "shop"
    (path / "tests").mkdir(parents=True)
    (path / "shop.py").write_text("def total(items):\n    return sum(items)\n")
    (path / "tests" / "test_shop.py").write_text(
        "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_it(self):\n        pass\n"
    )
    git(path, "init", "-q", "-b", "main")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "start")
    return path


@pytest.fixture(autouse=True)
def both_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    """Claude Code and Codex installed; python3 without pytest (the stricter case)."""
    ready = [{"id": "claude", "ready": True}, {"id": "codex", "ready": True}]
    monkeypatch.setattr(recipe.catalog, "providers", lambda: ready)
    monkeypatch.setattr(recipe, "can_import", lambda python, module: False)
    usual = {"codex": CODEX, "claude": CLAUDE}
    monkeypatch.setattr(recipe, "usual_model", lambda provider: usual[provider])


def propose(tmp_path: Path, **body: Any) -> dict[str, Any]:
    return recipe.propose(tmp_path / "runs", body)


def titles(plan: dict[str, Any]) -> list[str]:
    return [stage["title"] for stage in plan["stages"]]


def test_with_a_repository_the_default_is_one_builder_and_a_reviewer(
    tmp_path: Path, repo: Path
) -> None:
    plan = propose(tmp_path, text="Add a discount", repo=str(repo))
    assert (plan["kind"], plan["style"], plan["ready"]) == ("build", "pair", True)
    assert titles(plan) == ["Build", "Test", "Review", "Improve", "Result"]
    request = plan["request"]
    assert (request["agent"], request["review"], request["plan"]) == (CODEX, CLAUDE, "")
    assert request["checks"] == "tests=python3 -m unittest discover -s tests -q"  # no pytest here
    assert plan["checks"]["source"] == "found in the project" and plan["calls"] == 8
    assert plan["models"] == [CODEX, CLAUDE] and Path(plan["repo"]).resolve() == repo.resolve()


def test_a_team_plans_builds_in_parallel_and_is_reviewed_across_providers(
    tmp_path: Path, repo: Path
) -> None:
    plan = propose(tmp_path, text="Add a discount", repo=str(repo), team="team", rounds=2)
    assert titles(plan) == ["Plan", "Build", "Test", "Review", "Improve", "Result"]
    request = plan["request"]
    assert request["plan"] == CLAUDE  # a second pair of eyes: not the first builder
    assert request["agent"] == f"{CODEX},{CLAUDE}" and request["builders"] == 2
    assert request["review"] == f"{CODEX},{CLAUDE}"  # each is reviewed by the other provider
    assert plan["calls"] == 1 + 2 * 2 * 2
    # the order the models were picked in does not decide who builds
    again = propose(tmp_path, text="x", repo=str(repo), team="team", models=[CLAUDE, CODEX])
    assert again["request"]["agent"] == f"{CODEX},{CLAUDE}"
    # Effort for a seat that differs is carried into the request and onto the command line.
    assert "efforts" not in request
    efforts = {"plan": "high", "b2": "low"}
    tuned = propose(tmp_path, text="x", repo=str(repo), team="team", efforts=efforts)
    assert tuned["request"]["efforts"] == efforts
    argv = launch.command(tmp_path, tuned["request"], tmp_path / "request.md")
    assert [argv[i + 1] for i, word in enumerate(argv) if word == "--effort-for"] == [
        "plan=high",
        "b2=low",
    ]
    with pytest.raises(ArenaError, match="a seat is plan, review"):
        launch.command(tmp_path, {**tuned["request"], "efforts": {"lead": "high"}}, tmp_path)


def test_solo_and_explicit_roles(tmp_path: Path, repo: Path) -> None:
    solo = propose(tmp_path, text="x", repo=str(repo), team="solo")
    assert titles(solo) == ["Build", "Test", "Improve", "Result"]
    assert solo["request"]["review"] == ""
    one = propose(tmp_path, text="x", repo=str(repo), models=CLAUDE)  # nobody to pair with
    assert one["style"] == "solo" and one["request"]["agent"] == CLAUDE
    custom = propose(
        tmp_path, text="x", repo=str(repo), agent="claude:opus, claude:sonnet", plan="", review=""
    )
    assert custom["request"]["agent"] == "claude:opus,claude:sonnet"
    assert custom["request"]["builders"] == 2 and custom["request"]["review"] == ""
    with pytest.raises(ArenaError, match="provider must be one of"):
        propose(tmp_path, text="x", repo=str(repo), agent="openai:gpt")  # cannot edit files
    with pytest.raises(ArenaError, match="Claude Code or Codex"):
        propose(tmp_path, text="x", repo=str(repo), models=["openai:gpt"])


def test_checks_come_from_the_user_then_the_last_build_then_the_files(
    tmp_path: Path, repo: Path
) -> None:
    root = tmp_path / "runs"
    recipe.projects.remember(root, str(repo), {"checks": ["unit=make test"]})
    remembered = propose(tmp_path, text="x", repo=str(repo))
    assert remembered["checks"] == {
        "lines": ["unit=make test"],
        "source": "as in the last build here",
        "untested": False,
    }
    mine = propose(tmp_path, text="x", repo=str(repo), checks="a=true\n\nb=false\n")
    assert mine["checks"]["lines"] == ["a=true", "b=false"]
    assert mine["checks"]["source"] == "your command"
    with pytest.raises(ArenaError, match="name=command"):
        propose(tmp_path, text="x", repo=str(repo), checks="just run the tests")


def test_review_only_marker_cannot_replace_the_next_builds_tests(
    tmp_path: Path, repo: Path
) -> None:
    recipe.projects.remember(tmp_path / "runs", str(repo), {"checks": [recipe.UNTESTED]})
    plan = propose(tmp_path, text="Fix the calculator. Require independent review.", repo=str(repo))
    (check,) = (n for n in plan["request"]["spec"]["nodes"] if n["kind"] == "check")
    assert check["command"] == "python3 -m unittest discover -s tests -q"


def test_available_models_are_not_an_instruction_to_launch_every_builder(
    tmp_path: Path, repo: Path
) -> None:
    available = [f"codex:variant{i}" for i in range(18)] + [CODEX, CLAUDE]
    request = {"repo": str(repo), "text": "Fix shop.py.", "available_models": available}
    spec = recipe.prepare_workflow(tmp_path, {**request, "name": "parallel"})["spec"]
    builder = next(n for n in spec["nodes"] if n["kind"] == "build")
    assert builder["takes"] == 2 and builder["models"] == [CODEX, CLAUDE]
    chosen = {**request, "name": "engineering", "agent": ["codex:variant8"]}
    plan, build, _, review, _ = recipe.prepare_workflow(tmp_path, chosen)["spec"]["nodes"]
    assert build["model"] == "codex:variant8"
    assert plan["kind"] == "plan" and review["kind"] == "review"
    chosen["agent"] = [CLAUDE]
    _, build, _, review, _ = recipe.prepare_workflow(tmp_path, chosen)["spec"]["nodes"]
    assert build["model"] == CLAUDE and review["model"] == CODEX


def test_a_project_with_no_runnable_tests_needs_a_command_or_a_reviewer(
    tmp_path: Path, repo: Path
) -> None:
    pytest_style = "def test_it():\n    assert True\n"
    (repo / "tests" / "test_shop.py").write_text(pytest_style)
    plan = propose(tmp_path, text="x", repo=str(repo))
    assert not plan["ready"] and "cannot be run from here" in plan["problems"][0]
    relying = propose(tmp_path, text="x", repo=str(repo), untested=True)
    assert relying["ready"] and relying["request"]["checks"] == recipe.UNTESTED
    assert "nothing is tested" in relying["stages"][1]["what"]
    alone = propose(tmp_path, text="x", repo=str(repo), untested=True, team="solo")
    assert not alone["ready"] and "nothing would judge" in alone["problems"][0]


def test_detection_prefers_an_interpreter_that_has_pytest(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    own = repo / ".venv" / "bin" / "python"
    own.parent.mkdir(parents=True)
    own.write_text("")
    monkeypatch.setattr(recipe, "can_import", lambda python, module: python == str(own))
    assert recipe.detect_checks(repo) == [f"tests={own} -m pytest -q"]
    monkeypatch.setattr(recipe, "can_import", lambda python, module: python == "python3")
    assert recipe.detect_checks(repo) == ["tests=python3 -m pytest -q"]
    node = tmp_path / "web"
    node.mkdir()
    (node / "package.json").write_text('{"scripts": {"test": "node --test"}}')
    assert recipe.detect_checks(node) == ["tests=npm test --silent"]
    (node / "package.json").write_text('{"scripts": {"build": "tsc"}}')
    assert recipe.detect_checks(node) == []  # no test script is not a test command


def test_without_a_repository_the_models_answer(tmp_path: Path) -> None:
    both = propose(tmp_path, text="Why is the sky blue?")
    assert (both["kind"], both["calls"]) == ("ask", 2)
    asked = {"mode": "ask", "text": "Why is the sky blue?", "agents": f"{CLAUDE} {CODEX}"}
    assert both["request"] == asked
    solo = propose(tmp_path, text="Why?", team="solo")
    assert solo["request"]["agents"] == CLAUDE  # Claude leads when it is there
    swarm = propose(tmp_path, text="Why?", team="team", layers="1,2", code=False)
    assert swarm["kind"] == "swarm" and titles(swarm) == ["Plan", "Work", "Answer"]
    assert swarm["request"]["models"] == [CLAUDE, f"{CLAUDE},{CODEX}"]
    assert swarm["request"]["code"] is False and swarm["calls"] == 4  # 3 agents and one plan
    # The proposal says who would be in it, so the team can be drawn before it starts.
    assert [(row["id"], row["role"]) for row in swarm["tree"]] == [
        ("lead", "lead"),
        ("lead.1", "worker"),
        ("lead.2", "worker"),
    ]
    # The lead and the workers can each be named outright.
    named = propose(tmp_path, text="Why?", team="team", layers="1,2", lead=CODEX, workers=[CLAUDE])
    assert named["request"]["models"] == [CODEX, CLAUDE]
    assert [row["provider"] for row in named["tree"]] == ["codex", "claude", "claude"]
    with pytest.raises(ArenaError, match="lead"):
        propose(tmp_path, text="Why?", team="team", lead="nobody:x")
    assert not propose(tmp_path, text=" ")["ready"]


def test_nothing_ready_and_bad_input_are_said_plainly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ArenaError, match="not a Git repository"):
        propose(tmp_path, text="x", repo=str(tmp_path))
    with pytest.raises(ArenaError, match="team must be one of"):
        propose(tmp_path, text="x", team="crowd")
    monkeypatch.setattr(recipe.catalog, "providers", lambda: [])
    with pytest.raises(ArenaError, match="No model is ready"):
        propose(tmp_path, text="x")


def test_try_checks_runs_them_on_the_project_as_it_is(tmp_path: Path, repo: Path) -> None:
    import sys

    passing = f"ok={sys.executable} -c pass"
    failing = f"no={sys.executable} -c \"import sys; sys.exit('broken on purpose')\""
    results = recipe.try_checks(str(repo), [passing, failing])
    assert [(item["name"], item["status"]) for item in results] == [("ok", "PASS"), ("no", "FAIL")]
    assert "broken on purpose" in results[1]["detail"]
    assert git(repo, "status", "--porcelain") == ""
    assert git(repo, "worktree", "list").count("\n") == 0  # the scratch checkout is gone
    with pytest.raises(ArenaError, match="no check"):
        recipe.try_checks(str(repo), [])


def test_unittest_mock_does_not_make_pytest_tests_discoverable_by_unittest(repo: Path) -> None:
    (repo / "tests/test_example.py").write_text(
        "from unittest.mock import Mock\n\ndef test_something(): assert Mock()\n"
    )
    assert recipe.detect_checks(repo) == []


def test_node_commands_use_known_managers_and_decline_ambiguous_locks(tmp_path: Path) -> None:
    package = tmp_path / "package.json"
    package.write_text('{"scripts": {"test": "node --test"}}')
    (tmp_path / "pnpm-lock.yaml").touch()
    assert recipe.detect_checks(tmp_path) == ["tests=pnpm test"]
    (tmp_path / "yarn.lock").touch()
    assert recipe.detect_checks(tmp_path) == []
    package.write_text('{"scripts": {"test": "node --test"}, "packageManager": "yarn@4"}')
    assert recipe.detect_checks(tmp_path) == ["tests=yarn test"]
    package.write_text('{"scripts": {"test": "node --test"}, "packageManager": "custom"}')
    assert recipe.detect_checks(tmp_path) == []


def test_nested_pytest_files_must_not_be_ignored_by_discovery(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    extra = repo / "tests" / "nested" / "example_test.py"
    extra.parent.mkdir()
    extra.write_text("def test_value(): assert True")
    assert recipe.detect_checks(repo) == []
    monkeypatch.setattr(recipe, "can_import", lambda python, module: True)
    assert recipe.detect_checks(repo) == ["tests=python3 -m pytest -q"]


def test_test_prefix_directories_keep_pytest_and_block_incomplete_unittest(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = repo / "tests_integration"
    other.mkdir()
    (other / "test_contract.py").write_text("def test_contract(): assert True")
    assert recipe.detect_checks(repo) == []
    (repo / "tests").rename(repo / "unit")
    assert recipe.has_python_tests(repo)
    (repo / "package.json").write_text('{"scripts":{"test":"node --test"}}')
    assert recipe.detect_checks(repo) == []  # npm alone would omit the Python suite
    monkeypatch.setattr(recipe, "can_import", lambda python, module: True)
    assert recipe.detect_checks(repo) == [
        "tests=python3 -m pytest -q",
        "javascript=npm test --silent",
    ]


def test_unittest_fallback_must_not_miss_part_of_a_suite(repo: Path) -> None:
    tests = repo / "tests"
    other = tests / "test_class.py"
    other.write_text(
        "from unittest.mock import Mock\nclass TestFoo:\n    def test_bad(self): assert False\n"
    )
    assert recipe.detect_checks(repo) == []
    other.unlink()
    nested = tests / "nested"
    nested.mkdir()
    (nested / "test_example.py").write_bytes((tests / "test_shop.py").read_bytes())
    assert recipe.detect_checks(repo) == []
    (nested / "__init__.py").touch()
    assert recipe.detect_checks(repo) == ["tests=python3 -m unittest discover -s tests -q"]


def test_mixed_suites_reach_the_plan_without_overriding_approved_commands(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    js = repo / "tests/js"
    js.mkdir()
    (js / "example.test.mjs").write_text(
        'import { test } from "node:test";\ntest("one", () => {});\n'
    )
    (repo / "Makefile").write_text("test:\n\tpython3 -m unittest && node --test\n")
    monkeypatch.setattr(recipe.shutil, "which", lambda tool: "/bin/" + tool)
    commands = ["tests=python3 -m unittest discover -s tests -q", "javascript=node --test"]
    assert recipe.detect_checks(repo) == commands
    request = {"name": "engineering", "repo": str(repo), "text": "Fix shop.py."}
    root = tmp_path / "runs"
    spec = recipe.prepare_workflow(root, request)["spec"]
    assert [n["command"] for n in spec["nodes"] if n["kind"] == "check"] == [
        line.split("=", 1)[1] for line in commands
    ]
    saved = {"checks": ["unit=make test", "e2e=make integration"], "protect": ["fixtures/*"]}
    recipe.projects.remember(root, str(repo), saved)
    assert recipe._project_settings(root, repo, {}) == (
        saved["checks"],
        "as in the last build here",
        saved["protect"],
    )
    assert recipe._project_settings(root, repo, {"checks": ["all=make check"]}) == (
        ["all=make check"],
        "your command",
        saved["protect"],
    )


def test_ambiguous_javascript_suite_cannot_leave_only_python_selected(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    js = repo / "tests"
    (js / "one.test.mjs").write_text('import { test } from "node:test";')
    (js / "two.test.js").write_text('test("requires a framework", () => {});')
    assert recipe.detect_checks(repo) == []
    (js / "two.test.js").write_text('const { test } = require("node:test");')
    monkeypatch.setattr(recipe.shutil, "which", lambda tool: None if tool == "node" else tool)
    assert recipe.detect_checks(repo) == []
    (repo / "package.json").write_text('{"scripts":{"test":"vitest"}}')
    (repo / "pnpm-lock.yaml").touch()
    (repo / "yarn.lock").touch()
    assert recipe.detect_checks(repo) == []


def test_mixed_root_manifests_keep_every_language_check(tmp_path: Path) -> None:
    (tmp_path / "go.mod").touch()
    (tmp_path / "Cargo.toml").touch()
    assert recipe.detect_checks(tmp_path) == ["tests=go test ./...", "rust=cargo test"]


def test_unavailable_unittest_cannot_fall_through_to_a_manifest(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (repo / "package.json").write_text('{"scripts":{"test":"node --test"}}')
    monkeypatch.setattr(recipe.shutil, "which", lambda tool: None)
    assert recipe.detect_checks(repo) == []


@pytest.mark.parametrize("manifest", ["{", '{"scripts":{"test":42}}'])
def test_unreadable_javascript_manifest_needs_explicit_checks(repo: Path, manifest: str) -> None:
    (repo / "package.json").write_text(manifest)
    assert recipe.detect_checks(repo) == []


@pytest.mark.parametrize(
    ("name", "config"),
    [
        ("pyproject.toml", '[tool.pytest.ini_options]\naddopts = "-q -ra"'),
        ("pyproject.toml", '[tool.pytest]\naddopts = ["-ra", "--quiet"]'),
        ("pytest.toml", '[pytest]\naddopts = ["-q"]'),
        (".pytest.ini", "[pytest]\naddopts =\n    --quiet"),
        ("setup.cfg", "[tool:pytest]\naddopts = -q"),
        ("tox.ini", "[pytest]\naddopts = -q"),
    ],
)
def test_project_quiet_options_are_not_doubled(
    repo: Path, monkeypatch: pytest.MonkeyPatch, name: str, config: str
) -> None:
    monkeypatch.setattr(recipe, "can_import", lambda python, module: True)
    (repo / name).write_text(config)
    assert recipe.detect_checks(repo) == ["tests=python3 -m pytest"]


def test_quiet_pytest_still_produces_test_evidence(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import sys

    monkeypatch.setenv("PATH", str(Path(sys.executable).parent), prepend=os.pathsep)
    monkeypatch.setattr(recipe, "can_import", lambda python, module: True)
    (repo / "pytest.ini").write_text("[pytest]\naddopts = -q\n")
    git(repo, "add", "pytest.ini")
    git(repo, "commit", "-qm", "configure pytest")
    (result,) = recipe.try_checks(str(repo), recipe.detect_checks(repo))
    assert result["status"] == "PASS", result


def test_pytest_uses_active_settings_and_keeps_the_ordinary_command(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(recipe, "can_import", lambda python, module: True)
    (repo / "pyproject.toml").write_text('[tool.pytest.ini_options]\naddopts = "-q"')
    (repo / "pytest.ini").write_text("[pytest]\naddopts = -ra\n# -q")
    assert recipe.detect_checks(repo) == ["tests=python3 -m pytest -q"]


def test_saved_detected_tests_pick_up_a_new_suite_only_on_a_fresh_proposal(
    repo: Path, tmp_path: Path
) -> None:
    root = tmp_path / "runs"
    original = recipe.detect_checks(repo)
    recipe.projects.remember(root, str(repo), {"checks": original})
    (repo / "package.json").write_text('{"scripts":{"test":"node --test"}}')
    plan = propose(tmp_path, text="Fix the discount.", repo=str(repo))
    assert plan["checks"]["lines"] == [*original, "javascript=npm test --silent"]
    assert "newly discovered" in plan["checks"]["source"]
    assert recipe.projects.settings_for(root, repo)["checks"] == original
    assert recipe._checks_for(root, repo, {"checks": original}) == (original, "your command")
    for command in ("tests=make test", "tests=python3 -m pytest -x", "tests=npm run check"):
        saved = {"checks": [command]}
        assert recipe._checks_for(root, repo, {}, saved) == ([command], "as in the last build here")


@pytest.mark.parametrize(
    ("app", "manager", "expected"),
    [
        ("web", "npm", "npm --prefix web test --silent"),
        ("frontend", "pnpm", "pnpm --dir frontend test"),
        ("client", "yarn", "yarn --cwd client test"),
    ],
)
def test_nested_app_uses_only_known_commands(
    repo: Path, app: str, manager: str, expected: str
) -> None:
    original = recipe.detect_checks(repo)
    (repo / app).mkdir()
    (repo / app / "package.json").write_text(
        '{"scripts":{"test":"touch marker"}, "packageManager":"' + manager + '@4"}'
    )
    assert recipe.detect_checks(repo) == [*original, f"javascript-{app}={expected}"]
    assert not (repo / app / "marker").exists()
    (repo / "package.json").write_text('{"scripts":{"test":"npm test --workspaces"}}')
    assert recipe.detect_checks(repo) == [*original, "javascript=npm test --silent"]


@pytest.mark.parametrize("app", ["backend", "server"])
def test_nested_python_suite_cannot_fall_through_to_only_frontend(
    tmp_path: Path, app: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "frontend").mkdir()
    (tmp_path / "frontend/package.json").write_text('{"scripts":{"test":"vitest"}}')
    frontend = "npm --prefix frontend test --silent"
    assert recipe.detect_checks(tmp_path) == [f"tests={frontend}"]
    service = tmp_path / app
    (service / "tests").mkdir(parents=True)
    (service / "tests/test_api.py").write_text("def test_api(): assert True")
    (service / "pyproject.toml").write_text('[tool.pytest.ini_options]\ntestpaths = ["tests"]')
    assert recipe.detect_checks(tmp_path) == []
    saved = {"checks": [f"tests={frontend}"]}
    lines, source = recipe._checks_for(tmp_path, tmp_path, {}, saved)
    assert not lines and "Python" in source
    assert recipe._checks_for(tmp_path, tmp_path, saved) == (saved["checks"], "your command")
    monkeypatch.setattr(recipe, "can_import", lambda python, module: True)
    assert recipe.detect_checks(tmp_path) == []  # root pytest ignores the app's settings
    supplied = ["python=make test-api", f"frontend={frontend}"]
    assert recipe._checks_for(tmp_path, tmp_path, {"checks": supplied}) == (
        supplied,
        "your command",
    )
    (service / "pyproject.toml").write_text('[project]\nname = "api"')
    assert recipe.detect_checks(tmp_path) == []  # independent Python package
    (service / "pyproject.toml").unlink()
    checks = ["tests=python3 -m pytest -q", f"javascript-frontend={frontend}"]
    assert recipe.detect_checks(tmp_path) == checks  # ordinary recursive discovery


def test_root_suite_must_cover_nested_python_tests(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = repo / "backend/tests"
    service.mkdir(parents=True)
    (service / "test_api.py").write_text("def test_api(): assert True")
    assert recipe.detect_checks(repo) == []  # unittest discover -s tests is incomplete
    monkeypatch.setattr(recipe, "can_import", lambda python, module: True)
    (repo / "pytest.ini").write_text("[pytest]\ntestpaths = tests")
    assert recipe.detect_checks(repo) == []
    for default in ("python3 -m pytest -q", "python3 -m unittest discover -s tests -q"):
        stale = {"checks": [f"tests={default}"]}
        assert not recipe._checks_for(repo, repo, {}, stale)[0]
    wrapper = {"checks": ["all=make check"]}
    assert recipe._checks_for(repo, repo, {}, wrapper)[0] == wrapper["checks"]
    (repo / "package.json").write_text('{"scripts":{"test":"node --test"}}')
    assert not recipe._checks_for(repo, repo, {}, {"checks": ["tests=npm test --silent"]})[0]
    (repo / "package.json").unlink()
    (repo / "pytest.ini").write_text("[pytest]\ntestpaths = backend/tests")
    assert recipe.detect_checks(repo) == []
    (repo / "pytest.ini").write_text("[pytest]\ntestpaths = tests backend/tests")
    assert recipe.detect_checks(repo) == ["tests=python3 -m pytest -q"]


def test_ambiguous_nested_app_requires_explicit_commands(repo: Path) -> None:
    app = repo / "ui"
    app.mkdir()
    (app / "package.json").write_text('{"scripts":{"test":"vitest"}}')
    for lockfile in ("yarn.lock", "pnpm-lock.yaml"):
        (app / lockfile).touch()
    assert recipe.detect_checks(repo) == []


@pytest.mark.parametrize("initial", ["make", "node", "python"])
def test_saved_default_cannot_hide_an_ambiguous_new_suite(
    tmp_path: Path, initial: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr(recipe, "can_import", lambda python, module: True)
    if initial == "make":
        (repo / "Makefile").write_text("test:\n\t./scripts/smoke\n")
    elif initial == "node":
        (repo / "package.json").write_text('{"scripts":{"test":"node --test"}}')
    else:
        (repo / "test_api.py").write_text("def test_api(): pass")
    saved = {"checks": recipe.detect_checks(repo)}
    assert len(saved["checks"]) == 1
    if initial == "make":
        (repo / "backend").mkdir()
        (repo / "backend/pyproject.toml").write_text('[project]\nname = "service"')
        (repo / "backend/test_api.py").write_text("def test_api(): pass")
    elif initial == "node":
        # Adding a suite with no available interpreter must block a partial suggestion.
        monkeypatch.setattr(recipe, "can_import", lambda python, module: False)
        (repo / "test_api.py").write_text("def test_api(): pass")
    else:
        (repo / "ui").mkdir()
        (repo / "ui/package.json").write_text('{"scripts":{"test":"vitest"}}')
        (repo / "ui/pnpm-lock.yaml").touch()
        (repo / "ui/yarn.lock").touch()
    assert not recipe.detect_checks(repo)
    assert not recipe._checks_for(tmp_path, repo, {}, saved)[0]
    assert recipe._checks_for(tmp_path, repo, saved, saved) == (saved["checks"], "your command")


def test_changing_a_package_manager_cannot_hide_an_additional_language(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text('{"scripts":{"test":"node --test"}}')
    saved = {"checks": recipe.detect_checks(tmp_path)}
    (tmp_path / "pnpm-lock.yaml").touch()
    (tmp_path / "go.mod").touch()
    assert recipe.detect_checks(tmp_path) == ["tests=pnpm test", "go=go test ./..."]
    assert not recipe._checks_for(tmp_path, tmp_path, {}, saved)[0]
    assert saved["checks"] == ["tests=npm test --silent"]


def test_first_saved_suite_stays_included_when_another_becomes_the_default(
    tmp_path: Path, repo: Path
) -> None:
    (repo / "package.json").write_text('{"scripts":{"test":"node --test"}}')
    remembered = ["tests=npm test --silent"]
    saved = {"checks": remembered}
    selected, source = recipe._checks_for(tmp_path, repo, {}, saved)
    assert "newly discovered" in source
    assert selected[0] == remembered[0]
    assert len({line.partition("=")[0] for line in selected}) == len(selected) == 2
    assert "python" in selected[1]
    assert recipe._checks_for(tmp_path, repo, saved, saved) == (remembered, "your command")


@pytest.mark.parametrize(
    "overlay", ["package.json", "tests/loose.test.mjs", "pytest.ini", "tests/sub/__init__.py"]
)
def test_untracked_controls_do_not_hide_committed_tests(
    tmp_path: Path, repo: Path, monkeypatch: pytest.MonkeyPatch, overlay: str
) -> None:
    root = tmp_path / "runs"
    if overlay == "pytest.ini":
        monkeypatch.setattr(recipe, "can_import", lambda python, module: True)
        (repo / "backend/tests").mkdir(parents=True)
        (repo / "backend/tests/test_api.py").write_text("def test_api(): assert False")
        (repo / "pyproject.toml").write_text('[tool.pytest.ini_options]\ntestpaths=["tests"]')
        content = "[pytest]\ntestpaths = tests backend/tests\n"
    elif overlay.endswith("__init__.py"):
        (repo / "tests/sub").mkdir()
        (repo / "tests/sub/test_sub.py").write_text(
            "import unittest\nclass T(unittest.TestCase):\n    def test_sub(self): self.fail()"
        )
        content = ""
    else:
        (repo / "web").mkdir()
        (repo / "web/package.json").write_text('{"scripts":{"test":"exit 1"}}')
        monkeypatch.setattr(recipe.shutil, "which", lambda tool: tool)
        content = (
            '{"scripts":{"test":"node --test"}}'
            if overlay == "package.json"
            else 'import { test } from "node:test";'
        )
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "Required nested suite")
    (repo / ".git/info/exclude").write_text(f"/{overlay}\n")
    (repo / overlay).write_text(content)
    assert not git(repo, "status", "--porcelain")
    assert recipe.detect_checks(repo)  # loose discovery alone would accept an incomplete suite
    for saved in ({}, {"checks": ["tests=python3 -m pytest -q"]}):
        checks, reason = recipe._checks_for(root, repo, {}, saved)
        assert not checks and "commit" in reason
    wrapper = {"checks": ["all=make ci"]}
    assert recipe._checks_for(root, repo, {}, wrapper)[0] == wrapper["checks"]


def test_saved_make_default_does_not_become_an_override_when_removed(repo: Path) -> None:
    (repo / "Makefile").write_text("test:\n\tpython3 -m unittest discover -s tests\n")
    git(repo, "add", "Makefile")
    git(repo, "commit", "-qm", "Test wrapper")
    (repo / "Makefile").unlink()
    assert not recipe._checks_for(repo, repo, {}, {"checks": ["tests=make test"]})[0]
    assert recipe._checks_for(repo, repo, {}, {"checks": ["unit=make ci"]})[0] == ["unit=make ci"]
