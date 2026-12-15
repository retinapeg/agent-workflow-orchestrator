from __future__ import annotations

import os
import subprocess
from pathlib import Path


def git(repo: Path, *args: str) -> str:
    """Run Git in ``repo`` with an identity of its own, so tests never need one configured."""
    env = os.environ.copy()
    env.update(
        {
            "GIT_AUTHOR_NAME": "Team Test",
            "GIT_AUTHOR_EMAIL": "team-test@localhost",
            "GIT_COMMITTER_NAME": "Team Test",
            "GIT_COMMITTER_EMAIL": "team-test@localhost",
        }
    )
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        check=False,
        env=env,
    )
    if result.returncode != 0:
        raise AssertionError(result.stderr.decode())
    return result.stdout.decode().strip()
