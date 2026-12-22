"""Failure evidence is for diagnosis only; passing still requires the original gate."""

from __future__ import annotations

import shlex
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from agent_arena import build
from agent_arena.verification import (
    SANDBOX_BLOCKED,
    SANDBOX_HELP,
    Observation,
    compare,
    environment_issue,
    native_counts,
    native_totals,
    snapshot,
)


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
    issue = SANDBOX_BLOCKED + "~/.app (test_p)"
    denied = replace(failed("p", "q"), issue=issue)
    info = compare("pytest", denied, "abc", replace(failed("p"), issue=issue))
    assert info["repair_blocked"] == f"{issue}. {SANDBOX_HELP}" and info["new"]
    info = compare("pytest", denied, "abc", Observation("PASS", "2 passed", "", 2))
    assert info["repair_blocked"] == f"{issue}. {SANDBOX_HELP}" and info["environment"] == issue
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
    before, after = failed("pin", "concurrency"), failed("pin")
    # The totals have to show the extra pass. Without it the test may simply be gone.
    vanished = compare("pytest", after, "base", before)
    assert vanished["lost"] == ["FAILED tests/test_app.py::test_concurrency"]
    assert "cleared" not in vanished and "already fail" in vanished["repair_blocked"]
    after = replace(after, output=after.output.replace("11 passed", "12 passed"))
    result = compare("pytest", after, "base", before)
    assert result["cleared"] == ["FAILED tests/test_app.py::test_concurrency"]
    assert "new" not in result and "already fail" in result["repair_blocked"]


def test_shared_import_blocker_requires_collection_evidence_and_the_same_dependency() -> None:
    def broken(*files: str) -> Observation:
        rows = [
            f"ERROR {name}.py - ModuleNotFoundError: No module named 'vendor'" for name in files
        ]
        return Observation("FAIL", "", "\n".join([*rows, f"{len(files)} errors in 0.2s"]))

    original = snapshot("pytest", broken("api", "worker"))
    info = compare("pytest", broken("worker", "api"), "base", original)
    assert "could not import vendor" in info["repair_blocked"]
    assert "repair_blocked" not in compare("pytest", broken("worker", "other"), "base", original)
    runtime = failed("logic", error="ModuleNotFoundError: No module named 'vendor'")
    assert not snapshot("pytest", runtime)["missing"]


@pytest.mark.parametrize("tool", ["pytest", "unittest"])
def test_multiple_collection_dependencies_block_only_when_preexisting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    for name in ("first", "second"):
        (tmp_path / f"test_{name}.py").write_text(f"import missing_{name}_fixture\n")
    check = build.CheckSpec("tests", (sys.executable, "-m", tool, "-q"))
    runner = build.ProcessRunner()
    seen = build._observe(check, tmp_path, runner, sys.platform == "darwin", "", 10)
    assert seen.status == "FAIL" and not seen.blocked
    record = snapshot(tool, seen)
    message = build.baseline_blocker({"tests": record})
    assert "missing_first_fixture, missing_second_fixture" in message
    assert "could not import" in compare(tool, seen, "base", record)["repair_blocked"]
    changed = Observation("FAIL", "", seen.output.replace("missing_second_fixture", "our_change"))
    assert "repair_blocked" not in compare(tool, changed, "base", record)

    # The same output first seen on a changed candidate needs an actual repair.
    baseline = dict(
        snapshot(tool, Observation("PASS", "1 passed", "", 1)),
        command=shlex.join(check.argv),
        revision="a" * 40,
    )
    job = build.BuildJob(
        tmp_path, "Fix app", ("codex", "fixture"), (check,), baseline={"tests": baseline}
    )
    monkeypatch.setattr(build, "_observe", lambda *args: seen)
    ((result, _),) = build.run_build_checks(
        job, tmp_path, None, runner, 1, revision="b" * 40, base="a" * 40
    )
    assert result.status == "FAIL" and not result.blocked


def test_runtime_import_does_not_get_assigned_to_an_unrelated_collection_error() -> None:
    rows = [
        "ERROR tests/test_loader.py - ValueError: invalid configuration",
        "FAILED tests/test_app.py::test_action - ModuleNotFoundError: No module named 'feature'",
        "1 failed, 1 error in 0.2s",
    ]
    assert not snapshot("pytest", Observation("FAIL", "", "\n".join(rows)))["missing"]


def test_collection_identity_preserves_pairs_even_when_module_sets_match() -> None:
    def broken(**pairs: str) -> Observation:
        rows = [
            f"ERROR {name}.py - ModuleNotFoundError: No module named '{module}'"
            for name, module in pairs.items()
        ]
        return Observation("FAIL", "", "\n".join(rows))

    record = snapshot("pytest", broken(api="first", worker="second"))
    assert snapshot("pytest", broken(worker="second", api="first")) == record
    swapped = broken(worker="first", api="second")
    assert "repair_blocked" not in compare("pytest", swapped, "base", record)
    assert not snapshot("pytest", Observation("PASS", "", swapped.output))["missing"]
    truncated = Observation("FAIL", "", swapped.output, truncated=True)
    assert not snapshot("pytest", truncated)["missing"]


def test_unsupported_or_incomplete_summary_does_not_establish_exclusions() -> None:
    assert native_counts("wrapper", "1 passed, 2 skipped in 0.01s") == (0, None)
    assert native_counts("pytest", "1 passed, 2 skipped") == (0, None)
    assert native_counts("unittest", "Ran 2 tests in 0.1s\nOK (expected failures=1)") == (1, 0)


@pytest.mark.parametrize(
    ("tool", "summary"),
    [
        ("unittest", "Ran 4 tests in 0.1s\nFAILED (failures=1, errors=1, skipped=1)"),
        ("pytest", "1 failed, 1 passed, 1 skipped, 1 error in 0.1s"),
        (
            "node",
            "# tests 4\n# suites 0\n# pass 1\n# fail 2\n# cancelled 0\n"
            "# skipped 1\n# todo 0\n# duration_ms 4",
        ),
    ],
)
def test_red_summary_contributes_only_baseline_counts(tool: str, summary: str) -> None:
    counts = native_totals(tool, summary)
    assert counts and (counts.passed, counts.failed, counts.excluded) == (1, 2, 1)
    assert native_counts(tool, summary) == (0, None)
    baseline = Observation("FAIL", summary, summary, 1, excluded=1, failed=2)
    for passes, excluded, lost in ((1, 3, True), (2, 2, True), (3, 1, False), (3, 2, False)):
        after = Observation("PASS", "", "", passes, excluded=excluded)
        result = compare(tool, after, "base", snapshot(tool, baseline))
        assert bool(result.get("evidence_lost")) is lost


def test_all_chained_node_summaries_need_passes() -> None:
    report = (
        "# tests 1\n# suites 0\n# pass 1\n# fail 0\n# cancelled 0\n"
        "# skipped 0\n# todo 0\n# duration_ms 4\n"
    )
    empty = report.replace("pass 1", "pass 0").replace("skipped 0", "skipped 1")
    assert native_counts("node", report + report) == (2, 0)
    assert native_counts("node", report + empty) == (0, None)
    cancelled = report.replace("pass 1", "pass 0").replace("cancelled 0", "cancelled 1")
    assert native_counts("node", report + cancelled + report) == (0, None)
    assert native_counts("node", report + empty.split("# todo")[0] + report) == (0, None)


def green(tool: str, summary: str) -> Observation:
    passed, excluded = native_counts(tool, summary)
    assert passed > 0
    return Observation("PASS", summary, summary, passed, excluded=excluded)


@pytest.mark.parametrize(
    ("tool", "before", "after"),
    [
        ("pytest", "81 passed in 0.3s", "1 passed, 80 skipped in 0.2s"),
        ("pytest", "81 passed in 0.3s", "1 passed, 80 deselected in 0.2s"),
        ("unittest", "Ran 81 tests in 0.3s\nOK", "Ran 81 tests in 0.2s\nOK (skipped=80)"),
        (
            "node",
            "# tests 81\n# suites 0\n# pass 81\n# fail 0"
            "\n# cancelled 0\n# skipped 0\n# todo 0\n# duration_ms 3",
            "ℹ tests 81\nℹ suites 0\nℹ pass 1\nℹ fail 0"
            "\nℹ cancelled 0\nℹ skipped 80\nℹ todo 0\nℹ duration_ms 2",
        ),
    ],
)
def test_new_exclusions_with_lost_passes_leave_candidate_unverified(
    tool: str, before: str, after: str
) -> None:
    record = snapshot(tool, green(tool, before))
    assert record["passed_tests"] == 81 and record["excluded_tests"] == 0
    current = green(tool, after)
    info = compare(tool, current, "base", record)
    assert info["evidence_lost"] and info["repair_blocked"]
    assert info["baseline"]["passed_tests"] == 81 and info["excluded_tests"] == 80
    assert "unverified" in info["comparison"] and "both passed" not in info["comparison"]

    # Counts were not recorded in older checkpoints. Never infer them from free text.
    del record["excluded_tests"]
    assert "repair_blocked" not in compare(tool, current, "base", record)


@pytest.mark.parametrize(
    "after",
    [
        "6 passed, 2 skipped in 0.2s",  # existing skips
        "6 passed, 3 skipped in 0.2s",  # new optional test
        "4 passed, 2 skipped in 0.2s",  # regrouped cases
        "4 passed, 2 skipped, 2 xfailed, 2 warnings in 0.2s",
    ],
)
def test_aggregate_counts_alone_do_not_prove_a_test_was_skipped(after: str) -> None:
    before = green("pytest", "6 passed, 2 skipped in 0.3s")
    info = compare("pytest", green("pytest", after), "base", before)
    assert "evidence_lost" not in info and "repair_blocked" not in info


@pytest.mark.parametrize(
    ("lines", "blocked"),
    [
        (
            [">   open(path, 'w')", "E   PermissionError: {eperm}: '/outside/notes.txt'"],
            "/outside/notes.txt",
        ),
        ([">   server.bind(address)", "E   PermissionError: {eperm}"], "the network"),
        (["E   socket.gaierror: [Errno 8] nodename nor servname provided"], "the network"),
        (["curl: (6) Could not resolve host: api.weather.test"], "the network"),
        # A test that plays a lost network itself was refused nothing.
        ([">   raise socket.gaierror('no network')", "E   socket.gaierror: no network"], ""),
        (
            [
                "  Error: getaddrinfo ENOTFOUND api.weather.test",
                "      at GetAddrInfoReqWrap.onlookupall [as oncomplete] (node:dns:122:26)",
            ],
            "the network",
        ),
        (
            [
                "  Error: getaddrinfo ENOTFOUND api.weather.test",
                "      at offline (file:///work/app.test.mjs:4:39)",
            ],
            "",
        ),
        # SQLite does not name the file. The call that opened it does.
        (
            [
                ">   assert save('/opt/shop.db') == 1",
                "E   sqlite3.OperationalError: unable to open database file",
            ],
            "/opt/shop.db",
        ),
        (
            [
                ">   assert save('data/shop.db') == 1",
                "E   sqlite3.OperationalError: unable to open database file",
            ],
            "",
        ),
        (
            [
                "E   subprocess.CalledProcessError: Command 'sh' returned non-zero exit status 1.",
                "----- Captured stderr call -----",
                "sh: /outside/notes.txt: Operation not permitted",
            ],
            "/outside/notes.txt",
        ),
        # The library raises for a program that the sandbox does not let start.
        (
            [
                ">   raise child_exception_type(errno_num, err_msg, err_filename)",
                "E   PermissionError: {eperm}: 'ps'",
            ],
            "the program ps",
        ),
        (
            [
                ">   raise child_exception_type(errno_num, err_msg, err_filename)",
                "E   PermissionError: {eperm}: '/bin/ps'",
            ],
            "/bin/ps",
        ),
        # A test that compares such a message was refused nothing.
        (
            [
                "E   AssertionError: assert 'no' == 'rm: /etc/hosts: Operation not permitted'",
                "E     - rm: /etc/hosts: Operation not permitted",
                "E     + no",
            ],
            "",
        ),
        (
            [
                "  AssertionError [ERR_ASSERTION]: Expected values to be strictly equal:",
                "  - \"EPERM: operation not permitted, open '/etc/hosts'\"",
                "    expected: \"EPERM: operation not permitted, open '/etc/hosts'\",",
            ],
            "",
        ),
        # Raised by the test, an ordinary file mode, a folder deleted as a file, a logged refusal.
        (
            [
                ">   raise PermissionError(1, 'x', '/etc/hosts')",
                "E   PermissionError: {eperm}: '/etc/hosts'",
            ],
            "",
        ),
        (
            [
                ">   path.read_text()",
                "E   PermissionError: [Errno 13] Permission denied: '/tmp-check/a'",
            ],
            "",
        ),
        ([">   os.remove(folder)", "E   PermissionError: {eperm}: '/tmp-check/old'"], ""),
        ([">   os.remove('build')", "E   PermissionError: {eperm}: 'build'"], ""),
        (
            [
                "E   assert 0 == 2",
                "---- Captured log call ----",
                "PermissionError: {eperm}: '/outside/a'",
            ],
            "",
        ),
    ],
)
def test_only_the_error_that_ended_a_test_is_a_sandbox_denial(
    lines: list[str], blocked: str
) -> None:
    allowed = (Path("/checkout"), Path("/tmp-check"))
    eperm = "[Errno 1] Operation not permitted"
    test = "\n".join(["____ test_a ____", *lines]).replace("{eperm}", eperm)
    other = "____ test_b ____\n>   assert 1 == 2\nE   assert 1 == 2"
    expected = f"{SANDBOX_BLOCKED}{blocked} (test_a), while 1 other test failed for another reason"
    assert environment_issue(f"{test}\n{other}", allowed) == (expected if blocked else "")
