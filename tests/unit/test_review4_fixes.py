"""Fixes after the fourth M9 security review (`d44d495..34e9e81`, 2026-12-03).

2. The redaction map must stay inside the project's `.scopecraft/` folder.
4. A sync touches only a clone Scopecraft made (or one whose origin is `docs.repo`).
(3, the models endpoint's header, is in tests/integration/test_proxy_cloud_route.py;
5 is documentation.)
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from docs_fixture import DEFAULT_REPO_URL, DocsRepo
from redaction_fixture import make_project
from scopecraft import doctor
from scopecraft.config.loader import EffectiveConfig
from scopecraft.doctor import Status
from scopecraft.proxy.cloud import check_map_inside_project, prepare_sync
from scopecraft.redaction.engine import RedactionBlocked
from scopecraft.vault.gitops import CLONE_MARKER, GitError, update_clone

BODY: dict[str, Any] = {"messages": [{"role": "user", "content": "Fix x_acme_widget_order"}]}


def _project_with_map(tmp_path: Path, map_setting: str) -> EffectiveConfig:
    return make_project(tmp_path, redactionMapPath=map_setting)


# --- 2. the map stays in the project's .scopecraft/ ---------------------------------------


@pytest.mark.parametrize(
    "setting", ["./.scopecraft/redaction.map.json", ".scopecraft/maps/acme.map.json"]
)
def test_a_map_inside_the_project_folder_is_fine(tmp_path: Path, setting: str) -> None:
    check_map_inside_project(_project_with_map(tmp_path, setting))


@pytest.mark.parametrize("where", ["absolute", "parent", "home"])
def test_a_map_outside_the_project_folder_blocks(tmp_path: Path, where: str) -> None:
    setting = {
        "absolute": str(tmp_path / "icloud" / "redaction.map.json"),
        "parent": "./.scopecraft/../redaction.map.json",
        "home": "~/redaction.map.json",
    }[where]
    effective = _project_with_map(tmp_path, setting)
    with pytest.raises(RedactionBlocked) as exc:
        check_map_inside_project(effective)
    assert exc.value.reason == "redaction_map_outside_project"
    with pytest.raises(RedactionBlocked):
        prepare_sync(BODY, effective)  # the cloud route refuses before redacting
    assert effective.redaction_map is not None and not effective.redaction_map.exists()


def test_a_symlinked_map_pointing_outside_blocks(tmp_path: Path) -> None:
    effective = _project_with_map(tmp_path, "./.scopecraft/redaction.map.json")
    outside = tmp_path / "synced" / "map.json"
    outside.parent.mkdir()
    outside.write_text("{}")
    assert effective.redaction_map is not None
    effective.redaction_map.symlink_to(outside)
    with pytest.raises(RedactionBlocked) as exc:
        check_map_inside_project(effective)
    assert exc.value.reason == "redaction_map_outside_project"


def test_doctor_fails_on_a_map_outside_the_project(tmp_path: Path) -> None:
    effective = _project_with_map(tmp_path, str(tmp_path / "elsewhere.map.json"))
    check = doctor.check_redaction_map(effective)
    assert check.status is Status.FAIL and "redaction_map_outside_project" in check.detail


# --- 4. only Scopecraft's own clone is reset, cleaned and pruned ----------------------------


def _git(folder: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(folder), *args], capture_output=True, text=True, check=True
    ).stdout


def test_a_repository_scopecraft_did_not_clone_is_left_alone(
    docs_repo: DocsRepo, tmp_path: Path
) -> None:
    mine = tmp_path / "my-work"
    mine.mkdir()
    _git(mine, "init", "-q", "-b", "main")
    _git(mine, "remote", "add", "origin", "https://git.acme.example/acme/widgets.git")
    (mine / "notes.md").write_text("unsaved work\n")
    (mine / "untracked.txt").write_text("also unsaved\n")
    with pytest.raises(GitError) as exc:
        update_clone(DEFAULT_REPO_URL, "brazil", mine)
    assert "did not clone" in str(exc.value)
    assert "git.acme.example" not in str(exc.value)  # its URL is never printed
    assert (mine / "notes.md").read_text() == "unsaved work\n"
    assert (mine / "untracked.txt").exists()
    assert not (mine / ".git" / CLONE_MARKER).exists()


def test_a_new_clone_is_marked_and_an_older_one_is_adopted(
    docs_repo: DocsRepo, tmp_path: Path
) -> None:
    clone = tmp_path / "cache" / "brazil"
    update_clone(DEFAULT_REPO_URL, "brazil", clone)
    marker = clone / ".git" / CLONE_MARKER
    assert marker.is_file()
    marker.unlink()  # a clone made before the marker existed
    update_clone(DEFAULT_REPO_URL, "brazil", clone)  # origin is docs.repo: adopted
    assert marker.is_file()


def test_a_marked_clone_may_move_to_another_docs_repo(docs_repo: DocsRepo, tmp_path: Path) -> None:
    """Changing docs.repo (e.g. a mirror) still updates Scopecraft's own clone."""
    clone = tmp_path / "cache" / "brazil"
    update_clone(DEFAULT_REPO_URL, "brazil", clone)
    _git(clone, "remote", "set-url", "origin", "https://mirror.example/ServiceNowDocs.git")
    update_clone(DEFAULT_REPO_URL, "brazil", clone)
    assert _git(clone, "config", "--get", "remote.origin.url").strip() == DEFAULT_REPO_URL
    assert json.dumps(str(clone))  # the clone is still in place
