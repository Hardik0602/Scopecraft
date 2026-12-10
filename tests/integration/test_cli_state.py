"""`scopecraft init`, `scopecraft state add` and `scopecraft mindmap update` end to end
(synthetic project, fake HOME, no network)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scopecraft import cli
from scopecraft.cli import app
from scopecraft.config.registry import load_registry, resolve_project

runner = CliRunner()
FAKE_GSK_KEY = "gsk_FAKE00000000000000000000000000000000000000000000000000"


@pytest.fixture
def env(isolated_env: Path, tmp_path: Path) -> dict[str, Path]:
    vault = tmp_path / "vault"
    note = vault / "brazil" / "api-reference" / "c_GlideAjaxAPI.md"
    note.parent.mkdir(parents=True)
    note.write_text("# GlideAjax\n")
    config = isolated_env / ".scopecraft" / "config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text(
        f"docs:\n  vaultPath: {vault}\n  clonePath: {tmp_path / 'clone'}\n"
        f"search:\n  indexPath: {tmp_path / 'index'}\n"
        "local:\n  model: acme/local-main\n"
    )
    project = tmp_path / "acme-widgets"
    project.mkdir()
    return {"vault": vault, "project": project}


def _init(project: Path, *args: str, stdin: str | None = None) -> tuple[int, str, str]:
    result = runner.invoke(app, ["init", "--project-dir", str(project), *args], input=stdin)
    return result.exit_code, result.stdout, result.stderr


def _add(project: Path, *args: str) -> tuple[int, str, str]:
    result = runner.invoke(app, ["state", "add", "--project-dir", str(project), *args])
    return result.exit_code, result.stdout, result.stderr


def _map(env: dict[str, Path], name: str = "Acme Widgets") -> dict[str, object]:
    path = env["vault"] / "projects" / name / "mindmap.canvas"
    data: dict[str, object] = json.loads(path.read_text(encoding="utf-8"))
    return data


def test_init_without_a_terminal_needs_flags(env: dict[str, Path]) -> None:
    code, _out, err = _init(env["project"])
    assert code == 1
    assert "--name" in err and "Traceback" not in err
    assert not (env["project"] / ".scopecraft").exists()


def test_init_with_yes_uses_defaults(env: dict[str, Path]) -> None:
    code, out, err = _init(env["project"], "--yes")
    assert code == 0, err
    data = json.loads((env["project"] / ".scopecraft" / "project.json").read_text())
    assert data["projectName"] == "acme-widgets"  # the folder name
    assert (data["isConfidential"], data["allowCloud"]) == (True, False)
    assert (env["project"] / "opencode.json").exists() and (env["project"] / "AGENTS.md").exists()
    assert "set up (id p-" in out
    assert out.rstrip().endswith("then open the folder in OpenChamber or OpenCode.")
    assert "run `scopecraft doctor` in this folder" in out


def test_interactive_init_then_rerun(env: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_stdin_is_terminal", lambda: True)
    answers = "Acme Widgets\ny\nn\nx_acme_widget\n\nOrders\ny\nn\n"
    code, out, err = _init(env["project"], stdin=answers)
    assert code == 0, err + out
    data = json.loads((env["project"] / ".scopecraft" / "project.json").read_text())
    assert data["appScope"] == "x_acme_widget" and data["targetModule"] == "Orders"
    assert data["snRelease"] is None
    assert (env["project"] / "opencode.json").exists()
    assert not (env["project"] / "AGENTS.md").exists()
    assert "add the provider" not in out
    pid = data["projectId"]
    assert load_registry() == {pid: env["project"]}
    assert resolve_project(pid).identified

    # Rerun: shows current settings; Enter keeps them; only cloud changes; AGENTS.md asked again.
    code, out, err = _init(env["project"], stdin="\n\ny\n\n\n\nn\n")
    assert code == 0, err + out
    assert f"Current settings of Acme Widgets ({pid})" in out
    data2 = json.loads((env["project"] / ".scopecraft" / "project.json").read_text())
    assert data2["projectId"] == pid and data2["allowCloud"] is True
    assert data2["createdAt"] == data["createdAt"]
    assert "opencode.json: already there, not changed" in out
    assert '"baseURL"' in out  # printed for reference


def test_init_prints_opencode_config_when_not_written(env: dict[str, Path]) -> None:
    (env["project"] / "opencode.json").write_text("{}\n")
    code, out, _ = _init(env["project"], "--name", "Acme Widgets", "--confidential", "--no-cloud")
    assert code == 0
    assert (env["project"] / "opencode.json").read_text() == "{}\n"
    assert "add the provider" in out and "scopecraft_search_vault" in out


def test_init_error_is_clean(env: dict[str, Path]) -> None:
    code, _out, err = _init(env["project"], "--yes", "--name", "../escape")
    assert code == 1 and "projectName" in err and "Traceback" not in err


def test_state_add_and_map(env: dict[str, Path]) -> None:
    assert _init(env["project"], "--yes", "--name", "Acme Widgets")[0] == 0
    code, out, err = _add(
        env["project"], "--type", "decision",
        "--summary", 'Use "GlideAjax" [async] {getXMLAnswer}',
        "--details", "Long reasons. " * 100,
        "--artifact", "brazil/api-reference/c_GlideAjaxAPI.md",
        "--artifact", "x_acme_widget_order",
        "--status", "done",
    )  # fmt: skip
    assert code == 0, err
    assert "Recorded e-0001 (decision, done)." in out and "Mind map updated" in out
    code, out, err = _add(
        env["project"],
        "--type",
        "change",
        "--summary",
        "Switch to GlideAggregate",
        "--supersedes",
        "e-0001",
    )
    assert code == 0, err
    data = _map(env)
    nodes = {n["id"]: n for n in data["nodes"]}  # type: ignore[attr-defined]
    assert "entry-e-0001" in nodes and "entry-e-0002" in nodes
    assert nodes["entry-e-0001"]["color"] == "1"  # superseded
    assert any(
        n["type"] == "file" and n["file"] == "brazil/api-reference/c_GlideAjaxAPI.md"
        for n in nodes.values()
    )
    assert any(e.get("label") == "supersedes" for e in data["edges"])  # type: ignore[attr-defined]
    before = (env["vault"] / "projects" / "Acme Widgets" / "mindmap.canvas").read_bytes()
    result = runner.invoke(app, ["mindmap", "update", "--project-dir", str(env["project"])])
    assert result.exit_code == 0 and "2 entries, 1 docs links" in result.stdout
    assert (env["vault"] / "projects" / "Acme Widgets" / "mindmap.canvas").read_bytes() == before


@pytest.mark.parametrize(
    ("args", "fragment"),
    [
        (["--type", "idea", "--summary", "x"], "type"),
        (["--type", "decision", "--summary", "x", "--status", "closed"], "status"),
        (["--type", "decision", "--summary", "x", "--supersedes", "e-0009"], "no such entry"),
        (["--type", "issue", "--summary", f"key {FAKE_GSK_KEY}"], "secret"),
    ],
)
def test_state_add_rejects(env: dict[str, Path], args: list[str], fragment: str) -> None:
    assert _init(env["project"], "--yes")[0] == 0
    code, _out, err = _add(env["project"], *args)
    assert code == 1 and fragment in err and "Traceback" not in err
    assert FAKE_GSK_KEY not in err
    state = json.loads((env["project"] / ".scopecraft" / "state.json").read_text())
    assert state == []


def test_state_add_outside_a_project(env: dict[str, Path]) -> None:
    code, _out, err = _add(env["project"], "--type", "decision", "--summary", "x")
    assert code == 1 and "scopecraft init" in err


def test_entry_kept_when_map_fails(env: dict[str, Path]) -> None:
    assert _init(env["project"], "--yes", "--name", "Acme Widgets")[0] == 0
    project_file = env["project"] / ".scopecraft" / "project.json"
    data = json.loads(project_file.read_text())
    data["projectMindMapPath"] = str(env["vault"] / "brazil" / "evil.canvas")
    project_file.write_text(json.dumps(data))
    code, out, err = _add(env["project"], "--type", "decision", "--summary", "Still recorded")
    assert code == 1
    assert "Recorded e-0001" in out and "mindmap update" in err
    assert not (env["vault"] / "brazil" / "evil.canvas").exists()
    assert len(json.loads((env["project"] / ".scopecraft" / "state.json").read_text())) == 1


def test_doctor_sees_an_initialized_project(env: dict[str, Path]) -> None:
    from scopecraft.doctor import Status, run_doctor

    assert _init(env["project"], "--yes", "--name", "Acme Widgets")[0] == 0
    checks = {c.name: c for c in run_doctor(env["project"])}
    assert checks["project"].status is Status.OK
    assert "Acme Widgets (p-" in checks["project"].detail
    assert checks["project registry"].status is Status.OK
