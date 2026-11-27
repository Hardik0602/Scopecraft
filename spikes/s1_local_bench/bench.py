#!/usr/bin/env python3
"""S1 spike: local model speed, memory and heat over a 10+ minute session (assumption A1).

Throwaway M0 script, not product code. Standard library only. Talks only to a local
OpenAI-compatible server (LM Studio by default); no keys, no network beyond loopback.

Loop for --minutes, cycling through prompts.json. Requests alternate between:
  short  the prompt alone (system + question), like a light agent turn
  long   the same question after ~--pad-tokens of real ServiceNow docs text from the S6 clone
         (a different slice every time, so the server cannot reuse a cached prefix). This
         approximates a 16K-context turn: agent prompt + vault results + a file.

Per request it records: prompt and completion tokens (server usage), time to first token
(prompt processing), time to first answer token (after any <think> / reasoning part),
generation tokens per second, total time. Every --sample-every seconds it records system
memory free %, the resident memory of LM Studio processes, and `pmset -g therm` (heat).

Writes spikes/output/s1/<run>/requests.csv, samples.csv, answers.md (for a quality read)
and summary.txt (medians, first vs last 3 minutes to show throttling).

Usage:
  python3 spikes/s1_local_bench/bench.py --model <id> [--minutes 12] [--pad-tokens 10000]
         [--endpoint http://127.0.0.1:1234/v1] [--max-tokens 2048]
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import statistics
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path

# Set by --no-think / --extra-body; merged into every request (also used by rag_check.py).
EXTRA_BODY: dict = {}
SYSTEM_SUFFIX = ""

# LM Studio honours reasoning_effort "none" for Qwen3.5 (M0 probe, 2026-11-22); it ignored
# chat_template_kwargs.enable_thinking=false, a /no_think tag (system or user), "low", and reasoning.effort.
NO_THINK_BODY = {"reasoning_effort": "none"}
NO_THINK_TAG = ""


def apply_thinking_options(no_think: bool, extra_body: str | None) -> None:
    """Configure module-level request extras from CLI flags."""
    global SYSTEM_SUFFIX
    if no_think:
        EXTRA_BODY.update(NO_THINK_BODY)
        SYSTEM_SUFFIX = NO_THINK_TAG
    if extra_body:
        EXTRA_BODY.update(json.loads(extra_body))


HERE = Path(__file__).resolve().parent
SPIKES = HERE.parent
DOCS_ROOT = SPIKES / "output" / "s6" / "docs-cache" / "brazil" / "markdown" / "api-reference"


def load_padding_corpus() -> str:
    """Concatenate public ServiceNow API docs from the S6 clone (falls back to a fixed text)."""
    if not DOCS_ROOT.is_dir():
        print(f"note: {DOCS_ROOT} missing; padding uses repeated filler text", file=sys.stderr)
        return "GlideRecord provides data access. addQuery adds a filter. query runs it. " * 4000
    parts = []
    for p in sorted(DOCS_ROOT.rglob("*.md"))[:600]:
        parts.append(p.read_text(encoding="utf-8", errors="replace"))
    return "\n\n".join(parts)


def sample_system(stop: threading.Event, rows: list[dict], every: float, t0: float) -> None:
    """Background sampler: memory free %, LM Studio RSS, thermal note."""
    while not stop.is_set():
        row: dict = {"t_s": round(time.monotonic() - t0, 1)}
        try:
            mp = subprocess.run(
                ["memory_pressure", "-Q"], capture_output=True, text=True, timeout=10
            ).stdout
            m = re.search(r"free percentage:\s*(\d+)%", mp)
            row["mem_free_pct"] = int(m.group(1)) if m else ""
        except Exception:
            row["mem_free_pct"] = ""
        try:
            ps = subprocess.run(
                ["ps", "-axo", "rss=,command="], capture_output=True, text=True, timeout=10
            ).stdout
            rss_kb = sum(
                int(line.split(None, 1)[0])
                for line in ps.splitlines()
                if re.search(r"LM Studio|lmstudio|llmster", line, re.I)
            )
            row["lmstudio_rss_gb"] = round(rss_kb / 1024 / 1024, 2)
        except Exception:
            row["lmstudio_rss_gb"] = ""
        try:
            th = subprocess.run(
                ["pmset", "-g", "therm"], capture_output=True, text=True, timeout=10
            ).stdout
            lines = [l.strip() for l in th.splitlines() if l.strip() and not l.startswith("Note:")]
            row["therm"] = " | ".join(lines)[:160] or "no thermal warning recorded"
        except Exception:
            row["therm"] = ""
        rows.append(row)
        stop.wait(every)


def stream_chat(
    endpoint: str, model: str, messages: list[dict], max_tokens: int, timeout: float
) -> dict:
    """One streaming chat call; returns timings, usage and the answer text."""
    if SYSTEM_SUFFIX and messages and messages[0].get("role") == "system":
        messages = [{**messages[0], "content": messages[0]["content"] + SYSTEM_SUFFIX}] + messages[
            1:
        ]
    body = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": 0.2,
        "stream": True,
        "stream_options": {"include_usage": True},
        **EXTRA_BODY,
    }
    req = urllib.request.Request(
        endpoint.rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    t_start = time.monotonic()
    t_first = t_answer = None
    content, reasoning, chunks, usage = [], [], 0, {}
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            obj = json.loads(data)
            if obj.get("usage"):
                usage = obj["usage"]
            for ch in obj.get("choices") or []:
                d = ch.get("delta") or {}
                r = d.get("reasoning_content") or d.get("reasoning") or ""
                c = d.get("content") or ""
                if (r or c) and t_first is None:
                    t_first = time.monotonic()
                if r:
                    reasoning.append(r)
                if c:
                    content.append(c)
                    chunks += 1
                    joined = "".join(content)
                    # Inline <think>...</think>: the answer starts after the closing tag.
                    if t_answer is None and ("<think>" not in joined or "</think>" in joined):
                        if not joined.lstrip().startswith("<think>") or "</think>" in joined:
                            t_answer = time.monotonic()
    t_end = time.monotonic()
    text = "".join(content)
    answer = text.split("</think>", 1)[1] if "</think>" in text else text
    completion = usage.get("completion_tokens") or chunks
    gen_time = (t_end - t_first) if t_first else 0
    return {
        "prompt_tokens": usage.get("prompt_tokens", ""),
        "completion_tokens": completion,
        "ttft_s": round((t_first or t_end) - t_start, 2),
        "t_answer_s": round((t_answer or t_end) - t_start, 2),
        "gen_tps": round(completion / gen_time, 1) if gen_time > 0 else "",
        "total_s": round(t_end - t_start, 2),
        "reasoning_chars": len("".join(reasoning)) + (len(text) - len(answer)),
        "answer": answer.strip(),
    }


TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "read",
            "description": "Read a file from the project.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit",
            "description": "Replace an exact string in a file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "old_string": {"type": "string"},
                    "new_string": {"type": "string"},
                },
                "required": ["path", "old_string", "new_string"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_vault",
            "description": "Search the local ServiceNow documentation.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    },
]

# (id, prompt, expected tool or None, check on the parsed arguments)
TOOL_CASES = [
    (
        "read_file",
        "Open src/x_acme_widget/WidgetOrderAjax.js and tell me what getOpenOrderCount does.",
        "read",
        lambda a: "WidgetOrderAjax" in a.get("path", ""),
    ),
    (
        "search_docs",
        "Look up in the ServiceNow documentation how GlideAjax getXMLAnswer works.",
        "search_vault",
        lambda a: bool(a.get("query")),
    ),
    (
        "edit_file",
        "In br_priority.js replace the text `u_acme_priority = 2` with `u_acme_priority = 1`.",
        "edit",
        lambda a: (
            "u_acme_priority = 2" in a.get("old_string", "")
            and "u_acme_priority = 1" in a.get("new_string", "")
        ),
    ),
    ("no_tool", "In one sentence: what does a before Business Rule do?", None, lambda a: True),
]


def tool_check(endpoint: str, model: str, system: str, timeout: float) -> list[dict]:
    """Non-streaming tool-call probes: right tool, valid JSON arguments, no tool when none is needed."""
    results = []
    for cid, prompt, expected, check in TOOL_CASES:
        body = {
            "model": model,
            "temperature": 0,
            "max_tokens": 512,
            "tools": TOOLS,
            "tool_choice": "auto",
            "messages": [
                {
                    "role": "system",
                    "content": system + " Use the tools when they help." + SYSTEM_SUFFIX,
                },
                {"role": "user", "content": prompt},
            ],
            **EXTRA_BODY,
        }
        req = urllib.request.Request(
            endpoint.rstrip("/") + "/chat/completions",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )
        rec: dict = {"case": cid, "expected": expected or "(none)"}
        t = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                msg = (json.load(r).get("choices") or [{}])[0].get("message") or {}
            calls = msg.get("tool_calls") or []
            rec["called"] = (
                ",".join(c.get("function", {}).get("name", "?") for c in calls) or "(none)"
            )
            if expected is None:
                rec["ok"] = not calls
            elif calls and calls[0].get("function", {}).get("name") == expected:
                try:
                    args = json.loads(calls[0]["function"].get("arguments") or "{}")
                    rec["args"] = json.dumps(args)[:160]
                    rec["ok"] = bool(check(args))
                except json.JSONDecodeError:
                    rec["ok"], rec["args"] = (
                        False,
                        "invalid JSON: " + str(calls[0]["function"].get("arguments"))[:120],
                    )
            else:
                rec["ok"] = False
                rec["text"] = (msg.get("content") or "")[:160]
        except Exception as e:  # spike: record and continue
            rec["ok"], rec["error"] = False, f"{type(e).__name__}: {e}"[:160]
        rec["s"] = round(time.monotonic() - t, 1)
        print(
            f"tool-check {cid:<12} expected={rec['expected']:<12} called={rec.get('called', '-'):<12} ok={rec['ok']} {rec['s']}s {rec.get('args', rec.get('text', rec.get('error', '')))}"
        )
        results.append(rec)
    return results


def med(values: list) -> float | str:
    nums = [v for v in values if isinstance(v, (int, float))]
    return round(statistics.median(nums), 2) if nums else ""


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--model", required=True, help="model id as the server lists it")
    ap.add_argument("--endpoint", default="http://127.0.0.1:1234/v1")
    ap.add_argument("--minutes", type=float, default=12)
    ap.add_argument(
        "--pad-tokens",
        type=int,
        default=10000,
        help="approx extra tokens on 'long' requests (chars/4)",
    )
    ap.add_argument("--max-tokens", type=int, default=2048)
    ap.add_argument("--timeout", type=float, default=600)
    ap.add_argument("--sample-every", type=float, default=30)
    ap.add_argument("--label", default="", help="optional run label for the output folder")
    ap.add_argument(
        "--tool-check", action="store_true", help="run 4 tool-call probes before the timed loop"
    )
    ap.add_argument(
        "--no-think",
        action="store_true",
        help="send reasoning_effort=none so hybrid models skip thinking",
    )
    ap.add_argument(
        "--extra-body",
        help='JSON merged into every request body, e.g. \'{"reasoning_effort": "low"}\'',
    )
    args = ap.parse_args()
    apply_thinking_options(args.no_think, args.extra_body)

    spec = json.loads((HERE / "prompts.json").read_text())
    corpus = load_padding_corpus()
    run = datetime.now().strftime("%Y%m%d-%H%M%S") + (f"-{args.label}" if args.label else "")
    out = SPIKES / "output" / "s1" / run
    out.mkdir(parents=True, exist_ok=True)
    sys.stdout.reconfigure(line_buffering=True)

    tool_results: list[dict] = []
    if args.tool_check:
        tool_results = tool_check(args.endpoint, args.model, spec["system"], args.timeout)
        (out / "toolcheck.json").write_text(json.dumps(tool_results, indent=2))

    t0 = time.monotonic()
    samples: list[dict] = []
    stop = threading.Event()
    sampler = threading.Thread(
        target=sample_system, args=(stop, samples, args.sample_every, t0), daemon=True
    )
    sampler.start()

    rows: list[dict] = []
    answers: list[str] = []
    pad_chars = args.pad_tokens * 4
    offset, i, consecutive_errors = 0, 0, 0
    print(
        f"S1 bench: model={args.model} minutes={args.minutes} pad≈{args.pad_tokens} tokens -> {out}"
    )
    try:
        while time.monotonic() - t0 < args.minutes * 60:
            p = spec["prompts"][i % len(spec["prompts"])]
            kind = "short" if i % 2 == 0 else "long"
            messages = [{"role": "system", "content": spec["system"]}]
            if kind == "long":
                if offset + pad_chars > len(corpus):
                    offset = 0
                pad = corpus[offset : offset + pad_chars]
                offset += pad_chars
                messages.append(
                    {
                        "role": "user",
                        "content": "Reference documentation (search results):\n\n" + pad,
                    }
                )
                messages.append({"role": "assistant", "content": "Noted. What do you need?"})
            messages.append({"role": "user", "content": p["text"]})
            t_rel = round(time.monotonic() - t0, 1)
            try:
                r = stream_chat(args.endpoint, args.model, messages, args.max_tokens, args.timeout)
                err = ""
            except Exception as e:  # spike: record and continue
                r, err = {}, f"{type(e).__name__}: {e}"[:200]
            row = {
                "i": i,
                "t_s": t_rel,
                "kind": kind,
                "prompt_id": p["id"],
                **{k: v for k, v in r.items() if k != "answer"},
                "error": err,
            }
            rows.append(row)
            print(
                f"#{i:<3} t={t_rel:>6}s {kind:5} {p['id']:<16} prompt={row.get('prompt_tokens', '?'):>6} out={row.get('completion_tokens', '?'):>5} "
                f"ttft={row.get('ttft_s', '?')}s answer@{row.get('t_answer_s', '?')}s gen={row.get('gen_tps', '?')} tok/s total={row.get('total_s', '?')}s {err}"
            )
            if r:
                answers.append(
                    f"## #{i} {kind} {p['id']} ({row.get('total_s')} s)\n\n{p['text']}\n\n---\n\n{r['answer']}\n"
                )
                consecutive_errors = 0
            else:
                consecutive_errors += 1
                if consecutive_errors >= 5:
                    print("5 errors in a row; is the server running and the model loaded? stopping")
                    break
                time.sleep(2)  # do not hot-loop on a dead server
            i += 1
    except KeyboardInterrupt:
        print("interrupted; writing results")
    finally:
        stop.set()
        sampler.join(timeout=15)

    fields = [
        "i",
        "t_s",
        "kind",
        "prompt_id",
        "prompt_tokens",
        "completion_tokens",
        "ttft_s",
        "t_answer_s",
        "gen_tps",
        "total_s",
        "reasoning_chars",
        "error",
    ]
    with (out / "requests.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    with (out / "samples.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["t_s", "mem_free_pct", "lmstudio_rss_gb", "therm"])
        w.writeheader()
        w.writerows(samples)
    (out / "answers.md").write_text("\n".join(answers))

    ok = [r for r in rows if not r["error"]]
    lines = [
        f"model: {args.model}",
        f"endpoint: {args.endpoint}",
        f"run: {run}",
        f"duration_min: {round((time.monotonic() - t0) / 60, 1)}",
        f"requests: {len(rows)} ({len(rows) - len(ok)} errors)",
    ]
    if tool_results:
        lines.append(
            f"tool_check: {sum(r['ok'] for r in tool_results)}/{len(tool_results)} ok  "
            + "  ".join(f"{r['case']}={'ok' if r['ok'] else 'FAIL'}" for r in tool_results)
        )
    for kind in ("short", "long"):
        k = [r for r in ok if r["kind"] == kind]
        if not k:
            continue
        lines.append(
            f"[{kind}] n={len(k)} median prompt_tokens={med([r['prompt_tokens'] for r in k])} "
            f"ttft_s={med([r['ttft_s'] for r in k])} answer_starts_s={med([r['t_answer_s'] for r in k])} "
            f"gen_tps={med([r['gen_tps'] for r in k])} total_s={med([r['total_s'] for r in k])} "
            f"completion_tokens={med([r['completion_tokens'] for r in k])}"
        )
    first = [r["gen_tps"] for r in ok if r["t_s"] <= 180]
    last = [r["gen_tps"] for r in ok if r["t_s"] >= max(0, args.minutes * 60 - 180)]
    lines.append(
        f"gen_tps median first 3 min={med(first)} last 3 min={med(last)} (a drop suggests thermal throttling)"
    )
    if samples:
        lines.append(
            f"mem_free_pct min={min((s['mem_free_pct'] for s in samples if s['mem_free_pct'] != ''), default='')} "
            f"lmstudio_rss_gb max={max((s['lmstudio_rss_gb'] for s in samples if s['lmstudio_rss_gb'] != ''), default='')}"
        )
        lines.append(f"therm first: {samples[0].get('therm')}")
        lines.append(f"therm last:  {samples[-1].get('therm')}")
    lines.append(
        "Fill in yourself: did the Mac get hot or loud? Were replies fast enough to work with? (answers in answers.md)"
    )
    (out / "summary.txt").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
