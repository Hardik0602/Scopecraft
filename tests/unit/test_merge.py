"""Merge rules: project values override global ones; nulls inherit; cloud needs all three."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from config_fixture import with_cloud
from scopecraft.config.loader import effective_config, load_project
from scopecraft.config.models import GlobalConfig


def _project(root: Path, **overrides: Any) -> Path:
    data: dict[str, Any] = {
        "projectId": "acme-widget-1a2b",
        "projectName": "Acme Widgets",
        "allowCloud": True,
    }
    data.update(overrides)
    (root / ".scopecraft").mkdir(parents=True, exist_ok=True)
    (root / ".scopecraft" / "project.json").write_text(json.dumps(data))
    return root


def _global(**sections: Any) -> GlobalConfig:
    return GlobalConfig.model_validate(with_cloud(sections))


def test_release_inherits_when_null(tmp_path: Path) -> None:
    eff = effective_config(_global(), load_project(_project(tmp_path)))
    assert eff.release == "brazil"


def test_project_release_overrides(tmp_path: Path) -> None:
    eff = effective_config(_global(), load_project(_project(tmp_path, snRelease="zurich")))
    assert eff.release == "zurich"


def test_unidentified_project_uses_global_release(tmp_path: Path) -> None:
    eff = effective_config(_global(instance={"release": "xanadu"}), load_project(tmp_path))
    assert eff.release == "xanadu"


def test_redaction_profile_defaults_to_global(tmp_path: Path, isolated_env: Path) -> None:
    eff = effective_config(_global(), load_project(_project(tmp_path / "p")))
    assert eff.redaction_profile == isolated_env / ".scopecraft" / "redaction" / "default.yaml"


def test_redaction_profile_project_override_relative(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", redactionProfilePath="../profiles/acme.yaml")
    eff = effective_config(_global(), load_project(root))
    assert eff.redaction_profile.resolve() == (tmp_path / "profiles" / "acme.yaml").resolve()


def test_redaction_profile_project_override_tilde(tmp_path: Path, isolated_env: Path) -> None:
    root = _project(tmp_path / "p", redactionProfilePath="~/profiles/acme.yaml")
    eff = effective_config(_global(), load_project(root))
    assert eff.redaction_profile == isolated_env / "profiles" / "acme.yaml"


def test_project_paths_resolve_against_project_root(tmp_path: Path) -> None:
    root = _project(tmp_path / "p")
    eff = effective_config(_global(), load_project(root))
    assert eff.redaction_map == root / ".scopecraft" / "redaction.map.json"
    assert eff.state_path == root / ".scopecraft" / "state.json"


def test_mindmap_default_under_vault(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    eff = effective_config(
        _global(docs={"vaultPath": str(vault)}), load_project(_project(tmp_path / "p"))
    )
    assert eff.mindmap_path == vault / "projects" / "Acme Widgets" / "mindmap.canvas"


def test_mindmap_output_dir_overrides_vault(tmp_path: Path) -> None:
    private = tmp_path / "private-vault"
    eff = effective_config(
        _global(mindmap={"outputDir": str(private)}), load_project(_project(tmp_path / "p"))
    )
    assert eff.mindmap_path == private / "projects" / "Acme Widgets" / "mindmap.canvas"


def test_mindmap_explicit_project_path(tmp_path: Path) -> None:
    root = _project(tmp_path / "p", projectMindMapPath="maps/acme.canvas")
    eff = effective_config(_global(), load_project(root))
    assert eff.mindmap_path == root / "maps" / "acme.canvas"


def test_vault_paths_expanded(isolated_env: Path, tmp_path: Path) -> None:
    eff = effective_config(_global(), load_project(tmp_path))
    assert eff.vault_path == isolated_env / "Obsidian" / "ServiceNowVault"
    assert eff.custom_path == eff.vault_path / "custom"
    assert eff.clone_path == isolated_env / ".scopecraft" / "docs-cache"


def test_cloud_allowed_needs_all_three(tmp_path: Path) -> None:
    allowed = effective_config(_global(), load_project(_project(tmp_path / "a")))
    assert allowed.cloud_allowed is True
    assert allowed.cloud_block_reason == ""

    disabled = effective_config(
        _global(cloud={"enabled": False}), load_project(_project(tmp_path / "b"))
    )
    assert disabled.cloud_allowed is False
    assert "cloud.enabled" in disabled.cloud_block_reason

    opted_out = effective_config(
        _global(), load_project(_project(tmp_path / "c", allowCloud=False))
    )
    assert opted_out.cloud_allowed is False
    assert "allowCloud" in opted_out.cloud_block_reason

    unknown = effective_config(_global(), load_project(tmp_path / "d"))
    assert unknown.cloud_allowed is False
    assert "not identified" in unknown.cloud_block_reason


def test_confidential_flag_comes_from_project(tmp_path: Path) -> None:
    eff = effective_config(_global(), load_project(_project(tmp_path, isConfidential=False)))
    assert eff.is_confidential is False


def test_warns_when_profile_inside_git_tree(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    root = _project(repo, redactionProfilePath="./profile.yaml")
    eff = effective_config(_global(), load_project(root))
    assert any("inside the git working tree" in w for w in eff.warnings)


def test_no_warning_outside_git(tmp_path: Path) -> None:
    eff = effective_config(_global(), load_project(_project(tmp_path / "p")))
    assert eff.warnings == []


def test_allowed_cloud_models_empty_means_all_configured(tmp_path: Path) -> None:
    cfg = _global(cloud={"fallbackModels": ["acme/remote-small"]})
    eff = effective_config(cfg, load_project(_project(tmp_path)))
    assert eff.cloud_models == ("acme/remote-large", "acme/remote-small")
    assert eff.cloud_allowed is True


def test_allowed_cloud_models_narrow_and_keep_config_order(tmp_path: Path) -> None:
    cfg = _global(cloud={"fallbackModels": ["acme/remote-small", "qwen/qwen3.8-27b"]})
    project = _project(tmp_path, allowedCloudModels=["qwen/qwen3.8-27b", "acme/remote-large"])
    eff = effective_config(cfg, load_project(project))
    assert eff.cloud_models == ("acme/remote-large", "qwen/qwen3.8-27b")


def test_no_allowed_cloud_model_blocks_cloud(tmp_path: Path) -> None:
    project = _project(tmp_path, allowedCloudModels=["acme/not-configured"])
    eff = effective_config(_global(), load_project(project))
    assert eff.cloud_models == ()
    assert eff.cloud_allowed is False
    assert "allowedCloudModels" in eff.cloud_block_reason


def test_unidentified_project_has_no_cloud_models(tmp_path: Path) -> None:
    assert effective_config(_global(), load_project(tmp_path / "none")).cloud_models == ()
