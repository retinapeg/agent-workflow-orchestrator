#!/bin/bash
# Double-click in Finder to inspect the desktop worker, or pass a swarm subcommand.
set -e
cd "$(dirname "$0")"
if [ ! -x .venv/bin/team ]; then
  echo "Set up the desktop environment from this checkout with Python 3.11 or newer:"
  echo "  python3 -m venv .venv"
  echo "  .venv/bin/python -m pip install -e ."
  exit 2
fi
if [ "$#" -eq 0 ]; then
  set -- doctor
fi
exec .venv/bin/team swarm "$@"
