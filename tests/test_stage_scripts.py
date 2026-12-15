"""The stage's own files: they are all listed for the server, and their tests pass."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from agent_arena import watch

STAGE = Path(watch.__file__).parent / "stage"
TESTS = Path(__file__).parent / "js"


def test_every_stage_file_is_served_and_every_import_is_one_of_them() -> None:
    on_disk = {path.name for path in STAGE.iterdir() if path.is_file()}
    assert on_disk == set(watch.STAGE_FILES)  # a new file must be listed, or the page breaks
    for name in on_disk:
        if not name.endswith(".mjs"):
            continue
        text = (STAGE / name).read_text(encoding="utf-8")
        for target in re.findall(r'from "\./([^"]+)"', text):
            assert target in watch.STAGE_FILES, f"{name} imports {target}, which is not served"
        # The page's policy lets scripts come from this server only, so nothing may reach out.
        assert not re.search(r"https?://(?!127\.0\.0\.1)", text), f"{name} names another host"
    page = (STAGE / "index.html").read_text(encoding="utf-8")
    assert '<script type="module" src="/stage/app.mjs">' in page
    assert "<script>" not in page and " onclick=" not in page  # inline script would not run


def test_the_stage_scripts_pass_their_own_tests() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed; the stage's script tests need it")
    done = subprocess.run(
        [node, "--test", str(TESTS)], capture_output=True, text=True, timeout=120, check=False
    )
    assert done.returncode == 0, done.stdout[-4000:] + done.stderr[-2000:]
