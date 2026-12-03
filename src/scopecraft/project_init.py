"""What `scopecraft init` does, without the questions (guide 7.8).

`initialize()` takes the user's answers and:

1. writes `.scopecraft/project.json` (a new random `projectId` and `createdAt` for a new
   project; both kept on a rerun), after checking the mind map location;
2. writes `.scopecraft/.gitignore` (`*`) if absent, so settings, state and the redaction
   map are not committed by accident;
3. registers `projectId -> folder` in `~/.scopecraft/projects.json`;
4. creates the state file and the mind map;
5. writes `opencode.json` and copies `AGENTS.md` only when they are absent and the
   caller asked for it; an existing file is never changed.

Anything that goes wrong before a file is written raises InitError and writes nothing.
"""

from __future__ import annotations

import json
import secrets
import string
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from importlib import resources
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from scopecraft.config.loader import (
    effective_config,
    effective_release,
    load_project,
    problems_from_validation,
)
from scopecraft.config.models import GlobalConfig, ProjectConfig
from scopecraft.config.registry import RegistryError, load_registry, register
from scopecraft.opencode_config import (
    OPENCODE_FILE_NAME,
    build_opencode_config,
    render_opencode_config,
)
from scopecraft.state.mindmap.location import (
    MindmapLocationError,
    check_map_path,
    cloud_sync_reason,
    default_map_path,
)
from scopecraft.state.mindmap.writer import MindmapError, MindmapResult, update_mindmap
from scopecraft.state.store import StateError, StateStore
from scopecraft.util import paths
from scopecraft.util.fsutil import write_atomic
from scopecraft.util.timeutil import utc_now

AGENTS_FILE_NAME = "AGENTS.md"
GITIGNORE_TEXT = (
    "# Written by `scopecraft init`: project settings, state and the redaction map\n"
    "# stay out of git. Commit them only to a private repo, and only if the client allows it.\n"
    "*\n"
)
_ID_ALPHABET = string.ascii_lowercase + string.digits
_ID_LENGTH = 8

#: opencode.json and AGENTS.md hold no secrets and are ordinary project files.
SHARED_FILE_MODE = 0o644

FileAction = Literal["written", "exists", "skipped"]


class InitError(Exception):
    """`scopecraft init` cannot continue; the message says why and how to fix it."""


@dataclass(frozen=True)
class Answers:
    """The project settings the user chooses."""

    project_name: str
    is_confidential: bool = True
    allow_cloud: bool = False
    app_scope: str = ""
    sn_release: str | None = None
    target_module: str = ""


@dataclass
class InitResult:
    project: ProjectConfig
    root: Path
    created: bool
    map: MindmapResult
    opencode: FileAction
    opencode_text: str
    agents: FileAction
    gitignore_written: bool
    warnings: list[str] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)


def new_project_id(token: Callable[[int], str] | None = None) -> str:
    """A random id such as `p-7k3mx9qa`. Never derived from the project name, which may
    be a client name (the id appears in URLs, logs and notifications)."""
    pick = token or (lambda n: "".join(secrets.choice(_ID_ALPHABET) for _ in range(n)))
    return f"p-{pick(_ID_LENGTH)}"


def agents_template() -> str:
    """The `templates/AGENTS.md` product file: packaged in a wheel, or the source checkout."""
    packaged = resources.files("scopecraft").joinpath("templates", AGENTS_FILE_NAME)
    if packaged.is_file():
        return packaged.read_text(encoding="utf-8")
    source = Path(__file__).resolve().parents[2] / "templates" / AGENTS_FILE_NAME
    try:
        return source.read_text(encoding="utf-8")
    except OSError:
        raise InitError(
            f"the {AGENTS_FILE_NAME} template is missing from this installation"
        ) from None


def default_mcp_command() -> list[str]:
    """How OpenCode should start scopecraft: the running interpreter, absolute, so it
    works whether or not `scopecraft` is on the PATH OpenCode sees."""
    return [str(Path(sys.executable).absolute()), "-m", "scopecraft"]


def existing_project(root: Path) -> ProjectConfig | None:
    """The project's current settings, None when it has no `project.json`.

    An unreadable or invalid file stops `init`: rewriting it would lose what the
    user wrote, and a new id would orphan the project's state.
    """
    source = paths.project_file(root)
    if not source.exists():
        return None
    context = load_project(root)
    if context.config is None:
        details = "; ".join(p.format() for p in context.problems) or context.reason
        raise InitError(
            f"{source} exists but is not valid ({details}); fix it, or move it away to set "
            "the project up again"
        )
    return context.config


def _project_config(
    answers: Answers, previous: ProjectConfig | None, project_id: str, now: datetime, map_path: Path
) -> ProjectConfig:
    data: dict[str, object] = {}
    if previous is not None:
        data = previous.model_dump(by_alias=True)
    data.update(
        {
            "projectId": project_id,
            "projectName": answers.project_name,
            "isConfidential": answers.is_confidential,
            "allowCloud": answers.allow_cloud,
            "appScope": answers.app_scope,
            "snRelease": answers.sn_release or None,
            "targetModule": answers.target_module,
            "projectMindMapPath": str(map_path),
            "createdAt": previous.created_at if previous and previous.created_at else now,
        }
    )
    try:
        return ProjectConfig.model_validate(data)
    except ValidationError as exc:
        problems = problems_from_validation(exc, ProjectConfig)
        raise InitError("; ".join(p.format() for p in problems)) from None


def _pick_id(previous: ProjectConfig | None, root: Path, token: Callable[[int], str] | None) -> str:
    try:
        registered = load_registry()
    except RegistryError as exc:
        raise InitError(f"{exc}; fix or remove it, then rerun `scopecraft init`") from None
    if previous is not None:
        current = registered.get(previous.project_id)
        if current is not None and current != root and current.is_dir():
            raise InitError(
                f"project id {previous.project_id} is already registered for {current}; this "
                "folder looks like a copy of that project. Move .scopecraft/project.json away "
                "here to set this folder up as a new project"
            )
        return previous.project_id
    for _ in range(20):
        candidate = new_project_id(token)
        if candidate not in registered:
            return candidate
    raise InitError("could not pick an unused project id; try again")


def _check_map_not_shared(config: GlobalConfig, project_id: str, map_path: Path) -> None:
    """Refuse a map path another registered project already uses (same project name)."""
    try:
        registered = load_registry()
    except RegistryError:
        return  # reported by _pick_id
    for other_id, location in sorted(registered.items()):
        if other_id == project_id:
            continue
        other = effective_config(config, load_project(location))
        if other.project.identified and other.mindmap_path == map_path:
            raise InitError(
                f"project {other_id} at {location} already uses the mind map {map_path}; "
                "choose another project name"
            )


def _write_text(path: Path, text: str, what: str, *, mode: int | None = None) -> None:
    """Write atomically (mode 0600 from the temp file, or `mode` for shareable files)."""
    try:
        write_atomic(path, text.encode("utf-8"))
        if mode is not None:
            path.chmod(mode)
    except OSError as exc:
        raise InitError(f"cannot write {what} {path} ({exc.__class__.__name__})") from None


def initialize(
    config: GlobalConfig,
    project_dir: str | Path,
    answers: Answers,
    *,
    write_opencode: bool,
    copy_agents: bool,
    mcp_command: list[str] | None = None,
    clock: Callable[[], datetime] = utc_now,
    id_token: Callable[[int], str] | None = None,
) -> InitResult:
    root = paths.expand(project_dir)
    if not root.is_dir():
        raise InitError(f"project folder {root} does not exist")
    if paths.is_global_folder(root):
        raise InitError(
            f"{root} is your home folder: its .scopecraft folder holds Scopecraft's global "
            "settings, so it cannot also be a project; run `scopecraft init` in a project "
            "folder (for example ~/acme-widgets)"
        )
    previous = existing_project(root)
    project_id = _pick_id(previous, root, id_token)

    map_path = default_map_path(config, answers.project_name)
    project = _project_config(answers, previous, project_id, clock(), map_path)
    try:
        check_map_path(config, map_path)
    except MindmapLocationError as exc:
        raise InitError(f"{exc}; change mindmap.outputDir in the global config") from None
    _check_map_not_shared(config, project_id, map_path)

    notices: list[str] = []
    warnings: list[str] = []
    if previous is not None and previous.project_mind_map_path:
        old = Path(previous.project_mind_map_path)
        if old != map_path and old.exists():
            notices.append(f"the old mind map {old} was left in place; delete it if not needed")

    # 1. project.json (validated above; written atomically).
    scopecraft_dir = paths.project_file(root).parent
    text = json.dumps(project.model_dump(by_alias=True, mode="json"), indent=2) + "\n"
    _write_text(paths.project_file(root), text, "project settings")

    # 2. .scopecraft/.gitignore
    gitignore = scopecraft_dir / ".gitignore"
    gitignore_written = not gitignore.exists()
    if gitignore_written:
        _write_text(gitignore, GITIGNORE_TEXT, "git-ignore file")

    # 3. registry (a moved project replaces its old, missing path)
    try:
        register(project_id, root, replace=True)
    except RegistryError as exc:
        raise InitError(str(exc)) from None

    # 4. state and mind map
    effective = effective_config(config, load_project(root))
    if effective.state_path is None:  # pragma: no cover - the file was just written
        raise InitError(f"{paths.project_file(root)} could not be read back")
    try:
        StateStore(effective.state_path).create()
        map_result = update_mindmap(effective)
    except (StateError, MindmapError) as exc:
        raise InitError(str(exc)) from None

    if project.is_confidential:
        reason = cloud_sync_reason(map_result.path)
        if reason:
            warnings.append(
                f"this confidential project's mind map {map_result.path} may be cloud-synced "
                f"({reason}); set mindmap.outputDir to a folder that is not synced"
            )
    release = effective_release(config, effective.project)
    if not paths.index_file(config.search.index_path, release).exists():
        hint = (
            "run `scopecraft vault sync`"
            if release == config.instance.release
            else f"`vault sync` builds only instance.release ({config.instance.release})"
        )
        notices.append(f"there is no search index for release {release} yet; {hint}")

    # 5. opencode.json and AGENTS.md: only when absent.
    opencode_path = root / OPENCODE_FILE_NAME
    opencode_text = render_opencode_config(
        build_opencode_config(config, project_id, root, mcp_command or default_mcp_command())
    )
    opencode: FileAction = "exists" if opencode_path.exists() else "skipped"
    if opencode == "skipped" and write_opencode:
        _write_text(opencode_path, opencode_text, "OpenCode config", mode=SHARED_FILE_MODE)
        opencode = "written"
    agents_path = root / AGENTS_FILE_NAME
    agents: FileAction = "exists" if agents_path.exists() else "skipped"
    if agents == "skipped" and copy_agents:
        _write_text(agents_path, agents_template(), "instruction file", mode=SHARED_FILE_MODE)
        agents = "written"

    return InitResult(
        project=project,
        root=root,
        created=previous is None,
        map=map_result,
        opencode=opencode,
        opencode_text=opencode_text,
        agents=agents,
        gitignore_written=gitignore_written,
        warnings=warnings,
        notices=notices,
    )
