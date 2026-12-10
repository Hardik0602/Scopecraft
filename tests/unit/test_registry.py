"""Tests for the project registry and resolving projects by id."""

from __future__ import annotations

import json
import stat
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from config_fixture import with_cloud
from scopecraft.config import registry as reg
from scopecraft.config.loader import effective_config
from scopecraft.config.models import GlobalConfig

PID = "acme-widget-1a2b"


def _project(root: Path, project_id: str = PID, **overrides: Any) -> Path:
    data = {"projectId": project_id, "projectName": "Acme Widgets", "allowCloud": True}
    data.update(overrides)
    (root / ".scopecraft").mkdir(parents=True, exist_ok=True)
    (root / ".scopecraft" / "project.json").write_text(json.dumps(data))
    return root


def test_default_registry_under_home(isolated_env: Path, tmp_path: Path) -> None:
    reg.register(PID, _project(tmp_path / "p"))
    assert (isolated_env / ".scopecraft" / "projects.json").is_file()
    assert reg.load_registry() == {PID: tmp_path / "p"}


def test_missing_registry_is_empty(tmp_path: Path) -> None:
    assert reg.load_registry(tmp_path / "none.json") == {}


def test_register_writes_0600_atomically(tmp_path: Path) -> None:
    target = tmp_path / "home" / "projects.json"
    reg.register(PID, _project(tmp_path / "p"), registry=target)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    data = json.loads(target.read_text())
    assert data == {"version": 1, "projects": {PID: str(tmp_path / "p")}}
    leftovers = [p.name for p in target.parent.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []


def test_register_same_path_is_noop(tmp_path: Path) -> None:
    target = tmp_path / "projects.json"
    root = _project(tmp_path / "p")
    reg.register(PID, root, registry=target)
    before = target.stat().st_mtime_ns
    reg.register(PID, root, registry=target)
    assert target.stat().st_mtime_ns == before


def test_register_conflict_needs_replace(tmp_path: Path) -> None:
    target = tmp_path / "projects.json"
    reg.register(PID, _project(tmp_path / "a"), registry=target)
    with pytest.raises(reg.RegistryError, match="already registered"):
        reg.register(PID, _project(tmp_path / "b"), registry=target)
    reg.register(PID, tmp_path / "b", registry=target, replace=True)
    assert reg.load_registry(target)[PID] == tmp_path / "b"


def test_register_rejects_bad_id(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        reg.register("../evil", tmp_path, registry=tmp_path / "projects.json")


@pytest.mark.parametrize(
    "content",
    [
        "{not json",
        "[]",
        '{"version": 2, "projects": {}}',
        '{"version": 1, "projects": []}',
        '{"version": 1, "projects": {"acme-widget-1a2b": "relative/path"}}',
        '{"version": 1, "projects": {"acme-widget-1a2b": 5}}',
    ],
)
def test_corrupt_registry_raises(tmp_path: Path, content: str) -> None:
    target = tmp_path / "projects.json"
    target.write_text(content)
    with pytest.raises(reg.RegistryError):
        reg.load_registry(target)


def test_stale_entries(tmp_path: Path) -> None:
    target = tmp_path / "projects.json"
    reg.register(PID, _project(tmp_path / "live"), registry=target)
    reg.register("globex-hr-9z9z", tmp_path / "gone", registry=target)
    assert reg.stale_entries(target) == [("globex-hr-9z9z", tmp_path / "gone")]


# --- resolve_project: every failure is confidential with cloud blocked -------------


def _assert_blocked(project_id: str | None, target: Path, reason_part: str, code: str) -> None:
    ctx = reg.resolve_project(project_id, registry=target)
    assert not ctx.identified
    assert ctx.code == code
    assert ctx.is_confidential is True
    assert ctx.allow_cloud is False
    assert reason_part in ctx.reason
    assert effective_config(GlobalConfig(), ctx).cloud_allowed is False


def test_resolve_known_project(tmp_path: Path) -> None:
    target = tmp_path / "projects.json"
    reg.register(PID, _project(tmp_path / "p"), registry=target)
    ctx = reg.resolve_project(PID, registry=target)
    assert ctx.identified
    assert ctx.allow_cloud is True
    assert effective_config(GlobalConfig.model_validate(with_cloud()), ctx).cloud_allowed is True


def test_resolve_no_id(tmp_path: Path) -> None:
    _assert_blocked(None, tmp_path / "projects.json", "no project id", "no_project_id")
    _assert_blocked("", tmp_path / "projects.json", "no project id", "no_project_id")


def test_resolve_unknown_id(tmp_path: Path) -> None:
    target = tmp_path / "projects.json"
    _assert_blocked("globex-hr-9z9z", target, "unknown project id", "unknown_project")


def test_resolve_corrupt_registry(tmp_path: Path) -> None:
    target = tmp_path / "projects.json"
    target.write_text("{oops")
    _assert_blocked(PID, target, "registry unusable", "registry_unusable")


def test_resolve_folder_gone(tmp_path: Path) -> None:
    target = tmp_path / "projects.json"
    reg.register(PID, tmp_path / "gone", registry=target)
    _assert_blocked(PID, target, "does not exist", "project_missing")


def test_resolve_project_json_missing(tmp_path: Path) -> None:
    target = tmp_path / "projects.json"
    (tmp_path / "p").mkdir()
    reg.register(PID, tmp_path / "p", registry=target)
    _assert_blocked(PID, target, "not found", "project_missing")


def test_resolve_project_json_invalid(tmp_path: Path) -> None:
    target = tmp_path / "projects.json"
    root = _project(tmp_path / "p", allowCloud="yes")
    reg.register(PID, root, registry=target)
    _assert_blocked(PID, target, "invalid", "project_invalid")


def test_resolve_id_mismatch(tmp_path: Path) -> None:
    target = tmp_path / "projects.json"
    root = _project(tmp_path / "p", project_id="globex-hr-9z9z")
    reg.register(PID, root, registry=target)
    _assert_blocked(PID, target, "but the registry maps", "project_id_mismatch")


@pytest.mark.parametrize(
    "project_id", ["../evil", "Acme", "ab", "acme-widget-1a2b\n", "acme/widget", "a" * 65]
)
def test_resolve_malformed_id_never_reaches_the_registry(tmp_path: Path, project_id: str) -> None:
    target = tmp_path / "projects.json"
    target.write_text("{oops")  # a lookup would report registry_unusable instead
    _assert_blocked(project_id, target, "wrong shape", "invalid_project_id")


def test_resolve_success_has_no_code(tmp_path: Path) -> None:
    target = tmp_path / "projects.json"
    reg.register(PID, _project(tmp_path / "p"), registry=target)
    assert reg.resolve_project(PID, registry=target).code == ""
