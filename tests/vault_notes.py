"""A small synthetic docs vault for index, search, CLI and MCP tests.

Notes are written straight into a vault folder under `tmp_path` with the same
front matter the sync writes, so these tests need no git repo. Every name is
synthetic; odd animal words (`quokka`, `wombat`, ...) mark notes that a test
must or must not find.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from scopecraft.config.models import GlobalConfig
from scopecraft.vault.convert import NoteSource, render_note

REPO_SLUG = "ServiceNow/ServiceNowDocs"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
SYNCED_AT = "2026-11-24T10:00:00Z"

APPROVALS = (
    "---\ntitle: Approval engines\n---\n\n# Approval engines\n\n"
    "Approval engines decide who approves a change to x_acme_widget_order records.\n"
)

#: Synced official docs for release brazil (release-relative path -> body after the sync's
#: front matter). The approvals page is in two folders, as some real pages are.
DOCS: dict[str, str] = {
    "api-reference/glide-ajax-api.md": (
        "---\ntitle: GlideAjax - Client\n---\n\n# GlideAjax - Client\n\n"
        "The GlideAjax class calls a client-callable script include from a client script.\n\n"
        "## GlideAjax - getXMLAnswer\\(Function callback\\)\n\n"
        "Calls the processor asynchronously and passes the answer element to the callback.\n\n"
        "## GlideAjax - addParam\\(String name, String value\\)\n\n"
        "Adds a parameter such as sysparm\\_name to the request.\n"
    ),
    "api-reference/glide-record-api.md": (
        "---\ntitle: GlideRecord - Scoped\n---\n\n# GlideRecord - Scoped\n\n"
        "## GlideRecord - addQuery\\(String name, Object value\\)\n\n"
        "Adds a filter to return records where the field equals the value.\n\n"
        "```\nvar gr = new GlideRecord('incident');\ngr.addQuery('priority', 1);\n```\n"
    ),
    "build/business-rules.md": (
        "# Business rules\n\n## When business rules run\n\n"
        "Before business rules run before the database write, after rules run after it, "
        "and async rules run later in the background.\n"
    ),
    "servicenow-platform/approvals/approval-engines.md": APPROVALS,
    "build-workflows/approvals/approval-engines.md": APPROVALS,
    "better-together/acme-overview.md": "# Better together\n\nA quokka integration overview.\n",
}

#: The user's own notes in `custom/` (path -> full file text).
CUSTOM: dict[str, str] = {
    "acme-glideajax-pattern.md": (
        "---\ntags: [acme]\n---\n# AcmeLink GlideAjax pattern\n\n"
        "Our x_acme_widget team wraps getXMLAnswer in a numbat promise helper.\n"
    ),
    "brazil-only.md": "---\nrelease: brazil\n---\n# Brazil tips\n\nThe platypus checklist.\n",
    "two-releases.md": (
        "---\nrelease: [Zurich, brazil]\n---\n# Shared tips\n\nThe echidna checklist.\n"
    ),
    "yokohama-only.md": "---\nrelease: yokohama\n---\n# Old tips\n\nThe pangolin checklist.\n",
    "bad-release.md": "---\nrelease: {name: brazil}\n---\n# Odd\n\nThe dingo note.\n",
    "folder/nested.md": "# Nested\n\nA bilby note in a sub-folder.\n",
}


def make_config(
    tmp_path: Path,
    *,
    release: str = "brazil",
    docs: dict[str, Any] | None = None,
    search: dict[str, Any] | None = None,
) -> GlobalConfig:
    """Config with the vault, clone and index under `tmp_path`."""
    return GlobalConfig.model_validate(
        {
            "instance": {"release": release},
            "docs": {
                "clonePath": str(tmp_path / "cache"),
                "vaultPath": str(tmp_path / "vault"),
                "includeNowSdkExplain": False,
                **(docs or {}),
            },
            "search": {"indexPath": str(tmp_path / "index"), **(search or {})},
        }
    )


def write_doc(
    vault: Path, rel: str, body: str, *, release: str = "brazil", repo: str = REPO_SLUG
) -> Path:
    """Write a note the way the sync does: its front matter, then the body."""
    path = vault / release / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    source = NoteSource(release, repo, rel, COMMIT, SYNCED_AT)
    path.write_text(render_note(body, source), encoding="utf-8")
    return path


def write_custom(vault: Path, rel: str, text: str, *, custom_dir: str = "custom") -> Path:
    path = vault / custom_dir / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def touch_later(path: Path, seconds: int = 10) -> None:
    """Move a file's modification time forward, as a later rewrite would."""
    info = path.stat()
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + seconds * 1_000_000_000))


def seed_vault(vault: Path) -> None:
    """Write the standard synthetic vault: docs, custom notes and odd files."""
    for rel, body in DOCS.items():
        write_doc(vault, rel, body)
    for rel, text in CUSTOM.items():
        write_custom(vault, rel, text)
    release = vault / "brazil"
    # The sync's own README (no front matter): silently not indexed.
    (release / "README.md").write_text("# ServiceNow documentation: brazil\n", encoding="utf-8")
    # A note someone put in the release folder by hand: never shown as official docs.
    (release / "build" / "handmade.md").write_text("# Mine\n\nA wombat note.\n", encoding="utf-8")
    # A synced-looking note from another repo: not ours either.
    write_doc(vault, "build/other-repo.md", "# Other\n\nA kiwi note.\n", repo="Globex/Docs")
    (release / "build" / "latin1.md").write_bytes(b"# Caf\xe9\n\nA koala note.\n")
    (release / "build" / "link.md").symlink_to(release / "build" / "business-rules.md")
    (release / "build" / "notes.txt").write_text("not markdown: emu\n", encoding="utf-8")
    (vault / ".obsidian").mkdir(exist_ok=True)
    (vault / ".obsidian" / "app.json").write_text("{}", encoding="utf-8")
    (vault / "projects" / "acme").mkdir(parents=True, exist_ok=True)
    (vault / "projects" / "acme" / "plan.md").write_text("# Plan\n\nA tapir.\n", encoding="utf-8")
