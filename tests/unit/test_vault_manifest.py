"""Tests for the sync manifest: round trip, atomic write and corrupt files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scopecraft.util.fsutil import write_atomic
from scopecraft.vault.manifest import (
    MANIFEST_VERSION,
    Manifest,
    ManifestError,
    NoteEntry,
    load_manifest,
    write_manifest,
)

COMMIT = "a1a1a1a1b2b2b2b2c3c3c3c3d4d4d4d4e5e5e5e5"


def _manifest() -> Manifest:
    return Manifest(
        release="brazil",
        branch="brazil",
        repo="https://github.com/ServiceNow/ServiceNowDocs.git",
        commit=COMMIT,
        synced_at="2026-11-24T10:00:00Z",
        checked_at="2026-11-24T11:00:00Z",
        notes={
            "b.md": NoteEntry("h2", COMMIT, "2026-11-24T10:00:00Z"),
            "a/x.md": NoteEntry("h1", COMMIT, "2026-11-20T10:00:00Z"),
        },
        skipped_empty=["z-empty.md", "a-empty.md"],
        skipped_unreadable=["bad.md"],
        excluded=3,
        links_converted=7,
        links_left=2,
    )


def test_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "brazil" / ".sync-manifest.json"
    write_manifest(path, _manifest())
    loaded = load_manifest(path)
    assert loaded is not None
    expected = _manifest()
    expected.skipped_empty.sort()
    assert loaded == expected


def test_output_is_sorted_and_deterministic(tmp_path: Path) -> None:
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    write_manifest(a, _manifest())
    write_manifest(b, _manifest())
    assert a.read_bytes() == b.read_bytes()
    data = json.loads(a.read_text())
    assert list(data["notes"]) == ["a/x.md", "b.md"]
    assert data["counts"] == {
        "notes": 2,
        "skippedEmpty": 2,
        "skippedUnreadable": 1,
        "excluded": 3,
        "linksConverted": 7,
        "linksLeft": 2,
    }


def test_missing_manifest_is_none(tmp_path: Path) -> None:
    assert load_manifest(tmp_path / "nope.json") is None


def _valid() -> dict[str, Any]:
    return _manifest().to_json()


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(version=MANIFEST_VERSION + 1),
        lambda d: d.pop("commit"),
        lambda d: d.update(notes=[]),
        lambda d: d["notes"].update({"c.md": "not an object"}),
        lambda d: d["notes"]["b.md"].pop("hash"),
        lambda d: d.update(skippedEmpty="x"),
        lambda d: d["counts"].update(excluded=-1),
        lambda d: d["counts"].update(excluded=True),
        lambda d: d.update(counts=[]),
    ],
)
def test_invalid_content_raises(tmp_path: Path, mutate: Any) -> None:
    data = _valid()
    mutate(data)
    path = tmp_path / "m.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ManifestError):
        load_manifest(path)


@pytest.mark.parametrize("text", ["", "{not json", "[]", "null"])
def test_corrupt_file_raises(tmp_path: Path, text: str) -> None:
    path = tmp_path / "m.json"
    path.write_text(text)
    with pytest.raises(ManifestError):
        load_manifest(path)


def test_not_utf8_raises(tmp_path: Path) -> None:
    path = tmp_path / "m.json"
    path.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(ManifestError):
        load_manifest(path)


def test_write_atomic_leaves_old_file_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "out"
    folder.mkdir()
    target = folder / "m.json"
    target.write_text("old")

    def boom(self: Path, other: Path) -> Path:
        raise OSError("disk full")

    monkeypatch.setattr(Path, "replace", boom)
    with pytest.raises(OSError):
        write_atomic(target, b"new")
    assert target.read_text() == "old"
    assert [p.name for p in folder.iterdir()] == ["m.json"]
