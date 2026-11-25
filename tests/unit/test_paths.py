"""Tests for scopecraft.util.paths."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from scopecraft.util import paths


def test_home_and_defaults_follow_home(isolated_env: Path) -> None:
    assert paths.scopecraft_home() == isolated_env / ".scopecraft"
    assert paths.global_config_path() == isolated_env / ".scopecraft" / "config.yaml"
    assert paths.registry_path() == isolated_env / ".scopecraft" / "projects.json"


def test_config_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "elsewhere.yaml"
    monkeypatch.setenv(paths.CONFIG_ENV_VAR, str(target))
    assert paths.global_config_path() == target


def test_blank_config_env_is_ignored(isolated_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(paths.CONFIG_ENV_VAR, "  ")
    assert paths.global_config_path() == isolated_env / ".scopecraft" / "config.yaml"


def test_expand_tilde(isolated_env: Path) -> None:
    assert paths.expand("~/vault") == isolated_env / "vault"


def test_project_file(tmp_path: Path) -> None:
    assert paths.project_file(tmp_path) == tmp_path / ".scopecraft" / "project.json"


def test_index_file(isolated_env: Path, tmp_path: Path) -> None:
    assert paths.index_file(tmp_path / "idx", "brazil") == tmp_path / "idx" / "brazil.sqlite"
    assert paths.index_file("~/.scopecraft/index", "zurich") == (
        isolated_env / ".scopecraft" / "index" / "zurich.sqlite"
    )


def test_is_within(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    (root / "brazil").mkdir(parents=True)
    assert paths.is_within(root / "brazil" / "a.md", root)
    assert paths.is_within(root, root)
    assert not paths.is_within(tmp_path / "other", root)
    assert not paths.is_within(root / ".." / "escape.md", root)


def test_is_within_follows_symlinks(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "link").symlink_to(outside)
    assert not paths.is_within(root / "link" / "x.md", root)


def test_git_work_tree(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    found = paths.git_work_tree(repo / "sub" / "missing.yaml")
    assert found is not None
    assert found.resolve() == repo.resolve()


def test_git_work_tree_outside_repo(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    # tmp_path lives outside any repo on a normal machine.
    assert paths.git_work_tree(plain / "x.yaml") is None


def test_git_work_tree_without_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("shutil.which", lambda _name: None)
    assert paths.git_work_tree(tmp_path) is None
