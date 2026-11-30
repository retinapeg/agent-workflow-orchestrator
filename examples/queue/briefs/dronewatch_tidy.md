Tidy this repository's layout so a visitor can find things, without changing what it does.

The root currently holds five HTML pages, loose Markdown notes, scripts and config side by
side. Reorganise it. This is a move-and-fix-paths job: no feature changes, no restyling, no
rewritten content.

## Target layout

- Root: only `README.md`, `LICENSE`, `ROADMAP.md`, `main.py`, `requirements.txt`,
  `Dockerfile`, `render.yaml`, dot-files, and the directories below.
- `web/`: every page (`index.html`, `preview.html`, `camera.html`, `diagnostics.html`,
  `replay.html`) and any asset only pages use.
- `docs/`: every other Markdown note now in the root (`DATA_SOURCES.md`, `DEMO_FEED.md`,
  `TACTICAL_UI.md`), beside what is already there.
- `scripts/`: runnable helpers now in the root (`demo_feed.py`, `start-drive-copy.command`).
- `dronewatch/`, `tests/`, `experiments/`, `data/`, `site/`, `static/`: leave where they are
  unless a file inside is plainly misplaced.

## Rules

- Use `git mv` so history follows the files.
- Nothing a user or a deployment relies on may change: every URL the FastAPI app serves, the
  GitHub Pages site built by `scripts/build_site.py` and `.github/workflows/pages.yml`, the
  Docker image, `render.yaml`, and every command in the README must work exactly as before.
  Find every reference to a moved path (Python, JavaScript, HTML links, tests, workflows,
  Dockerfile, `.dockerignore`, docs) and update it.
- Update tests only where a path changed. Do not weaken, skip or delete any test.
- Do not delete files. If something looks unused, generated or personal, leave it in place
  and list it in a new `docs/CLEANUP.md` with one line on why, for the owner to decide.
- Do not edit file contents beyond paths and links.
- Add a short "Repository map" section to `README.md`: one line per top-level directory.

## Before you finish

Run every test the CI workflow runs (`.github/workflows/ci.yml`), including the Python tests
if the dependencies are installed, and say in your final message which you ran and which you
could not. Run `python scripts/build_site.py` if it can run offline and confirm the built
site still contains every page.
