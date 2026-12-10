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

from config_fixture import TEST_BASE_URL, TEST_FALLBACK, TEST_MODEL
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
    # release, main (number 1), second (number 2), cloud address (default: none)
    result = runner.invoke(app, ["setup"], input="zurich\n1\n2\n\n")
    assert result.exit_code == 0, result.output
    assert "1. acme/local-main-26b" in result.output
    path = _config_path(isolated_env)
    config = load_global(path)
    assert config.instance.release == "zurich"
    assert (config.local.model, config.local.second_model) == (MAIN, LIGHT)
    # No provider is built in: without an address the cloud stays off.
    assert not config.cloud.configured
    assert "cloud model:        none (everything stays local)" in result.output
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
    answers = f"\nacme/typed-model\n-\n{TEST_BASE_URL}\n{TEST_FALLBACK}\n"
    result = runner.invoke(app, ["setup"], input=answers)
    assert result.exit_code == 0, result.output
    assert "LM Studio is not answering" in result.output
    config = load_global(_config_path(isolated_env))
    assert (config.local.model, config.local.second_model) == ("acme/typed-model", None)
    assert (config.cloud.base_url, config.cloud.model) == (TEST_BASE_URL, TEST_FALLBACK)
    assert config.cloud.provider == "api.cloud.example"  # named after the address's host
    assert "Keychain item 'scopecraft-cloud'" in result.output  # where to put your own key


def test_setup_asks_again_after_a_bad_answer(
    isolated_env: Path, fake_servers: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    _terminal(monkeypatch)
    result = runner.invoke(app, ["setup"], input="\n9\nacme bad id\n1\n-\n\n")
    assert result.exit_code == 0, result.output
    assert "Pick a number from 1 to 2" in result.output
    assert "has no spaces" in result.output
    assert load_global(_config_path(isolated_env)).local.model == MAIN


def test_setup_suggests_a_model_lm_studio_serves(
    isolated_env: Path, fake_servers: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The default main model is suggested only when LM Studio serves it; otherwise
    Return picks the first model it serves, never one that would fail to load."""
    _terminal(monkeypatch)
    # release, main (Return), second (none), cloud address (none)
    result = runner.invoke(app, ["setup"], input="\n\n-\n\n")
    assert result.exit_code == 0, result.output
    assert f"Main local model (number or id) [{MAIN}]" in result.output
    assert load_global(_config_path(isolated_env)).local.model == MAIN
    assert "not served by LM Studio" not in result.output


def test_no_local_model_is_built_in() -> None:
    assert GlobalConfig().local.model == ""


def test_setup_needs_a_typed_model_when_lm_studio_is_off(
    isolated_env: Path, fake_servers: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_servers["served"] = None
    _terminal(monkeypatch)
    # release, main (Return: no suggestion, so it asks again), main typed, second, cloud
    result = runner.invoke(app, ["setup"], input="\n\nacme/typed-model\n-\n\n")
    assert result.exit_code == 0, result.output
    assert "Pick a model: type its number from the list, or its id." in result.output
    assert load_global(_config_path(isolated_env)).local.model == "acme/typed-model"


def test_setup_yes_needs_main(
    isolated_env: Path, fake_servers: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    _terminal(monkeypatch, False)
    result = runner.invoke(app, ["setup", "--yes"])
    assert result.exit_code == 1
    assert "no main local model given" in result.output
    assert f"one LM Studio serves, e.g. {MAIN}, {LIGHT}" in result.output
    assert not _config_path(isolated_env).exists()
    fake_servers["served"] = None  # LM Studio off: the same, without a list
    result = runner.invoke(app, ["setup", "--yes"])
    assert result.exit_code == 1 and "Pass --main with its id (" in result.output
    assert not _config_path(isolated_env).exists()


def test_commands_that_need_a_main_model_say_how_to_set_one(
    isolated_env: Path, tmp_path: Path, fake_servers: dict[str, object]
) -> None:
    path = _config_path(isolated_env)
    path.parent.mkdir()
    path.write_text("instance:\n  release: brazil\n")  # no local.model
    for args in (["proxy", "start"], ["init", "--project-dir", str(tmp_path), "--yes"]):
        result = runner.invoke(app, args)
        assert result.exit_code == 1, args
        assert "no main local model is set" in result.output
        assert "scopecraft models set --main <id>" in result.output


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


@pytest.mark.parametrize(
    ("flags", "message"),
    [
        (["--cloud", TEST_MODEL], "--cloud-url"),
        (["--cloud-url", TEST_BASE_URL], "--cloud"),
        (["--cloud-url", "http://api.cloud.example/v1", "--cloud", TEST_MODEL], "https"),
        (["--no-cloud", "--cloud", TEST_MODEL], "not both"),
    ],
)
def test_setup_refuses_an_incomplete_cloud_choice(
    isolated_env: Path,
    fake_servers: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
    flags: list[str],
    message: str,
) -> None:
    _terminal(monkeypatch, False)
    result = runner.invoke(app, ["setup", "--yes", "--main", MAIN, *flags])
    assert result.exit_code == 1
    assert message in result.output
    assert not _config_path(isolated_env).exists()


def test_setup_with_your_own_cloud_provider(
    isolated_env: Path, fake_servers: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    _terminal(monkeypatch, False)
    flags = ["--main", MAIN, "--cloud-url", TEST_BASE_URL, "--cloud", TEST_MODEL]
    result = runner.invoke(app, ["setup", "--yes", *flags])
    assert result.exit_code == 0, result.output
    config = load_global(_config_path(isolated_env))
    assert config.cloud.configured and config.cloud.models == (TEST_MODEL,)
    assert f"cloud model:        {TEST_MODEL} at {TEST_BASE_URL}" in result.output
    assert "test the cloud model before relying on it" in result.output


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

    flags = ["--no-second", "--cloud-url", TEST_BASE_URL, "--cloud", TEST_MODEL]
    result = runner.invoke(app, ["models", "set", *flags])
    assert result.exit_code == 0, result.output
    config = load_global(path)
    assert (config.local.second_model, config.cloud.model) == (None, TEST_MODEL)
    assert config.cloud.base_url == TEST_BASE_URL
    models = json.loads((root / "opencode.json").read_text())["providers"]["scopecraft"]["models"]
    assert list(models) == ["local", "loaded"]

    # A new model at the same provider keeps the address.
    result = runner.invoke(app, ["models", "set", "--cloud", TEST_FALLBACK])
    assert result.exit_code == 0, result.output
    config = load_global(path)
    assert (config.cloud.base_url, config.cloud.model) == (TEST_BASE_URL, TEST_FALLBACK)

    # --no-cloud turns the cloud off again.
    result = runner.invoke(app, ["models", "set", "--no-cloud"])
    assert result.exit_code == 0, result.output
    config = load_global(path)
    assert (config.cloud.base_url, config.cloud.model, config.cloud.provider) == ("", "", "")
    assert not config.cloud.configured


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


def test_models_set_asks_and_enter_keeps_the_cloud_address(
    isolated_env: Path, fake_servers: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    _terminal(monkeypatch, False)
    path = _setup(isolated_env)
    flags = ["--cloud-url", TEST_BASE_URL, "--cloud", TEST_MODEL]
    assert runner.invoke(app, ["models", "set", *flags]).exit_code == 0
    _terminal(monkeypatch)
    # main, second, cloud address (Enter keeps it), cloud model
    result = runner.invoke(app, ["models", "set"], input=f"\n\n\n{TEST_FALLBACK}\n")
    assert result.exit_code == 0, result.output
    assert "Enter keeps the current one" in result.output
    config = load_global(path)
    assert (config.cloud.base_url, config.cloud.model) == (TEST_BASE_URL, TEST_FALLBACK)
    # "-" for the address turns the cloud off.
    result = runner.invoke(app, ["models", "set"], input="\n\n-\n")
    assert result.exit_code == 0, result.output
    assert not load_global(path).cloud.configured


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
    fake_servers["running"] = ModelChoice(MAIN, None, None)
    assert "proxy: running with these models" in runner.invoke(app, ["models", "show"]).output
    fake_servers["running"] = ModelChoice("acme/old", None, None)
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
            json={"models": ["acme/remote-large"], "localModels": {"main": MAIN, "second": None}},
        )

    with httpx.Client(transport=httpx.MockTransport(proxy)) as client:
        assert running_models(GlobalConfig(), client) == ModelChoice(
            MAIN, None, "acme/remote-large"
        )

    def old_proxy(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"models": ["acme/remote-large"]})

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
