"""Turn "what I want done" into a workflow the existing commands can run.

The page asks one question: what do you want to accomplish? This module answers with a
proposal: which of the tool's ways of working fits, which model does what, the most model calls
it can make, and the exact request ``launch.start`` is given if the user presses Start.

Nothing here calls a model and nothing is guessed about what the words mean. The proposal
follows from three plain facts: whether a repository was chosen (then agents change code and
tests judge it; otherwise they answer), which models are ready on this machine, and how the
user wants them to work together:

``solo``  one model does the work
``pair``  one builds, another reviews
``team``  one plans, several build at the same time on separate branches, each is reviewed by
          a model from another provider, and whatever fails goes back to its builder

Every one of those is a single ``team build`` (or, with no repository, ``team ask`` or
``team swarm``), so the steps combine in one run rather than being separate modes.
"""

from __future__ import annotations

import ast
import configparser
import json
import re
import shlex
import shutil
import tomllib
from collections.abc import Iterator
from itertools import chain
from pathlib import Path
from typing import Any

from . import catalog, controls, launch, owner, project_intent, projects, registry, workflows
from .ask import earlier_sessions
from .build import PYTEST_FILES, WRITERS, BuildJob, parse_agent, preflight
from .errors import ArenaError
from .swarm import parse_check

STYLES = ("solo", "pair", "team")
BUILD_FIRST = ("codex", "claude")  # who builds when both are ready: the cheaper builder first
ROUNDS = 4
UNTESTED = "untested=true"  # the check used when the user accepts review alone
PREFLIGHT_SECONDS = 300


def _provider(model: str) -> str:
    return model.partition(":")[0]


def ready_models() -> list[str]:
    """One usual model for each provider a run started here could reach, builders first."""
    ready = {item["id"] for item in catalog.providers() if item["ready"]}
    return [usual_model(name) for name in BUILD_FIRST if name in ready]


def usual_model(provider: str) -> str:
    """The model a provider is used with unless another is named.

    For Codex that is the one its own configuration starts with, so the app agrees with the
    tool; for Claude Code, Sonnet.
    """
    if provider == "codex":
        listed, default = registry.codex_models()
        if default:
            return f"codex:{default}"
        return listed[0]["id"] if listed else "codex:default"
    return "claude:sonnet"


def can_import(python: str, module: str) -> bool:
    """Look for an installed package without executing a project's interpreter on preview."""
    binary = shutil.which(python)
    if not binary:
        return False
    prefix = Path(binary).parent.parent
    return any(
        package.is_file()
        for layout in (
            "lib/python*/site-packages",
            "lib/python*/dist-packages",
            "Lib/site-packages",
        )
        for package in prefix.glob(f"{layout}/{module}/__init__.py")
    )


def _unittest_suite(path: Path, root: Path) -> bool:
    """Decline ambiguous fallback discovery without importing any project code."""
    if path.is_symlink() or not path.stem.isidentifier():
        return False
    for folder in path.parent.relative_to(root).parts:
        root /= folder
        if not (root / "__init__.py").is_file():
            return False
    try:
        nodes = ast.parse(path.read_bytes()).body
    except (OSError, SyntaxError, ValueError):
        return False
    cases = False
    for node in nodes:
        if isinstance(node, ast.ClassDef):
            if any(ast.unparse(base).split(".")[-1].endswith("TestCase") for base in node.bases):
                cases = True
            elif node.name.startswith("Test"):
                return False
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith(
            "test"
        ):
            return False
    return cases


def _test_folders(repo: Path) -> list[Path]:
    """Keep test_* directories as well as the conventional test and tests roots."""
    return [
        folder
        for folder in repo.glob("test*")
        if folder.is_dir()
        and not folder.is_symlink()
        and (
            folder.name in ("test", "tests")
            or any(folder.glob("test_*.py"))
            or any(folder.glob("*_test.py"))
        )
    ]


def _pytest_settings(repo: Path) -> tuple[bool, bool, tuple[Path, ...]]:
    """Read pytest presence, quiet mode and test roots without executing project code."""
    detected = False
    for name in PYTEST_FILES:
        dedicated = name.endswith(("pytest.toml", "pytest.ini"))
        file = repo / name
        if file.is_symlink() or not file.is_file():
            continue
        try:
            text = file.read_text(encoding="utf-8", errors="replace")
            detected |= dedicated or "pytest" in text
            if name.endswith(".toml"):
                data = tomllib.loads(text)
                if name == "pyproject.toml":
                    data = data.get("tool", {})
                section = data.get("pytest")
                if section is not None:
                    section = section.get("ini_options", section)
            else:
                ini = configparser.ConfigParser(interpolation=None)
                ini.read_string(text)
                key = "tool:pytest" if name == "setup.cfg" else "pytest"
                section = ini[key] if ini.has_section(key) else None
            if section is None and not dedicated:
                continue
            options = (section or {}).get("addopts", "")
            args = shlex.split(options) if isinstance(options, str) else options
            # pytest uses only the highest-priority configuration file.
            paths = (section or {}).get("testpaths", ())
            if isinstance(paths, str):
                paths = shlex.split(paths)
            quiet = any(arg == "--quiet" or arg.startswith("-q") for arg in args)
            return True, quiet, tuple(repo / path for path in paths)
        except (OSError, ValueError, AttributeError, TypeError, configparser.Error):
            continue
    return detected, False, ()


def _python_tests(repo: Path, quiet: bool, *, nested: bool) -> list[str]:
    """How to run a Python project's tests with an interpreter that can actually do it.

    A build's checks run in a fresh checkout of the branch, where an untracked virtualenv does
    not exist, so a project's own interpreter is named by its full path. `python3` is whatever
    the runs started here will find first on their PATH.
    """
    own = repo / ".venv" / "bin" / "python"
    interpreters = ([str(own)] if own.is_file() else []) + ["python3"]
    for python in interpreters:
        if can_import(python, "pytest"):
            # A second -q suppresses the summary required as evidence of passing tests.
            flags = "" if quiet else " -q"
            return [f"tests={shlex.quote(python)} -m pytest{flags}"]
    if nested:
        return []  # unittest discover -s tests cannot include sibling services.
    # No pytest anywhere: the standard library's runner will do if the tests are written for it.
    roots = _test_folders(repo)
    if len(roots) == 1 and not any(repo.glob("test_*.py")) and not any(repo.glob("*_test.py")):
        root = roots[0]
        if root.name not in ("test", "tests") or any(
            not f.name.startswith("test") for f in root.rglob("*_test.py")
        ):
            return []  # unittest's default discovery would silently omit these tests
        files = list(root.rglob("test*.py"))
        if files and all(_unittest_suite(file, root) for file in files):
            for python in interpreters:
                if shutil.which(python):
                    return [f"tests={shlex.quote(python)} -m unittest discover -s {root.name} -q"]
    return []


def _python_test_files(repo: Path) -> Iterator[Path]:
    patterns = ("test_*.py", "*_test.py")
    for pattern in patterns:
        yield from repo.glob(pattern)
    for folder in _test_folders(repo):
        for pattern in patterns:
            yield from folder.rglob(pattern)


def has_python_tests(repo: Path) -> bool:
    return any(_python_test_files(repo))


_NODE_TEST_IMPORT = re.compile(
    r"""^[ \t]*(?:import\b[^;'"]*\bfrom\s*|(?:const|let|var)\b[^;'"]*=\s*require\(\s*)"""
    r"""["']node:test["']""",
    re.MULTILINE,
)


def _package_commands(app: str) -> dict[str, str]:
    """Never interpolate arbitrary manifest text into a suggested command."""
    if not app:
        return {"npm": "npm test --silent", "pnpm": "pnpm test", "yarn": "yarn test"}
    return {
        "npm": f"npm --prefix {app} test --silent",
        "pnpm": f"pnpm --dir {app} test",
        "yarn": f"yarn --cwd {app} test",
    }


def _javascript_test_command(repo: Path, app: str = "") -> str | None:
    """None means no evidence of a suite. An empty string means a command is needed."""
    if app:
        repo = repo / app
        if repo.is_symlink() or not (repo / "package.json").is_file():
            return None
    manifest = repo / "package.json"
    if manifest.is_symlink() or (manifest.exists() and not manifest.is_file()):
        return ""
    try:
        package = json.loads(manifest.read_text(encoding="utf-8"))
        scripts = package.get("scripts")
    except FileNotFoundError:
        scripts = None
    except (OSError, ValueError, AttributeError):
        return ""
    script = scripts.get("test") if isinstance(scripts, dict) else None
    if (scripts is not None and not isinstance(scripts, dict)) or (
        script is not None and not isinstance(script, str)
    ):
        return ""
    if isinstance(script, str) and script.strip() and "no test specified" not in script.lower():
        manager = str(package.get("packageManager") or "").partition("@")[0]
        if not manager:
            locks = {"npm": "package-lock.json", "pnpm": "pnpm-lock.yaml", "yarn": "yarn.lock"}
            present = [name for name, lock in locks.items() if (repo / lock).is_file()]
            if len(present) > 1:
                return ""
            manager = present[0] if present else "npm"
        return _package_commands(app).get(manager, "")

    # Without a script, a test filename alone cannot distinguish node:test from Jest or Vitest.
    roots = _test_folders(repo)
    files = chain(repo.glob("*.*"), *(folder.rglob("*.*") for folder in roots))
    found = False
    for file in files:
        if not re.search(r"\.(?:test|spec)\.[cm]?[jt]sx?$", file.name):
            continue
        if (
            file.is_symlink()
            or not file.is_file()
            or not file.name.endswith((".test.js", ".test.mjs", ".test.cjs"))
        ):
            return ""
        try:
            with file.open(encoding="utf-8", errors="replace") as handle:
                if not _NODE_TEST_IMPORT.search(handle.read(8192)):
                    return ""
        except OSError:
            return ""
        found = True
    if not found:
        return None
    return "node --test" if not app and shutil.which("node") else ""


_FRONTENDS = ("web", "frontend", "client", "ui")
_SERVICES = ("backend", "server")
_TEST_INPUTS = (
    "test*",
    "*_test.py",
    "*.test.*",
    "*.spec.*",
    "conftest.py",
    *PYTEST_FILES,
    "go.mod",
    "Cargo.toml",
    "Makefile",
    "package.json",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
)


def _discovery_head(repo: Path) -> str | None:
    """Only trust discovery when tracked test inputs match the run's base."""
    if not (repo / ".git").exists():
        return ""  # Local suggestions outside a repository have no commit to compare.
    head = (projects.git_read(repo, "rev-parse", "--verify", "HEAD") or "").strip()
    paths = [
        *_TEST_INPUTS,
        *(f"{app}/{name}" for app in (*_SERVICES, *_FRONTENDS) for name in _TEST_INPUTS),
    ]
    diff = ("diff", "--quiet", "--no-ext-diff", "--no-textconv", "--no-renames")
    if not head or projects.git_read(repo, *diff, head, "--", *paths) is None:
        return None

    # Loose settings (including ignored files) can override committed pytest roots
    # or make unittest recurse into a package absent in the fresh checkout.
    overrides = [*PYTEST_FILES, ":(glob)test*/**/__init__.py"]
    if any((repo / app / "package.json").is_file() for app in _FRONTENDS):
        # A root JS command takes precedence over separate frontend suites.
        overrides.extend(["package.json", ":(glob)*.test.*", ":(glob)test*/**/*.test.*"])
    if projects.git_read(repo, "ls-files", "--others", "--", *overrides) != "":
        return None
    return head


def _python_services(repo: Path) -> list[Path]:
    apps = (repo / name for name in _SERVICES)
    return [app for app in apps if not app.is_symlink() and app.is_dir() and has_python_tests(app)]


def detect_checks(repo: Path) -> list[str]:
    """Suggest commands from the project's files. Approval and actual checks come later."""
    return _discover_checks(repo) or []


def _discover_checks(repo: Path) -> list[str] | None:
    """None means a detected suite is unresolved. An empty list means none were seen."""
    configured, quiet, paths = _pytest_settings(repo)
    services = _python_services(repo)
    # Run recursive pytest once when it covers the services. Don't guess a separate
    # project's working directory, interpreter or configuration.
    if services and paths:
        if any(
            not any(file.is_relative_to(path) for path in paths)
            for root in (repo, *services)
            for file in _python_test_files(root)
        ):
            return None
    elif any(
        (app / "pyproject.toml").is_file() or (app / ".venv").is_dir() or _pytest_settings(app)[0]
        for app in services
    ):
        return None
    python_tests = (
        services or configured or (repo / "conftest.py").is_file() or has_python_tests(repo)
    )
    checks = _python_tests(repo, quiet, nested=bool(services)) if python_tests else []
    if python_tests and not checks:
        return None
    javascript = _javascript_test_command(repo)
    scripts = [("javascript", javascript)]
    if javascript is None:
        # A root test script can already run all workspaces. Never run it twice.
        scripts = [(f"javascript-{app}", _javascript_test_command(repo, app)) for app in _FRONTENDS]
    for name, command in (
        *scripts,
        ("go", "go test ./..." if (repo / "go.mod").is_file() else None),
        ("rust", "cargo test" if (repo / "Cargo.toml").is_file() else None),
    ):
        if command == "":
            return None  # Never propose only the runnable subset of a detected mixed suite.
        if command:
            checks.append(f"{name if checks else 'tests'}={command}")
    if checks:
        return checks
    try:
        makefile = (repo / "Makefile").read_text(encoding="utf-8", errors="replace")
    except OSError:
        makefile = ""
    if any(line.startswith("test:") for line in makefile.splitlines()):
        return ["tests=make test"]
    return []


def _lines(value: object) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return [line.strip() for line in str(value or "").splitlines() if line.strip()]


def _split(value: object) -> list[str]:
    """Model names given as a list, or as text separated by commas or spaces."""
    if isinstance(value, str):
        value = value.replace(",", " ").split()
    items = value if isinstance(value, list) else []
    return [str(item).strip() for item in items if str(item).strip()]


def _models(body: dict[str, Any]) -> list[str]:
    """The models the user picked, or the usual ones. Each is ``provider:model``.

    The order they come back in does not depend on the order they were picked in: builders
    first (Codex before Claude, as the cheaper builder), then anything that can only advise.
    """
    chosen = _split(body.get("models"))
    for model in chosen:
        parse_agent(model, "model", ("claude", "codex", "anthropic", "openai", "scripted"))
    unique = list(dict.fromkeys(chosen))
    if body.get("answer") is True and ("models" in body or body.get("continue")):
        return unique
    unique = unique or ready_models()
    rank = {name: place for place, name in enumerate(BUILD_FIRST)}
    return sorted(unique, key=lambda model: rank.get(_provider(model), len(rank)))


def _style(body: dict[str, Any], models: list[str]) -> str:
    style = str(body.get("team") or "auto")
    if style not in (*STYLES, "auto"):
        raise ArenaError(f"team must be one of auto, {', '.join(STYLES)}")
    if style == "auto":  # work together when there is someone to work with
        return "pair" if len(models) > 1 else "solo"
    return style


def _stage(key: str, title: str, who: str, what: str) -> dict[str, str]:
    return {"key": key, "title": title, "who": who, "what": what}


def _names(models: list[str]) -> str:
    if len(models) < 3:
        return " and ".join(models)
    return ", ".join(models[:-1]) + " and " + models[-1]


# --------------------------------------------------------------------------- with a repository


def _test_lines(value: object) -> list[str]:
    """A previous review-only run did not supply a test for the next build."""
    return [line for line in _lines(value) if line != UNTESTED]


def _default_commands(repo: Path) -> set[str]:
    """Recognise prior suggestions even if a runner or package manager has changed."""
    defaults = {"node --test", "go test ./...", "cargo test"}
    if (repo / "Makefile").is_file():
        defaults.add("make test")
    for app in ("", *_FRONTENDS):
        defaults.update(_package_commands(app).values())
    for python in ("python3", shlex.quote(str(repo / ".venv/bin/python"))):
        defaults.update(
            f"{python} -m {args}"
            for args in (
                "pytest",
                "pytest -q",
                "unittest discover -s tests -q",
                "unittest discover -s test -q",
            )
        )
    return defaults


def _checks_for(
    root: Path, repo: Path, body: dict[str, Any], saved: dict[str, Any] | None = None
) -> tuple[list[str], str]:
    """Prefer explicit commands, then the last build in this checkout, then its files."""
    given = _test_lines(body.get("checks"))
    if given:
        return given, "your command"
    if saved is None:
        saved = projects.settings_for(root, repo)
    previous = _test_lines(saved.get("checks"))
    commands = {line.partition("=")[2] for line in previous}
    if commands - (_default_commands(repo) | {"make test"}):
        return previous, "as in the last build here"
    head = _discovery_head(repo)
    found = _discover_checks(repo) if head is not None else None
    if head is None or _discovery_head(repo) != head:
        return [], "Could not match the test files to the commit. Enter all required commands."
    if previous:
        # Settings have no origin flag. Only extend an exact subset of the current
        # defaults: custom wrappers may already run several suites.
        current = {line.partition("=")[2] for line in found or []}
        if found and commands < current:
            # A JS-only project called its sole suite "tests". Adding Python
            # renames that default to "javascript" without changing its command.
            selected = list(previous)
            names = {line.partition("=")[0] for line in previous}
            for line in found:
                name, _, command = line.partition("=")
                if command in commands:
                    continue
                while name in names:
                    name += "-new"
                selected.append(f"{name}={command}")
                names.add(name)
            return selected, "from the last build and newly discovered suites"
        # Do not silently retain just one side of a conflict (for example a
        # package manager change alongside a newly added suite).
        if (found is None or current - commands) and commands <= _default_commands(repo):
            if _python_services(repo):
                return [], "Include the Python service and all other required tests"
            return [], "Confirm all required checks. Saved commands may omit a test suite."
        return previous, "as in the last build here"
    return found or [], "found in the project" if found else "none"


def _project_settings(
    root: Path, repo: Path, body: dict[str, Any]
) -> tuple[list[str], str, list[str]]:
    """Select commands and protection from the same checkout snapshot."""
    saved = projects.settings_for(root, repo)
    value = body.get("protect", saved.get("protect", []))
    protect = _lines(value) if isinstance(value, list) else str(value or "").split()
    checks, source = _checks_for(root, repo, body, saved)
    return checks, source, protect


def prepare_workflow(root: Path, body: dict[str, Any]) -> dict[str, Any]:
    """Resolve a built-in recipe without removing its gates or rewriting saved roles."""
    name = str(body.get("name") or "")
    entry = next((item for item in reversed(workflows.listing(root)) if item["name"] == name), None)
    if entry is None:
        raise ArenaError(f"unknown workflow {name!r}")
    repo = str(body.get("repo") or "").strip()
    spec = entry["spec"]
    if entry["builtin"]:
        checks = []
        if any(n.get("command") == "$checks" for n in spec["nodes"]):
            checks = _test_lines(body.get("checks"))
            if repo:
                chosen = Path(repo).expanduser().resolve()
                top = projects.repository_root(chosen)
                if top is None:
                    raise ArenaError("Choose a Git project with a commit for this workflow.")
                checks, _, protect = _project_settings(root, top, body)
                if protect:
                    spec["protect"] = protect
            if not checks:
                raise ArenaError("give this project a check written as name=command")
            for line in checks:
                parse_check(line)
        models = _models(body)
        text = str(body.get("text") or "")
        choices = controls.Controls()
        if workflows.needs_repo(spec) or name == "swarm":
            # The catalogue validates explicit selections. Only the selected team
            # supplies defaults and the number of parallel builders.
            available = (
                models if body.get("models") else [*models, *_split(body.get("available_models"))]
            )
            choices = controls.parse(text, available)
            choices.include_settings(body, choices.restricted or available)
            if choices.restricted:
                models = [m for m in models if m in choices.restricted] or choices.restricted[:1]
        parts = workflows.roles(models)
        parts["builder"] = choices.builder(models, parts["builder"])
        if "build" in choices.roles:
            parts["reviewer"] = next(
                (m for m in models if _provider(m) != _provider(parts["builder"])),
                parts["reviewer"],
            )
        if name == "swarm":
            choices.swarm_team(text, models, parts, default_count=len(parts["workers"]))
        spec = workflows.fill(spec, parts, checks)
        if name == "swarm":
            # Keep the built-in gate. The engine reserves the whole team (including
            # Python follow-ups) before dispatch, and verification needs one more call.
            spec["limits"].update(choices.limits)
            team = next(node for node in spec["nodes"] if node["kind"] == "swarm")
            if controls.independent_research(text):
                verifier = next(node for node in spec["nodes"] if node["kind"] == "verify")
                controls.independent_roles(team, verifier)
            if (code := controls.swarm_code(text)) is not None:
                team["code"] = code
            spec["about"] = (
                "Researchers work independently, challenge frozen reports and reconcile findings."
                if team.get("protocol") == "independent"
                else "A lead divides the question and combines the workers’ reports."
            ) + " A verifier checks the answer."
            if choices.repairs == 0:
                spec["edges"] = [e for e in spec["edges"] if e.get("when") != "refused"]
            elif choices.repairs is not None:
                for edge in spec["edges"]:
                    if edge.get("when") == "refused":
                        edge["max"] = choices.repairs
            needed = workflows.swarm_calls(team) + 1
            if spec["limits"]["calls"] < needed:
                raise controls.Clarify(
                    f"Allow at least {needed} calls for one Swarm pass including verification, "
                    "or choose a smaller workflow."
                )
        elif choices.explicit:
            from . import intent

            spec = intent._modify_workflow(
                {**spec, "task": text, "repo": repo}, text, models, choices
            )["spec"]
    return workflows.check(
        spec,
        str(body.get("text") or ""),
        repo,
        source_name=name,
        builtin=bool(entry["builtin"]),
    )


def _build(root: Path, body: dict[str, Any], text: str, models: list[str]) -> dict[str, Any]:
    chosen = Path(str(body["repo"]).strip()).expanduser()
    repo = projects.repository_root(chosen)
    if repo is None:
        raise ArenaError(
            f"{chosen} is not a Git repository. Agents work on a branch of their own, so the "
            "folder needs Git: run `git init` there and commit once."
        )
    writers = [model for model in models if _provider(model) in WRITERS]
    if not writers:
        raise ArenaError("to change code, pick at least one Claude Code or Codex model")
    style = _style(body, models)
    if style == "pair" and len(models) < 2:
        style = "solo"
    rounds = int(body.get("rounds") or ROUNDS)
    builders = writers if style == "team" else writers[:1]
    reviewers: list[str] = []
    if style == "pair":
        reviewers = [next(m for m in models if m != builders[0])]
    elif style == "team":
        reviewers = models
    # The planner is the first model that is not the first builder: a second pair of eyes.
    planner = ""
    if style == "team":
        planner = next((m for m in models if m != builders[0]), models[0])
    # Customize: any of the three may be named outright ("" for the last two means nobody).
    if _split(body.get("agent")):
        builders = _split(body.get("agent"))
        for model in builders:
            parse_agent(model, "builder")
    if "plan" in body:
        planner = str(body["plan"] or "").strip()
    if "review" in body:
        reviewers = _split(body["review"])

    checks, source, protect = _project_settings(root, repo, body)
    untested = bool(body.get("untested")) and not checks
    problems: list[str] = []
    if not text:
        problems.append("Say what you want done.")
    if untested and not reviewers:
        problems.append(
            "With no tests and no reviewer nothing would judge the work. Pick a second model or "
            "give a test command."
        )
    elif not checks and not untested:
        problems.append(
            "Could not identify commands for all suites. The tests cannot be run from here yet. "
            "Give each required command under Customize (written name=command)."
        )
    for check in checks:
        parse_check(check)

    stages = []
    if planner:
        stages.append(
            _stage("plan", "Plan", planner, "reads the project and writes one plan for everyone")
        )
    if len(builders) > 1:
        what = "each try it at the same time, on separate branches"
    else:
        what = "works on a branch of its own; your files are not touched"
    stages.append(_stage("build", "Build", _names(builders), what))
    if checks:
        shown = "; ".join(check.partition("=")[2] for check in checks)
        stages.append(_stage("test", "Test", source, f"must pass: {shown}"))
    else:
        stages.append(_stage("test", "Test", "none", "nothing is tested: the review decides"))
    if reviewers:
        who = "a model from the other provider" if len(reviewers) > 1 else reviewers[0]
        stages.append(_stage("review", "Review", who, "must approve what passed the tests"))
    stages.append(
        _stage("improve", "Improve", f"up to {rounds} rounds", "failures go back to the builder")
    )
    stages.append(
        _stage("result", "Result", "you", "the first attempt to pass waits on a branch for you")
    )
    per_round = 1 + (1 if reviewers else 0)
    request = {
        "mode": "build",
        "text": text,
        "repo": str(repo),
        "agent": ",".join(builders),
        "plan": planner,
        "review": ",".join(reviewers),
        "builders": len(builders),
        "rounds": rounds,
        "checks": "\n".join(checks or [UNTESTED]),
        "protect": protect,
    }
    if isinstance(body.get("efforts"), dict) and body["efforts"]:
        # Effort for a seat where it differs from the rest: plan, review, b1, b2, ...
        request["efforts"] = {str(seat): str(level) for seat, level in body["efforts"].items()}
    return {
        "kind": "build",
        "style": style,
        "stages": stages,
        "calls": (1 if planner else 0) + len(builders) * rounds * per_round,
        "checks": {"lines": checks, "source": source, "untested": untested},
        "problems": problems,
        "request": request,
        "repo": str(repo),
    }


# --------------------------------------------------------------------------- without one


def _answer(body: dict[str, Any], text: str, models: list[str]) -> dict[str, Any]:
    style = _style(body, models)
    problems = [] if text else ["Say what you want done."]
    if body.get("answer") is not True:
        models = sorted(models, key=lambda model: _provider(model) != "claude")  # Claude leads
    if style == "team":  # a lead, and workers that take the models in turn
        options = controls.answer_controls(text, models)
        models = options.restricted or models
        if body.get("limits") or "usd" in body:
            raise ArenaError("Use an Advanced workflow to enforce spending or time limits.")
        lead, workers = models[0], ",".join(models)
        # Customize: either may be named outright.
        if str(body.get("lead") or "").strip():
            lead = str(body["lead"]).strip()
            parse_agent(lead, "lead", ("claude", "codex", "anthropic", "openai", "scripted"))
        if _split(body.get("workers")):
            for model in _split(body["workers"]):
                parse_agent(model, "worker", ("claude", "codex", "anthropic", "openai", "scripted"))
            workers = ",".join(_split(body["workers"]))
        if options.restricted and any(m not in models for m in [lead, *workers.split(",")]):
            raise controls.Clarify("The chosen team conflicts with the requested providers.")
        layers = str(body.get("layers") or "1,3").replace(" ", "")
        if size := controls.SWARM_SIZE.search(text):
            raw = size[1].lower()
            count = int(raw) if raw.isdigit() and len(raw) <= 3 else controls.NUMBERS.get(raw, 0)
            if count < 2 or (body.get("layers") and layers != f"1,{count}"):
                raise controls.Clarify("Which worker count should the swarm use?")
            layers = f"1,{count}"
        independent = controls.independent_research(text)
        protocol = body.get("protocol") or ("independent" if independent else "divide")
        if independent and protocol != "independent":
            raise controls.Clarify("Should the workers research independently or divide the work?")
        cap = launch._int(body, "max_calls", 200, 1, 5000)
        code = controls.swarm_code(text)
        request: dict[str, Any] = {
            "mode": "swarm",
            "text": text,
            "layers": layers,
            "models": [lead, workers],
            "protocol": protocol,
            "code": body.get("code", True) is not False and code is not False,
            "parallel": 3,
            "max_calls": min(cap, options.limits.get("calls", cap)),
        }
        shape = launch.plan(request)
        if shape["calls"] > request["max_calls"]:
            raise controls.Clarify("This swarm exceeds the call limit. Use fewer workers?")
        team = shape["agents"] - 1
        tools = ", and may run Python" if request["code"] else ""
        stages = [
            _stage("plan", "Plan", lead, "splits the question into parts"),
            _stage("work", "Work", _names(models), f"{team} agents take a part each{tools}"),
            _stage("result", "Answer", lead, "reads their reports and writes one answer"),
        ]
        if protocol == "independent":
            stages = [
                _stage("work", "Research", _names(models), f"{team} independent reports{tools}"),
                _stage("challenge", "Challenge", _names(models), "challenge frozen reports"),
                _stage("result", "Answer", lead, "reconciles the evidence and dissent"),
            ]
        return {
            "kind": "swarm",
            "style": style,
            "stages": stages,
            "calls": shape["calls"],
            "problems": problems,
            "request": request,
            "tree": shape["tree"],  # who would be in it, for a picture of the team
        }
    asked = models if style == "pair" else models[:1]
    what = "each answer on their own, side by side" if len(asked) > 1 else "answers"
    return {
        "kind": "ask",
        "style": "pair" if len(asked) > 1 else "solo",
        "stages": [_stage("work", "Answer", _names(asked), what)],
        "calls": len(asked),
        "problems": problems,
        "request": {
            "mode": "ask",
            "text": text,
            "agents": " ".join(asked),
            **({"continue": str(body["continue"])} if body.get("continue") else {}),
        },
    }


def _chat(root: Path, body: dict[str, Any], text: str, models: list[str]) -> dict[str, Any]:
    """Ask with read tools. A continuation must use the same project and saved sessions."""
    from . import intent

    if body.get("team") == "team":
        raise ArenaError("A project question can ask individual models. Use Advanced for a swarm.")
    if body.get("limits"):
        raise ArenaError("Choose a workflow in Advanced to set limits on a read-only answer.")
    cwd = str(body.get("cwd") or body.get("repo") or "").strip()
    previous = str(body.get("continue") or "")
    if cwd:
        folder = Path(cwd).expanduser().resolve()
        top = projects.repository_root(folder)
        if not folder.is_dir():
            raise ArenaError("Select an existing folder for this question or choose no project.")
        cwd = str(folder if previous else top or folder)
    earlier = earlier_sessions(root, previous, cwd) if previous else None
    if earlier and "models" not in body:
        models = earlier.models
    options = controls.answer_controls(text, models)
    models = options.restricted or models
    team = body.get("team")
    if not team or team == "auto":
        team = "pair" if previous else "solo"
    plan = _answer({**body, "team": team}, text, models)
    if earlier:
        request = plan["request"]
        request["continuation_digest"] = earlier.digest_for(request["agents"].split())
    if "calls" in options.limits and plan["calls"] > options.limits["calls"]:
        raise ArenaError("The selected models exceed your call limit. Ask fewer models.")
    if cwd:
        plan["request"]["cwd"] = cwd
    if body.get("effort"):
        plan["request"]["effort"] = str(body["effort"])
    return intent.bind_proposal({**plan, "models": models, "ready": not plan["problems"]})


def propose(root: Path, body: dict[str, Any]) -> dict[str, Any]:
    """The workflow that fits this request, ready to start or to adjust."""
    from . import intent

    text = str(body.get("text") or "").strip()
    if body.get("continue"):
        body = {**body, "answer": True}
    models = _models(body)
    if not models and not (body.get("answer") is True and body.get("continue")):
        raise ArenaError(
            "No model is ready on this Mac. Install and sign in to Claude Code or Codex first."
        )
    if body.get("answer") is True:
        return _chat(root, body, text, models)
    with_repo = bool(str(body.get("repo") or "").strip())
    if with_repo and (
        body.get("limits")
        or controls.parse(text, models).explicit
        or project_intent.overnight(text)
    ):
        decision = intent._engineering_proposal(root, text, body["repo"], models, settings=body)
        spec, checked = decision["spec"], decision["checked"]
        problems = decision["prerequisites"][:]
        problems += [checked[key] for key in ("budget_issue", "no_branch") if checked.get(key)]
        return {
            **checked,
            "request": {"mode": "flow", "text": text, "repo": decision["repo"], "spec": spec},
            "kind": "flow",
            "models": models,
            "calls": spec["limits"]["calls"],
            "problems": problems,
            "ready": bool(text) and not problems,
        }
    plan = _build(root, body, text, models) if with_repo else _answer(body, text, models)
    effort = str(body.get("effort") or "")
    if effort:
        plan["request"]["effort"] = effort
    repo_str = str(plan.get("repo") or plan["request"].get("repo") or "")
    head = intent.repo_head_of(repo_str) if repo_str else ""
    stamp = intent.proposal_stamp(plan["request"], head)
    if plan["kind"] == "build" and text and plan["checks"]["lines"]:
        repairs = int(plan["request"].get("rounds") or 1) - 1
        stamp["failing_tests"] = intent.failing_tests_note(text, repairs)
    if plan["kind"] == "build" and not plan["request"].get("plan"):
        stamp["no_planner"] = owner.NO_PLANNER
    if stamp.get("no_branch"):
        plan["problems"].append(stamp["no_branch"])
    return {**plan, "models": models, "ready": not plan["problems"], **stamp}


def try_checks(repo: str, checks: list[str]) -> list[dict[str, str]]:
    """Run the checks on the project as it is now: no agent, no cost, nothing kept."""
    top = projects.repository_root(Path(repo).expanduser())
    if top is None:
        raise ArenaError(f"{repo} is not a Git repository")
    if not checks:
        raise ArenaError("there is no check to try")
    job = BuildJob(
        repo=top,
        task="",
        agent=("codex", "default"),
        checks=tuple(parse_check(line) for line in checks),
        check_timeout=PREFLIGHT_SECONDS,
    )
    return [
        {"name": item.name, "status": item.status, "detail": item.detail} for item in preflight(job)
    ]
