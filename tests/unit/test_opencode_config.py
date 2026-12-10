"""Checking an existing `opencode.json` (`inspect_opencode_config`) and parsing
`opencode models` output (M8). Synthetic project names only."""

from __future__ import annotations

import copy
import json
import os
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scopecraft.config.models import GlobalConfig
from scopecraft.opencode_config import (
    PINNED_AGENTS,
    ModelsRefresh,
    build_opencode_config,
    inspect_opencode_config,
    parse_model_list,
    project_base_url,
    refresh_models,
    render_opencode_config,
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


# --- the second local model and refreshing an existing file (D23) ----------------------

SECOND = "acme/local-light-14b"


def _with_second(second: str | None = SECOND) -> GlobalConfig:
    local: dict[str, Any] = {"model": "acme/local-main"}
    if second is not None:
        local["secondModel"] = second
    return GlobalConfig.model_validate({"local": local})


def test_the_second_model_is_offered_only_when_set(tmp_path: Path) -> None:
    command = [sys.executable, "-m", "scopecraft"]
    with_second = build_opencode_config(_with_second(), PID, tmp_path, command)
    models = with_second["providers"]["scopecraft"]["models"]
    assert list(models) == ["local", "local2", "loaded"]
    assert models["local2"]["name"] == f"{SECOND} (local, via scopecraft)"
    assert models["local2"]["limit"] == models["local"]["limit"] == models["loaded"]["limit"]
    # With two models, the hidden agents follow whichever is loaded (M10b): no swaps.
    assert {a["model"]["model"] for a in with_second["agents"].values()} == {"loaded"}
    assert with_second["model"] == "scopecraft/local"  # the default chat model
    without = build_opencode_config(_with_second(None), PID, tmp_path, command)
    assert list(without["providers"]["scopecraft"]["models"]) == ["local", "loaded"]
    # One model or two, the hidden agents ask for `loaded`, so the proxy can tell their
    # requests apart (D23, 2026-12-06).
    assert {a["model"]["model"] for a in without["agents"].values()} == {"loaded"}


def _write(tmp_path: Path, data: dict[str, Any]) -> Path:
    path = tmp_path / "opencode.json"
    path.write_text(render_opencode_config(data))
    path.chmod(0o644)
    return path


def test_refresh_updates_only_the_model_list(tmp_path: Path) -> None:
    before = _built(tmp_path)
    before["instructions"] = ["notes/acme-style.md"]  # a key the user added stays
    path = _write(tmp_path, before)
    result = refresh_models(_with_second(), tmp_path, PID)
    assert result.outcome == "updated"
    after = json.loads(path.read_text())
    assert list(after["providers"]["scopecraft"]["models"]) == ["local", "local2", "loaded"]
    # The hidden agents move from `local` to `loaded` (M10b); nothing else changes.
    assert {a["model"]["model"] for a in after["agents"].values()} == {"loaded"}
    del after["providers"]["scopecraft"]["models"], before["providers"]["scopecraft"]["models"]
    del after["agents"], before["agents"]
    assert after == before
    assert path.stat().st_mode & 0o777 == 0o644
    assert refresh_models(_with_second(), tmp_path, PID).outcome == "unchanged"


def test_refresh_skips_a_file_that_fails_the_check(tmp_path: Path) -> None:
    data = _built(tmp_path)
    data["policies"] = []  # other providers no longer denied
    path = _write(tmp_path, data)
    text = path.read_text()
    result = refresh_models(_with_second(), tmp_path, PID)
    assert result.outcome == "skipped" and "policies" in result.detail
    assert path.read_text() == text


@pytest.mark.parametrize(("content", "reason"), [(None, "no opencode.json"), ("{ // x", "JSON")])
def test_refresh_skips_missing_or_non_json_files(
    tmp_path: Path, content: str | None, reason: str
) -> None:
    if content is not None:
        (tmp_path / "opencode.json").write_text(content)
    result = refresh_models(_with_second(), tmp_path, PID)
    assert result.outcome == "skipped" and reason in result.detail


def _within(seconds: float, work: Callable[[], ModelsRefresh]) -> ModelsRefresh:
    """Run `work` in a thread; fail instead of hanging the suite if it blocks."""
    box: list[ModelsRefresh] = []
    worker = threading.Thread(target=lambda: box.append(work()), daemon=True)
    worker.start()
    worker.join(timeout=seconds)
    assert not worker.is_alive(), "blocked"
    return box[0]


def test_refresh_skips_a_fifo_instead_of_hanging(tmp_path: Path) -> None:
    """Security review of a9fbc56, finding 2: the assistant can write to the project."""
    os.mkfifo(tmp_path / "opencode.json")
    result = _within(5, lambda: refresh_models(_with_second(), tmp_path, PID))
    assert result.outcome == "skipped" and "NotARegularFileError" in result.detail


def test_refresh_skips_a_linked_file_and_leaves_it(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    target = _write(elsewhere, _built(tmp_path))
    text = target.read_text()
    project = tmp_path / "project"
    project.mkdir()
    (project / "opencode.json").symlink_to(target)
    result = refresh_models(_with_second(), project, PID)
    assert result.outcome == "skipped" and "link" in result.detail
    assert (project / "opencode.json").is_symlink() and target.read_text() == text


def test_refresh_pins_old_projects_hidden_agents_to_loaded(tmp_path: Path) -> None:
    """A project made before 2026-12-06 has its hidden agents on `local` (one model):
    `models set` moves them to `loaded`, whatever form the entry has."""
    data = build_opencode_config(_with_second(None), PID, tmp_path, ["scopecraft"])
    for name, agent in data["agents"].items():
        agent["model"] = (
            "scopecraft/local" if name == "title" else {**agent["model"], "model": "local"}
        )
    del data["providers"]["scopecraft"]["models"]["loaded"]
    path = _write(tmp_path, data)
    assert refresh_models(_with_second(None), tmp_path, PID).outcome == "updated"
    after = json.loads(path.read_text())
    assert list(after["providers"]["scopecraft"]["models"]) == ["local", "loaded"]
    assert after["agents"]["title"]["model"] == "scopecraft/loaded"
    assert {a["model"]["model"] for n, a in after["agents"].items() if n != "title"} == {"loaded"}


@pytest.fixture
def scopecraft_on_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A stand-in `scopecraft` on PATH, so the MCP command check does not depend on
    whether this machine has the real command installed."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "scopecraft"
    fake.write_text("#!/bin/sh\nexit 0\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")


@pytest.mark.usefixtures("scopecraft_on_path")
def test_doctor_warns_when_the_hidden_agents_are_not_on_loaded(tmp_path: Path) -> None:
    """Review of a44c35e, finding 1: a project made before 2026-12-06 (agents on `local`)
    still lets a /cloud message send its title; doctor says how to update it."""
    data = build_opencode_config(_with_second(None), PID, tmp_path, ["scopecraft"])
    report = inspect_opencode_config(data, _url(), tmp_path)
    assert report.failures == [] and report.warnings == []
    data["agents"]["title"]["model"]["model"] = "local"
    data["agents"]["summary"]["model"] = "scopecraft/local"
    report = inspect_opencode_config(data, _url(), tmp_path)
    assert report.failures == []
    (warning,) = report.warnings
    assert "title, summary" in warning and "scopecraft models set" in warning
    assert "background requests" in warning


@pytest.mark.usefixtures("scopecraft_on_path")
def test_doctor_reads_the_model_key_like_the_proxy(tmp_path: Path) -> None:
    """Review of a44c35e..d29465d, finding 4: the proxy takes the part after the last
    `/` (`requested_slot`), so doctor must too, or it warns about a pin that works."""
    data = build_opencode_config(_with_second(None), PID, tmp_path, ["scopecraft"])
    data["agents"]["title"]["model"] = "scopecraft/extra/loaded"
    report = inspect_opencode_config(data, _url(), tmp_path)
    assert report.failures == [] and report.warnings == []
    # The dict form `init` writes too (review of d29465d..7d01365, finding 1).
    data["agents"]["summary"]["model"]["model"] = "extra/loaded"
    report = inspect_opencode_config(data, _url(), tmp_path)
    assert report.failures == [] and report.warnings == []


def test_the_loaded_entry_says_it_is_for_background_tasks(tmp_path: Path) -> None:
    models = build_opencode_config(_with_second(), PID, tmp_path, ["scopecraft"])["providers"]
    assert models["scopecraft"]["models"]["loaded"]["name"].startswith("for background tasks only:")
