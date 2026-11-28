"""Regenerate a project's mind map file from its state file."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from scopecraft.config.loader import EffectiveConfig
from scopecraft.state.mindmap.base import build_graph
from scopecraft.state.mindmap.canvas import render
from scopecraft.state.mindmap.location import (
    MindmapLocationError,
    check_map_path,
    same_vault_as_docs,
)
from scopecraft.state.store import StateError, StateStore
from scopecraft.util import paths
from scopecraft.util.fsutil import write_atomic


class MindmapError(Exception):
    """The mind map could not be generated or written."""


@dataclass(frozen=True)
class MindmapResult:
    path: Path
    entries: int
    doc_links: int


def update_mindmap(effective: EffectiveConfig) -> MindmapResult:
    """Read the project's state and (re)write its canvas. Raises MindmapError."""
    project = effective.project.config
    if (
        not effective.project.identified
        or project is None
        or effective.state_path is None
        or effective.mindmap_path is None
    ):
        raise MindmapError(f"no usable project: {effective.project.reason or 'not initialized'}")
    config = effective.global_config
    try:
        target = check_map_path(config, effective.mindmap_path)
    except MindmapLocationError as exc:
        raise MindmapError(str(exc)) from None
    try:
        entries = StateStore(effective.state_path).read()
    except StateError as exc:
        raise MindmapError(str(exc)) from None

    vault = effective.vault_path

    def in_vault(note: str) -> bool:
        candidate = vault / note
        return candidate.is_file() and paths.is_within(candidate, vault)

    note_exists = in_vault if same_vault_as_docs(config) else None
    graph = build_graph(project.project_name, entries, note_exists=note_exists)
    try:
        write_atomic(target, render(graph))
    except OSError as exc:
        raise MindmapError(f"cannot write {target} ({exc.__class__.__name__})") from None
    links = sum(1 for node in graph.nodes if node.kind == "file")
    return MindmapResult(target, len(entries), links)
