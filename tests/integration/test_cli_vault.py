"""`scopecraft vault sync` and doctor's vault check, against the fixture docs repo."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from docs_fixture import DocsRepo
from scopecraft.cli import app
from scopecraft.config.models import GlobalConfig
from scopecraft.doctor import Status, check_index, check_vault, run_doctor
from scopecraft.util.timeutil import parse_iso_utc
from scopecraft.vault import sync as sync_module
from scopecraft.vault.index import SearchIndexError

runner = CliRunner()


@pytest.fixture
def config_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(
        "docs:\n"
        f"  clonePath: {tmp_path / 'cache'}\n"
        f"  vaultPath: {tmp_path / 'vault'}\n"
        "  includeNowSdkExplain: false\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("SCOPECRAFT_CONFIG", str(path))
    return path


def _config(tmp_path: Path, **docs: object) -> GlobalConfig:
    return GlobalConfig.model_validate(
        {
            "docs": {
                "clonePath": str(tmp_path / "cache"),
                "vaultPath": str(tmp_path / "vault"),
                **docs,
            }
        }
    )


def test_vault_sync_command(docs_repo: DocsRepo, config_path: Path, tmp_path: Path) -> None:
    result = runner.invoke(app, ["vault", "sync"])
    assert result.exit_code == 0, result.output
    assert "Fetching branch brazil" in result.output
    assert "3 added, 0 updated, 0 removed, 0 unchanged (3 in total)" in result.output
    assert "2 empty, 1 not UTF-8, 0 by docs.exclude, 2 not markdown or symlinks" in result.output
    assert "2 converted to vault links, 2 left as web links" in result.output
    assert str(tmp_path / "vault" / "brazil") in result.output
    assert "Building the search index (there was no index yet) ..." in result.output
    assert "index:   built 3 docs notes, 0 custom notes, 3 sections" in result.output
    assert "note: built a new search index: there was no index yet" in result.output

    again = runner.invoke(app, ["vault", "sync"])
    assert again.exit_code == 0, again.output
    assert "0 added, 0 updated, 0 removed, 3 unchanged" in again.output
    assert "index:   0 added, 0 updated, 0 removed; 3 docs notes, 0 custom notes" in again.output


def test_vault_sync_failure_is_clean(
    docs_repo: DocsRepo, config_path: Path, tmp_path: Path
) -> None:
    config_path.write_text(config_path.read_text() + "instance:\n  release: yokohama\n")
    result = runner.invoke(app, ["vault", "sync"])
    assert result.exit_code == 1
    assert "Vault sync failed" in result.output
    assert "Available branches: brazil" in result.output
    assert "Traceback" not in result.output
    assert not (tmp_path / "vault" / "yokohama").exists()


def test_vault_sync_without_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCOPECRAFT_CONFIG", str(tmp_path / "missing.yaml"))
    result = runner.invoke(app, ["vault", "sync"])
    assert result.exit_code == 1
    assert "file not found" in result.output
    assert "Traceback" not in result.output


def test_vault_help_lists_every_command() -> None:
    result = runner.invoke(app, ["vault", "--help"])
    assert result.exit_code == 0
    for command in ("sync", "reindex", "search"):
        assert command in result.output


def test_vault_sync_exits_1_when_the_index_fails(
    docs_repo: DocsRepo, config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        raise SearchIndexError("the disk is full")

    monkeypatch.setattr(sync_module, "update_docs_index", broken)
    result = runner.invoke(app, ["vault", "sync"])
    assert result.exit_code == 1
    assert "3 added, 0 updated, 0 removed" in result.output
    assert "Search index not updated: the disk is full" in result.output
    assert "The vault is synced. Fix the cause, then run `scopecraft vault reindex`." in (
        result.output
    )
    assert "Traceback" not in result.output


# --- reindex and search ----------------------------------------------------------------


def test_custom_note_is_found_after_reindex_and_gone_after_removal(
    docs_repo: DocsRepo, config_path: Path, tmp_path: Path
) -> None:
    assert runner.invoke(app, ["vault", "sync"]).exit_code == 0
    custom = tmp_path / "vault" / "custom"
    custom.mkdir()
    note = custom / "acme-tips.md"
    note.write_text("# AcmeLink tips\n\nThe numbat checklist for x_acme_widget.\n")

    before = runner.invoke(app, ["vault", "search", "numbat"])
    assert before.exit_code == 0, before.output
    assert "No results in the docs vault for release brazil." in before.output

    rebuilt = runner.invoke(app, ["vault", "reindex"])
    assert rebuilt.exit_code == 0, rebuilt.output
    assert "Rebuilt the search index for release brazil at" in rebuilt.output
    assert "notes:   3 docs, 1 custom" in rebuilt.output

    found = runner.invoke(app, ["vault", "search", "numbat"])
    assert found.exit_code == 0, found.output
    assert (
        "[1] the user's own custom note, NOT official documentation: custom/acme-tips.md"
        in found.output
    )
    assert "AcmeLink tips" in found.output
    assert "(1 result(s) in " in found.output

    note.unlink()
    assert runner.invoke(app, ["vault", "reindex"]).exit_code == 0
    gone = runner.invoke(app, ["vault", "search", "numbat"])
    assert "No results in the docs vault for release brazil." in gone.output


def test_search_prints_what_the_tool_returns(docs_repo: DocsRepo, config_path: Path) -> None:
    assert runner.invoke(app, ["vault", "sync"]).exit_code == 0
    result = runner.invoke(app, ["vault", "search", "How do I query incident with GlideRecord?"])
    assert result.exit_code == 0, result.output
    assert result.output.startswith("Docs vault search, release brazil.")
    assert "[1] official docs: brazil/api-reference/glide-record.md" in result.output
    assert "words searched: query, incident, GlideRecord" in result.output

    one = runner.invoke(app, ["vault", "search", "GlideRecord", "-k", "1"])
    assert "[1] " in one.output and "[2] " not in one.output


def test_search_and_reindex_report_problems_without_tracebacks(
    config_path: Path, tmp_path: Path
) -> None:
    no_index = runner.invoke(app, ["vault", "search", "GlideRecord"])
    assert no_index.exit_code == 1
    assert "Search failed: no search index for release brazil" in no_index.output

    no_vault = runner.invoke(app, ["vault", "reindex"])
    assert no_vault.exit_code == 1
    assert "Reindex failed: no synced notes for release brazil" in no_vault.output

    bad_release = runner.invoke(app, ["vault", "search", "x", "--release", "../brazil"])
    assert bad_release.exit_code == 1
    assert "release must be lowercase" in bad_release.output

    for result in (no_index, no_vault, bad_release):
        assert "Traceback" not in result.output

    too_many = runner.invoke(app, ["vault", "search", "x", "-k", "11"])
    assert too_many.exit_code == 2


def test_reindex_reports_what_it_left_out(
    docs_repo: DocsRepo, config_path: Path, tmp_path: Path
) -> None:
    assert runner.invoke(app, ["vault", "sync"]).exit_code == 0
    vault = tmp_path / "vault"
    (vault / "brazil" / "build" / "mine.md").write_text("# Mine\n\nHand-made.\n")
    (vault / "custom").mkdir()
    (vault / "custom" / "old.md").write_text("---\nrelease: yokohama\n---\n# Old\n")
    (vault / "custom" / "odd.md").write_text("---\nrelease: {a: 1}\n---\n# Odd\n")
    result = runner.invoke(app, ["vault", "reindex"])
    assert result.exit_code == 0, result.output
    assert "left out: 0 by docs.exclude, 1 custom note(s) for another release" in result.output
    assert (
        "note: 1 file(s) in the release folder were not written by the sync, so they are not "
        "indexed as official docs: brazil/build/mine.md"
    ) in result.output
    assert "custom/odd.md" in result.output


def test_search_and_reindex_without_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCOPECRAFT_CONFIG", str(tmp_path / "missing.yaml"))
    for args in (["vault", "reindex"], ["vault", "search", "x"]):
        result = runner.invoke(app, args)
        assert result.exit_code == 1
        assert "file not found" in result.output


# --- doctor ----------------------------------------------------------------------


def test_doctor_warns_without_vault(tmp_path: Path) -> None:
    check = check_vault(_config(tmp_path))
    assert check.status is Status.WARN
    assert "no synced vault for release brazil" in check.detail
    assert "scopecraft vault sync" in check.fix


def test_doctor_ok_after_sync_then_stale(
    docs_repo: DocsRepo, config_path: Path, tmp_path: Path
) -> None:
    assert runner.invoke(app, ["vault", "sync"]).exit_code == 0
    config = _config(tmp_path)
    check = check_vault(config)
    assert check.status is Status.OK
    assert "3 notes" in check.detail and "0 days ago" in check.detail

    manifest = tmp_path / "vault/brazil/.sync-manifest.json"
    checked = parse_iso_utc(json.loads(manifest.read_text())["checkedAt"])
    assert check_vault(config, now=checked + timedelta(days=31)).status is Status.OK
    stale = check_vault(config, now=checked + timedelta(days=32))
    assert stale.status is Status.WARN
    assert "older than docs.syncWarnAfterDays (31)" in stale.detail
    short = check_vault(_config(tmp_path, syncWarnAfterDays=1), now=checked + timedelta(days=2))
    assert short.status is Status.WARN


def test_doctor_warns_on_corrupt_manifest(tmp_path: Path) -> None:
    manifest = tmp_path / "vault/brazil/.sync-manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text("{bad")
    check = check_vault(_config(tmp_path))
    assert check.status is Status.WARN
    assert "rebuild" in check.fix


def test_doctor_fails_on_layout_conflict(tmp_path: Path) -> None:
    config = _config(tmp_path, clonePath=str(tmp_path / "vault/brazil/cache"))
    check = check_vault(config, now=datetime.now(UTC))
    assert check.status is Status.FAIL
    assert "overlap" in check.detail


# --- doctor: search index -----------------------------------------------------------------


def test_doctor_index_skipped_without_a_vault(tmp_path: Path) -> None:
    check = check_index(_config(tmp_path))
    assert check.status is Status.SKIP
    assert check.name == "search index"


def test_doctor_index_ok_after_sync(docs_repo: DocsRepo, config_path: Path, tmp_path: Path) -> None:
    assert runner.invoke(app, ["vault", "sync"]).exit_code == 0
    check = check_index(_config(tmp_path))
    assert check.status is Status.OK
    assert "brazil.sqlite: 3 docs notes, 0 custom notes, last updated 20" in check.detail


def test_doctor_index_warns_when_missing_or_behind(
    docs_repo: DocsRepo, config_path: Path, tmp_path: Path
) -> None:
    assert runner.invoke(app, ["vault", "sync"]).exit_code == 0
    config = _config(tmp_path)
    index_file = tmp_path / "home/.scopecraft/index/brazil.sqlite"

    (tmp_path / "vault/brazil/build/business-rules.md").unlink()  # vault now differs from index
    assert runner.invoke(app, ["vault", "reindex"]).exit_code == 0
    behind = check_index(config)
    assert behind.status is Status.WARN
    assert "2 docs notes" in behind.detail and "the vault has 3 synced notes" in behind.detail
    assert "scopecraft vault reindex" in behind.fix

    index_file.unlink()
    missing = check_index(config)
    assert missing.status is Status.WARN
    assert "no search index for release brazil" in missing.detail
    assert missing.fix == "run `scopecraft vault reindex`"

    index_file.write_bytes(b"not a database")
    broken = check_index(config)
    assert broken.status is Status.WARN
    assert "is not readable" in broken.detail


def test_doctor_index_warns_after_a_settings_change(
    docs_repo: DocsRepo, config_path: Path, tmp_path: Path
) -> None:
    assert runner.invoke(app, ["vault", "sync"]).exit_code == 0
    check = check_index(_config(tmp_path, customDir="acme-notes"))
    assert check.status is Status.WARN
    assert "built for other settings (customDir)" in check.detail


def test_doctor_index_fails_when_inside_the_vault(tmp_path: Path) -> None:
    config = GlobalConfig.model_validate(
        {
            "docs": {"vaultPath": str(tmp_path / "vault")},
            "search": {"indexPath": str(tmp_path / "vault" / "index")},
        }
    )
    check = check_index(config)
    assert check.status is Status.FAIL
    assert "is inside the vault" in check.detail


def test_run_doctor_lists_the_index_check(tmp_path: Path, config_path: Path) -> None:
    offline = httpx.Client(transport=httpx.MockTransport(lambda _request: httpx.Response(503)))
    checks = run_doctor(tmp_path, config_path=config_path, http_client=offline)
    names = [check.name for check in checks]
    assert names.index("search index") == names.index("vault") + 1
    bad = tmp_path / "bad.yaml"
    bad.write_text("search:\n  topK: 0\n")
    skipped = {c.name: c.status for c in run_doctor(tmp_path, config_path=bad)}
    assert skipped["search index"] is Status.SKIP
