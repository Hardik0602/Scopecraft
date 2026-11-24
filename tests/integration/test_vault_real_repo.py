"""Integration check against the real ServiceNowDocs repo (network; skipped by default).

Run with: .venv/bin/pytest -m network tests/integration/test_vault_real_repo.py
It clones ~400 MB and writes ~53K notes under pytest's temp folder.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scopecraft.config.models import GlobalConfig
from scopecraft.vault.sync import sync_vault


@pytest.mark.network
def test_real_repo_first_sync_and_noop(tmp_path: Path) -> None:
    config = GlobalConfig.model_validate(
        {
            "docs": {
                "clonePath": str(tmp_path / "cache"),
                "vaultPath": str(tmp_path / "vault"),
                "includeNowSdkExplain": False,
            }
        }
    )
    first = sync_vault(config)
    assert first.added > 40_000
    assert first.links_converted > 200_000
    assert (tmp_path / "vault" / "brazil" / "llms.txt").is_file()
    second = sync_vault(config)
    assert (second.added, second.updated, second.removed) == (0, 0, 0)
    assert second.unchanged == first.added
