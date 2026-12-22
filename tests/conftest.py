from __future__ import annotations

import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from agent_arena import power


@pytest.fixture(autouse=True)
def isolate_git(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """A non-repository fixture must stay one even when TMPDIR is inside the checkout."""
    for key in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(key, raising=False)
    roots = [str(tmp_path_factory.getbasetemp()), os.environ.get("GIT_CEILING_DIRECTORIES")]
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", os.pathsep.join(filter(None, roots)))


@pytest.fixture(scope="session")
def charger_tool(tmp_path_factory: pytest.TempPathFactory) -> Path:
    tool = tmp_path_factory.mktemp("power") / "pmset"
    tool.write_text("#!/bin/sh\necho \"Now drawing from 'AC Power'\"\n")
    tool.chmod(0o700)
    return tool


@pytest.fixture(autouse=True)
def on_charger(charger_tool: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Overnight runs read the power source. No test depends on this Mac's own battery."""
    monkeypatch.setattr(power, "source", lambda: power.Power(True, 100))
    monkeypatch.setenv("PATH", str(charger_tool.parent), prepend=os.pathsep)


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


@pytest.fixture
def offline_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Expose local model discovery even on a host with no CLIs. Forbid dispatch."""
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("claude", "codex"):
        cli = tools / name
        cli.write_text(
            "#!/bin/sh\n"
            'if [ "$*" = --help ]; then echo "--model <model> e.g. \'sonnet\'"; exit 0; fi\n'
            'touch "$0.called"\nexit 1\n'
        )
        cli.chmod(0o700)
    monkeypatch.setenv("PATH", str(tools), prepend=os.pathsep)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    yield
    assert not list(tools.glob("*.called"))
