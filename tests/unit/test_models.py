"""Tests for the config models: defaults, validation and example parity."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from config_fixture import with_cloud
from scopecraft.config.models import (
    ALLOW_NON_LOOPBACK,
    GlobalConfig,
    ProjectConfig,
    check_release_name,
    find_literal_secrets,
    split_listen,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
FAKE_GSK_KEY = "gsk_FAKE00000000000000000000000000000000000000000000000000"


def _global(data: dict[str, Any], **context: Any) -> GlobalConfig:
    return GlobalConfig.model_validate(data, context=context or None)


def _error_locs(exc: pytest.ExceptionInfo[ValidationError]) -> list[str]:
    return [".".join(str(p) for p in err["loc"]) for err in exc.value.errors()]


# --- example config parity -------------------------------------------------


def test_example_config_validates_and_matches_defaults() -> None:
    raw = yaml.safe_load((REPO_ROOT / "config.example.yaml").read_text())
    example = GlobalConfig.model_validate(raw)
    assert example == GlobalConfig()


def test_example_config_lists_every_key() -> None:
    raw = yaml.safe_load((REPO_ROOT / "config.example.yaml").read_text())
    defaults = GlobalConfig().model_dump(by_alias=True)
    assert set(raw) == set(defaults)
    for section, values in defaults.items():
        assert set(raw[section]) == set(values), section


# --- global config validation ----------------------------------------------


def test_empty_mapping_gives_defaults() -> None:
    assert _global({}) == GlobalConfig()


def test_unknown_key_is_rejected() -> None:
    with pytest.raises(ValidationError) as exc:
        _global({"cloud": {"aproveMode": "web"}})
    assert "cloud.aproveMode" in _error_locs(exc)


def test_wrong_type_is_rejected_not_coerced() -> None:
    with pytest.raises(ValidationError) as exc:
        _global({"cloud": {"enabled": "yes"}})
    assert "cloud.enabled" in _error_locs(exc)
    with pytest.raises(ValidationError) as exc:
        _global({"local": {"maxContextTokens": "16384"}})
    assert "local.maxContextTokens" in _error_locs(exc)


@pytest.mark.parametrize("value", [0, -5, True, "120", 1.5])
def test_approval_timeout_must_be_positive_int(value: Any) -> None:
    with pytest.raises(ValidationError) as exc:
        _global({"cloud": {"approvalTimeoutSeconds": value}})
    assert "cloud.approvalTimeoutSeconds" in _error_locs(exc)


def test_approval_timeout_missing_defaults_to_120() -> None:
    assert _global({"cloud": {"enabled": True}}).cloud.approval_timeout_seconds == 120


def test_fail_closed_cannot_be_disabled() -> None:
    with pytest.raises(ValidationError) as exc:
        _global({"cloud": {"failClosed": False}})
    assert "cloud.failClosed" in _error_locs(exc)


def test_secrets_scan_cannot_be_disabled() -> None:
    with pytest.raises(ValidationError) as exc:
        _global({"redaction": {"secretsScan": False}})
    assert "redaction.secretsScan" in _error_locs(exc)
    assert _global({"redaction": {"secretsScan": True}}).redaction.secrets_scan is True


def test_approval_mode_and_triggers_are_enums() -> None:
    with pytest.raises(ValidationError) as exc:
        _global({"cloud": {"approvalMode": "email"}})
    assert "cloud.approvalMode" in _error_locs(exc)
    assert _global({"cloud": {"approvalMode": "terminal"}}).cloud.approval_mode == "terminal"
    with pytest.raises(ValidationError) as exc:
        _global({"cloud": {"triggers": ["user_request", "always"]}})
    assert any(loc.startswith("cloud.triggers") for loc in _error_locs(exc))
    with pytest.raises(ValidationError):
        _global({"cloud": {"triggers": ["user_request", "user_request"]}})


def test_bad_regex_pattern_is_rejected() -> None:
    with pytest.raises(ValidationError) as exc:
        _global({"cloud": {"complexArchitecturePatterns": ["ok", "(unclosed"]}})
    assert "cloud.complexArchitecturePatterns" in _error_locs(exc)
    assert "[1]" in str(exc.value)


@pytest.mark.parametrize("name", ["SCOPECRAFT_CLOUD_API_KEY", "MY_KEY_2", "_x"])
def test_api_key_env_accepts_variable_names(name: str) -> None:
    assert _global({"cloud": {"apiKeyEnv": name}}).cloud.api_key_env == name


@pytest.mark.parametrize(
    "value", ["", "CLOUD API KEY", "1KEY", "$SCOPECRAFT_CLOUD_API_KEY", "a" * 65]
)
def test_api_key_env_rejects_non_names(value: str) -> None:
    with pytest.raises(ValidationError) as exc:
        _global({"cloud": {"apiKeyEnv": value}})
    assert "cloud.apiKeyEnv" in _error_locs(exc)


def test_literal_key_in_api_key_env_is_rejected() -> None:
    with pytest.raises(ValidationError) as exc:
        _global({"cloud": {"apiKeyEnv": FAKE_GSK_KEY}})
    assert "literal secret" in str(exc.value)
    assert FAKE_GSK_KEY not in str(exc.value)


def test_literal_key_anywhere_is_rejected() -> None:
    with pytest.raises(ValidationError) as exc:
        _global({"instance": {"edition": FAKE_GSK_KEY}})
    assert "instance.edition" in str(exc.value)


def test_cloud_url_must_be_https_without_credentials() -> None:
    with pytest.raises(ValidationError) as exc:
        _global({"cloud": {"baseUrl": "http://api.cloud.example/v1"}})
    assert "cloud.baseUrl" in _error_locs(exc)
    with pytest.raises(ValidationError):
        _global({"cloud": {"baseUrl": "https://user:pw@api.cloud.example/v1"}})


def test_local_endpoint_may_be_http() -> None:
    cfg = _global({"local": {"endpoint": "http://127.0.0.1:9999/v1"}})
    assert cfg.local.endpoint == "http://127.0.0.1:9999/v1"
    with pytest.raises(ValidationError):
        _global({"local": {"endpoint": "127.0.0.1:1234"}})


def test_local_request_settings_defaults_and_values() -> None:
    cfg = GlobalConfig()
    assert cfg.local.request_timeout_seconds == 300
    assert cfg.local.request_defaults == {}
    cfg = _global(
        {"local": {"requestTimeoutSeconds": 30, "requestDefaults": {"reasoning_effort": "none"}}}
    )
    assert cfg.local.request_timeout_seconds == 30
    assert cfg.local.request_defaults == {"reasoning_effort": "none"}


@pytest.mark.parametrize("timeout", [0, -5, 3601, "300", True, 1.5])
def test_local_request_timeout_rejects_bad_values(timeout: Any) -> None:
    with pytest.raises(ValidationError) as exc:
        _global({"local": {"requestTimeoutSeconds": timeout}})
    assert "local.requestTimeoutSeconds" in _error_locs(exc)


@pytest.mark.parametrize("field", ["model", "messages", "stream", "tools", "tool_choice"])
def test_local_request_defaults_cannot_set_reserved_fields(field: str) -> None:
    with pytest.raises(ValidationError) as exc:
        _global({"local": {"requestDefaults": {field: "x"}}})
    assert "local.requestDefaults" in _error_locs(exc)
    assert field in str(exc.value)


def test_strip_leading_blocks_default_empty_and_invalid() -> None:
    blocks = GlobalConfig().local.strip_leading_blocks
    assert [(b.start, b.end) for b in blocks] == [("<|channel>", "<channel|>")]
    assert _global({"local": {"stripLeadingBlocks": []}}).local.strip_leading_blocks == []
    custom = _global({"local": {"stripLeadingBlocks": [{"start": "<think>", "end": "</think>"}]}})
    assert custom.local.strip_leading_blocks[0].end == "</think>"


@pytest.mark.parametrize(
    "value",
    [
        [{"start": "", "end": "x"}],
        [{"start": "<a>"}],
        [{"start": "<a>", "end": "</a>", "extra": 1}],
        ["<|channel>"],
        {"start": "<a>", "end": "</a>"},
    ],
)
def test_strip_leading_blocks_rejects_bad_values(value: Any) -> None:
    with pytest.raises(ValidationError) as exc:
        _global({"local": {"stripLeadingBlocks": value}})
    assert any(loc.startswith("local.stripLeadingBlocks") for loc in _error_locs(exc))


def test_local_request_defaults_must_be_a_mapping() -> None:
    with pytest.raises(ValidationError) as exc:
        _global({"local": {"requestDefaults": ["reasoning_effort"]}})
    assert "local.requestDefaults" in _error_locs(exc)


def test_background_request_default_and_off() -> None:
    """M11, D24: background requests (titles, summaries) ask for no thinking by default."""
    assert GlobalConfig().local.background_request == {"reasoning_effort": "none"}
    assert _global({"local": {"backgroundRequest": {}}}).local.background_request == {}


@pytest.mark.parametrize("field", ["model", "messages", "stream", "tools", "tool_choice"])
def test_background_request_cannot_set_reserved_fields(field: str) -> None:
    with pytest.raises(ValidationError) as exc:
        _global({"local": {"backgroundRequest": {field: "x"}}})
    assert "local.backgroundRequest" in _error_locs(exc)


def test_background_request_must_be_a_mapping() -> None:
    with pytest.raises(ValidationError) as exc:
        _global({"local": {"backgroundRequest": "none"}})
    assert "local.backgroundRequest" in _error_locs(exc)


@pytest.mark.parametrize("listen", ["127.0.0.1:8787", "127.0.0.2:1", "[::1]:8787"])
def test_listen_loopback_ok(listen: str) -> None:
    assert _global({"proxy": {"listen": listen}}).proxy.listen == listen


@pytest.mark.parametrize("listen", ["0.0.0.0:8787", "192.168.1.5:8787", "[::]:8787"])
def test_listen_non_loopback_rejected_unless_allowed(listen: str) -> None:
    with pytest.raises(ValidationError) as exc:
        _global({"proxy": {"listen": listen}})
    assert "--allow-non-loopback" in str(exc.value)
    allowed = _global({"proxy": {"listen": listen}}, **{ALLOW_NON_LOOPBACK: True})
    assert allowed.proxy.listen == listen


@pytest.mark.parametrize("listen", ["localhost:8787", "127.0.0.1", "127.0.0.1:0", "::1:8787"])
def test_listen_malformed(listen: str) -> None:
    with pytest.raises(ValidationError) as exc:
        _global({"proxy": {"listen": listen}})
    assert "proxy.listen" in _error_locs(exc)


def test_split_listen() -> None:
    assert split_listen("[::1]:8787") == ("::1", 8787)
    assert split_listen("127.0.0.1:80") == ("127.0.0.1", 80)


def test_local_token_may_hold_random_token_but_not_cloud_key() -> None:
    token = "Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4z"
    assert _global({"proxy": {"localToken": token}}).proxy.local_token == token
    with pytest.raises(ValidationError):
        _global({"proxy": {"localToken": FAKE_GSK_KEY}})


@pytest.mark.parametrize("release", ["Brazil", "../etc", "", "a/b"])
def test_release_must_be_safe_name(release: str) -> None:
    with pytest.raises(ValidationError) as exc:
        _global({"instance": {"release": release}})
    assert "instance.release" in _error_locs(exc)


@pytest.mark.parametrize("custom", ["", "a/b", "..", "projects", ".obsidian"])
def test_custom_dir_rules(custom: str) -> None:
    with pytest.raises(ValidationError):
        _global({"docs": {"customDir": custom}})


def test_custom_dir_must_differ_from_release() -> None:
    with pytest.raises(ValidationError):
        _global({"docs": {"customDir": "brazil"}})


@pytest.mark.parametrize("pattern", ["/abs/**", "markdown/../x", " "])
def test_exclude_patterns_must_be_relative(pattern: str) -> None:
    with pytest.raises(ValidationError):
        _global({"docs": {"exclude": [pattern]}})


@pytest.mark.parametrize(
    "repo",
    [
        "http://github.com/ServiceNow/ServiceNowDocs.git",
        "https://user:pw@github.com/ServiceNow/ServiceNowDocs.git",
        "/local/path/repo",
        "git@github.com:ServiceNow/ServiceNowDocs.git",
    ],
)
def test_docs_repo_must_be_https_without_credentials(repo: str) -> None:
    with pytest.raises(ValidationError) as exc:
        _global({"docs": {"repo": repo}})
    assert "docs.repo" in _error_locs(exc)


@pytest.mark.parametrize("days", [0, -1, "31", True])
def test_sync_warn_after_days_is_positive_int(days: Any) -> None:
    with pytest.raises(ValidationError):
        _global({"docs": {"syncWarnAfterDays": days}})


def test_sync_warn_after_days_default() -> None:
    assert GlobalConfig().docs.sync_warn_after_days == 31


# --- search -----------------------------------------------------------------


def test_search_defaults() -> None:
    search = GlobalConfig().search
    assert search.index_path == "~/.scopecraft/index"
    assert search.top_k == 5
    assert search.max_result_chars == 2000


def test_search_accepts_valid_values() -> None:
    search = _global(
        {"search": {"indexPath": "/srv/idx", "topK": 10, "maxResultChars": 200}}
    ).search
    assert (search.index_path, search.top_k, search.max_result_chars) == ("/srv/idx", 10, 200)
    assert _global({"search": {"topK": 1, "maxResultChars": 20000}}).search.top_k == 1


@pytest.mark.parametrize("top_k", [0, -1, 11, "5", True, 2.5, None])
def test_search_top_k_bounds_and_type(top_k: Any) -> None:
    with pytest.raises(ValidationError) as exc:
        _global({"search": {"topK": top_k}})
    assert "search.topK" in _error_locs(exc)


@pytest.mark.parametrize("chars", [0, 199, 20001, "2000", False])
def test_search_max_result_chars_bounds_and_type(chars: Any) -> None:
    with pytest.raises(ValidationError) as exc:
        _global({"search": {"maxResultChars": chars}})
    assert "search.maxResultChars" in _error_locs(exc)


def test_search_unknown_key_and_empty_path_rejected() -> None:
    with pytest.raises(ValidationError) as exc:
        _global({"search": {"topk": 3}})
    assert "search.topk" in _error_locs(exc)
    with pytest.raises(ValidationError) as exc:
        _global({"search": {"indexPath": ""}})
    assert "search.indexPath" in _error_locs(exc)


@pytest.mark.parametrize("release", ["brazil", "zurich-2", "a.b_c", "9x"])
def test_check_release_name_accepts(release: str) -> None:
    assert check_release_name(release) == release


@pytest.mark.parametrize("release", ["Brazil", "../x", "a/b", "", ".hidden", "x y", "-x"])
def test_check_release_name_rejects(release: str) -> None:
    with pytest.raises(ValueError, match="release must be lowercase"):
        check_release_name(release)


def test_branch_map_validated() -> None:
    assert _global({"docs": {"branchMap": {"zurich": "zurich-v2"}}}).docs.branch_map == {
        "zurich": "zurich-v2"
    }
    with pytest.raises(ValidationError):
        _global({"docs": {"branchMap": {"zurich": "a b"}}})


def test_fallback_models_rules() -> None:
    with pytest.raises(ValidationError):
        _global({"cloud": {"fallbackModels": ["acme/remote-large"]}})
    with pytest.raises(ValidationError):
        _global({"cloud": {"fallbackModels": ["a", "a"]}})


def test_a_cloud_model_needs_an_address_and_fallbacks_need_a_model() -> None:
    with pytest.raises(ValidationError, match=r"cloud\.baseUrl"):
        _global({"cloud": {"model": "acme/remote-large"}})
    with pytest.raises(ValidationError, match=r"needs cloud\.model"):
        _global({"cloud": {"baseUrl": "https://api.cloud.example/v1", "fallbackModels": ["x"]}})
    address_only = _global({"cloud": {"baseUrl": "https://api.cloud.example/v1"}}).cloud
    assert not address_only.configured and address_only.models == ()
    assert address_only.provider_label == "the cloud provider"


def test_alias_must_not_hold_urls() -> None:
    with pytest.raises(ValidationError):
        _global({"instance": {"alias": "https://acme-dev.service-now.example"}})


# --- literal secret finder ---------------------------------------------------


def test_long_mixed_case_paths_are_not_secrets() -> None:
    path = "/private/var/folders/3d/Xczj3bdx3rl94t4gc7vty5680000gn/T/pytest-4/vault"
    assert find_literal_secrets({"docs": {"vaultPath": path}}) == []


def test_generic_opaque_token_is_flagged() -> None:
    hits = find_literal_secrets({"cloud": {"provider": "Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4z"}})
    assert hits == [("cloud.provider", "opaque token")]


def test_find_literal_secrets_reports_paths_not_values() -> None:
    data = {
        "a": {"b": "Bearer FAKE.TOKEN.VALUE"},
        "c": ["fine", "nvapi-FAKE000000000000000000000000000000000000000000000000000000"],
        "d": "-----BEGIN RSA PRIVATE KEY-----\nFAKEKEY\n-----END RSA PRIVATE KEY-----",
        "e": "gemma-4-26b-a4b-it-qat-mlx",
        "f": "~/.scopecraft/redaction/default.yaml",
    }
    hits = dict(find_literal_secrets(data))
    assert set(hits) == {"a.b", "c[1]", "d"}
    for kind in hits.values():
        assert "FAKE" not in kind


# --- project config -----------------------------------------------------------


def _project(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {"projectId": "acme-widget-1a2b", "projectName": "Acme Widgets"}
    data.update(overrides)
    return data


def test_project_defaults_are_safe() -> None:
    project = ProjectConfig.model_validate(_project())
    assert project.is_confidential is True
    assert project.allow_cloud is False
    assert project.sn_release is None
    assert project.redaction_profile_path is None


def test_project_full_file_from_guide() -> None:
    project = ProjectConfig.model_validate_json(
        """{
          "projectId": "acme-widget-1a2b",
          "projectName": "Acme Widgets",
          "isConfidential": true,
          "allowCloud": true,
          "snRelease": null,
          "appScope": "x_acme_widget",
          "targetModule": "Order handling",
          "redactionProfilePath": null,
          "redactionMapPath": "./.scopecraft/redaction.map.json",
          "allowedCloudModels": [],
          "projectStatePath": "./.scopecraft/state.json",
          "projectMindMapPath": null,
          "createdAt": "2026-11-23T10:00:00Z"
        }"""
    )
    assert project.allow_cloud is True
    assert project.created_at is not None


@pytest.mark.parametrize(
    "overrides",
    [
        {"projectId": "AB"},
        {"projectId": "../x"},
        {"projectId": "acme-widget-1a2b\n"},
        {"projectName": "a/b"},
        {"projectName": ".hidden"},
        {"projectName": ""},
        {"allowCloud": "true"},
        {"isConfidential": 0},
        {"snRelease": "Brazil"},
        {"unknownKey": 1},
    ],
)
def test_project_invalid_values(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ProjectConfig.model_validate(_project(**overrides))


def test_project_id_required() -> None:
    with pytest.raises(ValidationError):
        ProjectConfig.model_validate({"projectName": "Acme Widgets"})


# --- M6: cloud limits, local endpoint, allowedCloudModels -----------------------


def test_cloud_limit_defaults() -> None:
    cloud = GlobalConfig().cloud
    assert (cloud.max_tokens_per_minute, cloud.max_tokens_per_day) == (8000, 200000)
    assert (cloud.request_timeout_seconds, cloud.max_retry_wait_seconds) == (120, 30)
    assert GlobalConfig().redaction.map_lock_timeout_seconds == 10
    assert cloud.token_estimate_factor == 1.0
    # No provider is built in: the cloud stays off until the user sets one up.
    assert (cloud.provider, cloud.base_url, cloud.model) == ("", "", "")
    assert not cloud.configured and cloud.models == ()
    assert cloud.api_key_keychain_service == "scopecraft-cloud"
    assert cloud.api_key_env == "SCOPECRAFT_CLOUD_API_KEY"


@pytest.mark.parametrize(
    "cloud",
    [
        {"maxTokensPerMinute": 0},
        {"maxTokensPerDay": "200000"},
        {"maxTokensPerMinute": 9000, "maxTokensPerDay": 8000},
        {"requestTimeoutSeconds": 0},
        {"requestTimeoutSeconds": 3601},
        {"maxRetryWaitSeconds": -1},
        {"maxRetryWaitSeconds": 601},
        {"maxRetryWaitSeconds": True},
    ],
)
def test_cloud_limits_rejected(cloud: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _global({"cloud": cloud})


@pytest.mark.parametrize("value", [0, 601, "10"])
def test_map_lock_timeout_rejected(value: object) -> None:
    with pytest.raises(ValidationError):
        _global({"redaction": {"mapLockTimeoutSeconds": value}})


def test_cloud_models_order() -> None:
    cfg = _global(
        with_cloud({"cloud": {"fallbackModels": ["acme/remote-small", "qwen/qwen3.8-27b"]}})
    )
    assert cfg.cloud.models == ("acme/remote-large", "acme/remote-small", "qwen/qwen3.8-27b")


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://127.0.0.1:1234/v1",
        "http://127.9.9.9:1234/v1",
        "http://[::1]:1234/v1",
        "http://localhost:1234/v1",
        "http://LOCALHOST:1234/v1",
    ],
)
def test_local_endpoint_loopback_accepted(endpoint: str) -> None:
    assert _global({"local": {"endpoint": endpoint}}).local.endpoint == endpoint


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://192.168.1.20:1234/v1",
        "http://lmstudio.acme.test:1234/v1",
        "https://10.0.0.5/v1",
        "http://localhost.acme.test/v1",
    ],
)
def test_local_endpoint_non_loopback_rejected(endpoint: str) -> None:
    with pytest.raises(ValidationError) as exc:
        _global({"local": {"endpoint": endpoint}})
    assert "allowNonLoopback" in str(exc.value)
    cfg = _global({"local": {"endpoint": endpoint, "allowNonLoopback": True}})
    assert cfg.local.allow_non_loopback is True


@pytest.mark.parametrize("models", [[""], [" "], ["acme/remote-large", "acme/remote-large"]])
def test_allowed_cloud_models_rejected(models: list[str]) -> None:
    with pytest.raises(ValidationError):
        ProjectConfig.model_validate(
            {"projectId": "acme-widget-1a2b", "projectName": "Acme", "allowedCloudModels": models}
        )


@pytest.mark.parametrize("value", [0.9, 3.1, "1.2", True])
def test_token_estimate_factor_rejected(value: object) -> None:
    with pytest.raises(ValidationError):
        _global({"cloud": {"tokenEstimateFactor": value}})


@pytest.mark.parametrize("value", ["acme-cloud", "acme.cloud-key_2", ""])
def test_api_key_keychain_service_accepts_names_and_empty(value: str) -> None:
    assert _global({"cloud": {"apiKeyKeychainService": value}}).cloud.api_key_keychain_service == (
        value
    )


@pytest.mark.parametrize("value", ["two words", "a" * 65, "-leading", "acme\nx"])
def test_api_key_keychain_service_rejects_non_names(value: str) -> None:
    with pytest.raises(ValidationError) as exc:
        _global({"cloud": {"apiKeyKeychainService": value}})
    assert "cloud.apiKeyKeychainService" in _error_locs(exc)


def test_literal_key_in_api_key_keychain_service_is_rejected() -> None:
    with pytest.raises(ValidationError) as exc:
        _global({"cloud": {"apiKeyKeychainService": FAKE_GSK_KEY}})
    assert FAKE_GSK_KEY not in str(exc.value)


def test_web_approval_was_removed() -> None:
    """M12, D25: `approvalMode: web` is refused with a message that says what to use."""
    with pytest.raises(ValidationError) as exc:
        _global({"cloud": {"approvalMode": "web"}})
    assert "cloud.approvalMode" in _error_locs(exc)
    assert "web approval was removed" in str(exc.value) and "terminal" in str(exc.value)
