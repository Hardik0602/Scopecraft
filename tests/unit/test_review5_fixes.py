"""Fixes after the fifth M9 security review (`34e9e81..6078e51`, 2026-12-03).

1. A `.scopecraft` folder that is itself a link no longer passes the map-location check;
   doctor warns when the map sits in a cloud-synced folder.
2. The map's location is checked again under its lock, right before it is written.
3. A failed clone-marker write is a GitError (a clear message), not a stack trace.
"""

from __future__ import annotations

import errno
from pathlib import Path
from typing import Any

import pytest

from docs_fixture import DEFAULT_REPO_URL, DocsRepo
from redaction_fixture import make_project
from scopecraft import doctor
from scopecraft.config.loader import EffectiveConfig, effective_config, load_project
from scopecraft.doctor import Status
from scopecraft.proxy.cloud import check_map_inside_project, prepare_sync
from scopecraft.redaction.engine import RedactionBlocked, redact_for_cloud
from scopecraft.redaction.mapping import MapOutsideProjectError, allowed_map_folder, open_map
from scopecraft.vault.gitops import CLONE_MARKER, GitError, update_clone

BODY: dict[str, Any] = {"messages": [{"role": "user", "content": "Fix x_acme_widget_order"}]}


def _link_scopecraft_folder(tmp_path: Path, effective: EffectiveConfig) -> Path:
    """Move the project's `.scopecraft/` to a 'synced' folder and leave a link behind."""
    root = effective.project.root
    assert root is not None
    synced = tmp_path / "Library" / "Mobile Documents" / "acme-scopecraft"
    synced.parent.mkdir(parents=True)
    (root / ".scopecraft").rename(synced)
    (root / ".scopecraft").symlink_to(synced, target_is_directory=True)
    return synced


# --- 1. a linked .scopecraft folder ---------------------------------------------------------


def test_a_linked_scopecraft_folder_blocks(tmp_path: Path) -> None:
    effective = make_project(tmp_path)  # map: ./.scopecraft/redaction.map.json
    synced = _link_scopecraft_folder(tmp_path, effective)
    with pytest.raises(RedactionBlocked) as exc:
        check_map_inside_project(effective)
    assert exc.value.reason == "redaction_map_outside_project"
    with pytest.raises(RedactionBlocked):
        prepare_sync(BODY, effective)
    assert not (synced / "redaction.map.json").exists()


def test_a_project_reached_through_a_link_is_fine(tmp_path: Path) -> None:
    """Only `.scopecraft` must be real; the project root may be a link (e.g. /tmp)."""
    effective = make_project(tmp_path / "real")
    root = effective.project.root
    assert root is not None
    linked_root = tmp_path / "linked"
    linked_root.symlink_to(root, target_is_directory=True)
    via_link = effective_config(effective.global_config, load_project(linked_root))
    assert via_link.project.identified and via_link.redaction_map is not None
    check_map_inside_project(via_link)
    redact_for_cloud(BODY, via_link)  # the map is written inside the real project
    assert (root / ".scopecraft" / "redaction.map.json").is_file()


def test_doctor_warns_about_a_map_in_a_synced_folder(tmp_path: Path) -> None:
    effective = make_project(tmp_path)
    check = doctor.check_redaction_map(effective, sync_reason=lambda _: "~/Desktop is synced")
    assert check.status is Status.WARN and "cloud-synced" in check.detail
    quiet = doctor.check_redaction_map(effective, sync_reason=lambda _: None)
    assert quiet.status is Status.OK


# --- 2. the location is checked again under the lock ---------------------------------------


def test_a_map_folder_swapped_for_a_link_is_refused_before_writing(tmp_path: Path) -> None:
    effective = make_project(tmp_path, redactionMapPath="./.scopecraft/maps/acme.map.json")
    root = effective.project.root
    assert root is not None and effective.redaction_map is not None
    check_map_inside_project(effective)  # the cloud route's first check passes
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / ".scopecraft" / "maps").symlink_to(outside, target_is_directory=True)  # the race
    with pytest.raises(RedactionBlocked) as exc:
        redact_for_cloud(BODY, effective)
    assert exc.value.reason == "redaction_map_outside_project"
    assert list(outside.iterdir()) == []  # neither the lock file nor the map


def test_a_swap_while_the_map_is_open_is_refused_at_write_time(tmp_path: Path) -> None:
    effective = make_project(tmp_path, redactionMapPath="./.scopecraft/maps/acme.map.json")
    root = effective.project.root
    path = effective.redaction_map
    assert root is not None and path is not None
    outside = tmp_path / "outside"
    outside.mkdir()
    maps = root / ".scopecraft" / "maps"
    with (
        pytest.raises(MapOutsideProjectError),
        open_map(path, inside=allowed_map_folder(root)) as mapping,
    ):
        mapping.dirty = True
        maps.rename(root / ".scopecraft" / "maps-old")
        maps.symlink_to(outside, target_is_directory=True)
    assert list(outside.iterdir()) == []


# --- 3. a marker that cannot be written -------------------------------------------------------


@pytest.fixture
def marker_write_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    original = Path.write_text

    def write_text(self: Path, *args: Any, **kwargs: Any) -> int:
        if self.name == CLONE_MARKER:
            raise OSError(errno.ENOSPC, "No space left on device")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", write_text)


def test_a_new_clone_whose_marker_cannot_be_written_is_a_git_error(
    docs_repo: DocsRepo, tmp_path: Path, marker_write_fails: None
) -> None:
    clone = tmp_path / "cache" / "brazil"
    with pytest.raises(GitError) as exc:
        update_clone(DEFAULT_REPO_URL, "brazil", clone)
    assert "No space left on device" in str(exc.value)
    assert not clone.exists()
    assert [p.name for p in clone.parent.iterdir()] == []  # the temporary clone is gone


def test_an_old_clone_whose_marker_cannot_be_written_is_left_as_it_was(
    docs_repo: DocsRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone = tmp_path / "cache" / "brazil"
    update_clone(DEFAULT_REPO_URL, "brazil", clone)
    (clone / ".git" / CLONE_MARKER).unlink()  # a clone from before the marker existed
    (clone / "local.txt").write_text("untracked\n")
    original = Path.write_text

    def write_text(self: Path, *args: Any, **kwargs: Any) -> int:
        if self.name == CLONE_MARKER:
            raise PermissionError(errno.EACCES, "Permission denied")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", write_text)
    with pytest.raises(GitError) as exc:
        update_clone(DEFAULT_REPO_URL, "brazil", clone)
    assert "Permission denied" in str(exc.value)
    assert (clone / "local.txt").exists()  # nothing was reset or cleaned
