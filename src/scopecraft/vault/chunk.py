"""Split a vault note into small, searchable chunks (guide 7.2).

A note is split at its markdown headings, so each chunk is one section, labelled
with its heading path (`Parameters > name`). Lines inside fenced code blocks are
never headings. Very long sections are cut into pieces at paragraph boundaries,
so one search result never drags a huge table into the local model's context.

Leading YAML front matter blocks are read, not indexed. A synced note has two:
the sync's own (`release`, `source_repo`, ...) and then the upstream page's
(`title`, `description`, ...). A custom note has at most one.

The text kept for searching is lightly cleaned so snippets read well: markdown
escapes are undone (`sys\\_id` becomes `sys_id`), link targets are dropped
(`[text](url)` keeps `text`, `[[note|alias]]` keeps `alias`), HTML formatting
tags are removed (many upstream pages write tables as `<table><tr><td>`; other
tags, such as Jelly's `<g:evaluate>`, stay) and table separator rows are
dropped. Code blocks are kept verbatim. This module only
works on strings; notes on disk are never changed.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

import yaml

#: Longest chunk body kept in one piece; longer sections are split at blank lines.
MAX_CHUNK_CHARS = 4000

#: Leading front matter blocks read from a note (the sync's block + the upstream page's).
MAX_FRONT_MATTER_BLOCKS = 2

#: Separator between heading levels in a chunk's heading path.
HEADING_SEPARATOR = " > "

# libyaml's loader is ~10x faster, which matters for ~50K notes; same YAML rules.
_YAML_LOADER: Any = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

_FRONT_MATTER_RE = re.compile(r"\A---[ \t]*\n(?:(.*?)\n)?(?:---|\.\.\.)[ \t]*(?:\n|\Z)", re.DOTALL)
_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$")
_CLOSING_HASHES_RE = re.compile(r"(?:^|[ \t]+)#+$")
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_TABLE_RULE_RE = re.compile(r"^[ \t]*\|?[ \t:|-]*-[ \t:|-]*$")
_LINK_RE = re.compile(r"!?\[([^\]\n]*)\]\((?:[^()\s]|\([^()\s]*\))*(?:[ \t]+\"[^\"\n]*\")?\)")
_WIKILINK_RE = re.compile(r"!?\[\[([^\]|\n]+)(?:\|([^\]\n]+))?\]\]")
_ESCAPE_RE = re.compile(r"\\([!-/:-@\[-`{-~])")
_HTML_FORMAT_TAG_RE = re.compile(
    r"</?(?:table|thead|tbody|tfoot|caption|colgroup|col|tr|td|th|br|hr|div|span|p|ul|ol|li"
    r"|b|i|em|strong|sup|sub)\b[^<>]*>",
    re.IGNORECASE,
)
_PARAGRAPH_BREAK_RE = re.compile(r"\n[ \t]*\n")


@dataclass(frozen=True)
class Chunk:
    """One searchable piece of a note."""

    heading: str
    body: str

    @property
    def digest(self) -> str:
        """Short content hash, used to show duplicate sections only once."""
        data = f"{self.heading}\x00{self.body.strip()}".encode()
        return hashlib.sha256(data).hexdigest()[:16]


@dataclass(frozen=True)
class ParsedNote:
    """A note ready for indexing."""

    title: str
    front_matter: tuple[dict[str, Any], ...] = ()
    chunks: list[Chunk] = field(default_factory=list)

    @property
    def first_block(self) -> dict[str, Any]:
        """The first front matter block (the sync's, for a synced note), or `{}`."""
        return self.front_matter[0] if self.front_matter else {}


def split_front_matter(text: str) -> tuple[tuple[dict[str, Any], ...], str]:
    """Read up to MAX_FRONT_MATTER_BLOCKS leading YAML blocks.

    Returns the parsed blocks and the remaining body. A block that is not valid
    YAML or not a mapping is not front matter; it stays in the body.
    """
    blocks: list[dict[str, Any]] = []
    rest = text
    while len(blocks) < MAX_FRONT_MATTER_BLOCKS:
        match = _FRONT_MATTER_RE.match(rest)
        if match is None:
            break
        try:
            data = yaml.load(match.group(1) or "", Loader=_YAML_LOADER)  # noqa: S506
        except yaml.YAMLError:
            break
        if data is None:
            data = {}
        if not isinstance(data, dict):
            break
        blocks.append(data)
        rest = rest[match.end() :]
    return tuple(blocks), rest


def clean_text(text: str) -> str:
    """Make one line or heading of markdown read as plain text (see module docstring)."""
    text = _HTML_FORMAT_TAG_RE.sub(" ", text)
    text = _WIKILINK_RE.sub(lambda m: m.group(2) or m.group(1), text)
    text = _LINK_RE.sub(r"\1", text)
    return _ESCAPE_RE.sub(r"\1", text)


def _heading_text(raw: str | None) -> str:
    text = _CLOSING_HASHES_RE.sub("", (raw or "").strip())
    return clean_text(text).strip()


@dataclass
class _Section:
    """Lines under one heading while a note is being split."""

    path: tuple[str, ...]
    lines: list[str] = field(default_factory=list)


class _Splitter:
    """Walks a note body line by line, tracking fences and the heading stack."""

    def __init__(self) -> None:
        self.stack: list[tuple[int, str]] = []
        self.sections: list[_Section] = [_Section(())]
        self.first_h1 = ""
        self.fence: tuple[str, int] | None = None

    def feed(self, line: str) -> None:
        if self.fence is not None:
            self._in_fence(line, self.fence)
            return
        fence = _FENCE_RE.match(line)
        if fence is not None and not (fence.group(1)[0] == "`" and "`" in fence.group(2)):
            marker = fence.group(1)
            self.fence = (marker[0], len(marker))
            self.sections[-1].lines.append(line)
            return
        heading = _HEADING_RE.match(line)
        if heading is not None:
            self._heading(len(heading.group(1)), _heading_text(heading.group(2)))
            return
        if _TABLE_RULE_RE.match(line) and "|" in line:
            return
        self.sections[-1].lines.append(clean_text(line))

    def _in_fence(self, line: str, fence: tuple[str, int]) -> None:
        char, length = fence
        stripped = line.strip()
        if stripped and set(stripped) == {char} and len(stripped) >= length:
            self.fence = None
        self.sections[-1].lines.append(line)

    def _heading(self, level: int, text: str) -> None:
        if level == 1 and text and not self.first_h1:
            self.first_h1 = text
        while self.stack and self.stack[-1][0] >= level:
            self.stack.pop()
        self.stack.append((level, text))
        self.sections.append(_Section(tuple(t for _lvl, t in self.stack if t)))


def _hard_split(text: str, limit: int) -> list[str]:
    """Split one paragraph longer than `limit` at line ends, then at `limit` chars."""
    pieces: list[str] = []
    current: list[str] = []
    size = 0
    for line in text.split("\n"):
        while len(line) > limit:
            if current:
                pieces.append("\n".join(current))
                current, size = [], 0
            pieces.append(line[:limit])
            line = line[limit:]
        extra = len(line) + (1 if current else 0)
        if current and size + extra > limit:
            pieces.append("\n".join(current))
            current, size, extra = [], 0, len(line)
        current.append(line)
        size += extra
    if current:
        pieces.append("\n".join(current))
    return pieces


def split_long(text: str, limit: int = MAX_CHUNK_CHARS) -> list[str]:
    """Cut `text` into pieces of at most `limit` chars, preferring paragraph breaks."""
    if len(text) <= limit:
        return [text]
    pieces: list[str] = []
    current: list[str] = []
    size = 0
    for paragraph in _PARAGRAPH_BREAK_RE.split(text):
        parts = _hard_split(paragraph, limit) if len(paragraph) > limit else [paragraph]
        for part in parts:
            extra = len(part) + (2 if current else 0)
            if current and size + extra > limit:
                pieces.append("\n\n".join(current))
                current, size, extra = [], 0, len(part)
            current.append(part)
            size += extra
    if current:
        pieces.append("\n\n".join(current))
    return [piece for piece in pieces if piece.strip()]


_NON_WORD_RE = re.compile(r"[\W_]+")


def _same(a: str, b: str) -> bool:
    """Equal apart from case, spaces and punctuation (`A- B` equals `a - b`)."""
    return _NON_WORD_RE.sub("", a.casefold()) == _NON_WORD_RE.sub("", b.casefold())


def parse_note(text: str, fallback_title: str) -> ParsedNote:
    """Parse a note's front matter and split its body into chunks.

    The title is the first front matter `title`, else the first `# heading`,
    else `fallback_title` (the file name without `.md`). A leading heading equal
    to the title is left out of heading paths, since the title is indexed anyway.
    """
    text = text.replace("\r\n", "\n")
    blocks, body = split_front_matter(text)
    splitter = _Splitter()
    for line in body.split("\n"):
        splitter.feed(line)

    title = ""
    for block in blocks:
        value = block.get("title")
        if isinstance(value, str) and value.strip():
            title = clean_text(value.strip())
            break
    title = title or splitter.first_h1
    has_title = bool(title)
    title = title or fallback_title

    chunks: list[Chunk] = []
    heading_texts: list[str] = []
    for section in splitter.sections:
        path = section.path
        if path and _same(path[0], title):
            path = path[1:]
        if path:
            heading_texts.append(path[-1])
        section_text = "\n".join(section.lines).strip()
        if not section_text:
            continue
        heading = HEADING_SEPARATOR.join(path)
        chunks.extend(Chunk(heading, piece) for piece in split_long(section_text))
    if not chunks and heading_texts:
        # A note made only of headings is still findable by them.
        chunks.append(Chunk("", "\n".join(heading_texts)))
    elif not chunks and has_title:
        # A note with nothing but a title is still findable by its title.
        chunks.append(Chunk("", title))
    return ParsedNote(title=title, front_matter=blocks, chunks=chunks)
