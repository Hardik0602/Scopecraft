"""Redaction profile loading and validation (synthetic names only)."""

from __future__ import annotations

from pathlib import Path

import pytest

from scopecraft.redaction.profile import (
    ProfileError,
    RedactionProfile,
    load_profile,
    parse_profile,
)

REPO = Path(__file__).resolve().parents[2]
EXAMPLE = REPO / "redaction" / "default.example.yaml"


def _parse(text: str) -> RedactionProfile:
    return parse_profile(text, Path("profile.yaml"))


def _error(text: str) -> str:
    with pytest.raises(ProfileError) as exc:
        _parse(text)
    return str(exc.value)


def test_example_profile_is_valid() -> None:
    profile = load_profile(EXAMPLE)
    assert "Acme Widgets" in profile.terms
    assert profile.table_prefixes == ["x_"]
    assert "GlideRecord" in profile.allowlist
    assert profile.detect.home_paths is True


def test_empty_file_gives_defaults() -> None:
    profile = _parse("")
    assert profile.terms == [] and profile.field_prefixes == ["u_"]
    assert profile.detect.sys_ids is True


def test_missing_file_is_an_error_with_a_fix(tmp_path: Path) -> None:
    with pytest.raises(ProfileError) as exc:
        load_profile(tmp_path / "nope.yaml")
    assert "file not found" in str(exc.value)
    assert "default.example.yaml" in str(exc.value)


@pytest.mark.parametrize(
    ("text", "where"),
    [
        ("termz: [Acme]", "unknown key at the top level"),
        ("terms: Acme", "terms"),
        ("detect: {emails: 'yes'}", "detect.emails"),
        ("version: 2", "version"),
        ("termWords: [ac]", "termWords"),
        ("termWords: ['ac me']", "termWords"),
        ("terms: ['']", "terms"),
        ("terms: ['Acme', 'ACME']", "terms"),
        ("terms: ['<TABLE_1>']", "terms"),
        ("tables: ['has space']", "tables"),
        ("tablePrefixes: ['x']", "tablePrefixes"),
        ("hostSuffixes: ['https://acme.example']", "hostSuffixes"),
        ("tables: [x_acme_widget]\nallowlist: [x_acme_widget]", "allowlist"),
        ("- just\n- a list", "top level"),
        ("terms: [unclosed", "YAML"),
    ],
)
def test_invalid_profiles_name_the_field(text: str, where: str) -> None:
    assert where in _error(text)


def test_errors_never_echo_values() -> None:
    message = _error("terms: ['Initech', '']\ntables: ['Globex Corp table']")
    assert "Initech" not in message and "Globex" not in message


@pytest.mark.parametrize(
    "text",
    [
        "version: 'Initech-FAKE'",
        "terms: 'Initech-FAKE'",
        "detect: {emails: 'Initech-FAKE'}",
        "tablePrefixes: ['Initech-FAKE']",
        "termWords: [{Initech-FAKE: 1}]",
        "allowlist: ['Initech FAKE']",
    ],
)
def test_no_error_shape_echoes_a_value(text: str) -> None:
    assert "Initech" not in _error(text)
