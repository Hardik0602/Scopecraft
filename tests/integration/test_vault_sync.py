"""End-to-end vault sync against the local fixture docs repo (synthetic data, no network)."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from docs_fixture import MISSING_REPO_URL, DocsRepo, link, use_fixture_repo
from scopecraft.config.models import GlobalConfig
from scopecraft.vault import sync as sync_module
from scopecraft.vault.convert import read_front_matter, render_note
from scopecraft.vault.index import SearchIndexError, locate
from scopecraft.vault.layout import VaultError
from scopecraft.vault.search import search
from scopecraft.vault.sync import SyncSummary, sync_vault

T0 = datetime(2026, 11, 24, 10, 0, 0, tzinfo=UTC)

Snapshot = dict[str, tuple[bytes, int]]


class Clock:
    """A controllable clock: each call returns the current value."""

    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now

    def tick(self, hours: int = 1) -> None:
        self.now += timedelta(hours=hours)


@pytest.fixture
def clock() -> Clock:
    return Clock()


def make_config(tmp_path: Path, **docs: Any) -> GlobalConfig:
    data: dict[str, Any] = {
        "instance": {"release": docs.pop("release", "brazil")},
        "docs": {
            "clonePath": str(tmp_path / "cache"),
            "vaultPath": str(tmp_path / "vault"),
            "includeNowSdkExplain": False,
            **docs,
        },
    }
    if "mindmap" in data["docs"]:
        data["mindmap"] = {"outputDir": data["docs"].pop("mindmap")}
    if "search" in data["docs"]:
        data["search"] = data["docs"].pop("search")
    return GlobalConfig.model_validate(data)


def snapshot(root: Path, *, skip: tuple[str, ...] = ()) -> Snapshot:
    """Every file under `root` with its bytes and mtime (symlinks recorded, not followed)."""
    result: Snapshot = {}
    if not root.exists():
        return result
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            path = Path(dirpath) / name
            rel = path.relative_to(root).as_posix()
            if rel in skip:
                continue
            stat = path.lstat()
            data = path.readlink().as_posix().encode() if path.is_symlink() else path.read_bytes()
            result[rel] = (data, stat.st_mtime_ns)
    return result


def run(config: GlobalConfig, clock: Clock) -> SyncSummary:
    return sync_vault(config, clock=clock)


def note(vault: Path, rel: str, release: str = "brazil") -> str:
    return (vault / release / rel).read_text(encoding="utf-8")


def relative_links(text: str) -> Iterator[str]:
    for match in re.finditer(r"\]\(([^)\s]+)\)", text):
        if not match.group(1).startswith("https://"):
            yield match.group(1)


# --- first sync ------------------------------------------------------------------


def test_first_sync(docs_repo: DocsRepo, tmp_path: Path, clock: Clock) -> None:
    summary = run(make_config(tmp_path), clock)
    vault = tmp_path / "vault"
    assert (summary.added, summary.updated, summary.removed, summary.unchanged) == (3, 0, 0, 0)
    assert summary.skipped_empty == ["build/blank.md", "build/empty.md"]
    assert summary.skipped_unreadable == ["build/latin1.md"]
    assert summary.ignored == 2  # the PNG and .DS_Store
    assert (summary.links_converted, summary.links_left) == (2, 2)

    files = set(snapshot(vault / "brazil"))
    assert files == {
        "api-reference/glide-record.md",
        "build/business-rules.md",
        "better-together/acme-widget-overview.md",
        "llms.txt",
        "README.md",
        ".sync-manifest.json",
    }
    assert not (vault / ".scopecraft-staging").exists()
    assert not (vault / "brazil" / "legal").exists()

    text = note(vault, "api-reference/glide-record.md")
    meta = read_front_matter(text)
    assert meta == {
        "release": "brazil",
        "source_repo": "ServiceNow/ServiceNowDocs",
        "source_path": "markdown/api-reference/glide-record.md",
        "source_commit": summary.commit,
        "synced_at": "2026-11-24T10:00:00Z",
        "tags": ["servicenow-docs", "brazil"],
    }
    upstream = (docs_repo.root / "markdown/api-reference/glide-record.md").read_text()
    assert text.endswith(
        upstream.replace(
            link("brazil", "build/business-rules.md", "when"), "../build/business-rules.md#when"
        )
    )

    rules = note(vault, "build/business-rules.md")
    assert "](../api-reference/glide-record.md)" in rules
    assert link("australia", "api-reference/glide-record.md") in rules  # D-b
    assert link("brazil", "api-reference/gone.md") in rules  # missing target

    manifest = json.loads((vault / "brazil" / ".sync-manifest.json").read_text())
    assert manifest["commit"] == summary.commit
    assert manifest["counts"]["notes"] == 3
    assert manifest["skippedEmpty"] == ["build/blank.md", "build/empty.md"]
    assert (vault / "brazil" / "llms.txt").read_text() == "# ServiceNow docs (synthetic)\n"


def test_converted_links_resolve_to_existing_notes(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock
) -> None:
    run(make_config(tmp_path), clock)
    release = tmp_path / "vault" / "brazil"
    checked = 0
    for path in release.rglob("*.md"):
        for target in relative_links(path.read_text()):
            file_part = target.partition("#")[0]
            assert (path.parent / file_part).resolve().is_file(), (path, target)
            checked += 1
    assert checked == 2


# --- re-sync, change, delete -----------------------------------------------------


def test_noop_resync_changes_no_note(docs_repo: DocsRepo, tmp_path: Path, clock: Clock) -> None:
    config = make_config(tmp_path)
    run(config, clock)
    vault = tmp_path / "vault"
    before = snapshot(vault, skip=("brazil/.sync-manifest.json",))
    manifest_before = json.loads((vault / "brazil/.sync-manifest.json").read_text())

    clock.tick()
    summary = run(config, clock)
    assert (summary.added, summary.updated, summary.removed, summary.unchanged) == (0, 0, 0, 3)
    assert snapshot(vault, skip=("brazil/.sync-manifest.json",)) == before
    manifest_after = json.loads((vault / "brazil/.sync-manifest.json").read_text())
    assert manifest_after["checkedAt"] == "2026-11-24T11:00:00Z"
    assert manifest_after["syncedAt"] == manifest_before["syncedAt"] == "2026-11-24T10:00:00Z"
    assert manifest_after["notes"] == manifest_before["notes"]


def test_upstream_change_rewrites_only_that_note(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock
) -> None:
    config = make_config(tmp_path)
    first = run(config, clock)
    vault = tmp_path / "vault"
    before = snapshot(vault / "brazil")

    docs_repo.write("markdown/build/business-rules.md", "# Business rules\n\nRewritten.\n")
    new_commit = docs_repo.commit("edit")
    clock.tick()
    summary = run(config, clock)
    assert (summary.added, summary.updated, summary.removed, summary.unchanged) == (0, 1, 0, 2)
    after = snapshot(vault / "brazil")
    changed = {rel for rel in after if after[rel] != before.get(rel)}
    assert changed == {"build/business-rules.md", ".sync-manifest.json"}
    meta = read_front_matter(note(vault, "build/business-rules.md"))
    assert meta is not None
    assert meta["source_commit"] == new_commit
    assert meta["synced_at"] == "2026-11-24T11:00:00Z"
    untouched = read_front_matter(note(vault, "api-reference/glide-record.md"))
    assert untouched is not None
    assert untouched["source_commit"] == first.commit
    assert note(vault, "build/business-rules.md").endswith("Rewritten.\n")


def test_deleted_upstream_file_removed_and_links_revert(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock
) -> None:
    config = make_config(tmp_path)
    run(config, clock)
    docs_repo.delete("markdown/api-reference/glide-record.md")
    docs_repo.delete("markdown/better-together/acme-widget-overview.md")
    docs_repo.commit("delete")
    clock.tick()
    summary = run(config, clock)
    vault = tmp_path / "vault"
    assert summary.removed == 2
    assert summary.updated == 1  # business-rules: its link to glide-record is absolute again
    assert not (vault / "brazil/api-reference").exists()  # empty folder pruned
    assert not (vault / "brazil/better-together").exists()
    assert link("brazil", "api-reference/glide-record.md") in note(vault, "build/business-rules.md")


def test_new_link_target_converts_existing_note(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock
) -> None:
    config = make_config(tmp_path)
    run(config, clock)
    docs_repo.write("markdown/api-reference/gone.md", "# Back again\n")
    docs_repo.commit("add")
    summary = run(config, clock)
    assert (summary.added, summary.updated) == (1, 1)
    assert "](../api-reference/gone.md)" in note(tmp_path / "vault", "build/business-rules.md")


def test_file_becoming_empty_is_removed_and_recorded(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock
) -> None:
    config = make_config(tmp_path)
    run(config, clock)
    docs_repo.write("markdown/better-together/acme-widget-overview.md", "")
    docs_repo.commit("empty")
    summary = run(config, clock)
    assert summary.removed == 1
    assert "better-together/acme-widget-overview.md" in summary.skipped_empty


def test_keep_empty_files_when_configured(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock
) -> None:
    summary = run(make_config(tmp_path, skipEmptyFiles=False), clock)
    assert summary.added == 5
    assert summary.skipped_empty == []
    assert note(tmp_path / "vault", "build/empty.md").endswith("---\n")


# --- docs.exclude ----------------------------------------------------------------


def test_exclude_removes_notes_and_restores_them(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock
) -> None:
    vault = tmp_path / "vault"
    run(make_config(tmp_path), clock)
    assert (vault / "brazil/better-together/acme-widget-overview.md").is_file()

    summary = run(make_config(tmp_path, exclude=["better-together/**"]), clock)
    assert (summary.removed, summary.excluded) == (1, 1)
    assert not (vault / "brazil/better-together").exists()

    summary = run(make_config(tmp_path), clock)
    assert summary.added == 1
    assert (vault / "brazil/better-together/acme-widget-overview.md").is_file()


def test_excluded_link_target_is_not_converted(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock
) -> None:
    run(make_config(tmp_path, exclude=["build/**"]), clock)
    text = note(tmp_path / "vault", "api-reference/glide-record.md")
    assert link("brazil", "build/business-rules.md", "when") in text


# --- release change --------------------------------------------------------------


def test_release_change_builds_new_folder_and_keeps_old(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock
) -> None:
    docs_repo.checkout("zurich", new=True)
    docs_repo.write("markdown/api-reference/zurich-only.md", "# Zurich\n")
    docs_repo.delete("markdown/build/business-rules.md")
    docs_repo.commit("zurich")

    run(make_config(tmp_path), clock)
    vault = tmp_path / "vault"
    brazil_before = snapshot(vault / "brazil")

    summary = run(make_config(tmp_path, release="zurich"), clock)
    assert summary.branch == "zurich"
    assert (vault / "zurich/api-reference/zurich-only.md").is_file()
    assert not (vault / "zurich/build/business-rules.md").exists()
    meta = read_front_matter(note(vault, "api-reference/zurich-only.md", "zurich"))
    assert meta is not None and meta["tags"] == ["servicenow-docs", "zurich"]
    assert snapshot(vault / "brazil") == brazil_before
    assert (tmp_path / "cache/brazil/.git").is_dir()
    assert (tmp_path / "cache/zurich/.git").is_dir()


def test_branch_map_selects_branch(docs_repo: DocsRepo, tmp_path: Path, clock: Clock) -> None:
    docs_repo.checkout("brazil-v2", new=True)
    docs_repo.commit("v2")
    summary = run(make_config(tmp_path, branchMap={"brazil": "brazil-v2"}), clock)
    assert summary.branch == "brazil-v2"
    assert (tmp_path / "vault/brazil/README.md").is_file()


# --- protected folders -----------------------------------------------------------


def _seed_protected(tmp_path: Path) -> list[Path]:
    vault = tmp_path / "vault"
    files = {
        vault / "custom/acme-widget-notes.md": "# My notes on x_acme_widget\n",
        vault / "projects/Acme Widgets/mindmap.canvas": '{"nodes": []}',
        vault / ".obsidian/app.json": "{}",
        tmp_path / "maps/projects/Globex/mindmap.canvas": '{"nodes": []}',
    }
    for path, text in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return [vault / "custom", vault / "projects", vault / ".obsidian", tmp_path / "maps"]


def test_protected_folders_never_touched(docs_repo: DocsRepo, tmp_path: Path, clock: Clock) -> None:
    roots = _seed_protected(tmp_path)
    before = {root: snapshot(root) for root in roots}
    config = make_config(tmp_path, mindmap=str(tmp_path / "maps"))
    run(config, clock)
    docs_repo.write("markdown/build/business-rules.md", "# changed\n")
    docs_repo.delete("markdown/api-reference/glide-record.md")
    docs_repo.commit("change")
    run(config, clock)
    run(make_config(tmp_path, mindmap=str(tmp_path / "maps"), exclude=["**"]), clock)
    assert {root: snapshot(root) for root in roots} == before


def test_tampered_manifest_cannot_delete_outside_release(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock
) -> None:
    roots = _seed_protected(tmp_path)
    before = {root: snapshot(root) for root in roots}
    config = make_config(tmp_path)
    run(config, clock)
    manifest_path = tmp_path / "vault/brazil/.sync-manifest.json"
    data = json.loads(manifest_path.read_text())
    entry = {"hash": "x", "sourceCommit": "x", "syncedAt": "x"}
    data["notes"]["../custom/acme-widget-notes.md"] = entry
    data["notes"]["/etc/hosts"] = entry
    manifest_path.write_text(json.dumps(data))
    summary = run(config, clock)
    assert summary.removed == 0
    assert sum("not removing" in n for n in summary.notices) == 2
    assert {root: snapshot(root) for root in roots} == before


def test_symlinked_folder_in_release_is_refused(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock
) -> None:
    roots = _seed_protected(tmp_path)
    config = make_config(tmp_path)
    run(config, clock)
    build = tmp_path / "vault/brazil/build"
    for child in build.iterdir():
        child.unlink()
    build.rmdir()
    build.symlink_to(tmp_path / "vault/custom")
    before = {root: snapshot(root) for root in roots}
    docs_repo.write("markdown/build/business-rules.md", "# changed\n")
    docs_repo.commit("change")
    with pytest.raises(VaultError, match="outside"):
        run(config, clock)
    assert {root: snapshot(root) for root in roots} == before
    assert not (tmp_path / "vault/.scopecraft-staging").exists()


def test_symlink_in_source_is_ignored(docs_repo: DocsRepo, tmp_path: Path, clock: Clock) -> None:
    secret = tmp_path / "outside.md"
    secret.write_text("outside the repo")
    (docs_repo.root / "markdown/build/linked.md").symlink_to(secret)
    docs_repo.commit("symlink")
    summary = run(make_config(tmp_path), clock)
    assert summary.ignored == 3
    assert not (tmp_path / "vault/brazil/build/linked.md").exists()


# --- failures leave the vault untouched ------------------------------------------


def test_missing_branch_leaves_vault_untouched(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock
) -> None:
    run(make_config(tmp_path), clock)
    before = snapshot(tmp_path / "vault")
    with pytest.raises(VaultError, match=r"'yokohama' not found.*Available branches: brazil"):
        run(make_config(tmp_path, release="yokohama"), clock)
    assert snapshot(tmp_path / "vault") == before


def test_unreachable_repo_leaves_vault_untouched(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock
) -> None:
    run(make_config(tmp_path), clock)
    before = snapshot(tmp_path / "vault")
    with pytest.raises(VaultError, match="The vault was not changed"):
        run(make_config(tmp_path, repo=MISSING_REPO_URL), clock)
    assert snapshot(tmp_path / "vault") == before


def test_failure_while_preparing_leaves_vault_untouched(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_config(tmp_path)
    run(config, clock)
    before = snapshot(tmp_path / "vault")
    docs_repo.write("markdown/build/business-rules.md", "# changed\n")
    docs_repo.write("markdown/build/zz-new.md", "# new\n")
    docs_repo.commit("change")
    calls = {"n": 0}
    real_render = render_note

    def flaky_render(*args: Any) -> str:
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("disk full")
        return real_render(*args)

    monkeypatch.setattr("scopecraft.vault.sync.render_note", flaky_render)
    with pytest.raises(VaultError, match="the vault was not changed"):
        run(config, clock)
    assert snapshot(tmp_path / "vault") == before


def test_interrupted_apply_recovers_on_next_run(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_config(tmp_path)
    calls = {"n": 0}
    real_replace = Path.replace

    def flaky_replace(self: Path, target: Any) -> Path:
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError(28, "No space left on device")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", flaky_replace)
    with pytest.raises(VaultError, match="run `scopecraft vault sync` again"):
        run(config, clock)
    assert not (tmp_path / "vault/brazil/.sync-manifest.json").exists()
    assert not (tmp_path / "vault/.scopecraft-staging").exists()

    monkeypatch.setattr(Path, "replace", real_replace)
    summary = run(config, clock)
    assert summary.notes == 3
    assert summary.added + summary.updated == 3
    again = run(config, clock)
    assert (again.added, again.updated, again.removed) == (0, 0, 0)


# --- manifest problems -----------------------------------------------------------


def test_corrupt_manifest_rebuilds_and_removes_only_owned_notes(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock
) -> None:
    config = make_config(tmp_path)
    run(config, clock)
    release = tmp_path / "vault/brazil"
    (release / ".sync-manifest.json").write_text("{corrupt")
    foreign = release / "build/hand-made.md"
    foreign.write_text("# Someone's note without sync front matter\n")
    docs_repo.delete("markdown/api-reference/glide-record.md")
    docs_repo.commit("delete")
    summary = run(config, clock)
    assert any("not valid JSON" in n for n in summary.notices)
    assert summary.removed == 1
    assert not (release / "api-reference/glide-record.md").exists()
    assert foreign.is_file()
    assert summary.updated == 2  # rewritten because there was no manifest


# --- lock, notices, other repos --------------------------------------------------


def test_lock_held_by_live_process_blocks(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock
) -> None:
    lock = tmp_path / "cache/.scopecraft-sync.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text(f"{os.getpid()}\n")
    with pytest.raises(VaultError, match="another vault sync is running"):
        run(make_config(tmp_path), clock)
    assert lock.is_file()


def test_stale_lock_is_taken_over(docs_repo: DocsRepo, tmp_path: Path, clock: Clock) -> None:
    lock = tmp_path / "cache/.scopecraft-sync.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text("999999999\n")
    summary = run(make_config(tmp_path), clock)
    assert summary.added == 3
    assert not lock.exists()


def test_now_sdk_notice(docs_repo: DocsRepo, tmp_path: Path, clock: Clock) -> None:
    summary = run(make_config(tmp_path, includeNowSdkExplain=True), clock)
    assert any("Now SDK export is not built yet" in n for n in summary.notices)


def test_non_github_repo_leaves_links(
    docs_repo: DocsRepo,
    tmp_path: Path,
    clock: Clock,
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "https://git.acme.example/docs/ServiceNowDocs.git"
    use_fixture_repo(docs_repo.root, isolated_env, monkeypatch, url=url)
    summary = run(make_config(tmp_path, repo=url), clock)
    assert summary.links_converted == 0
    assert any("not a github.com URL" in n for n in summary.notices)
    meta = read_front_matter(note(tmp_path / "vault", "build/business-rules.md"))
    assert meta is not None and meta["source_repo"] == url


def test_upstream_readme_wins(docs_repo: DocsRepo, tmp_path: Path, clock: Clock) -> None:
    docs_repo.write("markdown/README.md", "# Upstream readme\n")
    docs_repo.commit("readme")
    summary = run(make_config(tmp_path), clock)
    assert any("own top-level README.md" in n for n in summary.notices)
    assert note(tmp_path / "vault", "README.md").endswith("# Upstream readme\n")


# --- search index (guide 7.1 step 8) ------------------------------------------------


def found(config: GlobalConfig, query: str) -> list[str]:
    return [hit.path for hit in search(config, query, k=10).hits]


def test_first_sync_builds_the_search_index(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock
) -> None:
    config = make_config(tmp_path)
    summary = run(config, clock)
    assert summary.index_error == ""
    assert summary.index is not None
    assert summary.index.rebuilt
    assert summary.index.docs_notes == 3
    assert summary.index.index_path == tmp_path / "home/.scopecraft/index/brazil.sqlite"
    assert found(config, "incident") == ["brazil/api-reference/glide-record.md"]
    # A note with only a title is found by it (business-rules mentions x_acme_widget too).
    assert found(config, "Acme widgets")[0] == "brazil/better-together/acme-widget-overview.md"
    assert found(config, "legal") == []  # legal/ is not synced, so not indexed


def test_noop_resync_leaves_the_index_alone(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock
) -> None:
    config = make_config(tmp_path)
    run(config, clock)
    index_file = locate(config).index_path
    before = index_file.read_bytes()
    clock.tick()
    summary = run(config, clock)
    assert summary.index is not None
    assert (summary.index.added, summary.index.updated, summary.index.removed) == (0, 0, 0)
    assert not summary.index.rebuilt
    assert found(config, "incident") == ["brazil/api-reference/glide-record.md"]
    assert len(index_file.read_bytes()) == len(before)


def test_upstream_change_updates_only_that_note_in_the_index(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock
) -> None:
    config = make_config(tmp_path)
    run(config, clock)
    docs_repo.write("markdown/build/business-rules.md", "# Business rules\n\nA dugong rule.\n")
    docs_repo.commit("edit")
    clock.tick()
    summary = run(config, clock)
    assert summary.index is not None
    assert not summary.index.rebuilt
    assert (summary.index.added, summary.index.updated, summary.index.removed) == (0, 1, 0)
    assert found(config, "dugong") == ["brazil/build/business-rules.md"]
    assert found(config, "x_acme_widget") == []


def test_deleted_upstream_file_leaves_the_index(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock
) -> None:
    config = make_config(tmp_path)
    run(config, clock)
    docs_repo.delete("markdown/api-reference/glide-record.md")
    docs_repo.commit("delete")
    clock.tick()
    summary = run(config, clock)
    assert summary.index is not None
    assert (summary.index.removed, summary.index.updated) == (1, 1)
    assert found(config, "incident") == []


def test_release_change_builds_a_separate_index(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock
) -> None:
    docs_repo.checkout("zurich", new=True)
    docs_repo.write("markdown/api-reference/zurich-only.md", "# Zurich quokka\n")
    docs_repo.commit("zurich")
    brazil = make_config(tmp_path)
    zurich = make_config(tmp_path, release="zurich")
    run(brazil, clock)
    summary = run(zurich, clock)
    assert summary.index is not None and summary.index.rebuilt
    assert locate(brazil).index_path.is_file()
    assert locate(zurich).index_path.is_file()
    assert found(zurich, "quokka") == ["zurich/api-reference/zurich-only.md"]
    assert found(brazil, "quokka") == []
    assert all(path.startswith("zurich/") for path in found(zurich, "GlideRecord incident"))


def test_index_failure_leaves_the_vault_synced(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_config(tmp_path)

    def broken(*_args: object, **_kwargs: object) -> None:
        raise SearchIndexError("the disk is full")

    monkeypatch.setattr(sync_module, "update_docs_index", broken)
    summary = run(config, clock)
    assert summary.index is None
    assert summary.index_error == "the disk is full"
    assert summary.added == 3
    assert (tmp_path / "vault/brazil/.sync-manifest.json").is_file()
    assert (tmp_path / "vault/brazil/build/business-rules.md").is_file()


def test_the_next_sync_catches_a_stale_index_up(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = make_config(tmp_path)
    run(config, clock)
    docs_repo.write("markdown/build/business-rules.md", "# Business rules\n\nA dugong rule.\n")
    docs_repo.commit("edit")

    def broken(*_args: object, **_kwargs: object) -> None:
        raise SearchIndexError("the disk is full")

    with monkeypatch.context() as patch:
        patch.setattr(sync_module, "update_docs_index", broken)
        assert run(config, clock).index_error == "the disk is full"
    assert found(config, "dugong") == []

    summary = run(config, clock)  # no upstream change, but the index is behind the vault
    assert summary.updated == 0
    assert summary.index is not None
    assert summary.index.updated == 1
    assert found(config, "dugong") == ["brazil/build/business-rules.md"]


def test_index_inside_the_vault_is_refused_before_any_work(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock
) -> None:
    config = make_config(tmp_path, search={"indexPath": str(tmp_path / "vault" / ".index")})
    with pytest.raises(VaultError, match=r"is inside the vault .*The vault was not changed"):
        run(config, clock)
    assert not (tmp_path / "vault").exists()
    assert not (tmp_path / "cache").exists()


# --- clone growth (M9 step 8) -----------------------------------------------------------


def _git_out(clone: Path, *args: str) -> str:
    import subprocess

    return subprocess.run(
        ["git", "-C", str(clone), *args], capture_output=True, text=True, check=False
    ).stdout


def _has_object(clone: Path, sha: str) -> bool:
    import subprocess

    probe = subprocess.run(["git", "-C", str(clone), "cat-file", "-e", sha], check=False)
    return probe.returncode == 0


def test_an_upstream_change_leaves_only_the_new_commit_in_the_clone(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock
) -> None:
    """Without the prune, every republish kept the previous commit's files in the clone
    (about 90 MB each for the real docs)."""
    config = make_config(tmp_path)
    first = run(config, clock)
    clone = tmp_path / "cache" / "brazil"
    docs_repo.write("markdown/build/business-rules.md", "# Business rules\n\nRewritten.\n")
    second_commit = docs_repo.commit("edit")
    clock.tick()
    vault_before_prune_check = snapshot(tmp_path / "vault" / "brazil")
    summary = run(config, clock)
    assert summary.commit == second_commit and summary.notices == []
    assert not _has_object(clone, first.commit)  # the old commit is gone
    assert _has_object(clone, second_commit)
    assert (clone / ".git" / "shallow").read_text().split() == [second_commit]
    assert _git_out(clone, "for-each-ref", "--format=%(refname)", "refs/remotes") == ""
    assert _git_out(clone, "status", "--porcelain") == ""  # working tree intact
    assert note(tmp_path / "vault", "build/business-rules.md").endswith("Rewritten.\n")
    assert snapshot(tmp_path / "vault" / "brazil") != vault_before_prune_check
    # A sync with nothing new does not prune (or rewrite) anything.
    clock.tick()
    again = run(config, clock)
    assert again.commit == second_commit and _has_object(clone, second_commit)


def test_a_failed_prune_is_a_notice_not_a_failed_sync(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scopecraft.vault.gitops import GitError

    config = make_config(tmp_path)
    run(config, clock)
    docs_repo.write("markdown/build/business-rules.md", "# Business rules\n\nRewritten.\n")
    docs_repo.commit("edit")

    def broken(_clone: Path) -> None:
        raise GitError("git gc failed (exit 128): disk full")

    monkeypatch.setattr(sync_module, "prune_old_commits", broken)
    clock.tick()
    summary = run(config, clock)
    assert summary.updated == 1
    assert any("the docs clone kept its previous commit" in n for n in summary.notices)
    assert note(tmp_path / "vault", "build/business-rules.md").endswith("Rewritten.\n")


def test_a_clone_grown_by_an_earlier_version_is_pruned_on_the_next_sync(
    docs_repo: DocsRepo, tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Clones synced before M9 hold several commits; the next sync shrinks them even
    when upstream has not changed."""
    config = make_config(tmp_path)
    first = run(config, clock)
    docs_repo.write("markdown/build/business-rules.md", "# Business rules\n\nRewritten.\n")
    docs_repo.commit("edit")
    # Undo only this patch: monkeypatch.undo() would also undo the shared isolation
    # (fake HOME, the docs URL routed to the fixture repo) and reach the real ones.
    with monkeypatch.context() as patch:
        patch.setattr(sync_module, "prune_old_commits", lambda _clone: None)  # old version
        clock.tick()
        run(config, clock)
    clone = tmp_path / "cache" / "brazil"
    assert _has_object(clone, first.commit)
    clock.tick()
    run(config, clock)  # no upstream change this time
    assert not _has_object(clone, first.commit)
    assert len((clone / ".git" / "shallow").read_text().split()) == 1
