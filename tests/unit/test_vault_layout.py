"""Tests for vault layout: path resolution and the guards that keep the sync in its folder."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from scopecraft.config.models import GlobalConfig
from scopecraft.vault.layout import (
    STAGING_DIR_NAME,
    VaultError,
    build_layout,
    resolve_branch,
    safe_relpath,
)


def _config(tmp_path: Path, **docs: Any) -> GlobalConfig:
    data: dict[str, Any] = {
        "docs": {
            "clonePath": str(tmp_path / "cache"),
            "vaultPath": str(tmp_path / "vault"),
            **docs,
        }
    }
    return GlobalConfig.model_validate(data)


def test_layout_paths(tmp_path: Path) -> None:
    layout = build_layout(_config(tmp_path))
    assert layout.release == "brazil"
    assert layout.branch == "brazil"
    assert layout.clone_dir == tmp_path / "cache" / "brazil"
    assert layout.release_dir == tmp_path / "vault" / "brazil"
    assert layout.staging_dir == tmp_path / "vault" / STAGING_DIR_NAME / "brazil"
    assert layout.manifest_path == tmp_path / "vault" / "brazil" / ".sync-manifest.json"
    assert layout.custom_dir == tmp_path / "vault" / "custom"
    assert tmp_path / "vault" / "projects" in layout.protected_dirs
    assert tmp_path / "vault" / ".obsidian" in layout.protected_dirs


def test_branch_map_overrides_release(tmp_path: Path) -> None:
    config = _config(tmp_path, branchMap={"brazil": "brazil-v2"})
    assert resolve_branch(config) == "brazil-v2"
    assert build_layout(config).clone_dir.name == "brazil-v2"


def test_mindmap_output_is_protected(tmp_path: Path) -> None:
    data = {
        "docs": {"clonePath": str(tmp_path / "c"), "vaultPath": str(tmp_path / "v")},
        "mindmap": {"outputDir": str(tmp_path / "maps")},
    }
    layout = build_layout(GlobalConfig.model_validate(data))
    assert tmp_path / "maps" in layout.protected_dirs


@pytest.mark.parametrize("release", ["projects", "custom"])
def test_release_clashing_with_reserved_folder_rejected(tmp_path: Path, release: str) -> None:
    data: dict[str, Any] = {
        "instance": {"release": release},
        "docs": {
            "clonePath": str(tmp_path / "c"),
            "vaultPath": str(tmp_path / "v"),
            "customDir": "notes" if release == "custom" else "custom",
        },
    }
    if release == "custom":
        data["docs"]["customDir"] = "custom-notes"
        data["instance"]["release"] = "projects"
    with pytest.raises(VaultError, match="reserved vault folder"):
        build_layout(GlobalConfig.model_validate(data))


def test_clone_inside_release_folder_rejected(tmp_path: Path) -> None:
    config = _config(tmp_path, clonePath=str(tmp_path / "vault" / "brazil" / "cache"))
    with pytest.raises(VaultError, match="overlap"):
        build_layout(config)


def test_vault_inside_clone_rejected(tmp_path: Path) -> None:
    config = _config(tmp_path, clonePath=str(tmp_path), vaultPath=str(tmp_path / "v"))
    with pytest.raises(VaultError, match="overlap"):
        build_layout(config)


def test_mindmap_output_inside_release_rejected(tmp_path: Path) -> None:
    data = {
        "docs": {"clonePath": str(tmp_path / "c"), "vaultPath": str(tmp_path / "v")},
        "mindmap": {"outputDir": str(tmp_path / "v" / "brazil" / "maps")},
    }
    with pytest.raises(VaultError, match=r"mindmap\.outputDir"):
        build_layout(GlobalConfig.model_validate(data))


@pytest.mark.parametrize(
    "rel",
    [
        "",
        "/etc/passwd",
        "../outside.md",
        "a/../../b.md",
        "a//b.md",
        "./a.md",
        "a\\b.md",
        "a\x00.md",
    ],
)
def test_unsafe_relpaths_rejected(rel: str) -> None:
    with pytest.raises(VaultError):
        safe_relpath(rel)


def test_safe_relpath_accepts_nested() -> None:
    assert str(safe_relpath("api-reference/x/c_GlideRecordAPI.md")) == (
        "api-reference/x/c_GlideRecordAPI.md"
    )


def test_note_path_stays_in_release(tmp_path: Path) -> None:
    layout = build_layout(_config(tmp_path))
    assert layout.note_path("a/b.md") == layout.release_dir / "a" / "b.md"
    with pytest.raises(VaultError):
        layout.note_path("../custom/mine.md")


def test_check_inside_release_catches_symlinked_folder(tmp_path: Path) -> None:
    layout = build_layout(_config(tmp_path))
    layout.release_dir.mkdir(parents=True)
    layout.custom_dir.mkdir(parents=True)
    (layout.release_dir / "sneaky").symlink_to(layout.custom_dir)
    with pytest.raises(VaultError, match="outside"):
        layout.check_inside_release(layout.release_dir / "sneaky" / "note.md")
    layout.check_inside_release(layout.release_dir / "fine" / "note.md")
