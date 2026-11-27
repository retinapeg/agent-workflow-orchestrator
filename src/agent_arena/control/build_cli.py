"""Host-operated inspection and bounded submission to the existing engineering ledger."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3

from .engine import ACTIVE, Engine
from .store import Conflict, Store, uid
from .views import slim_checks, slim_result


def add_parser(commands):
    build = commands.add_parser("build", help="inspect or submit scoped engineering tasks")
    actions = build.add_subparsers(dest="build_action", required=True)
    actions.add_parser("projects", help="list enrolled projects and integration policies")
    project = actions.add_parser("project", help="inspect a project and its tasks")
    project.add_argument("project")
    task = actions.add_parser("task", help="inspect attempts, checks and staged result")
    task.add_argument("project")
    task.add_argument("task")
    submit = actions.add_parser("submit", help="queue one bounded change for independent review")
    submit.add_argument("project")
    submit.add_argument("instructions")
    submit.add_argument("--title", required=True)
    submit.add_argument(
        "--scope", action="append", required=True, help="enrolled path (repeatable)"
    )
    submit.add_argument("--timeout", type=int, default=300)
    submit.add_argument("--revision", type=int, required=True, help="inspected project revision")
    submit.add_argument("--key", help="idempotency key for this request")
    cancel = actions.add_parser("cancel", help="request cancellation and signal the owned guardian")
    cancel.add_argument("project")
    cancel.add_argument("task")
    cancel.add_argument("--revision", type=int, required=True, help="inspected task revision")


def fields(row, names):
    return {name: row[name] for name in names if name in row}


PROJECT_FIELDS = (
    "id",
    "rev",
    "name",
    "repo",
    "integration_policy",
    "scope",
    "enabled",
    "archived",
    "self",
)
TASK_FIELDS = (
    "id",
    "rev",
    "title",
    "state",
    "phase",
    "reason",
    "scope",
    "review",
    "candidate",
    "staged",
    "approval_id",
    "cancel_requested",
    "repairs",
    "max_repairs",
)


def inspect(db, args):
    projects = [Store.unpack(r) for r in db.execute("SELECT * FROM projects ORDER BY id")]
    if args.build_action == "projects":
        return [fields(p, PROJECT_FIELDS) for p in projects]
    project = next((p for p in projects if p["id"] == args.project), None)
    if project is None:
        raise ValueError("unknown enrolled project")
    if args.build_action == "project":
        tasks = db.execute("SELECT * FROM tasks WHERE project_id=? ORDER BY rowid", (args.project,))
        return {
            **fields(project, PROJECT_FIELDS),
            "checks": [c["name"] for c in project["checks"]],
            "tasks": [fields(Store.unpack(r), TASK_FIELDS) for r in tasks],
        }
    task = Store.unpack(
        db.execute(
            "SELECT * FROM tasks WHERE id=? AND project_id=?", (args.task, args.project)
        ).fetchone()
    )
    attempts = []
    for row in db.execute("SELECT * FROM attempts WHERE task_id=? ORDER BY rowid", (args.task,)):
        attempt = Store.unpack(row)
        result = slim_result(attempt.get("result"))
        attempts.append(
            {
                **fields(attempt, ("id", "state", "phase", "provider", "model", "artifact_dir")),
                "result": fields(
                    result, ("status", "reason", "checks", "review", "candidate", "usage")
                )
                if isinstance(result, dict)
                else None,
            }
        )
    result = {**fields(task, TASK_FIELDS), "attempts": attempts}
    if task.get("approval_id"):
        approval = Store.unpack(
            db.execute("SELECT * FROM approvals WHERE id=?", (task["approval_id"],)).fetchone()
        )
        result["approval"] = {
            **fields(approval, ("id", "rev", "state", "base", "candidate", "covered_tasks")),
            "checks": slim_checks(approval.get("checks")),
        }
    return result


def run(args):
    store = Store.open_existing(args.home)
    if args.build_action in {"projects", "project", "task"}:
        with contextlib.closing(sqlite3.connect(store.path.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            print(json.dumps(inspect(db, args), indent=2))
            return 0

    os.umask(0o077)
    engine = Engine(store)

    def mutate(db):
        p = store.get("projects", args.project, db)
        if p.get("integration_policy", "manual") != "manual" or p.get("self"):
            raise Conflict("this terminal bridge requires a manually governed non-self project")
        if args.build_action == "submit":
            if p.get("archived") or not p["enabled"] or p["rev"] != args.revision:
                raise Conflict("project paused, archived or revision changed")
            if not 1 <= len(args.title.strip()) <= 200:
                raise ValueError("title must contain 1 to 200 characters")
            return engine.add_goal(
                db,
                args.project,
                args.title,
                args.instructions,
                args.scope,
                review=True,
                timeout=args.timeout,
            )
        task = store.get("tasks", args.task, db)
        if task["project_id"] != args.project or task["rev"] != args.revision:
            raise Conflict("task or revision differs from the inspected project")
        if task["state"] in {"integrating", "completed", "ready_for_approval", "cancelled"}:
            raise Conflict("task is staged, complete or cancelled")
        store.update_task(
            db,
            task,
            task["state"] if task["state"] in ACTIVE else "cancelled",
            "Cancellation requested",
            cancel_requested=True,
        )
        return {"task_id": args.task, "cancellation_requested": True}

    try:
        payload = {k: v for k, v in vars(args).items() if k not in {"home", "key"}}
        reply = store.command(
            "terminal:" + (getattr(args, "key", None) or uid("build")),
            payload,
            mutate,
        )
        if args.build_action == "cancel":
            engine.cancel(args.task)
    finally:
        engine.close()
    print(json.dumps(reply, indent=2))
    return 0
