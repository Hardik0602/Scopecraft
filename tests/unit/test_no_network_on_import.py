"""Importing Scopecraft and its dependencies opens no network connection (M9 dependency audit).

A dependency that phones home on import (telemetry, an update check) would send
data before any of Scopecraft's own rules apply. Each check runs in a fresh Python
process, with `socket.socket.connect`, `connect_ex`, `sendto` and `getaddrinfo`
replaced by functions that record the attempt and refuse it, and then imports the
modules every command loads: the CLI, the proxy app and the MCP server.
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap

import pytest

MODULES = (
    "scopecraft.cli",
    "scopecraft.proxy.app",
    "scopecraft.proxy.cloud_client",
    "scopecraft.mcp.server",
    "scopecraft.doctor",
)

_HARNESS = textwrap.dedent(
    """
    import json, socket, sys
    attempts = []

    def refuse(what):
        def blocked(*args, **kwargs):
            attempts.append(what)
            raise OSError("network blocked by the import test")
        return blocked

    socket.socket.connect = refuse("connect")
    socket.socket.connect_ex = refuse("connect_ex")
    socket.socket.sendto = refuse("sendto")
    socket.getaddrinfo = refuse("getaddrinfo")
    socket.create_connection = refuse("create_connection")

    import importlib
    for name in sys.argv[1:]:
        importlib.import_module(name)
    {extra}
    print(json.dumps(attempts))
    """
)


def _attempts(modules: tuple[str, ...], extra: str = "") -> list[str]:
    """Network attempts made while importing `modules` (and running `extra`)."""
    code = _HARNESS.replace("{extra}", extra)
    result = subprocess.run(
        [sys.executable, "-c", code, *modules],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    attempts: list[str] = json.loads(result.stdout.strip().splitlines()[-1])
    return attempts


def test_importing_scopecraft_opens_no_connection() -> None:
    assert _attempts(MODULES) == []


def test_building_the_proxy_app_opens_no_connection() -> None:
    """Building the app (FastAPI, the cloud runtime, both HTTP clients) sends nothing."""
    extra = (
        "from scopecraft.config.models import GlobalConfig\n"
        "from scopecraft.proxy.app import create_app\n"
        "create_app(GlobalConfig())\n"
    )
    assert _attempts(("scopecraft.proxy.app",), extra) == []


@pytest.mark.parametrize(
    "extra",
    [
        "socket.getaddrinfo('pypi.example', 443)",
        "socket.create_connection(('192.0.2.1', 443))",
        "socket.socket().connect(('192.0.2.1', 443))",
    ],
)
def test_the_harness_sees_a_connection_attempt(extra: str) -> None:
    """Check of the checker: an attempt is recorded (and refused, so nothing is sent)."""
    code = f"try:\n    {extra}\nexcept OSError:\n    pass"
    assert _attempts((), code) != []
