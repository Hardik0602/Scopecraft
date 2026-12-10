"""Tests for `scopecraft proxy start` and the socket binding behind it (no server is run)."""

from __future__ import annotations

import os
import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from typer.testing import CliRunner

from config_fixture import with_cloud_yaml, with_local_yaml
from scopecraft import cli, doctor
from scopecraft.cli import app
from scopecraft.proxy.app import ProxyStartError, bind_socket
from scopecraft.proxy.cloud_client import keychain_account

MODEL = "google/gemma-4-26b-a4b-qat"
runner = CliRunner()


@pytest.fixture
def config_file(isolated_env: Path) -> Callable[[str], Path]:
    def write(text: str = "") -> Path:
        path = isolated_env / ".scopecraft" / "config.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            with_local_yaml(with_cloud_yaml(text or "instance:\n  release: brazil\n"), MODEL)
        )
        return path

    return write


@pytest.fixture
def lmstudio(monkeypatch: pytest.MonkeyPatch) -> Callable[[bool], None]:
    def install(up: bool) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if not up:
                raise httpx.ConnectError("refused", request=request)
            return httpx.Response(200, json={"data": [{"id": MODEL}]})

        monkeypatch.setattr(
            doctor, "new_http_client", lambda: httpx.Client(transport=httpx.MockTransport(handler))
        )

    install(True)
    return install


FAKE_KEY = "gsk_FAKE0000000000000000000000000000000000000000000000000"


@pytest.fixture
def fake_keychain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[int], Path]:
    """A fake macOS `security`: gives FAKE_KEY for service 'scopecraft-cloud' (exit 0),
    44 (not found) for any other service, or the exit code given. It logs its arguments."""

    def install(exit_code: int = 0) -> Path:
        log = tmp_path / "security.log"
        tool = tmp_path / "fake-security"
        tool.write_text(
            "#!/bin/sh\n"
            f'echo "$*" >> {log}\n'
            f'echo "key-in-env: ${{SCOPECRAFT_CLOUD_API_KEY:-absent}}" >> {log}\n'
            f"[ {exit_code} -ne 0 ] && exit {exit_code}\n"
            'case "$*" in "find-generic-password -s scopecraft-cloud -a "*" -w") '
            f"echo {FAKE_KEY} ;;\n"
            "  *) exit 44 ;;\nesac\n"
        )
        tool.chmod(0o755)
        monkeypatch.setattr("scopecraft.proxy.cloud_client.find_security", lambda: str(tool))
        return log

    install()
    return install


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Replace the real server: record what would be served, return at once."""
    calls: list[dict[str, Any]] = []

    def fake_serve(application: FastAPI, sock: socket.socket) -> None:
        calls.append({"app": application, "address": sock.getsockname()[:2]})

    monkeypatch.setattr(cli, "serve", fake_serve)
    return calls


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


def test_start_binds_the_configured_address_and_prints_the_project_url(
    config_file: Callable[[str], Path],
    lmstudio: Callable[[bool], None],
    served: list[dict[str, Any]],
    fake_keychain: Callable[[int], Path],
) -> None:
    port = _free_port()
    config_file(f"proxy:\n  listen: 127.0.0.1:{port}\n")
    result = runner.invoke(app, ["proxy", "start"])
    assert result.exit_code == 0, result.output
    assert served[0]["address"] == ("127.0.0.1", port)
    assert isinstance(served[0]["app"], FastAPI)
    assert f"listening on http://127.0.0.1:{port}" in result.output
    assert f"http://127.0.0.1:{port}/p/<projectId>/v1" in result.output
    assert MODEL in result.output
    assert "warning" not in result.output


def test_lm_studio_down_is_a_warning_not_a_failure(
    config_file: Callable[[str], Path],
    lmstudio: Callable[[bool], None],
    served: list[dict[str, Any]],
) -> None:
    config_file(f"proxy:\n  listen: 127.0.0.1:{_free_port()}\n")
    lmstudio(False)
    result = runner.invoke(app, ["proxy", "start"])
    assert result.exit_code == 0
    assert "warning:" in result.output
    assert "start LM Studio" in result.output
    assert len(served) == 1


def test_port_in_use_is_a_clear_error(
    config_file: Callable[[str], Path],
    lmstudio: Callable[[bool], None],
    served: list[dict[str, Any]],
) -> None:
    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen()
        port = holder.getsockname()[1]
        config_file(f"proxy:\n  listen: 127.0.0.1:{port}\n")
        result = runner.invoke(app, ["proxy", "start"])
    assert result.exit_code == 1
    assert "already in use" in result.output
    assert "Traceback" not in result.output
    assert served == []


def test_non_loopback_needs_the_flag(
    config_file: Callable[[str], Path],
    lmstudio: Callable[[bool], None],
    served: list[dict[str, Any]],
) -> None:
    config_file("proxy:\n  listen: 0.0.0.0:8787\n")
    result = runner.invoke(app, ["proxy", "start"])
    assert result.exit_code == 1
    assert "proxy.listen" in result.output
    assert "--allow-non-loopback" in result.output
    assert served == []


def test_non_loopback_with_the_flag_warns(
    config_file: Callable[[str], Path],
    lmstudio: Callable[[bool], None],
    served: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_file("proxy:\n  listen: 0.0.0.0:8787\n")
    bound: list[tuple[str, int]] = []

    def fake_bind(host: str, port: int) -> socket.socket:
        bound.append((host, port))
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        return sock

    monkeypatch.setattr(cli, "bind_socket", fake_bind)
    result = runner.invoke(app, ["proxy", "start", "--allow-non-loopback"])
    assert result.exit_code == 0, result.output
    assert bound == [("0.0.0.0", 8787)]  # noqa: S104 - the test checks this is passed on
    assert "WARNING: listening on non-loopback address 0.0.0.0" in result.output


def test_invalid_config_stops_before_binding(
    config_file: Callable[[str], Path], served: list[dict[str, Any]]
) -> None:
    config_file("local:\n  requestTimeoutSeconds: 0\n")
    result = runner.invoke(app, ["proxy", "start"])
    assert result.exit_code == 1
    assert "local.requestTimeoutSeconds" in result.output
    assert served == []


def test_token_requirement_is_announced_without_the_token(
    config_file: Callable[[str], Path],
    lmstudio: Callable[[bool], None],
    served: list[dict[str, Any]],
) -> None:
    config_file(f"proxy:\n  listen: 127.0.0.1:{_free_port()}\n  localToken: local-FAKE-token-001\n")
    result = runner.invoke(app, ["proxy", "start"])
    assert result.exit_code == 0
    assert "X-Scopecraft-Token" in result.output
    assert "local-FAKE-token-001" not in result.output


def test_bind_socket_ipv6_loopback() -> None:
    try:
        sock = bind_socket("::1", 0)
    except ProxyStartError:
        pytest.skip("IPv6 loopback not available")
    with sock:
        assert sock.family == socket.AF_INET6


def test_bind_socket_reports_an_unusable_address() -> None:
    with pytest.raises(ProxyStartError, match="cannot listen"):
        bind_socket("192.0.2.1", 0)  # TEST-NET-1: never a local address


def test_start_prints_the_cloud_line_without_the_key(
    config_file: Callable[[str], Path],
    lmstudio: Callable[[bool], None],
    served: list[dict[str, Any]],
    fake_keychain: Callable[[int], Path],
) -> None:
    """M9 (F7): the proxy reads the key from the Keychain at start; the line says where
    it came from and never shows it."""
    config_file(
        f"proxy:\n  listen: 127.0.0.1:{_free_port()}\ncloud:\n  apiKeyKeychainService: acme-none\n"
    )
    unset = runner.invoke(app, ["proxy", "start"])
    assert "NO key in the Keychain item 'acme-none': cloud requests will be refused" in unset.output
    assert "there is no Keychain item with service 'acme-none'" in unset.output
    assert "approval in the terminal (120 s, no answer = deny)" in unset.output
    assert served[-1]["app"].state.cloud.client.key_present is False
    config_file(f"proxy:\n  listen: 127.0.0.1:{_free_port()}\n")
    with_key = runner.invoke(app, ["proxy", "start"])
    assert (
        "cloud: acme-cloud acme/remote-large; key from the Keychain item 'scopecraft-cloud'"
        in with_key.output
    )
    assert FAKE_KEY not in with_key.output and "warning" not in with_key.output
    assert served[-1]["app"].state.cloud.client.key_present is True


def test_a_denied_keychain_prompt_means_no_key(
    config_file: Callable[[str], Path],
    lmstudio: Callable[[bool], None],
    served: list[dict[str, Any]],
    fake_keychain: Callable[[int], Path],
) -> None:
    fake_keychain(51)  # as `security` does when the user clicks Deny
    config_file(f"proxy:\n  listen: 127.0.0.1:{_free_port()}\n")
    result = runner.invoke(app, ["proxy", "start"])
    assert result.exit_code == 0, result.output
    assert "access denied or the prompt was cancelled" in result.output
    assert served[-1]["app"].state.cloud.client.key_present is False


def test_the_environment_variable_is_used_only_when_the_keychain_is_off(
    config_file: Callable[[str], Path],
    lmstudio: Callable[[bool], None],
    served: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SCOPECRAFT_CLOUD_API_KEY", FAKE_KEY)
    config_file(
        f"proxy:\n  listen: 127.0.0.1:{_free_port()}\ncloud:\n  apiKeyKeychainService: ''\n"
    )
    result = runner.invoke(app, ["proxy", "start"])
    assert "key from $SCOPECRAFT_CLOUD_API_KEY (readable by other programs)" in result.output
    assert "any program you run can read it from this process" in result.output
    assert FAKE_KEY not in result.output
    assert served[-1]["app"].state.cloud.client.key_present is True


def test_start_with_cloud_disabled(
    config_file: Callable[[str], Path],
    lmstudio: Callable[[bool], None],
    served: list[dict[str, Any]],
) -> None:
    config_file(f"proxy:\n  listen: 127.0.0.1:{_free_port()}\ncloud:\n  enabled: false\n")
    result = runner.invoke(app, ["proxy", "start"])
    assert "cloud: disabled (cloud.enabled: false)" in result.output


def test_start_without_a_provider_never_reads_the_keychain(
    isolated_env: Path,
    fake_keychain: Callable[[int], Path],
    lmstudio: Callable[[bool], None],
    served: list[dict[str, Any]],
) -> None:
    log = fake_keychain(0)
    path = isolated_env / ".scopecraft" / "config.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"proxy:\n  listen: 127.0.0.1:{_free_port()}\nlocal:\n  model: {MODEL}\n"
    )  # no cloud
    result = runner.invoke(app, ["proxy", "start"])
    assert "cloud: not set up" in result.output
    assert "Reading the cloud key" not in result.output
    assert not log.exists()  # the Keychain was never asked


def test_start_names_the_background_request_fields(
    config_file: Callable[[str], Path],
    lmstudio: Callable[[bool], None],
    served: list[dict[str, Any]],
) -> None:
    """M11, D24: the user can see what background requests (titles) are sent with."""
    config_file(f"proxy:\n  listen: 127.0.0.1:{_free_port()}\n")
    result = runner.invoke(app, ["proxy", "start"])
    assert 'background requests (chat titles, summaries): reasoning_effort="none"' in (
        result.output
    )
    config_file(f"proxy:\n  listen: 127.0.0.1:{_free_port()}\nlocal:\n  backgroundRequest: {{}}\n")
    result = runner.invoke(app, ["proxy", "start"])
    assert "background requests: sent as the agent asks" in result.output


def test_start_with_approval_off_says_so(
    config_file: Callable[[str], Path],
    lmstudio: Callable[[bool], None],
    served: list[dict[str, Any]],
) -> None:
    config_file(f"proxy:\n  listen: 127.0.0.1:{_free_port()}\ncloud:\n  requireApproval: false\n")
    result = runner.invoke(app, ["proxy", "start"])
    assert "approval OFF (cloud.requireApproval: false)" in result.output


def test_web_mode_was_removed(
    config_file: Callable[[str], Path],
    lmstudio: Callable[[bool], None],
    served: list[dict[str, Any]],
) -> None:
    """M12, D25: a config that still says `approvalMode: web` stops `proxy start` with a
    message saying what to use; nothing starts."""
    config_file(f"proxy:\n  listen: 127.0.0.1:{_free_port()}\ncloud:\n  approvalMode: web\n")
    result = runner.invoke(app, ["proxy", "start"])
    assert result.exit_code == 1
    assert "web approval was removed" in result.output and "terminal" in result.output
    assert served == []


def test_terminal_mode_does_not_need_a_terminal_check(
    config_file: Callable[[str], Path],
    lmstudio: Callable[[bool], None],
    served: list[dict[str, Any]],
) -> None:
    config_file(f"proxy:\n  listen: 127.0.0.1:{_free_port()}\n")
    assert runner.invoke(app, ["proxy", "start"]).exit_code == 0


def test_start_takes_the_cloud_key_out_of_its_environment(
    config_file: Callable[[str], Path],
    lmstudio: Callable[[bool], None],
    served: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    fake_keychain: Callable[[int], Path],
) -> None:
    """Threat review F1 and F7: a key variable left in the proxy's terminal is not used
    (the Keychain is), the proxy says to close that terminal, the variable is removed
    from the environment, and `security` itself never sees it."""
    log = fake_keychain(0)
    monkeypatch.setenv(
        "SCOPECRAFT_CLOUD_API_KEY", "gsk_FAKEenv000000000000000000000000000000000000000000000"
    )
    config_file(f"proxy:\n  listen: 127.0.0.1:{_free_port()}\n")
    result = runner.invoke(app, ["proxy", "start"])
    assert result.exit_code == 0, result.output
    assert "key from the Keychain item 'scopecraft-cloud'" in result.output
    assert "SCOPECRAFT_CLOUD_API_KEY is set in this terminal; it is not used" in result.output
    assert "SCOPECRAFT_CLOUD_API_KEY" not in os.environ
    assert served[0]["app"].state.cloud.client.key_present
    assert "key-in-env: absent" in log.read_text()  # child_env() hid it from `security`
    # Service and account (M9 security review 3, finding 2).
    assert (
        f"find-generic-password -s scopecraft-cloud -a {keychain_account()} -w" in log.read_text()
    )
