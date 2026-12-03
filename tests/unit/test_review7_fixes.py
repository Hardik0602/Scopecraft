"""Fixes after the seventh M9 security review (`fd2be30..5b88dac`, 2026-12-03).

1. A folder swapped for a link during the folder walk is reported as
   `redaction_map_outside_project` (macOS gives ENOTDIR there, not ELOOP).
2. Before reading and before writing, the folder handle must still be the folder the
   map's path names; a folder moved out of the project is refused.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from redaction_fixture import make_project
from scopecraft.redaction import mapping as mapping_module
from scopecraft.redaction.engine import RedactionBlocked, redact_for_cloud

BODY: dict[str, Any] = {"messages": [{"role": "user", "content": "Fix x_acme_widget_order"}]}


def _project(tmp_path: Path) -> tuple[Path, Path, Any]:
    effective = make_project(tmp_path, redactionMapPath="./.scopecraft/maps/acme.map.json")
    root = effective.project.root
    assert root is not None
    (root / ".scopecraft" / "maps").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    return root, outside, effective


def test_a_swap_during_the_folder_walk_gets_the_outside_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, outside, effective = _project(tmp_path)
    real_mkdir = os.mkdir

    def mkdir(name: Any, mode: int = 0o777, *, dir_fd: int | None = None) -> None:
        if name == "maps" and dir_fd is not None:  # inside the walk, after every path check
            maps = root / ".scopecraft" / "maps"
            maps.rename(root / ".scopecraft" / "maps-old")
            maps.symlink_to(outside, target_is_directory=True)
        real_mkdir(name, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "mkdir", mkdir)
    with pytest.raises(RedactionBlocked) as exc:
        redact_for_cloud(BODY, effective)
    assert exc.value.reason == "redaction_map_outside_project"
    assert list(outside.iterdir()) == []


def test_a_folder_moved_out_while_the_map_is_open_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, outside, effective = _project(tmp_path)
    original = mapping_module._require_inside
    calls: list[int] = []

    def checked_then_moved(path: Path, inside: Path | None) -> None:
        original(path, inside)
        calls.append(1)
        if len(calls) == 3:  # the pre-write path check passes, then the folder moves out
            (root / ".scopecraft" / "maps").rename(outside / "maps")

    monkeypatch.setattr(mapping_module, "_require_inside", checked_then_moved)
    with pytest.raises(RedactionBlocked) as exc:
        redact_for_cloud(BODY, effective)
    assert exc.value.reason == "redaction_map_outside_project"
    assert not (outside / "maps" / "acme.map.json").exists()  # the handle was not followed


def test_a_folder_moved_out_before_the_read_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, outside, effective = _project(tmp_path)
    original = mapping_module._require_inside
    calls: list[int] = []

    def checked_then_moved(path: Path, inside: Path | None) -> None:
        original(path, inside)
        calls.append(1)
        if len(calls) == 2:  # after the lock, before the read
            (root / ".scopecraft" / "maps").rename(outside / "maps")

    monkeypatch.setattr(mapping_module, "_require_inside", checked_then_moved)
    with pytest.raises(RedactionBlocked) as exc:
        redact_for_cloud(BODY, effective)
    assert exc.value.reason == "redaction_map_outside_project"
    assert not (outside / "maps" / "acme.map.json").exists()


def test_a_normal_request_still_saves_the_map(tmp_path: Path) -> None:
    root, outside, effective = _project(tmp_path)
    redact_for_cloud(BODY, effective)
    assert (root / ".scopecraft" / "maps" / "acme.map.json").is_file()
    assert list(outside.iterdir()) == []
