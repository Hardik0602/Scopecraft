"""`scopecraft doctor`: check the setup and print fixes.

Covers: Python version, global config, git, the local model server, the cloud
key variable (name only), the redaction profile, the current project, the
project registry, vault freshness, the search index and proxy
status, the cloud provider through the proxy, and the project's OpenCode
setup and redaction-map git-ignore check.

Doctor never reads the value of the cloud key variable; it only checks that a
variable with that name exists in the environment.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any

import httpx

from scopecraft import __version__
from scopecraft.config.loader import (
    ConfigError,
    EffectiveConfig,
    effective_config,
    load_global,
    load_project,
)
from scopecraft.config.models import CloudConfig, GlobalConfig, split_listen
from scopecraft.config.registry import RegistryError, load_registry, stale_entries
from scopecraft.opencode_config import (
    OPENCODE_FILE_NAME,
    PROVIDER_ID,
    inspect_opencode_config,
    parse_model_list,
    project_base_url,
)
from scopecraft.proxy.cloud import (
    check_map_ignored,
    check_map_inside_project,
    scopecraft_folder_is_link,
)
from scopecraft.proxy.cloud_client import key_label
from scopecraft.redaction.engine import RedactionBlocked
from scopecraft.redaction.profile import EXAMPLE_PROFILE_NAME, ProfileError, load_profile
from scopecraft.state.mindmap.location import cloud_sync_reason
from scopecraft.util import childenv, paths
from scopecraft.util.fsutil import read_small_file
from scopecraft.util.timeutil import parse_iso_utc
from scopecraft.vault.index import (
    SearchIndexError,
    identity_mismatch,
    locate,
    read_index_info,
)
from scopecraft.vault.layout import VaultError, build_layout
from scopecraft.vault.manifest import Manifest, ManifestError, load_manifest

#: Seconds to wait for the local model server to answer `GET /models`.
LOCAL_PROBE_TIMEOUT_SECONDS = 3.0

#: Seconds to wait for `GET /cloud/status`; the proxy asks the cloud provider meanwhile.
CLOUD_STATUS_TIMEOUT = 20.0

#: Seconds `opencode models` may take. It answers in well under a second through
#: OpenCode's background service, but starts that service first when none runs.
OPENCODE_TIMEOUT_SECONDS = 30.0

#: Longest piece of `opencode models` error output shown in doctor.
OPENCODE_ERROR_CHARS = 200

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
        skipped = (
            "local model server",
            "proxy",
            "cloud",
            "cloud key",
            "vault",
            "search index",
            "redaction profile",
            "project",
            "opencode",
        )
        checks += [Check(name, Status.SKIP, "needs a valid global config") for name in skipped]
    else:
        checks.append(check_local_server(config, http_client))
        if config.local.second_model is not None:
            checks.append(check_second_model(config, http_client))
        checks.append(check_proxy(config, http_client))
        checks.append(check_cloud(config, http_client))
        checks.append(check_cloud_key(config))
        checks.append(check_vault(config))
        checks.append(check_index(config))
        checks += check_project_and_profile(config, project_dir)
        checks.append(check_opencode(config, project_dir))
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
            [git, "--version"],
            env=childenv.child_env(),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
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
    if not model:
        return Check(
            name,
            Status.FAIL,
            "no main local model is set (local.model)",
            "run `scopecraft models set --main <id>` with an id LM Studio serves "
            "(docs/setup.md steps 4 and 5)",
        )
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
    return _check_loaded_context(config, http_client, url)


def check_second_model(config: GlobalConfig, http_client: httpx.Client | None = None) -> Check:
    """Is `local.secondModel` served? Only run when one is set. The loaded context
    is not checked: LM Studio may load it on first use, with its saved default."""
    name = "second local model"
    model = config.local.second_model
    if model is None:
        return Check(name, Status.SKIP, "local.secondModel is not set")
    url = config.local.endpoint.rstrip("/") + "/models"
    client = http_client or new_http_client()
    try:
        response = client.get(url)
        payload = response.json() if response.status_code == 200 else None
        served = [str(item["id"]) for item in payload["data"]] if payload else None
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        served = None
    finally:
        if http_client is None:
            client.close()
    if served is None:
        return Check(name, Status.SKIP, "the local model server did not list its models (above)")
    if model not in served:
        return Check(
            name,
            Status.WARN,
            f"{model} is not served (chats that pick it will fail)",
            f"download and load {model} in LM Studio, or change it with "
            "`scopecraft models set` (--no-second to drop it)",
        )
    return Check(name, Status.OK, f"{url} serves {model}")


def _lmstudio_models_url(endpoint: str) -> str | None:
    """LM Studio's own model list (`/api/v0/models`), next to its `/v1` API."""
    base = endpoint.rstrip("/")
    return base.removesuffix("/v1") + "/api/v0/models" if base.endswith("/v1") else None


def _check_loaded_context(
    config: GlobalConfig, http_client: httpx.Client | None, served_url: str
) -> Check:
    """Is `local.model` loaded, with at least `local.maxContextTokens` of context?

    Uses LM Studio's `/api/v0/models` (`state`, `loaded_context_length`; seen
    2026-11-25). A server without that endpoint is not LM Studio, and the
    context cannot be checked; that is reported but is not a problem.
    """
    name = "local model server"
    model = config.local.model
    needed = config.local.max_context_tokens
    ok_unchecked = Check(
        name, Status.OK, f"{served_url} serves {model} (loaded context length not checked)"
    )
    url = _lmstudio_models_url(config.local.endpoint)
    if url is None:
        return ok_unchecked
    client = http_client or new_http_client()
    try:
        response = client.get(url)
        entries = response.json()["data"] if response.status_code == 200 else None
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        entries = None
    finally:
        if http_client is None:
            client.close()
    entry = next((e for e in entries or [] if isinstance(e, dict) and e.get("id") == model), None)
    if entry is None:
        return ok_unchecked
    reload_fix = (
        f"in LM Studio, load {model} with a context length of at least {needed} "
        "and save it as the model's default (a load on first request uses the default)"
    )
    state = entry.get("state")
    if state is None:
        return ok_unchecked
    managed = (
        f"; the proxy loads it with a context length of {needed} when a request needs it "
        "(local.manageLoading)"
    )
    if state != "loaded" and config.local.manage_loading:
        return Check(name, Status.OK, f"{served_url} serves {model}; not loaded yet{managed}")
    if state != "loaded":
        return Check(
            name,
            Status.WARN,
            f"{model} is downloaded but not loaded; the first request will load it "
            "with LM Studio's default context length",
            reload_fix,
        )
    loaded = entry.get("loaded_context_length")
    if not isinstance(loaded, int) or isinstance(loaded, bool):
        return ok_unchecked
    if loaded < needed and config.local.manage_loading:
        return Check(
            name,
            Status.OK,
            f"{served_url} serves {model}, loaded with {loaded} context{managed} (it reloads "
            "it once)",
        )
    if loaded < needed:
        return Check(
            name,
            Status.WARN,
            f"{model} is loaded with a context length of {loaded}, below "
            f"local.maxContextTokens ({needed}); long OpenCode requests will fail",
            reload_fix,
        )
    return Check(name, Status.OK, f"{served_url} serves {model}, loaded with {loaded} context")


def check_proxy(config: GlobalConfig, http_client: httpx.Client | None = None) -> Check:
    """Is `scopecraft proxy start` running at `proxy.listen`? (`GET /health`).

    A proxy that is not running is a warning, like LM Studio being off: the
    user only needs it while working with OpenCode.
    """
    name = "proxy"
    host, port = split_listen(config.proxy.listen)
    base = f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"
    url = f"{base}/health"
    client = http_client or new_http_client()
    try:
        response = client.get(url)
    except httpx.HTTPError as exc:
        return Check(
            name,
            Status.WARN,
            f"not running at {base} ({exc.__class__.__name__})",
            "run `scopecraft proxy start` in its own terminal before opening OpenCode",
        )
    finally:
        if http_client is None:
            client.close()
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if (
        response.status_code != 200
        or not isinstance(payload, dict)
        or payload.get("service") != "scopecraft-proxy"
    ):
        return Check(
            name,
            Status.WARN,
            f"something other than the scopecraft proxy answers at {base} "
            f"(HTTP {response.status_code})",
            f"stop the program using port {port}, or change proxy.listen",
        )
    running = str(payload.get("version", "?"))
    if running != __version__:
        return Check(
            name,
            Status.WARN,
            f"running at {base}, but it is version {running} and this CLI is {__version__}",
            "restart it: Ctrl-C in its terminal, then `scopecraft proxy start`",
        )
    return Check(name, Status.OK, f"running at {base} (version {running})")


def _proxy_base(config: GlobalConfig) -> str:
    host, port = split_listen(config.proxy.listen)
    return f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"


def _cloud_setup_check(name: str, cloud: CloudConfig) -> Check | None:
    """SKIP while no provider is set up (everything stays local)."""
    if cloud.configured:
        return None
    return Check(
        name,
        Status.SKIP,
        "no cloud provider set up; everything stays local",
        "to add one (optional), run `scopecraft models set` (docs/setup.md step 6)",
    )


def check_cloud(config: GlobalConfig, http_client: httpx.Client | None = None) -> Check:
    """Ask the running proxy about the cloud (`GET /cloud/status`).

    Only the proxy may talk to the cloud provider, so doctor
    does not call it: the proxy lists the provider's models (`GET /models`, no
    prompt content) and reports whether its own terminal has the key, which is
    what matters, since the key lives only there. Each configured model
    (`cloud.model`, then `cloud.fallbackModels`) must be listed.
    """
    name = "cloud"
    cloud = config.cloud
    if not cloud.enabled:
        return Check(name, Status.SKIP, "cloud.enabled is false")
    if (unset := _cloud_setup_check(name, cloud)) is not None:
        return unset
    base = _proxy_base(config)
    headers = {"X-Scopecraft-Token": config.proxy.local_token} if config.proxy.local_token else {}
    client = http_client or new_http_client()
    try:
        response = client.get(f"{base}/cloud/status", headers=headers, timeout=CLOUD_STATUS_TIMEOUT)
    except httpx.HTTPError:
        return Check(
            name,
            Status.SKIP,
            "the proxy is not running, so the cloud models were not checked",
            "start `scopecraft proxy start` in its own terminal, then run doctor again",
        )
    finally:
        if http_client is None:
            client.close()
    try:
        raw = response.json()
    except ValueError:
        raw = None
    data: dict[str, Any] = raw if isinstance(raw, dict) else {}
    if response.status_code != 200 or not data:
        return Check(
            name,
            Status.WARN,
            f"the proxy did not report its cloud status (HTTP {response.status_code})",
            "restart the proxy with this version: Ctrl-C, then `scopecraft proxy start`",
        )
    raw_usage = data.get("usage")
    usage: dict[str, Any] = raw_usage if isinstance(raw_usage, dict) else {}
    today = (
        f"last 24 h {usage.get('tokensLastDay', '?')} of {usage.get('maxTokensPerDay', '?')} "
        f"tokens, {usage.get('requestsLastDay', '?')} requests"
    )
    if not data.get("keyPresent"):
        return Check(
            name,
            Status.WARN,
            f"the running proxy has no key from {key_label(cloud)}, so every cloud request "
            "is refused",
            "without a key everything stays local, and this warning is expected; to use the "
            "cloud, store the key as docs/setup.md step 6 says, then stop the proxy and start "
            "it again (on a Mac it asks the Keychain, and macOS asks you to allow it)",
        )
    listing = data.get("modelList")
    if not isinstance(listing, dict):
        return Check(name, Status.WARN, "the proxy did not check the cloud models")
    if "error" in listing:
        return Check(
            name,
            Status.WARN,
            f"the proxy could not reach {cloud.provider_label}: "
            f"{listing.get('message', listing['error'])}",
            "check the network and cloud.baseUrl",
        )
    status = listing.get("status")
    if listing.get("clientBlocked"):
        return Check(
            name,
            Status.FAIL,
            f"{cloud.provider_label}'s firewall blocked the proxy (HTTP 403, error code "
            "1010); this is not a key or model problem",
            "report it: the proxy's User-Agent may need to change",
        )
    if status == 401:
        return Check(
            name,
            Status.FAIL,
            f"{cloud.provider_label} rejected the key in {key_label(cloud)} (HTTP 401)",
            "create a new key at the provider's console and put it in the Keychain",
        )
    if status != 200:
        return Check(
            name,
            Status.WARN,
            f"{cloud.provider_label} answered the model list with HTTP {status}",
            "try again later; check cloud.baseUrl",
        )
    raw_listed = listing.get("listed")
    listed: dict[str, Any] = raw_listed if isinstance(raw_listed, dict) else {}
    missing = [model for model in cloud.models if not listed.get(model)]
    if missing:
        return Check(
            name,
            Status.FAIL,
            f"{cloud.provider_label} does not list {', '.join(missing)}; requests to "
            f"{'it' if len(missing) == 1 else 'them'} would fail (404/410)",
            "check the current model IDs at the provider and fix cloud.model / "
            "cloud.fallbackModels (add a model only after a direct test call works)",
        )
    approval = (
        f"approval {data.get('approvalMode')}" if data.get("requireApproval") else "approval OFF"
    )
    return Check(
        name,
        Status.OK,
        f"{cloud.provider_label} lists {', '.join(cloud.models)}; key set in the proxy; "
        f"{approval}; "
        f"{today}",
    )


def check_cloud_key(config: GlobalConfig) -> Check:
    """Where the proxy will take the key from. The key itself is never read here: doctor
    does not ask the Keychain (that would show a prompt and load the key into doctor)."""
    name = "cloud key"
    cloud = config.cloud
    variable = cloud.api_key_env
    if not cloud.enabled:
        return Check(name, Status.SKIP, "cloud.enabled is false")
    if not cloud.configured:
        return Check(name, Status.SKIP, "no cloud provider set up, so no key is needed")
    if cloud.api_key_keychain_service:
        if variable in os.environ:
            return Check(
                name,
                Status.WARN,
                f"${variable} is set in this shell, but the proxy reads the key from "
                f"{key_label(cloud)}; a key in an environment can be read by other programs",
                f"remove the export line from your shell profile if it is there, open a new "
                f"terminal, and never export {variable} on this Mac (docs/setup.md step 8)",
            )
        return Check(
            name,
            Status.OK,
            f"the proxy reads it from {key_label(cloud)} at start (not checked here; the "
            "`cloud` line shows whether the running proxy has it)",
        )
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


def _synced_manifest(config: GlobalConfig) -> Manifest | None:
    """The sync manifest for instance.release, or None (the vault check reports why)."""
    try:
        return load_manifest(build_layout(config).manifest_path)
    except (VaultError, ManifestError):
        return None


def check_index(config: GlobalConfig) -> Check:
    """Is there a search index for instance.release, and does it match the synced vault?"""
    name = "search index"
    reindex = "run `scopecraft vault reindex`"
    try:
        loc = locate(config)
    except SearchIndexError as exc:
        return Check(name, Status.FAIL, str(exc), "fix search.indexPath in the config")
    manifest = _synced_manifest(config)
    try:
        info = read_index_info(loc)
    except SearchIndexError as exc:
        return Check(name, Status.WARN, str(exc), f"{reindex} to rebuild it")
    if info is None:
        if manifest is None:
            return Check(name, Status.SKIP, "no synced vault yet, so no index")
        return Check(
            name,
            Status.WARN,
            f"no search index for release {loc.release} at {loc.index_path}",
            reindex,
        )
    mismatch = identity_mismatch(loc, info)
    if mismatch:
        return Check(
            name,
            Status.WARN,
            f"{loc.index_path} was built for other settings ({', '.join(mismatch)})",
            reindex,
        )
    detail = (
        f"{loc.index_path}: {info.docs_notes} docs notes, {info.custom_notes} custom notes, "
        f"last updated {info.updated_at}"
    )
    if manifest is not None and len(manifest.notes) != info.docs_notes:
        return Check(
            name,
            Status.WARN,
            f"{detail}; the vault has {len(manifest.notes)} synced notes",
            f"{reindex}; if you changed docs.exclude, run `scopecraft vault sync` first",
        )
    return Check(name, Status.OK, detail)


def check_project_and_profile(config: GlobalConfig, project_dir: Path) -> list[Check]:
    project = load_project(project_dir)
    effective = effective_config(config, project)
    checks: list[Check] = []

    profile = effective.redaction_profile
    if profile.is_file():
        try:
            load_profile(profile)
            checks.append(Check("redaction profile", Status.OK, str(profile)))
        except ProfileError as exc:
            # Field paths and messages only; profile values are never echoed.
            problems = "; ".join(
                f"{p.field}: {p.message}" if p.field else p.message for p in exc.problems
            )
            checks.append(
                Check(
                    "redaction profile",
                    Status.FAIL,
                    f"{profile} is invalid: {problems}; cloud calls are blocked until it is fixed",
                    f"compare it with {EXAMPLE_PROFILE_NAME}; check it with "
                    "`scopecraft redact-preview <file>`",
                )
            )
    else:
        checks.append(
            Check(
                "redaction profile",
                Status.WARN,
                f"{profile} not found; confidential projects cannot use the cloud without it",
                f"create it from {EXAMPLE_PROFILE_NAME} (outside any git repository)",
            )
        )
    for warning in effective.warnings:
        checks.append(Check("redaction profile", Status.WARN, warning))

    project_file = paths.project_file(project_dir)
    if paths.is_global_folder(project_dir):
        checks.append(
            Check(
                "project",
                Status.SKIP,
                f"{paths.expand(project_dir)} is your home folder: its .scopecraft folder holds "
                "Scopecraft's global settings, not a project; run doctor in a project folder "
                "to check one",
            )
        )
        return checks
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
    checks.append(check_redaction_map(effective))
    return checks


def check_redaction_map(
    effective: EffectiveConfig, *, sync_reason: Callable[[Path], str | None] = cloud_sync_reason
) -> Check:
    """The proxy blocks the cloud route while the map could be committed; say so
    here, before a `/cloud` request fails. A map in a cloud-synced folder (the project
    under an iCloud-synced ~/Desktop, say) is only warned about: the project's own code
    is synced there too."""
    name = "redaction map"
    path = effective.redaction_map
    if path is None:
        return Check(name, Status.SKIP, "no identified project")
    try:
        check_map_inside_project(effective)
    except RedactionBlocked:
        root = effective.project.root
        if root is not None and scopecraft_folder_is_link(root):
            return Check(
                name,
                Status.FAIL,
                f"{root / '.scopecraft'} is a link to another folder, so the map would be "
                "written outside the project; the proxy blocks this project's cloud requests "
                "(redaction_map_outside_project)",
                "replace the link with a real .scopecraft folder inside the project (move its "
                "files back)",
            )
        return Check(
            name,
            Status.FAIL,
            f"{path} is outside the project's .scopecraft/ folder, so the proxy blocks this "
            "project's cloud requests (redaction_map_outside_project)",
            "set redactionMapPath in .scopecraft/project.json back to "
            "./.scopecraft/redaction.map.json",
        )
    try:
        check_map_ignored(effective)
    except RedactionBlocked:
        repo = paths.git_work_tree(path)
        return Check(
            name,
            Status.WARN,
            f"{path} is inside the git working tree {repo} and git does not ignore it, so "
            "the proxy blocks this project's cloud requests (redaction_map_not_ignored)",
            f"add '.scopecraft/' to {repo}/.gitignore",
        )
    reason = sync_reason(path)
    if reason is not None:
        return Check(
            name,
            Status.WARN,
            f"{path} looks cloud-synced ({reason}); the map holds every confidential name "
            "in plain text, so a synced copy leaves this Mac",
            "move the project out of the synced folder, or turn off syncing for it",
        )
    return Check(name, Status.OK, f"{path} cannot be committed (git-ignored or not in a repo)")


def find_opencode() -> str | None:
    """The `opencode` executable on PATH (tests replace this)."""
    return shutil.which("opencode")


def _first_line(text: str) -> str:
    line = next((part.strip() for part in text.splitlines() if part.strip()), "no output")
    return line[:OPENCODE_ERROR_CHARS]


def _offered_models(root: Path, provider_id: str) -> tuple[list[str], list[str], list[str]]:
    """Run `opencode models` in the project: (models listed, failures, warnings).

    It shows what OpenCode really offers after merging the user's global config, which
    can override the project's provider deny, so it is the check that matters.
    """
    program = find_opencode()
    if program is None:
        return [], [], ["`opencode` is not on PATH, so the models it offers were not checked"]
    try:
        result = subprocess.run(
            [program, "models"],
            cwd=root,
            env=childenv.child_env(),  # never the cloud key: opencode.json may load plugins
            capture_output=True,
            text=True,
            timeout=OPENCODE_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return [], [], [f"`opencode models` did not answer within {OPENCODE_TIMEOUT_SECONDS:g} s"]
    except OSError as exc:
        return [], [], [f"cannot run `opencode models` ({exc.__class__.__name__})"]
    if result.returncode != 0:
        detail = _first_line(result.stderr or result.stdout)
        return [], [], [f"`opencode models` failed (exit {result.returncode}): {detail}"]
    listed = parse_model_list(result.stdout)
    if not listed:
        return [], [], ["`opencode models` listed no models"]
    others = [model for model in listed if not model.startswith(f"{provider_id}/")]
    if others:
        shown = ", ".join(others[:3]) + (", ..." if len(others) > 3 else "")
        failure = (
            f"OpenCode offers {len(others)} model(s) that bypass the proxy ({shown}), so "
            "requests to them are neither redacted nor approved"
        )
        return listed, [failure], []
    return listed, [], []


def check_opencode(config: GlobalConfig, project_dir: Path) -> Check:
    """The project's OpenCode setup sends every model call to this project's proxy URL."""
    name = "opencode"
    root = paths.expand(project_dir)
    if not paths.project_file(root).parent.exists():
        return Check(name, Status.SKIP, f"{root} is not a scopecraft project")
    project = load_project(root)
    if not project.identified or project.config is None:
        return Check(name, Status.SKIP, "needs a valid, identified project (see above)")
    expected = project_base_url(config, project.config.project_id)
    failures: list[str] = []
    warnings: list[str] = []
    provider_id = PROVIDER_ID
    config_file = root / OPENCODE_FILE_NAME
    if not config_file.is_file():
        warnings.append(f"no {OPENCODE_FILE_NAME} in {root}")
    else:
        try:
            data = json.loads(read_small_file(config_file).decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            warnings.append(
                f"{config_file} is not plain JSON ({exc.__class__.__name__}), so only "
                "`opencode models` was checked"
            )
        else:
            report = inspect_opencode_config(data, expected, root)
            failures += report.failures
            warnings += report.warnings
            provider_id = report.provider_id or PROVIDER_ID
    listed, model_failures, model_warnings = _offered_models(root, provider_id)
    failures += model_failures
    warnings += model_warnings
    if failures:
        return Check(
            name,
            Status.FAIL,
            "; ".join(failures + warnings),
            "rerun `scopecraft init` here (it prints the expected entries when "
            f"{OPENCODE_FILE_NAME} exists) and remove `provider.use` allow rules from your "
            "global OpenCode config, which override the project's denies",
        )
    if warnings:
        return Check(
            name,
            Status.WARN,
            "; ".join(warnings),
            "see Troubleshooting in docs/setup.md; rerun `scopecraft init` to print the "
            "expected entries",
        )
    return Check(
        name,
        Status.OK,
        f"{OPENCODE_FILE_NAME} points at {expected}; `opencode models` lists only "
        f"{', '.join(listed)}",
    )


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
