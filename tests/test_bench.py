from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_arena import bench, cli
from agent_arena.bench import (
    Question,
    exact_answer,
    generate,
    load_results,
    parse_number,
    parse_sizes,
    render_report,
    score,
    spectrum,
)
from agent_arena.errors import ArenaError
from agent_arena.swarm import SwarmResult

np = pytest.importorskip("numpy")


@pytest.fixture(autouse=True)
def _no_real_pricing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_PRICING_FILE", str(tmp_path / "no-pricing.toml"))


# --------------------------------------------------------------------------- exact answers


def dense_levels(sites: int, boundary: str, delta: float, j2: float) -> Any:
    """An independent construction: Kronecker products of Pauli matrices on the full space."""
    sx = np.array([[0, 1], [1, 0]]) / 2
    sy = np.array([[0, -1j], [1j, 0]]) / 2
    sz = np.array([[1, 0], [0, -1]]) / 2

    def site(op: Any, k: int) -> Any:
        out = np.array([[1.0]])
        for position in range(sites):
            out = np.kron(out, op if position == k else np.eye(2))
        return out

    h = np.zeros((2**sites, 2**sites), dtype=complex)
    ring = boundary == "ring"
    for i in range(sites if ring else sites - 1):
        j = (i + 1) % sites
        h += site(sx, i) @ site(sx, j) + site(sy, i) @ site(sy, j)
        h += delta * site(sz, i) @ site(sz, j)
    if j2:
        for i in range(sites if ring else sites - 2):
            j = (i + 2) % sites
            for op in (sx, sy, sz):
                h += j2 * site(op, i) @ site(op, j)
    return np.linalg.eigvalsh(h)


@pytest.mark.parametrize(
    ("sites", "boundary", "delta", "j2"),
    [
        (3, "ring", 1.0, 0.0),
        (4, "ring", 1.0, 0.0),
        (4, "ring", 0.5, 0.0),
        (5, "ring", 2.0, 0.5),
        (5, "open", 1.5, 0.2),
        (6, "ring", 1.0, 0.0),
        (6, "open", 0.5, 0.5),
        (7, "ring", 1.0, 0.2),
    ],
)
def test_sector_diagonalisation_matches_an_independent_dense_construction(
    sites: int, boundary: str, delta: float, j2: float
) -> None:
    ours = sorted(
        value for sector in spectrum(sites, boundary, delta, j2).values() for value in sector
    )
    assert np.allclose(ours, dense_levels(sites, boundary, delta, j2), atol=1e-9)


def test_known_values() -> None:
    six = spectrum(6, "ring", 1.0, 0.0)
    assert exact_answer("ground_energy", six, None) == pytest.approx(-2.8027756377, abs=1e-9)
    assert exact_answer("degeneracy", six, None) == 1.0
    four = spectrum(4, "ring", 1.0, 0.0)
    assert exact_answer("ground_energy", four, None) == pytest.approx(-2.0)
    assert exact_answer("gap", four, None) == pytest.approx(1.0)
    assert exact_answer("sector_energy", four, 2) == pytest.approx(-1.0)  # total Sz = 1
    assert exact_answer("degeneracy", spectrum(3, "ring", 1.0, 0.0), None) == 4.0


def test_generation_is_reproducible_distinct_and_spread_over_kinds() -> None:
    first, again = generate(12, [4, 5, 6, 7], seed=3), generate(12, [4, 5, 6, 7], seed=3)
    assert first == again and generate(12, [4, 5, 6, 7], seed=4) != first
    assert len({q.text for q in first}) == 12
    assert [q.kind for q in first[:4]] == list(bench.KINDS)
    assert all(q.sites in {4, 5, 6, 7} and str(q.sites) in q.text for q in first)
    assert all(str(q.answer) not in q.text for q in first)  # the answer is not in the question
    with pytest.raises(ArenaError, match="between 3 and 14"):
        parse_sizes("2-20")
    assert parse_sizes("4-6,9") == [4, 5, 6, 9]


# --------------------------------------------------------------------------- scoring


def question(answer: float, kind: str = "ground_energy") -> Question:
    tolerance = 0.5 if kind == "degeneracy" else 5e-5
    return Question("q001", kind, 6, "ring", 1.0, 0.0, None, "text", answer, tolerance)


def outcome(final: str | None) -> SwarmResult:
    return SwarmResult(ok=True, stopped=False, answer="", final=final, results=[], checks=[])


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("-2.802776", -2.802776),
        ("E0 = −2.802776 J", -2.802776),
        ("E_0/J = -2.8028 for N=6", -2.8028),
        ("-3/4", -0.75),
        ("approximately 1.5e-3", 0.0015),
        ("4 (two doublets)", 4.0),
        ("unique", None),
        (None, None),
    ],
)
def test_parse_number(text: str | None, value: float | None) -> None:
    assert parse_number(text) == (pytest.approx(value) if value is not None else None)


def test_scoring_is_exact_within_tolerance() -> None:
    q = question(-2.8027756377)
    assert score(q, outcome("-2.802776")).status == "PASS"
    assert score(q, outcome("-2.8027")).status == "FAIL"  # four places is not enough
    assert score(q, outcome("-2.5")).status == "FAIL"
    assert score(q, outcome("it is unique")).status == "UNKNOWN"
    assert score(q, outcome(None)).status == "UNKNOWN"
    assert score(question(4.0, "degeneracy"), outcome("4")).status == "PASS"
    assert score(question(4.0, "degeneracy"), outcome("2")).status == "FAIL"
    assert "claimed -2.500000, exact -2.802776" in score(q, outcome("-2.5")).detail


@pytest.mark.parametrize(
    "final",
    [
        "E0 = \u22122.802776 J",
        "-2.802776 (in units of J)",
        "-2.802776 J, i.e. E0 = -2.802776",  # the same number twice is still one number
    ],
)
def test_one_number_with_a_name_or_unit_is_scored(final: str) -> None:
    assert score(question(-2.8027756377), outcome(final)).status == "PASS"


@pytest.mark.parametrize(
    "final",
    [
        "E0 = \u2212(2+\u221a13)/2 = \u22122.802776 J",  # a formula first...
        "E0 = \u22122.802776 J (\u2212(2+\u221a13)/2); unique, gap 0.6847 J",  # ...or last
        "-2.802776 \u00b1 0.000001",
    ],
)
def test_several_numbers_are_not_guessed_at(final: str) -> None:
    # Whichever number came first used to be scored, so the same correct answer passed or
    # failed on formatting alone.
    result = score(question(-2.8027756377), outcome(final))
    assert result.status == "UNKNOWN" and "expected one" in result.detail


def test_agents_are_told_the_format_at_run_time(tmp_path: Path) -> None:
    questions = make_questions(tmp_path, count=1)
    out = tmp_path / "results"
    args = ["bench", "run", str(questions), "--shape", "1", "--models", "scripted"]
    assert cli.main([*args, "--out", str(out), "--quiet"]) == 0
    (run_dir,) = (out / "runs").iterdir()
    assert "must hold one number and nothing else" in (run_dir / "question.md").read_text()
    stored = json.loads(questions.read_text())["questions"][0]["text"]
    assert "must hold one number" not in stored  # added at run time, not baked into the file


# --------------------------------------------------------------------------- command line


def test_generate_writes_a_file_and_will_not_overwrite(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "q.json"
    args = ["bench", "generate", str(path), "--count", "5", "--sizes", "4-6", "--seed", "9"]
    assert cli.main(args) == 0
    data = json.loads(path.read_text())
    assert len(data["questions"]) == 5 and data["seed"] == 9
    assert "Do not give it to an agent" in capsys.readouterr().out
    assert cli.main(args) == 2 and "already exists" in capsys.readouterr().err


def make_questions(tmp_path: Path, count: int = 3) -> Path:
    path = tmp_path / "q.json"
    assert cli.main(["bench", "generate", str(path), "--count", str(count), "--sizes", "4-5"]) == 0
    return path


def test_run_scores_every_question_at_every_shape_and_resumes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    questions = make_questions(tmp_path)
    out = tmp_path / "results"
    base = ["bench", "run", str(questions), "--models", "scripted", "--out", str(out), "--quiet"]
    assert cli.main([*base, "--shape", "1", "--shape", "1,2", "--dry-run"]) == 0
    assert (
        "6 runs (3 questions x 2 shapes, 0 already done), 15 model calls" in capsys.readouterr().out
    )
    assert not out.exists()

    assert cli.main([*base, "--shape", "1"]) == 0
    rows = load_results(out)
    assert [(r["question"], r["shape"], r["status"]) for r in rows] == [
        ("q001", "1", "UNKNOWN"),  # the scripted agent gives no FINAL ANSWER line
        ("q002", "1", "UNKNOWN"),
        ("q003", "1", "UNKNOWN"),
    ]
    assert all((out / "runs" / row["run"] / "events.jsonl").is_file() for row in rows)
    capsys.readouterr()

    assert cli.main([*base, "--shape", "1", "--shape", "1,2"]) == 0  # only the new shape runs
    text = capsys.readouterr().out
    assert "3 runs (3 questions x 2 shapes, 3 already done), 12 model calls" in text
    assert len(load_results(out)) == 6
    report = (out / "report.md").read_text()
    assert "| `1` | off | 3 | 0 | 0 | 3 | 0% | 3 |" in report
    assert "| `1,2` | off | 3 | 0 | 0 | 3 | 0% | 12 |" in report
    assert "is noise" in report  # the small-sample warning


def test_call_limit_covers_the_whole_benchmark(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    questions = make_questions(tmp_path, count=8)
    args = ["bench", "run", str(questions), "--models", "scripted", "--out", str(tmp_path / "r")]
    assert cli.main([*args, "--shape", "1,3,9", "--dry-run"]) == 0
    assert "136 model calls" in capsys.readouterr().out  # 8 x 17, under the limit of 150
    assert cli.main([*args, "--shape", "1,3,9", "--shape", "1,3"]) == 2
    assert "can make 176 model calls, over the limit of 150" in capsys.readouterr().err


def test_report_groups_by_shape_and_code_and_counts_costs() -> None:
    def row(question: str, shape: str, code: bool, status: str, cost: str | None) -> Any:
        fixed = {"kind": "gap", "sites": 6, "detail": "d", "calls": 5, "seconds": 10.0}
        chosen = {"question": question, "shape": shape, "code": code, "status": status}
        return fixed | chosen | {"cost_usd": cost}

    rows = [
        row("q001", "1", False, "FAIL", "0.10"),
        row("q002", "1", False, "PASS", "0.30"),
        row("q001", "1,3", True, "PASS", "0.50"),
        row("q002", "1,3", True, "ERROR", None),
    ]
    report = render_report(rows)
    assert "| `1` | off | 2 | 1 | 1 | 0 | 50% | 10 | $0.4000 | 10s |" in report
    assert "| `1,3` | on | 2 | 1 | 0 | 1 | 50% | 10 | $0.5000 + 1 unknown | 10s |" in report


# --------------------------------------------------------------------------- Fisher zeros


@pytest.mark.parametrize(
    ("logits", "real", "imaginary"),
    [
        ([0, 1], 0.0, 3.141592653589793),  # 1 + z
        ([0, 1, 2], 0.0, 2.0943951023931953),  # 1 + z + z^2: cube roots of unity
        ([0, 0, 1], 0.6931471805599453, 3.141592653589793),  # 2 + z
        ([0, 2], 0.0, 1.5707963267948966),  # 1 + z^2
    ],
)
def test_fisher_zeros_known_cases(logits: list[int], real: float, imaginary: float) -> None:
    got_real, got_imaginary, bound = bench.fisher_zeros(logits)[0]
    assert got_real == pytest.approx(real, abs=1e-12)
    assert got_imaginary == pytest.approx(imaginary, abs=1e-12) and bound < 1e-12


def test_fisher_zero_really_is_a_zero_and_nothing_is_nearer() -> None:
    logits = [0, 1, 4, 6, 7, 7, 7, 10, 10]
    zeros = bench.fisher_zeros(logits)
    real, imaginary, _ = zeros[0]
    beta = complex(real, imaginary)
    assert abs(sum(np.exp(beta * k) for k in logits)) < 1e-9
    assert all(other[1] >= imaginary for other in zeros) and len(zeros) == 5  # degree 10


def test_repeated_roots_are_rejected_as_ill_conditioned() -> None:
    binomial = [0] + [1] * 4 + [2] * 6 + [3] * 4 + [4]  # (1 + z)^4
    assert max(bound for _, _, bound in bench.fisher_zeros(binomial)) > bench.MAX_ROOT_ERROR


def test_fisher_generation_is_reproducible_and_states_the_logits() -> None:
    first = bench.generate_fisher(8, [6, 8, 10, 12], seed=2)
    assert first == bench.generate_fisher(8, [6, 8, 10, 12], seed=2)
    assert {q.family for q in first} == {"fisher"} and len({q.text for q in first}) == 8
    assert [q.kind for q in first[:2]] == ["fisher_im", "fisher_re"]
    for q in first:
        assert "l = [0, " in q.text and "smallest Im(beta)" in q.text
        assert 0 < q.answer <= 3.1416 if q.kind == "fisher_im" else True


def test_generate_cli_family_and_old_files_still_load(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "fisher.json"
    args = ["bench", "generate", str(path), "--family", "fisher", "--count", "4", "--seed", "3"]
    assert cli.main(args) == 0
    data = json.loads(path.read_text())
    assert data["family"] == "fisher" and data["sizes"] == "6-24"
    assert bench.load_questions(path)[0].family == "fisher"
    for item in data["questions"]:
        del item["family"]  # a file written before families existed
    path.write_text(json.dumps(data))
    assert bench.load_questions(path)[0].family == "spin"
    assert cli.main(["bench", "generate", str(tmp_path / "x.json"), "--sizes", "4-20"]) == 2
    assert "between 3 and 14 sites" in capsys.readouterr().err


def test_runs_whose_agents_fail_are_not_recorded_as_answers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    questions = make_questions(tmp_path, count=4)
    monkeypatch.setenv("PATH", str(tmp_path))  # no `codex` anywhere: every run fails
    out = tmp_path / "results"
    code = cli.main(
        ["bench", "run", str(questions), "--shape", "1", "--models", "codex:default"]
        + ["--out", str(out), "--quiet"]
    )
    text = capsys.readouterr().out
    assert code == 3 and "Two runs in a row failed" in text
    assert load_results(out) == []  # nothing recorded, so a rerun tries them all again


def test_vote_takes_the_most_common_single_number_and_breaks_ties_by_order() -> None:
    from agent_arena.bench import vote

    finals = ["FINAL ANSWER: 0.5", "FINAL ANSWER: 0.25", "FINAL ANSWER: 0.250001", None, "none"]
    assert vote(finals) == (0.25, 2, 3)
    assert vote(["FINAL ANSWER: 1", "FINAL ANSWER: 2"]) == (1.0, 1, 2)  # a tie: first given
    assert vote(["FINAL ANSWER: 2", "FINAL ANSWER: 1"]) == (2.0, 1, 2)
    assert vote(["FINAL ANSWER: 1 or 2", None]) == (None, 0, 0)  # two numbers is not a vote


def test_retries_run_independent_single_agents_and_record_one_row_per_question(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    questions = make_questions(tmp_path, count=2)
    out = tmp_path / "results"
    base = ["bench", "run", str(questions), "--models", "scripted", "--out", str(out), "--quiet"]
    assert cli.main([*base, "--shape", "1", "--retries", "3", "--dry-run"]) == 0
    assert (
        "4 runs (2 questions x 2 setups, 0 already done), 8 model calls" in capsys.readouterr().out
    )
    assert cli.main([*base, "--shape", "1", "--retries", "3"]) == 0
    rows = [row for row in load_results(out) if row["shape"] == "1x3"]
    assert [(r["question"], r["calls"], r["attempts_answered"]) for r in rows] == [
        ("q001", 3, 3),
        ("q002", 3, 3),
    ]
    assert all(row["status"] == "UNKNOWN" for row in rows)  # the scripted agent gives no number
    assert len(list((out / "runs").iterdir())) == 2 + 6
    assert "| `1x3` | off | 2 |" in (out / "report.md").read_text()
    capsys.readouterr()
    assert cli.main([*base, "--shape", "1", "--retries", "3"]) == 0  # nothing left to do
    assert "0 runs" in capsys.readouterr().out
    assert cli.main([*base, "--shape", "1", "--retries", "1"]) == 2
