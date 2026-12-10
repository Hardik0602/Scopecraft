"""Shared test fixtures.

Every test runs with a fake HOME so nothing can read or write the real
~/.scopecraft/, and with the cloud key variables removed from the environment.
The real values are never read: ``delenv`` only removes them for the test.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from docs_fixture import DocsRepo, seed_brazil, use_fixture_repo


def _key_variables() -> list[str]:
    """Every variable that may hold a cloud key: the default name and any `*_API_KEY`."""
    names = {name for name in os.environ if name.upper().endswith("_API_KEY")}
    return sorted(names | {"SCOPECRAFT_CLOUD_API_KEY"})


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point HOME at a temp folder and clear scopecraft and key variables."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("SCOPECRAFT_CONFIG", raising=False)
    for name in _key_variables():
        monkeypatch.delenv(name, raising=False)
    # Doctor runs `opencode models`; tests must never start the user's real OpenCode.
    # Tests of that check install a fake script instead (test_doctor_opencode.py).
    monkeypatch.setattr("scopecraft.doctor.find_opencode", lambda: None)
    # Never read the user's real Keychain: tests of the Keychain reader install a fake
    # `security` themselves (M9, F7).
    monkeypatch.setattr("scopecraft.proxy.cloud_client.find_security", lambda: None)
    # Terminal approvers register a log-line listener; drop them between tests.
    monkeypatch.setattr("scopecraft.util.logging._line_listeners", [])
    return home


@pytest.fixture
def docs_repo(tmp_path: Path, isolated_env: Path, monkeypatch: pytest.MonkeyPatch) -> DocsRepo:
    """A synthetic docs repo with a seeded `brazil` branch, reachable at the default URL."""
    # The git identity and URL rewrite must exist before the fixture repo commits.
    repo_root = tmp_path / "upstream"
    use_fixture_repo(repo_root, isolated_env, monkeypatch)
    repo = DocsRepo(repo_root)
    seed_brazil(repo)
    return repo
