"""The `search_vault` MCP server: protocol handling and a real stdio session (synthetic vault)."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from scopecraft.mcp import server as server_module
from scopecraft.mcp.server import (
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    PROTOCOL_VERSIONS,
    TOOL_NAME,
    SearchServer,
    serve,
)
from scopecraft.vault.index import rebuild_index
from vault_notes import make_config, seed_vault, write_doc

GLIDE_AJAX = "brazil/api-reference/glide-ajax-api.md"


def write_config(tmp_path: Path, extra: str = "") -> Path:
    """The YAML twin of `make_config(tmp_path)`, plus any extra `search:` lines."""
    path = tmp_path / "config.yaml"
    path.write_text(
        "docs:\n"
        f"  clonePath: {tmp_path / 'cache'}\n"
        f"  vaultPath: {tmp_path / 'vault'}\n"
        "  includeNowSdkExplain: false\n"
        "search:\n"
        f"  indexPath: {tmp_path / 'index'}\n" + extra,
        encoding="utf-8",
    )
    return path


def write_project(folder: Path, sn_release: str | None) -> Path:
    data = {"projectId": "acme-widget", "projectName": "Acme Widget", "snRelease": sn_release}
    (folder / ".scopecraft").mkdir(parents=True)
    (folder / ".scopecraft" / "project.json").write_text(json.dumps(data), encoding="utf-8")
    return folder


@pytest.fixture
def config_path(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    seed_vault(vault)
    write_doc(vault, "build/old-rules.md", "# Old rules\n\nA pangolin page.\n", release="yokohama")
    config = make_config(tmp_path)
    rebuild_index(config)
    rebuild_index(config, "yokohama")
    return write_config(tmp_path)


def make_server(tmp_path: Path, config_path: Path, project: Path | None = None) -> SearchServer:
    return SearchServer(
        project_dir=project or tmp_path / "not-a-project",
        config_path=config_path,
        log=io.StringIO(),
    )


def request(server: SearchServer, method: str, params: Any = None, id_: Any = 1) -> dict[str, Any]:
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": id_, "method": method}
    if params is not None:
        message["params"] = params
    reply = server.handle(message)
    assert reply is not None
    return reply


def call(server: SearchServer, arguments: Any) -> dict[str, Any]:
    result: dict[str, Any] = request(
        server, "tools/call", {"name": TOOL_NAME, "arguments": arguments}
    )["result"]
    return result


def text_of(result: dict[str, Any]) -> str:
    content = result["content"]
    assert len(content) == 1 and content[0]["type"] == "text"
    return str(content[0]["text"])


# --- protocol --------------------------------------------------------------------------


@pytest.mark.parametrize("version", PROTOCOL_VERSIONS)
def test_initialize_echoes_a_supported_version(
    tmp_path: Path, config_path: Path, version: str
) -> None:
    reply = request(make_server(tmp_path, config_path), "initialize", {"protocolVersion": version})
    result = reply["result"]
    assert reply["id"] == 1
    assert result["protocolVersion"] == version
    assert result["capabilities"] == {"tools": {"listChanged": False}}
    assert result["serverInfo"]["name"] == "scopecraft"


def test_initialize_with_an_unknown_version_gets_the_newest(
    tmp_path: Path, config_path: Path
) -> None:
    reply = request(make_server(tmp_path, config_path), "initialize", {"protocolVersion": "1999"})
    assert reply["result"]["protocolVersion"] == PROTOCOL_VERSIONS[0]


def test_notifications_and_stray_replies_get_no_answer(tmp_path: Path, config_path: Path) -> None:
    server = make_server(tmp_path, config_path)
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert (
        server.handle({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {}}) is None
    )
    assert server.handle({"jsonrpc": "2.0", "id": 9, "result": {}}) is None


def test_ping_and_tools_list(tmp_path: Path, config_path: Path) -> None:
    server = make_server(tmp_path, config_path)
    assert request(server, "ping")["result"] == {}
    tools = request(server, "tools/list")["result"]["tools"]
    assert [tool["name"] for tool in tools] == ["search_vault"]
    schema = tools[0]["inputSchema"]
    assert schema["required"] == ["query"]
    assert set(schema["properties"]) == {"query", "k"}
    assert "not official documentation" in tools[0]["description"]


@pytest.mark.parametrize(
    ("message", "code", "reply_id"),
    [
        ([1, 2], INVALID_REQUEST, None),
        ("text", INVALID_REQUEST, None),
        ({"id": 1, "method": "ping"}, INVALID_REQUEST, 1),
        ({"jsonrpc": "1.0", "id": "a", "method": "ping"}, INVALID_REQUEST, "a"),
        ({"jsonrpc": "2.0", "id": 1, "method": 5}, INVALID_REQUEST, 1),
        ({"jsonrpc": "2.0", "id": True, "method": "ping"}, INVALID_REQUEST, None),
        ({"jsonrpc": "2.0", "id": {"x": 1}, "method": "ping"}, INVALID_REQUEST, None),
        ({"jsonrpc": "2.0", "id": 1.5, "method": "ping"}, INVALID_REQUEST, None),
        ({"jsonrpc": "2.0", "id": 2, "method": "resources/list"}, METHOD_NOT_FOUND, 2),
        ({"jsonrpc": "2.0", "id": 3, "method": "ping", "params": [1]}, INVALID_PARAMS, 3),
    ],
)
def test_invalid_messages_get_json_rpc_errors(
    tmp_path: Path, config_path: Path, message: Any, code: int, reply_id: Any
) -> None:
    reply = make_server(tmp_path, config_path).handle(message)
    assert reply is not None
    assert reply["error"]["code"] == code
    assert reply["id"] == reply_id


def test_unparseable_line_is_a_parse_error(tmp_path: Path, config_path: Path) -> None:
    reply = make_server(tmp_path, config_path).handle_line("{not json")
    assert reply == {
        "jsonrpc": "2.0",
        "id": None,
        "error": {
            "code": PARSE_ERROR,
            "message": "parse error: each line must be one JSON message",
        },
    }


def test_unknown_tool_is_an_invalid_params_error(tmp_path: Path, config_path: Path) -> None:
    server = make_server(tmp_path, config_path)
    reply = request(server, "tools/call", {"name": "write_file", "arguments": {}})
    assert reply["error"]["code"] == INVALID_PARAMS
    reply = request(server, "tools/call", {"name": TOOL_NAME, "arguments": ["GlideAjax"]})
    assert reply["error"]["code"] == INVALID_PARAMS


def test_unexpected_failure_is_reported_without_the_query(
    tmp_path: Path, config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("zyzzyva secret detail")

    monkeypatch.setattr(server_module, "search", broken)
    server = make_server(tmp_path, config_path)
    reply = request(server, "tools/call", {"name": TOOL_NAME, "arguments": {"query": "zyzzyva"}})
    assert reply["error"] == {"code": INTERNAL_ERROR, "message": "internal error (RuntimeError)"}
    assert isinstance(server.log, io.StringIO)
    log = server.log.getvalue()
    assert "internal error in tools/call (RuntimeError)" in log
    assert "zyzzyva" not in log
    assert request(server, "ping")["result"] == {}  # still serving


# --- the search_vault tool ------------------------------------------------------------------


def test_search_returns_labelled_results(tmp_path: Path, config_path: Path) -> None:
    result = call(make_server(tmp_path, config_path), {"query": "GlideAjax getXMLAnswer"})
    assert result["isError"] is False
    text = text_of(result)
    assert text.startswith("Docs vault search, release brazil.")
    assert f"[1] official docs: {GLIDE_AJAX}" in text
    assert (
        "the user's own custom note, NOT official documentation: custom/acme-glideajax-pattern.md"
        in text
    )
    assert len(text) <= 2000


def test_number_of_results_is_clamped_to_top_k(tmp_path: Path, config_path: Path) -> None:
    server = make_server(tmp_path, config_path)
    broad = "GlideAjax GlideRecord business approval script"
    assert "[2] " not in text_of(call(server, {"query": broad, "k": 1}))
    many = text_of(call(server, {"query": broad, "k": 10}))
    assert "[5] " in many and "[6] " not in many
    below = text_of(call(server, {"query": broad, "k": -3}))
    assert "[1] " in below and "[2] " not in below


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({}, "query must be a non-empty string"),
        ({"query": "   "}, "query must be a non-empty string"),
        ({"query": 42}, "query must be a non-empty string"),
        ({"query": "GlideAjax", "k": "3"}, "k must be a whole number"),
        ({"query": "GlideAjax", "k": True}, "k must be a whole number"),
        ({"query": "GlideAjax", "k": 2.5}, "k must be a whole number"),
    ],
)
def test_bad_arguments_are_tool_errors(
    tmp_path: Path, config_path: Path, arguments: dict[str, Any], message: str
) -> None:
    result = call(make_server(tmp_path, config_path), arguments)
    assert result["isError"] is True
    assert message in text_of(result)


def test_missing_arguments_object_is_a_tool_error(tmp_path: Path, config_path: Path) -> None:
    reply = request(make_server(tmp_path, config_path), "tools/call", {"name": TOOL_NAME})
    assert reply["result"]["isError"] is True


def test_project_release_is_searched(tmp_path: Path, config_path: Path) -> None:
    yokohama = write_project(tmp_path / "old-project", "yokohama")
    server = make_server(tmp_path, config_path, yokohama)
    text = text_of(call(server, {"query": "pangolin"}))
    assert text.startswith("Docs vault search, release yokohama.")
    assert "yokohama/build/old-rules.md" in text
    follows_global = write_project(tmp_path / "new-project", None)
    text = text_of(call(make_server(tmp_path, config_path, follows_global), {"query": "pangolin"}))
    assert text.startswith("No results in the docs vault for release brazil.")


def test_invalid_project_falls_back_to_the_global_release(
    tmp_path: Path, config_path: Path
) -> None:
    project = tmp_path / "broken-project"
    (project / ".scopecraft").mkdir(parents=True)
    (project / ".scopecraft" / "project.json").write_text("{bad json", encoding="utf-8")
    text = text_of(call(make_server(tmp_path, config_path, project), {"query": "getXMLAnswer"}))
    assert text.startswith("Docs vault search, release brazil.")


def test_project_release_without_an_index_says_how_to_build_it(
    tmp_path: Path, config_path: Path
) -> None:
    zurich = write_project(tmp_path / "zurich-project", "zurich")
    result = call(make_server(tmp_path, config_path, zurich), {"query": "GlideAjax"})
    assert result["isError"] is True
    text = text_of(result)
    assert "no search index for release zurich" in text
    assert "scopecraft vault reindex --release zurich" in text


def test_config_is_read_on_every_call(tmp_path: Path, config_path: Path) -> None:
    server = make_server(tmp_path, config_path)
    broad = "GlideAjax GlideRecord business approval script"
    assert "[3] " in text_of(call(server, {"query": broad}))
    write_config(tmp_path, "  topK: 2\n")
    text = text_of(call(server, {"query": broad}))
    assert "[2] " in text and "[3] " not in text


def test_config_problem_is_a_tool_error_without_values(tmp_path: Path, config_path: Path) -> None:
    config_path.write_text("search:\n  topK: 99\n", encoding="utf-8")
    server = make_server(tmp_path, config_path)
    result = call(server, {"query": "zyzzyva"})
    assert result["isError"] is True
    assert "search_vault cannot run: Invalid config" in text_of(result)
    assert "search.topK" in text_of(result)
    assert isinstance(server.log, io.StringIO)
    assert "zyzzyva" not in server.log.getvalue()


def test_long_query_is_cut_not_refused(tmp_path: Path, config_path: Path) -> None:
    query = "GlideAjax " + "word " * 2000
    assert call(make_server(tmp_path, config_path), {"query": query})["isError"] is False


# --- stdio transport ---------------------------------------------------------------------


def test_serve_writes_one_reply_per_request(tmp_path: Path, config_path: Path) -> None:
    lines = [
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}),
        "",
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
    ]
    stdout = io.StringIO()
    serve(make_server(tmp_path, config_path), io.StringIO("\n".join(lines) + "\n"), stdout)
    replies = [json.loads(line) for line in stdout.getvalue().splitlines()]
    assert [reply["id"] for reply in replies] == [1, 2]


def test_real_stdio_session(tmp_path: Path, config_path: Path) -> None:
    project = write_project(tmp_path / "acme-project", None)
    messages = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "opencode", "version": "2.3.2"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": TOOL_NAME, "arguments": {"query": "GlideAjax getXMLAnswer", "k": 2}},
        },
    ]
    stdin = "\n".join(json.dumps(m) for m in messages[:2]) + "\n{broken\n"
    stdin += "\n".join(json.dumps(m) for m in messages[2:]) + "\n"
    env = {**os.environ, "SCOPECRAFT_CONFIG": str(config_path)}
    done = subprocess.run(
        [sys.executable, "-m", "scopecraft", "mcp", "serve", "--project-dir", str(project)],
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert done.stderr == ""
    replies = [json.loads(line) for line in done.stdout.splitlines()]  # stdout is protocol only
    assert [reply["id"] for reply in replies] == [1, None, 2, 3]
    assert replies[1]["error"]["code"] == PARSE_ERROR
    tool_text = replies[3]["result"]["content"][0]["text"]
    assert f"[1] official docs: {GLIDE_AJAX}" in tool_text
    assert "[3] " not in tool_text


def test_mcp_command_help() -> None:
    from typer.testing import CliRunner

    from scopecraft.cli import app

    result = CliRunner().invoke(app, ["mcp", "serve", "--help"])
    assert result.exit_code == 0
    assert "--project-dir" in result.output
    assert "search_vault" in result.output
