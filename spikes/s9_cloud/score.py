#!/usr/bin/env python3
"""S9 score: summarize every run-<provider>-<model>.jsonl in spikes/output/s9/ (no network, no key).

Per run: HTTP status counts, retries, empty replies, median and max latency, tool-call score
(6 tool prompts), and automatic flags on code answers: hardcoded 32-hex sys_ids, hostnames or
URLs, and answers with no code block. Correctness of ServiceNow APIs is judged by reading the
answers-*.md files; this script only surfaces the mechanical signals.

Usage:
  python3 spikes/s9_cloud/score.py
"""

from __future__ import annotations

import json
import re
import statistics
import sys
from collections import Counter

import cloudlib

SYSID = re.compile(r"\b[0-9a-f]{32}\b")
HOST = re.compile(r"https?://[A-Za-z0-9.-]+|\b[a-z0-9-]+\.service-now\.com\b", re.I)


def main() -> int:
    runs = sorted(cloudlib.OUT_DIR.glob("run-*.jsonl"))
    if not runs:
        print("no run-*.jsonl files yet")
        return 0
    lines = []
    for path in runs:
        rows = [json.loads(l) for l in path.read_text().splitlines() if l.strip()]
        ok = [r for r in rows if r["status"] == 200 and not r.get("error")]
        lat = [r["latency_s"] for r in ok]
        tools = [r for r in rows if r["kind"] == "tool"]
        code = [r for r in ok if r["kind"] in ("code", "design")]
        flags = []
        for r in code:
            f = []
            if SYSID.search(r["text"]):
                f.append("hardcoded sys_id")
            if HOST.search(r["text"]):
                f.append("host/URL")
            if r["kind"] == "code" and "```" not in r["text"]:
                f.append("no code block")
            if r.get("finish_reason") == "length":
                f.append("cut off (max tokens)")
            if f:
                flags.append(f"{r['id']}: {', '.join(f)}")
        lines += [
            f"== {path.stem.removeprefix('run-')}",
            f"   requests={len(rows)} ok={len(ok)} statuses={dict(Counter(str(r['status']) for r in rows))} "
            f"first-try statuses={dict(Counter(str(r['first_status']) for r in rows))} retried={sum(r['attempts'] > 1 for r in rows)}",
            f"   latency s: median={round(statistics.median(lat), 1) if lat else '-'} max={max(lat) if lat else '-'} "
            f"reasoning_chars median={statistics.median([r.get('reasoning_chars') or 0 for r in ok]) if ok else '-'}",
            f"   tool calls: {sum(r.get('tool_ok', False) for r in tools)}/{len(tools)} ok "
            + " ".join(f"{r['id']}={'ok' if r.get('tool_ok') else 'FAIL'}" for r in tools),
            f"   flags: {'; '.join(flags) if flags else 'none'}",
            f"   errors: {'; '.join(sorted({r['error'][:80] for r in rows if r.get('error')})) or 'none'}",
        ]
    out = cloudlib.OUT_DIR / "summary.txt"
    out.write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
