#!/usr/bin/env python3
"""S7 spike: can the docs' absolute raw-GitHub links become relative links? (assumption A8)

Throwaway M0 script, not product code. Standard library only. Needs the S6 clone.

For every markdown link `[text](https://raw.githubusercontent.com/ServiceNow/ServiceNowDocs/<branch>/<path>)`
in the release's notes it records:
  - which branch the link points at (same release or another),
  - whether the target path exists in the clone (after URL-decoding),
  - whether it carries a #fragment or ?query,
  - unusual characters in the path (spaces, parentheses) that need encoding in a relative link.
It converts each resolvable link to a path relative to the source note (fragment kept) and reports
the share that convert. Links to anything else are left alone and only counted.

With --apply-to-vault-test it rewrites the copies in spikes/output/s6/vault-test/<release>/ so the
user can click links in Obsidian during the A7 check. The clone itself is never modified.

Writes spikes/output/s7/summary.json, summary.txt and samples.txt.

Usage:
  python3 spikes/s7_links.py [--release brazil] [--branch NAME] [--apply-to-vault-test]
"""

from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

SPIKES = Path(__file__).resolve().parent
OUT_DIR = SPIKES / "output" / "s7"
RAW_PREFIX = "https://raw.githubusercontent.com/ServiceNow/ServiceNowDocs/"

# A markdown inline link; the URL ends at whitespace or the closing parenthesis.
LINK_RE = re.compile(
    r"\]\((https://raw\.githubusercontent\.com/ServiceNow/ServiceNowDocs/[^)\s]+)\)"
)


def relative_link(source_rel: str, target_rel: str, fragment: str) -> str:
    """Relative, URL-encoded link from one note to another (both repo-relative posix paths)."""
    rel = posixpath.relpath(target_rel, posixpath.dirname(source_rel))
    out = quote(rel, safe="/._-~")
    return out + (f"#{fragment}" if fragment else "")


def classify(url: str, branch: str, clone: Path) -> tuple[str, str | None, str]:
    """Return (category, target repo-relative path or None, fragment)."""
    parts = urlsplit(url)
    rest = parts.path.split("/ServiceNow/ServiceNowDocs/", 1)[1]  # "<branch>/<path>"
    link_branch, _, path = rest.partition("/")
    path = unquote(path)
    if link_branch != branch:
        return f"other-branch:{link_branch}", None, parts.fragment
    if ".." in path.split("/") or path.startswith("/"):
        return "unsafe-path", None, parts.fragment
    if not path.startswith("markdown/") and path != "llms.txt":
        return "outside-markdown", None, parts.fragment
    if (clone / path).is_file():
        return "resolves", path, parts.fragment
    return "missing-target", None, parts.fragment


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--release", default="brazil")
    ap.add_argument("--branch", help="default: same as release")
    ap.add_argument("--apply-to-vault-test", action="store_true")
    args = ap.parse_args()
    branch = args.branch or args.release

    clone = SPIKES / "output" / "s6" / "docs-cache" / branch
    if not (clone / "markdown").is_dir():
        sys.exit(f"no S6 clone at {clone}; run spikes/s6_docs_repo.py first")
    vault_rel = SPIKES / "output" / "s6" / "vault-test" / args.release
    if args.apply_to_vault_test and not vault_rel.is_dir():
        sys.exit(f"no vault copy at {vault_rel}; run S6 without --skip-vault-copy")
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    cats: Counter[str] = Counter()
    frag = Counter()
    odd_chars = Counter()
    samples: list[str] = []
    missing_examples: list[str] = []
    notes_with_links = 0
    rewritten_files = 0
    md_files = sorted((clone / "markdown").rglob("*.md"))

    for p in md_files:
        source_rel = p.relative_to(clone).as_posix()
        text = p.read_text(encoding="utf-8", errors="replace")
        found = False

        def convert(m: re.Match[str]) -> str:
            nonlocal found
            found = True
            url = m.group(1)
            cat, target, fragment = classify(url, branch, clone)
            cats[cat] += 1
            frag["with-fragment" if fragment else "no-fragment"] += 1
            path_part = unquote(urlsplit(url).path)
            for ch in " ()[]%&":
                if ch in path_part:
                    odd_chars[repr(ch)] += 1
            if cat == "missing-target" and len(missing_examples) < 10:
                missing_examples.append(f"{source_rel} -> {url}")
            if cat != "resolves" or target is None:
                return m.group(0)
            new = relative_link(source_rel, target, fragment)
            # Prove the relative link resolves back to the same file.
            back = posixpath.normpath(
                posixpath.join(posixpath.dirname(source_rel), unquote(new.split("#")[0]))
            )
            if back != target:
                cats["roundtrip-failed"] += 1
                return m.group(0)
            if len(samples) < 15:
                samples.append(f"{source_rel}\n   {url}\n   -> {new}")
            return f"]({new})"

        new_text = LINK_RE.sub(convert, text)
        notes_with_links += found
        if args.apply_to_vault_test and new_text != text:
            dest = vault_rel / Path(source_rel).relative_to("markdown")
            if dest.is_file():
                dest.write_text(new_text, encoding="utf-8")
                rewritten_files += 1

    total = sum(v for k, v in cats.items() if k != "roundtrip-failed")
    summary = {
        "branch": branch,
        "notes_scanned": len(md_files),
        "notes_with_raw_links": notes_with_links,
        "raw_links_total": total,
        "categories": dict(cats.most_common()),
        "convertible_share": round(cats["resolves"] / max(total, 1), 4),
        "fragments": dict(frag),
        "unusual_chars_in_paths": dict(odd_chars),
        "missing_target_examples": missing_examples,
        "vault_test_files_rewritten": rewritten_files,
    }
    (OUT_DIR / "summary.json").write_text(json.dumps(summary, indent=2))
    (OUT_DIR / "summary.txt").write_text("\n".join(f"{k}: {v}" for k, v in summary.items()) + "\n")
    (OUT_DIR / "samples.txt").write_text("\n\n".join(samples) + "\n")
    for k, v in summary.items():
        print(f"{k}: {v}")
    print(f"wrote {OUT_DIR}{os.sep}summary.txt and samples.txt")


if __name__ == "__main__":
    main()
