"""Tests for `scopecraft setup` and `scopecraft models` (D23). LM Studio and the proxy are
faked: no test talks to a real server."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from scopecraft import cli, models_setup
from scopecraft.cli import app
from scopecraft.config import registry as reg
from scopecraft.config.loader import load_global
from scopecraft.config.models import GlobalConfig
from scopecraft.models_setup import ModelChoice, running_models, served_models
from scopecraft.opencode_config import build_opencode_config, render_opencode_config

runner = CliRunner()
MAIN = "acme/local-main-26b"
LIGHT = "acme/local-light-14b"
SERVED = [MAIN, LIGHT]
PID = "p-acme0001"


@pytest.fixture
def fake_servers(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    """What LM Studio serves and what the proxy runs; tests change the values."""
    state: dict[str, object] = {"served": list(SERVED), "running": None}
    monkeypatch.setattr(cli, "served_models", lambda endpoint: state["served"])
    monkeypatch.setattr(cli, "running_models", lambda config: state["running"])
    return state


def _terminal(monkeypatch: pytest.MonkeyPatch, value: bool = True) -> None:
    monkeypatch.setattr(cli, "_stdin_is_terminal", lambda: value)


def _config_path(home: Path) -> Path:
    return home / ".scopecraft" / "config.yaml"


# --- scopecraft setup -------------------------------------------------------------------


def test_setup_asks_and_writes_a_private_config(
    isolated_env: Path, fake_servers: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    _terminal(monkeypatch)
    # release, main (number 1), second (number 2), cloud (default)
    result = runner.invoke(app, ["setup"], input="zurich\n1\n2\n\n")
    assert result.exit_code == 0, result.output
    assert "1. acme/local-main-26b" in result.output
    path = _config_path(isolated_env)
    config = load_global(path)
    assert config.instance.release == "zurich"
    assert (config.local.model, config.local.second_model) == (MAIN, LIGHT)
    assert config.cloud.model == "openai/gpt-oss-120b"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    profile = path.parent / "redaction" / "default.yaml"
    assert profile.is_file() and stat.S_IMODE(profile.stat().st_mode) == 0o600
    # The template's comments are kept.
    assert "# Copy to ~/.scopecraft/config.yaml" in path.read_text()


def test_setup_accepts_typed_ids_and_no_second_model(
    isolated_env: Path, fake_servers: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    _terminal(monkeypatch)
    fake_servers["served"] = None  # LM Studio off
    result = runner.invoke(app, ["setup"], input="\nacme/typed-model\n-\nopenai/gpt-oss-20b\n")
    assert result.exit_code == 0, result.output
    assert "LM Studio is not answering" in result.output
    config = load_global(_config_path(isolated_env))
    assert (config.local.model, config.local.second_model) == ("acme/typed-model", None)
    assert config.cloud.model == "openai/gpt-oss-20b"


def test_setup_asks_again_after_a_bad_answer(
    isolated_env: Path, fake_servers: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    _terminal(monkeypatch)
    result = runner.invoke(app, ["setup"], input="\n9\nacme bad id\n1\n-\n\n")
    assert result.exit_code == 0, result.output
    assert "Pick a number from 1 to 2" in result.output
    assert "has no spaces" in result.output
    assert load_global(_config_path(isolated_env)).local.model == MAIN


def test_setup_with_flags_needs_no_terminal(
    isolated_env: Path, fake_servers: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    _terminal(monkeypatch, False)
    result = runner.invoke(
        app, ["setup", "--yes", "--main", MAIN, "--second", LIGHT, "--release", "brazil"]
    )
    assert result.exit_code == 0, result.output
    assert load_global(_config_path(isolated_env)).local.second_model == LIGHT
    assert runner.invoke(app, ["setup"]).exit_code == 1  # no terminal, no --yes


def test_setup_never_overwrites_an_existing_config(
    isolated_env: Path, fake_servers: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    _terminal(monkeypatch, False)
    path = _config_path(isolated_env)
    path.parent.mkdir()
    path.write_text("local:\n  model: acme/mine\n")
    result = runner.invoke(app, ["setup", "--yes", "--main", MAIN])
    assert result.exit_code == 1
    assert "scopecraft models set" in result.output
    assert path.read_text() == "local:\n  model: acme/mine\n"


def test_setup_refuses_an_invalid_choice_and_writes_nothing(
    isolated_env: Path, fake_servers: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    _terminal(monkeypatch, False)
    result = runner.invoke(app, ["setup", "--yes", "--main", MAIN, "--second", MAIN])
    assert result.exit_code == 1
    assert "secondModel must differ" in result.output
    assert not _config_path(isolated_env).exists()


# --- scopecraft models ------------------------------------------------------------------


def _setup(home: Path) -> Path:
    result = runner.invoke(app, ["setup", "--yes", "--main", MAIN])
    assert result.exit_code == 0, result.output
    return _config_path(home)


def _project(tmp_path: Path, config: GlobalConfig) -> Path:
    root = tmp_path / "acme-widgets"
    (root / ".scopecraft").mkdir(parents=True)
    data = build_opencode_config(config, PID, root, [sys.executable, "-m", "scopecraft"])
    (root / "opencode.json").write_text(render_opencode_config(data))
    reg.register(PID, root)
    return root


def test_models_set_with_flags_updates_config_and_projects(
    isolated_env: Path,
    tmp_path: Path,
    fake_servers: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _terminal(monkeypatch, False)
    path = _setup(isolated_env)
    root = _project(tmp_path, load_global(path))
    result = runner.invoke(app, ["models", "set", "--second", LIGHT])
    assert result.exit_code == 0, result.output
    config = load_global(path)
    assert (config.local.model, config.local.second_model) == (MAIN, LIGHT)
    assert (path.parent / "config.yaml.bak").is_file()
    assert f"{root / 'opencode.json'}: updated" in result.output
    models = json.loads((root / "opencode.json").read_text())["providers"]["scopecraft"]["models"]
    assert list(models) == ["local", "local2", "loaded"]
    assert "restart the proxy" in result.output

    result = runner.invoke(app, ["models", "set", "--no-second", "--cloud", "openai/gpt-oss-20b"])
    assert result.exit_code == 0, result.output
    config = load_global(path)
    assert (config.local.second_model, config.cloud.model) == (None, "openai/gpt-oss-20b")
    models = json.loads((root / "opencode.json").read_text())["providers"]["scopecraft"]["models"]
    assert list(models) == ["local", "loaded"]


def test_models_set_asks_with_current_values_as_defaults(
    isolated_env: Path, fake_servers: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    _terminal(monkeypatch, False)
    path = _setup(isolated_env)
    _terminal(monkeypatch)
    result = runner.invoke(app, ["models", "set"], input="\n2\n\n")
    assert result.exit_code == 0, result.output
    config = load_global(path)
    assert (config.local.model, config.local.second_model) == (MAIN, LIGHT)
    result = runner.invoke(app, ["models", "set"], input="\n\n\n")
    assert "No change to the models." in result.output


def test_models_set_prints_the_entry_for_a_file_it_cannot_update(
    isolated_env: Path,
    tmp_path: Path,
    fake_servers: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _terminal(monkeypatch, False)
    path = _setup(isolated_env)
    root = _project(tmp_path, load_global(path))
    (root / "opencode.json").write_text("{ // hand-edited\n}")
    result = runner.invoke(app, ["models", "set", "--second", LIGHT])
    assert result.exit_code == 0, result.output
    assert "skipped" in result.output and '"local2"' in result.output
    assert (root / "opencode.json").read_text() == "{ // hand-edited\n}"


def test_models_set_conflicting_flags_and_no_terminal(
    isolated_env: Path, fake_servers: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    _terminal(monkeypatch, False)
    _setup(isolated_env)
    assert runner.invoke(app, ["models", "set", "--second", LIGHT, "--no-second"]).exit_code == 1
    result = runner.invoke(app, ["models", "set"])
    assert result.exit_code == 1 and "no terminal" in result.output


def test_models_show_reports_served_and_proxy_state(
    isolated_env: Path, fake_servers: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    _terminal(monkeypatch, False)
    _setup(isolated_env)
    fake_servers["served"] = [LIGHT]
    result = runner.invoke(app, ["models"])
    assert result.exit_code == 0, result.output
    assert f"main local model:   {MAIN}  (NOT served by LM Studio)" in result.output
    assert "second local model: none" in result.output
    assert "proxy: not running" in result.output
    fake_servers["running"] = ModelChoice(MAIN, None, "openai/gpt-oss-120b")
    assert "proxy: running with these models" in runner.invoke(app, ["models", "show"]).output
    fake_servers["running"] = ModelChoice("acme/old", None, "openai/gpt-oss-120b")
    assert "restart it" in runner.invoke(app, ["models", "show"]).output


# --- probes -----------------------------------------------------------------------------


def test_served_models_leaves_out_embedding_models_and_handles_errors() -> None:
    def lmstudio(request: httpx.Request) -> httpx.Response:
        ids = [MAIN, "text-embedding-nomic-embed-text-v1.5"]
        return httpx.Response(200, json={"data": [{"id": i} for i in ids]})

    with httpx.Client(transport=httpx.MockTransport(lmstudio)) as client:
        assert served_models("http://127.0.0.1:1234/v1", client) == [MAIN]

    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with httpx.Client(transport=httpx.MockTransport(broken)) as client:
        assert served_models("http://127.0.0.1:1234/v1", client) is None


def test_running_models_reads_the_proxy_status() -> None:
    def proxy(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/cloud/status"
        return httpx.Response(
            200,
            json={"models": ["openai/gpt-oss-120b"], "localModels": {"main": MAIN, "second": None}},
        )

    with httpx.Client(transport=httpx.MockTransport(proxy)) as client:
        assert running_models(GlobalConfig(), client) == ModelChoice(
            MAIN, None, "openai/gpt-oss-120b"
        )

    def old_proxy(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"models": ["openai/gpt-oss-120b"]})

    with httpx.Client(transport=httpx.MockTransport(old_proxy)) as client:
        assert running_models(GlobalConfig(), client) is None


def test_templates_are_found() -> None:
    assert "secondModel:" in models_setup.template_text(models_setup.CONFIG_TEMPLATE)
    assert models_setup.template_text(models_setup.REDACTION_TEMPLATE)


def test_setup_with_scopecraft_config_leaves_that_folder_alone(
    isolated_env: Path,
    tmp_path: Path,
    fake_servers: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Security review M10, finding 1: an overridden config folder is not locked to 0700,
    and the redaction template goes where the proxy reads it, not next to the config."""
    _terminal(monkeypatch, False)
    folder = tmp_path / "acme-dotfiles"
    folder.mkdir()
    folder.chmod(0o755)
    monkeypatch.setenv("SCOPECRAFT_CONFIG", str(folder / "scopecraft.yaml"))
    result = runner.invoke(app, ["setup", "--yes", "--main", MAIN])
    assert result.exit_code == 0, result.output
    assert (folder / "scopecraft.yaml").is_file()
    assert stat.S_IMODE(folder.stat().st_mode) == 0o755
    assert not (folder / "redaction").exists()
    profile = isolated_env / ".scopecraft" / "redaction" / "default.yaml"
    assert profile.is_file() and stat.S_IMODE(profile.stat().st_mode) == 0o600
    assert stat.S_IMODE(profile.parent.stat().st_mode) == 0o700
    assert f"Redaction profile: {profile} (created from the template)" in result.output


def test_setup_keeps_an_existing_redaction_profile(
    isolated_env: Path, fake_servers: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    _terminal(monkeypatch, False)
    profile = isolated_env / ".scopecraft" / "redaction" / "default.yaml"
    profile.parent.mkdir(parents=True)
    profile.write_text("terms:\n  - Acme Widgets\n")
    result = runner.invoke(app, ["setup", "--yes", "--main", MAIN])
    assert result.exit_code == 0, result.output
    assert profile.read_text() == "terms:\n  - Acme Widgets\n"
    assert "(already there, kept)" in result.output
