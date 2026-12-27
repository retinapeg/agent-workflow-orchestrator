"""The workflows that can be started by name: the ones that come with the tool, and your own.

One that comes with the tool is a JSON file in this package's ``workflows`` folder. One of your
own is kept beside the runs, in ``_workflows``, and is written there only after it has passed
the same check a run gives it (``workflow.validate``). A saved workflow usually has no task
and no repository: those are given when it is started.

The tool's own workflows do not name models. They name parts to be played (``$planner``,
``$builder``, ``$reviewer``, ``$lead``, ``$verifier``, lists as ``$builders`` and ``$workers``)
and ``fill`` gives each part to a model this machine really has. ``$checks`` stands for the
commands that test the project, which only the project can say.
"""

from __future__ import annotations

import json
import os
import re
from importlib import resources
from pathlib import Path
from typing import Any

from . import swarm
from .ask import load_prices
from .errors import ArenaError
from .swarm import parse_check
from .workflow import budget_issue, shape, validate

WRITERS = ("claude", "codex")  # the providers that can change files (as in build.py)
STORE = "_workflows"
NAME = re.compile(r"[a-z][a-z0-9-]{0,39}")
NEEDS_REPO = ("build", "check", "review", "merge")


def needs_repo(spec: dict[str, Any]) -> bool:
    nodes = spec.get("nodes")
    return any(
        isinstance(node, dict) and node.get("kind") in NEEDS_REPO
        for node in (nodes if isinstance(nodes, list) else [])
    )


def swarm_calls(node: dict[str, Any]) -> int:
    """Use the engine's upper bound, including two optional Python rounds per answer."""
    layers = node.get("layers") or [1, len(node["workers"])]
    models = swarm.parse_models([node["model"], ",".join(node["workers"])], len(layers))
    return swarm.count_calls(
        swarm.build_tree(layers, models),
        2 if node.get("code") else 0,
        protocol=node.get("protocol", "divide"),
    )


def check(
    spec: dict[str, Any],
    task: str = "",
    repo: str = "",
    *,
    source_name: str = "",
    builtin: bool = False,
    checks_pending: bool = False,
) -> dict[str, Any]:
    """The workflow as it would run, checked: its plain form and where each step stands.

    A workflow being put together has no task yet, and one that builds may have no repository
    yet. Those are stood in for here, so that everything else about it can be checked.
    """
    if "research" in spec:
        raise ArenaError("Use Research mode to preview a session without a task or project.")
    filled = {**spec, "task": task or str(spec.get("task") or "") or "(what you ask for)"}
    if repo:
        filled["repo"] = repo
    elif needs_repo(spec) and not spec.get("repo"):
        filled["repo"] = "."
    flow = validate(filled, checks_pending=checks_pending)
    plain = dict(flow.spec)
    plain["task"] = task or str(spec.get("task") or "")
    if not repo and not spec.get("repo"):
        plain.pop("repo", None)
    checked: dict[str, Any] = {"spec": plain, "shape": shape(flow), "needs_repo": needs_repo(spec)}
    if flow.limits.usd is not None and (issue := budget_issue(flow, load_prices(None))):
        checked["budget_issue"] = issue
    from . import controls, intent

    if controls.names_repairs(plain["task"]):
        checked["repairs_named"] = True  # his own number, which a switch to overnight keeps
    return intent.enrich_checked_workflow(
        checked,
        task=plain["task"],
        source_name=source_name or str(plain.get("name") or ""),
        builtin=builtin,
    )


def roles(models: list[str]) -> dict[str, Any]:
    """Who plays which part, from the models on offer (each written ``provider:model``).

    Whoever judges is from another provider than whoever did the work, when there is one:
    the planner and the reviewer are not the builder's, the verifier is not the lead's.
    """
    if not models:
        raise ArenaError(
            "no model is ready on this Mac: install and sign in to Claude Code or Codex"
        )

    def provider(model: str) -> str:
        return model.partition(":")[0]

    def other(than: str) -> str:
        return next((model for model in models if provider(model) != provider(than)), than)

    writers = [model for model in models if provider(model) in WRITERS] or models
    builder = next((model for model in writers if provider(model) == "codex"), writers[0])
    lead = next((model for model in models if provider(model) == "claude"), models[0])
    return {
        "planner": other(builder),
        "builder": builder,
        "builders": writers if len(writers) > 1 else [builder, builder],
        "reviewer": other(builder),
        "lead": lead,
        "verifier": other(lead),
        "workers": [models[index % len(models)] for index in range(max(3, len(models)))],
    }


def fill(
    spec: dict[str, Any], parts: dict[str, Any], checks: list[str] | None = None
) -> dict[str, Any]:
    """A workflow with its parts given to models and its ``$checks`` step to the commands.

    ``checks`` are lines written ``name=command``. With several, each is a step of its own, one
    after another, and a failure at any of them goes where the workflow sends a failure. With
    none, the step is taken out and the steps around it joined up. ``None`` leaves it be.
    """
    out: dict[str, Any] = json.loads(json.dumps(spec))

    def played(value: object) -> object:
        if isinstance(value, str) and value.startswith("$") and value[1:] in parts:
            return parts[value[1:]]
        return value

    nodes = [node for node in out.get("nodes") or [] if isinstance(node, dict)]
    for node in nodes:
        for key in ("model", "models", "workers", "other_tool"):
            if key in node:
                node[key] = played(node[key])
        second = str(node.get("other_tool") or "").partition(":")[0]
        if second and second == str(node.get("model") or "").partition(":")[0]:
            del node["other_tool"]  # only one tool is ready on this Mac
        if isinstance(node.get("models"), list) and "takes" in node:
            node["takes"] = max(int(node["takes"]), len(dict.fromkeys(node["models"])))
    if checks is not None:
        for node in [node for node in nodes if node.get("command") == "$checks"]:
            _spread(out, node, checks)
    return out


def check_nodes(checks: list[str], *, reserved: set[str] | None = None) -> list[dict[str, str]]:
    """Give every approved command a stable, unique workflow step."""
    used = {"plan", "build", "merge", "review", "deliver", "run", "all", "trunk", "m"}
    used.update(reserved or ())
    nodes = []
    for line in checks:
        parsed = parse_check(line)
        name = re.sub(r"[^a-z0-9_-]+", "-", parsed.name.lower()).strip("-") or "tests"
        if not name[0].isalpha() or re.fullmatch(r"b[0-9]+", name):
            name = f"check-{name}"
        step = name[:32]
        number = 2
        while step in used:
            suffix = f"-{number}"
            step = name[: 32 - len(suffix)] + suffix
            number += 1
        used.add(step)
        nodes.append({"id": step, "kind": "check", "command": line.partition("=")[2].strip()})
    return nodes


def _spread(spec: dict[str, Any], node: dict[str, Any], checks: list[str]) -> None:
    """Put the project's check commands where the ``$checks`` step stands."""
    nodes, edges = spec["nodes"], spec.setdefault("edges", [])
    here = node["id"]
    into = [edge for edge in edges if edge.get("to") == here]
    passes = [e for e in edges if e.get("from") == here and e.get("when") in ("pass", "approved")]
    fails = [e for e in edges if e.get("from") == here and e.get("when") in ("fail", "refused")]
    after = passes[0]["to"] if passes else None
    if not checks:  # nothing tests the work: whatever led here leads on to what a pass led to
        nodes.remove(node)
        spec["edges"] = [e for e in edges if here not in (e.get("from"), e.get("to"))]
        if after:
            spec["edges"] += [{**edge, "to": after} for edge in into]
        return
    if len(checks) > 1 and sum(n.get("kind") == "check" for n in nodes) == 1:
        spec["check_all"] = True
    # Retain the name referenced by the incoming edges. Reserve every
    # existing node id when naming additional checks.
    made = check_nodes(checks, reserved={n["id"] for n in nodes})
    made[0]["id"] = here
    names = [item["id"] for item in made]
    position = nodes.index(node)
    nodes[position : position + 1] = [{**node, **item} for item in made]
    last = names[-1]
    for edge in passes:
        edge["from"] = last
    for before, then in zip(names, names[1:], strict=False):
        edges.append({"from": before, "to": then, "when": "pass"})
        edges.extend({**edge, "from": then} for edge in fails)


def _entry(name: str, spec: dict[str, Any], builtin: bool) -> dict[str, Any]:
    nodes = spec.get("nodes") if isinstance(spec.get("nodes"), list) else []
    return {
        "name": name,
        "title": str(spec.get("name") or name),
        "about": str(spec.get("about") or ""),
        "builtin": builtin,
        "needs_repo": needs_repo(spec),
        "steps": len(nodes or []),
        "spec": spec,
    }


def built_in() -> list[dict[str, Any]]:
    found = []
    folder = resources.files("agent_arena").joinpath("workflows")
    for item in sorted(folder.iterdir(), key=lambda entry: entry.name):
        if not item.name.endswith(".json"):
            continue
        try:
            spec = json.loads(item.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(spec, dict):
            found.append(_entry(item.name[:-5], spec, True))
    return found


def saved(root: Path) -> list[dict[str, Any]]:
    found = []
    for path in sorted((root / STORE).glob("*.json")) if (root / STORE).is_dir() else []:
        try:
            spec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(spec, dict) and NAME.fullmatch(path.stem):
            found.append(_entry(path.stem, spec, False))
    return found


def listing(root: Path) -> list[dict[str, Any]]:
    """Every workflow that can be started by name: the tool's own first, then yours."""
    return [*built_in(), *saved(root)]


def find(root: Path, name: str) -> dict[str, Any] | None:
    """The workflow of that name, yours before the tool's."""
    for entry in [*saved(root), *built_in()]:
        if entry["name"] == name:
            spec: dict[str, Any] = entry["spec"]
            return spec
    return None


def save(root: Path, name: str, spec: object) -> dict[str, Any]:
    """Keep a workflow under a name of your own. It is checked first; a bad one is not kept."""
    if not NAME.fullmatch(name):
        raise ArenaError(
            "name a workflow with lower-case letters, digits and -, starting with a letter"
        )
    if any(entry["name"] == name for entry in built_in()):
        raise ArenaError(f"{name} comes with the tool; keep yours under another name")
    if not isinstance(spec, dict):
        raise ArenaError("a workflow is a JSON object with nodes and edges")
    plain = check(spec)["spec"]
    folder = root / STORE
    folder.mkdir(parents=True, exist_ok=True)
    scratch = folder / f"{name}.json.tmp"
    scratch.write_text(json.dumps(plain, indent=2) + "\n", encoding="utf-8")
    os.replace(scratch, folder / f"{name}.json")
    return _entry(name, plain, False)


def remove(root: Path, name: str) -> None:
    if not NAME.fullmatch(name) or not (root / STORE / f"{name}.json").is_file():
        raise ArenaError(f"there is no workflow of yours called {name}")
    (root / STORE / f"{name}.json").unlink()
