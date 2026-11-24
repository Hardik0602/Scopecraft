"""Turn one ServiceNowDocs markdown file into an Obsidian vault note.

The body is kept unchanged except for one thing: absolute raw-GitHub links that
point at another note on the same branch, and whose target is in the vault, are
rewritten as relative links so clicking them opens the note in Obsidian (A8).
Every other link is left as it is (D-b: links to another release's branch stay
absolute). YAML front matter records where the note came from.
"""

from __future__ import annotations

import hashlib
import posixpath
import re
from collections.abc import Collection
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

import yaml

from scopecraft.vault.layout import SOURCE_ROOT

#: Host that serves raw files from GitHub repositories.
RAW_HOST = "https://raw.githubusercontent.com/"

#: Tag every synced note carries, alongside its release.
DOCS_TAG = "servicenow-docs"

# A markdown inline link to a raw GitHub file; the URL ends at whitespace or ')'.
_RAW_LINK_RE = re.compile(r"\]\((https://raw\.githubusercontent\.com/[^)\s]+)\)")

# Characters kept as they are when URL-encoding a relative link (same as the S7 spike).
_LINK_SAFE_CHARS = "/._-~"


@dataclass(frozen=True)
class SourceRepo:
    """A GitHub repository, as `owner/name`."""

    owner: str
    name: str

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.name}"

    def raw_prefix(self, branch: str) -> str:
        """URL prefix of raw files under `markdown/` on `branch`."""
        return f"{RAW_HOST}{self.slug}/{branch}/{SOURCE_ROOT}/"


def parse_github_repo(url: str) -> SourceRepo | None:
    """Return the owner and name of a `https://github.com/<owner>/<name>(.git)` URL.

    Returns None for any other host; link conversion is then skipped.
    """
    parts = urlsplit(url)
    if parts.hostname != "github.com":
        return None
    segments = [s for s in parts.path.split("/") if s]
    if len(segments) != 2:
        return None
    owner, name = segments
    name = name.removesuffix(".git")
    if not owner or not name:
        return None
    return SourceRepo(owner, name)


@dataclass(frozen=True)
class LinkStats:
    converted: int = 0
    left: int = 0


def relative_link(source_rel: str, target_rel: str, fragment: str) -> str:
    """URL-encoded relative link from one note to another (both release-relative)."""
    rel = posixpath.relpath(target_rel, posixpath.dirname(source_rel) or ".")
    return quote(rel, safe=_LINK_SAFE_CHARS) + (f"#{fragment}" if fragment else "")


def rewrite_links(
    body: str, source_rel: str, raw_prefix: str | None, known: Collection[str]
) -> tuple[str, LinkStats]:
    """Rewrite same-branch raw links whose target is in `known` to relative links.

    `known` holds the release-relative paths of every note in the vault. Links to
    missing, excluded or skipped files, to another branch, or with a query string
    are left unchanged.
    """
    if raw_prefix is None:
        return body, LinkStats()
    converted = left = 0

    def convert(match: re.Match[str]) -> str:
        nonlocal converted, left
        url = match.group(1)
        if not url.startswith(raw_prefix) or "?" in url:
            left += 1
            return match.group(0)
        target, _, fragment = url[len(raw_prefix) :].partition("#")
        if target not in known:
            left += 1
            return match.group(0)
        converted += 1
        return f"]({relative_link(source_rel, target, fragment)})"

    new_body = _RAW_LINK_RE.sub(convert, body)
    return new_body, LinkStats(converted, left)


@dataclass(frozen=True)
class NoteSource:
    """Where a note came from and when its content last changed."""

    release: str
    repo_slug: str
    rel: str
    commit: str
    synced_at: str


def front_matter(source: NoteSource) -> str:
    """YAML front matter block (guide 7.1), ending with the closing `---` line."""
    data = {
        "release": source.release,
        "source_repo": source.repo_slug,
        "source_path": f"{SOURCE_ROOT}/{source.rel}",
        "source_commit": source.commit,
        "synced_at": source.synced_at,
        "tags": [DOCS_TAG, source.release],
    }
    dumped = yaml.safe_dump(
        data, sort_keys=False, default_flow_style=None, allow_unicode=True, width=10_000
    )
    return f"---\n{dumped}---\n"


def render_note(body: str, source: NoteSource) -> str:
    """The full note file: front matter followed by the (converted) body."""
    return front_matter(source) + body


def note_hash(release: str, rel: str, converted_body: str) -> str:
    """Hash of everything in a note except its commit and sync time.

    Two syncs that would write the same note give the same hash, so the note is
    left alone; a body or link change gives a new hash and the note is rewritten.
    """
    digest = hashlib.sha256()
    for part in (release, rel, converted_body):
        digest.update(part.encode("utf-8"))
        digest.update(b"\x00")
    return digest.hexdigest()


def read_front_matter(text: str) -> dict[str, object] | None:
    """Parse a note's leading YAML front matter; None if there is none or it is invalid."""
    if not text.startswith("---\n"):
        return None
    end = text.find("\n---\n", 4)
    if end == -1:
        return None
    try:
        data = yaml.safe_load(text[4 : end + 1])
    except yaml.YAMLError:
        return None
    return data if isinstance(data, dict) else None
