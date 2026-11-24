"""`scopecraft vault sync` and doctor's vault check, against the fixture docs repo."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from docs_fixture import DocsRepo
from scopecraft.cli import app
from scopecraft.config.models import GlobalConfig
from scopecraft.doctor import Status, check_vault
from scopecraft.vault.sync import parse_iso_utc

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

    again = runner.invoke(app, ["vault", "sync"])
    assert again.exit_code == 0, again.output
    assert "0 added, 0 updated, 0 removed, 3 unchanged" in again.output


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


def test_vault_sync_help() -> None:
    result = runner.invoke(app, ["vault", "--help"])
    assert result.exit_code == 0
    assert "sync" in result.output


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
