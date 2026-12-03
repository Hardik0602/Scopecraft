"""Project registry: `projectId -> absolute project path` (guide 6a).

Stored in `~/.scopecraft/projects.json` as
`{"version": 1, "projects": {"<projectId>": "<absolute path>"}}`.

The proxy uses `resolve_project()` for every request. Anything that goes wrong
(unknown id, corrupt registry, missing folder, invalid or mismatched
`project.json`) gives an unidentified, confidential, cloud-blocked project.
"""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from scopecraft.config.loader import ProjectContext, load_project
from scopecraft.config.models import ProjectConfig, is_project_id
from scopecraft.util import paths
from scopecraft.util.fsutil import read_small_file

REGISTRY_VERSION = 1
_FILE_MODE = 0o600
_DIR_MODE = 0o700
#: How long `register` waits for another `scopecraft init` to finish writing the registry.
LOCK_TIMEOUT_SECONDS = 10.0
_LOCK_POLL_SECONDS = 0.05


class RegistryError(Exception):
    """The registry file cannot be read or written, or a request conflicts with it."""


def load_registry(registry: Path | None = None) -> dict[str, Path]:
    """Return the registered projects. A missing file is an empty registry."""
    source = registry if registry is not None else paths.registry_path()
    try:
        text = read_small_file(source).decode("utf-8")  # never blocks (M9 review 3)
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as exc:
        raise RegistryError(f"cannot read {source} ({exc.__class__.__name__})") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RegistryError(f"{source} is not valid JSON (line {exc.lineno})") from None
    if (
        not isinstance(data, dict)
        or data.get("version") != REGISTRY_VERSION
        or not isinstance(data.get("projects"), dict)
    ):
        raise RegistryError(
            f'{source} has an unexpected format; expected {{"version": {REGISTRY_VERSION}, '
            '"projects": {...}}'
        )
    projects: dict[str, Path] = {}
    for project_id, location in data["projects"].items():
        if not isinstance(location, str) or not Path(location).is_absolute():
            raise RegistryError(f"{source}: entry {project_id!r} must be an absolute path")
        projects[project_id] = Path(location)
    return projects


def register(
    project_id: str,
    project_dir: str | os.PathLike[str],
    *,
    registry: Path | None = None,
    replace: bool = False,
) -> None:
    """Add or update `project_id -> project_dir`.

    Refuses to point an existing id at a different folder unless `replace`
    is True (used when the user moved a project).
    """
    ProjectConfig.model_validate(
        {"projectId": project_id, "projectName": "registry-check"}
    )  # raises ValidationError for a malformed id
    target = registry if registry is not None else paths.registry_path()
    location = paths.expand(project_dir)
    with _locked(target):  # two `init` runs at once must not lose an entry
        projects = load_registry(target)
        current = projects.get(project_id)
        if current == location:
            return
        if current is not None and not replace:
            raise RegistryError(
                f"project id {project_id!r} is already registered for {current}; "
                "rerun with replace if the project moved"
            )
        projects[project_id] = location
        _write_atomic(target, projects)


@contextmanager
def _locked(target: Path) -> Iterator[None]:
    """Hold an exclusive lock on `<registry>.lock` while the registry is read and rewritten."""
    lock_path = target.with_name(target.name + ".lock")
    try:
        lock_path.parent.mkdir(mode=_DIR_MODE, parents=True, exist_ok=True)
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, _FILE_MODE)
    except OSError as exc:
        raise RegistryError(f"cannot lock {target} ({exc.__class__.__name__})") from None
    try:
        deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise RegistryError(
                        f"{target} has been locked by another command for more than "
                        f"{LOCK_TIMEOUT_SECONDS:g} s; try again"
                    ) from None
                time.sleep(_LOCK_POLL_SECONDS)
        yield
    finally:
        os.close(fd)


def stale_entries(registry: Path | None = None) -> list[tuple[str, Path]]:
    """Return registered projects whose folder no longer exists."""
    return [
        (project_id, location)
        for project_id, location in sorted(load_registry(registry).items())
        if not location.is_dir()
    ]


def resolve_project(project_id: str | None, *, registry: Path | None = None) -> ProjectContext:
    """Find and load a project by id; never raises (fail closed)."""
    if not project_id:
        return ProjectContext.unidentified("request has no project id", code="no_project_id")
    if not is_project_id(project_id):
        # Checked before the registry so a malformed id never reaches a lookup.
        return ProjectContext.unidentified(
            "project id has the wrong shape", code="invalid_project_id"
        )
    try:
        projects = load_registry(registry)
    except RegistryError as exc:
        return ProjectContext.unidentified(
            f"project registry unusable: {exc}", code="registry_unusable"
        )
    location = projects.get(project_id)
    if location is None:
        return ProjectContext.unidentified(
            f"unknown project id {project_id!r}", code="unknown_project"
        )
    context = load_project(location)
    if not context.identified or context.config is None:
        return context
    if context.config.project_id != project_id:
        return ProjectContext.unidentified(
            f"{paths.project_file(location)} has projectId "
            f"{context.config.project_id!r}, but the registry maps {project_id!r} there",
            location,
            code="project_id_mismatch",
        )
    return context


def _write_atomic(target: Path, projects: dict[str, Path]) -> None:
    """Write the registry via a temp file + rename, with mode 0600."""
    data = {
        "version": REGISTRY_VERSION,
        "projects": {pid: str(loc) for pid, loc in sorted(projects.items())},
    }
    try:
        target.parent.mkdir(mode=_DIR_MODE, parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".projects.", suffix=".tmp", dir=target.parent)
    except OSError as exc:
        raise RegistryError(f"cannot write {target} ({exc.__class__.__name__})") from None
    tmp = Path(tmp_name)
    try:
        os.fchmod(fd, _FILE_MODE)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        tmp.replace(target)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise RegistryError(f"cannot write {target} ({exc.__class__.__name__})") from None
