"""Where the vault sync reads and writes, and the guards that keep it there.

The sync owns exactly one folder per release, `<vaultPath>/<release>/`, plus its
own hidden staging folder. Everything else in the vault (the user's `custom/`
notes, `projects/` mind maps, `.obsidian/`, `mindmap.outputDir`) belongs to
someone else and is never written or deleted. Every path the sync touches goes
through `VaultLayout.note_path`, which rejects traversal and absolute paths.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from scopecraft.config.models import GlobalConfig
from scopecraft.util import paths

#: Folder inside the docs repo that holds the documentation.
SOURCE_ROOT = "markdown"

#: Repo-root file copied into the release folder.
LLMS_FILE_NAME = "llms.txt"

#: Note the sync writes into each release folder to explain who owns it.
README_FILE_NAME = "README.md"

#: Sync manifest inside each release folder (a dot-file, so Obsidian ignores it).
MANIFEST_FILE_NAME = ".sync-manifest.json"

#: Hidden folder in the vault where changed notes are written before they move into place.
STAGING_DIR_NAME = ".scopecraft-staging"

#: Vault folder for project mind maps (guide 7.7); never touched by the sync.
PROJECTS_DIR_NAME = "projects"

#: Obsidian's own settings folder; never touched by the sync.
OBSIDIAN_DIR_NAME = ".obsidian"

#: Lock file in `docs.clonePath` that stops two syncs running at once.
LOCK_FILE_NAME = ".scopecraft-sync.lock"


class VaultError(Exception):
    """An expected vault-sync failure. `str()` is a ready-to-print message."""


def safe_relpath(rel: str) -> PurePosixPath:
    """Validate a source-relative path and return it as a POSIX path.

    Rejects empty, absolute, Windows-style and traversal paths, so a crafted
    file name or a tampered manifest can never point outside the release folder.
    """
    if not rel or "\x00" in rel or "\\" in rel:
        raise VaultError(f"unsafe source path {rel!r}")
    path = PurePosixPath(rel)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in rel.split("/")):
        raise VaultError(f"unsafe source path {rel!r}: must be relative with no '.' or '..'")
    return path


def _overlaps(a: Path, b: Path) -> bool:
    """True if one path is the other or inside it (after resolving symlinks)."""
    return paths.is_within(a, b) or paths.is_within(b, a)


@dataclass(frozen=True)
class VaultLayout:
    """Every location one sync run uses, resolved from the global config."""

    repo: str
    release: str
    branch: str
    vault_path: Path
    clone_root: Path
    custom_dir: Path
    mindmap_output: Path | None

    @property
    def clone_dir(self) -> Path:
        """One shallow clone per branch: `<clonePath>/<branch>/`."""
        return self.clone_root / self.branch

    @property
    def release_dir(self) -> Path:
        return self.vault_path / self.release

    @property
    def staging_dir(self) -> Path:
        return self.vault_path / STAGING_DIR_NAME / self.release

    @property
    def manifest_path(self) -> Path:
        return self.release_dir / MANIFEST_FILE_NAME

    @property
    def lock_path(self) -> Path:
        return self.clone_root / LOCK_FILE_NAME

    @property
    def protected_dirs(self) -> list[Path]:
        """Folders the sync must never write to or delete from."""
        dirs = [
            self.custom_dir,
            self.vault_path / PROJECTS_DIR_NAME,
            self.vault_path / OBSIDIAN_DIR_NAME,
        ]
        if self.mindmap_output is not None:
            dirs.append(self.mindmap_output)
        return dirs

    def note_path(self, rel: str) -> Path:
        """Return `<release_dir>/<rel>` after checking `rel` is safe."""
        return self.release_dir / safe_relpath(rel)

    def staged_path(self, rel: str) -> Path:
        """Return `<staging_dir>/<rel>` after checking `rel` is safe."""
        return self.staging_dir / safe_relpath(rel)

    def check_inside_release(self, target: Path) -> None:
        """Refuse a target whose real location is outside the release folder.

        Catches a folder inside the release folder that was replaced by a
        symlink pointing elsewhere.
        """
        if not paths.is_within(target.parent, self.release_dir):
            raise VaultError(
                f"refusing to write {target}: it resolves outside {self.release_dir} "
                "(is a folder in the vault a symlink?)"
            )


def resolve_branch(config: GlobalConfig) -> str:
    """Branch for the configured release: `docs.branchMap[release]` or the release name."""
    release = config.instance.release
    return config.docs.branch_map.get(release, release)


def build_layout(config: GlobalConfig) -> VaultLayout:
    """Resolve the sync's paths and reject configs that would let it touch other data."""
    docs = config.docs
    release = config.instance.release
    vault_path = paths.expand(docs.vault_path)
    output_dir = config.mindmap.output_dir
    layout = VaultLayout(
        repo=docs.repo,
        release=release,
        branch=resolve_branch(config),
        vault_path=vault_path,
        clone_root=paths.expand(docs.clone_path),
        custom_dir=vault_path / docs.custom_dir,
        mindmap_output=paths.expand(output_dir) if output_dir else None,
    )
    reserved = {docs.custom_dir, PROJECTS_DIR_NAME, OBSIDIAN_DIR_NAME, STAGING_DIR_NAME}
    if release in reserved:
        raise VaultError(
            f"instance.release {release!r} clashes with a reserved vault folder "
            f"({', '.join(sorted(reserved))}); rename docs.customDir or check the release"
        )
    if _overlaps(layout.release_dir, layout.clone_root):
        raise VaultError(
            f"docs.clonePath ({layout.clone_root}) and the release folder "
            f"({layout.release_dir}) overlap; keep the git clone outside the vault"
        )
    if layout.mindmap_output is not None and _overlaps(layout.release_dir, layout.mindmap_output):
        raise VaultError(
            f"mindmap.outputDir ({layout.mindmap_output}) overlaps the release folder "
            f"({layout.release_dir}); the sync would overwrite mind maps"
        )
    return layout


# --- docs.exclude ----------------------------------------------------------------


def _segment_regex(segment: str) -> str:
    """Translate one path segment of a glob (`*`, `?`, `[...]`) to a regex."""
    out: list[str] = []
    i = 0
    while i < len(segment):
        char = segment[i]
        if char == "*":
            out.append("[^/]*")
        elif char == "?":
            out.append("[^/]")
        elif char == "[":
            end = segment.find("]", i + 2 if segment[i + 1 : i + 2] in {"!", "]"} else i + 1)
            if end == -1:
                out.append(re.escape(char))
            else:
                body = segment[i + 1 : end]
                if body.startswith("!"):
                    body = "^" + body[1:]
                elif body.startswith("^"):
                    body = "\\" + body
                out.append("[" + body.replace("\\", "\\\\") + "]")
                i = end
        else:
            out.append(re.escape(char))
        i += 1
    return "".join(out)


def glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Compile a `docs.exclude` glob into a regex matched against the whole path.

    `*` and `?` stay inside one folder; `**` as a whole segment matches any
    number of folders (including none). `better-together/**` therefore excludes
    every note under `better-together/`.
    """
    parts = pattern.split("/")
    out: list[str] = []
    for index, part in enumerate(parts):
        last = index == len(parts) - 1
        if part == "**":
            out.append(".*" if last else "(?:[^/]+/)*")
        else:
            out.append(_segment_regex(part) + ("" if last else "/"))
    return re.compile("".join(out))


class ExcludeMatcher:
    """Matches note paths (relative to the release folder) against `docs.exclude`."""

    def __init__(self, patterns: Iterable[str]) -> None:
        self.patterns = list(patterns)
        self._compiled = [glob_to_regex(p) for p in self.patterns]

    def matches(self, rel: str) -> bool:
        return any(regex.fullmatch(rel) for regex in self._compiled)


def is_real_dir(path: Path) -> bool:
    """True for an existing folder that is not a symlink."""
    return path.is_dir() and not path.is_symlink()
