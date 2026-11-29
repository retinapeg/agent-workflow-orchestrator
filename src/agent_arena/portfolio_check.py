"""A check for the "make this repository presentable" job.

Usage: ``python3 -m agent_arena.portfolio_check``

Run in a repository root. Exits 0 only when the README and the post draft have the agreed shape.
It checks shape, not truth: whether the result quoted is real is a reviewer's job.
"""

from __future__ import annotations

import re
from pathlib import Path

MAX_README_LINES = 160
POST_WORDS = (60, 260)


def problems(root: Path) -> list[str]:
    found: list[str] = []
    readme = root / "README.md"
    if not readme.is_file():
        return ["README.md is missing"]
    text = readme.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    if len(lines) > MAX_README_LINES:
        found.append(f"README.md is {len(lines)} lines; keep it to {MAX_README_LINES} or fewer")
    headings = [line.strip().lower() for line in lines if line.startswith("## ")]
    for wanted, shown in (("## result", "## Result"), ("## run it", "## Run it")):
        if wanted not in headings:
            found.append(f"README.md needs a '{shown}' section")
    if "## result" in headings and "## run it" in headings:
        if headings.index("## result") > 1:
            found.append("'## Result' must be the first or second section of README.md")
        section = text.lower().split("## result", 1)[1].split("\n## ", 1)[0]
        if not re.search(r"reproduce:\s*`[^`]+`", section):
            found.append("the Result section needs a line 'Reproduce: `command`'")
    if re.search(r"\b(TODO|TBD|lorem ipsum)\b", text, re.IGNORECASE):
        found.append("README.md still contains TODO, TBD or placeholder text")
    post = root / "LINKEDIN.md"
    if not post.is_file():
        found.append("LINKEDIN.md (the draft post) is missing")
    else:
        words = len(post.read_text(encoding="utf-8", errors="replace").split())
        if not POST_WORDS[0] <= words <= POST_WORDS[1]:
            found.append(f"LINKEDIN.md is {words} words; aim for {POST_WORDS[0]}-{POST_WORDS[1]}")
    return found


def main() -> int:
    found = problems(Path.cwd())
    for problem in found:
        print(problem)
    print("portfolio check: " + ("ok" if not found else f"{len(found)} problem(s)"))
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
