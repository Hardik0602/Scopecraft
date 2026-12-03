"""Every test that docs/threat-review.md cites as evidence exists (M9).

The threat review proves each checklist item by naming tests as
`tests/<path>.py::<test name>`. If a test is renamed or removed, the review would
silently point at nothing; this test fails instead.
"""

from __future__ import annotations

import ast
import re
from functools import cache
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
REVIEW = REPO / "docs" / "threat-review.md"

#: `tests/unit/test_x.py::test_name`, as written in the review (inside backticks or not).
REF_RE = re.compile(r"(tests/[\w/]+\.py)::(\w+)")


def references(text: str) -> list[tuple[str, str]]:
    """The (test file, test name) pairs cited in `text`, in order, without repeats."""
    seen: dict[tuple[str, str], None] = {}
    for match in REF_RE.finditer(text):
        seen[(match.group(1), match.group(2))] = None
    return list(seen)


@cache
def _test_names(relative: str) -> frozenset[str]:
    """Names of the top-level test functions (sync or async) in one test file."""
    path = REPO / relative
    if not path.is_file():
        return frozenset()
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=relative)
    return frozenset(
        node.name
        for node in tree.body
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith("test")
    )


def missing(refs: list[tuple[str, str]]) -> list[str]:
    """The references whose file or test function does not exist."""
    return [f"{file}::{name}" for file, name in refs if name not in _test_names(file)]


def test_every_cited_test_exists() -> None:
    refs = references(REVIEW.read_text(encoding="utf-8"))
    # The review cites dozens of tests; a handful would mean the pattern stopped matching.
    assert len(refs) >= 40, f"only {len(refs)} test references found in {REVIEW.name}"
    assert missing(refs) == []


def test_the_checker_catches_bad_references() -> None:
    text = (
        "`tests/unit/test_logging.py::test_content_never_reaches_the_log` exists; "
        "`tests/unit/test_logging.py::test_no_such_test` does not; "
        "`tests/unit/test_no_such_file.py::test_anything` has no file; "
        "`tests/unit/test_threat_review_refs.py::references` is not a test."
    )
    refs = references(text)
    assert len(refs) == 4
    assert missing(refs) == [
        "tests/unit/test_logging.py::test_no_such_test",
        "tests/unit/test_no_such_file.py::test_anything",
        "tests/unit/test_threat_review_refs.py::references",
    ]
