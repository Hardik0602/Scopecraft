"""Checking an existing `opencode.json` (`inspect_opencode_config`) and parsing
`opencode models` output (M8). Synthetic project names only."""

from __future__ import annotations

import copy
import sys
from pathlib import Path
from typing import Any

import pytest

from scopecraft.config.models import GlobalConfig
from scopecraft.opencode_config import (
    PINNED_AGENTS,
    build_opencode_config,
    inspect_opencode_config,
    parse_model_list,
    project_base_url,
)

PID = "p-acme0001"


def _config() -> GlobalConfig:
    return GlobalConfig.model_validate({"instance": {"release": "brazil"}})


def _built(project_dir: Path) -> dict[str, Any]:
    return build_opencode_config(_config(), PID, project_dir, [sys.executable, "-m", "scopecraft"])


def _url() -> str:
    return project_base_url(_config(), PID)


def test_the_generated_config_passes(tmp_path: Path) -> None:
    report = inspect_opencode_config(_built(tmp_path), _url(), tmp_path)
    assert report.provider_id == "scopecraft"
    assert report.failures == []
    assert report.warnings == []


def test_a_trailing_slash_in_the_url_is_the_same_url(tmp_path: Path) -> None:
    data = _built(tmp_path)
    data["providers"]["scopecraft"]["settings"]["baseURL"] += "/"
    assert inspect_opencode_config(data, _url(), tmp_path).failures == []


def test_another_projects_url_fails_and_names_it(tmp_path: Path) -> None:
    data = _built(tmp_path)
    other = "http://127.0.0.1:8787/p/p-other999/v1"
    data["providers"]["scopecraft"]["settings"]["baseURL"] = other
    report = inspect_opencode_config(data, _url(), tmp_path)
    assert report.provider_id is None
    assert len(report.failures) == 1
    assert other in report.failures[0]


@pytest.mark.parametrize(
    "tamper",
    [
        lambda d: d.update(model="opencode/big-pickle"),
        lambda d: d.pop("model"),
        lambda d: d["agents"]["title"].update(model={"providerID": "opencode", "model": "x"}),
        lambda d: d["agents"].pop("compaction"),
        lambda d: d.pop("agents"),
        lambda d: d["policies"].pop(0),  # provider.use * deny
        lambda d: d["policies"].pop(1),  # provider.use scopecraft allow
        lambda d: d.pop("policies"),
    ],
    ids=[
        "default-model-elsewhere",
        "no-default-model",
        "title-agent-elsewhere",
        "compaction-agent-missing",
        "no-agents",
        "no-deny-all",
        "no-allow-proxy",
        "no-policies",
    ],
)
def test_each_bypass_path_fails(tmp_path: Path, tamper: Any) -> None:
    data = _built(tmp_path)
    tamper(data)
    report = inspect_opencode_config(data, _url(), tmp_path)
    assert len(report.failures) == 1, report.failures


def test_a_hand_merged_provider_name_and_string_models_pass(tmp_path: Path) -> None:
    data = _built(tmp_path)
    provider = data["providers"].pop("scopecraft")
    data["providers"] = {"anthropic": {"settings": {"baseURL": "https://example.test"}}}
    data["providers"]["acme-proxy"] = provider
    data["model"] = "acme-proxy/local"
    data["agents"] = {name: {"model": "acme-proxy/local"} for name in PINNED_AGENTS}
    data["policies"][1]["resource"] = "acme-proxy"
    report = inspect_opencode_config(data, _url(), tmp_path)
    assert report.provider_id == "acme-proxy"
    assert report.failures == []


def test_not_an_object_fails(tmp_path: Path) -> None:
    assert inspect_opencode_config([], _url(), tmp_path).failures


def test_mcp_problems_are_warnings(tmp_path: Path) -> None:
    data = _built(tmp_path)
    server = data["mcp"]["servers"]["scopecraft"]
    server["command"][0] = str(tmp_path / "gone" / "python")
    server["command"][-1] = str(tmp_path / "another-project")
    data["permissions"] = [p for p in data["permissions"] if p["effect"] == "deny"]
    report = inspect_opencode_config(data, _url(), tmp_path)
    assert report.failures == []
    assert len(report.warnings) == 3
    assert "does not exist" in report.warnings[0]
    assert "another folder" in report.warnings[1]
    assert "asks before every search" in report.warnings[2]


def test_no_mcp_server_is_a_warning(tmp_path: Path) -> None:
    data = copy.deepcopy(_built(tmp_path))
    data.pop("mcp")
    report = inspect_opencode_config(data, _url(), tmp_path)
    assert report.failures == []
    assert any("cannot search the docs vault" in w for w in report.warnings)


def test_parse_model_list_reads_the_measured_format() -> None:
    # Shape of OpenCode 2.3.2 `opencode models` output (2026-11-29), synthetic ids.
    stdout = "scopecraft/local\nlmstudio/acme/acme-coder-8b\nopencode/acme-free\n\n"
    assert parse_model_list(stdout) == [
        "scopecraft/local",
        "lmstudio/acme/acme-coder-8b",
        "opencode/acme-free",
    ]


def test_parse_model_list_ignores_other_lines() -> None:
    assert parse_model_list("Models:\n  \nnot a model\nscopecraft/local\n") == ["scopecraft/local"]
