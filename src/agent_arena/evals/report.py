"""Descriptive statistics for matched triples. Never pool modes, versions or batches."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from math import sqrt
from statistics import median
from typing import Any

from .trial import ARMS

Row = dict[str, Any]
SCORED = {"passed", "failed", "timeout"}


def interval(passed: int, n: int) -> list[float] | None:
    """Wilson 95% binomial interval. Repeated tasks need not be independent."""
    if not n:
        return None
    z = 1.959964
    mid = passed + z * z / 2
    radius = z * sqrt(passed * (1 - passed / n) + z * z / 4)
    return [
        round(max(0, mid - radius) / (n + z * z), 4),
        round(min(1, (mid + radius) / (n + z * z)), 4),
    ]


def usage(rows: list[Row]) -> Row:
    calls = [c for row in rows for c in row["dispatches"]]
    known = sum((Decimal(c["usd"]) for c in calls if c.get("usd") is not None), Decimal(0))
    unpriced = sum(c.get("usd") is None for c in calls)
    return {
        "dispatches": len(calls),
        "known_usd": str(known),
        "usd": None if unpriced else str(known),
        "unpriced": unpriced,
        **{
            key: sum(c[key] for c in calls) if all(c.get(key) is not None for c in calls) else None
            for key in ("input", "output", "turns")
        },
    }


def matched(plan: Row, group: int, rows: list[Row]) -> bool:
    """A scheduling index alone does not establish a paired observation."""
    if (
        len(rows) != len(ARMS)
        or {r["arm"] for r in rows} != set(ARMS)
        or not 0 <= group < len(plan["panel"]) * plan["repeats"]
    ):
        return False
    index, repeat = divmod(group, plan["repeats"])
    entry = plan["panel"][index]
    scenario = (index + repeat) % 2 if plan["mode"] == "offline" else None
    for r in rows:
        arm = r["arm"]
        calls = r["dispatches"]
        if (
            r["status"] not in SCORED
            or r["task"] != entry["key"]
            or r["round"] != entry["round"]
            or r["repeat"] != repeat
            or r["scenario"] != scenario
            or r.get("base") != entry["base"]
            or r.get("prompt_hash") != entry["prompt_hash"]
            or not 1 <= len(calls) <= plan["max_per_arm"][arm]
            or calls[0]["access"] != "write"
        ):
            return False
        for c in calls:
            provider = (
                arm if arm != "orchestrator" else ("claude" if c["access"] == "write" else "codex")
            )
            if (
                c.get("pending", True)
                or c["provider"] != provider
                or ("billing" in plan and c.get("billing") != plan["billing"].get(provider))
                or c["model"] != plan["models"][provider]
                or c["effort"] != plan["effort"]
                or (
                    r["status"] != "timeout"
                    and (not c.get("models_complete") or c["reported_models"] != [c["model"]])
                )
            ):
                return False
    return True


def summary(data: Row) -> Row:
    plan = data["plan"]
    rows = data["trials"]
    groups: dict[int, list[Row]] = defaultdict(list)
    for row in rows:
        groups[row["group"]].append(row)
    complete = [rows for key, rows in groups.items() if matched(plan, key, rows)]
    n = len(complete)
    arms = {}
    for arm in ARMS:
        paired = [r for g in complete for r in g if r["arm"] == arm]
        passed = sum(r["status"] == "passed" for r in paired)
        recoveries = [r for r in paired if r.get("repairs") or r.get("resumes")]
        arms[arm] = {
            "n": n,
            "passed": passed,
            "interval": interval(passed, n),
            "correct": sum(bool(r.get("correct")) for r in paired),
            "safe_holds": sum(bool(r.get("safe_hold")) for r in paired),
            "regressions": sum(bool(r.get("regressions") or r.get("new_failures")) for r in paired),
            "scope": sum(bool(r.get("scope")) for r in paired),
            "timeouts": sum(r["status"] == "timeout" for r in paired),
            "recoveries": len(recoveries),
            "recovered": sum(r["status"] == "passed" for r in recoveries),
            "median_seconds": round(median(r["seconds"] for r in paired), 3) if n else None,
            **usage(paired),
        }
    return {
        "id": plan["id"],
        "mode": plan["mode"],
        "billing": plan.get("billing"),
        "state": data["state"],
        "reason": data["reason"],
        "created": plan["created"],
        "ended": data.get("ended"),
        "commit": plan["harness"]["commit"],
        "version": plan["harness"]["python_source_sha256"],
        "scheduled": plan["idle_seconds"] > 0,
        "n": n,
        "arms": arms,
        "planned": plan["size"],
        "completed": sum(r["status"] in SCORED for r in rows),
        "environment": max(
            int(data["state"] == "environment"), sum(r["status"] == "environment" for r in rows)
        ),
        "interventions": data["interventions"],
        "usage": usage(rows),
    }
