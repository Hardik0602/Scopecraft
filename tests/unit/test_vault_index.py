"""Tests for building and updating the search index (synthetic vault, no network)."""

from __future__ import annotations

import os
import sqlite3
import stat
from pathlib import Path

import pytest

from scopecraft.vault import index as index_module
from scopecraft.vault.chunk import ParsedNote, parse_note
from scopecraft.vault.index import (
    INDEX_SCHEMA_VERSION,
    SearchIndexError,
    identity_mismatch,
    locate,
    read_index_info,
    rebuild_index,
    update_docs_index,
)
from scopecraft.vault.search import search
from vault_notes import (
    DOCS,
    make_config,
    seed_vault,
    touch_later,
    write_custom,
    write_doc,
)

Snapshot = dict[str, tuple[bytes, int]]


def snapshot(root: Path) -> Snapshot:
    """Every file under `root` with its bytes and mtime (symlinks recorded, not followed)."""
    result: Snapshot = {}
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            path = Path(dirpath) / name
            data = path.readlink().as_posix().encode() if path.is_symlink() else path.read_bytes()
            result[path.relative_to(root).as_posix()] = (data, path.lstat().st_mtime_ns)
    return result


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    root = tmp_path / "vault"
    seed_vault(root)
    return root


def paths_found(tmp_path: Path, query: str) -> list[str]:
    """Paths of up to 10 hits for `query` with the default test config."""
    return [hit.path for hit in search(make_config(tmp_path), query, k=10).hits]


# --- location --------------------------------------------------------------------------


def test_locate_defaults_to_instance_release(tmp_path: Path) -> None:
    loc = locate(make_config(tmp_path))
    assert loc.release == "brazil"
    assert loc.index_path == tmp_path / "index" / "brazil.sqlite"
    assert loc.release_dir == tmp_path / "vault" / "brazil"
    assert loc.custom_dir == tmp_path / "vault" / "custom"
    assert loc.repo_slug == "ServiceNow/ServiceNowDocs"
    assert locate(make_config(tmp_path), "zurich").index_path.name == "zurich.sqlite"


def test_locate_rejects_bad_release_names(tmp_path: Path) -> None:
    for name in ("../brazil", "Brazil", "a/b", ""):
        with pytest.raises(SearchIndexError, match="release must be lowercase"):
            locate(make_config(tmp_path), name)


@pytest.mark.parametrize("inside", ["vault", "vault/.index", "cache", "cache/index"])
def test_index_must_not_be_inside_vault_or_clone(tmp_path: Path, inside: str) -> None:
    config = make_config(tmp_path, search={"indexPath": str(tmp_path / inside)})
    with pytest.raises(SearchIndexError, match=r"search.indexPath .* is inside"):
        locate(config)


def test_non_github_repo_uses_the_url_as_owner(tmp_path: Path) -> None:
    config = make_config(tmp_path, docs={"repo": "https://git.acme.example/docs.git"})
    assert locate(config).repo_slug == "https://git.acme.example/docs.git"


# --- full build ------------------------------------------------------------------------


def test_rebuild_indexes_synced_docs_and_custom_notes(tmp_path: Path, vault: Path) -> None:
    summary = rebuild_index(make_config(tmp_path))
    assert summary.rebuilt
    assert summary.docs_notes == len(DOCS) == summary.added
    assert summary.custom_notes == 4
    assert summary.chunks >= summary.docs_notes + summary.custom_notes
    assert summary.not_synced == ["brazil/build/handmade.md", "brazil/build/other-repo.md"]
    assert summary.unreadable == ["brazil/build/latin1.md"]
    assert summary.symlinks == 1
    assert summary.custom_other_release == 1
    assert summary.custom_bad_release == ["custom/bad-release.md"]
    assert summary.excluded == 0
    assert summary.size_bytes == summary.index_path.stat().st_size > 0


def test_rebuild_never_writes_to_the_vault(tmp_path: Path, vault: Path) -> None:
    before = snapshot(vault)
    config = make_config(tmp_path)
    rebuild_index(config)
    write_doc(vault, "build/new.md", "# New\n\nText.\n")
    after_write = snapshot(vault)
    update_docs_index(config)
    rebuild_index(config)
    assert snapshot(vault) == after_write
    assert {k: v for k, v in after_write.items() if k != "brazil/build/new.md"} == before


def test_index_file_is_private_and_leaves_no_temp_files(tmp_path: Path, vault: Path) -> None:
    summary = rebuild_index(make_config(tmp_path))
    assert stat.S_IMODE(summary.index_path.stat().st_mode) == 0o600
    assert sorted(p.name for p in (tmp_path / "index").iterdir()) == [
        ".brazil.sqlite.lock",
        "brazil.sqlite",
    ]


def test_excluded_notes_are_left_out(tmp_path: Path, vault: Path) -> None:
    config = make_config(tmp_path, docs={"exclude": ["better-together/**"]})
    summary = rebuild_index(config)
    assert summary.excluded == 1
    assert summary.docs_notes == len(DOCS) - 1
    assert search(config, "quokka").hits == ()


def test_rebuild_without_release_folder_fails_cleanly(tmp_path: Path) -> None:
    with pytest.raises(SearchIndexError, match="no synced notes for release brazil"):
        rebuild_index(make_config(tmp_path))
    assert not (tmp_path / "index" / "brazil.sqlite").exists()


def test_failed_rebuild_keeps_the_previous_index(
    tmp_path: Path, vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_config(tmp_path)
    rebuild_index(config)

    def broken(*_args: object) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(index_module, "_index_custom", broken)
    with pytest.raises(SearchIndexError, match="the previous index, if any, was kept"):
        rebuild_index(config)
    assert search(config, "getXMLAnswer").hits
    assert sorted(p.name for p in (tmp_path / "index").iterdir()) == [
        ".brazil.sqlite.lock",
        "brazil.sqlite",
    ]


def test_a_second_writer_is_refused(tmp_path: Path, vault: Path) -> None:
    config = make_config(tmp_path)
    loc = locate(config)
    with index_module._write_lock(loc):
        with pytest.raises(SearchIndexError, match="another search index update"):
            rebuild_index(config)
        with pytest.raises(SearchIndexError, match="another search index update"):
            update_docs_index(config)
    rebuild_index(config)  # the lock is released afterwards


def test_custom_notes_folder_may_be_missing(tmp_path: Path) -> None:
    write_doc(tmp_path / "vault", "a.md", "# A\n\nText.\n")
    summary = rebuild_index(make_config(tmp_path))
    assert (summary.docs_notes, summary.custom_notes) == (1, 0)


def test_custom_dir_setting_is_used(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    write_doc(vault, "a.md", "# A\n\nText.\n")
    write_custom(vault, "mine.md", "# Mine\n\nA quoll note.\n", custom_dir="acme-notes")
    write_custom(vault, "other.md", "# Other\n\nA quoll note.\n", custom_dir="custom")
    config = make_config(tmp_path, docs={"customDir": "acme-notes"})
    rebuild_index(config)
    assert [hit.path for hit in search(config, "quoll").hits] == ["acme-notes/mine.md"]


# --- incremental update --------------------------------------------------------------


def test_update_without_an_index_builds_one(tmp_path: Path, vault: Path) -> None:
    summary = update_docs_index(make_config(tmp_path))
    assert summary.rebuilt
    assert summary.docs_notes == len(DOCS)
    assert summary.notices == ["built a new search index: there was no index yet"]


def test_update_rereads_only_changed_notes(
    tmp_path: Path, vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_config(tmp_path)
    rebuild_index(config)
    changed = write_doc(vault, "build/business-rules.md", "# Business rules\n\nA dugong rule.\n")
    touch_later(changed)
    write_doc(vault, "build/flows.md", "# Flows\n\nA bandicoot flow.\n")
    (vault / "brazil" / "api-reference" / "glide-record-api.md").unlink()

    read: list[str] = []

    def spy(text: str, fallback_title: str) -> ParsedNote:
        read.append(fallback_title)
        return parse_note(text, fallback_title)

    monkeypatch.setattr(index_module, "parse_note", spy)
    summary = update_docs_index(config)
    assert not summary.rebuilt
    assert (summary.added, summary.updated, summary.removed) == (1, 1, 1)
    assert summary.docs_notes == len(DOCS)
    # Changed and new notes, plus files that are never indexed (README, hand-made, other repo).
    assert sorted(read) == ["README", "business-rules", "flows", "handmade", "other-repo"]

    assert paths_found(tmp_path, "dugong") == ["brazil/build/business-rules.md"]
    assert paths_found(tmp_path, "bandicoot") == ["brazil/build/flows.md"]
    assert paths_found(tmp_path, "addQuery") == []


def test_update_with_nothing_changed_changes_nothing(tmp_path: Path, vault: Path) -> None:
    config = make_config(tmp_path)
    first = rebuild_index(config)
    summary = update_docs_index(config)
    assert (summary.added, summary.updated, summary.removed, summary.rebuilt) == (0, 0, 0, False)
    assert (summary.docs_notes, summary.custom_notes, summary.chunks) == (
        first.docs_notes,
        first.custom_notes,
        first.chunks,
    )


def test_update_leaves_custom_notes_to_reindex(tmp_path: Path, vault: Path) -> None:
    config = make_config(tmp_path)
    rebuild_index(config)
    write_custom(vault, "late.md", "# Late\n\nA wallaby note.\n")
    (vault / "custom" / "brazil-only.md").unlink()
    update_docs_index(config)
    assert paths_found(tmp_path, "wallaby") == []
    assert paths_found(tmp_path, "platypus") == ["custom/brazil-only.md"]
    rebuild_index(config)
    assert paths_found(tmp_path, "wallaby") == ["custom/late.md"]
    assert paths_found(tmp_path, "platypus") == []


def test_update_applies_a_new_exclude_pattern(tmp_path: Path, vault: Path) -> None:
    rebuild_index(make_config(tmp_path))
    config = make_config(tmp_path, docs={"exclude": ["better-together/**"]})
    summary = update_docs_index(config)
    assert (summary.removed, summary.excluded, summary.rebuilt) == (1, 1, False)
    assert search(config, "quokka").hits == ()


def test_update_drops_a_note_that_is_no_longer_ours(tmp_path: Path, vault: Path) -> None:
    config = make_config(tmp_path)
    rebuild_index(config)
    note = vault / "brazil" / "build" / "business-rules.md"
    note.write_text("# Business rules\n\nEdited by hand, no front matter.\n", encoding="utf-8")
    touch_later(note)
    summary = update_docs_index(config)
    assert summary.removed == 1
    assert "brazil/build/business-rules.md" in summary.not_synced
    assert paths_found(tmp_path, "async") == []


def test_update_after_settings_change_rebuilds(tmp_path: Path, vault: Path) -> None:
    rebuild_index(make_config(tmp_path))
    config = make_config(tmp_path, docs={"customDir": "acme-notes"})
    summary = update_docs_index(config)
    assert summary.rebuilt
    assert summary.notices == [
        "built a new search index: the existing index was built for other settings (customDir)"
    ]
    assert summary.custom_notes == 0


def test_update_replaces_an_unreadable_index(tmp_path: Path, vault: Path) -> None:
    index_file = tmp_path / "index" / "brazil.sqlite"
    index_file.parent.mkdir()
    index_file.write_bytes(b"not a database")
    summary = update_docs_index(make_config(tmp_path))
    assert summary.rebuilt
    assert summary.notices == ["built a new search index: the existing index could not be read"]
    assert search(make_config(tmp_path), "getXMLAnswer").hits


# --- index info ------------------------------------------------------------------------


def test_read_index_info(tmp_path: Path, vault: Path) -> None:
    config = make_config(tmp_path)
    loc = locate(config)
    assert read_index_info(loc) is None
    rebuild_index(config)
    info = read_index_info(loc)
    assert info is not None
    assert (info.docs_notes, info.custom_notes) == (len(DOCS), 4)
    assert info.meta["schemaVersion"] == str(INDEX_SCHEMA_VERSION)
    assert info.built_at == info.updated_at != ""
    assert identity_mismatch(loc, info) == []
    other = locate(make_config(tmp_path, docs={"customDir": "acme-notes"}))
    assert identity_mismatch(other, info) == ["customDir"]


def test_read_index_info_of_a_broken_file(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    loc = locate(config)
    loc.index_path.parent.mkdir()
    loc.index_path.write_bytes(b"garbage")
    with pytest.raises(SearchIndexError, match="is not readable"):
        read_index_info(loc)
