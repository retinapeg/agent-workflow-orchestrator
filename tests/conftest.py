from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolate_git(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """A non-repository fixture must stay one even when TMPDIR is inside the checkout."""
    for key in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(key, raising=False)
    roots = [str(tmp_path_factory.getbasetemp()), os.environ.get("GIT_CEILING_DIRECTORIES")]
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", os.pathsep.join(filter(None, roots)))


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
