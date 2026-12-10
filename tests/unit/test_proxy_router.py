"""Tests for proxy project identification (guide 6a): every failure stays local, cloud blocked."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from config_fixture import with_cloud
from scopecraft.config import registry as reg
from scopecraft.config.loader import REASON_CODES, ProjectContext
from scopecraft.config.models import GlobalConfig
from scopecraft.proxy.router import identify_request
from scopecraft.util.logging import VOCABULARY

PID = "acme-widget-1a2b"
OTHER = "globex-hr-9z9z"


def _project(root: Path, project_id: str = PID, **overrides: Any) -> Path:
    data = {"projectId": project_id, "projectName": "Acme Widgets", "allowCloud": True}
    data.update(overrides)
    (root / ".scopecraft").mkdir(parents=True, exist_ok=True)
    (root / ".scopecraft" / "project.json").write_text(json.dumps(data))
    return root


def _cloud(enabled: bool = True) -> GlobalConfig:
    return GlobalConfig.model_validate(with_cloud({"cloud": {"enabled": enabled}}))


@pytest.fixture
def registry(tmp_path: Path) -> Path:
    target = tmp_path / "projects.json"
    reg.register(PID, _project(tmp_path / "acme"), registry=target)
    reg.register(OTHER, _project(tmp_path / "globex", OTHER, allowCloud=False), registry=target)
    return target


def test_known_project_is_matched_and_cloud_allowed(registry: Path) -> None:
    ctx = identify_request(_cloud(), PID, registry=registry)
    assert ctx.identified
    assert ctx.project_id == PID
    assert ctx.project.config is not None
    assert ctx.project.config.project_name == "Acme Widgets"
    assert ctx.route == "local"  # M4: no cloud route yet
    assert ctx.cloud_allowed is True
    assert ctx.cloud_block_code == ""
    assert ctx.cloud_status == "allowed"
    assert ctx.cloud_header() == "allowed"


def test_each_request_is_matched_to_its_own_project(registry: Path) -> None:
    a = identify_request(_cloud(), PID, registry=registry)
    b = identify_request(_cloud(), OTHER, registry=registry)
    assert (a.project_id, b.project_id) == (PID, OTHER)
    assert a.project.root != b.project.root
    assert (a.cloud_allowed, b.cloud_allowed) == (True, False)
    assert b.cloud_block_code == "allow_cloud_false"
    assert b.cloud_header() == "blocked; reason=allow_cloud_false"


def test_cloud_disabled_blocks_an_identified_project(registry: Path) -> None:
    ctx = identify_request(_cloud(enabled=False), PID, registry=registry)
    assert ctx.identified
    assert ctx.route == "local"
    assert ctx.cloud_block_code == "cloud_disabled"


def test_no_provider_set_up_blocks_the_cloud(registry: Path) -> None:
    """No provider is built in: with the defaults the cloud stays off for every project."""
    ctx = identify_request(GlobalConfig(), PID, registry=registry)
    assert ctx.identified and ctx.route == "local"
    assert ctx.cloud_block_code == "cloud_not_configured"
    assert ctx.cloud_header() == "blocked; reason=cloud_not_configured"
    assert "cloud_not_configured" in VOCABULARY["reason"]


@pytest.mark.parametrize("project_id", [None, ""])
def test_no_project_id_is_local_and_blocked(registry: Path, project_id: str | None) -> None:
    ctx = identify_request(_cloud(), project_id, registry=registry)
    assert not ctx.identified
    assert ctx.project_id is None
    assert ctx.route == "local"
    assert ctx.cloud_allowed is False
    assert ctx.cloud_header() == "blocked; reason=no_project_id"


@pytest.mark.parametrize(
    ("project_id", "code"),
    [
        ("initech-0000", "unknown_project"),
        ("../acme", "invalid_project_id"),
        ("ACME", "invalid_project_id"),
        ("acme-widget-1a2b%2F..", "invalid_project_id"),
    ],
)
def test_unknown_or_malformed_id_is_local_and_blocked(
    registry: Path, project_id: str, code: str
) -> None:
    ctx = identify_request(_cloud(), project_id, registry=registry)
    assert not ctx.identified
    assert ctx.project_id is None
    assert ctx.route == "local"
    assert ctx.project.is_confidential is True
    assert ctx.cloud_allowed is False
    assert ctx.cloud_block_code == code


def test_unidentified_reason_wins_over_cloud_disabled(registry: Path) -> None:
    ctx = identify_request(_cloud(enabled=False), "initech-0000", registry=registry)
    assert ctx.cloud_block_code == "unknown_project"


def test_project_folder_gone(tmp_path: Path) -> None:
    target = tmp_path / "projects.json"
    reg.register(PID, tmp_path / "gone", registry=target)
    ctx = identify_request(_cloud(), PID, registry=target)
    assert (ctx.route, ctx.cloud_allowed, ctx.cloud_block_code) == (
        "local",
        False,
        "project_missing",
    )


@pytest.mark.parametrize("content", ["{not json", json.dumps({"projectId": PID})])
def test_invalid_project_json(tmp_path: Path, content: str) -> None:
    root = tmp_path / "acme"
    (root / ".scopecraft").mkdir(parents=True)
    (root / ".scopecraft" / "project.json").write_text(content)
    target = tmp_path / "projects.json"
    reg.register(PID, root, registry=target)
    ctx = identify_request(_cloud(), PID, registry=target)
    assert not ctx.identified
    assert ctx.cloud_block_code == "project_invalid"


def test_corrupt_registry(tmp_path: Path) -> None:
    target = tmp_path / "projects.json"
    target.write_text("{oops")
    ctx = identify_request(_cloud(), PID, registry=target)
    assert ctx.cloud_block_code == "registry_unusable"


def test_project_json_is_read_on_every_request(registry: Path, tmp_path: Path) -> None:
    assert identify_request(_cloud(), PID, registry=registry).cloud_allowed is True
    _project(tmp_path / "acme", allowCloud=False)
    ctx = identify_request(_cloud(), PID, registry=registry)
    assert ctx.cloud_allowed is False
    assert ctx.cloud_block_code == "allow_cloud_false"


def test_every_code_is_loggable() -> None:
    assert REASON_CODES.issubset(VOCABULARY["reason"])
    assert {"cloud_disabled", "allow_cloud_false"}.issubset(VOCABULARY["reason"])


def test_unidentified_needs_a_known_code() -> None:
    with pytest.raises(ValueError, match="unknown project reason code"):
        ProjectContext.unidentified("something", code="made_up")


def test_no_allowed_cloud_model_blocks(tmp_path: Path) -> None:
    target = tmp_path / "projects.json"
    reg.register(
        PID, _project(tmp_path / "acme", allowedCloudModels=["acme/other"]), registry=target
    )
    ctx = identify_request(_cloud(), PID, registry=target)
    assert (ctx.cloud_allowed, ctx.cloud_block_code) == (False, "no_allowed_model")
