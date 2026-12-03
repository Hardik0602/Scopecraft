"""Where a project's mind map may live, and whether that folder is cloud-synced.

Guard (guide 7.7 and the vault-sync safety rules): the map is written only to
`<map root>/projects/<...>.canvas`, where the map root is `mindmap.outputDir` or,
when that is blank, `docs.vaultPath`. A map root inside the docs vault (other than the
vault itself), the docs clone or the search index is refused, so an edited
`projectMindMapPath` or `outputDir` can never write into a release folder or `custom/`.

Cloud-sync check: best effort. It looks for well-known sync folder names in the path,
and, for a path under ~/Desktop or ~/Documents, asks Finder's settings whether iCloud's
"Desktop & Documents" sync is on for that folder (`FXICloudDriveDesktop` /
`FXICloudDriveDocuments` in `com.apple.finder`). An iCloud Drive folder named `Desktop`
is not enough: it can exist, empty, while the sync is off (user's Mac, M7).
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable, Iterable
from pathlib import Path

from scopecraft.config.models import GlobalConfig
from scopecraft.util import childenv, paths

PROJECTS_DIR = "projects"
MINDMAP_SUFFIX = ".canvas"

#: Path parts that mark a cloud-synced folder (compared case-insensitively; a part
#: equal to one of these or starting with it followed by a space, e.g. "OneDrive - Acme").
CLOUD_SYNC_MARKERS: tuple[str, ...] = (
    "Mobile Documents",
    "CloudStorage",
    "iCloud Drive",
    "iCloudDrive",
    "Dropbox",
    "Google Drive",
    "GoogleDrive",
    "OneDrive",
    "Box",
    "Box Sync",
    "pCloud Drive",
    "Nextcloud",
)

#: Finder settings that say whether iCloud syncs ~/Desktop and ~/Documents ("1" = on).
ICLOUD_FOLDER_SETTINGS = {"Desktop": "FXICloudDriveDesktop", "Documents": "FXICloudDriveDocuments"}
#: Seconds to wait for `defaults read`.
DEFAULTS_TIMEOUT_SECONDS = 3


def icloud_synced_folders() -> frozenset[str]:
    """Which of `Desktop` and `Documents` iCloud syncs, from Finder's settings.

    Any failure (not macOS, no `defaults` tool, setting never written) counts as not
    synced: this only decides whether to print a warning.
    """
    tool = shutil.which("defaults")
    if tool is None:
        return frozenset()
    synced = set()
    for folder, key in ICLOUD_FOLDER_SETTINGS.items():
        try:
            result = subprocess.run(
                [tool, "read", "com.apple.finder", key],
                env=childenv.child_env(),
                capture_output=True,
                text=True,
                timeout=DEFAULTS_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0 and result.stdout.strip() == "1":
            synced.add(folder)
    return frozenset(synced)


class MindmapLocationError(Exception):
    """The configured mind map location is not allowed."""


def _real(path: Path) -> Path:
    return Path(os.path.realpath(path))


def map_root(config: GlobalConfig) -> Path:
    """`mindmap.outputDir`, or `docs.vaultPath` when it is blank."""
    return paths.expand(config.mindmap.output_dir or config.docs.vault_path)


def same_vault_as_docs(config: GlobalConfig) -> bool:
    """True when maps sit in the docs vault, so canvas file nodes can open docs notes."""
    return _real(map_root(config)) == _real(paths.expand(config.docs.vault_path))


def default_map_path(config: GlobalConfig, project_name: str) -> Path:
    return map_root(config) / PROJECTS_DIR / project_name / f"mindmap{MINDMAP_SUFFIX}"


def check_map_path(config: GlobalConfig, target: Path) -> Path:
    """Return `target` if a mind map may be written there; else raise MindmapLocationError."""
    root = map_root(config)
    real_root = _real(root)
    vault = _real(paths.expand(config.docs.vault_path))
    for name, other in (
        ("docs.clonePath", paths.expand(config.docs.clone_path)),
        ("search.indexPath", paths.expand(config.search.index_path)),
    ):
        real_other = _real(other)
        if real_root == real_other or real_other in real_root.parents:
            raise MindmapLocationError(f"the mind map folder {root} is inside {name} ({other})")
    if real_root != vault and vault in real_root.parents:
        raise MindmapLocationError(
            f"mindmap.outputDir {root} is inside the docs vault {vault} (a release folder or "
            "custom/ belongs to the sync and the user); leave it blank to use "
            f"{vault}/{PROJECTS_DIR}, or choose a folder outside the vault"
        )
    projects = real_root / PROJECTS_DIR
    real_target = _real(target)
    if real_target.suffix != MINDMAP_SUFFIX or projects not in real_target.parents:
        raise MindmapLocationError(
            f"projectMindMapPath {target} must be a {MINDMAP_SUFFIX} file inside "
            f"{root / PROJECTS_DIR}; fix .scopecraft/project.json or rerun `scopecraft init`"
        )
    return target


def cloud_sync_reason(
    target: Path,
    home: Path | None = None,
    synced_folders: Callable[[], Iterable[str]] = icloud_synced_folders,
) -> str | None:
    """Why `target` looks cloud-synced (a short phrase), or None."""
    home = _real(home if home is not None else paths.expand("~"))
    real = _real(target)
    markers = [m.lower() for m in CLOUD_SYNC_MARKERS]
    for part in real.parts:
        low = part.lower()
        for marker in markers:
            if low == marker or low.startswith(marker + " "):
                return f"its path contains {part!r}"
    for folder in ICLOUD_FOLDER_SETTINGS:
        base = home / folder
        if (real == base or base in real.parents) and folder in set(synced_folders()):
            return f"~/{folder} is synced by iCloud (Desktop & Documents in iCloud Drive settings)"
    return None
