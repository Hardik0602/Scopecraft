"""Tests for the CLI and `scopecraft doctor`. All HTTP is mocked."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from scopecraft import __version__, doctor
from scopecraft.cli import app
from scopecraft.config import registry as reg
from scopecraft.config.models import GlobalConfig
from scopecraft.doctor import Status

FAKE_GROQ_KEY = "gsk_FAKE00000000000000000000000000000000000000000000000000"
MODEL = "gemma-4-26b-a4b-it-qat-mlx"
PID = "acme-widget-1a2b"

runner = CliRunner()
Handler = Callable[[httpx.Request], httpx.Response]


def _models_ok(request: httpx.Request) -> httpx.Response:
    assert request.url.path == "/v1/models"
    return httpx.Response(200, json={"data": [{"id": MODEL}, {"id": "other-model"}]})


def _refused(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("connection refused", request=request)


@pytest.fixture
def mock_http(monkeypatch: pytest.MonkeyPatch) -> Callable[[Handler], None]:
    def install(handler: Handler) -> None:
        monkeypatch.setattr(
            doctor,
            "new_http_client",
            lambda: httpx.Client(transport=httpx.MockTransport(handler)),
        )

    install(_models_ok)
    return install


@pytest.fixture
def config_file(isolated_env: Path) -> Path:
    """A valid global config under the fake HOME, with the profile outside git."""
    home = isolated_env / ".scopecraft"
    (home / "redaction").mkdir(parents=True)
    (home / "redaction" / "default.yaml").write_text("terms: []\n")
    path = home / "config.yaml"
    path.write_text("instance:\n  release: brazil\n")
    return path


def _project(root: Path, **overrides: Any) -> Path:
    data = {"projectId": PID, "projectName": "Acme Widgets", "allowCloud": True}
    data.update(overrides)
    (root / ".scopecraft").mkdir(parents=True, exist_ok=True)
    (root / ".scopecraft" / "project.json").write_text(json.dumps(data))
    return root


def _by_name(checks: list[doctor.Check]) -> dict[str, doctor.Check]:
    return {c.name: c for c in checks}


# --- CLI basics --------------------------------------------------------------------


def test_version() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.output


def test_help_lists_doctor() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "doctor" in result.output


def test_doctor_all_ok(
    config_file: Path, tmp_path: Path, mock_http: Callable[[Handler], None]
) -> None:
    root = _project(tmp_path / "proj")
    reg.register(PID, root)
    result = runner.invoke(app, ["doctor", "--project-dir", str(root)])
    assert result.exit_code == 0, result.output
    assert "0 failed" in result.output
    assert f"serves {MODEL}" in result.output
    assert "Acme Widgets (acme-widget-1a2b), release brazil" in result.output
    assert "cloud allowed by its settings" in result.output


def test_doctor_missing_config_fails_without_traceback(
    isolated_env: Path, tmp_path: Path, mock_http: Callable[[Handler], None]
) -> None:
    result = runner.invoke(app, ["doctor", "--project-dir", str(tmp_path)])
    assert result.exit_code == 1
    assert "file not found" in result.output
    assert "config.example.yaml" in result.output
    assert "Traceback" not in result.output
    assert "[SKIP] local model server" in result.output


def test_doctor_invalid_config_shows_field(
    config_file: Path, tmp_path: Path, mock_http: Callable[[Handler], None]
) -> None:
    config_file.write_text("cloud:\n  approvalTimeoutSeconds: 0\n")
    result = runner.invoke(app, ["doctor", "--project-dir", str(tmp_path)])
    assert result.exit_code == 1
    assert "cloud.approvalTimeoutSeconds" in result.output


def test_doctor_never_prints_key_value(
    config_file: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mock_http: Callable[[Handler], None],
) -> None:
    monkeypatch.setenv("GROQ_API_KEY", FAKE_GROQ_KEY)
    result = runner.invoke(app, ["doctor", "--project-dir", str(tmp_path)])
    assert "$GROQ_API_KEY is set" in result.output
    assert FAKE_GROQ_KEY not in result.output
    assert "FAKE000" not in result.output


def test_doctor_invalid_project_fails(
    config_file: Path, tmp_path: Path, mock_http: Callable[[Handler], None]
) -> None:
    root = _project(tmp_path / "proj", allowCloud="yes")
    result = runner.invoke(app, ["doctor", "--project-dir", str(root)])
    assert result.exit_code == 1
    assert "treated as confidential, cloud blocked" in result.output
    assert "allowCloud" in result.output


# --- individual checks ------------------------------------------------------------


def test_local_server_unreachable_is_warning(mock_http: Callable[[Handler], None]) -> None:
    mock_http(_refused)
    check = doctor.check_local_server(GlobalConfig())
    assert check.status is Status.WARN
    assert "not reachable" in check.detail
    assert "16384" in check.fix


def test_local_server_model_not_loaded(mock_http: Callable[[Handler], None]) -> None:
    mock_http(lambda _r: httpx.Response(200, json={"data": [{"id": "qwen-other"}]}))
    check = doctor.check_local_server(GlobalConfig())
    assert check.status is Status.WARN
    assert "not listed" in check.detail
    assert "qwen-other" in check.detail


@pytest.mark.parametrize(
    "response",
    [httpx.Response(500), httpx.Response(200, text="not json"), httpx.Response(200, json=[1])],
)
def test_local_server_bad_replies(
    mock_http: Callable[[Handler], None], response: httpx.Response
) -> None:
    mock_http(lambda _r: response)
    assert doctor.check_local_server(GlobalConfig()).status is Status.WARN


def test_cloud_key_missing_and_disabled() -> None:
    missing = doctor.check_cloud_key(GlobalConfig())
    assert missing.status is Status.WARN
    assert "GROQ_API_KEY" in missing.detail
    disabled = doctor.check_cloud_key(GlobalConfig.model_validate({"cloud": {"enabled": False}}))
    assert disabled.status is Status.SKIP


def test_cloud_key_uses_configured_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ACME_TEST_KEY", "gsk_FAKE0000000000000000000000000000000000")
    config = GlobalConfig.model_validate({"cloud": {"apiKeyEnv": "ACME_TEST_KEY"}})
    check = doctor.check_cloud_key(config)
    assert check.status is Status.OK
    assert "FAKE" not in check.format()


def test_missing_redaction_profile_warns(isolated_env: Path, tmp_path: Path) -> None:
    checks = _by_name(doctor.check_project_and_profile(GlobalConfig(), tmp_path))
    assert checks["redaction profile"].status is Status.WARN
    assert checks["project"].status is Status.SKIP


def test_unregistered_project_warns(config_file: Path, tmp_path: Path) -> None:
    root = _project(tmp_path / "proj")
    checks = _by_name(doctor.check_project_and_profile(GlobalConfig(), root))
    assert checks["project"].status is Status.WARN
    assert "not registered" in checks["project"].detail


def test_registry_checks(isolated_env: Path, tmp_path: Path) -> None:
    assert doctor.check_registry().status is Status.OK
    reg.register(PID, tmp_path / "gone")
    stale = doctor.check_registry()
    assert stale.status is Status.WARN
    assert PID in stale.detail
    (isolated_env / ".scopecraft" / "projects.json").write_text("{broken")
    broken = doctor.check_registry()
    assert broken.status is Status.FAIL
    assert "cloud blocked" in broken.detail


def test_git_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("shutil.which", lambda _name: None)
    assert doctor.check_git().status is Status.FAIL


def test_python_check_ok() -> None:
    assert doctor.check_python().status is Status.OK
