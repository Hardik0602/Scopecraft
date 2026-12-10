"""First-time settings and the three model names (`scopecraft setup`, `scopecraft models`).

* `create_global_config` writes `~/.scopecraft/config.yaml` from the packaged template with
  the release and model ids filled in, and copies the redaction template if it is missing.
* `save_models` changes the three model ids in an existing config, keeping its comments
  (`config/edit.py`, fail closed).
* `refresh_registered_projects` puts the new model list into every registered project's
  `opencode.json` (only files that pass the doctor's check; see `refresh_models`).
* `served_models` and `running_models` say what LM Studio serves and what the running
  proxy was started with, so the user can see when a restart is needed.

Model ids are settings, not secrets; nothing here reads or prints a key.
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from scopecraft.config.edit import Change, ConfigEditError, set_values, update_global_config
from scopecraft.config.loader import ConfigError, parse_global
from scopecraft.config.models import GlobalConfig, split_listen
from scopecraft.config.registry import load_registry
from scopecraft.doctor import new_http_client
from scopecraft.opencode_config import ModelsRefresh, refresh_models
from scopecraft.util import paths
from scopecraft.util.fsutil import write_atomic

CONFIG_TEMPLATE = "config.example.yaml"
REDACTION_TEMPLATE = "default.example.yaml"
#: Where each template lives in a source checkout (a wheel has them in `templates/`).
_SOURCE_PATHS = {
    CONFIG_TEMPLATE: Path(CONFIG_TEMPLATE),
    REDACTION_TEMPLATE: Path("redaction") / REDACTION_TEMPLATE,
}
PRIVATE_DIR_MODE = 0o700
PRIVATE_FILE_MODE = 0o600


class SetupError(Exception):
    """Setup cannot go on; the message says why and what to do."""


@dataclass(frozen=True)
class ModelChoice:
    """The models the user picked. `second` None means no second local model; `cloud`
    None means no cloud model (everything stays local).

    `cloud_url` is a change to the cloud provider's API address: None keeps the one in
    the file (it is never read back here: only the cloud client reads it), "" removes
    it, anything else replaces it and names the provider after its host.
    """

    main: str
    second: str | None
    cloud: str | None
    cloud_url: str | None = None

    def changes(self) -> list[Change]:
        changes = [
            Change("local", "model", self.main),
            Change("local", "secondModel", self.second, after="model"),
        ]
        if self.cloud_url is not None:
            host = urlsplit(self.cloud_url).hostname or "" if self.cloud_url else ""
            changes += [
                Change("cloud", "provider", host, after="enabled"),
                Change("cloud", "baseUrl", self.cloud_url, after="provider"),
            ]
        changes.append(Change("cloud", "model", self.cloud or "", after="baseUrl"))
        return changes

    def same_models(self, other: ModelChoice) -> bool:
        """The same three model ids (the running proxy does not report its address)."""
        return (self.main, self.second, self.cloud) == (other.main, other.second, other.cloud)


def template_text(name: str) -> str:
    """A packaged template (`config.example.yaml`, the redaction one), or the source
    checkout's copy in an editable install."""
    packaged = resources.files("scopecraft").joinpath("templates", name)
    if packaged.is_file():
        return packaged.read_text(encoding="utf-8")
    source = Path(__file__).resolve().parents[2] / _SOURCE_PATHS[name]
    try:
        return source.read_text(encoding="utf-8")
    except OSError:
        raise SetupError(f"the {name} template is missing from this installation") from None


@dataclass(frozen=True)
class SetupResult:
    """What `create_global_config` wrote."""

    config_path: Path
    profile_path: Path
    profile_created: bool


def create_global_config(release: str, models: ModelChoice) -> SetupResult:
    """Write a new global config from the template with these values.

    Refuses when the file already exists. The text is checked (`parse_global`) before
    anything is written. The file is 0600; `~/.scopecraft` is made private (0700), but
    a folder named by SCOPECRAFT_CONFIG is left as it is (it may be any folder of the
    user's). The redaction template goes where the proxy reads the profile,
    `redaction.defaultProfile`, never next to an overridden config file.
    """
    target = paths.global_config_path()
    if target.exists():
        raise SetupError(
            f"{target} already exists; change the models with `scopecraft models set`, "
            "or edit the file"
        )
    try:
        text = set_values(
            template_text(CONFIG_TEMPLATE),
            [Change("instance", "release", release), *models.changes()],
        )
        config = parse_global(text, target, allow_non_loopback=True)
    except (ConfigEditError, ConfigError) as exc:
        detail = exc.format() if isinstance(exc, ConfigError) else str(exc)
        raise SetupError(f"the settings are not valid, nothing written:\n{detail}") from None
    if (config.local.model, config.local.second_model, config.cloud.model or None) != (
        models.main,
        models.second,
        models.cloud,
    ):
        raise SetupError("the model ids did not read back as written; nothing written")
    _private_folder(target.parent)
    write_atomic(target, text.encode("utf-8"))
    target.chmod(PRIVATE_FILE_MODE)
    profile = paths.expand(config.redaction.default_profile)
    created = _copy_redaction_template(profile)
    return SetupResult(target, profile, created)


def _private_folder(folder: Path) -> None:
    """Create `folder` (new folders 0700). Only `~/.scopecraft` itself is made 0700 when
    it already exists; any other existing folder keeps its mode."""
    folder.mkdir(mode=PRIVATE_DIR_MODE, parents=True, exist_ok=True)
    if folder.resolve() == paths.scopecraft_home().resolve():
        folder.chmod(PRIVATE_DIR_MODE)


def _copy_redaction_template(profile: Path) -> bool:
    """Copy the redaction template to `profile` (0600) unless a file is there; True if
    it was copied."""
    if profile.exists():
        return False
    _private_folder(profile.parent)
    write_atomic(profile, template_text(REDACTION_TEMPLATE).encode("utf-8"))
    profile.chmod(PRIVATE_FILE_MODE)
    return True


def save_models(models: ModelChoice, path: Path | None = None) -> GlobalConfig:
    """Change the three model ids in the existing config (fail closed, comments kept)."""
    target = path if path is not None else paths.global_config_path()
    if not target.exists():
        raise SetupError(f"{target} does not exist yet; run `scopecraft setup` first")
    try:
        return update_global_config(target, models.changes())
    except ConfigEditError as exc:
        raise SetupError(str(exc)) from None


def refresh_registered_projects(config: GlobalConfig) -> list[ModelsRefresh]:
    """Update the model list in each registered project's opencode.json."""
    results: list[ModelsRefresh] = []
    for project_id, root in sorted(load_registry().items()):
        if not root.is_dir():
            results.append(ModelsRefresh(root, "skipped", "the folder no longer exists"))
            continue
        results.append(refresh_models(config, root, project_id))
    return results


def _client(http_client: httpx.Client | None) -> httpx.Client:
    # Doctor's local-probe client: HTTP clients are built only in the modules the cloud
    # egress test allows (test_cloud_egress.py); these probes reach only LM Studio and
    # the local proxy, never the provider.
    return http_client or new_http_client()


def served_models(endpoint: str, http_client: httpx.Client | None = None) -> list[str] | None:
    """The chat model ids the local server lists (`GET /models`), embedding models left
    out; None when it does not answer like an OpenAI-compatible server."""
    client = _client(http_client)
    try:
        response = client.get(endpoint.rstrip("/") + "/models")
        data = response.json()["data"] if response.status_code == 200 else None
        ids = [str(item["id"]) for item in data] if isinstance(data, list) else None
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        ids = None
    finally:
        if http_client is None:
            client.close()
    if ids is None:
        return None
    return [model for model in ids if "embed" not in model.lower()]


def running_models(
    config: GlobalConfig, http_client: httpx.Client | None = None
) -> ModelChoice | None:
    """The models the running proxy was started with (`GET /cloud/status`), or None
    when no proxy answers (or an older one that does not report them)."""
    host, port = split_listen(config.proxy.listen)
    base = f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"
    headers = {"X-Scopecraft-Token": config.proxy.local_token} if config.proxy.local_token else {}
    client = _client(http_client)
    try:
        response = client.get(f"{base}/cloud/status", headers=headers)
        data: Any = response.json() if response.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        data = None
    finally:
        if http_client is None:
            client.close()
    if not isinstance(data, dict):
        return None
    local = data.get("localModels")
    cloud = data.get("models")
    if not isinstance(local, dict) or not isinstance(cloud, list):
        return None
    main, second = local.get("main"), local.get("second")
    if not isinstance(main, str) or not (second is None or isinstance(second, str)):
        return None
    return ModelChoice(main=main, second=second, cloud=str(cloud[0]) if cloud else None)
