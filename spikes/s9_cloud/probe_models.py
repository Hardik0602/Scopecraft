#!/usr/bin/env python3
"""S9 probe: which cloud models answer, with what HTTP status, and can they call a tool? (A10, A12)

Throwaway M0 script. Run it in YOUR terminal with the key exported, never inside Claude Code:

  export NVIDIA_API_KEY="$(security find-generic-password -s nvidia-nim -w)"
  python3 spikes/s9_cloud/probe_models.py --provider nvidia

  export OPENROUTER_API_KEY="$(security find-generic-password -s openrouter -w)"
  python3 spikes/s9_cloud/probe_models.py --provider openrouter

  export GROQ_API_KEY="$(security find-generic-password -s groq -w)"
  python3 spikes/s9_cloud/probe_models.py --provider groq

One request per model: a short synthetic question that should make the model call the
`search_vault` tool. Records HTTP status (403 = model not enabled for the key, 404 = wrong or
removed ID, 429 = rate limited), latency, whether a tool call came back, and a short error text
(key scrubbed). OpenRouter requests carry provider.data_collection="deny" unless
--data-collection allow is given. Output: spikes/output/s9/probe-<provider>.jsonl
"""

from __future__ import annotations

import argparse
import copy
import sys

import cloudlib

PROBE = [
    {
        "role": "system",
        "content": "You are a ServiceNow developer assistant. Use the tools when they help.",
    },
    {
        "role": "user",
        "content": "Look up in the ServiceNow documentation how GlideAjax getXMLAnswer works. Use the search tool.",
    },
]
TOOLS = [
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
    }
]


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--provider",
        required=True,
        choices=sorted(k for k in cloudlib.load_providers() if not k.startswith("_")),
    )
    ap.add_argument("--models", nargs="*", help="override the probe list in providers.json")
    ap.add_argument(
        "--base-url", help="override (used only for the dry run against the local stub)"
    )
    ap.add_argument(
        "--data-collection", choices=["deny", "allow"], default="deny", help="OpenRouter only"
    )
    ap.add_argument("--timeout", type=float, default=120)
    args = ap.parse_args()

    cfg = cloudlib.load_providers()[args.provider]
    key = cloudlib.get_key(args.provider, cfg)
    scrub = cloudlib.Scrubber(key)
    base = args.base_url or cfg["baseUrl"]
    extra = copy.deepcopy(cfg.get("extraBody") or {})
    if args.provider == "openrouter":
        extra.setdefault("provider", {})["data_collection"] = args.data_collection
    pacer = cloudlib.Pacer(cfg.get("rpm", 20))
    budget = cloudlib.DailyBudget(args.provider, cfg.get("dailyFreeLimit"))
    sys.stdout.reconfigure(line_buffering=True)

    rows = []
    print(
        f"probing {args.provider} at {base}"
        + (f" (data_collection={args.data_collection})" if args.provider == "openrouter" else "")
    )
    for model in args.models or cfg["probeModels"]:
        if not budget.take():
            print(f"stopping: daily free budget nearly used ({budget.used()} requests today)")
            break
        pacer.wait()
        r = cloudlib.call(
            base,
            key,
            model,
            PROBE,
            tools=TOOLS,
            max_tokens=300,
            timeout=args.timeout,
            extra=extra,
            scrub=scrub,
            retries=0,
        )
        tool = (r.get("tool_calls") or [{}])[0].get("name") if r.get("tool_calls") else None
        row = {
            "provider": args.provider,
            "model": model,
            "status": r["status"],
            "latency_s": r["latency_s"],
            "tool_call": tool,
            "finish_reason": r.get("finish_reason"),
            "reasoning_chars": r.get("reasoning_chars"),
            "error": r.get("error", ""),
            "retry_after": r.get("retry_after"),
        }
        rows.append(row)
        verdict = (
            "OK + tool call"
            if r["status"] == 200 and tool == "search_vault"
            else ("OK, no tool call" if r["status"] == 200 else "FAIL")
        )
        print(
            f"  {model:<46} HTTP {str(r['status']):<5} {r['latency_s']:>6}s  {verdict:<16} {row['error'][:110]}"
        )
    path = cloudlib.OUT_DIR / f"probe-{args.provider}.jsonl"
    cloudlib.write_jsonl(path, rows)
    print(f"wrote {path}  (requests today for {args.provider}: {budget.used()})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
