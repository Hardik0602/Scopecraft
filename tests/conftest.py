"""Shared test fixtures.

Every test runs with a fake HOME so nothing can read or write the real
~/.scopecraft/, and with the cloud key variables removed from the environment.
The real values are never read: ``delenv`` only removes them for the test.
"""

from __future__ import annotations

from pathlib import Path

import pytest

KEY_VARIABLES = ("GROQ_API_KEY", "NVIDIA_API_KEY", "OPENROUTER_API_KEY")


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point HOME at a temp folder and clear scopecraft and key variables."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("SCOPECRAFT_CONFIG", raising=False)
    for name in KEY_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    return home
