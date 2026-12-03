"""Placeholder helpers and the per-project redaction map store."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from scopecraft.redaction.mapping import (
    MAX_PLACEHOLDER_LEN,
    MappingError,
    RedactionMap,
    is_placeholder,
    looks_like_placeholder,
    make_placeholder,
    open_map,
    read_map,
)


def test_placeholder_shapes() -> None:
    assert make_placeholder("TABLE", 1) == "<TABLE_1>"
    assert is_placeholder("<FIELD_12>")
    assert not is_placeholder("<FIELD_0>") and not is_placeholder("<FOO_1>")
    assert looks_like_placeholder("x <FOO_1> y") and not looks_like_placeholder("<table_1>")
    assert len(make_placeholder("SECRET", 999_999_999)) <= MAX_PLACEHOLDER_LEN
    with pytest.raises(MappingError):
        make_placeholder("NOPE", 1)


def test_same_original_same_placeholder_numbered_by_first_appearance() -> None:
    m = RedactionMap()
    assert m.placeholder_for("TABLE", "x_acme_widget") == "<TABLE_1>"
    assert m.placeholder_for("TABLE", "x_acme_widget_order") == "<TABLE_2>"
    assert m.placeholder_for("FIELD", "u_acme_priority") == "<FIELD_1>"
    assert m.placeholder_for("TABLE", "x_acme_widget") == "<TABLE_1>"
    assert m.original_for("<TABLE_2>") == "x_acme_widget_order"
    assert m.original_for("<TABLE_9>") is None
    assert m.counts() == {"TABLE": 2, "FIELD": 1}


def test_secrets_are_never_persisted(tmp_path: Path) -> None:
    m = RedactionMap()
    m.placeholder_for("SECRET", "FAKE-p@ss-001")
    assert not m.dirty
    m.placeholder_for("HOST", "acme-dev.service-now.example")
    path = tmp_path / "map.json"
    with open_map(path, inside=tmp_path.resolve()) as opened:
        opened.placeholder_for("SECRET", "FAKE-p@ss-001")
        opened.placeholder_for("HOST", "acme-dev.service-now.example")
    raw = path.read_text()
    assert "FAKE-p@ss-001" not in raw and "SECRET" not in raw
    again = read_map(path)
    assert again.original_for("<HOST_1>") == "acme-dev.service-now.example"
    assert again.original_for("<SECRET_1>") is None
    # Secret numbering restarts each request.
    assert again.placeholder_for("SECRET", "other-fake") == "<SECRET_1>"


def test_map_file_is_private(tmp_path: Path) -> None:
    path = tmp_path / ".scopecraft" / "redaction.map.json"
    with open_map(path, inside=tmp_path.resolve()) as m:
        m.placeholder_for("TERM", "Acme Widgets")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE((path.parent / "redaction.map.json.lock").stat().st_mode) == 0o600


def test_open_map_persists_across_opens(tmp_path: Path) -> None:
    path = tmp_path / "map.json"
    with open_map(path, inside=tmp_path.resolve()) as m:
        assert m.placeholder_for("TERM", "Acme Widgets") == "<TERM_1>"
    with open_map(path, inside=tmp_path.resolve()) as m:
        assert m.placeholder_for("TERM", "Project Bluebird") == "<TERM_2>"
        assert m.placeholder_for("TERM", "Acme Widgets") == "<TERM_1>"


def test_open_map_saves_nothing_when_the_body_fails(tmp_path: Path) -> None:
    path = tmp_path / "map.json"
    with pytest.raises(RuntimeError), open_map(path, inside=tmp_path.resolve()) as m:
        m.placeholder_for("TERM", "Acme Widgets")
        raise RuntimeError("blocked")
    assert not path.exists()


def test_missing_map_is_empty(tmp_path: Path) -> None:
    assert read_map(tmp_path / "none.json").counts() == {}


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        "[]",
        json.dumps({"version": 2, "counters": {}, "entries": {}}),
        json.dumps({"version": 1, "counters": {}, "entries": {}, "extra": 1}),
        json.dumps({"version": 1, "counters": {"TABLE": 1}, "entries": {"a": "<TABLE_2>"}}),
        json.dumps(
            {
                "version": 1,
                "counters": {"TABLE": 2},
                "entries": {"a": "<TABLE_1>", "b": "<TABLE_1>"},
            }
        ),
        json.dumps({"version": 1, "counters": {"SECRET": 1}, "entries": {}}),
        json.dumps({"version": 1, "counters": {"TABLE": 1}, "entries": {"a": "TABLE_1"}}),
        json.dumps({"version": 1, "counters": {"TABLE": True}, "entries": {}}),
    ],
)
def test_corrupt_map_blocks_and_is_not_overwritten(tmp_path: Path, content: str) -> None:
    path = tmp_path / "map.json"
    path.write_text(content)
    with pytest.raises(MappingError) as exc, open_map(path, inside=tmp_path.resolve()) as m:
        m.placeholder_for("TERM", "Acme Widgets")
    assert path.read_text() == content
    assert "Acme" not in str(exc.value)


def test_unwritable_map_raises(tmp_path: Path) -> None:
    folder = tmp_path / "ro"
    folder.mkdir()
    path = folder / "map.json"
    with open_map(path, inside=tmp_path.resolve()):
        pass  # creates the lock file while writable
    folder.chmod(0o500)
    try:
        with pytest.raises(MappingError), open_map(path, inside=tmp_path.resolve()) as m:
            m.placeholder_for("TERM", "Acme Widgets")
    finally:
        folder.chmod(0o700)
