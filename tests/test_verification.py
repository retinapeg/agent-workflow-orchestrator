"""Failure evidence is for diagnosis only; passing still requires the original gate."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_arena import build
from agent_arena.verification import Observation, compare, environment_issue, snapshot


def failed(*names: str, error: str = "AssertionError", truncated: bool = False) -> Observation:
    ids = "\n".join(f"FAILED tests/test_app.py::test_{name} - {error}" for name in names)
    summary = f"{len(names)} failed, 11 passed, 1 skipped in 1.21s"
    return Observation("FAIL", summary, f"{ids}\n{summary}", truncated=truncated)


@pytest.mark.parametrize(
    "original", [Observation("PASS", "passed", ""), failed("b"), failed("a", error="other")]
)
def test_conflicting_results_on_the_same_commit_block_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, original: Observation
) -> None:
    base = "a" * 40
    baseline = dict(snapshot("pytest", original), command="pytest", revision=base)
    job = build.BuildJob(
        tmp_path,
        "Fix app",
        ("codex", "fixture"),
        (build.CheckSpec("tests", ("pytest",)),),
        baseline={"tests": baseline},
    )
    monkeypatch.setattr(build, "_observe", lambda *args: failed("a"))
    for revision in (base, "b" * 40):
        ((result, _),) = build.run_build_checks(
            job, tmp_path, None, build.ProcessRunner(), 1, revision=revision, base=base
        )
        assert result.status == "FAIL" and result.blocked == (revision == base)
        if revision == base:
            assert "same commit" in result.evidence["repair_blocked"]


def test_compare_named_failures_instead_of_totals() -> None:
    info = compare("pytest", failed("a", "b"), "abcdef12", failed("a", "c"))
    assert info["existing"] == ["FAILED tests/test_app.py::test_a"]
    assert info["new"] == ["FAILED tests/test_app.py::test_b"]
    assert info["cleared"] == ["FAILED tests/test_app.py::test_c"]
    assert "repair_blocked" not in info and "passed_tests" not in info
    assert info["baseline"]["status"] == "FAIL"


def test_unittest_traceback_and_pytest_ids_are_not_interchangeable() -> None:
    red = Observation(
        "FAIL", "", "FAIL: test_balance (wallet.Contract.test_balance)\nFAILED (failures=1)"
    )
    same = compare("unittest", red, "abc", red)
    assert same["existing"] == ["FAIL test_balance (wallet.Contract.test_balance)"]
    assert "repair_blocked" in same
    assert "existing" not in compare("pytest", red, "abc", red)


def test_unknown_is_not_preexisting_or_new() -> None:
    for current, original in (
        (failed("b", truncated=True), failed("a")),
        (failed("a[red - apple]"), failed("a[red - pear]")),
        (Observation("FAIL", "", "1 failed in 0.1s"), failed("b")),
    ):
        info = compare("pytest", current, "abc", original)
        assert "unknown" in info["comparison"]
        assert not {"existing", "new", "repair_blocked"}.intersection(info)
    timeout = Observation("FAIL", "timed out", "", blocked="check timed out")
    info = compare("pytest", failed("b"), "abc", timeout)
    assert info["baseline"]["status"] == "UNKNOWN" and "unavailable" in info["comparison"]
    assert info["repair_blocked"] and "new" not in info


def test_shared_denials_and_unrelated_errors() -> None:
    denied = "PermissionError: [Errno 1] Operation not permitted"
    info = compare("pytest", failed("p", "q", error=denied), "abc", failed("p", error=denied))
    assert info["repair_blocked"] == "access was denied on both revisions" and info["new"]
    other = compare("pytest", failed("q", error=denied), "abc", failed("p", error=denied))
    assert other["new"] and "repair_blocked" not in other
    assert environment_issue("self.socket.bind(addr)\n" + denied) == "socket access was denied"
    assert not environment_issue("assert PermissionError in replies")
    assert not environment_issue("AssertionError: failed to bind")
    assert not environment_issue("PermissionError: expected a denial")


def test_same_missing_collection_dependency_blocks_but_new_import_is_actionable() -> None:
    def broken(module: str) -> Observation:
        return Observation(
            "FAIL",
            "",
            "ERROR tests/test_api.py - ModuleNotFoundError: "
            f"No module named '{module}'\n1 error in 0.2s",
        )

    info = compare("pytest", broken("vendor"), "abc", broken("vendor"))
    assert "could not import vendor" in info["repair_blocked"]
    assert "repair_blocked" not in compare("pytest", broken("our_change"), "abc", broken("vendor"))
    assert "repair_blocked" not in compare(
        "pytest", broken("our_change"), "abc", Observation("PASS", "1 passed", "", 1)
    )


@pytest.mark.parametrize(
    "reason", ["check setup failed", "no confirmed test passes", "check timed out"]
)
def test_setup_or_execution_blocker_never_inherits_baseline_pass(reason: str) -> None:
    info = compare(
        "pytest",
        Observation("FAIL", "failed", "", blocked=reason),
        "abc",
        Observation("PASS", "1 passed", "", 1),
    )
    assert info["repair_blocked"] == reason and "passed_tests" not in info


def test_different_failure_in_the_same_test_is_not_dismissed_as_preexisting() -> None:
    info = compare("pytest", failed("save", error="KeyError: 'record'"), "abc", failed("save"))
    assert info["changed"] == ["FAILED tests/test_app.py::test_save"]
    assert "repair_blocked" not in info and "existing" not in info


def test_one_intermittent_baseline_failure_clearing_does_not_order_an_unrelated_fix() -> None:
    result = compare("pytest", failed("pin"), "base", failed("pin", "concurrency"))
    assert result["cleared"] == ["FAILED tests/test_app.py::test_concurrency"]
    assert "new" not in result and "already fail" in result["repair_blocked"]
