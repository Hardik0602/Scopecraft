#!/usr/bin/env python3
"""S8 spike: does a simple redaction pass leak anything seeded? (assumption A9)

Throwaway M0 prototype, not product code (M5 builds the real engine). Standard library only.

Reads the synthetic corpus in tests/fixtures/leak_corpus/ and its seeds.yaml (JSON-formatted YAML).
For each file it:
  1. refuses (fail closed) if the original already contains placeholder-shaped text,
  2. redacts with typed, numbered placeholders shared across the corpus (one "project" map):
     secrets -> emails -> URL hosts and profile hosts -> IPs -> sys_ids -> company phrases ->
     scoped names (x_*) -> custom fields (u_*) -> any token containing a company term,
  3. runs a second-pass secret scan on the redacted text,
  4. checks every seed (case-insensitive) is absent, and also each bare company word,
  5. checks out-of-the-box names in `must_keep` survive with the same count,
  6. restores and checks the round trip is byte-exact.
Then it checks determinism (a second run with a fresh map gives identical output) and that a
fake model reply with placeholders inside a code fence and Jelly markup restores correctly,
with unknown placeholders reported.

The profile below is synthetic (names from the synthetic-test-data skill).

Writes spikes/output/s8/report.txt, report.json and redacted/<file>. Exits 1 on any leak,
round-trip failure, second-pass hit or determinism failure.

Usage:
  python3 spikes/s8_redact.py
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CORPUS = ROOT / "tests" / "fixtures" / "leak_corpus"
OUT_DIR = ROOT / "spikes" / "output" / "s8"

# Synthetic redaction profile.
PROFILE = {
    "phrases": ["Acme Widgets", "Globex Corp", "Project Bluebird"],
    "term_words": ["acme", "globex", "initech", "bluebird"],  # matched inside any token
    "host_suffixes": ["service-now.com", "service-now.example", "example.internal"],
    "allowlist": {
        "incident",
        "task",
        "sys_user",
        "sys_id",
        "GlideRecord",
        "GlideAjax",
        "gs",
        "current",
        "g_form",
        "AbstractAjaxProcessor",
        "RESTMessageV2",
    },
}

PLACEHOLDER_RE = re.compile(r"<(?:TABLE|FIELD|TERM|NAME|HOST|SECRET|EMAIL|IP|SYSID)_\d+>")
TOKEN_CHARS = r"A-Za-z0-9_$\-"

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "pem",
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    ),
    ("nvapi", re.compile(r"nvapi-[A-Za-z0-9_\-]{20,}")),
    ("bearer", re.compile(r"(?<=Bearer )[A-Za-z0-9._~+/=\-]{8,}")),
    ("basic", re.compile(r"(?<=Basic )[A-Za-z0-9+/=]{8,}")),
    (
        "basic_auth_call",
        re.compile(r"setBasicAuth\(\s*(['\"])(?P<user>.*?)\1\s*,\s*(['\"])(?P<val>.*?)\3"),
    ),
    (
        "assignment",
        re.compile(
            r"(?i)\b(?:password|passwd|pwd|secret|client_secret|token|api[_-]?key|apikey)\b\s*[:=]\s*(['\"])(?P<val>[^'\"]+)\1"
        ),
    ),
]
# Second pass: anything long and key-like that is not a placeholder.
GENERIC_SECRET_RE = re.compile(r"[A-Za-z0-9+/=_\-]{40,}")


@dataclass
class Mapping:
    """Reversible original <-> placeholder store for one project (in memory only)."""

    forward: dict[str, str] = field(default_factory=dict)
    counters: dict[str, int] = field(default_factory=dict)

    def placeholder(self, kind: str, original: str) -> str:
        if original not in self.forward:
            self.counters[kind] = self.counters.get(kind, 0) + 1
            self.forward[original] = f"<{kind}_{self.counters[kind]}>"
        return self.forward[original]

    def restore(self, text: str) -> tuple[str, list[str]]:
        back = {v: k for k, v in self.forward.items()}
        unknown: list[str] = []

        def sub(m: re.Match[str]) -> str:
            if m.group(0) in back:
                return back[m.group(0)]
            unknown.append(m.group(0))
            return m.group(0)

        return PLACEHOLDER_RE.sub(sub, text), unknown


class RedactionError(Exception):
    """Any failure here must block the cloud call."""


def replace_group(
    pattern: re.Pattern[str],
    text: str,
    kind: str,
    mp: Mapping,
    group: str | int = 0,
    skip: Callable[[str], bool] = lambda s: False,
) -> tuple[str, int]:
    """Replace one capture group of every match with a placeholder."""
    count = 0

    def sub(m: re.Match[str]) -> str:
        nonlocal count
        value = m.group(group)
        if not value or skip(value):
            return m.group(0)
        count += 1
        start, end = m.start(group) - m.start(0), m.end(group) - m.start(0)
        whole = m.group(0)
        return whole[:start] + mp.placeholder(kind, value) + whole[end:]

    return pattern.sub(sub, text), count


def redact(text: str, mp: Mapping) -> tuple[str, dict[str, int]]:
    if PLACEHOLDER_RE.search(text):
        raise RedactionError("input already contains placeholder-shaped text")
    counts: dict[str, int] = {}
    allow = PROFILE["allowlist"]

    def step(name: str, pattern: re.Pattern[str], kind: str, group: str | int = 0) -> None:
        nonlocal text
        text, n = replace_group(pattern, text, kind, mp, group, skip=lambda s: s in allow)
        counts[name] = counts.get(name, 0) + n

    # 1. Secrets first, so later rules never split them.
    for name, pat in SECRET_PATTERNS:
        if name == "basic_auth_call":
            step("basic_auth_user", pat, "NAME", "user")
            step(name, pat, "SECRET", "val")
        elif "val" in pat.groupindex:
            step(name, pat, "SECRET", "val")
        else:
            step(name, pat, "SECRET")
    # 2. Emails before hosts (an email contains a domain).
    step("email", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "EMAIL")
    # 3. Hosts: every URL host, then bare hosts with a profile suffix.
    step("url_host", re.compile(r"https?://(?P<h>[A-Za-z0-9.-]+)"), "HOST", "h")
    suffixes = "|".join(re.escape(s) for s in PROFILE["host_suffixes"])
    step("host", re.compile(rf"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:{suffixes})\b", re.I), "HOST")
    # 4. IPs and sys_ids.
    step("ip", re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "IP")
    step("sys_id", re.compile(r"\b[0-9a-f]{32}\b"), "SYSID")
    # 5. Company phrases (may contain spaces).
    for phrase in PROFILE["phrases"]:
        step("phrase", re.compile(r"\s+".join(map(re.escape, phrase.split())), re.I), "TERM")
    # 6. Scoped names and custom fields.
    step("scoped", re.compile(r"\bx_[a-z0-9]+(?:_[a-z0-9]+)+\b"), "TABLE")
    step("field", re.compile(r"\bu_[a-z0-9]+(?:_[a-z0-9]+)*\b"), "FIELD")
    # 7. Any remaining token containing a company word (catches AcmeWidgetUtils, svc_globex_sync).
    words = "|".join(PROFILE["term_words"])
    token_re = re.compile(
        rf"(?<![{TOKEN_CHARS}])[{TOKEN_CHARS}]*(?:{words})[{TOKEN_CHARS}]*(?![{TOKEN_CHARS}])", re.I
    )
    text, n = replace_group(token_re, text, "NAME", mp, skip=lambda s: s in allow)
    counts["term_token"] = n
    return text, counts


def second_pass(text: str) -> list[str]:
    """Return secret-like strings that survived redaction."""
    hits = [
        f"{name}: {m.group(0)[:20]}"
        for name, pat in SECRET_PATTERNS
        for m in pat.finditer(text)
        if not PLACEHOLDER_RE.fullmatch(
            m.group(m.re.groupindex and "val" or 0) if "val" in m.re.groupindex else m.group(0)
        )
        and not PLACEHOLDER_RE.search(m.group(0))
    ]
    hits += [f"generic: {m.group(0)[:20]}" for m in GENERIC_SECRET_RE.finditer(text)]
    return hits


def main() -> int:
    seeds = json.loads((CORPUS / "seeds.yaml").read_text())["files"]
    (OUT_DIR / "redacted").mkdir(parents=True, exist_ok=True)
    mp = Mapping()
    report: dict = {"files": {}}
    ok = True
    redacted_all: dict[str, str] = {}

    for name in sorted(seeds):
        original = (CORPUS / name).read_text()
        entry: dict = {}
        try:
            out, counts = redact(original, mp)
        except RedactionError as e:
            report["files"][name] = {"blocked": str(e)}
            ok = False
            continue
        redacted_all[name] = out
        (OUT_DIR / "redacted" / name).write_text(out)
        s = seeds[name]
        low = out.lower()
        entry["replacements"] = {k: v for k, v in counts.items() if v}
        entry["seed_leaks"] = [
            x for x in s["identifiers"] + s["terms"] + s["secrets"] if x.lower() in low
        ]
        entry["term_word_leaks"] = [w for w in PROFILE["term_words"] if w in low]
        entry["second_pass_hits"] = second_pass(out)
        entry["must_keep_lost"] = [k for k in s["must_keep"] if original.count(k) != out.count(k)]
        restored, unknown = mp.restore(out)
        entry["round_trip_exact"] = restored == original and not unknown
        report["files"][name] = entry
        if (
            entry["seed_leaks"]
            or entry["term_word_leaks"]
            or entry["second_pass_hits"]
            or not entry["round_trip_exact"]
        ):
            ok = False

    # Determinism: fresh map, same order, identical output.
    mp2 = Mapping()
    report["deterministic"] = all(
        redact((CORPUS / n).read_text(), mp2)[0] == redacted_all[n] for n in sorted(redacted_all)
    )
    ok &= report["deterministic"]

    # Fake model reply: placeholders inside a markdown code fence and Jelly; one unknown placeholder.
    ui = redacted_all.get("ui_page_acme_widget.xml", "")
    reply = (
        f"Here is the updated page:\n\n```xml\n{ui}```\n\nAlso check <TABLE_99> before deploying."
    )
    restored_reply, unknown = mp.restore(reply)
    expected = reply.replace(ui, (CORPUS / "ui_page_acme_widget.xml").read_text())
    report["reply_restore_exact"] = restored_reply == expected
    report["reply_unknown_placeholders"] = unknown
    ok &= report["reply_restore_exact"] and unknown == ["<TABLE_99>"]

    report["placeholder_counts"] = dict(mp.counters)
    report["placeholders_in_jelly_make_xml_invalid"] = "<TABLE_" in ui and "<g:evaluate" in ui
    report["passed"] = ok

    (OUT_DIR / "report.json").write_text(json.dumps(report, indent=2))
    lines = []
    for n, e in report["files"].items():
        lines.append(f"{n}")
        for k, v in e.items():
            lines.append(f"    {k}: {v}")
    for k in (
        "deterministic",
        "reply_restore_exact",
        "reply_unknown_placeholders",
        "placeholder_counts",
        "placeholders_in_jelly_make_xml_invalid",
        "passed",
    ):
        lines.append(f"{k}: {report[k]}")
    (OUT_DIR / "report.txt").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
