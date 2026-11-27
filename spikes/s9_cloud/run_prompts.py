#!/usr/bin/env python3
"""S9 run: 20 synthetic ServiceNow prompts against one cloud model (A10). Optional rate-limit burst.

Throwaway M0 script. Run it in YOUR terminal with the key exported, never inside Claude Code:

  python3 spikes/s9_cloud/run_prompts.py --provider nvidia --model <id from the probe>
  python3 spikes/s9_cloud/run_prompts.py --provider openrouter --model <id>:free

14 code/design prompts are sent plain; 6 tool prompts are sent with read/edit/search_vault/shell tools
and checked for the expected tool call (or none). Requests are paced under the provider's rpm, retried
once on 429/5xx/timeout. OpenRouter requests use provider.data_collection="deny" and stop before the
free daily cap. Output: spikes/output/s9/run-<provider>-<model>.jsonl and answers-<provider>-<model>.md

--burst N (NVIDIA only unless --force) sends N tiny requests back to back to see where 429 starts.
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
import time

import cloudlib


def tool_ok(expect: str | None, calls: list[dict]) -> bool:
    if expect is None:
        return not calls
    if not calls or calls[0].get("name") != expect:
        return False
    try:
        json.loads(calls[0].get("arguments") or "{}")
        return True
    except json.JSONDecodeError:
        return False


def burst(args, cfg, base, key, scrub, extra) -> int:
    if args.provider == "openrouter" and not args.force:
        sys.exit(
            "burst on OpenRouter spends the free daily quota; add --force if you really want it"
        )
    rows, first_429 = [], None
    msgs = [{"role": "user", "content": "Reply with the single word: ok"}]
    t0 = time.monotonic()
    for i in range(args.burst):
        r = cloudlib.call(
            base,
            key,
            args.model,
            msgs,
            max_tokens=5,
            timeout=60,
            extra=extra,
            scrub=scrub,
            retries=0,
        )
        rows.append(
            {
                "i": i,
                "t_s": round(time.monotonic() - t0, 1),
                "status": r["status"],
                "latency_s": r["latency_s"],
                "retry_after": r.get("retry_after"),
                "error": r.get("error", "")[:200],
            }
        )
        if r["status"] == 429 and first_429 is None:
            first_429 = i
        print(f"  burst #{i:<3} t={rows[-1]['t_s']:>6}s HTTP {r['status']} {r['latency_s']}s")
    path = cloudlib.OUT_DIR / f"burst-{args.provider}-{cloudlib.slug(args.model)}.jsonl"
    cloudlib.write_jsonl(path, rows)
    print(
        f"first 429 at request #{first_429} of {args.burst} in {rows[-1]['t_s']} s"
        if first_429 is not None
        else f"no 429 in {args.burst} requests over {rows[-1]['t_s']} s"
    )
    print(f"wrote {path}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--provider",
        required=True,
        choices=sorted(k for k in cloudlib.load_providers() if not k.startswith("_")),
    )
    ap.add_argument("--model", required=True)
    ap.add_argument(
        "--base-url", help="override (used only for the dry run against the local stub)"
    )
    ap.add_argument("--only", help="comma-separated prompt ids")
    ap.add_argument("--max-tokens", type=int, default=1500)
    ap.add_argument("--timeout", type=float, default=240)
    ap.add_argument("--burst", type=int, default=0)
    ap.add_argument("--force", action="store_true")
    ap.add_argument(
        "--label",
        help="suffix for the output files, so a rerun (e.g. with --max-tokens) keeps the first run",
    )
    args = ap.parse_args()

    cfg = cloudlib.load_providers()[args.provider]
    key = cloudlib.get_key(args.provider, cfg)
    scrub = cloudlib.Scrubber(key)
    base = args.base_url or cfg["baseUrl"]
    extra = copy.deepcopy(cfg.get("extraBody") or {})
    sys.stdout.reconfigure(line_buffering=True)
    if args.burst:
        return burst(args, cfg, base, key, scrub, extra)

    spec = json.loads((cloudlib.HERE / "prompts.json").read_text())
    prompts = spec["prompts"]
    if args.only:
        wanted = set(args.only.split(","))
        prompts = [p for p in prompts if p["id"] in wanted]
    pacer = cloudlib.Pacer(cfg.get("rpm", 20))
    budget = cloudlib.DailyBudget(args.provider, cfg.get("dailyFreeLimit"))

    rows, md = [], [f"# S9 answers: {args.provider} / {args.model}\n"]
    s = cloudlib.slug(args.model) + (f"-{cloudlib.slug(args.label)}" if args.label else "")

    def save() -> None:
        # Written after every prompt, so an interrupted run (Ctrl+C) keeps what it already has.
        cloudlib.write_jsonl(cloudlib.OUT_DIR / f"run-{args.provider}-{s}.jsonl", rows)
        (cloudlib.OUT_DIR / f"answers-{args.provider}-{s}.md").write_text("\n".join(md))

    print(f"{args.provider} / {args.model}: {len(prompts)} prompts")
    for p in prompts:
        if not budget.take():
            print(f"stopping: daily free budget nearly used ({budget.used()} requests today)")
            break
        pacer.wait()
        msgs = [
            {
                "role": "system",
                "content": spec["system"]
                + (" Use the tools when they help." if p["kind"] == "tool" else ""),
            },
            {"role": "user", "content": p["text"]},
        ]
        r = cloudlib.call(
            base,
            key,
            args.model,
            msgs,
            tools=spec["tools"] if p["kind"] == "tool" else None,
            max_tokens=args.max_tokens,
            timeout=args.timeout,
            extra=extra,
            scrub=scrub,
        )
        row = {
            "id": p["id"],
            "kind": p["kind"],
            "status": r["status"],
            "first_status": r["first_status"],
            "attempts": r["attempts"],
            "latency_s": r["latency_s"],
            "max_tokens": args.max_tokens,
            "finish_reason": r.get("finish_reason"),
            "usage": r.get("usage"),
            "reasoning_chars": r.get("reasoning_chars"),
            "tool_calls": r.get("tool_calls"),
            "error": r.get("error", ""),
            "text": r.get("text", ""),
        }
        if p["kind"] == "tool":
            row["expect"] = p.get("expect")
            row["tool_ok"] = r["status"] == 200 and tool_ok(
                p.get("expect"), r.get("tool_calls") or []
            )
        rows.append(row)
        extra_info = (
            f" tool_ok={row['tool_ok']} called={[c['name'] for c in row['tool_calls'] or []]}"
            if p["kind"] == "tool"
            else ""
        )
        print(
            f"  {p['id']:<16} HTTP {str(r['status']):<5} tries={r['attempts']} {r['latency_s']:>6}s "
            f"out={(r.get('usage') or {}).get('completion_tokens', '?')}{extra_info} {row['error'][:90]}"
        )
        md.append(
            f"## {p['id']} ({p['kind']}, HTTP {r['status']}, {r['latency_s']} s)\n\n{p['text']}\n\n---\n\n"
            + (f"Tool calls: {json.dumps(row['tool_calls'])}\n\n" if row["tool_calls"] else "")
            + (row["text"] or f"(no text; error: {row['error']})")
            + "\n"
        )
        save()
    save()
    print(
        f"wrote spikes/output/s9/run-{args.provider}-{s}.jsonl and answers-{args.provider}-{s}.md "
        f"(requests today for {args.provider}: {budget.used()})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
