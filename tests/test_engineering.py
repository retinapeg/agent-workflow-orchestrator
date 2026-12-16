"""End-to-end Stage exercise with disposable state and local CLI fixtures."""

import json
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path


def test_stage_repairs_recovers_and_applies_only_the_tested_commit(tmp_path: Path) -> None:
    tool = Path(__file__).resolve().parents[1] / "tools/stagecheck/engineering.py"
    unrelated = tmp_path / "other.git"
    env = {**os.environ, "GIT_DIR": str(unrelated)}
    env.pop("TEAM_LIVE", None)
    result = subprocess.run(
        [sys.executable, str(tool), "--keep", str(tmp_path / "demo")],
        env=env,
        text=True,
        capture_output=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stderr
    assert not unrelated.exists()
    evidence = json.loads(result.stdout)
    assert evidence["offline"] is True
    assert evidence["workflow"] == ["build", "check", "review", "deliver"]
    assert evidence["dispatches"] == ["b1.build-1", "b1.build-2", "b1.review-1"]
    assert evidence["original_failures"] == 2 and evidence["tests_after_delivery"] == 4
    assert evidence["calls_before"] == 2 and evidence["calls_after"] == 3
    assert Decimal(evidence["simulated_usd_before"]) == Decimal("0.20")
    assert Decimal(evidence["simulated_usd_after"]) == Decimal("0.30")
    assert evidence["stale_acceptance_refused"] and evidence["clean"]
    delivered = evidence["delivered"]
    assert delivered != evidence["failed"]
    assert delivered == evidence["recovered"] == evidence["tested"] == evidence["approved"]
