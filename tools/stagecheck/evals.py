"""Exercise the real Evals sheet, scheduler, worker and persistence in a private Stage home."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.request import urlopen

from workflows import HERE, app_server, environment

from agent_arena.evals import store
from agent_arena.events import being_written
from agent_arena.runs import request_stop

NEVER = """import sys
from pathlib import Path
if Path(sys.argv[0]).name == "claude" and sys.argv[1:] == ["--help"]:
    (Path.home() / "catalogue-help").touch()
    raise SystemExit(0)
(Path.home() / "unexpected-cli").touch()
raise SystemExit(122)
"""


def check(home: Path, shots: Path | None) -> None:
    env = environment(home, NEVER)
    root = home / "runs"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    try:
        with app_server(home, env) as url:
            subprocess.run(
                ["node", str(HERE / "evals.mjs"), url, str(home), str(port), str(shots or "")],
                check=True,
                timeout=180,
            )
        with app_server(home, env) as url, urlopen(url + "api/evals", timeout=5) as result:
            stored = json.load(result)
        assert [item["state"] for item in stored["history"]] == [
            "stopped",
            "completed",
            "completed",
        ]
        assert stored["history"][0]["interventions"] == 1
        assert stored["history"][-1]["arms"]["orchestrator"]["recovered"] == 1
        assert not store.snapshot(root, "live")["history"]
        assert not (home / "unexpected-cli").exists()
        assert (home / "catalogue-help").is_file()
        print("Two completed offline panels and one stopped idle schedule survived restart.")
    finally:
        for batch in (root / "_evals/offline").glob("*/batch.json"):
            if store._active(root, batch.parent.name):
                request_stop(batch.parent)
        until = time.monotonic() + 10
        while being_written(root / store.LEASE) and time.monotonic() < until:
            time.sleep(0.1)
        assert not being_written(root / store.LEASE)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="stage-evals-") as folder:
        check(Path(folder).resolve(), Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else None)
