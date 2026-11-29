"""Check a claimed ground-state energy of the N-site spin-1/2 Heisenberg ring (units of J).

Usage: python check_ring_energy.py FINAL_FILE [N]

Exit 0 if the number in FINAL_FILE matches the exact value to 1e-3, 1 if it does not, and 2 if
there is no number or there are several different ones (a formula beside its value, say): the
check does not guess which was meant.

The exact value is computed here by power iteration on the full 2^N-dimensional Hamiltonian, so
the check depends on no model and no library.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

TOLERANCE = 1e-3


def apply(vector: list[float], sites: int) -> list[float]:
    """H|v> for H = sum_i S_i.S_{i+1} on a ring, basis states as bit patterns."""
    out = [0.0] * len(vector)
    for state, amplitude in enumerate(vector):
        if amplitude == 0.0:
            continue
        for i in range(sites):
            j = (i + 1) % sites
            if (state >> i) & 1 == (state >> j) & 1:
                out[state] += 0.25 * amplitude
            else:
                out[state] -= 0.25 * amplitude
                out[state ^ (1 << i) ^ (1 << j)] += 0.5 * amplitude
    return out


def ground_energy(sites: int, iterations: int = 600) -> float:
    shift = 0.25 * sites  # the largest eigenvalue of H, so shift - H is positive semi-definite
    vector = [((7 * k + 3) % 11) - 5.0 for k in range(2**sites)]  # fixed, generic start
    energy = 0.0
    for _ in range(iterations):
        image = apply(vector, sites)
        norm_sq = sum(x * x for x in vector)
        energy = sum(x * y for x, y in zip(vector, image, strict=True)) / norm_sq
        vector = [shift * x - y for x, y in zip(vector, image, strict=True)]
        scale = max(abs(x) for x in vector)
        vector = [x / scale for x in vector]
    return energy


def main() -> int:
    text = Path(sys.argv[1]).read_text(encoding="utf-8")
    sites = int(sys.argv[2]) if len(sys.argv) > 2 else 6
    # Numbers that are not part of a name such as "E0" or "S_1".
    found = re.findall(r"(?<![A-Za-z_\d.])[-+\u2212]?\d+(?:\.\d+)?", text)
    numbers = sorted({float(token.replace("\u2212", "-")) for token in found})
    if not numbers:
        print("no number found in the final answer")
        return 2
    if len(numbers) > 1:
        print(f"several numbers on the final line {numbers}; expected E0 alone")
        return 2
    claimed = numbers[0]
    exact = ground_energy(sites)
    ok = abs(claimed - exact) <= TOLERANCE
    print(f"claimed {claimed:.6f}, exact {exact:.6f}, {'match' if ok else 'MISMATCH'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
