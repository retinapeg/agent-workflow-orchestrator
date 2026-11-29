Make this repository presentable to an employer who has two minutes. Change documentation only.

1. Read the code and any existing results before writing anything.
2. Rewrite `README.md` so that it has, in this order:
   - a one-sentence statement of what the project is;
   - a `## Result` section with the single most convincing result this repository already
     contains, and a line `Reproduce: \`command\`` naming the command that produces it;
   - a `## Run it` section with the exact commands to install and run, from a fresh clone;
   - short sections after that for how it works and its limits.
3. Write `LINKEDIN.md`: a draft post of 80 to 200 words about the project, in plain first-person
   language, with no hashtags and no exclamation marks. It must say what was measured and how
   it was checked.

Hard rules:
- Never invent a number, a result or a claim. Every figure in the README must already exist in
  this repository (in code output you ran, a results file or the existing README), and you must
  be able to point to where. If you cannot run something or cannot find a real result, say so
  plainly in the README instead of filling the gap.
- Do not change any code, tests or data. If you find a bug, list it under `## Known issues`.
- State limits honestly: what was not tested, what only ran once, what needs a key or a
  machine you did not have.
