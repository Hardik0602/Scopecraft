"""Tests for the CLI and `scopecraft doctor`. All HTTP is mocked."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from config_fixture import with_cloud, with_cloud_yaml, with_local, with_local_yaml
from scopecraft import __version__, doctor
from scopecraft.cli import app
from scopecraft.config import registry as reg
from scopecraft.config.models import GlobalConfig
from scopecraft.doctor import Status

FAKE_GSK_KEY = "gsk_FAKE00000000000000000000000000000000000000000000000000"
MODEL = "google/gemma-4-26b-a4b-qat"
PID = "acme-widget-1a2b"

runner = CliRunner()
Handler = Callable[[httpx.Request], httpx.Response]


def _models_ok(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/health":  # the proxy is running
        return _proxy_health(request)
    if request.url.path == "/api/v0/models":
        return _lmstudio_models(request)
    if request.url.path == "/cloud/status":
        return httpx.Response(200, json=_cloud_status())
    assert request.url.path == "/v1/models"
    return httpx.Response(200, json={"data": [{"id": MODEL}, {"id": "other-model"}]})


def _cloud_status(**overrides: Any) -> dict[str, Any]:
    """The proxy's /cloud/status reply when everything is fine."""
    data: dict[str, Any] = {
        "enabled": True,
        "provider": "acme-cloud",
        "models": ["acme/remote-large"],
        "keyVariable": "SCOPECRAFT_CLOUD_API_KEY",
        "keyPresent": True,
        "requireApproval": True,
        "approvalMode": "terminal",
        "pendingApprovals": 0,
        "usage": {"tokensLastDay": 1200, "maxTokensPerDay": 200000, "requestsLastDay": 3},
        "modelList": {
            "status": 200,
            "clientBlocked": False,
            "listed": {"acme/remote-large": True},
        },
    }
    data.update(overrides)
    return data


def _lmstudio_models(
    request: httpx.Request, state: str = "loaded", context: int | None = 16386
) -> httpx.Response:
    """LM Studio's /api/v0/models, shaped like the user's real reply on 2026-11-25."""
    assert str(request.url) == "http://127.0.0.1:1234/api/v0/models"
    gemma: dict[str, Any] = {"id": MODEL, "object": "model", "state": state}
    gemma["max_context_length"] = 262144
    if context is not None:
        gemma["loaded_context_length"] = context
    other = {"id": "qwen2.5-coder-14b-instruct-mlx", "state": "not-loaded"}
    return httpx.Response(200, json={"data": [gemma, other], "object": "list"})


def _lmstudio(**entry: Any) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v0/models":
            return _lmstudio_models(request, **entry)
        return _models_ok(request)

    return handler


def _proxy_health(request: httpx.Request, version: str = __version__) -> httpx.Response:
    assert str(request.url) == "http://127.0.0.1:8787/health"
    return httpx.Response(
        200, json={"status": "ok", "service": "scopecraft-proxy", "version": version}
    )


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
    path.write_text(with_local_yaml(with_cloud_yaml("instance:\n  release: brazil\n"), MODEL))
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
    assert f"serves {MODEL}, loaded with 16386 context" in result.output
    assert "[ OK ] proxy: running at http://127.0.0.1:8787" in result.output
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
    monkeypatch.setenv("SCOPECRAFT_CLOUD_API_KEY", FAKE_GSK_KEY)
    result = runner.invoke(app, ["doctor", "--project-dir", str(tmp_path)])
    assert "$SCOPECRAFT_CLOUD_API_KEY is set" in result.output
    assert FAKE_GSK_KEY not in result.output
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
    check = doctor.check_local_server(_LOCAL)
    assert check.status is Status.WARN
    assert "not reachable" in check.detail
    assert "16384" in check.fix


def test_local_server_model_not_loaded(mock_http: Callable[[Handler], None]) -> None:
    mock_http(lambda _r: httpx.Response(200, json={"data": [{"id": "qwen-other"}]}))
    check = doctor.check_local_server(_LOCAL)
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
    assert doctor.check_local_server(_LOCAL).status is Status.WARN


def test_loaded_with_enough_context(mock_http: Callable[[Handler], None]) -> None:
    check = doctor.check_local_server(_LOCAL)
    assert check.status is Status.OK
    assert check.detail.endswith(f"serves {MODEL}, loaded with 16386 context")


_LOCAL = GlobalConfig.model_validate(with_local(model=MODEL))
_UNMANAGED = GlobalConfig.model_validate({"local": {"model": MODEL, "manageLoading": False}})


def test_loaded_with_too_little_context(mock_http: Callable[[Handler], None]) -> None:
    mock_http(_lmstudio(context=8192))
    check = doctor.check_local_server(_UNMANAGED)
    assert check.status is Status.WARN
    assert "context length of 8192, below local.maxContextTokens (16384)" in check.detail
    assert "at least 16384" in check.fix
    assert "default" in check.fix
    # With the proxy managing loads (the default, M10b) it reloads it: not a problem.
    managed = doctor.check_local_server(_LOCAL)
    assert managed.status is Status.OK and "the proxy loads it" in managed.detail


def test_downloaded_but_not_loaded(mock_http: Callable[[Handler], None]) -> None:
    mock_http(_lmstudio(state="not-loaded", context=None))
    check = doctor.check_local_server(_UNMANAGED)
    assert check.status is Status.WARN
    assert "not loaded" in check.detail
    assert "default" in check.fix
    managed = doctor.check_local_server(_LOCAL)
    assert managed.status is Status.OK
    assert "not loaded yet; the proxy loads it with a context length of 16384" in managed.detail


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(404, text="not found"),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"data": [{"id": "other-model", "state": "loaded"}]}),
        httpx.Response(200, json={"data": [{"id": MODEL, "state": "loaded"}]}),
        httpx.Response(200, json={"data": [{"id": MODEL}]}),
    ],
)
def test_context_unknown_is_not_a_problem(
    mock_http: Callable[[Handler], None], reply: httpx.Response
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return reply if request.url.path == "/api/v0/models" else _models_ok(request)

    mock_http(handler)
    check = doctor.check_local_server(_LOCAL)
    assert check.status is Status.OK
    assert "loaded context length not checked" in check.detail


def test_endpoint_without_v1_skips_the_context_check(
    mock_http: Callable[[Handler], None],
) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(200, json={"data": [{"id": MODEL}]})

    mock_http(handler)
    config = GlobalConfig.model_validate(
        {"local": {"model": MODEL, "endpoint": "http://127.0.0.1:9000/openai"}}
    )
    check = doctor.check_local_server(config)
    assert check.status is Status.OK
    assert seen == ["/openai/models"]


def test_proxy_running(mock_http: Callable[[Handler], None]) -> None:
    mock_http(_proxy_health)
    check = doctor.check_proxy(GlobalConfig())
    assert check.status is Status.OK
    assert check.detail == f"running at http://127.0.0.1:8787 (version {__version__})"


def test_proxy_not_running_is_a_warning(mock_http: Callable[[Handler], None]) -> None:
    mock_http(_refused)
    check = doctor.check_proxy(GlobalConfig())
    assert check.status is Status.WARN
    assert "not running" in check.detail
    assert "scopecraft proxy start" in check.fix


def test_proxy_old_version_asks_for_restart(mock_http: Callable[[Handler], None]) -> None:
    mock_http(lambda r: _proxy_health(r, version="0.0.1"))
    check = doctor.check_proxy(GlobalConfig())
    assert check.status is Status.WARN
    assert "0.0.1" in check.detail
    assert "restart" in check.fix


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(404, text="not found"),
        httpx.Response(200, text="<html>other app</html>"),
        httpx.Response(200, json={"status": "ok"}),
    ],
)
def test_other_program_on_the_proxy_port(
    mock_http: Callable[[Handler], None], response: httpx.Response
) -> None:
    mock_http(lambda _r: response)
    check = doctor.check_proxy(GlobalConfig())
    assert check.status is Status.WARN
    assert "something other than the scopecraft proxy" in check.detail
    assert "8787" in check.fix


def test_proxy_ipv6_listen_url(mock_http: Callable[[Handler], None]) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        raise httpx.ConnectError("refused", request=request)

    mock_http(handler)
    doctor.check_proxy(GlobalConfig.model_validate({"proxy": {"listen": "[::1]:9000"}}))
    assert seen == ["http://[::1]:9000/health"]


def test_cloud_key_missing_and_disabled() -> None:
    env_mode = GlobalConfig.model_validate(with_cloud({"cloud": {"apiKeyKeychainService": ""}}))
    missing = doctor.check_cloud_key(env_mode)
    assert missing.status is Status.WARN
    assert "SCOPECRAFT_CLOUD_API_KEY" in missing.detail
    disabled = doctor.check_cloud_key(GlobalConfig.model_validate({"cloud": {"enabled": False}}))
    assert disabled.status is Status.SKIP


def test_cloud_key_uses_configured_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ACME_TEST_KEY", "gsk_FAKE0000000000000000000000000000000000")
    config = GlobalConfig.model_validate(
        with_cloud({"cloud": {"apiKeyEnv": "ACME_TEST_KEY", "apiKeyKeychainService": ""}})
    )
    check = doctor.check_cloud_key(config)
    assert check.status is Status.OK
    assert "FAKE" not in check.format()


def test_cloud_key_from_the_keychain_is_not_read_by_doctor() -> None:
    """M9 (F7): the proxy reads the Keychain; doctor only says so (no prompt, no key)."""
    check = doctor.check_cloud_key(GlobalConfig.model_validate(with_cloud()))
    assert check.status is Status.OK
    assert "Keychain item 'scopecraft-cloud'" in check.detail and "not checked here" in check.detail


def test_cloud_key_variable_set_while_the_keychain_is_used_warns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SCOPECRAFT_CLOUD_API_KEY", "gsk_FAKE0000000000000000000000000000000000")
    check = doctor.check_cloud_key(GlobalConfig.model_validate(with_cloud()))
    assert check.status is Status.WARN
    assert "can be read by other programs" in check.detail
    assert "FAKE" not in check.format()


def test_missing_redaction_profile_warns(isolated_env: Path, tmp_path: Path) -> None:
    checks = _by_name(doctor.check_project_and_profile(GlobalConfig(), tmp_path))
    assert checks["redaction profile"].status is Status.WARN
    assert checks["project"].status is Status.SKIP


def test_valid_redaction_profile_is_ok(isolated_env: Path, tmp_path: Path) -> None:
    profile = tmp_path / "profile.yaml"
    profile.write_text("terms: [Acme Widgets]\ntermWords: [acme]\n")
    config = GlobalConfig.model_validate({"redaction": {"defaultProfile": str(profile)}})
    checks = _by_name(doctor.check_project_and_profile(config, tmp_path))
    assert checks["redaction profile"].status is Status.OK


def test_invalid_redaction_profile_fails_without_echoing_values(
    isolated_env: Path, tmp_path: Path
) -> None:
    profile = tmp_path / "profile.yaml"
    profile.write_text("terms: [Initech, '']\ntermz: [Globex]\n")
    config = GlobalConfig.model_validate({"redaction": {"defaultProfile": str(profile)}})
    check = _by_name(doctor.check_project_and_profile(config, tmp_path))["redaction profile"]
    assert check.status is Status.FAIL
    assert "terms" in check.detail and "unknown key" in check.detail
    assert "termz" not in check.detail  # unknown key names are not shown
    assert "Initech" not in check.detail and "Globex" not in check.detail
    assert "default.example.yaml" in check.fix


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


# --- cloud (M6): asked through the running proxy ------------------------------------


def _cloud_check(
    mock_http: Callable[[Handler], None],
    reply: httpx.Response | Exception,
    config: dict[str, Any] | None = None,
) -> doctor.Check:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert str(request.url) == "http://127.0.0.1:8787/cloud/status"
        if isinstance(reply, Exception):
            raise reply
        return reply

    mock_http(handler)
    check = doctor.check_cloud(GlobalConfig.model_validate(with_cloud(config)))
    assert all(r.url.host == "127.0.0.1" for r in seen)  # doctor never calls the provider
    return check


def test_cloud_ok(mock_http: Callable[[Handler], None]) -> None:
    check = _cloud_check(mock_http, httpx.Response(200, json=_cloud_status()))
    assert check.status is doctor.Status.OK
    assert "acme/remote-large" in check.detail and "1200 of 200000" in check.detail


def test_no_main_model_fails_with_the_fix() -> None:
    check = doctor.check_local_server(GlobalConfig())
    assert check.status is doctor.Status.FAIL
    assert "no main local model is set" in check.detail
    assert "scopecraft models set --main" in check.fix


def test_cloud_disabled_is_skipped(mock_http: Callable[[Handler], None]) -> None:
    mock_http(_refused)
    check = doctor.check_cloud(GlobalConfig.model_validate({"cloud": {"enabled": False}}))
    assert check.status is doctor.Status.SKIP


def test_no_provider_set_up_is_skipped_without_asking_anyone(
    mock_http: Callable[[Handler], None],
) -> None:
    mock_http(_refused)  # neither the proxy nor anything else is asked
    cloud = doctor.check_cloud(GlobalConfig())
    assert cloud.status is doctor.Status.SKIP
    assert "no cloud provider set up" in cloud.detail and "scopecraft models set" in cloud.fix
    key = doctor.check_cloud_key(GlobalConfig())
    assert key.status is doctor.Status.SKIP and "no key is needed" in key.detail


def test_cloud_skipped_when_the_proxy_is_not_running(mock_http: Callable[[Handler], None]) -> None:
    check = _cloud_check(mock_http, httpx.ConnectError("refused"))
    assert check.status is doctor.Status.SKIP and "proxy start" in check.fix


def test_cloud_key_missing_in_the_proxy(mock_http: Callable[[Handler], None]) -> None:
    reply = httpx.Response(200, json=_cloud_status(keyPresent=False, modelList=None))
    check = _cloud_check(mock_http, reply)
    assert check.status is doctor.Status.WARN and "Keychain item 'scopecraft-cloud'" in check.detail


def test_cloud_model_not_listed_fails(mock_http: Callable[[Handler], None]) -> None:
    listing = {
        "status": 200,
        "clientBlocked": False,
        "listed": {"acme/remote-large": True, "acme/remote-small": False},
    }
    reply = httpx.Response(200, json=_cloud_status(modelList=listing))
    check = _cloud_check(mock_http, reply, {"cloud": {"fallbackModels": ["acme/remote-small"]}})
    assert check.status is doctor.Status.FAIL
    assert "acme/remote-small" in check.detail and "acme/remote-large" not in check.detail


def test_cloud_key_rejected_fails(mock_http: Callable[[Handler], None]) -> None:
    listing = {"status": 401, "clientBlocked": False, "listed": {}}
    check = _cloud_check(mock_http, httpx.Response(200, json=_cloud_status(modelList=listing)))
    assert check.status is doctor.Status.FAIL and "401" in check.detail


def test_cloud_firewall_block_is_not_a_key_problem(mock_http: Callable[[Handler], None]) -> None:
    listing = {"status": 403, "clientBlocked": True, "listed": {}}
    check = _cloud_check(mock_http, httpx.Response(200, json=_cloud_status(modelList=listing)))
    assert check.status is doctor.Status.FAIL and "not a key or model problem" in check.detail


def test_cloud_provider_unreachable(mock_http: Callable[[Handler], None]) -> None:
    listing = {
        "error": "unreachable",
        "message": "the cloud provider (acme-cloud) is not reachable",
    }
    check = _cloud_check(mock_http, httpx.Response(200, json=_cloud_status(modelList=listing)))
    assert check.status is doctor.Status.WARN and "not reachable" in check.detail


def test_cloud_old_proxy_without_the_endpoint(mock_http: Callable[[Handler], None]) -> None:
    check = _cloud_check(mock_http, httpx.Response(404, json={"error": {}}))
    assert check.status is doctor.Status.WARN and "restart" in check.fix


def test_cloud_status_sends_the_local_token(mock_http: Callable[[Handler], None]) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_cloud_status())

    mock_http(handler)
    doctor.check_cloud(
        GlobalConfig.model_validate(with_cloud({"proxy": {"localToken": "local-FAKE-token-001"}}))
    )
    assert seen[0].headers["X-Scopecraft-Token"] == "local-FAKE-token-001"


def test_doctor_in_the_home_folder_is_not_a_project(
    config_file: Path, isolated_env: Path, mock_http: Callable[[Handler], None]
) -> None:
    """M9 (user-run 2026-11-30): in the home folder doctor reported a failed project at
    ~/.scopecraft/project.json and suggested `scopecraft init` there."""
    assert (isolated_env / ".scopecraft").is_dir()  # the global folder exists
    result = runner.invoke(app, ["doctor", "--project-dir", str(isolated_env)])
    assert "[FAIL] project" not in result.output
    assert "[SKIP] project" in result.output and "is your home folder" in result.output
    assert "global settings" in result.output


# --- the second local model (D23) --------------------------------------------------------


def _with_second(second: str) -> GlobalConfig:
    return GlobalConfig.model_validate({"local": {"model": MODEL, "secondModel": second}})


def test_second_model_served_is_ok(mock_http: Callable[[Handler], None]) -> None:
    check = doctor.check_second_model(_with_second("other-model"))
    assert check.status is Status.OK and "other-model" in check.detail


def test_second_model_not_served_is_a_warning(mock_http: Callable[[Handler], None]) -> None:
    check = doctor.check_second_model(_with_second("acme/local-light-14b"))
    assert check.status is Status.WARN
    assert "scopecraft models set" in check.fix


def test_second_model_skipped_when_unreachable_or_unset(
    mock_http: Callable[[Handler], None],
) -> None:
    mock_http(_refused)
    assert doctor.check_second_model(_with_second("other-model")).status is Status.SKIP
    assert doctor.check_second_model(GlobalConfig()).status is Status.SKIP


def test_doctor_lists_the_second_model_only_when_set(
    config_file: Path, tmp_path: Path, mock_http: Callable[[Handler], None]
) -> None:
    names = [c.name for c in doctor.run_doctor(tmp_path, config_path=config_file)]
    assert "second local model" not in names
    config_file.write_text(f"local:\n  model: {MODEL}\n  secondModel: other-model\n")
    checks = _by_name(doctor.run_doctor(tmp_path, config_path=config_file))
    assert checks["second local model"].status is Status.OK
