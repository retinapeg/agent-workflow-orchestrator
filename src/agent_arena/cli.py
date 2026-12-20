from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from . import __version__, delivery
from . import app as app_command
from . import ask as ask_command
from . import build as build_command
from . import context as context_command
from . import flow as flow_command
from . import jobs as jobs_command
from . import swarm as swarm_command
from . import watch as watch_command
from .errors import ArenaError
from .evals import cli as eval_command
from .process import ProcessTerminationError


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="team",
        description="Put agents to work together; plain code, not a model, decides what passes.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    ask = commands.add_parser(
        "ask", help="send one question to several agents at once and watch them answer"
    )
    ask_command.add_arguments(ask)

    swarm = commands.add_parser(
        "swarm", help="research mode: agents in layers work one question, scored by checks"
    )
    swarm_command.add_arguments(swarm)

    build = commands.add_parser(
        "build", help="keep an agent working in a repository until your checks pass"
    )
    build_command.add_build_arguments(build)
    accept = commands.add_parser(
        "accept", help="keep a verified commit on its original local branch"
    )
    accept.add_argument("folder", type=Path, help="the run directory")
    accept.add_argument("--revision", required=True, help="the full commit shown by the run")
    accept.add_argument("--approve-path", action="append", help="repeat for every reviewed path")
    queue = commands.add_parser("queue", help="run several builds one after another")
    build_command.add_queue_arguments(queue)

    flow = commands.add_parser(
        "flow", help="run a workflow: steps, loops and gates of your own, from a JSON file"
    )
    flow_command.add_arguments(flow)

    context = commands.add_parser(
        "context", help="what a project has learned, shared by every agent that works on it"
    )
    context_command.add_arguments(context)

    watch = commands.add_parser(
        "watch", help="open the local page: start runs, watch them live, stop them"
    )
    watch_command.add_arguments(watch)
    app = commands.add_parser(
        "app",
        help=f"the page in its own window; --install builds {app_command.APP_NAME} (macOS)",
    )
    app_command.add_arguments(app)
    worker = commands.add_parser(
        "worker", help="work through the page's queue; the page starts this itself"
    )
    jobs_command.add_arguments(worker)
    evaluation = commands.add_parser("eval", help="compare coding agents on isolated tasks")
    eval_command.add_arguments(evaluation)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "ask":
            return ask_command.run(args)
        if args.command == "swarm":
            return swarm_command.run(args)
        if args.command == "build":
            return build_command.run(args)
        if args.command == "accept":
            print(json.dumps(delivery.accept(args.folder, args.revision, args.approve_path)))
            return 0
        if args.command == "queue":
            return build_command.run_queue(args)
        if args.command == "flow":
            return flow_command.run(args)
        if args.command == "context":
            return context_command.run(args)
        if args.command == "watch":
            return watch_command.run(args)
        if args.command == "app":
            return app_command.run(args)
        if args.command == "worker":
            return jobs_command.run(args)
        if args.command == "eval":
            return eval_command.run(args)
        raise ArenaError(f"unknown command: {args.command}")
    except (
        ArenaError,
        ProcessTerminationError,
        OSError,
        UnicodeError,
        json.JSONDecodeError,
    ) as exc:
        print(f"team: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
