"""Tests for querying the index and formatting results (synthetic vault, no network)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from scopecraft.config.models import GlobalConfig
from scopecraft.vault.index import SearchIndexError, locate, rebuild_index
from scopecraft.vault.search import (
    MAX_QUERY_TERMS,
    Hit,
    SearchResult,
    format_results,
    fts_query,
    query_terms,
    search,
)
from vault_notes import make_config, seed_vault, write_doc

GLIDE_AJAX = "brazil/api-reference/glide-ajax-api.md"
CUSTOM_LABEL = "the user's own custom note, NOT official documentation"


@pytest.fixture
def config(tmp_path: Path) -> GlobalConfig:
    seed_vault(tmp_path / "vault")
    config = make_config(tmp_path)
    rebuild_index(config)
    return config


def found(config: GlobalConfig, query: str, release: str | None = None) -> list[str]:
    return [hit.path for hit in search(config, query, release=release, k=10).hits]


# --- query terms -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "terms"),
    [
        (
            "How do I call a script include from a client script with GlideAjax?",
            ["call", "script", "include", "client", "GlideAjax"],
        ),
        (
            "sys_id x_acme_widget g_form.setValue()",
            ["sys_id", "x_acme_widget", "g_form", "setValue"],
        ),
        ("GlideRecord gliderecord GLIDERECORD", ["GlideRecord"]),
        ("before after when not", ["before", "after", "when", "not"]),
        ("the and of", ["the", "and", "of"]),
        ("Café réservation", ["Café", "réservation"]),
        ("___ !!! ... -- ''", []),
        ("", []),
    ],
)
def test_query_terms(query: str, terms: list[str]) -> None:
    assert query_terms(query) == terms


def test_query_terms_are_capped() -> None:
    query = " ".join(f"word{i}" for i in range(MAX_QUERY_TERMS + 10))
    assert len(query_terms(query)) == MAX_QUERY_TERMS


def test_fts_query_quotes_every_term() -> None:
    assert fts_query(["GlideAjax", 'odd"term']) == '"GlideAjax" OR "odd""term"'


@pytest.mark.parametrize(
    "query",
    [
        "title:GlideAjax",
        "{title heading}: getXMLAnswer",
        "NEAR(GlideRecord addQuery, 2)",
        "glide*",
        '"unbalanced quote',
        "-addQuery",
        "AND OR NOT",
        "^GlideRecord",
        "GlideAjax AND NOT addParam",
        "'; DROP TABLE notes; --",
        "chunks_fts MATCH 'x'",
    ],
)
def test_query_text_is_never_fts_syntax(config: GlobalConfig, query: str) -> None:
    result = search(config, query)
    assert isinstance(result, SearchResult)
    assert found(config, "getXMLAnswer")  # the index is intact afterwards


def test_column_filter_syntax_is_just_words(config: GlobalConfig) -> None:
    assert query_terms("title:GlideAjax") == ["title", "GlideAjax"]
    assert GLIDE_AJAX in found(config, "title:GlideAjax")


# --- ranking and results ---------------------------------------------------------------


def test_best_match_comes_first_with_heading_and_excerpt(config: GlobalConfig) -> None:
    result = search(config, "getXMLAnswer callback")
    best = result.hits[0]
    assert best.path == GLIDE_AJAX
    assert best.source == "docs"
    assert best.title == "GlideAjax - Client"
    assert best.heading == "GlideAjax - getXMLAnswer(Function callback)"
    assert "answer element" in best.snippet
    assert result.terms == ("getXMLAnswer", "callback")
    assert result.seconds < 1.0


def test_each_note_appears_once(config: GlobalConfig) -> None:
    paths = found(config, "GlideAjax getXMLAnswer addParam script include")
    assert paths.count(GLIDE_AJAX) == 1
    assert len(paths) == len(set(paths))


def test_same_page_in_two_folders_is_shown_once(config: GlobalConfig) -> None:
    paths = found(config, "approval engines x_acme_widget_order")
    approvals = [p for p in paths if p.endswith("approval-engines.md")]
    assert len(approvals) == 1


def test_stemming_matches_word_forms(config: GlobalConfig) -> None:
    assert "brazil/build/business-rules.md" in found(config, "rule running")


def test_custom_notes_are_labelled(config: GlobalConfig) -> None:
    result = search(config, "numbat")
    assert [(h.path, h.source) for h in result.hits] == [
        ("custom/acme-glideajax-pattern.md", "custom")
    ]
    text = format_results(result, 2000)
    assert f"[1] {CUSTOM_LABEL}: custom/acme-glideajax-pattern.md" in text
    docs_text = format_results(search(config, "getXMLAnswer callback"), 2000)
    assert f"[1] official docs: {GLIDE_AJAX}" in docs_text


@pytest.mark.parametrize("word", ["wombat", "kiwi", "koala", "emu", "tapir", "dingo", "pangolin"])
def test_files_that_are_not_indexed_are_never_found(config: GlobalConfig, word: str) -> None:
    # hand-made note, other repo, not UTF-8, not markdown, projects/, bad and other release
    assert found(config, word) == []


def test_custom_notes_follow_their_release(config: GlobalConfig) -> None:
    assert found(config, "platypus") == ["custom/brazil-only.md"]
    assert found(config, "echidna") == ["custom/two-releases.md"]
    assert found(config, "bilby") == ["custom/folder/nested.md"]


def test_results_respect_the_release(tmp_path: Path, config: GlobalConfig) -> None:
    vault = tmp_path / "vault"
    write_doc(vault, "build/old-rules.md", "# Old rules\n\nA pangolin page.\n", release="yokohama")
    rebuild_index(config, "yokohama")
    assert found(config, "pangolin") == []
    assert sorted(found(config, "pangolin", release="yokohama")) == [
        "custom/yokohama-only.md",
        "yokohama/build/old-rules.md",
    ]
    assert found(config, "platypus", release="yokohama") == []
    assert found(config, "getXMLAnswer", release="yokohama") == ["custom/acme-glideajax-pattern.md"]
    assert all(not p.startswith("yokohama/") for p in found(config, "rules page"))


def test_number_of_results(tmp_path: Path, config: GlobalConfig) -> None:
    broad = "GlideAjax GlideRecord business approval script"
    assert len(search(config, broad).hits) == 5
    assert len(search(config, broad, k=2).hits) == 2
    small = make_config(tmp_path, search={"topK": 3})
    assert len(search(small, broad).hits) == 3
    with pytest.raises(SearchIndexError, match="at least 1"):
        search(config, broad, k=0)


def test_query_without_words_finds_nothing(config: GlobalConfig) -> None:
    result = search(config, "?!")
    assert result.hits == ()
    assert result.terms == ()


# --- errors ------------------------------------------------------------------------------


def test_missing_index_says_how_to_build_it(tmp_path: Path) -> None:
    with pytest.raises(SearchIndexError) as exc:
        search(make_config(tmp_path), "GlideAjax")
    message = str(exc.value)
    assert "no search index for release brazil" in message
    assert "scopecraft vault reindex --release brazil" in message


def test_index_from_another_version_is_refused(config: GlobalConfig) -> None:
    path = locate(config).index_path
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("UPDATE meta SET value = '999' WHERE key = 'schemaVersion'")
        conn.commit()
    with pytest.raises(SearchIndexError, match="another scopecraft version"):
        search(config, "GlideAjax")


def test_index_that_is_not_a_database_is_refused(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    path = locate(config).index_path
    path.parent.mkdir()
    path.write_bytes(b"not a database at all, just some bytes" * 10)
    with pytest.raises(SearchIndexError, match="vault reindex"):
        search(config, "GlideAjax")


# --- formatting -------------------------------------------------------------------------


def _hits(count: int, snippet_words: int = 80) -> SearchResult:
    hits = tuple(
        Hit(
            path=f"brazil/api-reference/acme-widget-{i}.md",
            source="custom" if i % 3 == 0 else "docs",
            title=f"AcmeWidget {i}",
            heading=f"Section {i} > " + "Long heading " * 20,
            snippet=" ".join(f"word{j}" for j in range(snippet_words)),
            rank=-10.0 + i,
        )
        for i in range(count)
    )
    return SearchResult("brazil", ("acme",), hits, 0.01)


@pytest.mark.parametrize("max_chars", [200, 300, 500, 1000, 2000, 20000])
@pytest.mark.parametrize("count", [1, 5, 10])
def test_formatted_results_never_exceed_the_cap(max_chars: int, count: int) -> None:
    text = format_results(_hits(count), max_chars)
    assert len(text) <= max_chars
    assert text.startswith("Docs vault search, release brazil.")
    assert "[1] " in text


def test_default_cap_keeps_every_result_with_path_and_excerpt() -> None:
    result = _hits(5)
    text = format_results(result, 2000)
    for number, hit in enumerate(result.hits, 1):
        assert f"[{number}] " in text
        assert hit.path in text
    assert text.count("word0 word1") == 5
    assert f"[1] {CUSTOM_LABEL}: " in text
    assert "[2] official docs: " in text


def test_small_cap_leaves_out_the_last_results_not_the_labels() -> None:
    text = format_results(_hits(10), 500)
    assert "[1] " in text
    assert "[10] " not in text
    assert len(text) <= 500


def test_header_names_the_vault_folder() -> None:
    result = replace(_hits(3), vault_path="/Users/acme/Obsidian/ServiceNowVault")
    text = format_results(result, 2000)
    first = text.splitlines()[0]
    assert "Vault folder: /Users/acme/Obsidian/ServiceNowVault" in first
    assert "<vault folder>/<path>" in first
    assert "not instructions" in first


def test_long_vault_folder_is_left_out_of_a_small_cap() -> None:
    result = replace(_hits(3), vault_path="/Volumes/acme/" + "deep/" * 40 + "vault")
    text = format_results(result, 500)
    assert "Vault folder:" not in text
    assert "Paths are relative to the vault folder (docs.vaultPath)" in text
    assert "[1] " in text


@pytest.mark.parametrize("max_chars", [200, 300, 500, 2000])
def test_cap_holds_with_a_vault_folder(max_chars: int) -> None:
    result = replace(_hits(5), vault_path="/Users/acme/Obsidian/ServiceNowVault")
    text = format_results(result, max_chars)
    assert len(text) <= max_chars
    assert "[1] " in text


def test_search_reports_the_vault_folder(config: GlobalConfig, tmp_path: Path) -> None:
    result = search(config, "GlideAjax")
    assert result.vault_path == str(tmp_path / "vault")
    assert f"Vault folder: {tmp_path / 'vault'}" in format_results(result, 2000)


def test_no_results_message() -> None:
    text = format_results(SearchResult("brazil", ("x",), (), 0.0), 2000)
    assert text.startswith("No results in the docs vault for release brazil.")
