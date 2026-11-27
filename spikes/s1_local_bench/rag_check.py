#!/usr/bin/env python3
"""S1b spike: do local docs excerpts improve a local model's ServiceNow answers?

Throwaway M0 script, not product code. Standard library only; talks only to a local
OpenAI-compatible server (LM Studio by default).

For each prompt in prompts.json it searches the throwaway S6 FTS5 index with a fixed,
hand-written query (the kind of query a good `search_vault` call would make), takes the top
--k distinct chunks (each capped at --chunk-chars), puts them in the prompt as documentation
excerpts, and asks the model. Fixed queries mean every model sees exactly the same excerpts,
so the comparison is about using the docs, not about writing search queries.

Writes spikes/output/s1/rag-<label>/answers.md (question, excerpt paths, answer, timings) and
results.csv.

Usage:
  python3 spikes/s1_local_bench/rag_check.py --show-retrieval            # check excerpts, no model
  python3 spikes/s1_local_bench/rag_check.py --model <id> --label <name> [--max-tokens 1024]
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bench  # noqa: E402
from bench import stream_chat  # noqa: E402  (same streaming client as the speed benchmark)

HERE = Path(__file__).resolve().parent
SPIKES = HERE.parent
DB_PATH = SPIKES / "output" / "s6" / "fts.sqlite"

# Fixed search query per prompt id (no synthetic table names: those are not in the docs).
QUERIES = {
    "br_priority": "business rule before insert update set field value current",
    "si_ajax": "GlideAjax getXMLAnswer client callable script include AbstractAjaxProcessor",
    "client_onchange": "client script onChange g_form setMandatory setDisplay",
    "scripted_rest": "scripted REST API resource request pathParams response setStatus",
    "acl_script": "ACL script answer variable access control rule",
    "aggregate": "GlideAggregate addAggregate COUNT groupBy getAggregate",
    "debug": "business rule current.update recursion",
    "flow_action": "custom action script step outputs variables Workflow Studio",
}


def retrieve(db: sqlite3.Connection, query: str, k: int, chunk_chars: int) -> list[dict]:
    """Top-k BM25 chunks, skipping duplicate headings (the docs repeat some pages)."""
    terms = re.findall(r"[A-Za-z0-9_]+", query)
    rows = db.execute(
        "SELECT path, heading, body FROM chunks WHERE chunks MATCH ? ORDER BY bm25(chunks, 0, 5.0, 1.0) LIMIT ?",
        (" OR ".join(f'"{t}"' for t in terms), k * 5),
    ).fetchall()
    seen, out = set(), []
    for path, heading, body in rows:
        key = (heading.strip().lower(), body.strip()[:200])
        if key in seen or not body.strip():
            continue
        seen.add(key)
        out.append({"path": path, "heading": heading, "text": " ".join(body.split())[:chunk_chars]})
        if len(out) == k:
            break
    return out


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--model", help="model id as the server lists it")
    ap.add_argument("--endpoint", default="http://127.0.0.1:1234/v1")
    ap.add_argument("--label", default="")
    ap.add_argument("--k", type=int, default=3)
    ap.add_argument("--chunk-chars", type=int, default=2500)
    ap.add_argument("--max-tokens", type=int, default=1024)
    ap.add_argument("--timeout", type=float, default=900)
    ap.add_argument(
        "--show-retrieval", action="store_true", help="print the excerpts per question and exit"
    )
    ap.add_argument(
        "--no-think",
        action="store_true",
        help="send reasoning_effort=none so hybrid models skip thinking",
    )
    ap.add_argument("--extra-body", help="JSON merged into every request body")
    args = ap.parse_args()
    bench.apply_thinking_options(args.no_think, args.extra_body)
    if not DB_PATH.exists():
        sys.exit(f"no index at {DB_PATH}; run spikes/s6_docs_repo.py first")
    if not args.show_retrieval and not args.model:
        ap.error("--model is required unless --show-retrieval")

    spec = json.loads((HERE / "prompts.json").read_text())
    db = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    hits = {
        p["id"]: retrieve(db, QUERIES[p["id"]], args.k, args.chunk_chars) for p in spec["prompts"]
    }
    db.close()

    if args.show_retrieval:
        for p in spec["prompts"]:
            print(f"== {p['id']}  query: {QUERIES[p['id']]}")
            for h in hits[p["id"]]:
                print(f"   {h['path']}  # {h['heading'][:70]}  ({len(h['text'])} chars)")
        return 0

    sys.stdout.reconfigure(line_buffering=True)
    out = (
        SPIKES
        / "output"
        / "s1"
        / ("rag-" + (args.label or datetime.now().strftime("%Y%m%d-%H%M%S")))
    )
    out.mkdir(parents=True, exist_ok=True)
    rows, md = [], []
    for p in spec["prompts"]:
        excerpts = "\n\n".join(
            f"[{i}] {h['path']} — {h['heading']}\n{h['text']}"
            for i, h in enumerate(hits[p["id"]], 1)
        )
        messages = [
            {
                "role": "system",
                "content": spec["system"]
                + " Base API details on the documentation excerpts when they apply; do not invent methods.",
            },
            {
                "role": "user",
                "content": f"Documentation excerpts (official ServiceNow docs, release brazil):\n\n{excerpts}\n\nTask:\n{p['text']}",
            },
        ]
        try:
            r, err = (
                stream_chat(args.endpoint, args.model, messages, args.max_tokens, args.timeout),
                "",
            )
        except Exception as e:  # spike: record and continue
            r, err = {}, f"{type(e).__name__}: {e}"[:200]
        row = {"prompt_id": p["id"], **{k: v for k, v in r.items() if k != "answer"}, "error": err}
        rows.append(row)
        print(
            f"{p['id']:<16} prompt={row.get('prompt_tokens', '?'):>6} out={row.get('completion_tokens', '?'):>5} "
            f"answer@{row.get('t_answer_s', '?')}s total={row.get('total_s', '?')}s answer_chars={len(r.get('answer', ''))} {err}"
        )
        paths = "\n".join(f"- {h['path']} — {h['heading']}" for h in hits[p["id"]])
        md.append(
            f"### {p['id']} ({row.get('total_s')} s, {row.get('completion_tokens')} tokens)\n\n{p['text']}\n\nExcerpts:\n{paths}\n\n"
            f"#### Answer\n\n{r.get('answer', '(error: ' + err + ')')}\n"
        )
    fields = [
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
    with (out / "results.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    (out / "answers.md").write_text(f"# RAG check: {args.model}\n\n" + "\n".join(md))
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
