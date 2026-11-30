from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_arena import cli
from agent_arena.events import read_events

FAKE_CODEX = '''#!{python}
"""A stand-in for the Codex CLI: reads the prompt, edits files in the directory it is given."""
import json, sys
from pathlib import Path
args = sys.argv[1:]
work = Path(args[args.index("--cd") + 1])
prompt = sys.stdin.read()
reply = "done"
{behaviour}
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": reply}}}}))
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 1, "output_tokens": 1}}}}))
'''

RIGHT_ON_SECOND_TRY = """
(work / "answer.txt").write_text("right" if "Round 2" in prompt else "wrong")
"""
ALWAYS_WRONG = """
(work / "answer.txt").write_text("wrong " + str(prompt.count("Round")))
"""
CHECK = f"{sys.executable} -c \"import sys; sys.exit(open('answer.txt').read() != 'right')\""


def sh(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(key, "Test")
    for key in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(key, "test@localhost")
    monkeypatch.setenv("AGENT_PRICING_FILE", str(tmp_path / "no-pricing.toml"))
    path = tmp_path / "project"
    (path / "tests").mkdir(parents=True)
    (path / "README.md").write_text("# project\n")
    (path / "tests" / "test_it.py").write_text("def test_it():\n    assert True\n")
    sh(path, "init", "-q", "-b", "main")
    sh(path, "add", "-A")
    sh(path, "commit", "-q", "-m", "start")
    return path


def install_codex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, behaviour: str) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "codex"
    fake.write_text(FAKE_CODEX.format(python=sys.executable, behaviour=behaviour))
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")


def build(repo: Path, tmp_path: Path, capsys: Any, *extra: str) -> tuple[int, dict[str, Any]]:
    code = cli.main(
        ["build", "Write the right answer.", "--repo", str(repo), "--check", f"answer={CHECK}"]
        + ["--out", str(tmp_path / "runs"), "--json", *extra]
    )
    return code, json.loads(capsys.readouterr().out)


def events(result: dict[str, Any]) -> list[dict[str, Any]]:
    return list(read_events(Path(result["run_dir"]) / "events.jsonl"))


def test_failing_check_goes_back_to_the_agent_until_it_passes(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_ON_SECOND_TRY)
    head = sh(repo, "rev-parse", "HEAD")
    code, result = build(repo, tmp_path, capsys)
    assert code == 0 and result["ok"] and result["state"] == "passed" and result["rounds"] == 2
    assert result["checks"] == {"answer": "PASS"} and result["files_changed"] == 1
    # the work is on a new branch; the checked-out files and HEAD are untouched
    assert sh(repo, "show", f"{result['branch']}:answer.txt") == "right"
    assert not (repo / "answer.txt").exists() and sh(repo, "rev-parse", "HEAD") == head
    assert sh(repo, "status", "--porcelain") == ""
    assert not (Path(result["run_dir"]) / "work").exists()  # scaffolding removed
    log = sh(repo, "log", "--format=%s", f"main..{result['branch']}").split("\n")
    assert log[:2] == ["team build: round 2", "team build: round 1"]
    started = [e for e in events(result) if e["kind"] == "agent_started"]
    assert [e["agent"] for e in started] == ["round-1", "round-2"]
    assert started[0]["access"] == "write" and "never ask" in started[0]["system"]
    assert "## Checks that must pass\n- answer:" in started[0]["task"]
    assert "Check `answer` failed (exit 1" in started[1]["task"]
    checks = [(e["round"], e["status"]) for e in events(result) if e["kind"] == "check"]
    assert checks == [(1, "FAIL"), (2, "PASS")]


def test_gives_up_after_the_round_limit_and_keeps_the_branch(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, ALWAYS_WRONG)
    code, result = build(repo, tmp_path, capsys, "--rounds", "3")
    assert code == 1 and not result["ok"] and result["state"] == "failing"
    assert result["rounds"] == 3 and "failing: answer" in result["reason"]
    assert sh(repo, "show", f"{result['branch']}:answer.txt").startswith("wrong")


def test_an_agent_that_cannot_run_stops_at_once(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, "sys.exit(7)")
    code, result = build(repo, tmp_path, capsys, "--rounds", "5")
    assert code == 1 and result["state"] == "agent_failed" and result["rounds"] == 1
    assert "exited with code 7" in result["reason"]


def test_protected_files_are_put_back_and_the_agent_is_told(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    cheat = RIGHT_ON_SECOND_TRY + '(work / "tests" / "test_it.py").write_text("# gutted\\n")\n'
    install_codex(tmp_path, monkeypatch, cheat)
    code, result = build(repo, tmp_path, capsys, "--protect", "tests/*")
    assert code == 0
    kept = sh(repo, "show", f"{result['branch']}:tests/test_it.py")
    assert "assert True" in kept and "gutted" not in kept
    notes = [e["message"] for e in events(result) if e["kind"] == "note"]
    assert any("put back: tests/test_it.py" in note for note in notes)
    second = [e for e in events(result) if e["kind"] == "agent_started"][1]
    assert "You changed protected files (tests/test_it.py)" in second["task"]


def test_a_reviewer_can_send_passing_work_back_but_not_pass_failing_work(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    behaviour = """
if "## The change" in prompt:  # this call is the review
    ok = "honest" in prompt
    reply = json.dumps({"approved": ok, "findings": [] if ok else ["README invents a result"]})
else:
    (work / "answer.txt").write_text("right")
    (work / "README.md").write_text("honest" if "reviewer did not approve" in prompt else "99%")
"""
    install_codex(tmp_path, monkeypatch, behaviour)
    code, result = build(repo, tmp_path, capsys, "--review", "codex")
    assert code == 0 and result["rounds"] == 2
    order = [e["agent"] for e in events(result) if e["kind"] == "agent_started"]
    assert order == ["round-1", "review-1", "round-2", "review-2"]
    second = [e for e in events(result) if e["agent"] == "round-2" and e["kind"] == "agent_started"]
    assert "README invents a result" in second[0]["task"]
    assert sh(repo, "show", f"{result['branch']}:README.md") == "honest"


def test_uncommitted_changes_are_left_alone_and_noted(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_ON_SECOND_TRY)
    (repo / "scratch.txt").write_text("mine")
    code, result = build(repo, tmp_path, capsys)
    assert code == 0 and (repo / "scratch.txt").read_text() == "mine"
    assert "scratch.txt" not in sh(repo, "ls-tree", "-r", "--name-only", result["branch"])
    assert any("uncommitted" in e["message"] for e in events(result) if e["kind"] == "note")


def test_queue_runs_every_job_and_survives_a_bad_one(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_ON_SECOND_TRY)
    (tmp_path / "brief.md").write_text("Write the right answer, from a file.\n")
    queue = tmp_path / "tonight.toml"
    check = CHECK.replace("\\", "\\\\").replace('"', '\\"')
    queue.write_text(
        f'[defaults]\nagent = "codex"\nchecks = ["answer={check}"]\n\n'
        f'[[job]]\nname = "missing"\nrepo = "{tmp_path / "nowhere"}"\ntask = "x"\n\n'
        f'[[job]]\nname = "good"\nrepo = "{repo}"\ntask = "brief.md"\nrounds = 3\n'
    )
    assert cli.main(["queue", str(queue), "--dry-run"]) == 0
    assert "good: codex:default" in capsys.readouterr().out
    code = cli.main(["queue", str(queue), "--out", str(tmp_path / "runs"), "--quiet"])
    out = capsys.readouterr().out
    assert code == 1  # one job failed
    assert "missing: AGENT FAILED" in out and "good: PASSED" in out
    summary = (tmp_path / "tonight-summary.md").read_text()
    assert "| missing | agent failed |" in summary and "| good | passed | 2 | 1 |" in summary
    (run_dir,) = (tmp_path / "runs").iterdir()
    started = next(e for e in read_events(run_dir / "events.jsonl") if e["kind"] == "agent_started")
    assert "from a file" in started["task"]


def test_bad_arguments(repo: Path, tmp_path: Path, capsys: Any) -> None:
    args = ["build", "x", "--repo", str(repo), "--check", "a=true", "--out", str(tmp_path / "r")]
    assert cli.main([*args, "--agent", "openai:gpt"]) == 2
    assert "provider must be one of claude, codex" in capsys.readouterr().err
    assert cli.main(["build", "x", "--repo", str(tmp_path), "--check", "a=true"]) == 2
    assert "git rev-parse" in capsys.readouterr().err


def test_preflight_runs_checks_with_no_agent_and_leaves_nothing_behind(
    repo: Path, tmp_path: Path, capsys: Any
) -> None:
    queue = tmp_path / "q.toml"
    queue.write_text(
        f'[[job]]\nname = "p"\nrepo = "{repo}"\ntask = "x"\n'
        'checks = ["has_readme=test -f README.md", "has_answer=test -f answer.txt"]\n'
    )
    assert cli.main(["queue", str(queue), "--preflight"]) == 0
    out = capsys.readouterr().out
    assert "has_readme: PASS" in out and "has_answer: FAIL" in out
    assert sh(repo, "worktree", "list").count("\n") == 1 and sh(repo, "branch").strip() == "* main"


def test_portfolio_check_wants_a_result_a_run_section_and_a_post(tmp_path: Path) -> None:
    from agent_arena.portfolio_check import problems

    assert problems(tmp_path) == ["README.md is missing"]
    (tmp_path / "README.md").write_text("# x\n\nOne line.\n\n## Usage\nTODO\n")
    found = " | ".join(problems(tmp_path))
    assert "'## Result' section" in found and "'## Run it' section" in found
    assert "TODO" in found and "LINKEDIN.md" in found
    (tmp_path / "README.md").write_text(
        "# x\n\nOne line.\n\n## Result\nMAE 3.1.\n\nReproduce: `python demo.py`\n\n"
        "## Run it\n```\npip install -e .\n```\n"
    )
    (tmp_path / "LINKEDIN.md").write_text("word " * 120)
    assert problems(tmp_path) == []
    (tmp_path / "LINKEDIN.md").write_text("too short")
    assert "LINKEDIN.md is 2 words" in problems(tmp_path)[0]


def test_a_check_failing_identically_twice_stops_the_job_early(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, ALWAYS_WRONG)  # the agent does change things each round
    broken = f"{sys.executable} -c \"raise PermissionError('Operation not permitted')\""
    code = cli.main(
        ["build", "x", "--repo", str(repo), "--check", f"env={broken}", "--rounds", "8"]
        + ["--out", str(tmp_path / "runs"), "--json"]
    )
    result = json.loads(capsys.readouterr().out)
    assert code == 1 and result["rounds"] == 3  # not all eight
    assert "identical output three rounds" in result["reason"]
    assert "unable to pass on this machine (exit 1: PermissionError" in result["reason"]


def test_checks_get_a_scratch_tmpdir_outside_the_worktree(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_ON_SECOND_TRY.replace('"Round 2" in prompt', "True"))
    probe = (
        f'{sys.executable} -c "import os, tempfile, pathlib; '
        "t = pathlib.Path(tempfile.gettempdir()); (t / 'probe').write_text('x'); "
        'raise SystemExit(pathlib.Path.cwd() in t.parents or t == pathlib.Path.cwd())"'
    )
    code = cli.main(
        ["build", "x", "--repo", str(repo), "--check", f"tmp={probe}"]
        + ["--out", str(tmp_path / "runs"), "--json"]
    )
    result = json.loads(capsys.readouterr().out)
    assert code == 0 and (Path(result["run_dir"]) / "tmp" / "probe").is_file()
    assert "probe" not in sh(repo, "ls-tree", "-r", "--name-only", result["branch"])


def test_sandbox_profile_allows_the_work_directory_even_under_a_denied_one() -> None:
    from agent_arena.coderun import sandbox_profile

    home = Path("/Users/someone")
    work = home / ".team" / "runs" / "r1" / "work"
    profile = sandbox_profile(work, home, (work.parent / "tmp",))
    deny = profile.index('(deny file-read* (subpath "/Users/someone/.team"))')
    allow = profile.index(
        '(allow file-read* file-write* (subpath "/Users/someone/.team/runs/r1/work"))'
    )
    assert allow > deny  # later rules win
    assert '(subpath "/Users/someone/.team/runs/r1/tmp"))' in profile[deny:]


def test_several_builders_work_at_once_and_one_that_passed_is_chosen(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, RIGHT_ON_SECOND_TRY)
    code, result = build(repo, tmp_path, capsys, "--builders", "3", "--rounds", "3")
    assert code == 0 and result["ok"] and "builders passed" in result["reason"]
    branches = [line.strip() for line in sh(repo, "branch", "--list", "team/*").splitlines()]
    assert len(branches) == 3 and {name[-3:] for name in branches} == {"-b1", "-b2", "-b3"}
    assert result["branch"] in branches and len(result["attempts"]) == 3
    assert sh(repo, "show", f"{result['branch']}:answer.txt") == "right"
    started = {e["agent"] for e in events(result) if e["kind"] == "agent_started"}
    assert {"b1.round-1", "b2.round-1", "b3.round-1"} <= started
    checks = {e["name"] for e in events(result) if e["kind"] == "check"}
    assert {"b1.answer", "b2.answer", "b3.answer"} <= checks
    assert sh(repo, "status", "--porcelain") == ""
    assert not list(Path(result["run_dir"]).glob("b*/work"))


def test_no_builder_passing_is_reported_as_failing(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    install_codex(tmp_path, monkeypatch, ALWAYS_WRONG)
    code, result = build(repo, tmp_path, capsys, "--builders", "2", "--rounds", "1")
    assert code == 1 and not result["ok"] and "none of 2 builders passed" in result["reason"]
