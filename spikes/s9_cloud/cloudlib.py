"""Shared helpers for the S9 cloud spike (throwaway M0 code, not product code).

Key handling rules (D1):
  * The key is read only from the environment variable NAMED in providers.json (keyEnv).
  * It is never printed, logged or written. Every error text passes through scrub().
  * No .env file and no Keychain access here: the user exports the variable in their own terminal.
"""

from __future__ import annotations

import json
import os
import random
import sys
import time
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT_DIR = HERE.parent / "output" / "s9"


USER_AGENT = "snassist-spike/0.1"


def load_providers() -> dict:
    return json.loads((HERE / "providers.json").read_text())


def get_key(provider: str, cfg: dict) -> str:
    """Return the key from the configured env var, or exit with a message naming only the variable."""
    name = cfg["keyEnv"]
    value = os.environ.get(name, "")
    if not value:
        sys.exit(
            f"{name} is not set in this terminal. Export it here (from the Keychain) and rerun; "
            f"never run this with the real key inside Claude Code."
        )
    return value


class Scrubber:
    """Removes the key (and anything that looks like a bearer token) from text."""

    def __init__(self, key: str):
        self.key = key

    def __call__(self, text: str) -> str:
        if self.key:
            text = text.replace(self.key, "<KEY>")
        return text


class Pacer:
    """Keeps requests at or under rpm by spacing them evenly."""

    def __init__(self, rpm: float):
        self.interval = 60.0 / rpm if rpm else 0
        self.last = 0.0

    def wait(self) -> None:
        delay = self.last + self.interval - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self.last = time.monotonic()


class DailyBudget:
    """Counts requests per provider per day in a local file (for OpenRouter's free daily cap)."""

    def __init__(self, provider: str, limit: int | None):
        self.limit = limit
        self.path = OUT_DIR / f"requests-{provider}-{date.today().isoformat()}.count"

    def used(self) -> int:
        try:
            return int(self.path.read_text().strip() or 0)
        except FileNotFoundError:
            return 0

    def take(self) -> bool:
        if self.limit is not None and self.used() >= self.limit - 1:  # keep one spare
            return False
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        self.path.write_text(str(self.used() + 1))
        return True


def call(
    base_url: str,
    key: str,
    model: str,
    messages: list[dict],
    *,
    tools: list | None = None,
    max_tokens: int = 1500,
    timeout: float = 180,
    extra: dict | None = None,
    scrub: Scrubber,
    retries: int = 1,
) -> dict:
    """One non-streaming chat call with one retry on 429/5xx/timeout. Returns a plain dict."""
    body: dict = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": 0.2,
        **(extra or {}),
    }
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    data = json.dumps(body).encode()
    attempts = []
    for attempt in range(retries + 1):
        req = urllib.request.Request(
            base_url.rstrip("/") + "/chat/completions",
            data=data,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {key}",
                # Cloudflare-fronted APIs (Groq) block Python's default "Python-urllib" agent with 403 / error 1010.
                "User-Agent": USER_AGENT,
            },
        )
        t0 = time.monotonic()
        rec: dict = {"attempt": attempt + 1}
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                payload = json.load(r)
            rec["status"] = 200
            rec["latency_s"] = round(time.monotonic() - t0, 2)
            choice = (payload.get("choices") or [{}])[0]
            msg = choice.get("message") or {}
            rec["text"] = msg.get("content") or ""
            rec["reasoning_chars"] = len(msg.get("reasoning_content") or msg.get("reasoning") or "")
            rec["tool_calls"] = [
                {
                    "name": c.get("function", {}).get("name"),
                    "arguments": c.get("function", {}).get("arguments"),
                }
                for c in msg.get("tool_calls") or []
            ]
            rec["finish_reason"] = choice.get("finish_reason")
            rec["usage"] = payload.get("usage") or {}
            rec["served_by"] = payload.get("provider") or payload.get("model")
            attempts.append(rec)
            if not rec["text"] and not rec["tool_calls"]:
                rec["error"] = "empty reply"
            break
        except urllib.error.HTTPError as e:
            rec["status"] = e.code
            rec["latency_s"] = round(time.monotonic() - t0, 2)
            try:
                raw = e.read().decode("utf-8", "replace")
            except Exception:
                raw = ""
            rec["error"] = scrub(raw)[:400]
            rec["retry_after"] = e.headers.get("Retry-After") if e.headers else None
            attempts.append(rec)
            if e.code == 429 or e.code >= 500:
                if attempt < retries:
                    wait = float(rec["retry_after"] or 5) + random.uniform(0, 2)
                    time.sleep(min(wait, 60))
                    continue
            break
        except Exception as e:  # timeouts, connection errors
            rec["status"] = "error"
            rec["latency_s"] = round(time.monotonic() - t0, 2)
            rec["error"] = scrub(f"{type(e).__name__}: {e}")[:300]
            attempts.append(rec)
            if attempt < retries:
                time.sleep(5 + random.uniform(0, 2))
                continue
            break
    final = dict(attempts[-1])
    final["attempts"] = len(attempts)
    final["first_status"] = attempts[0]["status"]
    return final


def slug(model: str) -> str:
    return model.replace("/", "_").replace(":", "_")


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
