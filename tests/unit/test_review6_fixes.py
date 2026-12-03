"""Fixes after the sixth M9 security review (`6078e51..fd2be30`, 2026-12-03).

1. The map is locked, read and written through a folder handle opened without following
   links, so a folder swapped for a link after the last check cannot redirect the write.
2. The block message and doctor's hint say what to do when `.scopecraft` is a link.
3. `open_map` checks the location before it creates any folder.
4. `open_map`'s `inside` is required; there is no way to skip the check.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from redaction_fixture import make_project
from scopecraft import doctor
from scopecraft.config.loader import EffectiveConfig
from scopecraft.doctor import Status
from scopecraft.proxy.cloud import check_map_inside_project
from scopecraft.redaction import mapping as mapping_module
from scopecraft.redaction.engine import RedactionBlocked, redact_for_cloud
from scopecraft.redaction.mapping import MapOutsideProjectError, allowed_map_folder, open_map

BODY: dict[str, Any] = {"messages": [{"role": "user", "content": "Fix x_acme_widget_order"}]}
SUBFOLDER_MAP = "./.scopecraft/maps/acme.map.json"


def _project(tmp_path: Path, map_setting: str = SUBFOLDER_MAP) -> tuple[EffectiveConfig, Path]:
    effective = make_project(tmp_path, redactionMapPath=map_setting)
    root = effective.project.root
    assert root is not None and effective.redaction_map is not None
    outside = tmp_path / "outside"
    outside.mkdir()
    return effective, outside


def _swap_on_check(
    monkeypatch: pytest.MonkeyPatch, call: int, swap: Callable[[], None]
) -> list[int]:
    """Make the `call`-th location check pass and then swap a folder for a link."""
    original = mapping_module._require_inside
    calls: list[int] = []

    def checked_then_swapped(path: Path, inside: Path | None) -> None:
        original(path, inside)
        calls.append(1)
        if len(calls) == call:
            swap()

    monkeypatch.setattr(mapping_module, "_require_inside", checked_then_swapped)
    return calls


def _swapper(root: Path, outside: Path) -> Callable[[], None]:
    def swap() -> None:
        maps = root / ".scopecraft" / "maps"
        maps.rename(root / ".scopecraft" / "maps-old")
        maps.symlink_to(outside, target_is_directory=True)

    return swap


# --- 1. no gap between the last check and the write ------------------------------------------


def test_a_swap_after_the_last_check_cannot_redirect_the_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    effective, outside = _project(tmp_path)
    root = effective.project.root
    assert root is not None
    (root / ".scopecraft" / "maps").mkdir()
    calls = _swap_on_check(monkeypatch, 3, _swapper(root, outside))  # the pre-write check
    with pytest.raises(RedactionBlocked) as exc:  # review 7: the handle no longer matches
        redact_for_cloud(BODY, effective)
    assert exc.value.reason == "redaction_map_outside_project"
    assert len(calls) == 3
    assert list(outside.iterdir()) == []  # neither the map nor a temp file
    assert not (root / ".scopecraft" / "maps-old" / "acme.map.json").exists()


def test_a_swap_before_the_folder_walk_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    effective, outside = _project(tmp_path)
    root = effective.project.root
    assert root is not None
    (root / ".scopecraft" / "maps").mkdir()
    _swap_on_check(monkeypatch, 1, _swapper(root, outside))
    with pytest.raises(RedactionBlocked) as exc:
        redact_for_cloud(BODY, effective)
    assert exc.value.reason == "redaction_map_outside_project"
    assert list(outside.iterdir()) == []


# --- 2. the right fix for a linked .scopecraft -----------------------------------------------


def test_a_linked_scopecraft_folder_gets_the_right_fix(tmp_path: Path) -> None:
    effective, outside = _project(tmp_path, "./.scopecraft/redaction.map.json")
    root = effective.project.root
    assert root is not None
    synced = outside / "acme-scopecraft"
    (root / ".scopecraft").rename(synced)
    (root / ".scopecraft").symlink_to(synced, target_is_directory=True)
    with pytest.raises(RedactionBlocked) as exc:
        check_map_inside_project(effective)
    assert "is a link" in str(exc.value) and "real .scopecraft folder" in str(exc.value)
    assert "redactionMapPath" not in str(exc.value)
    check = doctor.check_redaction_map(effective, sync_reason=lambda _: None)
    assert check.status is Status.FAIL
    assert "is a link" in check.detail and "real .scopecraft folder" in check.fix
    assert "redactionMapPath" not in check.fix


def test_a_map_path_outside_still_gets_the_redaction_map_path_fix(tmp_path: Path) -> None:
    effective, outside = _project(tmp_path, str(tmp_path / "outside" / "map.json"))
    with pytest.raises(RedactionBlocked) as exc:
        check_map_inside_project(effective)
    assert "redactionMapPath" in str(exc.value)
    check = doctor.check_redaction_map(effective, sync_reason=lambda _: None)
    assert "redactionMapPath" in check.fix
    assert list(outside.iterdir()) == []


# --- 3. nothing is created outside before the check ------------------------------------------


def test_no_folder_is_created_outside_before_the_check(tmp_path: Path) -> None:
    effective, outside = _project(tmp_path, "./.scopecraft/maps/sub/acme.map.json")
    root = effective.project.root
    assert root is not None
    (root / ".scopecraft" / "maps").symlink_to(outside, target_is_directory=True)
    with pytest.raises(RedactionBlocked) as exc:
        redact_for_cloud(BODY, effective)
    assert exc.value.reason == "redaction_map_outside_project"
    assert list(outside.iterdir()) == []  # no empty `sub` folder either


# --- 4. the check cannot be skipped -----------------------------------------------------------


def test_open_map_requires_the_project_folder(tmp_path: Path) -> None:
    path = tmp_path / ".scopecraft" / "redaction.map.json"
    path.parent.mkdir()  # a project always has it (project.json lives there)
    with pytest.raises(TypeError):
        open_map(path)  # type: ignore[call-arg]
    with open_map(path, inside=allowed_map_folder(tmp_path)) as mapping:
        mapping.placeholder_for("TERM", "Acme Widgets")
    assert path.is_file()
    with pytest.raises(MapOutsideProjectError), open_map(path, inside=tmp_path / "elsewhere"):
        pass
