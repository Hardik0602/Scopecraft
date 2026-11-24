"""Tests for git operations against the local fixture docs repo (no network)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from docs_fixture import DEFAULT_REPO_URL, MISSING_REPO_URL, DocsRepo
from scopecraft.vault.gitops import (
    GitError,
    ensure_branch,
    head_commit,
    remote_branches,
    update_clone,
)


def test_remote_branches_and_ensure(docs_repo: DocsRepo) -> None:
    docs_repo.checkout("zurich", new=True)
    docs_repo.commit("zurich")
    assert remote_branches(DEFAULT_REPO_URL) == ["brazil", "zurich"]
    ensure_branch(DEFAULT_REPO_URL, "zurich")
    with pytest.raises(GitError, match=r"'yokohama' not found.*brazil, zurich"):
        ensure_branch(DEFAULT_REPO_URL, "yokohama")


def test_first_clone_then_update(docs_repo: DocsRepo, tmp_path: Path) -> None:
    clone = tmp_path / "cache" / "brazil"
    first = update_clone(DEFAULT_REPO_URL, "brazil", clone)
    assert first == head_commit(docs_repo.root)
    assert (clone / "markdown" / "build" / "business-rules.md").is_file()
    # Shallow: exactly one commit in history.
    assert (clone / ".git" / "shallow").is_file()
    assert not any(p.name.startswith(".brazil.clone") for p in clone.parent.iterdir())

    docs_repo.write("markdown/build/new-page.md", "# New\n")
    docs_repo.delete("markdown/build/blank.md")
    second_expected = docs_repo.commit("change")
    (clone / "markdown" / "stray.md").write_text("left by someone")
    second = update_clone(DEFAULT_REPO_URL, "brazil", clone)
    assert second == second_expected != first
    assert (clone / "markdown" / "build" / "new-page.md").is_file()
    assert not (clone / "markdown" / "build" / "blank.md").exists()
    assert not (clone / "markdown" / "stray.md").exists()


def test_failed_fetch_leaves_clone_unchanged(docs_repo: DocsRepo, tmp_path: Path) -> None:
    clone = tmp_path / "cache" / "brazil"
    commit = update_clone(DEFAULT_REPO_URL, "brazil", clone)
    before = (clone / "markdown" / "build" / "business-rules.md").read_bytes()
    with pytest.raises(GitError, match="fetch failed"):
        update_clone(MISSING_REPO_URL, "brazil", clone)
    assert head_commit(clone) == commit
    assert (clone / "markdown" / "build" / "business-rules.md").read_bytes() == before
    origin = subprocess.run(
        ["git", "config", "--get", "remote.origin.url"], cwd=clone, capture_output=True, text=True
    ).stdout.strip()
    assert origin == DEFAULT_REPO_URL


def test_failed_first_clone_leaves_nothing(docs_repo: DocsRepo, tmp_path: Path) -> None:
    clone = tmp_path / "cache" / "nobranch"
    with pytest.raises(GitError, match="clone failed"):
        update_clone(DEFAULT_REPO_URL, "nobranch", clone)
    assert not clone.exists()
    assert list((tmp_path / "cache").iterdir()) == []


def test_refuses_non_clone_folder(docs_repo: DocsRepo, tmp_path: Path) -> None:
    clone = tmp_path / "cache" / "brazil"
    clone.mkdir(parents=True)
    (clone / "precious.txt").write_text("user data")
    with pytest.raises(GitError, match="not a git clone"):
        update_clone(DEFAULT_REPO_URL, "brazil", clone)
    assert (clone / "precious.txt").read_text() == "user data"


def test_empty_existing_folder_is_used(docs_repo: DocsRepo, tmp_path: Path) -> None:
    clone = tmp_path / "cache" / "brazil"
    clone.mkdir(parents=True)
    update_clone(DEFAULT_REPO_URL, "brazil", clone)
    assert (clone / "llms.txt").is_file()


def test_unreachable_repo_message(docs_repo: DocsRepo) -> None:
    with pytest.raises(GitError, match="ls-remote failed"):
        remote_branches(MISSING_REPO_URL)
