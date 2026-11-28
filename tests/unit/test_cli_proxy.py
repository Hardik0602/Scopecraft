"""Tests for `scopecraft proxy start` and the socket binding behind it (no server is run)."""

from __future__ import annotations

import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from typer.testing import CliRunner

from scopecraft import cli, doctor
from scopecraft.cli import app
from scopecraft.proxy.app import ProxyStartError, bind_socket

MODEL = "gemma-4-26b-a4b-it-qat-mlx"
runner = CliRunner()


@pytest.fixture
def config_file(isolated_env: Path) -> Callable[[str], Path]:
    def write(text: str = "") -> Path:
        path = isolated_env / ".scopecraft" / "config.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text or "instance:\n  release: brazil\n")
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
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = "gsk_FAKE0000000000000000000000000000000000000000000000000"
    config_file(f"proxy:\n  listen: 127.0.0.1:{_free_port()}\n")
    unset = runner.invoke(app, ["proxy", "start"])
    assert "cloud: groq openai/gpt-oss-120b; GROQ_API_KEY NOT set" in unset.output
    assert "approval in the terminal (120 s, no answer = deny)" in unset.output
    monkeypatch.setenv("GROQ_API_KEY", fake)
    config_file(f"proxy:\n  listen: 127.0.0.1:{_free_port()}\n")
    with_key = runner.invoke(app, ["proxy", "start"])
    assert "GROQ_API_KEY set" in with_key.output and fake not in with_key.output
    assert served[-1]["app"].state.cloud.client.key_present is True


def test_start_with_cloud_disabled(
    config_file: Callable[[str], Path],
    lmstudio: Callable[[bool], None],
    served: list[dict[str, Any]],
) -> None:
    config_file(f"proxy:\n  listen: 127.0.0.1:{_free_port()}\ncloud:\n  enabled: false\n")
    result = runner.invoke(app, ["proxy", "start"])
    assert "cloud: disabled (cloud.enabled: false)" in result.output


def test_start_with_approval_off_says_so(
    config_file: Callable[[str], Path],
    lmstudio: Callable[[bool], None],
    served: list[dict[str, Any]],
) -> None:
    config_file(f"proxy:\n  listen: 127.0.0.1:{_free_port()}\ncloud:\n  requireApproval: false\n")
    result = runner.invoke(app, ["proxy", "start"])
    assert "approval OFF (cloud.requireApproval: false)" in result.output


def test_web_mode_refuses_a_redirected_stdout(
    config_file: Callable[[str], Path],
    lmstudio: Callable[[bool], None],
    served: list[dict[str, Any]],
) -> None:
    # Security re-review (M6): the web approval code must not land in a file.
    config_file(f"proxy:\n  listen: 127.0.0.1:{_free_port()}\ncloud:\n  approvalMode: web\n")
    result = runner.invoke(app, ["proxy", "start"])  # CliRunner output is not a terminal
    assert result.exit_code == 1
    assert "approval code must appear only on a terminal" in result.output
    assert served == []


def test_web_mode_starts_on_a_terminal(
    config_file: Callable[[str], Path],
    lmstudio: Callable[[bool], None],
    served: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli, "_stdout_is_terminal", lambda: True)
    config_file(f"proxy:\n  listen: 127.0.0.1:{_free_port()}\ncloud:\n  approvalMode: web\n")
    result = runner.invoke(app, ["proxy", "start"])
    assert result.exit_code == 0, result.output
    assert "approval in the browser" in result.output


def test_terminal_mode_does_not_need_a_terminal_check(
    config_file: Callable[[str], Path],
    lmstudio: Callable[[bool], None],
    served: list[dict[str, Any]],
) -> None:
    config_file(f"proxy:\n  listen: 127.0.0.1:{_free_port()}\n")
    assert runner.invoke(app, ["proxy", "start"]).exit_code == 0
