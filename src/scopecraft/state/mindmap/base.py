"""The mind map's graph, built from the state entries (guide 7.7).

Shape: one central project node; one branch per entry type (always all five, in a
fixed order, so the map keeps its layout as it grows); each entry under its type's
branch; an edge from a superseding entry to the entry it replaces (which is marked);
and, for artifacts that name a note in the docs vault, a file node linked to the entry.

Everything here is pure and ordered, so the same state always gives the same graph.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Literal

from scopecraft.state.store import ENTRY_TYPES, StateEntry

NodeKind = Literal["project", "branch", "entry", "file"]

#: Branch titles, in display order.
BRANCH_TITLES: dict[str, str] = {
    "decision": "Decisions",
    "change": "Changes",
    "issue": "Issues",
    "question": "Questions",
    "milestone": "Milestones",
}
assert tuple(BRANCH_TITLES) == ENTRY_TYPES  # noqa: S101 - import-time consistency check

PROJECT_NODE_ID = "project"


@dataclass(frozen=True)
class MapNode:
    id: str
    kind: NodeKind
    # project: name; branch: entry type; entry: entry id; file: vault-relative note path
    key: str
    entry: StateEntry | None = None
    count: int = 0  # branch only: number of entries under it
    superseded_by: str | None = None  # entry only


@dataclass(frozen=True)
class MapEdge:
    id: str
    from_node: str
    to_node: str
    label: str | None = None


@dataclass(frozen=True)
class MindMap:
    project_name: str
    nodes: tuple[MapNode, ...]
    edges: tuple[MapEdge, ...]


def entry_node_id(entry_id: str) -> str:
    return f"entry-{entry_id}"


def file_node_id(note: str) -> str:
    return "file-" + hashlib.sha256(note.encode("utf-8")).hexdigest()[:16]


def vault_note(artifact: str) -> str | None:
    """`artifact` as a vault-relative note path, or None if it cannot be one.

    Only relative `.md` paths without `..`, empty or hidden parts qualify; whether the
    note exists is checked by the caller.
    """
    text = artifact.strip().replace("\\", "/")
    if not text.lower().endswith(".md") or text.startswith("/") or ":" in text:
        return None
    parts = PurePosixPath(text).parts
    if not parts or any(part in ("", ".", "..") or part.startswith(".") for part in parts):
        return None
    return "/".join(parts)


def build_graph(
    project_name: str,
    entries: tuple[StateEntry, ...],
    *,
    note_exists: Callable[[str], bool] | None = None,
) -> MindMap:
    """Build the graph. `note_exists` (None = no docs links) says whether a
    vault-relative note path exists in the vault that holds the map."""
    superseded_by: dict[str, str] = {}
    for entry in entries:
        if entry.supersedes is not None:
            superseded_by.setdefault(entry.supersedes, entry.id)  # the first replacement wins

    nodes: list[MapNode] = [MapNode(PROJECT_NODE_ID, "project", project_name)]
    edges: list[MapEdge] = []
    files_seen: set[str] = set()
    file_nodes: list[MapNode] = []
    file_edges: list[MapEdge] = []

    for entry_type in ENTRY_TYPES:
        branch_id = f"branch-{entry_type}"
        members = [e for e in entries if e.type == entry_type]
        nodes.append(MapNode(branch_id, "branch", entry_type, count=len(members)))
        edges.append(MapEdge(f"edge-{branch_id}", PROJECT_NODE_ID, branch_id))
        for entry in members:
            node_id = entry_node_id(entry.id)
            nodes.append(
                MapNode(
                    node_id, "entry", entry.id, entry, superseded_by=superseded_by.get(entry.id)
                )
            )
            edges.append(MapEdge(f"edge-{node_id}", branch_id, node_id))
            if note_exists is None:
                continue
            for artifact in entry.artifacts:
                note = vault_note(artifact)
                if note is None or not note_exists(note):
                    continue
                fid = file_node_id(note)
                if note not in files_seen:
                    files_seen.add(note)
                    file_nodes.append(MapNode(fid, "file", note))
                file_edges.append(MapEdge(f"edge-{node_id}-{fid}", node_id, fid))

    for entry in entries:
        if entry.supersedes is not None:
            edges.append(
                MapEdge(
                    f"edge-{entry.id}-supersedes-{entry.supersedes}",
                    entry_node_id(entry.id),
                    entry_node_id(entry.supersedes),
                    "supersedes",
                )
            )
    return MindMap(project_name, (*nodes, *file_nodes), (*edges, *file_edges))
