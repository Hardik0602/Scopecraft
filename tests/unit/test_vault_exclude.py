"""Tests for `docs.exclude` glob matching."""

from __future__ import annotations

import pytest

from scopecraft.vault.layout import ExcludeMatcher


@pytest.mark.parametrize(
    ("pattern", "path", "expected"),
    [
        ("better-together/**", "better-together/a.md", True),
        ("better-together/**", "better-together/x/y/z.md", True),
        ("better-together/**", "better-together-2/a.md", False),
        ("better-together/**", "api/better-together/a.md", False),
        ("**/legal-notice.md", "legal-notice.md", True),
        ("**/legal-notice.md", "a/b/legal-notice.md", True),
        ("**/legal-notice.md", "a/b/legal-notice.md.bak", False),
        ("api/**/archive/*.md", "api/archive/old.md", True),
        ("api/**/archive/*.md", "api/v1/v2/archive/old.md", True),
        ("api/**/archive/*.md", "api/v1/archive/sub/old.md", False),
        ("*.md", "top.md", True),
        ("*.md", "dir/top.md", False),
        ("api/c_?.md", "api/c_1.md", True),
        ("api/c_?.md", "api/c_12.md", False),
        ("api/[ab]*.md", "api/alpha.md", True),
        ("api/[!ab]*.md", "api/alpha.md", False),
        ("api/[!ab]*.md", "api/zeta.md", True),
        ("api/[x.md", "api/[x.md", True),
        ("a+b/(x).md", "a+b/(x).md", True),
        ("a+b/(x).md", "aab/x.md", False),
    ],
)
def test_glob_semantics(pattern: str, path: str, expected: bool) -> None:
    assert ExcludeMatcher([pattern]).matches(path) is expected


def test_no_patterns_matches_nothing() -> None:
    assert not ExcludeMatcher([]).matches("anything.md")


def test_any_pattern_matches() -> None:
    matcher = ExcludeMatcher(["a/**", "b/**"])
    assert matcher.matches("b/x.md")
    assert not matcher.matches("c/x.md")
