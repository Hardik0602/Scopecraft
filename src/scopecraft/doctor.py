"""`scopecraft doctor`: check the setup and print fixes.

Covers: Python version, global config, git, the local model server, the cloud
key variable (name only), the redaction profile, the current project, the
project registry (M1) and vault freshness (M2). Later milestones add proxy
status (M4), cloud model probes (M6) and the OpenCode provider check (M7/M8).

Doctor never reads the value of the cloud key variable; it only checks that a
variable with that name exists in the environment.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path

import httpx

from scopecraft.config.loader import ConfigError, effective_config, load_global, load_project
from scopecraft.config.models import GlobalConfig
from scopecraft.config.registry import RegistryError, load_registry, stale_entries
from scopecraft.util import paths
from scopecraft.vault.layout import VaultError, build_layout
from scopecraft.vault.manifest import ManifestError, load_manifest
from scopecraft.vault.sync import parse_iso_utc

#: Seconds to wait for the local model server to answer `GET /models`.
LOCAL_PROBE_TIMEOUT_SECONDS = 3.0

#: Oldest Python the package supports.
MIN_PYTHON = (3, 11)

#: Indent of the `fix:` line under a nested problem in doctor output.
NESTED_HINT_INDENT = " " * 11


class Status(Enum):
    OK = "OK"
    WARN = "WARN"
    FAIL = "FAIL"
    SKIP = "SKIP"


@dataclass(frozen=True)
class Check:
    name: str
    status: Status
    detail: str
    fix: str = ""

    def format(self) -> str:
        line = f"[{self.status.value:^4}] {self.name}: {self.detail}"
        if self.fix:
            line += f"\n       fix: {self.fix}"
        return line


def run_doctor(
    project_dir: Path,
    *,
    config_path: Path | None = None,
    http_client: httpx.Client | None = None,
) -> list[Check]:
    """Run every check and return the results in display order."""
    checks = [check_python()]
    config, config_check = check_config(config_path)
    checks.append(config_check)
    checks.append(check_git())
    if config is None:
        skipped = ("local model server", "cloud key", "vault", "redaction profile", "project")
        checks += [Check(name, Status.SKIP, "needs a valid global config") for name in skipped]
    else:
        checks.append(check_local_server(config, http_client))
        checks.append(check_cloud_key(config))
        checks.append(check_vault(config))
        checks += check_project_and_profile(config, project_dir)
    checks.append(check_registry())
    return checks


def check_python() -> Check:
    version = ".".join(str(part) for part in sys.version_info[:3])
    if sys.version_info[:2] < MIN_PYTHON:
        need = ".".join(str(part) for part in MIN_PYTHON)
        return Check("python", Status.FAIL, version, f"install Python {need} or newer")
    return Check("python", Status.OK, version)


def check_config(config_path: Path | None) -> tuple[GlobalConfig | None, Check]:
    source = config_path if config_path is not None else paths.global_config_path()
    try:
        config = load_global(source)
    except ConfigError as exc:
        detail = "\n".join(
            [f"{source} is not usable"]
            + [f"         - {p.format(NESTED_HINT_INDENT)}" for p in exc.problems]
        )
        return None, Check("global config", Status.FAIL, detail)
    return config, Check(
        "global config", Status.OK, f"{source} (release {config.instance.release})"
    )


def check_git() -> Check:
    git = shutil.which("git")
    if git is None:
        return Check(
            "git", Status.FAIL, "not found on PATH", "install git (xcode-select --install)"
        )
    try:
        result = subprocess.run(
            [git, "--version"], capture_output=True, text=True, timeout=5, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return Check("git", Status.FAIL, f"cannot run git ({exc.__class__.__name__})")
    return Check("git", Status.OK, result.stdout.strip() or git)


def new_http_client() -> httpx.Client:
    """HTTP client for local probes (tests replace this with a mock transport)."""
    return httpx.Client(timeout=LOCAL_PROBE_TIMEOUT_SECONDS)


def check_local_server(config: GlobalConfig, http_client: httpx.Client | None = None) -> Check:
    """Ask the OpenAI-compatible local server which models it serves."""
    name = "local model server"
    url = config.local.endpoint.rstrip("/") + "/models"
    model = config.local.model
    start_hint = (
        f"start LM Studio's local server at {config.local.endpoint} and load {model} "
        f"with a context length of at least {config.local.max_context_tokens}"
    )
    client = http_client or new_http_client()
    try:
        response = client.get(url)
    except httpx.HTTPError as exc:
        return Check(
            name, Status.WARN, f"{url} not reachable ({exc.__class__.__name__})", start_hint
        )
    finally:
        if http_client is None:
            client.close()
    if response.status_code != 200:
        return Check(name, Status.WARN, f"{url} returned HTTP {response.status_code}", start_hint)
    try:
        payload = response.json()
        served = [str(item["id"]) for item in payload["data"]]
    except (ValueError, KeyError, TypeError):
        return Check(
            name, Status.WARN, f"{url} did not return an OpenAI-style model list", start_hint
        )
    if model not in served:
        listed = ", ".join(served[:5]) or "none"
        return Check(
            name,
            Status.WARN,
            f"reachable, but {model} is not listed (served: {listed})",
            f"download and load {model} in LM Studio, or set local.model to a served model",
        )
    return Check(name, Status.OK, f"{url} serves {model}")


def check_cloud_key(config: GlobalConfig) -> Check:
    """Check that the key variable exists. Its value is never read."""
    name = "cloud key"
    variable = config.cloud.api_key_env
    if not config.cloud.enabled:
        return Check(name, Status.SKIP, "cloud.enabled is false")
    if variable in os.environ:
        return Check(name, Status.OK, f"${variable} is set in this shell (value not shown)")
    return Check(
        name,
        Status.WARN,
        f"${variable} is not set in this shell; the proxy cannot use the cloud from here",
        f"export {variable} only in the terminal that runs `scopecraft proxy start`, "
        "never in your shell profile",
    )


def check_vault(config: GlobalConfig, now: datetime | None = None) -> Check:
    """Is there a synced vault for the configured release, and is it recent?"""
    name = "vault"
    sync_hint = "run `scopecraft vault sync`"
    try:
        layout = build_layout(config)
    except VaultError as exc:
        return Check(name, Status.FAIL, str(exc), "fix the docs or mindmap settings in the config")
    try:
        manifest = load_manifest(layout.manifest_path)
    except ManifestError as exc:
        return Check(name, Status.WARN, str(exc), f"{sync_hint} to rebuild it")
    if manifest is None:
        return Check(
            name,
            Status.WARN,
            f"no synced vault for release {layout.release} at {layout.release_dir}",
            sync_hint,
        )
    try:
        checked = parse_iso_utc(manifest.checked_at)
    except ValueError:
        return Check(
            name, Status.WARN, f"{layout.manifest_path} has an invalid checkedAt", sync_hint
        )
    age_days = ((now or datetime.now(UTC)) - checked).days
    detail = (
        f"{layout.release} at {layout.release_dir}: {len(manifest.notes)} notes, "
        f"commit {manifest.commit[:12]}, last sync {manifest.checked_at} ({age_days} days ago)"
    )
    limit = config.docs.sync_warn_after_days
    if age_days > limit:
        return Check(
            name,
            Status.WARN,
            f"{detail}; older than docs.syncWarnAfterDays ({limit})",
            f"{sync_hint} (ServiceNow republishes the docs about monthly)",
        )
    return Check(name, Status.OK, detail)


def check_project_and_profile(config: GlobalConfig, project_dir: Path) -> list[Check]:
    project = load_project(project_dir)
    effective = effective_config(config, project)
    checks: list[Check] = []

    profile = effective.redaction_profile
    if profile.is_file():
        checks.append(Check("redaction profile", Status.OK, str(profile)))
    else:
        checks.append(
            Check(
                "redaction profile",
                Status.WARN,
                f"{profile} not found; confidential projects cannot use the cloud without it",
                "create it from redaction/default.example.yaml (outside any git repository)",
            )
        )
    for warning in effective.warnings:
        checks.append(Check("redaction profile", Status.WARN, warning))

    project_file = paths.project_file(project_dir)
    if not project_file.parent.exists():
        checks.append(
            Check(
                "project", Status.SKIP, f"{paths.expand(project_dir)} is not a scopecraft project"
            )
        )
        return checks
    if not project.identified or project.config is None:
        detail = f"{project.reason}; treated as confidential, cloud blocked"
        if project.problems:
            detail += "".join(
                f"\n         - {p.format(NESTED_HINT_INDENT)}" for p in project.problems
            )
        checks.append(
            Check("project", Status.FAIL, detail, f"fix {project_file} or rerun `scopecraft init`")
        )
        return checks

    cfg = project.config
    cloud = (
        "allowed by its settings"
        if effective.cloud_allowed
        else f"blocked ({effective.cloud_block_reason})"
    )
    summary = (
        f"{cfg.project_name} ({cfg.project_id}), release {effective.release}, "
        f"confidential {str(cfg.is_confidential).lower()}, cloud {cloud}"
    )
    try:
        registered = load_registry().get(cfg.project_id)
    except RegistryError:
        registered = None  # reported by the registry check
    if registered is None or registered.resolve() != paths.expand(project_dir).resolve():
        checks.append(
            Check(
                "project",
                Status.WARN,
                f"{summary}; not registered for this folder, so the proxy will treat "
                "its requests as unidentified (local only)",
                "rerun `scopecraft init` in this folder",
            )
        )
    else:
        checks.append(Check("project", Status.OK, summary))
    return checks


def check_registry() -> Check:
    name = "project registry"
    source = paths.registry_path()
    try:
        projects = load_registry()
        stale = stale_entries()
    except RegistryError as exc:
        return Check(
            name,
            Status.FAIL,
            f"{exc}; every project is treated as unidentified (cloud blocked)",
            f"fix or remove {source}, then rerun `scopecraft init` in each project",
        )
    if stale:
        listed = ", ".join(f"{pid} -> {loc}" for pid, loc in stale)
        return Check(
            name,
            Status.WARN,
            f"{len(projects)} project(s); folders no longer exist: {listed}",
            f"remove those entries from {source}",
        )
    return Check(name, Status.OK, f"{len(projects)} project(s) in {source}")
