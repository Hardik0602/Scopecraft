#!/usr/bin/env python3
"""S2/S3/S4 spike: a stub OpenAI-compatible server that logs everything OpenCode sends.

Throwaway M0 script, not product code. Standard library only. Binds to 127.0.0.1 only.

Answers questions A2, A3, A4, A13 and A14:
  A2   does OpenCode use a custom OpenAI-compatible provider pointed here?
  A3   which requests does OpenCode send (main chat, titles, summaries, compaction, sub-agents)?
       Unknown paths are logged too (for example /v1/responses), never silently dropped.
  A4   how long does a client wait on a slow response? (--delay; disconnects are detected and timed)
  A13  how big is the first request? (chars/4 estimate; exact count with --replay-to-lmstudio)
  A14  does a per-project base URL (/p/<projectId>/v1/...) or header (X-Snassist-Project) arrive?

Routes (with or without a /p/<projectId> prefix):
  GET  /health
  GET  /v1/models
  POST /v1/chat/completions   streaming (SSE) and non-streaming; canned reply text
  anything else               logged, answered 404

Output (spikes/output/s2/, git-ignored):
  requests.jsonl       one summary line per request (Authorization header masked)
  bodies/NNNN.json     full request body of each request, to classify title/summary calls
  replay.jsonl         exact prompt_tokens from LM Studio for the first chat request(s)

Usage:
  python3 spikes/s2_stub_server.py [--port 8787] [--delay SECONDS] [--keepalive]
                                   [--replay-to-lmstudio http://127.0.0.1:1234/v1 --replay-model MODEL]
                                   [--call-tool search_vault [--call-args JSON]]   (S5: force one tool call)
"""

from __future__ import annotations

import argparse
import json
import re
import select
import socket
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parent / "output" / "s2"
PREFIX_RE = re.compile(r"^/p/(?P<pid>[A-Za-z0-9_-]+)(?P<rest>/.*)$")
PROJECT_HEADER = "X-Snassist-Project"
MODEL_ID = "stub-model"

ARGS: argparse.Namespace
LOCK = threading.Lock()
COUNTER = {"n": 0, "replays": 0}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def text_of(content: object) -> str:
    """Flatten OpenAI message content (string or list of parts) to text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict))
    return ""


def summarize(body: dict) -> dict:
    msgs = body.get("messages") or []
    tools = body.get("tools") or []
    system = "\n".join(
        text_of(m.get("content")) for m in msgs if m.get("role") in ("system", "developer")
    )
    users = [text_of(m.get("content")) for m in msgs if m.get("role") == "user"]
    chars_msgs = len(json.dumps(msgs, ensure_ascii=False))
    chars_tools = len(json.dumps(tools, ensure_ascii=False))
    return {
        "model": body.get("model"),
        "stream": bool(body.get("stream")),
        "roles": [m.get("role") for m in msgs],
        "tool_count": len(tools),
        "tool_names": [t.get("function", {}).get("name") for t in tools][:80],
        "chars_messages": chars_msgs,
        "chars_tools": chars_tools,
        "est_tokens_total": (chars_msgs + chars_tools) // 4,
        "est_tokens_tools": chars_tools // 4,
        "system_head": system[:160],
        "last_user_head": users[-1][:160] if users else "",
        "tool_results": [text_of(m.get("content"))[:300] for m in msgs if m.get("role") == "tool"],
        "max_tokens": body.get("max_tokens") or body.get("max_completion_tokens"),
        "other_keys": sorted(k for k in body if k not in ("messages", "tools", "model", "stream")),
    }


def write_jsonl(name: str, record: dict) -> None:
    with LOCK, (OUT_DIR / name).open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def replay(body: dict, n: int) -> None:
    """Send the same prompt to LM Studio with max_tokens=1 to get an exact prompt_tokens count."""
    payload = {k: v for k, v in body.items() if k in ("messages", "tools", "tool_choice")}
    payload.update(model=ARGS.replay_model, max_tokens=1, stream=False)
    req = urllib.request.Request(
        ARGS.replay_to_lmstudio.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    rec: dict = {"ts": now(), "request_no": n}
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            usage = json.load(r).get("usage", {})
        rec.update(prompt_tokens=usage.get("prompt_tokens"), with_tools=bool(body.get("tools")))
    except Exception as e:  # spike: record any failure and move on
        rec["error"] = f"{type(e).__name__}: {e}"[:300]
    write_jsonl("replay.jsonl", rec)
    print(f"[replay #{n}] {rec}")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: object) -> None:  # quiet default logging
        pass

    # ---- helpers -------------------------------------------------------
    def _route(self) -> tuple[str | None, str]:
        m = PREFIX_RE.match(self.path.split("?", 1)[0])
        return (m.group("pid"), m.group("rest")) if m else (None, self.path.split("?", 1)[0])

    def _headers_masked(self) -> dict:
        out = {}
        for k, v in self.headers.items():
            if k.lower() in ("authorization", "x-api-key", "api-key"):
                out[k] = f"<present, {len(v)} chars>"
            else:
                out[k] = v
        return out

    def _send_json(self, code: int, obj: dict) -> None:
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _client_gone(self) -> bool:
        """True if the client closed the connection (readable socket with no data)."""
        try:
            r, _, _ = select.select([self.connection], [], [], 0)
            return bool(r) and self.connection.recv(1, socket.MSG_PEEK) == b""
        except OSError:
            return True

    def _wait(self, rec: dict, keepalive: bool) -> bool:
        """Hold the response for --delay seconds. Returns False if the client gave up."""
        start = time.monotonic()
        last_ping = start
        while time.monotonic() - start < ARGS.delay:
            if self._client_gone():
                rec["client_gave_up_after_s"] = round(time.monotonic() - start, 1)
                return False
            if keepalive and time.monotonic() - last_ping >= ARGS.keepalive_every:
                try:
                    self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
                except OSError:
                    rec["client_gave_up_after_s"] = round(time.monotonic() - start, 1)
                    return False
                last_ping = time.monotonic()
            time.sleep(0.25)
        rec["waited_s"] = ARGS.delay
        return True

    def _send_tool_call(self, n: int, call: dict, rec: dict) -> None:
        """Answer with one tool call instead of text (S5: proves OpenCode runs the tool and returns its result)."""
        base = {"id": f"chatcmpl-stub{n}", "created": int(time.time()), "model": MODEL_ID}
        if not rec["stream"]:
            self._send_json(
                200,
                {
                    **base,
                    "object": "chat.completion",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "tool_calls",
                            "message": {"role": "assistant", "content": None, "tool_calls": [call]},
                        }
                    ],
                },
            )
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        chunk = {**base, "object": "chat.completion.chunk"}
        deltas = [
            ({"role": "assistant", "content": None, "tool_calls": [{"index": 0, **call}]}, None),
            ({}, "tool_calls"),
        ]
        for delta, finish in deltas:
            self.wfile.write(
                f"data: {json.dumps({**chunk, 'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}]})}\n\n".encode()
            )
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    # ---- handlers ------------------------------------------------------
    def do_GET(self) -> None:
        pid, rest = self._route()
        rec = {
            "ts": now(),
            "method": "GET",
            "path": self.path,
            "project_from_path": pid,
            "project_from_header": self.headers.get(PROJECT_HEADER),
            "headers": self._headers_masked(),
        }
        if rest == "/health":
            self._send_json(200, {"ok": True})
        elif rest == "/v1/models":
            self._send_json(
                200,
                {
                    "object": "list",
                    "data": [{"id": MODEL_ID, "object": "model", "owned_by": "stub"}],
                },
            )
        else:
            rec["unhandled"] = True
            self._send_json(404, {"error": {"message": f"stub: unhandled GET {rest}"}})
        write_jsonl("requests.jsonl", rec)
        print(f"GET  {self.path}  project={pid or self.headers.get(PROJECT_HEADER)}")

    def do_POST(self) -> None:
        pid, rest = self._route()
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        with LOCK:
            COUNTER["n"] += 1
            n = COUNTER["n"]
        (OUT_DIR / "bodies").mkdir(exist_ok=True)
        (OUT_DIR / "bodies" / f"{n:04d}.json").write_bytes(raw)
        rec: dict = {
            "ts": now(),
            "n": n,
            "method": "POST",
            "path": self.path,
            "project_from_path": pid,
            "project_from_header": self.headers.get(PROJECT_HEADER),
            "headers": self._headers_masked(),
        }
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            body = {}
            rec["bad_json"] = True

        if rest != "/v1/chat/completions":
            rec["unhandled"] = True
            rec["body_keys"] = sorted(body)
            self._send_json(404, {"error": {"message": f"stub: unhandled POST {rest}"}})
            write_jsonl("requests.jsonl", rec)
            print(f"POST {self.path}  UNHANDLED (logged)")
            return

        rec.update(summarize(body))
        print(
            f"POST {self.path} #{n} project={pid or rec['project_from_header']} stream={rec['stream']} "
            f"msgs={len(rec['roles'])} tools={rec['tool_count']} est_tokens={rec['est_tokens_total']} "
            f"system='{rec['system_head'][:60]}'"
        )
        if ARGS.replay_to_lmstudio and COUNTER["replays"] < ARGS.replay_count:
            COUNTER["replays"] += 1
            threading.Thread(target=replay, args=(body, n), daemon=True).start()

        reply = f"Stub reply #{n} for project {pid or rec['project_from_header'] or 'none'}."
        tool_call = None
        if ARGS.call_tool and not rec["tool_results"]:
            match = next((t for t in rec["tool_names"] if t and ARGS.call_tool in t), None)
            if match:
                tool_call = {
                    "id": f"call_stub{n}",
                    "type": "function",
                    "function": {"name": match, "arguments": ARGS.call_args},
                }
                rec["sent_tool_call"] = match
                print(f"   #{n} answering with a tool call to {match}")
        if rec["tool_results"]:
            print(f"   #{n} received tool result: {rec['tool_results'][-1][:120]!r}")
        t0 = time.monotonic()
        try:
            if tool_call:
                self._send_tool_call(n, tool_call, rec)
            elif rec["stream"]:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                if ARGS.delay and not self._wait(rec, ARGS.keepalive):
                    return
                base = {
                    "id": f"chatcmpl-stub{n}",
                    "object": "chat.completion.chunk",
                    "created": int(time.time()),
                    "model": MODEL_ID,
                }
                chunks = [{"role": "assistant", "content": ""}] + [
                    {"content": w + " "} for w in reply.split()
                ]
                for delta in chunks:
                    self.wfile.write(
                        f"data: {json.dumps({**base, 'choices': [{'index': 0, 'delta': delta, 'finish_reason': None}]})}\n\n".encode()
                    )
                    self.wfile.flush()
                final = {
                    **base,
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                    "usage": {
                        "prompt_tokens": rec["est_tokens_total"],
                        "completion_tokens": len(chunks),
                        "total_tokens": rec["est_tokens_total"] + len(chunks),
                    },
                }
                self.wfile.write(f"data: {json.dumps(final)}\n\ndata: [DONE]\n\n".encode())
                self.wfile.flush()
            else:
                if ARGS.delay and not self._wait(rec, keepalive=False):
                    return
                self._send_json(
                    200,
                    {
                        "id": f"chatcmpl-stub{n}",
                        "object": "chat.completion",
                        "created": int(time.time()),
                        "model": MODEL_ID,
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": reply},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {
                            "prompt_tokens": rec["est_tokens_total"],
                            "completion_tokens": 8,
                            "total_tokens": rec["est_tokens_total"] + 8,
                        },
                    },
                )
        except OSError as e:
            rec["client_gave_up_after_s"] = round(time.monotonic() - t0, 1)
            rec["write_error"] = type(e).__name__
        finally:
            write_jsonl("requests.jsonl", rec)
            if "client_gave_up_after_s" in rec:
                print(f"   #{n} client gave up after {rec['client_gave_up_after_s']}s")


def main() -> None:
    global ARGS
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument(
        "--delay",
        type=float,
        default=0,
        help="seconds to hold each chat response before the first byte",
    )
    ap.add_argument(
        "--keepalive",
        action="store_true",
        help="send SSE comment pings while holding a streaming response",
    )
    ap.add_argument("--keepalive-every", type=float, default=10)
    ap.add_argument("--replay-to-lmstudio", metavar="URL", help="e.g. http://127.0.0.1:1234/v1")
    ap.add_argument("--replay-model", help="LM Studio model id for the replay")
    ap.add_argument("--replay-count", type=int, default=3, help="how many chat requests to replay")
    ap.add_argument(
        "--call-tool",
        metavar="NAME",
        help="answer with a tool call to the first offered tool whose name contains NAME (S5)",
    )
    ap.add_argument(
        "--call-args",
        default='{"query": "GlideRecord addQuery", "k": 2}',
        help="JSON arguments for --call-tool",
    )
    ARGS = ap.parse_args()
    if ARGS.replay_to_lmstudio and not ARGS.replay_model:
        ap.error("--replay-to-lmstudio needs --replay-model")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    sys.stdout.reconfigure(line_buffering=True)  # show each request at once, even when piped
    server = ThreadingHTTPServer(("127.0.0.1", ARGS.port), Handler)
    print(
        f"S2 stub on http://127.0.0.1:{ARGS.port}  delay={ARGS.delay}s keepalive={ARGS.keepalive}  log={OUT_DIR / 'requests.jsonl'}"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")


if __name__ == "__main__":
    main()
