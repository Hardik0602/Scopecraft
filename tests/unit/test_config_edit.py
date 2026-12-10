"""Tests for the comment-keeping config editor (`scopecraft models set`, D23)."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from scopecraft.config.edit import (
    Change,
    ConfigEditError,
    set_values,
    update_global_config,
    yaml_scalar,
)
from scopecraft.config.loader import parse_global

REPO_ROOT = Path(__file__).resolve().parents[2]

SMALL = """\
# Scopecraft settings for the x_acme_widget test install
instance:
  release: brazil   # release family

local:
  endpoint: http://127.0.0.1:1234/v1
  model: acme/local-main        # the main model
  maxContextTokens: 16384

cloud:
  baseUrl: https://api.cloud.example/v1
  model: acme/remote-large    # cloud model
"""


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    return path


# --- set_values -------------------------------------------------------------------


def test_replaces_only_the_value_and_keeps_the_comment_column() -> None:
    out = set_values(SMALL, [Change("local", "model", "acme/other")])
    assert "  model: acme/other             # the main model\n" in out
    assert out.replace("acme/other      ", "acme/local-main ") == SMALL


def test_longer_value_keeps_one_space_before_the_comment() -> None:
    out = set_values(SMALL, [Change("local", "model", "acme/a-much-longer-local-model-id")])
    assert "  model: acme/a-much-longer-local-model-id # the main model\n" in out


def test_same_key_in_another_section_is_left_alone() -> None:
    out = set_values(SMALL, [Change("cloud", "model", "acme/remote-small")])
    assert "  model: acme/local-main        # the main model" in out
    assert "  model: acme/remote-small    # cloud model" in out


def test_missing_key_is_added_after_its_anchor() -> None:
    out = set_values(SMALL, [Change("local", "secondModel", "acme/local-light", after="model")])
    lines = out.splitlines()
    at = lines.index("  model: acme/local-main        # the main model")
    assert lines[at + 1] == "  secondModel: acme/local-light"


def test_missing_section_is_added_at_the_end() -> None:
    text = "instance:\n  release: brazil"
    out = set_values(text, [Change("local", "model", "acme/local-main")])
    assert out == "instance:\n  release: brazil\nlocal:\n  model: acme/local-main\n"


def test_none_writes_null_and_a_missing_key_stays_missing() -> None:
    text = "local:\n  model: acme/a\n  secondModel: acme/b   # spare\n"
    out = set_values(text, [Change("local", "secondModel", None)])
    assert out == "local:\n  model: acme/a\n  secondModel: null     # spare\n"
    assert set_values(SMALL, [Change("local", "secondModel", None)]) == SMALL


def test_comment_lines_and_blank_lines_do_not_end_or_confuse_the_section() -> None:
    text = "local:\n  # a note\n\n  model: acme/a\n\n# trailing\ncloud:\n  model: openai/x\n"
    out = set_values(text, [Change("local", "secondModel", "acme/b", after="model")])
    assert out == (
        "local:\n  # a note\n\n  model: acme/a\n  secondModel: acme/b\n\n# trailing\n"
        "cloud:\n  model: openai/x\n"
    )


def test_quoted_value_with_hash_is_replaced_whole() -> None:
    text = 'local:\n  model: "acme/a #1"   # note\n'
    assert set_values(text, [Change("local", "model", "acme/b")]) == (
        "local:\n  model: acme/b        # note\n"
    )


def test_one_line_section_is_refused() -> None:
    with pytest.raises(ConfigEditError, match="one line"):
        set_values("local: {model: acme/a}\n", [Change("local", "model", "acme/b")])


def test_multi_line_value_is_refused() -> None:
    text = "local:\n  model:\n    acme/a\n"
    with pytest.raises(ConfigEditError, match="several lines"):
        set_values(text, [Change("local", "model", "acme/b")])


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("google/gemma-4-26b-a4b-qat", "google/gemma-4-26b-a4b-qat"),
        ("true", '"true"'),
        ("1234", '"1234"'),
        ("acme: model", '"acme: model"'),
        ("acme #1", '"acme #1"'),
    ],
)
def test_yaml_scalar_quotes_only_when_needed(value: str, expected: str) -> None:
    assert yaml_scalar(value) == expected


# --- update_global_config ------------------------------------------------------------


def test_update_writes_a_private_file_and_a_backup(tmp_path: Path) -> None:
    path = _write(tmp_path, SMALL)
    config = update_global_config(
        path,
        [
            Change("local", "model", "acme/other"),
            Change("local", "secondModel", "acme/local-light", after="model"),
            Change("cloud", "model", "acme/remote-small"),
        ],
    )
    assert config.local.model == "acme/other"
    assert config.local.second_model == "acme/local-light"
    assert config.cloud.model == "acme/remote-small"
    assert parse_global(path.read_text(), path) == config
    assert (tmp_path / "config.yaml.bak").read_text() == SMALL
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert "# the main model" in path.read_text()


def test_invalid_new_value_changes_nothing(tmp_path: Path) -> None:
    path = _write(tmp_path, SMALL)
    with pytest.raises(ConfigEditError, match="not valid"):
        update_global_config(path, [Change("local", "secondModel", "acme/local-main")])
    assert path.read_text() == SMALL
    assert not (tmp_path / "config.yaml.bak").exists()


def test_invalid_old_file_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "local:\n  modell: acme/a\n")
    with pytest.raises(ConfigEditError, match="fix the file first"):
        update_global_config(path, [Change("local", "model", "acme/b")])


def test_an_edit_that_would_change_another_value_is_refused(tmp_path: Path) -> None:
    # A YAML anchor makes two keys share one value: editing one would change the other.
    text = "local:\n  model: &m acme/a\ncloud:\n  model: *m\n"
    path = _write(tmp_path, text)
    with pytest.raises(ConfigEditError):
        update_global_config(path, [Change("local", "model", "acme/b")])
    assert path.read_text() == text


def test_example_config_edits_cleanly(tmp_path: Path) -> None:
    text = (REPO_ROOT / "config.example.yaml").read_text()
    path = _write(tmp_path, text)
    config = update_global_config(
        path,
        [
            Change("local", "model", "acme/local-main"),
            Change("local", "secondModel", "acme/local-light", after="model"),
            Change("cloud", "baseUrl", "https://api.cloud.example/v1"),
            Change("cloud", "model", "acme/remote-small"),
        ],
    )
    assert (config.local.model, config.local.second_model) == (
        "acme/local-main",
        "acme/local-light",
    )
    assert config.cloud.model == "acme/remote-small"
    # Only the changed lines differ; every comment is kept.
    old, new = text.splitlines(), path.read_text().splitlines()
    assert len(new) == len(old)
    changed = [b for a, b in zip(old, new, strict=True) if a != b]
    assert [line.split("#")[0].strip() for line in changed] == [
        "model: acme/local-main",
        "secondModel: acme/local-light",
        "baseUrl: https://api.cloud.example/v1",
        "model: acme/remote-small",
    ]
