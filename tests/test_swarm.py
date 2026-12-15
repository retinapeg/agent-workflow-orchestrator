from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_arena import cli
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
    walk,
)


@pytest.fixture(autouse=True)
def _no_real_pricing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_PRICING_FILE", str(tmp_path / "no-pricing.toml"))


def tree(layers: str, *models: str) -> Any:
    parsed = parse_layers(layers)
    return build_tree(parsed, parse_models(list(models) or ["scripted"], len(parsed)))


# --------------------------------------------------------------------------- shape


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
