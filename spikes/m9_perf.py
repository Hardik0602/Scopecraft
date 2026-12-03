#!/usr/bin/env python3
"""M9 performance pass (guide §8 M9): how much time and memory Scopecraft itself adds.

Throwaway script, synthetic data only, no cloud key, nothing under ~/.scopecraft:
every run uses a temp HOME and config, and a free port (never 8787).

  .venv/bin/python spikes/m9_perf.py                 # everything that needs no LM Studio
  .venv/bin/python spikes/m9_perf.py --lmstudio      # also: LM Studio direct vs through the proxy

Parts:
  proxy     a real `scopecraft proxy start` in front of a stub LM Studio (instant, fixed
            reply), with a ~4K-token OpenCode-shaped request: time direct to the stub vs
            through the proxy, plain and streamed (p50/p95), and the proxy's memory.
  redaction redact_for_cloud on a ~16K-token request built from the leak corpus, the
            restore of a reply of the same size, and stream restore of 5,000 chunks.
  search    the 20 retrieval questions against the M3 scratch index
            (spikes/output/m3/config.yaml), 3 rounds each.
  cli       `scopecraft --version` and `scopecraft doctor` start-up.
  lmstudio  (--lmstudio) 5 short and 2 long requests, LM Studio direct vs through the
            proxy: time to first answer byte and total. Needs LM Studio serving
            local.model at http://127.0.0.1:1234/v1.

Output: spikes/output/m9/perf-<label>.json and a summary on screen; paste the summary.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "src"), str(REPO / "tests")]

import httpx  # noqa: E402
import yaml  # noqa: E402

SCOPECRAFT = REPO / ".venv" / "bin" / "scopecraft"
OUT = REPO / "spikes" / "output" / "m9"
CORPUS = REPO / "tests" / "fixtures" / "leak_corpus"
LMSTUDIO = "http://127.0.0.1:1234/v1"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def stats(samples: list[float]) -> dict[str, float]:
    ms = sorted(s * 1000 for s in samples)
    p95 = ms[min(len(ms) - 1, int(round(0.95 * (len(ms) - 1))))]
    return {"n": len(ms), "p50_ms": round(statistics.median(ms), 2), "p95_ms": round(p95, 2),
            "max_ms": round(ms[-1], 2)}


# --- a ~4K-token OpenCode-shaped request (synthetic) ---------------------------------


def agent_request(prompt_chars: int = 16000, stream: bool = False) -> dict[str, Any]:
    system = ("You are an assistant for ServiceNow developers on the Acme Widgets app. "
              "Follow the project rules. ") * (prompt_chars // 100)
    tools = [
        {"type": "function", "function": {"name": name, "description": f"The {name} tool.",
                                          "parameters": {"type": "object", "properties": {
                                              "path": {"type": "string"}}}}}
        for name in ("read", "edit", "write", "glob", "grep", "shell")
    ]
    return {"model": "scopecraft/local", "stream": stream, "max_completion_tokens": 256,
            "messages": [{"role": "system", "content": system[:prompt_chars]},
                         {"role": "user", "content": "What does GlideAjax getXMLAnswer do?"}],
            "tools": tools}


# --- stub LM Studio ---------------------------------------------------------------------

REPLY = {"id": "c1", "object": "chat.completion", "model": "stub",
         "choices": [{"index": 0, "message": {"role": "assistant", "content": "Stub answer."},
                      "finish_reason": "stop"}],
         "usage": {"prompt_tokens": 4000, "completion_tokens": 3, "total_tokens": 4003}}


class Stub(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args: Any) -> None:
        return

    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        body = json.dumps({"data": [{"id": "gemma-4-26b-a4b-it-qat-mlx"}]}).encode()
        self._send(200, body, "application/json")

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        request = json.loads(self.rfile.read(length) or b"{}")
        if request.get("stream"):
            events = [{"choices": [{"index": 0, "delta": {"role": "assistant", "content": w}}]}
                      for w in ("Stub ", "answer", ".")]
            text = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
            self._send(200, text.encode(), "text/event-stream")
        else:
            self._send(200, json.dumps(REPLY).encode(), "application/json")


def start_stub() -> tuple[ThreadingHTTPServer, int]:
    port = free_port()
    server = ThreadingHTTPServer(("127.0.0.1", port), Stub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, port


# --- the real proxy ---------------------------------------------------------------------


def write_config(home: Path, local_endpoint: str, listen_port: int) -> Path:
    config = home / ".scopecraft" / "config.yaml"
    config.parent.mkdir(parents=True)
    data = {
        "instance": {"release": "brazil"},
        "docs": {"vaultPath": str(home / "vault"), "clonePath": str(home / "clone")},
        "search": {"indexPath": str(home / "index")},
        "local": {"endpoint": local_endpoint},
        "proxy": {"listen": f"127.0.0.1:{listen_port}"},
        "cloud": {"enabled": False},
    }
    config.write_text(yaml.safe_dump(data))
    return config


def start_proxy(home: Path, config: Path, port: int) -> subprocess.Popen[bytes]:
    env = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY")}
    env.update(HOME=str(home), SCOPECRAFT_CONFIG=str(config))
    proc = subprocess.Popen([str(SCOPECRAFT), "proxy", "start"], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            stdin=subprocess.DEVNULL)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"http://127.0.0.1:{port}/health", timeout=1).status_code == 200:
                return proc
        except httpx.HTTPError:
            time.sleep(0.1)
    proc.terminate()
    raise SystemExit("the proxy did not start within 20 s")


def rss_mb(pid: int) -> float:
    out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True)
    return round(int(out.stdout.strip() or 0) / 1024, 1)


def timed_requests(client: httpx.Client, url: str, body: dict[str, Any], n: int) -> list[float]:
    samples = []
    for _ in range(n):
        start = time.perf_counter()
        if body.get("stream"):
            with client.stream("POST", url, json=body) as response:
                for _chunk in response.iter_bytes():
                    pass
                assert response.status_code == 200, response.status_code
        else:
            response = client.post(url, json=body)
            assert response.status_code == 200, response.text[:200]
        samples.append(time.perf_counter() - start)
    return samples


def part_proxy(n: int) -> dict[str, Any]:
    stub, stub_port = start_stub()
    proxy_port = free_port()
    with tempfile.TemporaryDirectory(prefix="scopecraft-perf-") as folder:
        home = Path(folder)
        config = write_config(home, f"http://127.0.0.1:{stub_port}/v1", proxy_port)
        proc = start_proxy(home, config, proxy_port)
        try:
            rss_start = rss_mb(proc.pid)
            result: dict[str, Any] = {"request_chars": len(json.dumps(agent_request()))}
            with httpx.Client(timeout=30) as client:
                for stream in (False, True):
                    body = agent_request(stream=stream)
                    kind = "stream" if stream else "plain"
                    timed_requests(client, f"http://127.0.0.1:{proxy_port}/v1/chat/completions",
                                   body, 5)  # warm-up
                    direct = timed_requests(
                        client, f"http://127.0.0.1:{stub_port}/v1/chat/completions", body, n)
                    proxied = timed_requests(
                        client, f"http://127.0.0.1:{proxy_port}/v1/chat/completions", body, n)
                    result[f"direct_{kind}"] = stats(direct)
                    result[f"proxy_{kind}"] = stats(proxied)
                    result[f"added_{kind}_p50_ms"] = round(
                        result[f"proxy_{kind}"]["p50_ms"] - result[f"direct_{kind}"]["p50_ms"], 2)
            result["proxy_rss_mb_start"] = rss_start
            result["proxy_rss_mb_end"] = rss_mb(proc.pid)
            return result
        finally:
            proc.terminate()
            proc.wait(10)
            stub.shutdown()


# --- redaction --------------------------------------------------------------------------


def part_redaction() -> dict[str, Any]:
    from redaction_fixture import make_project  # synthetic project and profile

    from scopecraft.redaction.engine import redact_for_cloud, restore_response
    from scopecraft.redaction.stream import ChunkRestorer

    corpus = "\n\n".join(p.read_text() for p in sorted(CORPUS.glob("*")) if p.suffix != ".yaml")
    text = (corpus * (64000 // len(corpus) + 1))[:64000]  # ~16K tokens by chars/4
    body = {"messages": [{"role": "system", "content": "You help with ServiceNow."},
                         {"role": "user", "content": f"Review these files:\n{text}"}]}
    with tempfile.TemporaryDirectory(prefix="scopecraft-perf-") as folder:
        effective = make_project(Path(folder))
        samples, result = [], None
        for _ in range(5):
            start = time.perf_counter()
            result = redact_for_cloud(body, effective)
            samples.append(time.perf_counter() - start)
        assert result is not None
        payload_text = result.payload["messages"][1]["content"]
        reply = {"choices": [{"index": 0, "message": {"role": "assistant",
                                                      "content": payload_text}}]}
        restore = []
        for _ in range(5):
            start = time.perf_counter()
            restore_response(reply, result.mapping)
            restore.append(time.perf_counter() - start)
        pieces = [payload_text[i:i + 12] for i in range(0, len(payload_text), 12)][:5000]
        start = time.perf_counter()
        restorer = ChunkRestorer(result.mapping)
        for piece in pieces:
            restorer.restore({"choices": [{"index": 0, "delta": {"content": piece}}]})
        restorer.flush()
        stream_s = time.perf_counter() - start
    return {"request_chars": len(text), "placeholders": sum(result.counts.values()),
            "redact": stats(samples), "restore_whole_reply": stats(restore),
            "stream_restore_5000_chunks_ms": round(stream_s * 1000, 1),
            "stream_restore_per_chunk_us": round(stream_s / len(pieces) * 1e6, 1)}


# --- search -----------------------------------------------------------------------------


def part_search() -> dict[str, Any]:
    from scopecraft.config.loader import load_global
    from scopecraft.vault.search import search

    config_path = REPO / "spikes" / "output" / "m3" / "config.yaml"
    if not config_path.is_file():
        return {"skipped": f"{config_path} not found"}
    config = load_global(config_path)
    questions = yaml.safe_load((REPO / "tests/fixtures/retrieval/questions.yaml").read_text())
    texts = [q["question"] for q in questions["questions"]]
    samples = []
    for _round in range(3):
        for text in texts:
            start = time.perf_counter()
            search(config, text)
            samples.append(time.perf_counter() - start)
    return {"queries": stats(samples)}


# --- CLI start-up -----------------------------------------------------------------------


def part_cli() -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="scopecraft-perf-") as folder:
        home = Path(folder)
        config = write_config(home, "http://127.0.0.1:9/v1", free_port())  # nothing listens
        env = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY")}
        env.update(HOME=str(home), SCOPECRAFT_CONFIG=str(config))
        out: dict[str, Any] = {}
        for name, args, runs in (("version", ["--version"], 5), ("doctor", ["doctor"], 3)):
            samples = []
            for _ in range(runs):
                start = time.perf_counter()
                subprocess.run([str(SCOPECRAFT), *args], env=env, capture_output=True,
                               cwd=home, check=False)
                samples.append(time.perf_counter() - start)
            out[name] = stats(samples)
        return out


# --- LM Studio (user's Mac) -------------------------------------------------------------


def first_byte_and_total(client: httpx.Client, url: str, body: dict[str, Any]) -> tuple[float, float]:
    start = time.perf_counter()
    first = None
    with client.stream("POST", url, json=body) as response:
        for line in response.iter_lines():
            if first is None and '"content"' in line and '"content":""' not in line:
                first = time.perf_counter() - start
        assert response.status_code == 200, response.status_code
    total = time.perf_counter() - start
    return (first if first is not None else total), total


def part_lmstudio(model: str) -> dict[str, Any]:
    try:
        httpx.get(f"{LMSTUDIO}/models", timeout=3).raise_for_status()
    except httpx.HTTPError as exc:
        return {"skipped": f"LM Studio not reachable at {LMSTUDIO} ({exc.__class__.__name__})"}
    proxy_port = free_port()
    with tempfile.TemporaryDirectory(prefix="scopecraft-perf-") as folder:
        home = Path(folder)
        config = write_config(home, LMSTUDIO, proxy_port)
        proc = start_proxy(home, config, proxy_port)
        out: dict[str, Any] = {}
        try:
            with httpx.Client(timeout=600) as client:
                for label, chars, runs in (("short", 400, 5), ("long", 16000, 2)):
                    body = agent_request(prompt_chars=chars, stream=True)
                    body.pop("tools")
                    body["model"] = model
                    rows: dict[str, list[tuple[float, float]]] = {"direct": [], "proxy": []}
                    for _ in range(runs):  # alternate, so warm caches favour neither side
                        rows["direct"].append(first_byte_and_total(
                            client, f"{LMSTUDIO}/chat/completions", body))
                        rows["proxy"].append(first_byte_and_total(
                            client, f"http://127.0.0.1:{proxy_port}/v1/chat/completions", body))
                    for side, pairs in rows.items():
                        out[f"{label}_{side}"] = {
                            "first_answer_byte": stats([p[0] for p in pairs]),
                            "total": stats([p[1] for p in pairs]),
                        }
            out["proxy_rss_mb_end"] = rss_mb(proc.pid)
            return out
        finally:
            proc.terminate()
            proc.wait(10)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--lmstudio", action="store_true")
    parser.add_argument("--model", default="gemma-4-26b-a4b-it-qat-mlx")
    parser.add_argument("--label", default=time.strftime("%Y%m%d-%H%M%S"))
    args = parser.parse_args()
    results: dict[str, Any] = {"label": args.label, "python": sys.version.split()[0]}
    parts = [("proxy", lambda: part_proxy(args.requests)), ("redaction", part_redaction),
             ("search", part_search), ("cli", part_cli)]
    if args.lmstudio:
        parts.append(("lmstudio", lambda: part_lmstudio(args.model)))
    for name, run in parts:
        print(f"running {name} ...", flush=True)
        results[name] = run()
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"perf-{args.label}.json"
    path.write_text(json.dumps(results, indent=2))
    print(json.dumps(results, indent=2))
    print(f"\nwrote {path.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
