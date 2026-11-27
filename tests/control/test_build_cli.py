import json
from pathlib import Path

import pytest

from agent_arena.control.__main__ import main
from agent_arena.control.store import Conflict, encode
from tests.control.test_control import run_until, setup  # noqa: F401


def test_scoped_submission_review_and_result(setup, capsys):  # noqa: F811
    store, engine, project, source = setup
    project_id = project["id"]

    def call(*args):
        assert main(["--home", str(store.home), "build", *args]) == 0
        return json.loads(capsys.readouterr().out)

    row = call("projects")[0]
    assert row["id"] == project_id and row["integration_policy"] == "manual"
    submit = [
        "submit",
        project_id,
        "Write the scoped fixture",
        "--title",
        "Add fixture",
        "--scope",
        "src/output.txt",
        "--key",
        "submit-once",
        "--revision",
        str(row["rev"]),
    ]
    task_id = call(*submit)["task_id"]
    assert call(*submit)["task_id"] == task_id and not store.rows("attempts")
    assert call("project", project_id)["tasks"][0]["id"] == task_id
    assert call("task", project_id, task_id)["review"] is True
    try:
        run_until(
            engine, store, lambda: store.get("tasks", task_id)["state"] == "ready_for_approval"
        )
        detail = call("task", project_id, task_id)
        assert detail["approval"]["state"] == "pending"
        assert detail["approval"]["checks"][0]["status"] == "PASS"
        assert {a["phase"] for a in detail["attempts"]} == {"build", "review"}
        assert all(Path(a["artifact_dir"]).is_dir() for a in detail["attempts"])
        assert not (source / "src/output.txt").exists()
    finally:
        engine.close()


def test_reject_scope_policy_and_stale_cancel(setup, capsys):  # noqa: F811
    store, _, p, _ = setup
    prefix = ["--home", str(store.home), "build"]
    submit = ["submit", p["id"], "Edit fixture", "--title", "Edit", "--revision", str(p["rev"])]
    with pytest.raises(ValueError, match="scope"):
        main([*prefix, *submit, "--scope", "outside"])
    assert main([*prefix, *submit, "--scope", "src/a.txt"]) == 0
    task_id = json.loads(capsys.readouterr().out)["task_id"]
    cancel = [*prefix, "cancel", p["id"], task_id, "--revision"]
    with pytest.raises(Conflict, match="revision"):
        main([*cancel, "42"])
    assert main([*cancel, "0"]) == 0
    assert store.get("tasks", task_id)["state"] == "cancelled"
    with store.transaction() as db:
        data = {k: v for k, v in p.items() if k not in {"rev", "id"}}
        data["integration_policy"] = "auto_local_main"
        db.execute("UPDATE projects SET data=? WHERE id=?", (encode(data), p["id"]))
    with pytest.raises(Conflict, match="manually governed"):
        main([*prefix, *submit, "--scope", "src/other.txt"])
    assert len(store.rows("tasks")) == 1


def test_inspection_requires_existing_home(tmp_path):
    missing = tmp_path / "missing"
    with pytest.raises(ValueError, match="no enrolled"):
        main(["--home", str(missing), "build", "projects"])
    assert not missing.exists()


def test_old_ledger_is_preserved_on_inspection_and_submission(setup):  # noqa: F811
    from agent_arena.control.store import ARCHIVE_PROOF_MIGRATION

    store, _, project, _ = setup
    with store.transaction() as db:
        db.execute("DELETE FROM meta WHERE key=?", (ARCHIVE_PROOF_MIGRATION,))
        before = list(db.iterdump())
    base = ["--home", str(store.home), "build"]
    for action in (
        ["projects"],
        [
            "submit",
            project["id"],
            "Change fixture",
            "--title",
            "Change",
            "--scope",
            "src/a.txt",
            "--revision",
            str(project["rev"]),
        ],
    ):
        with pytest.raises(ValueError, match="requires migration"):
            main([*base, *action])
    with store.transaction() as db:
        assert list(db.iterdump()) == before
