"""Command-line access. Previewing a live comparison never authenticates or calls a model."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

from ..errors import ArenaError
from ..runs import DEFAULT_RUN_ROOT
from . import live, plans, store


def _billing_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--billing", action="append", choices=live.MODES, help="explicit choice for both clients"
    )
    for provider in live.CLIENTS:
        parser.add_argument(
            f"--{provider}-billing",
            action="append",
            choices=live.MODES,
            help="set both client choices individually",
        )


def _billing(args: argparse.Namespace) -> dict[str, str]:
    choices = {name: getattr(args, name + "_billing") or [] for name in live.CLIENTS}
    if args.billing:
        if len(args.billing) != 1 or any(choices.values()):
            raise ArenaError("Choose --billing once or the two individual billing methods.")
        return dict.fromkeys(live.CLIENTS, args.billing[0])
    if any(len(choice) != 1 for choice in choices.values()):
        raise ArenaError("Use --billing subscription or api, or set each client billing once.")
    return {name: choice[0] for name, choice in choices.items()}


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--root", type=Path, default=DEFAULT_RUN_ROOT, help="Stage run root")
    actions = parser.add_subparsers(dest="action", required=True)
    _billing_flags(
        actions.add_parser(
            "preflight",
            help="check both logins without inference (API mode reads provider model metadata)",
        )
    )
    for name, help_text in [
        ("offline", "compare scripted fixtures, with no provider calls"),
        ("plan-live", "preview pinned clients, billing and budgets only"),
    ]:
        sub = actions.add_parser(name, help=help_text)
        for field, value in plans.DEFAULTS.items():
            sub.add_argument(
                "--" + field.replace("_", "-"),
                type=type(value),
                required=name == "plan-live"
                and field in ("minutes", "usd", "max_calls", "seconds"),
                default=value,
                help=f"default {value}",
            )
        if name == "plan-live":
            _billing_flags(sub)
            for provider in ("claude", "codex", "effort"):
                sub.add_argument("--" + provider, required=True)
        else:
            sub.add_argument("--wait", action="store_true")
    confirm = actions.add_parser("approve-live", help="spend the selected allowance on one plan")
    confirm.add_argument("id")
    confirm.add_argument("--approve-live", required=True, metavar="FULL_PLAN_SHA256")
    confirm.add_argument("--wait", action="store_true")
    for action in ("show", "stop"):
        sub = actions.add_parser(action)
        sub.add_argument("--mode", choices=plans.MODES, default="offline")
        sub.add_argument("--id", required=action == "stop", default="")


def run(args: argparse.Namespace) -> int:
    root = args.root.expanduser().resolve()
    result: dict[str, Any]
    code = 0
    if args.action == "show":
        result = store.snapshot(root, args.mode, args.id)
    elif args.action == "stop":
        store.stop(root, args.mode, args.id)
        result = {"stop_requested": True}
    elif args.action == "preflight":
        billing = _billing(args)
        result = live.preflight(billing, live.selected_keys(billing))
        code = int(not result["ok"])
    elif args.action == "plan-live":
        options = {k: getattr(args, k) for k in (*plans.DEFAULTS, "claude", "codex", "effort")}
        options["billing"] = _billing(args)
        result = store.preview_live(root, options)
    else:
        mode = "live" if args.action == "approve-live" else "offline"
        if mode == "live":
            key = store.approve_live(root, args.id, args.approve_live)
        else:
            key = store.start_offline(root, {k: getattr(args, k) for k in plans.DEFAULTS})
        result = {"id": key, "mode": mode}
        if args.wait:
            try:
                while True:
                    result = store.snapshot(root, mode, key)["batch"]["stats"]
                    if result["state"] not in store.OPEN and not store._active(root, key):
                        break
                    time.sleep(0.5)
            except KeyboardInterrupt:
                store.stop(root, mode, key)
                return 130
            code = int(result["state"] != "completed")
    print(json.dumps(result, indent=2))
    return code
