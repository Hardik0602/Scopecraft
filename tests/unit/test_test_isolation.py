"""Tests can never undo the shared isolation in tests/conftest.py (M9).

`isolated_env` points HOME at a temp folder and removes the cloud key variables, and
`docs_repo` routes the docs URL to a local fixture repo; both use the test's
`monkeypatch`. `monkeypatch.undo()` undoes every patch on it, so a test calling it
runs the rest with the real HOME and the real network. An M9 test did that once: its
last sync fetched the real ServiceNowDocs and wrote the search index under the real
`~/.scopecraft/`. Use `with monkeypatch.context() as patch:` for a patch that must
end early.
"""

from __future__ import annotations

import re
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]
_UNDO_RE = re.compile(r"\bmonkeypatch\.undo\(\s*\)")


def offenders(files: list[Path], base: Path = TESTS) -> list[str]:
    """`<file>:<line>` for every call of monkeypatch.undo() (comments ignored)."""
    found = []
    for path in files:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("#", 1)[0]
            if _UNDO_RE.search(code):
                found.append(f"{path.relative_to(base)}:{number}")
    return found


def test_no_test_undoes_the_shared_isolation() -> None:
    this = Path(__file__).resolve()
    files = sorted(path for path in TESTS.rglob("*.py") if path.resolve() != this)
    assert len(files) > 50
    assert offenders(files) == []


def test_the_check_finds_a_call(tmp_path: Path) -> None:
    sample = tmp_path / "test_sample.py"
    sample.write_text("def f(monkeypatch):\n    monkeypatch.undo()\n    # monkeypatch.undo()\n")
    assert offenders([sample], tmp_path) == ["test_sample.py:2"]
