"""Finite evaluation plans. Freeze the panel, order, starting trees and resource envelope."""

from __future__ import annotations

import hashlib
import json
import platform
import re
import secrets
import tempfile
import time
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from typing import Any

from ..ask import load_prices
from ..errors import ArenaError
from ..pricing import PriceTable
from ..version import implementation_stamp
from ..workflow import priceable
from . import fixtures, live, suite, trial
from .isolation import EnvironmentFailure

MODES = ("offline", "live")
MAX_GROUP = sum(trial.MAX_DISPATCHES.values())
# A schedule is always finite, including time spent waiting for the machine.
FIELDS = {
    "tasks": (2, 1 + len(suite.ROTATION)),
    "repeats": (1, 10),
    "rounds": (1, 10),
    "delay_minutes": (0, 10079),
    "idle_seconds": (0, 3600),
    "interval_minutes": (0, 1440),
    "minutes": (1, 10080),
    "seconds": (5, 1800),
    "max_calls": (MAX_GROUP, 500),
}
DEFAULTS = {
    "tasks": 2,
    "repeats": 2,
    "rounds": 1,
    "delay_minutes": 0,
    "idle_seconds": 0,
    "interval_minutes": 0,
    "minutes": 10,
    "seconds": 60,
    "max_calls": 20,
    "usd": "3.00",
}


def digest(plan: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _validate(options: dict[str, Any], mode: str) -> None:
    if mode not in MODES:
        raise ArenaError("Choose offline or live evaluations.")
    names = set(DEFAULTS)
    if mode == "live":
        names.update(("claude", "codex", "effort", "billing"))
        live.validate_billing(options.get("billing"))
        for name in ("claude", "codex"):
            model = options.get(name)
            if (
                not isinstance(model, str)
                or not re.fullmatch(r"[a-zA-Z0-9][.a-zA-Z0-9_-]{1,79}", model)
                or model in ("default", "auto", "latest")
            ):
                raise ArenaError(f"Choose a specific {name} model.")
        if options.get("effort") not in ("low", "medium", "high"):
            raise ArenaError("Select a shared effort level.")
    if set(options) != names:
        raise ArenaError("Use the complete evaluation form with explicit limits.")
    for key, (low, high) in FIELDS.items():
        value = options[key]
        if type(value) is not int or not low <= value <= high:
            raise ArenaError(f"{key} must be an integer between {low} and {high}.")
    usd = options["usd"]
    if not isinstance(usd, str) or not re.fullmatch(r"(?:0|[1-9]\d{0,3})(?:\.\d{1,4})?", usd):
        raise ArenaError("Enter a positive cost limit with up to four decimal places.")
    groups = options["tasks"] * options["repeats"] * options["rounds"]
    if groups > 100 or Decimal(usd) < Decimal("0.01") * groups * len(trial.ARMS):
        raise ArenaError("Use up to 100 groups with at least $0.01 per trial.")
    if options["rounds"] > 1 and not options["interval_minutes"]:
        raise ArenaError("Specify a positive interval between rounds.")
    if options["idle_seconds"] < 10 and any(
        options[k] for k in ("idle_seconds", "delay_minutes", "interval_minutes")
    ):
        raise ArenaError("A schedule requires at least 10 seconds of machine idle time.")
    if (
        options["delay_minutes"] + options["interval_minutes"] * (options["rounds"] - 1)
        >= options["minutes"]
    ):
        raise ArenaError("Allow enough wall time for all scheduled starts.")


def prices(mode: str) -> PriceTable:
    if mode == "offline":
        return fixtures.PRICES
    table = load_prices(None)
    if not table:
        raise ArenaError("No local price table.")
    return table


def harness() -> dict[str, Any]:
    return {
        **implementation_stamp(),
        "suite": suite.VERSION,
        "python": platform.python_version(),
        "system": platform.platform(),
    }


def prepare(
    options: dict[str, Any], mode: str, rotation: int, previous: dict[str, Any] | None = None
) -> dict[str, Any]:
    _validate(options, mode)
    if previous and any(options[k] != previous[k] for k in ("tasks", "rounds", "repeats")):
        if mode == "live":
            raise ArenaError(
                "Resume the unstarted panel with "
                f"--tasks {previous['tasks']} --repeats {previous['repeats']} "
                f"--rounds {previous['rounds']}."
            )
        previous = None
    stamp = harness()
    table = prices(mode)
    models = dict(fixtures.MODELS)
    if mode == "live":
        if stamp["dirty"] is not False or not stamp["revision"]:
            raise ArenaError("Live comparisons require a committed harness.")
        models = {key: options[key] for key in models}
        if not priceable("codex", models["codex"], table):
            raise ArenaError("No local price for that Codex model.")
    panel = []
    commits: dict[str, str] = {}
    for index in range(options["rounds"]):
        seed = (
            previous["panel"][index * previous["tasks"]]["seed"]
            if previous
            else secrets.randbits(32)
        )
        for key in suite.selection(rotation + index, options["tasks"]):
            t = suite.task(key, seed)
            public = hashlib.sha256(json.dumps(t.files, sort_keys=True).encode()).hexdigest()
            if public not in commits:
                with tempfile.TemporaryDirectory() as area:
                    commits[public] = trial.repository(Path(area) / "repo", t)
            panel.append(
                {
                    "key": key,
                    "title": t.title,
                    "category": t.category,
                    "prompt": t.prompt,
                    "round": index,
                    "seed": seed,
                    "digest": t.digest,
                    "prompt_hash": hashlib.sha256(t.prompt.encode()).hexdigest(),
                    "base": commits[public],
                }
            )
    if previous and panel != previous["panel"]:
        raise ArenaError("The unstarted panel cannot be reproduced exactly. Check its inputs.")
    created = time.time()
    size = len(panel) * options["repeats"] * len(trial.ARMS)
    return {
        **options,
        "id": secrets.token_hex(10),
        "mode": mode,
        "created": created,
        "expires": created + 60 * options["minutes"],
        "rotation": rotation,
        "previous_plan": digest(previous) if previous else None,
        "panel": panel,
        "size": size,
        "harness": stamp,
        "models": models,
        "effort": options.get("effort", "medium"),
        "per_trial_usd": str(
            (Decimal(options["usd"]) / size).quantize(Decimal(".000001"), ROUND_DOWN)
        ),
        "max_per_arm": trial.MAX_DISPATCHES.copy(),
        "price_table": {"version": table.version, "sha256": table.sha256},
        "executables": live.binaries() if mode == "live" else {},
    }


def verify(plan: dict[str, Any]) -> PriceTable:
    if plan["mode"] == "live":
        live.validate_billing(plan.get("billing"))
    table = prices(plan["mode"])
    if (
        plan["harness"] != harness()
        or plan["price_table"] != {"version": table.version, "sha256": table.sha256}
        or (plan["mode"] == "live" and plan["executables"] != live.binaries())
    ):
        raise EnvironmentFailure("Harness, prices or client executable changed.")
    return table
