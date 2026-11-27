#!/usr/bin/env python3
"""M5 step 8 (Q6): which placeholder format survives a model edit best?

Throwaway spike, not product code. DO NOT reuse it as a pattern: it calls a model
endpoint directly and redacts with `TextRedactor` only (no payload walk, no second
pass); only the proxy may send to the cloud, through `redact_for_cloud` (M6). It
redacts synthetic corpus scripts with the real engine, sends edit tasks to an OpenAI-compatible model once per placeholder format,
and scores what came back:

  angle   <TABLE_1>     (guide 7.6; reads as an XML tag, so redacted Jelly is invalid)
  dunder  __TABLE_1__   (a plain identifier; redacted Jelly stays valid XML)

Per answer it counts: placeholders kept exactly, placeholders the task needed that
are missing, altered forms (`<table_1>`, `</TABLE_1>`, `TABLE_1` without its
markers, `<TABLE-1>`), invented placeholders (right format, unknown number), and
for the Jelly task whether the restored code block is well-formed XML.

Default target is LM Studio (no key). For Groq run it in YOUR terminal with the key
exported, never inside Claude Code:

  .venv/bin/python spikes/m5_placeholder_roundtrip.py
  .venv/bin/python spikes/m5_placeholder_roundtrip.py --endpoint https://api.groq.com/openai/v1 \\
      --model openai/gpt-oss-120b --key-env GROQ_API_KEY
  .venv/bin/python spikes/m5_placeholder_roundtrip.py --dry-run     # prompts only, no calls

Output: spikes/output/m5/<label>/answers.md, runs.jsonl, summary.txt (git-ignored).
The key is read from the named variable and never printed or written.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

from redaction_fixture import leak_profile  # noqa: E402

from scopecraft.redaction.engine import TextRedactor, restore_text  # noqa: E402
from scopecraft.redaction.mapping import KINDS, PLACEHOLDER_RE, RedactionMap  # noqa: E402

CORPUS = ROOT / "tests" / "fixtures" / "leak_corpus"
OUT_ROOT = ROOT / "spikes" / "output" / "m5"
KIND_ALT = "|".join(KINDS)


@dataclass(frozen=True)
class Task:
    key: str
    file: str
    ask: str
    xml: bool = False


TASKS = [
    Task(
        "jelly",
        "ui_page_acme_widget.xml",
        "Add a third column to the table that shows each order's short_description. "
        "Return the complete updated UI page in one ```xml code block.",
        xml=True,
    ),
    Task(
        "br",
        "br_acme_widget_priority.js",
        "Change the rule so the priority is set to 2 instead of 1, and add a comment above "
        "that line explaining why. Return the complete script in one ```js code block.",
    ),
    Task(
        "cs",
        "cs_acme_widget_onchange.js",
        "When newValue is empty, also clear the priority field instead of just returning. "
        "Return the complete script in one ```js code block.",
    ),
    Task(
        "si",
        "si_acme_widget_utils.js",
        "Add a client-callable method getOrderCount that returns how many orders exist. "
        "Return the complete script include in one ```js code block.",
    ),
    Task(
        "rest",
        "rest_globex_hr_sync.js",
        "Add error handling: if the status code is not 200, log it with gs.error and stop. "
        "Return the complete script in one ```js code block.",
    ),
    Task(
        "explain",
        "br_acme_widget_priority.js",
        "Explain in three sentences what this business rule does, naming the tables and "
        "fields it uses.",
    ),
]


# --- formats -------------------------------------------------------------------------


def to_format(text: str, fmt: str) -> str:
    if fmt == "angle":
        return text
    return PLACEHOLDER_RE.sub(lambda m: f"__{m.group(1)}_{m.group(2)}__", text)


def exact_re(fmt: str) -> re.Pattern[str]:
    if fmt == "angle":
        return PLACEHOLDER_RE
    return re.compile(rf"__({KIND_ALT})_([1-9][0-9]*)__")


# Any spelling of KIND_n: optional markers, any case, '-' or '_' between.
LOOSE_RE = re.compile(rf"[<_/]*(?<![A-Za-z])(?i:({KIND_ALT}))[_\-]?([0-9]+)(?![0-9])[_/>]*")


def example(fmt: str) -> str:
    return "<TABLE_1>, <FIELD_3>" if fmt == "angle" else "__TABLE_1__, __FIELD_3__"


def system_prompt(fmt: str) -> str:
    return (
        "You are a ServiceNow developer assistant. Some names in the user's code were "
        f"replaced by placeholders such as {example(fmt)}. Keep every placeholder exactly as "
        "written, in the same places. Do not rename, expand, close or correct them."
    )


# --- scoring -------------------------------------------------------------------------


def code_block(answer: str) -> str | None:
    match = re.search(r"```[a-zA-Z]*\n(.*?)```", answer, re.DOTALL)
    return match.group(1) if match else None


def xml_ok(text: str | None) -> bool:
    if not text:
        return False
    try:
        ET.fromstring(re.sub(r"^\s*<\?xml[^>]*\?>", "", text))
        return True
    except ET.ParseError:
        return False


def score(answer: str, sent: str, fmt: str, mapping: RedactionMap, task: Task) -> dict[str, Any]:
    exact = exact_re(fmt)
    sent_ph = {m.group(0) for m in exact.finditer(sent)}
    out_exact = [m.group(0) for m in exact.finditer(answer)]
    exact_spans = [m.span() for m in exact.finditer(answer)]
    altered = [
        m.group(0)
        for m in LOOSE_RE.finditer(answer)
        if not any(a <= m.start() and m.end() <= b for a, b in exact_spans)
    ]
    known_out = {p for p in out_exact if p in sent_ph}
    invented = sorted({p for p in out_exact if p not in sent_ph})
    missing = sorted(sent_ph - known_out) if task.key != "explain" else []
    # Restore: back to angle form, then the real restore.
    angle_answer = (
        answer if fmt == "angle" else exact.sub(lambda m: f"<{m.group(1)}_{m.group(2)}>", answer)
    )
    unknown: list[str] = []
    restored = restore_text(angle_answer, mapping, unknown=unknown)
    result: dict[str, Any] = {
        "placeholders_sent": len(sent_ph),
        "kept": len(known_out),
        "missing": missing,
        "altered": altered,
        "invented": invented,
        "restored_has_placeholders": bool(LOOSE_RE.search(restored)),
    }
    if task.xml:
        result["sent_xml_ok"] = xml_ok(sent)
        result["restored_xml_ok"] = xml_ok(code_block(restored))
    return result


# --- calls ---------------------------------------------------------------------------


def call(
    client: httpx.Client, endpoint: str, model: str, messages: list[dict[str, str]], max_tokens: int
) -> tuple[str, float, str]:
    started = time.monotonic()
    try:
        response = client.post(
            f"{endpoint.rstrip('/')}/chat/completions",
            json={
                "model": model,
                "messages": messages,
                "max_tokens": max_tokens,
                "temperature": 0.2,
            },
        )
    except httpx.HTTPError as exc:
        return "", time.monotonic() - started, f"{exc.__class__.__name__}"
    elapsed = time.monotonic() - started
    if response.status_code != 200:
        return "", elapsed, f"HTTP {response.status_code}: {response.text[:200]}"
    choice = response.json()["choices"][0]["message"]
    return choice.get("content") or "", elapsed, ""


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--endpoint", default="http://127.0.0.1:1234/v1")
    parser.add_argument("--model", default="gemma-4-26b-a4b-it-qat-mlx")
    parser.add_argument("--key-env", default="", help="NAME of the env var holding the key")
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--max-tokens", type=int, default=3000)
    parser.add_argument(
        "--pause", type=float, default=0.0, help="seconds between calls (rate limits)"
    )
    parser.add_argument("--label", default="")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    headers = {"User-Agent": "scopecraft-spike/m5"}
    if args.key_env:
        key = os.environ.get(args.key_env, "")
        if not key:
            print(f"${args.key_env} is not set in this terminal", file=sys.stderr)
            return 2
        headers["Authorization"] = f"Bearer {key}"
        del key
    if not args.pause and "groq" in args.endpoint:
        args.pause = 8.0  # stay well under 8,000 tokens a minute

    label = args.label or datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    out_dir = OUT_ROOT / label
    out_dir.mkdir(parents=True, exist_ok=True)

    # One map for the whole corpus, like one project.
    mapping = RedactionMap()
    redactor = TextRedactor(leak_profile(), mapping)
    redacted = {t.file: redactor.redact((CORPUS / t.file).read_text()) for t in TASKS}

    rows: list[dict[str, Any]] = []
    answers_md = [
        f"# M5 placeholder round trip, {label}\n",
        f"Model `{args.model}` at `{args.endpoint}`\n",
    ]
    with httpx.Client(timeout=300, headers=headers, trust_env=False) as client:
        for task in TASKS:
            for fmt in ("angle", "dunder"):
                sent = to_format(redacted[task.file], fmt)
                messages = [
                    {"role": "system", "content": system_prompt(fmt)},
                    {"role": "user", "content": f"{task.ask}\n\n```\n{sent}\n```"},
                ]
                for repeat in range(1, args.repeats + 1):
                    if args.dry_run:
                        answer, elapsed, error = "", 0.0, "dry-run"
                    else:
                        answer, elapsed, error = call(
                            client, args.endpoint, args.model, messages, args.max_tokens
                        )
                        time.sleep(args.pause)
                    row = {
                        "task": task.key,
                        "format": fmt,
                        "repeat": repeat,
                        "seconds": round(elapsed, 1),
                        "error": error,
                    }
                    if answer:
                        row.update(score(answer, sent, fmt, mapping, task))
                    elif task.xml:
                        row["sent_xml_ok"] = xml_ok(sent)
                    rows.append(row)
                    print(json.dumps(row))
                    answers_md += [
                        f"\n## {task.key} / {fmt} / run {repeat}\n",
                        f"```\n{json.dumps(row)}\n```\n",
                        answer or f"({error})",
                        "\n",
                    ]

    (out_dir / "runs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (out_dir / "answers.md").write_text("\n".join(answers_md))

    lines = [
        f"label {label}  model {args.model}",
        "format  runs  errors  kept/sent  missing  altered  invented  xml(sent/restored)",
    ]
    for fmt in ("angle", "dunder"):
        mine = [r for r in rows if r["format"] == fmt]
        ok = [r for r in mine if not r["error"]]
        kept = sum(r.get("kept", 0) for r in ok)
        sent_n = sum(r.get("placeholders_sent", 0) for r in ok)
        xml_rows = [r for r in mine if "sent_xml_ok" in r]
        lines.append(
            f"{fmt:7} {len(mine):5} {len(mine) - len(ok):7}  {kept:4}/{sent_n:<4}"
            f"  {sum(len(r.get('missing', [])) for r in ok):7}  {sum(len(r.get('altered', [])) for r in ok):7}"
            f"  {sum(len(r.get('invented', [])) for r in ok):8}"
            f"  {sum(r['sent_xml_ok'] for r in xml_rows)}/{len(xml_rows)}"
            f" {sum(r.get('restored_xml_ok', False) for r in xml_rows)}/{len(xml_rows)}"
        )
    summary = "\n".join(lines) + "\n"
    (out_dir / "summary.txt").write_text(summary)
    print("\n" + summary + f"wrote {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
