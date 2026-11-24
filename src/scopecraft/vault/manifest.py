"""The sync manifest: what the last sync wrote into one release folder.

Stored as `<vaultPath>/<release>/.sync-manifest.json`. Incrementality compares
note hashes from here, not `git diff`, because shallow clones have no history.
The manifest is written last, so an interrupted sync leaves the previous one in
place and the next run redoes whatever did not finish.

`checkedAt` is the time of the last successful sync, even one that changed
nothing; `syncedAt` is the last time any note changed. Doctor uses `checkedAt`
to tell whether the vault is stale.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scopecraft.util.fsutil import write_atomic

#: Bump when the file format changes; older or newer versions are rebuilt from scratch.
MANIFEST_VERSION = 1


class ManifestError(Exception):
    """The manifest exists but cannot be used. `str()` is ready to print."""


@dataclass(frozen=True)
class NoteEntry:
    """One note the sync manages."""

    hash: str
    source_commit: str
    synced_at: str


@dataclass
class Manifest:
    release: str
    branch: str
    repo: str
    commit: str
    synced_at: str
    checked_at: str
    notes: dict[str, NoteEntry] = field(default_factory=dict)
    skipped_empty: list[str] = field(default_factory=list)
    skipped_unreadable: list[str] = field(default_factory=list)
    excluded: int = 0
    links_converted: int = 0
    links_left: int = 0

    def to_json(self) -> dict[str, Any]:
        return {
            "version": MANIFEST_VERSION,
            "release": self.release,
            "branch": self.branch,
            "repo": self.repo,
            "commit": self.commit,
            "syncedAt": self.synced_at,
            "checkedAt": self.checked_at,
            "counts": {
                "notes": len(self.notes),
                "skippedEmpty": len(self.skipped_empty),
                "skippedUnreadable": len(self.skipped_unreadable),
                "excluded": self.excluded,
                "linksConverted": self.links_converted,
                "linksLeft": self.links_left,
            },
            "skippedEmpty": sorted(self.skipped_empty),
            "skippedUnreadable": sorted(self.skipped_unreadable),
            "notes": {
                rel: {"hash": e.hash, "sourceCommit": e.source_commit, "syncedAt": e.synced_at}
                for rel, e in sorted(self.notes.items())
            },
        }


def _str(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str):
        raise ManifestError(f"field {key!r} is missing or not a string")
    return value


def _str_list(data: dict[str, Any], key: str) -> list[str]:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ManifestError(f"field {key!r} must be a list of strings")
    return list(value)


def _int(data: dict[str, Any], key: str) -> int:
    value = data.get(key, 0)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ManifestError(f"field {key!r} must be a non-negative integer")
    return value


def from_json(data: Any) -> Manifest:
    """Build a Manifest from parsed JSON; raise ManifestError if anything is off."""
    if not isinstance(data, dict):
        raise ManifestError("not a JSON object")
    if data.get("version") != MANIFEST_VERSION:
        raise ManifestError(f"unsupported version {data.get('version')!r}")
    raw_notes = data.get("notes")
    if not isinstance(raw_notes, dict):
        raise ManifestError("field 'notes' must be an object")
    notes: dict[str, NoteEntry] = {}
    for rel, entry in raw_notes.items():
        if not isinstance(entry, dict):
            raise ManifestError(f"note {rel!r} is not an object")
        notes[rel] = NoteEntry(
            hash=_str(entry, "hash"),
            source_commit=_str(entry, "sourceCommit"),
            synced_at=_str(entry, "syncedAt"),
        )
    counts = data.get("counts", {})
    if not isinstance(counts, dict):
        raise ManifestError("field 'counts' must be an object")
    return Manifest(
        release=_str(data, "release"),
        branch=_str(data, "branch"),
        repo=_str(data, "repo"),
        commit=_str(data, "commit"),
        synced_at=_str(data, "syncedAt"),
        checked_at=_str(data, "checkedAt"),
        notes=notes,
        skipped_empty=_str_list(data, "skippedEmpty"),
        skipped_unreadable=_str_list(data, "skippedUnreadable"),
        excluded=_int(counts, "excluded"),
        links_converted=_int(counts, "linksConverted"),
        links_left=_int(counts, "linksLeft"),
    )


def load_manifest(path: Path) -> Manifest | None:
    """Return the manifest at `path`, None if there is none, or raise ManifestError."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise ManifestError(f"cannot read {path} ({exc.__class__.__name__})") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ManifestError(f"{path} is not valid JSON (line {exc.lineno})") from None
    try:
        return from_json(data)
    except ManifestError as exc:
        raise ManifestError(f"{path}: {exc}") from None


def write_manifest(path: Path, manifest: Manifest) -> None:
    """Write the manifest atomically (temp file + rename)."""
    text = json.dumps(manifest.to_json(), indent=2, ensure_ascii=False) + "\n"
    write_atomic(path, text.encode("utf-8"))
