from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_arena import cli, launch
from agent_arena.agents import CLAUDE_SIGN_IN, AgentResult, AgentSpec
from agent_arena.errors import ArenaError
from agent_arena.events import EventLog, read_events
from agent_arena.runs import EVENTS_FILE
from agent_arena.swarm import (
    Swarm,
    build_tree,
    count_calls,
    describe,
    extract_final,
    parse_check,
    parse_layers,
    parse_models,
    parse_subtasks,
    verify_independent_protocol,
    walk,
)


@pytest.fixture(autouse=True)
def _no_real_pricing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_PRICING_FILE", str(tmp_path / "no-pricing.toml"))


def tree(layers: str, *models: str) -> Any:
    parsed = parse_layers(layers)
    return build_tree(parsed, parse_models(list(models) or ["scripted"], len(parsed)))


# --------------------------------------------------------------------------- shape


@pytest.mark.parametrize(
    ("protocol", "rounds", "calls"),
    [("divide", 0, 5), ("independent", 0, 7), ("independent", 2, 21)],
)
def test_launch_uses_the_previewed_protocol_and_reservation(
    tmp_path: Path, protocol: str, rounds: int, calls: int
) -> None:
    body = {
        "mode": "swarm",
        "layers": "1,3",
        "protocol": protocol,
        "models": ["scripted"],
        "code": bool(rounds),
        "code_rounds": rounds,
        "max_calls": calls,
    }
    assert launch.plan(body)["calls"] == calls
    request = tmp_path / "q.md"
    argv = launch.command(tmp_path, body, request)
    args = cli._parser().parse_args(argv[3:])
    assert args.protocol == protocol and args.max_calls == calls
    with pytest.raises(ArenaError, match="call limit"):
        launch.command(tmp_path, {**body, "max_calls": calls - 1}, request)


@pytest.mark.parametrize(
    "invalid",
    [
        {"protocol": "unknown"},
        {"protocol": "independent", "layers": "1,1"},
        {"protocol": "independent", "layers": "1,2,3"},
        {"code": True, "code_rounds": 0},
    ],
)
def test_launch_blocks_unrunnable_swarms_before_approval(invalid: dict[str, Any]) -> None:
    with pytest.raises(ArenaError):
        launch.plan({"models": ["scripted"], **invalid})


def test_layers_must_start_at_one_and_never_shrink() -> None:
    assert parse_layers("1, 3,9") == [1, 3, 9]
    for bad in ("3,9", "1,3,2", "", "1,x", "1,0"):
        with pytest.raises(ArenaError):
            parse_layers(bad)


def test_tree_shares_agents_evenly_and_counts_calls() -> None:
    root = tree("1,3,9")
    assert [len(child.children) for child in root.children] == [3, 3, 3]
    assert [node.id for node in walk(root)][:5] == [
        "lead",
        "lead.1",
        "lead.1.1",
        "lead.1.2",
        "lead.1.3",
    ]
    assert len(walk(root)) == 13 and count_calls(root) == 17  # 4 with teams x2, 9 workers x1
    uneven = tree("1,2,5")
    assert sorted(len(child.children) for child in uneven.children) == [2, 3]
    assert count_calls(tree("1")) == 1 and count_calls(tree("1,10,100")) == 122


def test_models_are_per_layer_with_rotation_and_the_last_entry_repeats() -> None:
    root = tree("1,2,4", "claude:lead", "codex:sub,claude:sub2")
    assert (root.provider, root.model) == ("claude", "lead")
    assert [(n.provider, n.model) for n in root.children] == [("codex", "sub"), ("claude", "sub2")]
    workers = [n for n in walk(root) if n.layer == 2]
    assert [n.provider for n in workers] == ["codex", "claude", "codex", "claude"]
    with pytest.raises(ArenaError, match="only 1 layers"):
        parse_models(["scripted", "scripted"], 1)
    with pytest.raises(ArenaError, match="provider:model"):
        parse_models(["claude"], 1)


def test_planned_tree_lists_plan_calls_under_their_agent() -> None:
    rows = describe(tree("1,2"))
    assert [(row["id"], row["role"], row["parent"]) for row in rows] == [
        ("lead", "lead", None),
        ("lead:plan", "plan", "lead"),
        ("lead.1", "worker", "lead"),
        ("lead.2", "worker", "lead"),
    ]


# --------------------------------------------------------------------------- parsing replies


def test_subtasks_must_be_exactly_the_requested_count() -> None:
    assert parse_subtasks('```json\n{"subtasks": ["a", " b "]}\n```', 2) == ["a", "b"]
    assert parse_subtasks('Sure! {"subtasks": ["a", "b"]} hope that helps', 2) == ["a", "b"]
    assert parse_subtasks('{"subtasks": ["a"]}', 2) is None
    assert parse_subtasks('{"subtasks": ["a", ""]}', 2) is None
    assert parse_subtasks("no json here", 2) is None


def test_final_answer_is_the_last_marked_line() -> None:
    assert extract_final("work\nFINAL ANSWER: 3\nmore\n**FINAL ANSWER:** `-2J`\n") == "-2J"
    assert extract_final("FINAL ANSWER:\n") is None and extract_final("no marker") is None


def test_check_spec_parsing() -> None:
    check = parse_check('energy=python3 check.py {final} --tol "1e-9"')
    assert check.name == "energy" and check.argv == (
        "python3",
        "check.py",
        "{final}",
        "--tol",
        "1e-9",
    )
    with pytest.raises(ArenaError, match="name=command"):
        parse_check("python3 check.py")


# --------------------------------------------------------------------------- the run


def scripted_swarm(tmp_path: Path, layers: str, scripts: dict[str, tuple[str, ...]], **kwargs: Any):
    log = EventLog(tmp_path / "run" / EVENTS_FILE)
    swarm = Swarm(tree(layers), "Is the ground state unique?", log, scripts=scripts, **kwargs)
    result = swarm.run()
    log.close()
    return result, list(read_events(log.path))


def test_plan_work_synthesise_passes_the_right_text_to_each_agent(tmp_path: Path) -> None:
    scripts = {
        "lead:plan": ('{"subtasks": ["prove it", "find a counterexample"]}',),
        "lead.1": ("Proof: unique.",),
        "lead.2": ("No counterexample found.",),
        "lead": ("Both agree.\nFINAL ANSWER: unique",),
    }
    result, events = scripted_swarm(tmp_path, "1,2", scripts)
    assert result.ok and result.final == "unique" and len(result.results) == 4
    started = {e["agent"]: e for e in events if e["kind"] == "agent_started"}
    assert list(started)[0] == "lead:plan" and list(started)[-1] == "lead"
    assert "exactly 2 sub-tasks" in started["lead:plan"]["system"]
    assert started["lead.1"]["task"].endswith("Your task:\nprove it")
    assert (
        "Overall question, for context only:\nIs the ground state unique?"
        in started["lead.2"]["task"]
    )
    assert started["lead.1"]["parent"] == "lead" and started["lead:plan"]["parent"] == "lead"
    briefing = started["lead"]["task"]
    assert "### Sub-task given to lead.1\nprove it\n\n### Report\nProof: unique." in briefing
    assert "No counterexample found." in briefing and "FINAL ANSWER:" in started["lead"]["system"]
    assert "FINAL ANSWER:" not in started["lead.1"]["system"]  # only the lead is asked for it


def test_three_layers_synthesise_bottom_up(tmp_path: Path) -> None:
    plan = lambda *tasks: (json.dumps({"subtasks": list(tasks)}),)  # noqa: E731
    scripts = {
        "lead:plan": plan("A", "B"),
        "lead.1:plan": plan("A1", "A2"),
        "lead.2:plan": plan("B1", "B2"),
        **{f"lead.{i}.{j}": (f"leaf {i}{j}",) for i in (1, 2) for j in (1, 2)},
        "lead.1": ("A done",),
        "lead.2": ("B done",),
        "lead": ("FINAL ANSWER: 42",),
    }
    result, events = scripted_swarm(tmp_path, "1,2,4", scripts, parallel=4)
    assert result.final == "42" and len(result.results) == count_calls(tree("1,2,4")) == 10
    started = {e["agent"]: e for e in events if e["kind"] == "agent_started"}
    assert started["lead.1.2"]["task"].endswith("Your task:\nA2")
    assert "leaf 21" in started["lead.2"]["task"] and "leaf 11" not in started["lead.2"]["task"]
    assert "A done" in started["lead"]["task"] and "leaf 11" not in started["lead"]["task"]
    order = [e["agent"] for e in events if e["kind"] == "agent_finished"]
    assert order.index("lead.1.1") < order.index("lead.1") < order.index("lead")


def test_single_agent_is_the_baseline(tmp_path: Path) -> None:
    result, events = scripted_swarm(tmp_path, "1", {"lead": ("FINAL ANSWER: yes",)})
    assert result.final == "yes" and len(result.results) == 1
    assert [e["agent"] for e in events if e["kind"] == "agent_started"] == ["lead"]


@pytest.mark.parametrize("planner_ok", [False, True])
def test_login_failure_stops_the_swarm_without_a_whole_task_fallback(
    tmp_path: Path, planner_ok: bool
) -> None:
    calls = []

    def dispatch(spec: AgentSpec) -> AgentResult:
        calls.append(spec.agent_id)
        if planner_ok and len(calls) == 1:
            return AgentResult(spec.agent_id, True, '{"subtasks": ["left", "right"]}', None)
        return AgentResult(spec.agent_id, False, "", CLAUDE_SIGN_IN)

    result, log = scripted_swarm(tmp_path, "1,2,4", {}, parallel=1, dispatch=dispatch)
    assert not result.ok and not result.stopped
    assert len(calls) == len(result.results) == 1 + int(planner_ok)
    assert not any("whole task" in e.get("message", "") for e in log)


def test_bad_plan_falls_back_to_the_whole_task_and_says_so(tmp_path: Path) -> None:
    scripts = {
        "lead:plan": ("I would rather just answer it myself.",),
        "lead": ("FINAL ANSWER: x",),
    }
    result, events = scripted_swarm(tmp_path, "1,2", scripts)
    assert result.ok and result.final == "x"
    (note,) = [e for e in events if e["kind"] == "note"]
    assert note["agent"] == "lead" and "exactly 2 sub-tasks" in note["message"]
    tasks = [
        e["task"]
        for e in events
        if e["kind"] == "agent_started" and e["agent"] in {"lead.1", "lead.2"}
    ]
    assert all("Is the ground state unique?" in task for task in tasks)
    assert "member 1 of 2" in tasks[0] or "member 1 of 2" in tasks[1]


def test_a_failed_member_is_reported_to_its_lead_not_hidden(tmp_path: Path) -> None:
    class Boom:
        def stream(self, **_: Any) -> Any:
            raise RuntimeError("rate limited")

    root = build_tree([1, 2], [[("scripted", "")], [("scripted", ""), ("anthropic", "m")]])
    log = EventLog(tmp_path / "run" / EVENTS_FILE)
    scripts = {"lead:plan": ('{"subtasks": ["a", "b"]}',), "lead": ("FINAL ANSWER: partial",)}
    clients = {"anthropic": SimpleNamespace(messages=Boom())}
    result = Swarm(root, "q", log, scripts=scripts, clients=clients).run()
    log.close()
    assert result.ok and [r.agent_id for r in result.results if not r.ok] == ["lead.2"]
    lead = [
        e for e in read_events(log.path) if e["kind"] == "agent_started" and e["agent"] == "lead"
    ]
    assert "This member failed: RuntimeError: rate limited" in lead[0]["task"]


def test_parallel_limits_model_calls_not_agents(tmp_path: Path) -> None:
    # 1 lead + 6 workers with only one call allowed at a time must still finish: a lead
    # waiting on its team must not be holding the slot its team needs.
    scripts = {"lead:plan": (json.dumps({"subtasks": [str(i) for i in range(6)]}),)}
    result, _ = scripted_swarm(tmp_path, "1,6", scripts, parallel=1)
    assert len(result.results) == 8 and all(r.ok for r in result.results)


# --------------------------------------------------------------------------- command line


def test_dry_run_prints_the_tree_and_starts_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = cli.main(
        [
            "swarm",
            "q",
            "--layers",
            "1,2",
            "--models",
            "scripted",
            "--dry-run",
            "--out",
            str(tmp_path),
        ]
    )
    out = capsys.readouterr().out
    assert code == 0 and "lead  scripted  (plan + synthesise)" in out
    assert "3 agents, 4 model calls" in out and list(tmp_path.iterdir()) == []


def test_call_limit_refuses_before_spending_anything(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = ["swarm", "q", "--layers", "1,10,100", "--models", "scripted", "--out", str(tmp_path)]
    assert cli.main(args) == 2
    assert "can make 122 model calls, over the limit of 40" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def run_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], *extra: str
) -> tuple[int, Any, Path]:
    code = cli.main(
        ["swarm", "What is 2+2?", "--layers", "1,2", "--models", "scripted", "--json",
         "--out", str(tmp_path / "runs"), *extra]
    )  # fmt: skip
    payload = json.loads(capsys.readouterr().out)
    return code, payload, Path(payload["run_dir"])


def test_cli_run_writes_answer_files_and_the_planned_tree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, payload, run_dir = run_cli(tmp_path, capsys)
    assert code == 0 and payload["ok"] and payload["calls"] == 4 and payload["final"] is None
    assert (run_dir / "question.md").read_text() == "What is 2+2?"
    assert (run_dir / "answer.md").read_text() == payload["answer"]
    events = list(read_events(run_dir / EVENTS_FILE))
    assert events[0]["planned_calls"] == 4 and events[0]["layers"] == [1, 2]
    assert [row["id"] for row in events[0]["tree"]] == ["lead", "lead:plan", "lead.1", "lead.2"]
    assert events[-1]["kind"] == "run_finished" and events[-1]["failed_agents"] == 0


CHECKER = "import sys, pathlib; sys.exit({code} if pathlib.Path(sys.argv[1]).exists() else 9)"


@pytest.mark.parametrize(
    ("exit_code", "status", "run_code"), [(0, "PASS", 0), (1, "FAIL", 1), (5, "UNKNOWN", 1)]
)
def test_checks_decide_the_exit_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], exit_code: int, status: str, run_code: int
) -> None:
    command = f"right={sys.executable} -c '{CHECKER.format(code=exit_code)}' {{answer}}"
    code, payload, run_dir = run_cli(tmp_path, capsys, "--check", command)
    assert code == run_code and payload["checks"] == {"right": status}
    (check,) = [e for e in read_events(run_dir / EVENTS_FILE) if e["kind"] == "check"]
    assert (check["name"], check["status"]) == ("right", status)


def test_check_sees_the_final_answer_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = tmp_path / "check.py"
    script.write_text(
        "import os, sys\n"
        "final = open(os.environ['TEAM_FINAL_FILE']).read().strip()\n"
        "print('final was', repr(final)); sys.exit(0 if final == '' else 1)\n"
    )
    code, payload, run_dir = run_cli(
        tmp_path, capsys, "--check", f"empty={sys.executable} {script}"
    )
    assert code == 0  # the scripted lead gives no FINAL ANSWER line, so the file is empty
    (check,) = [e for e in read_events(run_dir / EVENTS_FILE) if e["kind"] == "check"]
    assert check["detail"] == "final was ''"


def test_agents_start_in_an_empty_directory_not_beside_the_answer_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "questions.json").write_text('{"answer": 42}')
    seen = []

    def interrupted(spec: Any) -> Any:
        assert spec.cwd != tmp_path and list(spec.cwd.iterdir()) == []
        seen.append(spec.cwd)
        raise ArenaError("interrupted swarm")

    with EventLog(tmp_path / "run" / EVENTS_FILE) as log:
        swarm = Swarm(tree("1"), "q", log, dispatch=interrupted)
        with pytest.raises(ArenaError, match="interrupted swarm"):
            swarm.run()
    assert len(seen) == 1 and not seen[0].exists()
    assert (tmp_path / "questions.json").is_file()


TIMING_EVIDENCE_QUESTION = """\
Question: Did Controlled Engineering save human active time compared with Direct Codex?

Evidence table (single paired duration-parser trial, same seed and 6 failing tests):
- Direct Codex:
  - Elapsed execution: 16.960 s + 0.073 s for separate diff and tests
  - Work: Single builder (no matched independent review)
  - Hands-on proxy: 2 programmatic operations, modeled as 4 prepared inputs
- Controlled Engineering:
  - Elapsed execution: 34.639 s including the gate
  - Work: 11.117 s planning, 16.943 s building, 6.034 s review, 0.545 s other
  - Hands-on proxy: 48 observed inputs in 17.833 s of automation (4 request/mode, 11 model choices,
    26 limits/protection, 3 rechecking, 4 launch/evidence; optional live question +3)
  - At 0.5-1.5 s per input, extra handling is estimated at 22-66 s (44 s break-even at 1 s/input).
  - Notes: Automated UI driver was used; zero human participants were timed.
"""


def test_independent_research_on_audit_timing_table_freezes_before_challenge_and_reconciles(
    tmp_path: Path,
) -> None:
    """Three scripted researchers receive identical timing evidence in separate contexts without
    the grading answer, freeze all first reports before any exchange, run one bounded peer
    challenge, reconcile with evidence and dissent, and pass deterministic protocol verification.
    """
    # Keep the grading answer strictly out of worker inputs!
    grading_rubric_secret = "RUBRIC_VERDICT:UNPROVEN_NO_HUMAN_TIMINGS_UNMATCHED_REVIEW"
    assert grading_rubric_secret not in TIMING_EVIDENCE_QUESTION

    scripts = {
        "lead.1": (
            "First report (R1): Elapsed wall time was 34.639 s vs 17.033 s, and 48 automated "
            "inputs add an estimated 22-66 s of handling over 4 modeled inputs. Because zero "
            "human participants were timed, human active time saved is not established.",
        ),
        "lead.2": (
            "First report (R2): Direct Codex omitted the 6.034 s independent review gate, so "
            "verification quality was unmatched. A single automated pair with 48 inputs vs 2 "
            "programmatic calls cannot prove human time savings.",
        ),
        "lead.3": (
            "First report (R3): At 1.0 s/input Controlled Engineering breaks even if manual diff, "
            "branch isolation and cross-provider review would otherwise take >= 44 s, though "
            "automated click counts may overestimate human typing once defaults exist.",
        ),
        "lead.1:challenge": (
            "Challenge (R1): R2 rightly flags the unmatched 6.034 s review gate. R3's 44 s "
            "break-even is conditional arithmetic, not measured human time. Stand by unproven.",
        ),
        "lead.2:challenge": (
            "Challenge (R2): Agree with R1 on missing human timings. Challenge R3: even if UI "
            "defaults later cut 48 inputs, this recorded trial measured automation (17.833 s), "
            "not a human participant.",
        ),
        "lead.3:challenge": (
            "Challenge (R3): Accept R1 and R2 that this trial does not establish time saved, "
            "while maintaining minority note that Direct Codex's 4-input proxy omits manual "
            "worktree + independent review setup.",
        ),
        "lead": (
            "## Evidence\n"
            "- Direct Codex ran in 16.960 s + 0.073 s (2 programmatic ops, 4 modeled inputs) "
            "without independent review.\n"
            "- Controlled Engineering ran in 34.639 s (including 6.034 s review) with 48 "
            "automated inputs in 17.833 s (estimated 22-66 s handling at 0.5-1.5 s/input).\n"
            "- Zero human participants were timed.\n\n"
            "## Agreement\n"
            "All three researchers agree that no human-time advantage was established by this "
            "single unmatched automated pair.\n\n"
            "## Dissent\n"
            "R3 preserves a methodological caveat that Direct Codex's 4-input proxy excluded "
            "manual branch isolation and independent review (~44 s break-even at 1 s/input), "
            "requiring a paired crossover human study with matched review.\n\n"
            "FINAL ANSWER: No — human time saved was not established (no human participants were "
            "timed and independent review was unmatched)."
        ),
    }

    seen_cwds: dict[str, Path] = {}
    log_path = tmp_path / "indep-run" / EVENTS_FILE
    root = tree("1,3")
    assert count_calls(root, protocol="independent") == 7
    assert all(r["role"] != "plan" for r in describe(root, protocol="independent"))

    def recording_dispatch(spec: Any) -> Any:
        assert grading_rubric_secret not in spec.task
        assert grading_rubric_secret not in spec.system
        assert spec.cwd is not None and list(spec.cwd.iterdir()) == []
        seen_cwds[spec.agent_id] = spec.cwd
        from agent_arena.agents import run_agent

        return run_agent(spec, log)

    with EventLog(log_path) as log:
        swarm = Swarm(
            root,
            TIMING_EVIDENCE_QUESTION,
            log,
            protocol="independent",
            scripts=scripts,
            dispatch=recording_dispatch,
            forbidden_inputs=(grading_rubric_secret,),
        )
        result = swarm.run()

    events = list(read_events(log_path))
    assert result.ok and not result.stopped
    assert len(result.results) == 7
    assert len(result.checks) == 1 and result.checks[0].status == "PASS"

    # Separate isolated directories for all 3 Phase 1 reports, 3 Phase 2 challenges, and lead.
    assert len(set(seen_cwds.values())) == 7

    # Freeze barrier occurred strictly after all 3 first reports and before any challenge started.
    freeze = next(e for e in events if e["kind"] == "note" and e.get("phase") == "reports_frozen")
    p1_end_seqs = [
        e["seq"]
        for e in events
        if e["kind"] == "agent_finished" and e["agent"] in {"lead.1", "lead.2", "lead.3"}
    ]
    ch_start_seqs = [
        e["seq"]
        for e in events
        if e["kind"] == "agent_started" and str(e["agent"]).endswith(":challenge")
    ]
    lead_start = next(
        e["seq"] for e in events if e["kind"] == "agent_started" and e["agent"] == "lead"
    )
    assert max(p1_end_seqs) < freeze["seq"] < min(ch_start_seqs)
    assert (
        max(
            e["seq"]
            for e in events
            if e["kind"] == "agent_finished" and str(e["agent"]).endswith(":challenge")
        )
        < lead_start
    )

    # Grade the answer outside worker inputs against the audit's ground truth.
    assert result.final is not None
    assert "not established" in result.final.lower()
    assert "## Dissent" in result.answer and "44 s" in result.answer


@pytest.mark.parametrize("answered", [True, False])
def test_only_an_answered_challenge_uses_up_the_one_that_each_researcher_has(
    answered: bool, tmp_path: Path
) -> None:
    """Resume makes a challenge again if it was cut off. A second opinion is never allowed."""
    path = tmp_path / EVENTS_FILE
    with EventLog(path) as log:
        Swarm(
            tree("1,2"),
            "Evaluate claim X.",
            log,
            protocol="independent",
            scripts={
                "lead": ("## Evidence\nThe logs.\n## Agreement\nBoth.\n## Dissent\nNone.",),
                "lead.1": ("Report 1",),
                "lead.2": ("Report 2",),
                "lead.1:challenge": ("I agree.",),
                "lead.2:challenge": ("I agree too.",),
            },
        ).run()

    def judge(events: list[dict[str, Any]]) -> Any:
        return verify_independent_protocol(
            events, root_id="lead", expected_workers=["lead.1", "lead.2"]
        )

    happened = list(read_events(path))
    assert judge(happened).status == "PASS"
    once = [e for e in happened if e.get("agent") == "lead.1:challenge"]
    before = once if answered else [{**e, "ok": False, "text": ""} for e in once]
    at = happened.index(once[0])
    verdict = judge([*happened[:at], *before, *happened[at:]])
    assert verdict.status == ("FAIL" if answered else "PASS"), verdict.detail
    assert not answered or "unbounded peer challenge calls (2) for lead.1" in verdict.detail


def test_independent_protocol_catches_missing_reports_leakage_and_budget_exhaustion(
    tmp_path: Path,
) -> None:
    root = tree("1,3")

    # 1. Missing first report (researcher 2 returns empty text) fails before peer exchange.
    log1 = tmp_path / "missing" / EVENTS_FILE
    with EventLog(log1) as log:
        res_missing = Swarm(
            root,
            "Evaluate claim X.",
            log,
            protocol="independent",
            scripts={"lead.1": ("Report 1",), "lead.2": ("   ",), "lead.3": ("Report 3",)},
        ).run()
    ev_missing = list(read_events(log1))
    assert not res_missing.ok
    assert not any(str(e.get("agent", "")).endswith(":challenge") for e in ev_missing)
    assert res_missing.checks and res_missing.checks[0].status == "FAIL"
    assert "lead.2" in res_missing.checks[0].detail

    # 2. Leakage detection: peer report text or grading secret present in Phase 1 input fails.
    leaked_events = [
        {
            "seq": 1,
            "agent": "lead.1",
            "kind": "agent_started",
            "task": "Evaluate claim X.",
            "system": "sys",
        },
        {
            "seq": 2,
            "agent": "lead.2",
            "kind": "agent_started",
            "task": "Evaluate claim X. Hint: Unique peer alpha finding from researcher one.",
            "system": "sys",
        },
        {
            "seq": 3,
            "agent": "lead.1",
            "kind": "agent_finished",
            "ok": True,
            "text": "Unique peer alpha finding from researcher one.",
        },
        {
            "seq": 4,
            "agent": "lead.2",
            "kind": "agent_finished",
            "ok": True,
            "text": "Second report text.",
        },
    ]
    leak_check = verify_independent_protocol(
        leaked_events, root_id="lead", expected_workers=["lead.1", "lead.2"]
    )
    assert leak_check.status == "FAIL"

    secret_check = verify_independent_protocol(
        [
            {
                "seq": 1,
                "agent": "lead.1",
                "kind": "agent_started",
                "task": "Q SECRET_KEY_99",
                "system": "",
            },
            {
                "seq": 2,
                "agent": "lead.2",
                "kind": "agent_started",
                "task": "Q SECRET_KEY_99",
                "system": "",
            },
            {"seq": 3, "agent": "lead.1", "kind": "agent_finished", "ok": True, "text": "R1"},
            {"seq": 4, "agent": "lead.2", "kind": "agent_finished", "ok": True, "text": "R2"},
        ],
        root_id="lead",
        expected_workers=["lead.1", "lead.2"],
        forbidden_inputs=("SECRET_KEY_99",),
    )
    assert secret_check.status == "FAIL" and "forbidden grading answer" in secret_check.detail

    # 3. Budget exhaustion mid-protocol (e.g. call ceiling 4 < 7 required) stops cleanly.
    calls_made = 0
    log3 = tmp_path / "budget" / EVENTS_FILE

    def capped_dispatch(spec: Any) -> Any:
        nonlocal calls_made
        if calls_made >= 4:
            raise ArenaError("the limit of 4 agent calls was reached")
        calls_made += 1
        from agent_arena.agents import run_agent

        return run_agent(spec, log)

    with EventLog(log3) as log:
        swarm = Swarm(
            root,
            "Evaluate claim X.",
            log,
            protocol="independent",
            parallel=1,
            scripts={
                "lead.1": ("Report 1",),
                "lead.2": ("Report 2",),
                "lead.3": ("Report 3",),
                "lead.1:challenge": ("Challenge 1",),
            },
            dispatch=capped_dispatch,
        )
        with pytest.raises(ArenaError, match="limit of 4 agent calls"):
            swarm.run()
    assert calls_made == 4
    assert not any(
        e.get("agent") == "lead" and e.get("kind") == "agent_started" for e in read_events(log3)
    )
