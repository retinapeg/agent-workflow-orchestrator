from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_arena.coderun import (
    CodeResult,
    CodeRunner,
    extract_run_block,
    sandbox_profile,
    tool_instructions,
)
from agent_arena.errors import ArenaError
from agent_arena.events import EventLog, read_events
from agent_arena.runs import EVENTS_FILE
from agent_arena.swarm import Swarm, build_tree, count_calls, parse_layers, parse_models

FENCE = "```"


def block(code: str) -> str:
    return f"{FENCE}python run\n{code}\n{FENCE}"


def test_only_marked_blocks_run_and_the_last_one_wins() -> None:
    plain = f"Here is how you would do it:\n{FENCE}python\nprint('illustration')\n{FENCE}\n"
    assert extract_run_block(plain) is None
    assert extract_run_block("no code at all") is None
    two = f"{block('print(1)')}\nactually:\n{block('print(2)')}"
    assert extract_run_block(two) == "print(2)\n"
    assert extract_run_block(f"{FENCE}python run\n   \n{FENCE}") is None


def test_code_is_refused_without_a_sandbox_unless_explicitly_allowed() -> None:
    with pytest.raises(ArenaError, match="--allow-unsandboxed-code"):
        CodeRunner(platform="linux")
    runner = CodeRunner(platform="linux", allow_unsandboxed=True)
    assert not runner.sandboxed and runner.isolation == "limits only, NOT sandboxed"


def test_macos_profile_blocks_network_writes_and_credential_reads(tmp_path: Path) -> None:
    profile = sandbox_profile(tmp_path, Path("/Users/someone"))
    assert "(deny network*)" in profile and "(deny file-write*)" in profile
    assert f'(allow file-read* file-write* (subpath "{tmp_path.resolve()}"))' in profile
    for secret in (".ssh", ".aws", ".claude", ".codex", "Library/Keychains"):
        assert f'(deny file-read* (subpath "/Users/someone/{secret}"))' in profile


@pytest.fixture
def code() -> CodeRunner:
    return CodeRunner(platform="linux", allow_unsandboxed=True, timeout_seconds=5)


def test_runs_code_and_returns_what_it_printed(code: CodeRunner) -> None:
    result = code.run("import math\nprint(round(math.sqrt(13), 6))")
    assert (result.exit_code, result.timed_out, result.output) == (0, False, "3.605551")
    assert result.summary.startswith("exit code 0")


def test_errors_come_back_with_the_agents_own_line_numbers(code: CodeRunner) -> None:
    result = code.run("x = 1\nprint(undefined_name)")
    assert result.exit_code == 1 and "NameError" in result.output
    assert 'File "main.py", line 2' in result.output  # scratch path removed, line is theirs


def test_each_run_is_fresh_and_isolated_from_the_environment(
    code: CodeRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    assert code.run("open('state.txt', 'w').write('x'); print('wrote')").output == "wrote"
    probe = (
        "import os\n"
        "leaked = 'ANTHROPIC_API_KEY' in os.environ\n"
        "print(os.path.exists('state.txt'), leaked, sorted(os.listdir()))"
    )
    assert code.run(probe).output == "False False ['_launch.py', 'main.py']"


def test_limits_time_output_and_file_size(code: CodeRunner) -> None:
    slow = CodeRunner(platform="linux", allow_unsandboxed=True, timeout_seconds=1)
    timed = slow.run("import time\ntime.sleep(30)")
    assert timed.timed_out and timed.summary.startswith("timed out")
    loud = code.run("print('x' * 200000)")
    assert len(loud.output) < 13000 and "[output cut]" in loud.output
    big = code.run("open('big.bin', 'wb').write(b'0' * 30_000_000)")
    assert big.exit_code != 0  # over the file-size limit


def test_instructions_state_the_real_limits(code: CodeRunner) -> None:
    text = tool_instructions(code, 2)
    assert "```python run" in text and "at most 2 runs" in text and "5 seconds" in text
    assert "no network" in text


# --------------------------------------------------------------------------- in the swarm


class FakeCode(CodeRunner):
    """Records what it was asked to run; returns canned output."""

    def __init__(self, outputs: list[str]) -> None:
        super().__init__(platform="linux", allow_unsandboxed=True)
        self.ran: list[str] = []
        self._outputs = outputs

    def libraries(self) -> tuple[str, ...]:
        return ("numpy",)

    def run(self, code: str) -> CodeResult:
        self.ran.append(code)
        return CodeResult(0, False, self._outputs[len(self.ran) - 1], 0.1)


def swarm_with_code(tmp_path: Path, layers: str, scripts: dict, code: CodeRunner, rounds: int = 2):
    parsed = parse_layers(layers)
    root = build_tree(parsed, parse_models(["scripted"], len(parsed)))
    log = EventLog(tmp_path / "run" / EVENTS_FILE)
    result = Swarm(root, "E0?", log, scripts=scripts, code=code, code_rounds=rounds).run()
    log.close()
    return result, list(read_events(log.path))


def test_agent_runs_code_sees_the_output_and_then_answers(tmp_path: Path) -> None:
    code = FakeCode(["-2.802776"])
    scripts = {"lead": (f"I will diagonalise.\n{block('print(E0)')}", "FINAL ANSWER: -2.802776")}
    result, events = swarm_with_code(tmp_path, "1", scripts, code)
    assert result.final == "-2.802776" and code.ran == ["print(E0)\n"]
    assert len(result.results) == 2  # two model calls for the one agent
    (ran,) = [e for e in events if e["kind"] == "code"]
    assert (ran["agent"], ran["round"], ran["output"], ran["exit_code"]) == (
        "lead",
        1,
        "-2.802776",
        0,
    )
    first, second = [e for e in events if e["kind"] == "agent_started"]
    assert "You can run Python" in first["system"] and "FINAL ANSWER:" in first["system"]
    assert "You have no tools" not in first["system"]
    assert second["task"].startswith("E0?\n\n## Your work so far")
    assert "### What run 1 printed (exit code 0, 0.1s)\n```\n-2.802776\n```" in second["task"]
    assert "I will diagonalise." in second["task"] and "You have 1 run left." in second["task"]


def test_runs_are_capped_and_the_agent_is_told_when_none_are_left(tmp_path: Path) -> None:
    code = FakeCode(["1", "2", "3"])
    again = block("print('more')")
    scripts = {"lead": (again, again, f"still want one\n{again}\nFINAL ANSWER: 7")}
    result, events = swarm_with_code(tmp_path, "1", scripts, code, rounds=2)
    assert len(code.ran) == 2 and len(result.results) == 3 and result.final == "7"
    last = [e for e in events if e["kind"] == "agent_started"][-1]
    assert "You have no runs left" in last["task"]


def test_without_code_agents_are_told_they_have_no_tools(tmp_path: Path) -> None:
    parsed = parse_layers("1")
    root = build_tree(parsed, parse_models(["scripted"], 1))
    log = EventLog(tmp_path / "run" / EVENTS_FILE)
    reply = f"{block('print(1)')}\nFINAL ANSWER: 1"
    result = Swarm(root, "q", log, scripts={"lead": (reply,)}).run()
    log.close()
    events = list(read_events(log.path))
    assert len(result.results) == 1 and not [e for e in events if e["kind"] == "code"]
    assert "You have no tools" in events[0]["system"]


def test_planners_do_not_run_code_but_workers_and_leads_do(tmp_path: Path) -> None:
    code = FakeCode(["41", "42"])
    scripts = {
        "lead:plan": (f'{{"subtasks": ["compute it"]}}\n{block("print(0)")}',),
        "lead.1": (block("print(41)"), "worker says 41"),
        "lead": (block("print(42)"), "FINAL ANSWER: 42"),
    }
    result, events = swarm_with_code(tmp_path, "1,1", scripts, code)
    assert code.ran == ["print(41)\n", "print(42)\n"] and result.final == "42"
    assert [e["agent"] for e in events if e["kind"] == "code"] == ["lead.1", "lead"]
    plan = next(e for e in events if e["kind"] == "agent_started" and e["agent"] == "lead:plan")
    assert "can run Python" in plan["system"] and "python run" not in plan["system"]


def test_call_count_is_the_upper_bound_with_code_rounds() -> None:
    root = build_tree([1, 3], parse_models(["scripted"], 2))
    assert count_calls(root) == 5 and count_calls(root, 2) == 4 * 3 + 1


def test_sandbox_lets_tools_stat_the_parents_of_a_work_directory(tmp_path: Path) -> None:
    home = tmp_path / "home"
    work = home / ".team" / "runs" / "r1" / "work"
    work.mkdir(parents=True)
    profile = sandbox_profile(work, home)
    denied = profile.index(json.dumps(str(home / ".team")))
    for parent in (home / ".team", home / ".team" / "runs", home / ".team" / "runs" / "r1"):
        rule = f"(allow file-read-metadata (literal {json.dumps(str(parent.resolve()))}))"
        assert rule in profile and profile.index(rule) > denied
