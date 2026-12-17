from __future__ import annotations

from pathlib import Path

import pytest

from agent_arena import projects
from agent_arena.errors import ArenaError

from .conftest import git


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "shop"
    (path / "src").mkdir(parents=True)
    (path / "README.md").write_text("# shop\n")
    git(path, "init", "-q", "-b", "main")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "start")
    return path


def test_add_lists_the_repository_whichever_folder_inside_it_was_chosen(
    tmp_path: Path, repo: Path
) -> None:
    root = tmp_path / "runs"
    added = projects.add(root, str(repo / "src"))
    assert (added["name"], Path(added["path"]).resolve()) == ("shop", repo.resolve())
    assert projects.add(root, str(repo))["path"] == added["path"]  # adding twice is harmless
    assert [item["path"] for item in projects.load(root)] == [added["path"]]
    projects.remove(root, added["path"])
    assert projects.load(root) == [] and repo.is_dir()  # the folder itself is never touched


def test_add_explains_what_is_wrong_with_a_folder(tmp_path: Path) -> None:
    (tmp_path / "plain.txt").write_text("file")
    for folder, words in [
        ("", "choose"),
        (str(tmp_path / "missing"), "not found"),
        (str(tmp_path / "plain.txt"), "not found"),
    ]:
        with pytest.raises(ArenaError, match=words):
            projects.add(tmp_path / "runs", folder)
    assert projects.load(tmp_path / "runs") == []


def test_add_ordinary_desktop_folder_without_touching_it(tmp_path: Path) -> None:
    root = tmp_path / "runs"
    folder = tmp_path / "Desktop" / "Notes & experiments"
    folder.mkdir(parents=True)
    example = folder / "Untracked.md"
    example.write_text("unchanged")
    alias = tmp_path / "alias"
    alias.symlink_to(folder, target_is_directory=True)
    added = projects.add(root, str(alias))
    assert added["path"] == str(folder.resolve()) and added["name"] == folder.name
    assert projects.add(root, str(folder)) == added
    [item] = projects.listing(root, [])
    assert item["exists"] and not item["git"] and item["saved"]
    projects.remember(root, str(folder), {"checks": ["tests=anything"]})
    assert projects.settings_for(root, folder) == {}
    projects.remove(root, added["path"])
    assert list(folder.iterdir()) == [example] and example.read_text() == "unchanged"


def test_listing_joins_saved_projects_with_past_builds_and_asks_git(
    tmp_path: Path, repo: Path
) -> None:
    root = tmp_path / "runs"
    top = projects.add(root, str(repo))["path"]
    projects.remember(root, str(repo), {"checks": ["tests=pytest -q"], "agent": "codex:m"})
    git(repo, "branch", "team/20261201T100000Z-build-aaaaaa")
    (repo / "notes.txt").write_text("not committed\n")
    runs = [  # newest first, as the run history gives them
        {
            "name": "20261201T100000Z-build-aaaaaa",
            "state": "done",
            "started": "2026-12-01T10:00:00+00:00",
            "title": "second",
            "project": {"name": "a job name", "path": "/gone/elsewhere"},
        },
        {
            "name": "20261130T100000Z-build-bbbbbb",
            "state": "failed",
            "started": "2026-11-30T10:00:00+00:00",
            "title": "first",
            "project": {"name": "shop", "path": top},
        },
        {"name": "20261129T100000Z-ask-cccccc", "project": None},
    ]

    elsewhere, shop = projects.listing(root, runs)

    assert (shop["name"], shop["saved"], shop["runs"]) == ("shop", True, 1)
    assert shop["last"]["title"] == "first" and shop["checks"] == ["tests=pytest -q"]
    assert (shop["git"], shop["branch"], shop["changes"]) == (True, "main", 1)
    assert [item["branch"] for item in shop["results"]] == ["team/20261201T100000Z-build-aaaaaa"]
    # Known only from a past build, and named after its folder rather than the job.
    assert (elsewhere["name"], elsewhere["saved"]) == ("elsewhere", False)
    assert (elsewhere["exists"], elsewhere["git"]) == (False, False)


def test_remember_adds_a_project_that_was_only_typed_in(tmp_path: Path, repo: Path) -> None:
    root = tmp_path / "runs"
    projects.remember(root, str(repo), {"checks": ["a=b"], "review": "", "agent": "claude:x"})
    [saved] = projects.load(root)
    assert saved["checks"] == ["a=b"] and saved["agent"] == "claude:x"
    assert saved["review"] == ""  # "no reviewer" is remembered too, not replaced by an old one
    projects.remember(root, str(repo), {"checks": ["a=b"], "review": "claude:y"})
    projects.remember(root, str(repo), {"checks": ["c=d"], "review": ""})
    assert projects.load(root)[0]["review"] == "" and projects.load(root)[0]["checks"] == ["c=d"]
    projects.remember(root, str(tmp_path / "nowhere"), {"checks": ["a=b"]})  # not a repository
    assert len(projects.load(root)) == 1
