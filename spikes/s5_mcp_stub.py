#!/usr/bin/env python3
"""S5 spike: a minimal stdio MCP server exposing `search_vault` (assumption A5).

Throwaway M0 script, not product code (M3 builds the real tool). Standard library only.

Speaks MCP over stdio: newline-delimited JSON-RPC 2.0. Handles initialize, notifications/initialized,
ping, tools/list and tools/call; anything else gets a -32601 error. The one tool, `search_vault`,
queries the throwaway FTS5 index built by S6 (spikes/output/s6/fts.sqlite) and returns the top hits
with path, heading and a short snippet, capped so a local model's context stays small.

Every message received is logged (method and params, no secrets involved) to
spikes/output/s5/calls.jsonl. Nothing is printed to stdout except protocol messages.

Register it in a project's opencode.json (OpenCode v2 syntax, checked against opencode.ai docs):
  "mcp": {"servers": {"snvault": {"type": "local", "command": ["python3", "<abs path>/spikes/s5_mcp_stub.py"]}}}

Self-test from a shell:
  printf '%s\\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"t","version":"0"}}}' \\
    '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \\
    '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"search_vault","arguments":{"query":"GlideRecord addQuery"}}}' \\
    | python3 spikes/s5_mcp_stub.py
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

SPIKES = Path(__file__).resolve().parent
DB_PATH = SPIKES / "output" / "s6" / "fts.sqlite"
LOG_PATH = SPIKES / "output" / "s5" / "calls.jsonl"
MAX_RESULT_CHARS = 2000  # keep tool output small for an 8B to 14B local model

TOOL = {
    "name": "search_vault",
    "description": (
        "Search the local ServiceNow documentation vault for the configured release. "
        "Returns up to k short excerpts with the note path and heading. Use it before answering "
        "questions about ServiceNow APIs, scripting or configuration."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Keywords, e.g. 'GlideRecord addQuery'"},
            "k": {"type": "integer", "minimum": 1, "maximum": 5, "default": 3},
        },
        "required": ["query"],
    },
}


def log(record: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(
            json.dumps(
                {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), **record}
            )
            + "\n"
        )


def search(query: str, k: int) -> str:
    if not DB_PATH.exists():
        raise RuntimeError(f"no index at {DB_PATH}; run spikes/s6_docs_repo.py first")
    terms = re.findall(r"[A-Za-z0-9_]+", query)
    if not terms:
        return "No search terms given."
    db = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    try:
        rows = db.execute(
            "SELECT path, heading, snippet(chunks, 2, '', '', ' … ', 24) FROM chunks WHERE chunks MATCH ? "
            "ORDER BY bm25(chunks, 0, 5.0, 1.0) LIMIT ?",
            (" OR ".join(f'"{t}"' for t in terms), k),
        ).fetchall()
    finally:
        db.close()
    if not rows:
        return f"No results for: {query}"
    parts = [f"[{i}] {p}  # {h}\n{' '.join(s.split())}" for i, (p, h, s) in enumerate(rows, 1)]
    text = "Source: official docs (spike index)\n\n" + "\n\n".join(parts)
    return text[:MAX_RESULT_CHARS]


def handle(msg: dict) -> dict | None:
    """Return a JSON-RPC response, or None for notifications."""
    method, mid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if mid is None:  # notification, e.g. notifications/initialized
        return None
    if method == "initialize":
        result = {
            "protocolVersion": params.get("protocolVersion", "2025-06-18"),
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "snassist-s5-stub", "version": "0.0.1"},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [TOOL]}
    elif method == "tools/call":
        if params.get("name") != TOOL["name"]:
            return {
                "jsonrpc": "2.0",
                "id": mid,
                "error": {"code": -32602, "message": f"unknown tool {params.get('name')}"},
            }
        args = params.get("arguments") or {}
        try:
            k = max(1, min(5, int(args.get("k", 3))))
            text, is_error = search(str(args.get("query", "")), k), False
        except Exception as e:  # spike: report the error to the client as tool output
            text, is_error = f"search_vault failed: {e}", True
        result = {"content": [{"type": "text", "text": text}], "isError": is_error}
    else:
        return {
            "jsonrpc": "2.0",
            "id": mid,
            "error": {"code": -32601, "message": f"method not found: {method}"},
        }
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def main() -> None:
    log({"event": "start", "argv": sys.argv[1:]})
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            resp: dict | None = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "parse error"},
            }
        else:
            log({"event": "recv", "method": msg.get("method"), "params": msg.get("params")})
            resp = handle(msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
    log({"event": "stop"})


if __name__ == "__main__":
    main()
