"""A missing or invalid project.json always loads as confidential with cloud blocked."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from config_fixture import with_cloud
from scopecraft.config.loader import effective_config, load_project
from scopecraft.config.models import GlobalConfig


def _make_project(root: Path, data: dict[str, Any] | str) -> Path:
    folder = root / ".scopecraft"
    folder.mkdir(parents=True, exist_ok=True)
    text = data if isinstance(data, str) else json.dumps(data)
    (folder / "project.json").write_text(text, encoding="utf-8")
    return root


VALID = {
    "projectId": "acme-widget-1a2b",
    "projectName": "Acme Widgets",
    "isConfidential": False,
    "allowCloud": True,
}


def _assert_blocked(root: Path, reason_part: str) -> None:
    ctx = load_project(root)
    assert not ctx.identified
    assert ctx.is_confidential is True
    assert ctx.allow_cloud is False
    assert ctx.project_id is None
    assert reason_part in ctx.reason
    eff = effective_config(GlobalConfig.model_validate(with_cloud()), ctx)
    assert eff.cloud_allowed is False
    assert eff.is_confidential is True
    assert "not identified" in eff.cloud_block_reason
    assert eff.redaction_map is None


def test_valid_project_is_identified(tmp_path: Path) -> None:
    root = _make_project(tmp_path / "proj", VALID)
    ctx = load_project(root)
    assert ctx.identified
    assert ctx.project_id == "acme-widget-1a2b"
    assert ctx.allow_cloud is True
    assert ctx.is_confidential is False
    assert effective_config(GlobalConfig.model_validate(with_cloud()), ctx).cloud_allowed is True


def test_missing_folder(tmp_path: Path) -> None:
    _assert_blocked(tmp_path / "gone", "does not exist")


def test_missing_project_json(tmp_path: Path) -> None:
    (tmp_path / "proj").mkdir()
    _assert_blocked(tmp_path / "proj", "not found")


def test_invalid_json(tmp_path: Path) -> None:
    root = _make_project(tmp_path / "proj", '{"projectId": "acme-widget-1a2b", ')
    _assert_blocked(root, "invalid")
    assert load_project(root).problems[0].message == "not valid JSON"


def test_empty_file(tmp_path: Path) -> None:
    _assert_blocked(_make_project(tmp_path / "proj", ""), "invalid")


def test_json_not_an_object(tmp_path: Path) -> None:
    _assert_blocked(_make_project(tmp_path / "proj", "[1, 2]"), "invalid")


@pytest.mark.parametrize(
    "overrides",
    [
        {"allowCloud": "true"},
        {"isConfidential": "no"},
        {"projectId": "Bad Id"},
        {"typoKey": True},
    ],
)
def test_schema_invalid(tmp_path: Path, overrides: dict[str, Any]) -> None:
    root = _make_project(tmp_path / "proj", {**VALID, **overrides})
    _assert_blocked(root, "invalid")
    assert load_project(root).problems


def test_missing_project_id(tmp_path: Path) -> None:
    data = {k: v for k, v in VALID.items() if k != "projectId"}
    root = _make_project(tmp_path / "proj", data)
    _assert_blocked(root, "invalid")
    assert any(p.field == "projectId" for p in load_project(root).problems)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read any file")
def test_unreadable_file(tmp_path: Path) -> None:
    root = _make_project(tmp_path / "proj", VALID)
    target = root / ".scopecraft" / "project.json"
    target.chmod(0)
    try:
        _assert_blocked(root, "cannot read")
    finally:
        target.chmod(0o600)


def test_not_utf8(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    (root / ".scopecraft").mkdir(parents=True)
    (root / ".scopecraft" / "project.json").write_bytes(b"\xff\xfe\x00bad")
    _assert_blocked(root, "")


def test_project_problems_do_not_point_at_global_example(tmp_path: Path) -> None:
    root = _make_project(tmp_path / "proj", {**VALID, "allowCloud": "yes"})
    for problem in load_project(root).problems:
        assert "config.example.yaml" not in problem.format()
