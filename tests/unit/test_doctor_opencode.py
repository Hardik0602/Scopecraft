"""`scopecraft doctor`: the project's OpenCode setup and the redaction map check (M8).

`opencode models` is a fake script in tmp_path; the real OpenCode is never started.
"""

from __future__ import annotations

import json
import stat
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from scopecraft import doctor
from scopecraft.config.loader import effective_config, load_global, load_project
from scopecraft.config.models import GlobalConfig
from scopecraft.doctor import Status
from scopecraft.project_init import Answers, initialize


@pytest.fixture
def config(isolated_env: Path) -> GlobalConfig:
    home = isolated_env / ".scopecraft"
    (home / "redaction").mkdir(parents=True)
    (home / "redaction" / "default.yaml").write_text("terms: []\n")
    path = home / "config.yaml"
    vault = isolated_env / "vault"
    path.write_text(f"instance:\n  release: brazil\ndocs:\n  vaultPath: {vault}\n")
    return load_global(path)


@pytest.fixture
def project(tmp_path: Path, config: GlobalConfig) -> Path:
    root = tmp_path / "acme-widgets"
    root.mkdir()
    initialize(
        config,
        root,
        Answers(project_name="Acme Widgets", is_confidential=False, allow_cloud=True),
        write_opencode=True,
        copy_agents=False,
        mcp_command=[sys.executable, "-m", "scopecraft"],
    )
    return root


def _fake_opencode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str, name: str = "opencode"
) -> Path:
    script = tmp_path / "bin" / name
    script.parent.mkdir(exist_ok=True)
    script.write_text(f"#!/bin/sh\n{body}\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(doctor, "find_opencode", lambda: str(script))
    return script


def test_only_the_proxy_model_is_ok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: GlobalConfig, project: Path
) -> None:
    _fake_opencode(tmp_path, monkeypatch, 'echo "$PWD" > ran-in; echo scopecraft/local')
    check = doctor.check_opencode(config, project)
    assert check.status is Status.OK, check.format()
    assert "lists only scopecraft/local" in check.detail
    assert "/p/p-" in check.detail
    # Run in the project folder, so OpenCode reads the project's opencode.json.
    assert Path((project / "ran-in").read_text().strip()).resolve() == project.resolve()


def test_other_models_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: GlobalConfig, project: Path
) -> None:
    models = ["scopecraft/local"] + [f"opencode/acme-free-{n}" for n in range(5)]
    _fake_opencode(tmp_path, monkeypatch, "printf '%s\\n' " + " ".join(models))
    check = doctor.check_opencode(config, project)
    assert check.status is Status.FAIL
    assert "5 model(s) that bypass the proxy" in check.detail
    assert "opencode/acme-free-0, opencode/acme-free-1, opencode/acme-free-2, ..." in check.detail
    assert "global OpenCode config" in check.fix


def test_a_tampered_config_fails_even_when_models_look_fine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: GlobalConfig, project: Path
) -> None:
    file = project / "opencode.json"
    data = json.loads(file.read_text())
    data["agents"]["title"]["model"] = {"providerID": "opencode", "model": "acme-free"}
    file.write_text(json.dumps(data))
    _fake_opencode(tmp_path, monkeypatch, "echo scopecraft/local")
    check = doctor.check_opencode(config, project)
    assert check.status is Status.FAIL
    assert "title" in check.detail


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("echo 'Error: Managed service port 1 is already in use' >&2; exit 1", "exit 1"),
        ("echo", "listed no models"),
    ],
)
def test_a_failing_opencode_is_a_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    config: GlobalConfig,
    project: Path,
    body: str,
    expected: str,
) -> None:
    _fake_opencode(tmp_path, monkeypatch, body)
    check = doctor.check_opencode(config, project)
    assert check.status is Status.WARN
    assert expected in check.detail


def test_a_hanging_opencode_times_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: GlobalConfig, project: Path
) -> None:
    _fake_opencode(tmp_path, monkeypatch, "exec sleep 5")
    monkeypatch.setattr(doctor, "OPENCODE_TIMEOUT_SECONDS", 0.3)
    check = doctor.check_opencode(config, project)
    assert check.status is Status.WARN
    assert "did not answer within 0.3 s" in check.detail


def test_no_opencode_on_path_is_a_warning(config: GlobalConfig, project: Path) -> None:
    check = doctor.check_opencode(config, project)  # conftest: find_opencode -> None
    assert check.status is Status.WARN
    assert "not on PATH" in check.detail


def test_no_opencode_json_and_comments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: GlobalConfig, project: Path
) -> None:
    _fake_opencode(tmp_path, monkeypatch, "echo scopecraft/local")
    file = project / "opencode.json"
    file.write_text("// hand-written\n" + file.read_text())
    check = doctor.check_opencode(config, project)
    assert check.status is Status.WARN
    assert "not plain JSON" in check.detail
    file.unlink()
    check = doctor.check_opencode(config, project)
    assert check.status is Status.WARN
    assert "no opencode.json" in check.detail


def test_outside_a_project_it_is_skipped(tmp_path: Path, config: GlobalConfig) -> None:
    assert doctor.check_opencode(config, tmp_path).status is Status.SKIP


def test_doctor_runs_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: GlobalConfig, project: Path
) -> None:
    _fake_opencode(tmp_path, monkeypatch, "echo scopecraft/local")
    down = httpx.MockTransport(lambda request: httpx.Response(503))
    monkeypatch.setattr(doctor, "new_http_client", lambda: httpx.Client(transport=down))
    names = [c.name for c in doctor.run_doctor(project, config_path=None)]
    assert "opencode" in names
    assert "redaction map" in names


# --- redaction map ------------------------------------------------------------------


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def test_map_outside_git_is_ok(config: GlobalConfig, project: Path) -> None:
    check = doctor.check_redaction_map(effective_config(config, load_project(project)))
    assert check.status is Status.OK


def test_map_ignored_by_inits_gitignore_is_ok(config: GlobalConfig, project: Path) -> None:
    _git(project, "init", "-q")
    check = doctor.check_redaction_map(effective_config(config, load_project(project)))
    assert check.status is Status.OK


def test_map_not_ignored_warns(config: GlobalConfig, project: Path) -> None:
    _git(project, "init", "-q")
    (project / ".scopecraft" / ".gitignore").unlink()
    check = doctor.check_redaction_map(effective_config(config, load_project(project)))
    assert check.status is Status.WARN
    assert "redaction_map_not_ignored" in check.detail
    assert ".gitignore" in check.fix
