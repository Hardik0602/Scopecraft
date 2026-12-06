#!/usr/bin/env python3
"""M11 spike: what each local model does with `reasoning_effort` (docs/plans/M11.md).

Throwaway script, Python standard library only, synthetic text only, no cloud, no key,
nothing under ~/.scopecraft. It talks straight to LM Studio (not to the proxy).

For every LLM LM Studio has downloaded (or only the ones named with --models), it sends
one short, made-up chat-title request like OpenCode's, three times:

  absent   no reasoning_effort (what chats, summaries and compaction send)
  low      reasoning_effort "low" (what OpenCode's title request sends)
  none     reasoning_effort "none" (what M11 would make the proxy send)

and records the HTTP status, the time, the reasoning tokens or characters, and the
title. It also saves what LM Studio's native API says about each model, to see whether
it reports which models can think.

Before you run it: stop the proxy (Ctrl + C in its window) and close OpenChamber chats,
so nothing else asks LM Studio to load models meanwhile. LM Studio's server must be on.

  .venv/bin/python spikes/m11_reasoning.py
  .venv/bin/python spikes/m11_reasoning.py --models qwen/qwen3.5-9b   # one model only

Models are loaded at a small context (4096) one at a time. A model that does not fit
next to the ones already loaded gets room by unloading those; at the end the script
unloads what it loaded and loads back what was loaded before, at the same context.

Output: spikes/output/m11/reasoning-<label>.json and a summary table; paste the table.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

OUT_DIR = Path(__file__).resolve().parent / "output" / "m11"
SPIKE_CONTEXT = 4096
MAX_TOKENS = 1024  # bounds a model that thinks until the limit
REQUEST_TIMEOUT = 240.0
LOAD_TIMEOUT = 300.0

# Synthetic, shaped like OpenCode's title request (system head seen in spikes/output/s2).
SYSTEM = (
    "You name conversations so the user can find them later in a list of past sessions. "
    "Reply with a title of two to four words and nothing else."
)
USER = "How do I query x_acme_widget records where u_acme_priority is 1 with GlideRecord?"

VARIANTS: dict[str, dict[str, Any]] = {
    "absent": {},
    "low": {"reasoning_effort": "low"},
    "none": {"reasoning_effort": "none"},
}


def call(base: str, method: str, path: str, body: Any = None, timeout: float = 30.0):
    """(status, parsed JSON or text, seconds)."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method)  # noqa: S310 (http only)
    req.add_header("Content-Type", "application/json")
    start = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            raw = resp.read().decode("utf-8", "replace")
            status = resp.status
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", "replace")
        status = err.code
    except (urllib.error.URLError, TimeoutError) as err:
        return 0, f"{type(err).__name__}: {err}", time.monotonic() - start
    seconds = time.monotonic() - start
    try:
        return status, json.loads(raw), seconds
    except ValueError:
        return status, raw[:500], seconds


def native_models(native: str) -> list[dict[str, Any]]:
    status, payload, _ = call(native, "GET", "/models")
    models = payload.get("models") if isinstance(payload, dict) else None
    if status != 200 or not isinstance(models, list):
        sys.exit(f"LM Studio's native model list is not available ({status}): is the server on?")
    return [m for m in models if isinstance(m, dict) and isinstance(m.get("key"), str)]


def loaded_map(native: str) -> dict[str, list[tuple[str, int | None]]]:
    found: dict[str, list[tuple[str, int | None]]] = {}
    for entry in native_models(native):
        for inst in entry.get("loaded_instances") or []:
            if isinstance(inst, dict) and isinstance(inst.get("id"), str):
                cfg = inst.get("config") if isinstance(inst.get("config"), dict) else {}
                ctx = cfg.get("context_length")
                found.setdefault(entry["key"], []).append(
                    (inst["id"], ctx if isinstance(ctx, int) else None)
                )
    return found


def is_llm(entry: dict[str, Any]) -> bool:
    kind = entry.get("type")
    return (kind in (None, "llm")) and "embed" not in entry["key"].lower()


def load(native: str, key: str, context: int) -> tuple[int, Any]:
    status, payload, _ = call(
        native, "POST", "/models/load", {"model": key, "context_length": context}, LOAD_TIMEOUT
    )
    return status, payload


def unload(native: str, instance: str) -> None:
    call(native, "POST", "/models/unload", {"instance_id": instance})


def reasoning_of(payload: Any) -> tuple[int | None, int, str, str | None]:
    """(reasoning tokens from usage, reasoning characters, title, finish reason)."""
    if not isinstance(payload, dict):
        return None, 0, "", None
    choice = (payload.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    text = message.get("reasoning_content") or message.get("reasoning") or ""
    details = (payload.get("usage") or {}).get("completion_tokens_details") or {}
    tokens = details.get("reasoning_tokens")
    content = message.get("content") or ""
    return (
        tokens if isinstance(tokens, int) else None,
        len(text) if isinstance(text, str) else 0,
        content.strip().replace("\n", " ")[:60],
        choice.get("finish_reason"),
    )


def run_model(openai: str, key: str) -> dict[str, Any]:
    results: dict[str, Any] = {}
    for name, extra in VARIANTS.items():
        body = {
            "model": key,
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": USER}],
            "max_tokens": MAX_TOKENS,
            "stream": False,
            **extra,
        }
        status, payload, seconds = call(openai, "POST", "/chat/completions", body, REQUEST_TIMEOUT)
        tokens, chars, title, finish = reasoning_of(payload)
        error = None
        if status != 200:
            error = payload.get("error") if isinstance(payload, dict) else payload
            error = json.dumps(error)[:300] if not isinstance(error, str) else error[:300]
        results[name] = {
            "status": status,
            "seconds": round(seconds, 2),
            "reasoning_tokens": tokens,
            "reasoning_chars": chars,
            "finish_reason": finish,
            "title": title,
            "error": error,
        }
        print(
            f"  {name:<6} status={status} {seconds:6.1f}s reasoning_tokens={tokens} "
            f"reasoning_chars={chars} finish={finish} title={title!r}"
            + (f" error={error}" if error else "")
        )
    return results


def verdict(r: dict[str, Any]) -> str:
    none = r["none"]
    if none["status"] != 200:
        return "refuses none"

    def thought(v: dict[str, Any]) -> bool:
        return bool(v["reasoning_chars"]) or bool(v["reasoning_tokens"])

    if not thought(r["absent"]) and not thought(r["low"]) and not thought(none):
        return "does not think"
    return "ignores none" if thought(none) else "honours none"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base", default="http://127.0.0.1:1234")
    parser.add_argument("--models", nargs="*", help="model keys (default: every LLM)")
    parser.add_argument("--label", default="mac")
    args = parser.parse_args()
    openai, native = args.base + "/v1", args.base + "/api/v1"

    entries = native_models(native)
    info = {e["key"]: {k: v for k, v in e.items() if k != "loaded_instances"} for e in entries}
    targets = args.models or [e["key"] for e in entries if is_llm(e)]
    before = loaded_map(native)
    print(f"Loaded before: {sorted(before) or 'none'}")
    print(f"Testing: {targets}\n")

    report: dict[str, Any] = {"before": before, "models": {}, "native_info": info}
    loaded_by_spike: list[str] = []
    for key in targets:
        print(f"{key}")
        if key not in loaded_map(native):
            status, payload = load(native, key, SPIKE_CONTEXT)
            if status != 200:
                for insts in loaded_map(native).values():
                    for inst, _ in insts:
                        unload(native, inst)
                status, payload = load(native, key, SPIKE_CONTEXT)
            if status != 200:
                print(f"  could not load: {status} {str(payload)[:200]}\n")
                report["models"][key] = {"load_error": str(payload)[:300]}
                continue
            loaded_by_spike.append(key)
        results = run_model(openai, key)
        results["verdict"] = verdict(results)
        report["models"][key] = results
        print(f"  -> {results['verdict']}\n")
        if key in loaded_by_spike:
            for inst, _ in loaded_map(native).get(key, []):
                unload(native, inst)

    now = loaded_map(native)
    for key, insts in before.items():
        if key not in now:
            ctx = next((c for _, c in insts if c), SPIKE_CONTEXT)
            status, _ = load(native, key, ctx)
            print(f"Loaded back {key} at {ctx}: {'ok' if status == 200 else status}")

    words = ("reason", "think", "capab", "train")
    hints = {
        key: {k: v for k, v in meta.items() if any(w in k.lower() for w in words)}
        for key, meta in info.items()
    }
    report["native_hints"] = hints
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / f"reasoning-{args.label}.json"
    out.write_text(json.dumps(report, indent=2))

    print("\nSummary (paste this):")
    print(f"{'model':<45} {'absent':>14} {'low':>14} {'none':>14}  verdict")
    for key, r in report["models"].items():
        if "load_error" in r:
            print(f"{key:<45} load failed: {r['load_error'][:60]}")
            continue
        cells = []
        for v in VARIANTS:
            x = r[v]
            mark = "err" if x["status"] != 200 else f"{x['seconds']:.0f}s/{x['reasoning_chars']}c"
            cells.append(f"{mark:>14}")
        print(f"{key:<45} {' '.join(cells)}  {r['verdict']}")
    print("\nWhat LM Studio says about thinking (field names with reason/think/capab/train):")
    for key, h in hints.items():
        print(f"  {key}: {json.dumps(h) if h else '(nothing)'}")
    print(f"\nFull results: {out}")


if __name__ == "__main__":
    main()
