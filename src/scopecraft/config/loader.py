"""Find, parse, validate and merge configuration.

* `load_global()` reads the global YAML file. Any problem raises `ConfigError`
  with the file, the field path and a fix hint; callers stop.
* `load_project()` reads a project's `project.json`. It never raises for a bad
  file: anything missing or invalid gives a `ProjectContext` that is
  confidential with cloud blocked, plus the reason (fail closed).
* `effective_config()` applies the merge rules.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from pydantic import BaseModel, ValidationError

from scopecraft.config.models import (
    ALLOW_NON_LOOPBACK,
    GlobalConfig,
    ProjectConfig,
    find_literal_secrets,
)
from scopecraft.util import childenv, paths
from scopecraft.util.fsutil import read_small_file

#: File name of the committed template, used in fix hints.
EXAMPLE_CONFIG_NAME = "config.example.yaml"

#: File name of a mind map inside `<base>/projects/<projectName>/`.
MINDMAP_FILE_NAME = "mindmap.canvas"


@dataclass(frozen=True)
class Problem:
    """One config problem: where it is, what is wrong, how to fix it."""

    field: str
    message: str
    hint: str = ""

    def format(self, hint_indent: str = "    ") -> str:
        """One line for the problem, plus an indented `fix:` line if there is a hint."""
        text = f"{self.field}: {self.message}" if self.field else self.message
        return f"{text}\n{hint_indent}fix: {self.hint}" if self.hint else text


class ConfigError(Exception):
    """A config file could not be used. `str()` gives a ready-to-print message."""

    def __init__(self, source: Path, problems: list[Problem]) -> None:
        self.source = source
        self.problems = problems
        super().__init__(self.format())

    def format(self) -> str:
        lines = [f"Invalid config: {self.source}"]
        lines += [f"  - {problem.format()}" for problem in self.problems]
        return "\n".join(lines)


# --- global config -------------------------------------------------------------


def load_global(path: Path | None = None, *, allow_non_loopback: bool = False) -> GlobalConfig:
    """Load and validate the global config file.

    `path` defaults to SCOPECRAFT_CONFIG or `~/.scopecraft/config.yaml`.
    """
    source = path if path is not None else paths.global_config_path()
    try:
        text = read_small_file(source).decode("utf-8")
    except FileNotFoundError:
        raise ConfigError(
            source,
            [
                Problem(
                    "",
                    "file not found",
                    f"run `scopecraft setup` (or copy {EXAMPLE_CONFIG_NAME} to {source} "
                    f"and edit it), or point {paths.CONFIG_ENV_VAR} at your config file",
                )
            ],
        ) from None
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(
            source, [Problem("", f"cannot read file ({exc.__class__.__name__})", "")]
        ) from None
    return parse_global(text, source, allow_non_loopback=allow_non_loopback)


def parse_global(text: str, source: Path, *, allow_non_loopback: bool = False) -> GlobalConfig:
    """Validate global config YAML text. `source` is used only in messages."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        where = ""
        mark = getattr(exc, "problem_mark", None)
        if mark is not None:
            where = f" at line {mark.line + 1}, column {mark.column + 1}"
        problem = getattr(exc, "problem", None) or "syntax error"
        raise ConfigError(
            source,
            [Problem("", f"YAML {problem}{where}", "check indentation and quoting there")],
        ) from None
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ConfigError(
            source,
            [Problem("", "top level must be a mapping of sections (instance:, docs:, ...)", "")],
        )

    # Check for pasted keys first, so the value is never echoed by later errors.
    secrets = find_literal_secrets(data)
    if secrets:
        raise ConfigError(
            source,
            [
                Problem(
                    field_path,
                    f"looks like a literal secret ({kind}); config files must not hold keys",
                    "remove it; put the key in the environment variable named by "
                    "cloud.apiKeyEnv (or the Keychain), and rotate the key if this "
                    "file was shared or committed",
                )
                for field_path, kind in secrets
            ],
        )

    try:
        config = GlobalConfig.model_validate(data, context={ALLOW_NON_LOOPBACK: allow_non_loopback})
    except ValidationError as exc:
        problems = problems_from_validation(
            exc, GlobalConfig, f"see {EXAMPLE_CONFIG_NAME} for the expected value"
        )
        raise ConfigError(source, problems) from None
    # No program Scopecraft starts (git, opencode, osascript) may inherit the cloud key.
    childenv.hide_variable(config.cloud.api_key_env)
    return config


def problems_from_validation(
    exc: ValidationError, model: type[BaseModel], type_hint: str = ""
) -> list[Problem]:
    """Turn pydantic errors into Problems with field paths and hints.

    `type_hint` is the fix shown for a wrong type or value. String inputs are
    never echoed: they could be a secret in the wrong field.
    """
    problems: list[Problem] = []
    for err in exc.errors(include_url=False):
        loc = [str(part) for part in err["loc"]]
        field_path = _dotted(loc)
        kind = err["type"]
        message = str(err["msg"]).removeprefix("Value error, ")
        hint = ""
        if kind == "extra_forbidden":
            message = "unknown key"
            valid = _valid_keys(model, loc[:-1])
            hint = "remove it or fix the spelling" + (
                f"; valid keys here: {', '.join(valid)}" if valid else ""
            )
        elif kind == "missing":
            message = "required key is missing"
            hint = "add it"
        elif kind.endswith("_type") or kind in {"literal_error", "bool_parsing", "int_parsing"}:
            got = err.get("input")
            if isinstance(got, bool | int | float) or got is None:
                message = f"{message} (got {got!r})"
            elif not isinstance(got, str):
                message = f"{message} (got {type(got).__name__})"
            hint = type_hint
        problems.append(Problem(field_path, message, hint))
    return problems


def _dotted(loc: list[str]) -> str:
    out = ""
    for part in loc:
        if part.isdigit():
            out += f"[{part}]"
        else:
            out += f".{part}" if out else part
    return out


def _valid_keys(model: type[BaseModel], loc: list[str]) -> list[str]:
    """Return the camelCase keys allowed at `loc` inside `model`, if known."""
    current: type[BaseModel] = model
    for part in loc:
        match = next(
            (f for name, f in current.model_fields.items() if part in {name, f.alias}), None
        )
        annotation = match.annotation if match is not None else None
        if not (isinstance(annotation, type) and issubclass(annotation, BaseModel)):
            return []
        current = annotation
    return [f.alias or name for name, f in current.model_fields.items()]


# --- project config ----------------------------------------------------------------


#: Why a project could not be identified, as short codes that are safe to log.
#: Every code is also in the logger's `reason` vocabulary (util/logging.py).
REASON_CODES = frozenset(
    {
        "no_project_id",  # the request named no project
        "invalid_project_id",  # the id does not have the projectId shape
        "registry_unusable",  # ~/.scopecraft/projects.json cannot be read
        "unknown_project",  # the id is not in the registry
        "project_missing",  # the folder or its project.json is gone
        "project_invalid",  # project.json cannot be read or is invalid
        "project_id_mismatch",  # project.json names another projectId
    }
)


@dataclass(frozen=True)
class ProjectContext:
    """A project as seen by scopecraft.

    `identified` is True only when `project.json` was found and valid (and, when
    resolved by id, matched the registry). Otherwise the project is treated as
    confidential with cloud blocked, and `reason` says why.
    """

    root: Path | None
    config: ProjectConfig | None
    reason: str = ""
    problems: tuple[Problem, ...] = ()
    # Short code for `reason` that is safe to log (no paths or ids); see REASON_CODES.
    code: str = ""

    @property
    def identified(self) -> bool:
        return self.config is not None and not self.reason

    @property
    def project_id(self) -> str | None:
        return self.config.project_id if self.identified and self.config else None

    @property
    def is_confidential(self) -> bool:
        if self.identified and self.config is not None:
            return self.config.is_confidential
        return True

    @property
    def allow_cloud(self) -> bool:
        if self.identified and self.config is not None:
            return self.config.allow_cloud
        return False

    @classmethod
    def unidentified(
        cls,
        reason: str,
        root: Path | None = None,
        problems: tuple[Problem, ...] = (),
        *,
        code: str,
    ) -> ProjectContext:
        if code not in REASON_CODES:
            raise ValueError(f"unknown project reason code {code!r}")
        return cls(root=root, config=None, reason=reason, problems=problems, code=code)


def load_project(project_dir: str | os.PathLike[str]) -> ProjectContext:
    """Load `<project_dir>/.scopecraft/project.json`; never raises for a bad file."""
    root = paths.expand(project_dir)
    source = paths.project_file(root)
    if not root.is_dir():
        return ProjectContext.unidentified(
            f"project folder {root} does not exist", root, code="project_missing"
        )
    try:
        # Never blocks: the agent can put a FIFO where project.json was.
        text = read_small_file(source).decode("utf-8")
    except FileNotFoundError:
        return ProjectContext.unidentified(f"{source} not found", root, code="project_missing")
    except (OSError, UnicodeDecodeError) as exc:
        return ProjectContext.unidentified(
            f"cannot read {source} ({exc.__class__.__name__})", root, code="project_invalid"
        )
    try:
        config = ProjectConfig.model_validate_json(text)
    except ValidationError as exc:
        problems = tuple(problems_from_validation(exc, ProjectConfig))
        if any(err["type"] == "json_invalid" for err in exc.errors()):
            problems = (Problem("", "not valid JSON", "check the file's syntax"),)
        return ProjectContext.unidentified(
            f"{source} is invalid", root, problems, code="project_invalid"
        )
    return ProjectContext(root=root, config=config)


# --- merge -----------------------------------------------------------------------


@dataclass(frozen=True)
class EffectiveConfig:
    """Global config merged with one project, with every path resolved."""

    global_config: GlobalConfig
    project: ProjectContext
    release: str
    vault_path: Path
    clone_path: Path
    custom_path: Path
    redaction_profile: Path
    redaction_map: Path | None
    state_path: Path | None
    mindmap_path: Path | None
    cloud_allowed: bool
    cloud_block_reason: str
    # Cloud models this project may use, in the order the proxy tries them.
    cloud_models: tuple[str, ...] = ()
    warnings: list[str] = field(default_factory=list)

    @property
    def is_confidential(self) -> bool:
        return self.project.is_confidential


def effective_release(global_config: GlobalConfig, project: ProjectContext) -> str:
    """The project's `snRelease`, or `instance.release` when it is null or unidentified."""
    if project.identified and project.config is not None and project.config.sn_release:
        return project.config.sn_release
    return global_config.instance.release


def effective_config(global_config: GlobalConfig, project: ProjectContext) -> EffectiveConfig:
    """Merge global and project settings (project wins; nulls inherit)."""
    vault_path = paths.expand(global_config.docs.vault_path)
    project_cfg = project.config if project.identified else None

    release = effective_release(global_config, project)

    profile_setting = global_config.redaction.default_profile
    if project_cfg is not None and project_cfg.redaction_profile_path is not None:
        profile_setting = project_cfg.redaction_profile_path
    redaction_profile = _resolve(profile_setting, project.root if project_cfg else None)

    redaction_map = state_path = mindmap_path = None
    if project_cfg is not None and project.root is not None:
        redaction_map = _resolve(project_cfg.redaction_map_path, project.root)
        state_path = _resolve(project_cfg.project_state_path, project.root)
        if project_cfg.project_mind_map_path:
            mindmap_path = _resolve(project_cfg.project_mind_map_path, project.root)
        else:
            base = global_config.mindmap.output_dir or global_config.docs.vault_path
            mindmap_path = (
                paths.expand(base) / "projects" / project_cfg.project_name / MINDMAP_FILE_NAME
            )

    cloud_allowed, reason = _cloud_decision(global_config, project)

    warnings: list[str] = []
    repo = paths.git_work_tree(redaction_profile)
    if repo is not None:
        warnings.append(
            f"redaction profile {redaction_profile} is inside the git working tree {repo}; "
            "it holds company terms, so keep it outside any repository "
            "(default: ~/.scopecraft/redaction/default.yaml)"
        )

    return EffectiveConfig(
        global_config=global_config,
        project=project,
        release=release,
        vault_path=vault_path,
        clone_path=paths.expand(global_config.docs.clone_path),
        custom_path=vault_path / global_config.docs.custom_dir,
        redaction_profile=redaction_profile,
        redaction_map=redaction_map,
        state_path=state_path,
        mindmap_path=mindmap_path,
        cloud_allowed=cloud_allowed,
        cloud_block_reason=reason,
        cloud_models=cloud_models(global_config, project),
        warnings=warnings,
    )


def cloud_models(global_config: GlobalConfig, project: ProjectContext) -> tuple[str, ...]:
    """The cloud models this project may use, in the order the proxy tries them.

    An empty `allowedCloudModels` allows `cloud.model` and `cloud.fallbackModels`;
    a non-empty list narrows them (its own order is ignored, the config's order
    is kept). An unidentified project may use none.
    """
    if not project.identified or project.config is None:
        return ()
    configured = global_config.cloud.models
    allowed = project.config.allowed_cloud_models
    if not allowed:
        return configured
    return tuple(name for name in configured if name in allowed)


def _cloud_decision(global_config: GlobalConfig, project: ProjectContext) -> tuple[bool, str]:
    """Cloud is allowed only if cloud.enabled AND allowCloud AND the project is identified,
    and at least one configured cloud model is in the project's `allowedCloudModels`."""
    if not global_config.cloud.enabled:
        return False, "cloud.enabled is false"
    if not project.identified:
        return False, f"project not identified: {project.reason}"
    if not global_config.cloud.configured:
        return False, "no cloud provider set up (cloud.baseUrl and cloud.model)"
    if not project.allow_cloud:
        return False, "project.json has allowCloud: false"
    if not cloud_models(global_config, project):
        return False, (
            "none of cloud.model / cloud.fallbackModels is in project.json allowedCloudModels"
        )
    return True, ""


def _resolve(setting: str, base: Path | None) -> Path:
    """Expand `~`; resolve a relative path against `base` (the project root)."""
    expanded = Path(setting).expanduser()  # no $VAR expansion (see paths.expand)
    if not expanded.is_absolute() and base is not None:
        expanded = base / expanded
    return paths.expand(expanded)
