"""`scopecraft mcp serve`: the `search_vault` tool for OpenCode over MCP (guide 7.2).

The server speaks the Model Context Protocol over stdio: one JSON-RPC 2.0
message per line on stdin, one reply per line on stdout. This is the transport
that A5 proved with OpenCode 2.3. It implements only what OpenCode needs:
`initialize`, `ping`, `tools/list`, and `tools/call` for the one tool,
`search_vault`. Notifications get no reply. Any other method gets a JSON-RPC
error.

stdout carries protocol messages only. Problems go to stderr, and never with the
query text. The config and the project are read again on every call, so a config
edit, a new `snRelease` or a rebuilt index takes effect without restarting
OpenCode. A search covers the project's release (`snRelease`, else
`instance.release`) and the user's custom notes.

Search results are documentation text. The tool output says they are reference
text, not instructions, and labels the user's own notes as not official.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from scopecraft import __version__
from scopecraft.config.loader import ConfigError, effective_release, load_global, load_project
from scopecraft.vault.index import SearchIndexError
from scopecraft.vault.search import format_results, search

SERVER_NAME = "scopecraft"
TOOL_NAME = "search_vault"

#: MCP protocol versions this server can speak, newest first. A client asking for
#: one of them gets it back; any other request gets the newest.
PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")

#: Longest query passed to the search; longer text is cut (only 32 words count anyway).
MAX_QUERY_CHARS = 500

# JSON-RPC 2.0 error codes.
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

TOOL_DEFINITION: dict[str, Any] = {
    "name": TOOL_NAME,
    "description": (
        "Search the local ServiceNow documentation vault for the project's release: the "
        "official docs plus the user's own custom notes. Returns short excerpts with the "
        "note path and heading. Use it before answering questions about ServiceNow APIs, "
        "scripting or configuration. Results labelled as the user's custom notes are not "
        "official documentation."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Keywords, e.g. 'GlideAjax getXMLAnswer' or 'ACL script answer'.",
            },
            "k": {
                "type": "integer",
                "minimum": 1,
                "maximum": 10,
                "description": "Number of results (default and most: the search.topK setting).",
            },
        },
        "required": ["query"],
        "additionalProperties": False,
    },
}


class RpcError(Exception):
    """A JSON-RPC error to send back instead of a result."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _reply(message_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": message_id, "result": result}


def _error(message_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": message_id, "error": {"code": code, "message": message}}


def _tool_text(text: str, *, is_error: bool) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _valid_id(value: Any) -> bool:
    return isinstance(value, str) or (isinstance(value, int) and not isinstance(value, bool))


@dataclass(frozen=True)
class SearchServer:
    """Handles one MCP session for one project folder."""

    project_dir: Path
    config_path: Path | None = None
    log: TextIO | None = None

    def handle_line(self, line: str) -> dict[str, Any] | None:
        """Handle one line from stdin; return the reply, or None when none is due."""
        try:
            message = json.loads(line)
        except (json.JSONDecodeError, RecursionError):
            return _error(None, PARSE_ERROR, "parse error: each line must be one JSON message")
        return self.handle(message)

    def handle(self, message: Any) -> dict[str, Any] | None:
        """Handle one parsed JSON-RPC message."""
        if not isinstance(message, dict):
            return _error(None, INVALID_REQUEST, "invalid request: expected a JSON object")
        if "method" not in message and ("result" in message or "error" in message):
            return None  # a reply to a request we never send; ignore it
        message_id = message.get("id")
        has_id = "id" in message
        method = message.get("method")
        if message.get("jsonrpc") != "2.0" or not isinstance(method, str):
            return _error(
                message_id if _valid_id(message_id) else None,
                INVALID_REQUEST,
                "invalid request: needs jsonrpc '2.0' and a method name",
            )
        if not has_id:
            return None  # a notification, e.g. notifications/initialized
        if not _valid_id(message_id):
            return _error(None, INVALID_REQUEST, "invalid request: id must be a string or number")
        params = message.get("params", {})
        if params is None:
            params = {}
        try:
            if not isinstance(params, dict):
                raise RpcError(INVALID_PARAMS, "params must be an object")
            return _reply(message_id, self._dispatch(method, params))
        except RpcError as exc:
            return _error(message_id, exc.code, exc.message)
        except Exception as exc:  # never let one bad message stop the server
            self._log(f"internal error in {method} ({exc.__class__.__name__})")
            return _error(message_id, INTERNAL_ERROR, f"internal error ({exc.__class__.__name__})")

    def _dispatch(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "initialize":
            requested = params.get("protocolVersion")
            version = requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
            return {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": __version__},
            }
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": [TOOL_DEFINITION]}
        if method == "tools/call":
            return self._call_tool(params)
        raise RpcError(METHOD_NOT_FOUND, f"method not found: {method}")

    def _call_tool(self, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        if name != TOOL_NAME:
            raise RpcError(INVALID_PARAMS, f"unknown tool: {name!r}; this server has {TOOL_NAME}")
        arguments = params.get("arguments", {})
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise RpcError(INVALID_PARAMS, "arguments must be an object")
        query = arguments.get("query")
        if not isinstance(query, str) or not query.strip():
            return _tool_text("query must be a non-empty string of keywords", is_error=True)
        k = arguments.get("k")
        if k is not None and (not isinstance(k, int) or isinstance(k, bool)):
            return _tool_text("k must be a whole number from 1 to 10", is_error=True)
        try:
            config = load_global(self.config_path)
            release = effective_release(config, load_project(self.project_dir))
            top_k = config.search.top_k
            limit = top_k if k is None else max(1, min(k, top_k))
            result = search(config, query[:MAX_QUERY_CHARS], release=release, k=limit)
        except ConfigError as exc:
            self._log("cannot search: the scopecraft config is not usable")
            return _tool_text(f"search_vault cannot run: {exc.format()}", is_error=True)
        except SearchIndexError as exc:
            self._log(f"cannot search: {exc}")
            return _tool_text(f"search_vault cannot run: {exc}", is_error=True)
        return _tool_text(format_results(result, config.search.max_result_chars), is_error=False)

    def _log(self, text: str) -> None:
        if self.log is not None:
            print(f"scopecraft mcp: {text}", file=self.log, flush=True)


def serve(server: SearchServer, stdin: TextIO, stdout: TextIO) -> None:
    """Answer messages from `stdin` until it closes."""
    for line in stdin:
        if not line.strip():
            continue
        reply = server.handle_line(line)
        if reply is not None:
            stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            stdout.flush()


def run_stdio(project_dir: Path, config_path: Path | None = None) -> None:
    """Serve on this process's stdin and stdout (UTF-8, whatever the locale)."""
    stdin = io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8", errors="replace")
    stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", newline="\n")
    server = SearchServer(project_dir=project_dir, config_path=config_path, log=sys.stderr)
    with contextlib.suppress(KeyboardInterrupt, BrokenPipeError):  # client went away
        serve(server, stdin, stdout)
