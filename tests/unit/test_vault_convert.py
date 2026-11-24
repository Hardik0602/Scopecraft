"""Tests for note conversion: front matter, link rewriting and hashing (synthetic notes)."""

from __future__ import annotations

import pytest
import yaml

from scopecraft.vault.convert import (
    NoteSource,
    SourceRepo,
    front_matter,
    note_hash,
    parse_github_repo,
    read_front_matter,
    relative_link,
    render_note,
    rewrite_links,
)

REPO = SourceRepo("ServiceNow", "ServiceNowDocs")
PREFIX = REPO.raw_prefix("brazil")
RAW = "https://raw.githubusercontent.com/ServiceNow/ServiceNowDocs"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://github.com/ServiceNow/ServiceNowDocs.git", "ServiceNow/ServiceNowDocs"),
        ("https://github.com/ServiceNow/ServiceNowDocs", "ServiceNow/ServiceNowDocs"),
        ("https://github.com/acme-example/widget-docs.git/", "acme-example/widget-docs"),
        ("https://git.acme.example/ServiceNow/ServiceNowDocs.git", None),
        ("https://github.com/only-owner", None),
        ("https://github.com/a/b/c", None),
    ],
)
def test_parse_github_repo(url: str, expected: str | None) -> None:
    repo = parse_github_repo(url)
    assert (repo.slug if repo else None) == expected


def test_raw_prefix() -> None:
    assert f"{RAW}/brazil/markdown/" == PREFIX


def test_relative_link_forms() -> None:
    assert relative_link("a/b/x.md", "a/b/y.md", "") == "y.md"
    assert relative_link("a/b/x.md", "a/c/y.md", "sec") == "../c/y.md#sec"
    assert relative_link("top.md", "a/y.md", "") == "a/y.md"
    assert relative_link("a/x.md", "top.md", "") == "../top.md"
    assert relative_link("a/x.md", "a/odd name.md", "") == "odd%20name.md"


def test_rewrite_converts_known_same_branch_links() -> None:
    known = {"api/glide-record.md", "guide/business-rules.md"}
    body = (
        "See [GlideRecord](" + RAW + "/brazil/markdown/api/glide-record.md) and "
        "[rules](" + RAW + "/brazil/markdown/guide/business-rules.md#when-to-run).\n"
    )
    out, stats = rewrite_links(body, "guide/x_acme_widget-howto.md", PREFIX, known)
    assert out == (
        "See [GlideRecord](../api/glide-record.md) and [rules](business-rules.md#when-to-run).\n"
    )
    assert (stats.converted, stats.left) == (2, 0)


@pytest.mark.parametrize(
    "url",
    [
        RAW + "/brazil/markdown/api/missing.md",  # target not in the vault
        RAW + "/australia/markdown/api/glide-record.md",  # another branch (D-b)
        RAW + "/brazil/llms.txt",  # outside markdown/
        RAW + "/brazil/markdown/api/glide-record.md?plain=1",  # query string
        "https://raw.githubusercontent.com/Acme/Other/brazil/markdown/api/glide-record.md",
    ],
)
def test_rewrite_leaves_other_links(url: str) -> None:
    body = f"[x]({url})"
    out, stats = rewrite_links(body, "a.md", PREFIX, {"api/glide-record.md"})
    assert out == body
    assert (stats.converted, stats.left) == (0, 1)


def test_rewrite_ignores_non_raw_links_and_code() -> None:
    body = "[docs](https://docs.acme.example/x) and `GlideRecord('incident')`\n"
    out, stats = rewrite_links(body, "a.md", PREFIX, set())
    assert out == body
    assert (stats.converted, stats.left) == (0, 0)


def test_rewrite_disabled_without_prefix() -> None:
    body = "[x](" + RAW + "/brazil/markdown/a.md)"
    assert rewrite_links(body, "b.md", None, {"a.md"}) == (body, rewrite_links("", "", None, {})[1])


def _source(**overrides: str) -> NoteSource:
    values = {
        "release": "brazil",
        "repo_slug": "ServiceNow/ServiceNowDocs",
        "rel": "api/glide-record.md",
        "commit": "a1a1a1a1b2b2b2b2c3c3c3c3d4d4d4d4e5e5e5e5",
        "synced_at": "2026-11-24T10:00:00Z",
    }
    values.update(overrides)
    return NoteSource(**values)


def test_front_matter_fields() -> None:
    text = front_matter(_source())
    assert text.startswith("---\n") and text.endswith("---\n")
    data = yaml.safe_load(text.strip("-\n"))
    assert data == {
        "release": "brazil",
        "source_repo": "ServiceNow/ServiceNowDocs",
        "source_path": "markdown/api/glide-record.md",
        "source_commit": "a1a1a1a1b2b2b2b2c3c3c3c3d4d4d4d4e5e5e5e5",
        "synced_at": "2026-11-24T10:00:00Z",
        "tags": ["servicenow-docs", "brazil"],
    }
    assert "tags: [servicenow-docs, brazil]" in text


def test_front_matter_safe_for_odd_paths() -> None:
    rel = "api/weird: name #1 'quote' \"dq\".md"
    data = read_front_matter(render_note("body", _source(rel=rel)))
    assert data is not None
    assert data["source_path"] == f"markdown/{rel}"


def test_render_keeps_body_exactly() -> None:
    body = "# Title\n\n---\n\nText with trailing spaces  \n"
    note = render_note(body, _source())
    assert note.endswith(body)
    assert read_front_matter(note) is not None


def test_read_front_matter_rejects_missing_or_bad() -> None:
    assert read_front_matter("# no front matter") is None
    assert read_front_matter("---\nunterminated: yes\n") is None
    assert read_front_matter("---\n: [bad\n---\nbody") is None
    assert read_front_matter("---\n- a list\n---\nbody") is None


def test_note_hash_ignores_commit_and_time_but_not_content() -> None:
    base = note_hash("brazil", "a.md", "body")
    assert base == note_hash("brazil", "a.md", "body")
    assert base != note_hash("brazil", "a.md", "body!")
    assert base != note_hash("zurich", "a.md", "body")
    assert base != note_hash("brazil", "b.md", "body")
    # Field boundaries matter: ("ab", "c") must differ from ("a", "bc").
    assert note_hash("brazil", "ab", "c") != note_hash("brazil", "a", "bc")
