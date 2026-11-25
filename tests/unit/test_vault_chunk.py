"""Tests for splitting notes into searchable chunks (synthetic notes only)."""

from __future__ import annotations

import pytest

from scopecraft.vault.chunk import (
    MAX_CHUNK_CHARS,
    Chunk,
    clean_text,
    parse_note,
    split_front_matter,
    split_long,
)

SYNCED_NOTE = """---
release: brazil
source_repo: ServiceNow/ServiceNowDocs
source_path: markdown/api-reference/acme-widget-api.md
tags: [servicenow-docs, brazil]
---
---
title: AcmeWidget - Scoped
description: Methods for x_acme_widget records.
---

# AcmeWidget- Scoped

The AcmeWidget API works on `x\\_acme\\_widget` records.

## AcmeWidget - get\\(String sys\\_id\\)

Returns the widget, see [GlideRecord](../glide-record.md).

### Parameters

|Name|Type|Description|
|----|----|-----------|
|sys\\_id|String|The record.|

## AcmeWidget - update\\(\\)

Saves the widget.
"""


def headings(text: str, fallback: str = "note") -> list[str]:
    return [chunk.heading for chunk in parse_note(text, fallback).chunks]


# --- front matter ------------------------------------------------------------


def test_synced_note_has_two_front_matter_blocks() -> None:
    blocks, body = split_front_matter(SYNCED_NOTE)
    assert [b.get("release") for b in blocks] == ["brazil", None]
    assert blocks[0]["source_repo"] == "ServiceNow/ServiceNowDocs"
    assert blocks[1]["title"] == "AcmeWidget - Scoped"
    assert body.lstrip().startswith("# AcmeWidget- Scoped")


@pytest.mark.parametrize(
    "text",
    [
        "---\njust a sentence\n---\nBody\n",  # YAML, but not a mapping
        "---\nkey: [unclosed\n---\nBody\n",  # invalid YAML
        "---\nkey: value\nno closing line\n",  # no closing ---
        "Body first\n---\nkey: value\n---\n",  # not at the start
    ],
)
def test_text_that_is_not_front_matter_stays_in_body(text: str) -> None:
    blocks, body = split_front_matter(text)
    assert blocks == ()
    assert body == text


def test_empty_front_matter_block() -> None:
    blocks, body = split_front_matter("---\n---\n# Acme notes\n")
    assert blocks == ({},)
    assert body == "# Acme notes\n"


def test_at_most_two_blocks_are_read() -> None:
    text = "---\na: 1\n---\n---\nb: 2\n---\n---\nc: 3\n---\nBody\n"
    blocks, body = split_front_matter(text)
    assert blocks == ({"a": 1}, {"b": 2})
    assert body == "---\nc: 3\n---\nBody\n"


def test_first_block_and_custom_release() -> None:
    note = parse_note("---\nrelease: brazil\ntags: [acme]\n---\nAcmeLink tips.\n", "tips")
    assert note.first_block == {"release": "brazil", "tags": ["acme"]}
    assert parse_note("No front matter.\n", "x").first_block == {}


# --- titles and headings -----------------------------------------------------------


def test_title_comes_from_front_matter_then_h1_then_file_name() -> None:
    assert parse_note(SYNCED_NOTE, "acme-widget-api").title == "AcmeWidget - Scoped"
    assert parse_note("# Acme order flow\n\nText.\n", "file").title == "Acme order flow"
    assert parse_note("Just text.\n", "acme-notes").title == "acme-notes"
    assert parse_note("---\ntitle: '  '\n---\n# H1 title\n\nx\n", "f").title == "H1 title"


def test_heading_paths_leave_out_the_title() -> None:
    note = parse_note(SYNCED_NOTE, "acme-widget-api")
    assert [c.heading for c in note.chunks] == [
        "",
        "AcmeWidget - get(String sys_id)",
        "AcmeWidget - get(String sys_id) > Parameters",
        "AcmeWidget - update()",
    ]
    assert note.chunks[0].body == "The AcmeWidget API works on `x_acme_widget` records."


def test_h1_that_differs_from_the_title_stays_in_the_path() -> None:
    text = "---\ntitle: Acme guide\n---\n# Order flow\n\nIntro.\n\n## Approvals\n\nSteps.\n"
    assert headings(text) == ["Order flow", "Order flow > Approvals"]


def test_heading_stack_pops_to_the_right_level() -> None:
    text = "# T\n\n## A\n\na\n\n### A1\n\na1\n\n#### A1x\n\nx\n\n## B\n\nb\n\n### B1\n\nb1\n"
    assert headings(text) == ["A", "A > A1", "A > A1 > A1x", "B", "B > B1"]


def test_closing_hashes_and_hashtags() -> None:
    assert headings("## Widget rules ##\n\nText.\n") == ["Widget rules"]
    assert headings("## Widget#\n\nText.\n") == ["Widget#"]
    note = parse_note("#acme-tag is not a heading\n####### nor is this\n", "n")
    assert len(note.chunks) == 1
    assert note.chunks[0].heading == ""
    assert "#acme-tag is not a heading" in note.chunks[0].body


def test_headings_inside_code_fences_are_text() -> None:
    text = (
        "## Script\n\n"
        "```\n# not a heading\nvar gr = new GlideRecord('x_acme_widget');\n```\n\n"
        "~~~js\n## also not a heading\n~~~\n\n"
        "````\n```\n# still inside the outer fence\n```\n````\n\n"
        "## After\n\nDone.\n"
    )
    note = parse_note(text, "n")
    assert [c.heading for c in note.chunks] == ["Script", "After"]
    body = note.chunks[0].body
    assert "# not a heading" in body
    assert "## also not a heading" in body
    assert "# still inside the outer fence" in body


def test_unclosed_fence_keeps_the_rest_as_text() -> None:
    note = parse_note("## Code\n\n```\n# inside\n\n## also inside\n", "n")
    assert [c.heading for c in note.chunks] == ["Code"]
    assert "## also inside" in note.chunks[0].body


def test_inline_triple_backticks_do_not_open_a_fence() -> None:
    text = "## A\n\n```inline``` code\n\n## B\n\nText.\n"
    assert headings(text) == ["A", "B"]


# --- text cleaning --------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("Query `sys\\_id` with addQuery\\(\\)", "Query `sys_id` with addQuery()"),
        ("See [GlideRecord](../api/glide-record.md#query).", "See GlideRecord."),
        ('A [titled link](https://acme.example/doc "Acme") here', "A titled link here"),
        ("![diagram of x_acme_widget](images/flow.png)", "diagram of x_acme_widget"),
        ("[[Acme patterns|patterns]] and [[Acme patterns]]", "patterns and Acme patterns"),
        ("[link (with parens)](page_(v2).md)", "link (with parens)"),
        ("a \\\\ backslash and \\d stays", "a \\ backslash and \\d stays"),
        (
            "<g:evaluate> and <instance_name> and <password> stay",
            "<g:evaluate> and <instance_name> and <password> stay",
        ),
    ],
)
def test_clean_text(raw: str, clean: str) -> None:
    assert clean_text(raw) == clean


@pytest.mark.parametrize(
    ("raw", "words"),
    [
        ("<tr><td> GlideRecord </td><td>addQuery()</td></tr>", "GlideRecord addQuery()"),
        ('<TD class="x">cell</TD><br/>', "cell"),
        ("<thead><th>Name</th></thead> <p>text</p> <sub>2</sub>", "Name text 2"),
        ("<table><tbody><tr><th>u_acme_priority</th></tr></tbody></table>", "u_acme_priority"),
    ],
)
def test_html_formatting_tags_are_removed(raw: str, words: str) -> None:
    assert " ".join(clean_text(raw).split()) == words


def test_code_blocks_are_kept_verbatim() -> None:
    text = "## Code\n\n```\nvar s = 'sys\\_id'; // [x](y)\n```\n"
    assert "var s = 'sys\\_id'; // [x](y)" in parse_note(text, "n").chunks[0].body


def test_table_rule_rows_are_dropped() -> None:
    text = "## T\n\n|Name|Type|\n|----|----|\n| :--- | ---: |\n|u_acme_priority|Integer|\n"
    body = parse_note(text, "n").chunks[0].body
    assert body == "|Name|Type|\n|u_acme_priority|Integer|"


def test_crlf_line_endings() -> None:
    text = "---\r\ntitle: Acme\r\n---\r\n## A\r\n\r\nText.\r\n"
    note = parse_note(text, "n")
    assert note.title == "Acme"
    assert note.chunks == [Chunk("A", "Text.")]


# --- empty and long sections ---------------------------------------------------------


def test_sections_without_text_make_no_chunk() -> None:
    text = "# Acme\n\n## Parameters\n\n### u_acme_priority\n\nThe priority.\n"
    assert headings(text) == ["Parameters > u_acme_priority"]


def test_note_with_only_headings_still_gets_one_chunk() -> None:
    note = parse_note("# Acme index\n\n## Orders\n\n## Approvals\n", "n")
    assert note.chunks == [Chunk("", "Orders\nApprovals")]


def test_empty_note_has_no_chunks() -> None:
    assert parse_note("", "acme").chunks == []
    assert parse_note("---\ntags: [acme]\n---\n\n", "acme").chunks == []


def test_note_with_only_a_title_is_findable_by_it() -> None:
    assert parse_note("---\ntitle: Acme widgets\n---\n\n", "n").chunks == [
        Chunk("", "Acme widgets")
    ]
    assert parse_note("# Acme widgets\n", "n").chunks == [Chunk("", "Acme widgets")]


def test_long_section_is_split_at_paragraphs() -> None:
    paragraphs = [f"Paragraph {i} about x_acme_widget approvals. " * 8 for i in range(60)]
    text = "## Long\n\n" + "\n\n".join(paragraphs) + "\n"
    chunks = parse_note(text, "n").chunks
    assert len(chunks) > 1
    assert all(c.heading == "Long" for c in chunks)
    assert all(len(c.body) <= MAX_CHUNK_CHARS for c in chunks)
    joined = " ".join(c.body for c in chunks).split()
    assert joined == " ".join(paragraphs).split()


def test_split_long_hard_splits_a_huge_line() -> None:
    line = "x" * 10_000
    pieces = split_long(line, 4000)
    assert [len(p) for p in pieces] == [4000, 4000, 2000]
    assert "".join(pieces) == line


def test_split_long_splits_long_paragraph_at_lines() -> None:
    lines = [f"|row {i}|u_acme_cost_center|" + "y" * 30 for i in range(400)]
    text = "\n".join(lines)
    pieces = split_long(text, 1000)
    assert all(len(p) <= 1000 for p in pieces)
    assert "\n".join(pieces).split("\n") == lines


def test_split_long_keeps_short_text() -> None:
    assert split_long("short", 10) == ["short"]


def test_digest_is_stable_and_content_based() -> None:
    a = Chunk("Approvals", "Text about AcmeLink.")
    assert a.digest == Chunk("Approvals", "Text about AcmeLink.  ").digest
    assert a.digest != Chunk("Approvals", "Other text.").digest
    assert a.digest != Chunk("Orders", "Text about AcmeLink.").digest
    assert len(a.digest) == 16
