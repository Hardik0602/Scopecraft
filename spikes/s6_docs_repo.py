#!/usr/bin/env python3
"""S6 spike: is the ServiceNowDocs repo workable? (assumptions A6, A7)

Throwaway M0 script, not product code. Standard library only.

What it does:
  1. Lists remote branches (`git ls-remote --heads`) and checks the release branch exists.
  2. Shallow-clones that branch into spikes/output/s6/docs-cache/<branch> (or refreshes it).
  3. Measures clone size, markdown file count and bytes, empty / whitespace-only files,
     files per top-level folder, and whether llms.txt and a LICENSE file exist.
  4. Builds a throwaway SQLite FTS5 index (chunks split on markdown headings) and runs
     10 fixed ServiceNow queries, printing the top 5 hits and the query time.
  5. Copies markdown/ into spikes/output/s6/vault-test/<release>/ so the user can open it
     in Obsidian to judge responsiveness (A7).

Writes spikes/output/s6/summary.json and summary.txt.

Usage:
  python3 spikes/s6_docs_repo.py [--release brazil] [--branch NAME] [--skip-vault-copy]
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

REPO_URL = "https://github.com/ServiceNow/ServiceNowDocs.git"
OUT_DIR = Path(__file__).resolve().parent / "output" / "s6"

# Ten representative questions a ServiceNow developer would ask, as FTS queries.
SAMPLE_QUERIES = [
    "GlideRecord query addQuery",
    "business rule before after async",
    "script include client callable GlideAjax",
    "cross-scope access privileges",
    "client script onChange g_form",
    "scripted REST API resource",
    "ACL access control rule script",
    "flow designer custom action",
    "update set preview commit",
    "UI policy versus client script",
]

HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$", re.MULTILINE)


def run(cmd: list[str], cwd: Path | None = None) -> str:
    """Run a command and return stdout; exit with a clear message on failure."""
    result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0:
        sys.exit(f"command failed: {' '.join(cmd)}\n{result.stderr.strip()}")
    return result.stdout


def dir_size(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file() and not p.is_symlink())


def list_branches() -> list[str]:
    out = run(["git", "ls-remote", "--heads", REPO_URL])
    return sorted(
        line.split("refs/heads/", 1)[1] for line in out.splitlines() if "refs/heads/" in line
    )


def clone_or_refresh(branch: str, dest: Path) -> tuple[str, float]:
    """Shallow single-branch clone, or fetch + reset if the clone exists. Returns (sha, seconds)."""
    start = time.monotonic()
    if (dest / ".git").exists():
        run(["git", "fetch", "--depth", "1", "origin", branch], cwd=dest)
        run(["git", "reset", "--hard", "FETCH_HEAD"], cwd=dest)
    else:
        dest.parent.mkdir(parents=True, exist_ok=True)
        run(
            [
                "git",
                "clone",
                "--depth",
                "1",
                "--single-branch",
                "--branch",
                branch,
                REPO_URL,
                str(dest),
            ]
        )
    sha = run(["git", "rev-parse", "HEAD"], cwd=dest).strip()
    return sha, time.monotonic() - start


def chunk_markdown(text: str) -> list[tuple[str, str]]:
    """Split a note into (heading, body) chunks on markdown headings."""
    matches = list(HEADING_RE.finditer(text))
    if not matches:
        return [("", text)]
    chunks = []
    if matches[0].start() > 0:
        chunks.append(("", text[: matches[0].start()]))
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        chunks.append((m.group(2).strip(), text[m.end() : end]))
    return chunks


def fts_query(q: str) -> str:
    """Turn free text into an FTS5 OR query of quoted terms (avoids syntax errors on '-')."""
    terms = re.findall(r"[A-Za-z0-9_]+", q)
    return " OR ".join(f'"{t}"' for t in terms)


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--release", default="brazil")
    ap.add_argument("--branch", help="override branch name (default: same as release)")
    ap.add_argument("--skip-vault-copy", action="store_true")
    args = ap.parse_args()
    branch = args.branch or args.release

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    summary: dict = {"repo": REPO_URL, "release": args.release, "branch": branch}

    # 1. Branches
    branches = list_branches()
    summary["branches"] = branches
    print(f"remote branches: {', '.join(branches)}")
    if branch not in branches:
        sys.exit(f"branch '{branch}' not found; set --branch to one of the above")

    # 2. Clone
    clone = OUT_DIR / "docs-cache" / branch
    sha, secs = clone_or_refresh(branch, clone)
    summary.update(commit=sha, clone_seconds=round(secs, 1))
    print(f"clone at {sha[:12]} in {secs:.1f}s")

    # 3. Measurements
    md_root = clone / "markdown"
    if not md_root.is_dir():
        sys.exit(
            f"no markdown/ folder in {clone}; top level: {sorted(p.name for p in clone.iterdir())}"
        )
    md_files = sorted(md_root.rglob("*.md"))
    empty = [p for p in md_files if not p.read_text(encoding="utf-8", errors="replace").strip()]
    per_top = Counter(
        p.relative_to(md_root).parts[0] if len(p.relative_to(md_root).parts) > 1 else "(root)"
        for p in md_files
    )
    md_bytes = sum(p.stat().st_size for p in md_files)
    license_files = [
        p.name
        for p in clone.iterdir()
        if p.name.upper().startswith(("LICENSE", "COPYING", "NOTICE"))
    ]
    summary.update(
        clone_bytes_total=dir_size(clone),
        git_dir_bytes=dir_size(clone / ".git"),
        markdown_files=len(md_files),
        markdown_bytes=md_bytes,
        empty_files=len(empty),
        empty_rate=round(len(empty) / max(len(md_files), 1), 4),
        empty_examples=[str(p.relative_to(clone)) for p in empty[:10]],
        other_files_under_markdown=sum(
            1 for p in md_root.rglob("*") if p.is_file() and p.suffix != ".md"
        ),
        top_level_folders=dict(per_top.most_common()),
        llms_txt=(clone / "llms.txt").exists(),
        llms_txt_bytes=(clone / "llms.txt").stat().st_size if (clone / "llms.txt").exists() else 0,
        license_files=license_files,
        repo_top_level=sorted(p.name for p in clone.iterdir() if p.name != ".git"),
    )
    print(f"markdown files: {len(md_files)} ({md_bytes / 1e6:.1f} MB), empty: {len(empty)}")

    # 4. Throwaway FTS5 index
    db_path = OUT_DIR / "fts.sqlite"
    db_path.unlink(missing_ok=True)
    db = sqlite3.connect(db_path)
    db.execute(
        "CREATE VIRTUAL TABLE chunks USING fts5(path UNINDEXED, heading, body, tokenize='porter unicode61')"
    )
    t0 = time.monotonic()
    n_chunks = 0
    for p in md_files:
        rel = str(p.relative_to(clone))
        rows = [
            (rel, h, b)
            for h, b in chunk_markdown(p.read_text(encoding="utf-8", errors="replace"))
            if b.strip() or h
        ]
        db.executemany("INSERT INTO chunks VALUES (?, ?, ?)", rows)
        n_chunks += len(rows)
    db.commit()
    summary.update(
        fts_chunks=n_chunks,
        fts_build_seconds=round(time.monotonic() - t0, 1),
        fts_db_bytes=db_path.stat().st_size,
    )
    print(
        f"FTS index: {n_chunks} chunks in {summary['fts_build_seconds']}s, {summary['fts_db_bytes'] / 1e6:.0f} MB"
    )

    results = []
    for q in SAMPLE_QUERIES:
        t = time.monotonic()
        hits = db.execute(
            "SELECT path, heading, round(bm25(chunks, 0, 5.0, 1.0), 2) FROM chunks WHERE chunks MATCH ? "
            "ORDER BY bm25(chunks, 0, 5.0, 1.0) LIMIT 5",
            (fts_query(q),),
        ).fetchall()
        ms = (time.monotonic() - t) * 1000
        results.append(
            {
                "query": q,
                "ms": round(ms, 1),
                "hits": [{"path": h[0], "heading": h[1], "score": h[2]} for h in hits],
            }
        )
    summary["sample_searches"] = results
    db.close()

    # 5. Obsidian test vault
    if not args.skip_vault_copy:
        vault_rel = OUT_DIR / "vault-test" / args.release
        if vault_rel.exists():
            shutil.rmtree(vault_rel)
        shutil.copytree(md_root, vault_rel)
        if (clone / "llms.txt").exists():
            shutil.copy2(clone / "llms.txt", vault_rel / "llms.txt")
        summary["vault_test_path"] = str(vault_rel.parent)

    (OUT_DIR / "summary.json").write_text(json.dumps(summary, indent=2))
    lines = [f"{k}: {v}" for k, v in summary.items() if k != "sample_searches"]
    for r in results:
        lines.append(f"\nQ: {r['query']}  ({r['ms']} ms)")
        lines += [f"   {h['score']:>7}  {h['path']}  #{h['heading'][:60]}" for h in r["hits"]]
    (OUT_DIR / "summary.txt").write_text("\n".join(lines) + "\n")
    print(f"wrote {OUT_DIR / 'summary.txt'}")


if __name__ == "__main__":
    main()
