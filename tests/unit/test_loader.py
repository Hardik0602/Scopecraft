"""Tests for loading the global config file and its error messages."""

from __future__ import annotations

from pathlib import Path

import pytest

from scopecraft.config.loader import ConfigError, load_global, parse_global
from scopecraft.util import paths

FAKE_GROQ_KEY = "gsk_FAKE00000000000000000000000000000000000000000000000000"


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_default_location_under_home(isolated_env: Path) -> None:
    config_dir = isolated_env / ".scopecraft"
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text("instance:\n  release: zurich\n")
    assert load_global().instance.release == "zurich"


def test_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _write(tmp_path, "local:\n  maxContextTokens: 8192\n")
    monkeypatch.setenv(paths.CONFIG_ENV_VAR, str(path))
    assert load_global().local.max_context_tokens == 8192


def test_missing_file_gives_hint(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as exc:
        load_global(tmp_path / "nope.yaml")
    message = str(exc.value)
    assert "file not found" in message
    assert "config.example.yaml" in message
    assert paths.CONFIG_ENV_VAR in message


def test_empty_file_gives_defaults(tmp_path: Path) -> None:
    assert load_global(_write(tmp_path, "")).instance.release == "brazil"


def test_yaml_syntax_error_reports_line(tmp_path: Path) -> None:
    path = _write(tmp_path, "instance:\n  release: brazil\n   alias: [unclosed\n")
    with pytest.raises(ConfigError) as exc:
        load_global(path)
    assert "line 3" in str(exc.value)
    assert str(path) in str(exc.value)


def test_top_level_must_be_mapping(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as exc:
        load_global(_write(tmp_path, "- a\n- b\n"))
    assert "mapping" in str(exc.value)


def test_unknown_key_lists_valid_keys(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as exc:
        load_global(_write(tmp_path, "cloud:\n  aprovalMode: web\n"))
    message = str(exc.value)
    assert "cloud.aprovalMode: unknown key" in message
    assert "approvalMode" in message


def test_unknown_section(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as exc:
        load_global(_write(tmp_path, "clouds:\n  enabled: true\n"))
    message = str(exc.value)
    assert "clouds: unknown key" in message
    assert "cloud" in message


def test_wrong_type_message_names_field_and_value(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as exc:
        load_global(_write(tmp_path, "cloud:\n  approvalTimeoutSeconds: -5\n"))
    message = str(exc.value)
    assert "cloud.approvalTimeoutSeconds" in message
    assert "greater than 0" in message


def test_several_problems_reported_together(tmp_path: Path) -> None:
    text = (
        "cloud:\n  approvalMode: email\n  maxRequestsPerMinute: 0\nproxy:\n  listen: 0.0.0.0:80\n"
    )
    with pytest.raises(ConfigError) as exc:
        load_global(_write(tmp_path, text))
    fields = {problem.field for problem in exc.value.problems}
    assert fields == {"cloud.approvalMode", "cloud.maxRequestsPerMinute", "proxy.listen"}


def test_list_index_in_path(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as exc:
        load_global(_write(tmp_path, "cloud:\n  triggers: [user_request, sometimes]\n"))
    assert "cloud.triggers[1]" in str(exc.value)


def test_literal_key_is_rejected_without_echo(tmp_path: Path) -> None:
    path = _write(tmp_path, f"cloud:\n  apiKeyEnv: {FAKE_GROQ_KEY}\n")
    with pytest.raises(ConfigError) as exc:
        load_global(path)
    message = str(exc.value)
    assert "cloud.apiKeyEnv" in message
    assert "literal secret" in message
    assert "rotate" in message
    assert FAKE_GROQ_KEY not in message
    assert "FAKE000" not in message


def test_string_values_not_echoed_in_type_errors(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as exc:
        load_global(_write(tmp_path, "cloud:\n  maxRequestsPerMinute: 'some-private-value'\n"))
    assert "some-private-value" not in str(exc.value)


def test_non_loopback_needs_flag(tmp_path: Path) -> None:
    path = _write(tmp_path, "proxy:\n  listen: 0.0.0.0:8787\n")
    with pytest.raises(ConfigError) as exc:
        load_global(path)
    assert "--allow-non-loopback" in str(exc.value)
    assert load_global(path, allow_non_loopback=True).proxy.listen == "0.0.0.0:8787"


def test_parse_global_uses_source_in_message() -> None:
    with pytest.raises(ConfigError) as exc:
        parse_global("local: 3\n", Path("/x/config.yaml"))
    assert "/x/config.yaml" in str(exc.value)
    assert exc.value.problems[0].field == "local"
