"""Render the mind map as an Obsidian JSON Canvas file (guide 7.7).

Output rules:

* Deterministic: the same graph gives byte-identical output (fixed key order, fixed
  layout, no generation time).
* Valid JSON for any text: `json.dumps` does the encoding.
* Shown literally in Obsidian: canvas text nodes are rendered as markdown, so every
  ASCII punctuation character in state text is backslash-escaped (CommonMark allows
  escaping any of them), which turns off links, embeds, HTML, tags, math and
  highlights. Control and format characters are dropped; long text is cut.
"""

from __future__ import annotations

import json
import string
import unicodedata
from typing import Any

from scopecraft.state.mindmap.base import BRANCH_TITLES, MapNode, MindMap

# Layout (canvas pixels). Rendering constants, not user settings.
PROJECT_X, BRANCH_X, ENTRY_X, FILE_X = 0, 400, 800, 1300
PROJECT_W, PROJECT_H = 320, 100
BRANCH_W, BRANCH_H = 260, 70
ENTRY_W, ENTRY_H = 420, 240
FILE_W, FILE_H = 400, 300
GAP = 40

# Text limits per entry node (characters of the original text).
SUMMARY_CHARS = 200
DETAILS_CHARS = 300
ARTIFACT_CHARS = 80
ARTIFACTS_SHOWN = 5

# Canvas preset colours: "1" red (superseded), "4" green (done), "3" yellow (blocked).
SUPERSEDED_COLOR = "1"
STATUS_COLORS = {"done": "4", "blocked": "3"}

_PUNCTUATION = frozenset(string.punctuation)


def clean(text: str) -> str:
    """Drop control and format characters (keeping newlines); tabs become spaces."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    return "".join(
        ch for ch in text if ch == "\n" or unicodedata.category(ch) not in ("Cc", "Cf", "Cs")
    )


def cut(text: str, limit: int) -> str:
    """At most `limit` characters; a cut text ends with an ellipsis."""
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def escape(text: str) -> str:
    """Make `text` display literally as markdown: escape every ASCII punctuation mark,
    and keep blank lines from starting indented code or list structure."""
    out = "".join("\\" + ch if ch in _PUNCTUATION else ch for ch in clean(text))
    lines = [line.strip() for line in out.split("\n")]
    # Collapse runs of blank lines so the node stays compact.
    kept: list[str] = []
    for line in lines:
        if line or (kept and kept[-1]):
            kept.append(line)
    return "\n".join(kept).strip("\n")


def _entry_text(node: MapNode) -> str:
    entry = node.entry
    if entry is None:  # pragma: no cover - entry nodes always carry their entry
        raise ValueError("entry node without an entry")
    head = f"**{escape(entry.id)}** · {entry.type} · {entry.status} · {escape(entry.timestamp)}"
    parts = [head]
    if node.superseded_by:
        parts.append(f"**superseded by {escape(node.superseded_by)}**")
    if entry.supersedes:
        parts.append(f"replaces {escape(entry.supersedes)}")
    parts.append(escape(cut(clean(entry.summary), SUMMARY_CHARS)))
    if entry.details.strip():
        parts.append("*" + escape(cut(clean(entry.details), DETAILS_CHARS)) + "*")
    if entry.artifacts:
        shown = [escape(cut(clean(a), ARTIFACT_CHARS)) for a in entry.artifacts[:ARTIFACTS_SHOWN]]
        more = len(entry.artifacts) - ARTIFACTS_SHOWN
        parts.append(
            "Artifacts: " + ", ".join(shown) + (f" \\(+{more} more\\)" if more > 0 else "")
        )
    return "\n\n".join(parts)


def _node(node_id: str, x: int, y: int, w: int, h: int, **fields: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"id": node_id, "type": "text", "x": x, "y": y, "width": w, "height": h}
    out.update(fields)
    return out


def layout(mindmap: MindMap) -> dict[str, Any]:
    """The canvas document as a dict (nodes first in graph order, then edges)."""
    branches = [n for n in mindmap.nodes if n.kind == "branch"]
    entries_by_branch: dict[str, list[MapNode]] = {b.key: [] for b in branches}
    for node in mindmap.nodes:
        if node.kind == "entry" and node.entry is not None:
            entries_by_branch[node.entry.type].append(node)

    placed: dict[str, dict[str, Any]] = {}
    entry_y: dict[str, int] = {}
    y = 0
    for branch in branches:
        members = entries_by_branch[branch.key]
        block = max(1, len(members)) * (ENTRY_H + GAP) - GAP
        for i, node in enumerate(members):
            ey = y + i * (ENTRY_H + GAP)
            entry_y[node.id] = ey
            fields: dict[str, Any] = {"text": _entry_text(node)}
            color = (
                SUPERSEDED_COLOR
                if node.superseded_by
                else STATUS_COLORS.get(node.entry.status if node.entry else "")
            )
            if color:
                fields["color"] = color
            placed[node.id] = _node(node.id, ENTRY_X, ey, ENTRY_W, ENTRY_H, **fields)
        title = f"## {BRANCH_TITLES[branch.key]} \\({branch.count}\\)"
        by = y + block // 2 - BRANCH_H // 2
        placed[branch.id] = _node(branch.id, BRANCH_X, by, BRANCH_W, BRANCH_H, text=title)
        y += block + 2 * GAP
    total = y - 2 * GAP

    project = next(n for n in mindmap.nodes if n.kind == "project")
    placed[project.id] = _node(
        project.id,
        PROJECT_X,
        total // 2 - PROJECT_H // 2,
        PROJECT_W,
        PROJECT_H,
        text="# " + escape(cut(clean(mindmap.project_name), 100)),
    )

    # File nodes: one column, each next to the first entry that links it, never overlapping.
    first_link = {
        e.to_node: e.from_node for e in reversed(mindmap.edges) if e.to_node.startswith("file-")
    }
    next_free = 0
    for node in mindmap.nodes:
        if node.kind != "file":
            continue
        fy = max(next_free, entry_y.get(first_link.get(node.id, ""), 0))
        placed[node.id] = {
            "id": node.id,
            "type": "file",
            "file": node.key,
            "x": FILE_X,
            "y": fy,
            "width": FILE_W,
            "height": FILE_H,
        }
        next_free = fy + FILE_H + GAP

    nodes = [placed[n.id] for n in mindmap.nodes]
    edges: list[dict[str, Any]] = []
    for edge in mindmap.edges:
        item: dict[str, Any] = {"id": edge.id, "fromNode": edge.from_node, "toNode": edge.to_node}
        if edge.label:
            item["label"] = edge.label
        edges.append(item)
    return {"nodes": nodes, "edges": edges}


def render(mindmap: MindMap) -> bytes:
    """The `.canvas` file content."""
    text = json.dumps(layout(mindmap), ensure_ascii=False, indent="\t")
    return (text + "\n").encode("utf-8")
