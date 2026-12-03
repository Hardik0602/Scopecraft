"""File-system locations and path helpers.

All default locations live here, so nothing else hardcodes `~/.scopecraft`.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from scopecraft.util import childenv

#: Environment variable that overrides the global config file location.
CONFIG_ENV_VAR = "SCOPECRAFT_CONFIG"

#: Folder (inside a user project) that holds the project settings.
PROJECT_DIR_NAME = ".scopecraft"

#: Project settings file inside PROJECT_DIR_NAME.
PROJECT_FILE_NAME = "project.json"

#: Seconds to wait for `git` when asking whether a path is inside a working tree.
GIT_TIMEOUT_SECONDS = 5

#: File suffix of a search index; one index per release in `search.indexPath`.
INDEX_FILE_SUFFIX = ".sqlite"


def expand(path: str | os.PathLike[str]) -> Path:
    """Expand `~` and return an absolute path.

    Environment variables are NOT expanded: a path written as `$GROQ_API_KEY` must
    not turn a key into a path that error messages then print. Symlinks are not
    resolved, so messages show the path the user wrote.
    """
    return Path(os.fspath(path)).expanduser().absolute()


def scopecraft_home() -> Path:
    """Return `~/.scopecraft`, the folder for global config and local data."""
    return expand("~/.scopecraft")


def global_config_path() -> Path:
    """Return the global config file, honouring SCOPECRAFT_CONFIG."""
    override = os.environ.get(CONFIG_ENV_VAR, "").strip()
    if override:
        return expand(override)
    return scopecraft_home() / "config.yaml"


def registry_path() -> Path:
    """Return the project registry file (`projectId -> project path`)."""
    return scopecraft_home() / "projects.json"


def is_global_folder(project_dir: str | os.PathLike[str]) -> bool:
    """True when `project_dir`'s `.scopecraft` folder is the global one (`~/.scopecraft`).

    The home folder holds Scopecraft's global settings there, so it is never a
    project: doctor skips it and `init` refuses it (M9; doctor run in the home folder
    used to report a failed project and suggest `scopecraft init` there).
    """
    try:
        return (expand(project_dir) / PROJECT_DIR_NAME).resolve() == scopecraft_home().resolve()
    except OSError:
        return False


def project_file(project_dir: str | os.PathLike[str]) -> Path:
    """Return `<project_dir>/.scopecraft/project.json`."""
    return expand(project_dir) / PROJECT_DIR_NAME / PROJECT_FILE_NAME


def index_file(index_dir: str | os.PathLike[str], release: str) -> Path:
    """Return the search index file for `release`: `<index_dir>/<release>.sqlite`.

    `release` must already be a validated release name (no '/' or '..').
    """
    return expand(index_dir) / f"{release}{INDEX_FILE_SUFFIX}"


def is_within(path: str | os.PathLike[str], root: str | os.PathLike[str]) -> bool:
    """Return True if `path` is `root` or inside it, after resolving symlinks."""
    resolved = expand(path).resolve()
    resolved_root = expand(root).resolve()
    return resolved == resolved_root or resolved_root in resolved.parents


def git_work_tree(path: str | os.PathLike[str]) -> Path | None:
    """Return the git working tree that contains `path`, or None.

    The path does not need to exist; the nearest existing parent folder is
    checked. Returns None when git is missing or the folder is not in a repo.
    """
    git = shutil.which("git")
    if git is None:
        return None
    folder = expand(path)
    while not folder.is_dir():
        if folder.parent == folder:
            return None
        folder = folder.parent
    try:
        result = subprocess.run(
            # The folder's repo config must not start a program here (threat review F1).
            [git, *childenv.PROJECT_GIT_OPTIONS, "-C", str(folder), "rev-parse", "--show-toplevel"],
            env=childenv.child_env(),
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    top = result.stdout.strip()
    return Path(top) if top else None
