"""Tests for `scopecraft init`'s logic (`project_init.py`) and the OpenCode config it writes."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from scopecraft.config import registry as reg
from scopecraft.config.models import GlobalConfig
from scopecraft.opencode_config import DENIED_PERMISSIONS, build_opencode_config, project_base_url
from scopecraft.project_init import (
    GITIGNORE_TEXT,
    Answers,
    InitError,
    agents_template,
    initialize,
    new_project_id,
)
from scopecraft.state.store import StateStore
from scopecraft.util import paths

T0 = datetime(2026, 11, 28, 10, 0, tzinfo=UTC)
MCP = ["/opt/acme/bin/python", "-m", "scopecraft"]


def _config(tmp_path: Path, **extra: Any) -> GlobalConfig:
    data: dict[str, Any] = {
        "docs": {"vaultPath": str(tmp_path / "vault"), "clonePath": str(tmp_path / "clone")},
        "search": {"indexPath": str(tmp_path / "index")},
    }
    data.update(extra)
    return GlobalConfig.model_validate(data)


def _root(tmp_path: Path, name: str = "acme-widgets") -> Path:
    root = tmp_path / name
    root.mkdir()
    return root


def _init(config: GlobalConfig, root: Path, answers: Answers | None = None, **kw: Any) -> Any:
    kw.setdefault("write_opencode", True)
    kw.setdefault("copy_agents", True)
    return initialize(
        config, root, answers or Answers("Acme Widgets", app_scope="x_acme_widget"),
        mcp_command=MCP, clock=lambda: T0, **kw,
    )  # fmt: skip


def test_new_project_id_is_random_and_well_formed() -> None:
    ids = {new_project_id() for _ in range(200)}
    assert len(ids) == 200
    assert all(len(i) == 10 and i.startswith("p-") for i in ids)
    assert new_project_id(lambda n: "a" * n) == "p-aaaaaaaa"


def test_init_creates_everything(tmp_path: Path, isolated_env: Path) -> None:
    config = _config(tmp_path)
    root = _root(tmp_path)
    result = _init(config, root, id_token=lambda n: "k" * n)
    pid = "p-kkkkkkkk"
    data = json.loads((root / ".scopecraft" / "project.json").read_text())
    assert data["projectId"] == pid
    assert data["projectName"] == "Acme Widgets"
    assert (data["isConfidential"], data["allowCloud"]) == (True, False)
    assert data["appScope"] == "x_acme_widget"
    assert data["createdAt"] == "2026-11-28T10:00:00Z"
    map_path = tmp_path / "vault" / "projects" / "Acme Widgets" / "mindmap.canvas"
    assert data["projectMindMapPath"] == str(map_path)
    assert "acme" not in pid  # the id never carries the project name
    assert reg.load_registry() == {pid: root}
    assert (root / ".scopecraft" / ".gitignore").read_text() == GITIGNORE_TEXT
    assert StateStore(root / ".scopecraft" / "state.json").read() == ()
    assert json.loads(map_path.read_text())["nodes"][0]["id"] == "project"
    assert result.map.path == map_path
    assert (root / "AGENTS.md").read_text() == agents_template()
    opencode = json.loads((root / "opencode.json").read_text())
    assert opencode["providers"]["scopecraft"]["settings"]["baseURL"] == (
        f"http://127.0.0.1:8787/p/{pid}/v1"
    )
    assert (result.created, result.opencode, result.agents) == (True, "written", "written")
    assert (root / "opencode.json").stat().st_mode & 0o777 == 0o644
    assert (root / ".scopecraft" / "project.json").stat().st_mode & 0o777 == 0o600
    assert any("no search index" in n for n in result.notices)


def test_project_json_loads_back_identified(tmp_path: Path) -> None:
    from scopecraft.config.registry import resolve_project

    root = _root(tmp_path)
    result = _init(_config(tmp_path), root)
    context = resolve_project(result.project.project_id)
    assert context.identified and context.root == root


def test_rerun_keeps_id_and_created_at_and_never_touches_existing_files(tmp_path: Path) -> None:
    config = _config(tmp_path)
    root = _root(tmp_path)
    first = _init(config, root)
    (root / "AGENTS.md").write_text("my own rules\n")
    (root / "opencode.json").write_text('{"mine": true}\n')
    later = datetime(2027, 1, 1, tzinfo=UTC)
    second = initialize(
        config, root, Answers("Acme Widgets", allow_cloud=True, is_confidential=False),
        write_opencode=True, copy_agents=True, mcp_command=MCP, clock=lambda: later,
    )  # fmt: skip
    assert second.project.project_id == first.project.project_id
    assert second.project.created_at == first.project.created_at
    assert second.project.allow_cloud is True
    assert (second.created, second.opencode, second.agents) == (False, "exists", "exists")
    assert (root / "AGENTS.md").read_text() == "my own rules\n"
    assert (root / "opencode.json").read_text() == '{"mine": true}\n'
    assert '"baseURL"' in second.opencode_text  # printed instead


def test_rerun_keeps_state_and_unknown_settings(tmp_path: Path) -> None:
    from scopecraft.state.store import validate_new

    config = _config(tmp_path)
    root = _root(tmp_path)
    _init(config, root)
    data = json.loads((root / ".scopecraft" / "project.json").read_text())
    data["allowedCloudModels"] = ["openai/gpt-oss-120b"]
    (root / ".scopecraft" / "project.json").write_text(json.dumps(data))
    StateStore(root / ".scopecraft" / "state.json").append(
        validate_new({"type": "decision", "summary": "Keep"})
    )
    result = _init(config, root)
    assert result.project.allowed_cloud_models == ["openai/gpt-oss-120b"]
    assert len(StateStore(root / ".scopecraft" / "state.json").read()) == 1
    assert result.map.entries == 1


def test_rename_leaves_old_map_with_notice(tmp_path: Path) -> None:
    config = _config(tmp_path)
    root = _root(tmp_path)
    first = _init(config, root)
    second = _init(config, root, Answers("Acme Widgets v2"))
    assert first.map.path.exists() and second.map.path.exists()
    assert any("old mind map" in n for n in second.notices)


def test_skips_opencode_and_agents_when_not_asked(tmp_path: Path) -> None:
    root = _root(tmp_path)
    result = _init(_config(tmp_path), root, write_opencode=False, copy_agents=False)
    assert (result.opencode, result.agents) == ("skipped", "skipped")
    assert not (root / "opencode.json").exists() and not (root / "AGENTS.md").exists()


def test_existing_gitignore_is_kept(tmp_path: Path) -> None:
    root = _root(tmp_path)
    (root / ".scopecraft").mkdir()
    (root / ".scopecraft" / ".gitignore").write_text("redaction.map.json\n")
    result = _init(_config(tmp_path), root)
    assert not result.gitignore_written
    assert (root / ".scopecraft" / ".gitignore").read_text() == "redaction.map.json\n"


@pytest.mark.parametrize(
    ("answers", "fragment"),
    [
        (Answers("../escape"), "projectName"),
        (Answers(".hidden"), "projectName"),
        (Answers(""), "projectName"),
        (Answers("Acme", sn_release="Brazil Release"), "snRelease"),
    ],
)
def test_invalid_answers_write_nothing(tmp_path: Path, answers: Answers, fragment: str) -> None:
    root = _root(tmp_path)
    with pytest.raises(InitError, match=fragment):
        _init(_config(tmp_path), root, answers)
    assert list(root.iterdir()) == []
    assert reg.load_registry() == {}


def test_invalid_existing_project_json_is_not_overwritten(tmp_path: Path) -> None:
    root = _root(tmp_path)
    (root / ".scopecraft").mkdir()
    (root / ".scopecraft" / "project.json").write_text('{"projectId": 5}')
    with pytest.raises(InitError, match="not valid"):
        _init(_config(tmp_path), root)
    assert (root / ".scopecraft" / "project.json").read_text() == '{"projectId": 5}'


def test_missing_folder(tmp_path: Path) -> None:
    with pytest.raises(InitError, match="does not exist"):
        _init(_config(tmp_path), tmp_path / "nope")


def test_bad_map_location_writes_nothing(tmp_path: Path) -> None:
    config = _config(tmp_path, mindmap={"outputDir": str(tmp_path / "vault" / "brazil")})
    root = _root(tmp_path)
    with pytest.raises(InitError, match=r"mindmap\.outputDir"):
        _init(config, root)
    assert list(root.iterdir()) == []


def test_copied_project_is_refused(tmp_path: Path) -> None:
    import shutil

    config = _config(tmp_path)
    root = _root(tmp_path)
    _init(config, root)
    copy = tmp_path / "acme-copy"
    shutil.copytree(root, copy)
    with pytest.raises(InitError, match="copy of that project"):
        _init(config, copy, Answers("Acme Copy"))


def test_moved_project_reregisters(tmp_path: Path) -> None:
    config = _config(tmp_path)
    root = _root(tmp_path)
    pid = _init(config, root).project.project_id
    moved = tmp_path / "moved"
    root.rename(moved)
    _init(config, moved)
    assert reg.load_registry() == {pid: moved}


def test_two_projects_with_the_same_name_are_refused(tmp_path: Path) -> None:
    config = _config(tmp_path)
    _init(config, _root(tmp_path, "a"))
    other = _root(tmp_path, "b")
    with pytest.raises(InitError, match="already uses the mind map"):
        _init(config, other)
    assert list(other.iterdir()) == []


def test_cloud_sync_warning_for_confidential_projects_only(
    tmp_path: Path, isolated_env: Path
) -> None:
    vault = isolated_env / "Library" / "CloudStorage" / "Dropbox" / "vault"
    config = GlobalConfig.model_validate({
        "docs": {"vaultPath": str(vault), "clonePath": str(tmp_path / "clone")},
        "search": {"indexPath": str(tmp_path / "index")},
    })  # fmt: skip
    warned = _init(config, _root(tmp_path, "a"), Answers("Acme Widgets"))
    assert any("cloud-synced" in w and "mindmap.outputDir" in w for w in warned.warnings)
    quiet = _init(config, _root(tmp_path, "b"), Answers("Globex", is_confidential=False))
    assert quiet.warnings == []


def test_release_notice_names_the_synced_release(tmp_path: Path) -> None:
    config = _config(tmp_path)
    (tmp_path / "index").mkdir()
    (tmp_path / "index" / "brazil.sqlite").write_bytes(b"")
    plain = _init(config, _root(tmp_path, "a"))
    assert not any("search index" in n for n in plain.notices)
    other = _init(config, _root(tmp_path, "b"), Answers("Globex", sn_release="zurich"))
    assert any("zurich" in n and "instance.release (brazil)" in n for n in other.notices)


# --- opencode.json ---------------------------------------------------------------------


def test_opencode_config_routes_everything_through_the_proxy(tmp_path: Path) -> None:
    config = GlobalConfig.model_validate(
        {"proxy": {"listen": "[::1]:9001"}, "local": {"maxContextTokens": 12000}}
    )
    data = build_opencode_config(config, "p-abcdefgh", tmp_path / "proj", MCP)
    assert project_base_url(config, "p-abcdefgh") == "http://[::1]:9001/p/p-abcdefgh/v1"
    assert list(data["providers"]) == ["scopecraft"]
    assert data["model"] == "scopecraft/local"
    assert data["providers"]["scopecraft"]["models"]["local"]["limit"] == {
        "context": 12000,
        "output": 4096,
    }
    assert all(
        a["model"] == {"providerID": "scopecraft", "model": "loaded"}  # hidden agents (D23)
        for a in data["agents"].values()
    )
    assert set(data["agents"]) == {"title", "summary", "compaction", "general", "explore"}
    assert data["policies"][:2] == [
        {"action": "provider.use", "resource": "*", "effect": "deny"},
        {"action": "provider.use", "resource": "scopecraft", "effect": "allow"},
    ]
    denied = {p["action"] for p in data["permissions"] if p["effect"] == "deny"}
    assert denied == set(DENIED_PERMISSIONS)
    assert {"action": "scopecraft_search_vault", "resource": "*", "effect": "allow"} in data[
        "permissions"
    ]
    assert data["mcp"]["servers"]["scopecraft"]["command"] == [
        *MCP, "mcp", "serve", "--project-dir", str(tmp_path / "proj"),
    ]  # fmt: skip


def test_opencode_config_matches_the_measured_reference() -> None:
    """The trimmed set measured in M0 (A13) is still what init writes."""
    ref_path = Path(__file__).resolve().parents[2] / "spikes/s2_opencode/proj-trim-oc/opencode.json"
    ref = json.loads(ref_path.read_text())
    data = build_opencode_config(GlobalConfig(), "p-abcdefgh", Path("/x"), MCP)
    assert {p["action"] for p in ref["permissions"]} == set(DENIED_PERMISSIONS)
    assert [p["action"] for p in ref["policies"][2:]] == [p["action"] for p in data["policies"][2:]]
    assert set(ref["agents"]) == set(data["agents"])


def test_private_files_are_readable_only_by_the_user(tmp_path: Path, isolated_env: Path) -> None:
    """M9 threat review F4: settings, state and the map of decisions are 0600; only the
    files meant to be shared (opencode.json, AGENTS.md) are 0644."""
    config = _config(tmp_path)
    root = _root(tmp_path)
    result = _init(config, root)
    private = [
        root / ".scopecraft" / "project.json",
        root / ".scopecraft" / "state.json",
        result.map.path,
        paths.registry_path(),
    ]
    for path in private:
        assert path.stat().st_mode & 0o777 == 0o600, path
    for path in (root / "opencode.json", root / "AGENTS.md"):
        assert path.stat().st_mode & 0o777 == 0o644, path


def test_the_home_folder_cannot_become_a_project(tmp_path: Path, isolated_env: Path) -> None:
    """Its .scopecraft folder is the global one (config, registry, redaction profile)."""
    (isolated_env / ".scopecraft").mkdir(exist_ok=True)
    before = sorted(p.name for p in (isolated_env / ".scopecraft").iterdir())
    with pytest.raises(InitError, match="is your home folder"):
        _init(_config(tmp_path), isolated_env)
    assert sorted(p.name for p in (isolated_env / ".scopecraft").iterdir()) == before
    assert not (isolated_env / "AGENTS.md").exists()
    assert not (isolated_env / "opencode.json").exists()
