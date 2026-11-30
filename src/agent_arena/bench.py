"""``team bench``: does a bigger swarm get more answers right, and what does it cost?

Three steps, each its own sub-command:

``generate``  write a set of spin-chain questions with their exact answers
``run``       put every question to every shape you name, and score each answer
``report``    accuracy, cost and time per shape

The questions are generated, not collected: each run of ``generate`` with a new seed draws new
Hamiltonians, so no model can have seen them. Each answer is scored by comparing the number in
the swarm's FINAL ANSWER line with the exact value from diagonalisation. No model judges
anything.
"""

from __future__ import annotations

import argparse
import importlib
import json
import random
import re
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from decimal import Decimal
from fractions import Fraction
from itertools import combinations
from pathlib import Path
from typing import Any, TextIO

from .ask import LivePrinter, format_usd, load_prices
from .errors import ArenaError
from .swarm import (
    CheckResult,
    Node,
    Settings,
    SwarmResult,
    add_code_arguments,
    build_tree,
    code_runner_from,
    count_calls,
    execute,
    parse_layers,
    parse_models,
)

# Added to every question at run time, so the scorer never has to choose between numbers.
ANSWER_FORMAT = (
    "\n\nThe FINAL ANSWER line must hold one number and nothing else, written as a plain "
    "decimal (or an integer for a count), for example: FINAL ANSWER: -1.234567"
)
RESULTS_FILE = "results.jsonl"
REPORT_FILE = "report.md"
DEFAULT_MAX_CALLS = 150
KINDS = ("ground_energy", "gap", "sector_energy", "degeneracy")
NUMBER = re.compile(r"(?<![A-Za-z_\d.])[-+−]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?(?:\s*/\s*\d+)?")


@dataclass(frozen=True)
class Question:
    id: str
    kind: str
    sites: int
    boundary: str  # "ring" or "open"
    delta: float
    j2: float
    sector: int | None  # total S^z, for sector_energy
    text: str
    answer: float
    tolerance: float
    family: str = "spin"  # "spin" or "fisher"; `sites` is the size dial for both


# --------------------------------------------------------------------------- exact answers


def _numpy() -> Any:
    try:  # optional dependency, loaded by name so the rest of the tool works without it
        numpy = importlib.import_module("numpy")
    except ImportError as exc:
        raise ArenaError(
            "generating questions needs numpy for the exact answers: pip install numpy"
        ) from exc
    return numpy


def bonds(sites: int, boundary: str, j2: float) -> list[tuple[int, int, float, bool]]:
    """(i, j, coupling, is_nearest) for every term of the sums in the question, taken literally.

    On a ring every i from 1 to N contributes a term, exactly as the question writes it, so a
    very short ring counts a pair once per term that names it.
    """
    out = []
    for step, coupling in ((1, 1.0), (2, j2)):
        if coupling == 0.0:
            continue
        for i in range(sites if boundary == "ring" else sites - step):
            out.append((i, (i + step) % sites, coupling, step == 1))
    return out


def sector_levels(sites: int, up: int, boundary: str, delta: float, j2: float) -> list[float]:
    """Every eigenvalue in the sector with ``up`` up-spins, ascending."""
    np = _numpy()
    states = [sum(1 << k for k in chosen) for chosen in combinations(range(sites), up)]
    index = {state: position for position, state in enumerate(states)}
    matrix = np.zeros((len(states), len(states)))
    for i, j, coupling, nearest in bonds(sites, boundary, j2):
        zz = coupling * (delta if nearest else 1.0)  # only nearest bonds carry the anisotropy
        for state, position in index.items():
            if (state >> i) & 1 == (state >> j) & 1:
                matrix[position, position] += 0.25 * zz
            else:
                matrix[position, position] -= 0.25 * zz
                matrix[index[state ^ (1 << i) ^ (1 << j)], position] += 0.5 * coupling
    return [float(value) for value in np.linalg.eigvalsh(matrix)]


def spectrum(sites: int, boundary: str, delta: float, j2: float) -> dict[int, list[float]]:
    """Levels by total S^z doubled (so the keys are integers for odd chains too)."""
    return {
        2 * up - sites: sector_levels(sites, up, boundary, delta, j2) for up in range(sites + 1)
    }


def exact_answer(kind: str, levels: dict[int, list[float]], sector_2sz: int | None) -> float:
    everything = sorted(value for sector in levels.values() for value in sector)
    ground = everything[0]
    if kind == "ground_energy":
        return ground
    if kind == "degeneracy":
        return float(sum(1 for value in everything if value - ground < 1e-8))
    if kind == "gap":
        return next(value for value in everything if value - ground > 1e-8) - ground
    if kind == "sector_energy" and sector_2sz is not None:
        return levels[sector_2sz][0]
    raise ArenaError(f"unknown question kind: {kind}")


# --------------------------------------------------------------------------- question text


def hamiltonian_text(sites: int, boundary: str, delta: float, j2: float) -> str:
    ring = boundary == "ring"
    edge = (
        f"with periodic boundary conditions (site {sites + 1} is site 1)"
        if ring
        else "with open boundary conditions (no bond between the last site and the first)"
    )
    upper = sites if ring else sites - 1
    lines = [
        f"Consider a chain of N = {sites} spin-1/2 sites {edge}. With S = sigma/2 and hbar = 1,",
        "",
        f"    H = sum_{{i=1..{upper}}} [ Sx_i Sx_(i+1) + Sy_i Sy_(i+1) + D * Sz_i Sz_(i+1) ]",
    ]
    if j2:
        second = sites if ring else sites - 2
        lines.append(f"        + J2 * sum_{{i=1..{second}}} S_i . S_(i+2)")
    lines += ["", f"with D = {delta:g}" + (f" and J2 = {j2:g}." if j2 else ".")]
    if ring:
        lines.append("Site indices wrap around the ring, and every term of each sum is counted.")
    return "\n".join(lines)


def ask_text(kind: str, sector_2sz: int | None) -> str:
    if kind == "ground_energy":
        return "What is the ground-state energy? Give a decimal number to six decimal places."
    if kind == "gap":
        return (
            "What is the energy gap between the ground-state energy and the lowest energy level "
            "strictly above it (ignore degenerate copies of the ground state)? Give a decimal "
            "number to six decimal places."
        )
    if kind == "degeneracy":
        return (
            "How many linearly independent eigenstates have the ground-state energy (the "
            "ground-state degeneracy, counting all values of total Sz)? Give an integer."
        )
    sz = Fraction(sector_2sz or 0, 2)
    return (
        f"What is the lowest energy among states with total Sz = {sz}? Give a decimal number to "
        "six decimal places."
    )


def generate(count: int, sizes: list[int], seed: int) -> list[Question]:
    rng = random.Random(seed)
    cache: dict[tuple[int, str, float, float], dict[int, list[float]]] = {}
    questions: list[Question] = []
    seen: set[tuple[Any, ...]] = set()
    attempts = 0
    while len(questions) < count:
        attempts += 1
        if attempts > count * 200:
            raise ArenaError("could not draw that many distinct questions; widen --sizes")
        sites = rng.choice(sizes)
        boundary = rng.choice(("ring", "open"))
        delta = rng.choice((0.5, 1.0, 1.0, 1.5, 2.0))
        j2 = rng.choice((0.0, 0.0, 0.2, 0.5)) if sites >= 5 else 0.0
        kind = KINDS[len(questions) % len(KINDS)]  # an even spread of kinds
        sector = None
        if kind == "sector_energy":
            sector = rng.choice([value for value in range(2 - sites % 2, sites, 2)] or [sites])
        key = (sites, boundary, delta, j2, kind, sector)
        if key in seen:
            continue
        seen.add(key)
        model = (sites, boundary, delta, j2)
        if model not in cache:
            cache[model] = spectrum(*model)
        answer = exact_answer(kind, cache[model], sector)
        text = f"{hamiltonian_text(*model)}\n\n{ask_text(kind, sector)}"
        questions.append(
            Question(
                id=f"q{len(questions) + 1:03d}",
                kind=kind,
                sites=sites,
                boundary=boundary,
                delta=delta,
                j2=j2,
                sector=sector,
                text=text,
                answer=round(answer, 10),
                tolerance=0.5 if kind == "degeneracy" else 5e-5,
            )
        )
    return questions


# --------------------------------------------------------------------------- Fisher zeros

FISHER_KINDS = ("fisher_im", "fisher_re")
MAX_ROOT_ERROR = 1e-9  # reject a draw whose roots cannot be located at least this well
MIN_SEPARATION = 1e-3  # ...or whose nearest zero has a rival almost as near the real axis


def fisher_zeros(logits: list[int]) -> list[tuple[float, float, float]]:
    """Zeros of Z(beta) = sum_i exp(beta * l_i) with 0 < Im(beta) <= pi, nearest the axis first.

    With z = exp(beta), Z is a polynomial in z whose coefficient of z^k is the number of logits
    equal to k, so its roots are the zeros: beta = ln|z| + i arg(z). Each entry is
    (Re beta, Im beta, error bound on z). The bound is the first-order rounding error of
    evaluating the polynomial, divided by the size of its derivative there; it is infinite at a
    repeated root, where the position is not well determined in floating point.
    """
    np = _numpy()
    counts = [0.0] * (max(logits) + 1)
    for logit in logits:
        counts[logit] += 1.0
    high_first = np.array(counts[::-1])
    derivative = np.polyder(high_first)
    roots = np.roots(high_first).astype(complex)
    for _ in range(4):  # Newton polish
        slope = np.polyval(derivative, roots)
        safe = np.where(slope == 0, 1.0, slope)
        roots = roots - np.where(slope == 0, 0.0, np.polyval(high_first, roots) / safe)
    zeros = []
    for root in roots:
        angle = float(np.angle(root))
        if angle <= 1e-12:  # the conjugate half; no root is real and positive
            continue
        size = float(np.polyval(np.abs(high_first), abs(root)))
        slope = abs(complex(np.polyval(derivative, root)))
        bound = float("inf") if slope == 0 else 64 * 2.2e-16 * size / slope
        zeros.append((float(np.log(abs(root))), angle, bound))
    return sorted(zeros, key=lambda zero: zero[1])


def fisher_text(logits: list[int], kind: str) -> str:
    part = "imaginary part, Im(beta)," if kind == "fisher_im" else "real part, Re(beta),"
    return (
        f"A softmax over a vocabulary of {len(logits)} tokens has the integer logits\n\n"
        f"    l = {sorted(logits)}\n\n"
        "Its partition function at inverse temperature beta is\n\n"
        "    Z(beta) = sum_i exp(beta * l_i).\n\n"
        "Z is positive for every real beta, but it has zeros at complex beta (Fisher zeros), and "
        "they repeat with period 2*pi*i. Among the zeros with 0 < Im(beta) <= pi, take the one "
        "closest to the real axis, that is the one with the smallest Im(beta).\n\n"
        f"What is the {part} of that zero? Give a decimal number to six decimal places."
    )


def fisher_question(rng: random.Random, degree: int, kind: str) -> tuple[list[int], float] | None:
    """One draw: logits and the exact answer, or None if the draw is ill-conditioned."""
    vocabulary = rng.randint(degree // 2 + 2, 2 * degree + 2)
    logits = [0, degree] + [rng.randint(0, degree) for _ in range(vocabulary - 2)]
    zeros = fisher_zeros(logits)
    if not zeros or max(bound for _, _, bound in zeros) > MAX_ROOT_ERROR:
        return None
    if len(zeros) > 1 and zeros[1][1] - zeros[0][1] < MIN_SEPARATION:
        return None  # two zeros almost equally near: which is "nearest" would be a coin toss
    real, imaginary, _ = zeros[0]
    return logits, (imaginary if kind == "fisher_im" else real)


def generate_fisher(count: int, sizes: list[int], seed: int) -> list[Question]:
    rng = random.Random(seed)
    questions: list[Question] = []
    seen: set[tuple[Any, ...]] = set()
    attempts = 0
    while len(questions) < count:
        attempts += 1
        if attempts > count * 400:
            raise ArenaError("could not draw that many well-conditioned questions; widen --sizes")
        degree = rng.choice(sizes)
        kind = FISHER_KINDS[len(questions) % len(FISHER_KINDS)]
        drawn = fisher_question(rng, degree, kind)
        if drawn is None:
            continue
        logits, answer = drawn
        key = (tuple(sorted(logits)), kind)
        if key in seen:
            continue
        seen.add(key)
        questions.append(
            Question(
                id=f"q{len(questions) + 1:03d}",
                kind=kind,
                sites=degree,
                boundary="",
                delta=0.0,
                j2=0.0,
                sector=None,
                text=fisher_text(logits, kind),
                answer=round(answer, 10),
                tolerance=5e-5,
                family="fisher",
            )
        )
    return questions


# --------------------------------------------------------------------------- scoring


def parse_number(text: str | None) -> float | None:
    """The first number in ``text``; ``-3/4`` and a unicode minus are understood."""
    match = NUMBER.search(text or "")
    if not match:
        return None
    token = match.group(0).replace("−", "-").replace(" ", "")
    try:
        if "/" in token:
            top, bottom = token.split("/")
            return float(top) / float(bottom)
        return float(token)
    except (ValueError, ZeroDivisionError):
        return None


def final_numbers(text: str | None) -> list[float]:
    """Every distinct number on the line, in order of appearance."""
    values: list[float] = []
    for match in NUMBER.finditer(text or ""):
        value = parse_number(match.group(0))
        if value is not None and not any(abs(value - seen) < 1e-12 for seen in values):
            values.append(value)
    return values


def score(question: Question, result: SwarmResult) -> CheckResult:
    """Compare the one number on the FINAL ANSWER line with the exact value.

    A line holding several different numbers (a formula beside its value, an answer with an
    error bar) is not scored: picking one would be the scorer guessing, and which one comes
    first is a matter of formatting, not physics. It is reported as no answer, not as wrong.
    """
    numbers = final_numbers(result.final)
    if not numbers:
        return CheckResult("exact", "UNKNOWN", "no number in the FINAL ANSWER line")
    if len(numbers) > 1:
        shown = ", ".join(f"{value:g}" for value in numbers[:4])
        return CheckResult(
            "exact", "UNKNOWN", f"several numbers on the FINAL ANSWER line ({shown}); expected one"
        )
    claimed = numbers[0]
    ok = abs(claimed - question.answer) <= question.tolerance
    detail = f"claimed {claimed:.6f}, exact {question.answer:.6f}"
    return CheckResult("exact", "PASS" if ok else "FAIL", detail)


def vote(finals: list[str | None]) -> tuple[float | None, int, int]:
    """The most common answer among independent attempts: (value, votes for it, valid votes).

    An attempt votes only if its FINAL ANSWER line holds exactly one number. Answers are
    compared to five decimal places. A tie goes to the answer that was given first, so the
    result does not depend on anything but the attempts and their order.
    """
    tally: dict[float, list[int]] = {}
    for index, final in enumerate(finals):
        numbers = final_numbers(final)
        if len(numbers) == 1:
            tally.setdefault(round(numbers[0], 5), []).append(index)
    if not tally:
        return None, 0, 0
    value, supporters = max(tally.items(), key=lambda item: (len(item[1]), -item[1][0]))
    return value, len(supporters), sum(len(indexes) for indexes in tally.values())


def retried(
    question: Question,
    attempts: int,
    root: Node,
    out_dir: Path,
    settings: Settings,
    parallel: int,
) -> dict[str, Any]:
    """One question answered by `attempts` independent single agents, then a plurality vote.

    This is the matched-budget baseline for a swarm: the same number of model calls, spent on
    plain repetition with no planning, no division of work and no synthesis.
    """
    started = time.monotonic()

    def attempt(number: int) -> tuple[Any, Path]:
        return execute(
            question.text + ANSWER_FORMAT,
            root,
            [1],
            out_dir / "runs",
            settings,
            scorer=scorer_for(question),
            listener=None,
            label=f"{question.id}-try{number:03d}",
        )

    with ThreadPoolExecutor(max_workers=max(1, parallel)) as pool:
        done = list(pool.map(attempt, range(1, attempts + 1)))
    results = [result for result, _ in done]
    stopped = any(result.stopped for result in results)
    answered = [result for result in results if result.ok]
    value, votes, valid = vote([result.final for result in answered])
    right_alone = sum(
        1
        for result in answered
        if any(check.name == "exact" and check.status == "PASS" for check in result.checks)
    )
    if value is None:
        status, detail = "UNKNOWN", "no attempt gave a single number"
    else:
        ok = abs(value - question.answer) <= question.tolerance
        status = "PASS" if ok else "FAIL"
        detail = (
            f"voted {value:.6f} ({votes} of {valid} votes), exact {question.answer:.6f}; "
            f"{right_alone} of {len(answered)} attempts right on their own"
        )
    costs = [result.cost_usd for result in answered]
    return {
        "question": question.id,
        "kind": question.kind,
        "sites": question.sites,
        "shape": f"1x{attempts}",
        "code": False,
        "status": "STOPPED" if stopped else status,
        "detail": detail,
        "final": None if value is None else f"{value:.6f}",
        "expected": question.answer,
        "calls": sum(len(result.results) for result in results),
        "failed_agents": len(results) - len(answered),
        "attempts": attempts,
        "attempts_answered": len(answered),
        "attempts_right": right_alone,
        "cost_usd": None
        if not costs or any(cost is None for cost in costs)
        else str(sum((Decimal(cost or "0") for cost in costs), Decimal(0))),
        "cost_estimated": any(result.cost_estimated for result in answered),
        "seconds": round(time.monotonic() - started, 1),
        "run": done[0][1].name if done else "",
    }


def scorer_for(question: Question) -> Callable[[SwarmResult], CheckResult]:
    return lambda result: score(question, result)


# --------------------------------------------------------------------------- files


def load_questions(path: Path) -> list[Question]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return [Question(**item) for item in data["questions"]]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ArenaError(f"cannot read questions from {path}: {exc}") from exc


def load_results(out_dir: Path) -> list[dict[str, Any]]:
    path = out_dir / RESULTS_FILE
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


# --------------------------------------------------------------------------- report


def summarise(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, bool], list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault((row["shape"], bool(row["code"])), []).append(row)
    table = []
    for (shape, code), items in groups.items():
        costs = [Decimal(item["cost_usd"]) for item in items if item.get("cost_usd")]
        passed = sum(item["status"] == "PASS" for item in items)
        table.append(
            {
                "shape": shape,
                "code": code,
                "questions": len(items),
                "passed": passed,
                "failed": sum(item["status"] == "FAIL" for item in items),
                "no_answer": sum(item["status"] not in {"PASS", "FAIL"} for item in items),
                "accuracy": passed / len(items),
                "calls": sum(item["calls"] for item in items),
                "cost_usd": str(sum(costs, Decimal(0))) if costs else None,
                "cost_unknown": len(items) - len(costs),
                "cost_estimated": any(item.get("cost_estimated") for item in items),
                "seconds": sum(item["seconds"] for item in items) / len(items),
            }
        )
    return sorted(table, key=lambda r: (len(r["shape"].split(",")), r["shape"], r["code"]))


def render_report(rows: list[dict[str, Any]]) -> str:
    table = summarise(rows)
    lines = [
        "# Swarm benchmark",
        "",
        "Accuracy is the share of questions whose FINAL ANSWER matched the exact value. "
        '"No answer" means the run failed, was stopped, or gave no number.',
        "",
        "| Shape | Code | Questions | Right | Wrong | No answer | Accuracy | Calls | Cost | "
        "Mean time |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in table:
        cost = format_usd(row["cost_usd"], row["cost_estimated"]).replace(" at API prices", "")
        if row["cost_unknown"] and row["cost_usd"]:
            cost += f" + {row['cost_unknown']} unknown"
        lines.append(
            f"| `{row['shape']}` | {'on' if row['code'] else 'off'} | {row['questions']} | "
            f"{row['passed']} | {row['failed']} | {row['no_answer']} | {row['accuracy']:.0%} | "
            f"{row['calls']} | {cost} | {row['seconds']:.0f}s |"
        )
    lines += [
        "",
        "## Every question",
        "",
        "| Question | Kind | N | Shape | Code | Result | Detail |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in sorted(rows, key=lambda r: (r["question"], r["shape"], r["code"])):
        lines.append(
            f"| {row['question']} | {row['kind']} | {row['sites']} | `{row['shape']}` | "
            f"{'on' if row['code'] else 'off'} | {row['status']} | {row['detail']} |"
        )
    if any(row["cost_estimated"] for row in table):
        lines += [
            "",
            "Costs marked ≈ are estimates at API list prices: those runs were on a subscription "
            "and had no marginal cost.",
        ]
    smallest = min((row["questions"] for row in table), default=0)
    if 0 < smallest < 30:
        lines += [
            "",
            f"With {smallest} questions per row, a difference of one or two answers is noise. "
            "Treat gaps between rows as a hint, not a result, until the set is larger.",
        ]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- commands


FAMILIES = {"spin": ("4-10", 14, "sites"), "fisher": ("6-24", 60, "for the largest logit")}


def parse_sizes(value: str, family: str = "spin") -> list[int]:
    limit, unit = FAMILIES[family][1], FAMILIES[family][2]
    try:
        sizes: set[int] = set()
        for part in value.split(","):
            low, _, high = part.partition("-")
            sizes.update(range(int(low), int(high or low) + 1))
    except ValueError as exc:
        raise ArenaError(f"--sizes {value!r}: write it like 4-10 or 4,6,8") from exc
    if not sizes or min(sizes) < 3 or max(sizes) > limit:
        raise ArenaError(f"--sizes must be between 3 and {limit} {unit}")
    return sorted(sizes)


def add_arguments(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="bench_action", required=True)

    make = actions.add_parser("generate", help="write a question set with exact answers")
    make.add_argument("out", help="file to write, for example questions.json")
    make.add_argument("--count", type=int, default=20)
    make.add_argument(
        "--family",
        choices=tuple(FAMILIES),
        default="spin",
        help="spin: spin-chain spectra. fisher: complex-temperature zeros of a softmax",
    )
    make.add_argument(
        "--sizes",
        help="difficulty range: chain lengths for spin (default 4-10, max 14), "
        "largest logit for fisher (default 6-24, max 60)",
    )
    make.add_argument("--seed", type=int, default=1, help="a new seed gives new questions")

    go = actions.add_parser("run", help="put every question to every shape, and score it")
    go.add_argument("questions", help="file written by `team bench generate`")
    go.add_argument(
        "--retries",
        action="append",
        type=int,
        default=[],
        metavar="K",
        help="repeat: also answer each question with K independent single agents and take "
        "the most common answer. The matched-budget baseline for a swarm of K calls",
    )
    go.add_argument(
        "--shape", action="append", required=True, metavar="LAYERS", help="repeat: 1  1,3  1,3,9"
    )
    go.add_argument(
        "--models",
        nargs="+",
        required=True,
        metavar="PROVIDER:MODEL",
        help="one entry per layer, lead first, as for `team swarm`",
    )
    go.add_argument("--out", required=True, help="results directory; rerun to resume")
    go.add_argument("--limit", type=int, help="use only the first N questions")
    go.add_argument("--parallel", type=int, default=3, help="model calls running at once")
    go.add_argument(
        "--max-calls",
        type=int,
        default=DEFAULT_MAX_CALLS,
        help=f"refuse to start if the whole benchmark can make more model calls "
        f"(default {DEFAULT_MAX_CALLS})",
    )
    add_code_arguments(go)
    go.add_argument("--effort", help="reasoning effort, passed to providers that take one")
    go.add_argument("--timeout", type=int, default=600, help="seconds per model call")
    go.add_argument("--max-output-tokens", type=int, default=8000)
    go.add_argument("--pricing", help="pricing TOML used to cost API and Codex calls")
    go.add_argument("--dry-run", action="store_true", help="show what would run, and stop")
    go.add_argument("--quiet", action="store_true", help="do not print the live stream")

    show = actions.add_parser("report", help="accuracy, cost and time per shape")
    show.add_argument("out", help="results directory given to `team bench run --out`")


def run(args: argparse.Namespace, out: TextIO | None = None) -> int:
    stream = out or sys.stdout
    if args.bench_action == "generate":
        return _generate(args, stream)
    if args.bench_action == "report":
        return _show(args, stream)
    return _run(args, stream)


def _generate(args: argparse.Namespace, stream: TextIO) -> int:
    path = Path(args.out).expanduser()
    if path.exists():
        raise ArenaError(f"{path} already exists; choose another name or delete it")
    sizes = args.sizes or FAMILIES[args.family][0]
    make = generate_fisher if args.family == "fisher" else generate
    questions = make(args.count, parse_sizes(sizes, args.family), args.seed)
    payload = {
        "family": args.family,
        "seed": args.seed,
        "sizes": sizes,
        "questions": [asdict(q) for q in questions],
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {len(questions)} questions to {path}", file=stream)
    print("The file holds the exact answers. Do not give it to an agent.", file=stream)
    return 0


def _show(args: argparse.Namespace, stream: TextIO) -> int:
    out_dir = Path(args.out).expanduser()
    rows = load_results(out_dir)
    if not rows:
        raise ArenaError(f"no results in {out_dir}")
    report = render_report(rows)
    (out_dir / REPORT_FILE).write_text(report, encoding="utf-8")
    print(report, file=stream)
    return 0


def _run(args: argparse.Namespace, stream: TextIO) -> int:
    questions = load_questions(Path(args.questions).expanduser())[: args.limit]
    if not questions:
        raise ArenaError("no questions to run")
    rounds = args.code_rounds if args.code else 0
    shapes: list[tuple[str, list[int], Node]] = []
    for value in args.shape:
        layers = parse_layers(value)
        # A --models list written for the deepest shape also serves the shallower ones.
        models = parse_models(args.models[: len(layers)], len(layers))
        shapes.append((",".join(map(str, layers)), layers, build_tree(layers, models)))

    out_dir = Path(args.out).expanduser()
    if any(not 2 <= value <= 500 for value in args.retries):
        raise ArenaError("--retries must be between 2 and 500")
    if args.retries and args.code:
        raise ArenaError("--retries cannot be combined with --code yet")
    done = {(row["question"], row["shape"], bool(row["code"])) for row in load_results(out_dir)}
    todo = [
        (question, shape)
        for shape in shapes
        for question in questions
        if (question.id, shape[0], bool(args.code)) not in done
    ]
    retry_todo = [
        (question, attempts)
        for attempts in args.retries
        for question in questions
        if (question.id, f"1x{attempts}", False) not in done
    ]
    calls = sum(count_calls(shape[2], rounds) for _, shape in todo)
    calls += sum(attempts for _, attempts in retry_todo)
    plan = (
        f"{len(todo) + len(retry_todo)} runs ({len(questions)} questions x "
        f"{len(shapes) + len(args.retries)} {'setups' if args.retries else 'shapes'}, "
        f"{len(questions) * (len(shapes) + len(args.retries)) - len(todo) - len(retry_todo)}"
        " already done), "
        f"{'up to ' if rounds else ''}{calls} model calls, code {'on' if args.code else 'off'}"
    )
    if args.dry_run:
        print(plan, file=stream)
        return 0
    if calls > args.max_calls:
        raise ArenaError(
            f"this benchmark can make {calls} model calls, over the limit of {args.max_calls}. "
            f"Use --limit to run fewer questions, or raise it on purpose with --max-calls {calls}."
        )
    print(plan, file=stream)
    print(f"Watch it: team watch --root {out_dir / 'runs'}", file=stream)
    settings = Settings(
        parallel=args.parallel,
        effort=args.effort,
        timeout_seconds=args.timeout,
        max_output_tokens=args.max_output_tokens,
        prices=load_prices(args.pricing),
        code=code_runner_from(args),
        code_rounds=args.code_rounds,
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    listener = None if args.quiet else LivePrinter(stream)
    errors = 0
    for number, (question, (shape, layers, root)) in enumerate(todo, start=1):
        print(f"\n[{number}/{len(todo)}] {question.id} · shape {shape}", file=stream)
        started = time.monotonic()
        result, run_dir = execute(
            question.text + ANSWER_FORMAT,
            root,
            layers,
            out_dir / "runs",
            settings,
            scorer=scorer_for(question),
            listener=listener,
            label=f"{question.id}-{shape.replace(',', '-')}",
        )
        scored = next((c for c in result.checks if c.name == "exact"), None)
        status = "STOPPED" if result.stopped else scored.status if scored else "ERROR"
        row = {
            "question": question.id,
            "kind": question.kind,
            "sites": question.sites,
            "shape": shape,
            "code": bool(args.code),
            "status": status,
            "detail": scored.detail if scored else "the lead produced no answer",
            "final": result.final,
            "expected": question.answer,
            "calls": len(result.results),
            "failed_agents": sum(not item.ok for item in result.results),
            "cost_usd": result.cost_usd,
            "cost_estimated": result.cost_estimated,
            "seconds": round(time.monotonic() - started, 1),
            "run": run_dir.name,
        }
        print(f"  -> {status} · {row['detail']}", file=stream)
        if result.stopped:  # a stopped run is not a result; leave it to be rerun
            print("Stopped. Rerun the same command to carry on from here.", file=stream)
            return 3
        if not result.ok:
            # The lead itself failed (a usage limit, a missing CLI, a timeout). That says nothing
            # about the question, so it is not recorded and will be tried again on a rerun.
            errors += 1
            print("  not recorded: the run failed, so this is not an answer", file=stream)
            if errors >= 2:
                print(
                    "Two runs in a row failed. Stopping: check the agent's usage limit, then "
                    "rerun the same command to carry on.",
                    file=stream,
                )
                return 3
            continue
        errors = 0
        with (out_dir / RESULTS_FILE).open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row) + "\n")
    single = build_tree([1], parse_models(args.models[:1], 1))
    for number, (question, attempts) in enumerate(retry_todo, start=1):
        print(
            f"\n[retries {number}/{len(retry_todo)}] {question.id} · {attempts} single agents",
            file=stream,
        )
        row = retried(question, attempts, single, out_dir, settings, args.parallel)
        print(f"  -> {row['status']} · {row['detail']}", file=stream)
        if row["status"] == "STOPPED":
            print("Stopped. Rerun the same command to carry on from here.", file=stream)
            return 3
        if row["attempts_answered"] < max(1, attempts // 2):
            print(
                "  not recorded: most attempts failed to run. Check the agent's usage limit, "
                "then rerun the same command to carry on.",
                file=stream,
            )
            return 3
        with (out_dir / RESULTS_FILE).open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row) + "\n")
    report = render_report(load_results(out_dir))
    (out_dir / REPORT_FILE).write_text(report, encoding="utf-8")
    print("\n" + report, file=stream)
    return 0
