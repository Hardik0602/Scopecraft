#!/usr/bin/env python3
"""M6 spike (Q8): how Groq's free-plan token limits treat large requests.

Throwaway script. Run it in YOUR terminal with the key exported, never inside Claude Code:

  export GROQ_API_KEY="$(security find-generic-password -s groq -w)"
  python3 spikes/m6_groq_limits.py

  python3 spikes/m6_groq_limits.py --dry-run      # prints the plan, sends nothing

Questions it answers (decisions.md Q8, [VALIDATE]):
  1. Is a request larger than the per-minute token limit (8,000) rejected outright,
     and with which HTTP status and error code?
  2. Does `max_tokens` count toward the per-minute limit before the answer is written?
     (Same ~3K-token prompt sent with max_tokens 64 and 6000: compare the status and
     the x-ratelimit-remaining-tokens header.)
  3. What do the x-ratelimit-* headers say (limits, remaining, reset times)?
  4. How does the chars/4 estimate compare with Groq's own prompt_tokens count?

Five requests, all synthetic text (invented Acme/Globex names), each answer at most a
few tokens, with a pause between groups so the one-minute window resets (--gap, default
65 s). Total use: about 12K to 20K of the 200K tokens a day. Takes about 4 minutes.

Output: spikes/output/m6/limits-<label>.json (key scrubbed) and a summary on screen.
Paste the summary back. The key is never printed or written.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

BASE_URL = "https://api.groq.com/openai/v1"
MODEL = "openai/gpt-oss-120b"
USER_AGENT = "scopecraft-spike/m6"  # Cloudflare blocks Python's default agent (S9)
OUT_DIR = Path(__file__).resolve().parent / "output" / "m6"

#: (name, estimated prompt tokens, max_tokens, pause before it in multiples of --gap)
CASES = [
    ("small", 500, 64, 0),
    ("fits_5k", 5000, 64, 0),
    ("max_tokens_small_3k", 3000, 64, 1),
    ("max_tokens_large_3k", 3000, 6000, 1),
    ("over_minute_10k", 10000, 64, 1),
]


def padding(tokens: int) -> str:
    """About `tokens` tokens (chars/4) of synthetic ServiceNow-like notes."""
    lines = []
    n = 0
    while sum(len(line) + 1 for line in lines) < tokens * 4:
        n += 1
        lines.append(
            f"Note {n}: the x_acme_widget_order record WO-{n:05d} for Globex Corp has "
            f"u_acme_priority {n % 5} and was escalated by the AcmeWidgetUtils script include."
        )
    return "\n".join(lines)


def request_body(tokens: int, max_tokens: int) -> dict:
    return {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": "You are a terse assistant."},
            {"role": "user", "content": padding(tokens) + "\n\nReply with the single word OK."},
        ],
        "max_tokens": max_tokens,
        "temperature": 0,
    }


def send(base: str, key: str, body: dict, timeout: float) -> dict:
    data = json.dumps(body).encode()
    req = urllib.request.Request(
        f"{base}/chat/completions",
        data=data,
        method="POST",
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    start = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status, headers, text = resp.status, dict(resp.headers), resp.read().decode()
    except urllib.error.HTTPError as err:
        status, headers, text = err.code, dict(err.headers), err.read().decode(errors="replace")
    except (urllib.error.URLError, TimeoutError) as err:
        return {
            "status": None,
            "error": err.__class__.__name__,
            "seconds": time.monotonic() - start,
        }
    out: dict = {
        "status": status,
        "seconds": round(time.monotonic() - start, 2),
        "ratelimit": {
            k.lower(): v for k, v in headers.items() if k.lower().startswith("x-ratelimit")
        },
        "retry_after": headers.get("retry-after") or headers.get("Retry-After"),
    }
    try:
        payload = json.loads(text)
    except ValueError:
        out["body_excerpt"] = text[:300]
        return out
    if status == 200:
        out["usage"] = payload.get("usage")
        choice = (payload.get("choices") or [{}])[0]
        out["finish_reason"] = choice.get("finish_reason")
    else:
        error = payload.get("error") if isinstance(payload, dict) else None
        out["error"] = error if isinstance(error, dict) else {"raw": str(payload)[:300]}
    return out


def scrub(value: object, key: str) -> object:
    return json.loads(json.dumps(value).replace(key, "<KEY>")) if key else value


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--key-env", default="GROQ_API_KEY")
    ap.add_argument("--base-url", default=BASE_URL)
    ap.add_argument("--gap", type=float, default=65.0, help="seconds between groups")
    ap.add_argument("--timeout", type=float, default=120.0)
    ap.add_argument("--label", default=datetime.now(UTC).strftime("%Y%m%d-%H%M%S"))
    ap.add_argument("--dry-run", action="store_true", help="print the plan; send nothing")
    args = ap.parse_args()

    plan = []
    for name, tokens, max_tokens, pauses in CASES:
        body = request_body(tokens, max_tokens)
        chars = len(json.dumps(body["messages"]))
        plan.append((name, body, chars // 4, max_tokens, pauses))

    if args.dry_run:
        for name, _body, est, max_tokens, pauses in plan:
            wait = f"wait {args.gap * pauses:.0f} s, then " if pauses else ""
            print(f"{wait}{name}: ~{est} prompt tokens (chars/4), max_tokens {max_tokens}")
        return 0

    key = os.environ.get(args.key_env, "").strip()
    if not key:
        sys.exit(
            f"{args.key_env} is not set in this terminal. Export it here (from the Keychain) "
            "and rerun; never run this with the real key inside Claude Code."
        )

    results = []
    for name, body, est, max_tokens, pauses in plan:
        if pauses:
            print(f"waiting {args.gap * pauses:.0f} s for the one-minute window ...", flush=True)
            time.sleep(args.gap * pauses)
        print(f"sending {name} (~{est} tokens, max_tokens {max_tokens}) ...", flush=True)
        result = send(args.base_url, key, body, args.timeout)
        results.append({"case": name, "est_prompt_tokens": est, "max_tokens": max_tokens, **result})

    results = scrub(results, key)  # type: ignore[assignment]
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = OUT_DIR / f"limits-{args.label}.json"
    out_path.write_text(
        json.dumps({"model": MODEL, "label": args.label, "results": results}, indent=2)
    )

    print("\nSUMMARY (paste this back)")
    for r in results:
        usage = r.get("usage") or {}
        rl = r.get("ratelimit") or {}
        err = r.get("error") or {}
        print(
            f"- {r['case']}: status {r['status']} in {r.get('seconds')} s; est {r['est_prompt_tokens']} "
            f"/ groq prompt_tokens {usage.get('prompt_tokens', '-')}; max_tokens {r['max_tokens']}; "
            f"remaining-tokens {rl.get('x-ratelimit-remaining-tokens', '-')} of "
            f"{rl.get('x-ratelimit-limit-tokens', '-')}; remaining-requests "
            f"{rl.get('x-ratelimit-remaining-requests', '-')} of {rl.get('x-ratelimit-limit-requests', '-')}; "
            f"reset-tokens {rl.get('x-ratelimit-reset-tokens', '-')}; reset-requests "
            f"{rl.get('x-ratelimit-reset-requests', '-')}; retry-after {r.get('retry_after') or '-'}"
            + (
                f"; error {err.get('code') or err.get('type')}: {str(err.get('message', ''))[:160]}"
                if err
                else ""
            )
        )
    print(f"\nfull results: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
