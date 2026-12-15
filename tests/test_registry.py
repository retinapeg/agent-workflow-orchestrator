from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_arena import recipe, registry


@pytest.fixture
def codex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "codex"
    home.mkdir()
    levels = [{"effort": "low"}, {"effort": "high"}, {"effort": "ultra"}]
    catalogue = {
        "fetched_at": "2026-12-14T10:00:00Z",
        "models": [
            {"slug": "gpt-9-new", "display_name": "GPT-9 New", "visibility": "list",
             "default_reasoning_level": "high", "supported_reasoning_levels": levels},
            {"slug": "gpt-8-old", "display_name": "GPT-8 Old", "visibility": "list"},
            {"slug": "internal", "display_name": "Internal", "visibility": "hide"},
        ],
    }  # fmt: skip
    (home / "models_cache.json").write_text(json.dumps(catalogue))
    (home / "config.toml").write_text('model = "gpt-9-new"\nmodel_reasoning_effort = "high"\n')
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setattr(registry, "claude_aliases", lambda: ["fable", "sonnet"])
    return home


def test_models_come_from_the_tools_not_from_a_list_somebody_typed(
    codex: Path, tmp_path: Path
) -> None:
    found = registry.listing(tmp_path)
    ids = [model["id"] for model in found["models"]]
    assert ids == ["claude:fable", "claude:sonnet", "codex:gpt-9-new", "codex:gpt-8-old"]
    new = found["models"][2]
    assert new["name"] == "GPT-9 New" and new["efforts"] == ["low", "high", "ultra"]
    assert new["default"] is True and new["default_effort"] == "high"
    assert found["codex_default"] == "gpt-9-new" and new["check"] is None
    # What the app starts Codex with is what Codex itself is set to.
    assert recipe.usual_model("codex") == "codex:gpt-9-new"
    (codex / "config.toml").write_text("")
    assert recipe.usual_model("codex") == "codex:gpt-9-new"  # else the first it lists
    (codex / "models_cache.json").write_text("not json")
    assert registry.codex_models() == ([], "") and recipe.usual_model("codex") == "codex:default"


def test_a_refresh_proves_each_model_with_a_call_and_remembers_what_came_back(
    codex: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def probe(model: dict[str, Any], scratch: Path) -> dict[str, Any]:
        ok = model["id"] != "codex:gpt-8-old"
        return {
            "ok": ok,
            "when": "now",
            "effective": "real-name" if ok else "",
            "error": "" if ok else "no access",
        }

    monkeypatch.setattr(registry, "_probe", probe)
    monkeypatch.setattr(
        registry.shutil, "which", lambda name: None if name == "gemini" else "/bin/x"
    )
    selected = [m["id"] for m in registry.listing(tmp_path)["models"]]
    found = registry.refresh(tmp_path, selected)
    checks = {model["id"]: model["check"] for model in found["models"]}
    assert checks["claude:fable"]["effective"] == "real-name"
    assert checks["codex:gpt-8-old"] == {
        "ok": False,
        "when": "now",
        "effective": "",
        "error": "no access",
    }
    assert registry.listing(tmp_path)["models"][0]["check"]["ok"] is True  # kept on disk
    gemini = registry.listing(tmp_path)["providers"][2]
    assert (
        gemini["id"] == "gemini"
        and gemini["installed"] is False
        and gemini["note"] == "not installed"
    )


def test_discovery_preserves_checks_without_calling_models(
    codex: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "claude/cache/model-catalog"
    folder.mkdir(parents=True)
    content = {
        "fetchedAt": "2026-12-14",
        "catalog": {
            "config": {
                "models": [
                    {
                        "id": "claude-a",
                        "name": "Model A",
                        "section": "main",
                        "thinking": {"effort_options": [{"id": "low"}]},
                    },
                    {"id": "claude-b", "name": "Model B", "section": "overflow"},
                    {"id": "claude-secret", "name": "Hidden", "section": "hidden"},
                ]
            }
        },
    }
    (folder / "models-cc.json").write_text(json.dumps(content))
    root = tmp_path / "runs"
    root.mkdir()
    (root / registry.FILE).write_text(
        json.dumps({"checked": {"claude:sonnet": {"ok": True, "when": "earlier"}}})
    )
    monkeypatch.setattr(
        registry, "_probe", lambda *args: pytest.fail("discovery may not call models")
    )
    registry.discover(root)
    data = json.loads((root / registry.FILE).read_text())
    models = {m["id"]: m for m in data["catalog"]}
    assert "claude:claude-secret" not in models and "claude:claude-b" in models
    assert models["claude:claude-a"]["efforts"] == ["low"]
    assert data["checked"] == {"claude:sonnet": {"ok": True, "when": "earlier"}}
    assert data["codex_default"] == "gpt-9-new" and data["discovered"]
    assert not any("check" in m for m in models.values())
    assert not (root / registry.FILE).stat().st_mode & 0o077


def test_checking_a_selection_preserves_other_evidence_and_uses_a_scratch_directory(
    codex: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_arena.agents import AgentResult
    from agent_arena.errors import ArenaError

    calls = []

    def fake(spec: Any, log: Any) -> AgentResult:
        assert spec.cwd.is_relative_to(tmp_path) and spec.cwd.is_dir()
        calls.append((spec.provider, spec.model, spec.cwd))
        return AgentResult("probe", True, "ok", None, [{"model": "m", "model_source": "reported"}])

    monkeypatch.setattr(registry, "run_agent", fake)
    monkeypatch.setattr(registry.shutil, "which", lambda name: "/bin/x")
    (tmp_path / "_probes").mkdir()
    marker = tmp_path / "_probes/unrelated"
    marker.write_text("preserve me")
    registry.refresh(tmp_path, ["claude:sonnet"])
    registry.refresh(tmp_path, ["codex:gpt-9-new", "codex:gpt-9-new"])
    for bad in ([], ["phantom"], ["claude:sonnet", "bad"]):
        with pytest.raises(ArenaError):
            registry.refresh(tmp_path, bad)
    assert marker.read_text() == "preserve me"
    assert [(provider, model) for provider, model, _ in calls] == [
        ("claude", "sonnet"),
        ("codex", "gpt-9-new"),
    ]
    assert not any(folder.exists() for _, _, folder in calls)
    assert sorted(registry.load_checks(tmp_path)) == ["claude:sonnet", "codex:gpt-9-new"]
