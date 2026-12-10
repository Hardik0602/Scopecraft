"""Pydantic models for the global config and the per-project `project.json`.

These models are the single source of truth for config keys, types and
defaults. File keys are camelCase (as in `config.example.yaml`); Python
attributes are snake_case.

Validation is strict on purpose: a wrong type is an error, never a guess.
For the global config that stops every command; for `project.json` the loader
turns any error into "confidential, cloud blocked" (see `loader.py`).
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterator
from datetime import datetime
from typing import Any, Literal, get_args
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic.alias_generators import to_camel

from scopecraft.redaction.secrets import GENERIC_KIND, credential_kind, looks_like_generic_token

#: Validation context key that allows `proxy.listen` on a non-loopback address.
ALLOW_NON_LOOPBACK = "allow_non_loopback"

Trigger = Literal["user_request", "local_error", "context_overflow", "complex_architecture"]
# Only the terminal is left: web approval was removed. The key stays so
# existing config files, which all say `approvalMode: terminal`, keep loading.
ApprovalMode = Literal["terminal"]
ALL_TRIGGERS: tuple[Trigger, ...] = get_args(Trigger)

# Release names and similar identifiers become folder names, so keep them tame.
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_KEYCHAIN_SERVICE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_PROJECT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,63}$")

#: Chat request fields `local.requestDefaults` may not set: the proxy chooses the model,
#: and the conversation, tools and streaming mode belong to the agent.
RESERVED_REQUEST_FIELDS = frozenset(
    {"model", "messages", "stream", "stream_options", "tools", "tool_choice", "functions"}
)

#: Fields allowed to hold a literal token (still checked for cloud key shapes).
_LITERAL_TOKEN_FIELDS = frozenset({"proxy.localToken"})


def _iter_strings(data: Any, path: str = "") -> Iterator[tuple[str, str]]:
    """Yield (dotted path, value) for every string in nested dicts and lists."""
    if isinstance(data, str):
        yield path, data
    elif isinstance(data, dict):
        for key, value in data.items():
            child = f"{path}.{key}" if path else str(key)
            yield from _iter_strings(value, child)
            if isinstance(key, str):
                yield f"{child} (key name)", key
    elif isinstance(data, list):
        for index, value in enumerate(data):
            yield from _iter_strings(value, f"{path}[{index}]")


def find_literal_secrets(data: Any) -> list[tuple[str, str]]:
    """Return (field path, kind) for every value that looks like a credential.

    Used on raw config data before validation so errors name the exact field.
    The value itself is never returned, so callers cannot print it by mistake.
    """
    hits: list[tuple[str, str]] = []
    for path, value in _iter_strings(data):
        kind = credential_kind(value)
        if kind is not None:
            hits.append((path, kind))
            continue
        base_path = path.removesuffix(" (key name)")
        if base_path not in _LITERAL_TOKEN_FIELDS and looks_like_generic_token(value):
            hits.append((path, GENERIC_KIND))
    return hits


def _check_http_url(value: str, *, require_https: bool) -> str:
    parts = urlsplit(value)
    allowed = ("https",) if require_https else ("http", "https")
    if parts.scheme not in allowed or not parts.hostname:
        scheme = "https://" if require_https else "http:// or https://"
        raise ValueError(f"must be a full URL starting with {scheme}")
    if parts.username or parts.password:
        raise ValueError("must not contain a user name or password; credentials never go in config")
    return value


def _check_name(value: str, what: str) -> str:
    if not _NAME_RE.match(value):
        raise ValueError(
            f"{what} must be lowercase letters, digits, '.', '_' or '-' "
            "and start with a letter or digit"
        )
    return value


def is_project_id(value: str) -> bool:
    """True if `value` has the `projectId` shape (lowercase letters, digits, '-')."""
    return _PROJECT_ID_RE.fullmatch(value) is not None


def check_release_name(value: str) -> str:
    """Validate a release name given outside the config (e.g. `--release`).

    Release names become folder and file names, so they follow the same rule as
    `instance.release`. Raises ValueError with a ready-to-print message.
    """
    return _check_name(value, "release")


class ConfigModel(BaseModel):
    """Base for all config sections: camelCase keys, no unknown keys, strict types."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        extra="forbid",
        strict=True,
        frozen=True,
    )


class InstanceConfig(ConfigModel):
    release: str = "brazil"
    edition: str = ""
    alias: str = "dev-instance"

    @field_validator("release")
    @classmethod
    def _release(cls, value: str) -> str:
        return _check_name(value, "release")

    @field_validator("alias")
    @classmethod
    def _alias(cls, value: str) -> str:
        if "://" in value or "@" in value:
            raise ValueError("is a label only; do not put URLs or credentials here")
        return value


class DocsConfig(ConfigModel):
    repo: str = Field(default="https://github.com/ServiceNow/ServiceNowDocs.git", min_length=1)
    branch_map: dict[str, str] = Field(default_factory=dict)
    clone_path: str = Field(default="~/.scopecraft/docs-cache", min_length=1)
    vault_path: str = Field(default="~/Obsidian/ServiceNowVault", min_length=1)
    include_now_sdk_explain: bool = True
    skip_empty_files: bool = True
    custom_dir: str = "custom"
    exclude: list[str] = Field(default_factory=list)
    sync_warn_after_days: int = Field(default=31, ge=1)

    @field_validator("repo")
    @classmethod
    def _repo(cls, value: str) -> str:
        return _check_http_url(value, require_https=True)

    @field_validator("branch_map")
    @classmethod
    def _branch_map(cls, value: dict[str, str]) -> dict[str, str]:
        for release, branch in value.items():
            _check_name(release, f"release name {release!r}")
            if not branch or branch != branch.strip() or ".." in branch or " " in branch:
                raise ValueError(f"branch for {release!r} must be a plain git branch name")
        return value

    @field_validator("custom_dir")
    @classmethod
    def _custom_dir(cls, value: str) -> str:
        if not value or "/" in value or "\\" in value or value in {".", ".."}:
            raise ValueError("must be a single folder name inside the vault, e.g. 'custom'")
        if value in {"projects", ".obsidian"}:
            raise ValueError(f"'{value}' is reserved inside the vault; pick another folder name")
        return value

    @field_validator("exclude")
    @classmethod
    def _exclude(cls, value: list[str]) -> list[str]:
        for pattern in value:
            if not pattern.strip():
                raise ValueError("glob patterns must not be empty")
            if pattern.startswith("/") or ".." in pattern.split("/"):
                raise ValueError(
                    f"pattern {pattern!r} must be relative to the release folder "
                    "(no leading '/' and no '..')"
                )
        return value


class SearchConfig(ConfigModel):
    """The docs search index: where it lives and how much one search returns."""

    index_path: str = Field(default="~/.scopecraft/index", min_length=1)
    top_k: int = Field(default=5, ge=1, le=10)
    max_result_chars: int = Field(default=2000, ge=200, le=20000)


class TextBlock(ConfigModel):
    """A marked block of text, from `start` through `end` (both included)."""

    start: str = Field(min_length=1, max_length=64)
    end: str = Field(min_length=1, max_length=64)


def _default_strip_blocks() -> list[TextBlock]:
    # Gemma 4 in LM Studio sometimes streams an (empty) thinking block as plain
    # content after a tool result: `<|channel>thought\n<channel|>`.
    return [TextBlock(start="<|channel>", end="<channel|>")]


def is_loopback_host(host: str) -> bool:
    """True for `localhost` or a loopback IP address (127.0.0.0/8, ::1)."""
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class LocalConfig(ConfigModel):
    endpoint: str = "http://127.0.0.1:1234/v1"
    # The local route sends content unredacted, so its endpoint must be on this
    # machine unless the user explicitly says otherwise.
    allow_non_loopback: bool = False
    # The id LM Studio's server lists for the model (`GET /v1/models`), not its file name.
    # No model is built in: `scopecraft setup` asks the user to pick one LM Studio
    # serves, and the proxy, doctor and `init` refuse to work until one is set.
    model: str = ""
    # An optional second local model the user can pick per chat in OpenCode (the
    # `local2` model in opencode.json); same server and context limit.
    second_model: str | None = Field(default=None, min_length=1)
    max_context_tokens: int = Field(default=16384, ge=1024)
    # How long the proxy waits for LM Studio on one request (connect, and each read).
    request_timeout_seconds: int = Field(default=300, ge=1, le=3600)
    # The proxy loads the model a request needs in LM Studio (at maxContextTokens) and,
    # when there is no room, unloads Scopecraft's other model first. Off: LM Studio
    # loads models by itself on first use, at its default context, and never swaps.
    manage_loading: bool = True
    # How long one model load may take before the request fails.
    load_timeout_seconds: int = Field(default=300, ge=1, le=3600)
    # Request fields the proxy adds to every local request that does not set them itself,
    # e.g. {"reasoning_effort": "none"} for hybrid models that think by default.
    request_defaults: dict[str, Any] = Field(default_factory=dict)
    # Request fields the proxy sets on background requests (the hidden agents' `loaded`
    # model: title, summary, compaction), replacing what the agent sent. "none" makes a
    # thinking model answer at once (a title in 0.5 s instead of 39 s); a model that
    # refuses a field gets the request again without them.
    # {} turns it off. The user's own chats never get these fields.
    background_request: dict[str, Any] = Field(default_factory=lambda: {"reasoning_effort": "none"})
    # Blocks removed from the very start of a local model's answer, e.g. thinking
    # markers the server did not separate out. Only a block at the start is removed.
    strip_leading_blocks: list[TextBlock] = Field(default_factory=_default_strip_blocks)

    @field_validator("endpoint")
    @classmethod
    def _endpoint(cls, value: str) -> str:
        return _check_http_url(value, require_https=False)

    @field_validator("request_defaults", "background_request")
    @classmethod
    def _request_defaults(cls, value: dict[str, Any]) -> dict[str, Any]:
        reserved = sorted(set(value) & RESERVED_REQUEST_FIELDS)
        if reserved:
            raise ValueError(
                f"{', '.join(reserved)} cannot be set here; the proxy or the agent controls "
                "these fields"
            )
        return value

    @field_validator("model", "second_model")
    @classmethod
    def _model_id(cls, value: str | None) -> str | None:
        if value is not None and (value != value.strip() or any(c.isspace() for c in value)):
            raise ValueError("a model id has no spaces (copy it as LM Studio's server lists it)")
        return value

    @model_validator(mode="after")
    def _second_differs(self) -> LocalConfig:
        if self.second_model is not None and self.second_model == self.model:
            raise ValueError("local.secondModel must differ from local.model")
        if self.second_model is not None and not self.model:
            raise ValueError("local.secondModel needs local.model to be set first")
        return self

    @model_validator(mode="after")
    def _endpoint_is_loopback(self) -> LocalConfig:
        host = urlsplit(self.endpoint).hostname or ""
        if not self.allow_non_loopback and not is_loopback_host(host):
            raise ValueError(
                "local.endpoint must be on this machine (127.0.0.1, ::1 or localhost): "
                "local requests are sent without redaction. Set local.allowNonLoopback: true "
                "only if that server is trusted with confidential content"
            )
        return self


class ProxyConfig(ConfigModel):
    listen: str = "127.0.0.1:8787"
    local_token: str = ""

    @field_validator("listen")
    @classmethod
    def _listen(cls, value: str, info: ValidationInfo) -> str:
        host, port = split_listen(value)
        context = info.context or {}
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            raise ValueError(
                f"host {host!r} must be an IP address such as 127.0.0.1 or [::1]"
            ) from None
        if not address.is_loopback and not context.get(ALLOW_NON_LOOPBACK, False):
            raise ValueError(
                f"{host} is not a loopback address; use 127.0.0.1 or [::1] "
                "(binding elsewhere needs the --allow-non-loopback flag)"
            )
        if not 1 <= port <= 65535:
            raise ValueError("port must be between 1 and 65535")
        return value


def split_listen(value: str) -> tuple[str, int]:
    """Split 'host:port' or '[v6]:port' into (host, port); raise ValueError if malformed."""
    match = re.fullmatch(r"\[([^\]]+)\]:(\d+)|([^:\[\]]+):(\d+)", value.strip())
    if match is None:
        raise ValueError("must be host:port, e.g. 127.0.0.1:8787 or [::1]:8787")
    host = match.group(1) or match.group(3)
    port = int(match.group(2) or match.group(4))
    return host, port


class CloudConfig(ConfigModel):
    enabled: bool = True
    # No provider is built in: the user brings their own OpenAI-compatible API and key.
    # Until `model` is set (which needs `base_url`), the cloud route is blocked
    # (`cloud_not_configured`) and everything stays local. Only the cloud client reads
    # `base_url` (tests/unit/test_cloud_egress.py), so "set up" is judged by `model`.
    provider: str = ""  # a label for messages only; `scopecraft setup` puts the API's host
    base_url: str = ""
    model: str = ""
    fallback_models: list[str] = Field(default_factory=list)
    # Provider limits. The defaults are deliberately low; set them to your plan's limits.
    # A request estimated above a token limit is refused before approval.
    max_requests_per_minute: int = Field(default=25, ge=1)
    max_tokens_per_minute: int = Field(default=8000, ge=1)
    max_tokens_per_day: int = Field(default=200000, ge=1)
    # The prompt estimate (characters / 4) is multiplied by this before the limits
    # are checked. Measured: chars/4 is 16% to 21% high for real OpenCode and
    # OpenChamber requests (mostly JSON) and 8% to 18% low for plain prose.
    token_estimate_factor: float = Field(default=1.0, ge=1.0, le=3.0)
    # How long the proxy waits for the cloud provider on one request (connect, and each read).
    request_timeout_seconds: int = Field(default=120, ge=1, le=3600)
    # Longest `Retry-After` the proxy honours before its single retry; longer waits fail.
    max_retry_wait_seconds: int = Field(default=30, ge=0, le=600)
    api_key_env: str = "SCOPECRAFT_CLOUD_API_KEY"
    # macOS Keychain service the proxy reads the key from at start: the key then
    # never sits in a process environment, which other programs of the user can read.
    # "" turns it off; the proxy then uses the variable named by api_key_env (weaker).
    api_key_keychain_service: str = "scopecraft-cloud"
    require_approval: bool = True
    approval_mode: ApprovalMode = "terminal"
    approval_timeout_seconds: int = Field(default=120, gt=0)
    fail_closed: Literal[True] = True
    triggers: list[Trigger] = Field(default_factory=lambda: list(ALL_TRIGGERS))
    complex_architecture_patterns: list[str] = Field(
        default_factory=lambda: ["architecture", "design review", "integration design"]
    )

    @field_validator("base_url")
    @classmethod
    def _base_url(cls, value: str) -> str:
        if not value:
            return value  # no provider set up yet
        return _check_http_url(value, require_https=True)

    @field_validator("model")
    @classmethod
    def _model_needs_address(cls, value: str, info: ValidationInfo) -> str:
        if value and not info.data.get("base_url"):
            raise ValueError(
                "cloud.model needs cloud.baseUrl, your provider's API address (https://...)"
            )
        return value

    @field_validator("approval_mode", mode="before")
    @classmethod
    def _approval_mode(cls, value: Any) -> Any:
        if value == "web":
            raise ValueError(
                "web approval was removed; use terminal: approve each cloud request "
                "with y in the proxy's window"
            )
        return value

    @field_validator("api_key_env")
    @classmethod
    def _api_key_env(cls, value: str) -> str:
        if not _ENV_NAME_RE.match(value):
            raise ValueError(
                "must be the NAME of an environment variable (letters, digits, '_'), "
                "e.g. SCOPECRAFT_CLOUD_API_KEY; never the key itself"
            )
        return value

    @field_validator("api_key_keychain_service")
    @classmethod
    def _api_key_keychain_service(cls, value: str) -> str:
        if value and not _KEYCHAIN_SERVICE_RE.match(value):
            raise ValueError(
                "must be a Keychain service NAME (letters, digits, '.', '_', '-'; at most 64), "
                'e.g. scopecraft-cloud, or "" to read the key from cloud.apiKeyEnv; '
                "never the key itself"
            )
        return value

    @field_validator("fallback_models")
    @classmethod
    def _fallback_models(cls, value: list[str]) -> list[str]:
        if any(not name.strip() for name in value):
            raise ValueError("model names must not be empty")
        if len(set(value)) != len(value):
            raise ValueError("lists the same model twice")
        return value

    @field_validator("triggers")
    @classmethod
    def _triggers(cls, value: list[Trigger]) -> list[Trigger]:
        if len(set(value)) != len(value):
            raise ValueError("lists the same trigger twice")
        return value

    @field_validator("complex_architecture_patterns")
    @classmethod
    def _patterns(cls, value: list[str]) -> list[str]:
        for index, pattern in enumerate(value):
            if not pattern.strip():
                raise ValueError(f"pattern [{index}] is empty")
            try:
                re.compile(pattern, re.IGNORECASE)
            except re.error as exc:
                raise ValueError(
                    f"pattern [{index}] {pattern!r} is not a valid regex: {exc}"
                ) from None
        return value

    @model_validator(mode="after")
    def _model_not_in_fallbacks(self) -> CloudConfig:
        if self.model in self.fallback_models:
            raise ValueError("cloud.fallbackModels must not repeat cloud.model")
        if self.max_tokens_per_day < self.max_tokens_per_minute:
            raise ValueError("cloud.maxTokensPerDay must not be below cloud.maxTokensPerMinute")
        if self.fallback_models and not self.model:
            raise ValueError("cloud.fallbackModels needs cloud.model to be set first")
        return self

    @property
    def configured(self) -> bool:
        """True once the user has set up a provider: a model (which needs an address)."""
        return bool(self.model)

    @property
    def provider_label(self) -> str:
        """How messages name the provider: `provider`, else a generic name."""
        return self.provider or "the cloud provider"

    @property
    def models(self) -> tuple[str, ...]:
        """`model` followed by `fallbackModels`, in the order the proxy tries them;
        empty while no provider is set up."""
        if not self.configured:
            return ()
        return (self.model, *self.fallback_models)


class RedactionConfig(ConfigModel):
    default_profile: str = Field(default="~/.scopecraft/redaction/default.yaml", min_length=1)
    # The second-pass secrets scan is part of fail-closed redaction, so like
    # `cloud.failClosed` it cannot be turned off; `false` is a config error.
    secrets_scan: Literal[True] = True
    # How long a cloud request waits for the project's redaction map lock before it is blocked.
    map_lock_timeout_seconds: int = Field(default=10, ge=1, le=600)


class MindmapConfig(ConfigModel):
    output_dir: str = ""


class GlobalConfig(ConfigModel):
    """The global config file (`~/.scopecraft/config.yaml`)."""

    instance: InstanceConfig = Field(default_factory=InstanceConfig)
    docs: DocsConfig = Field(default_factory=DocsConfig)
    search: SearchConfig = Field(default_factory=SearchConfig)
    local: LocalConfig = Field(default_factory=LocalConfig)
    proxy: ProxyConfig = Field(default_factory=ProxyConfig)
    cloud: CloudConfig = Field(default_factory=CloudConfig)
    redaction: RedactionConfig = Field(default_factory=RedactionConfig)
    mindmap: MindmapConfig = Field(default_factory=MindmapConfig)

    @model_validator(mode="after")
    def _cross_checks(self) -> GlobalConfig:
        hits = find_literal_secrets(self.model_dump(by_alias=True))
        if hits:
            fields = ", ".join(path for path, _kind in hits)
            raise ValueError(f"these fields look like a literal secret: {fields}")
        if self.docs.custom_dir == self.instance.release:
            raise ValueError("docs.customDir must differ from instance.release")
        return self


class ProjectConfig(ConfigModel):
    """A project's `.scopecraft/project.json`.

    Defaults are the safe values: a project that does not say otherwise is
    confidential and may not use the cloud.
    """

    project_id: str
    project_name: str = Field(min_length=1, max_length=100)
    is_confidential: bool = True
    allow_cloud: bool = False
    sn_release: str | None = None
    app_scope: str = ""
    target_module: str = ""
    redaction_profile_path: str | None = None
    redaction_map_path: str = "./.scopecraft/redaction.map.json"
    allowed_cloud_models: list[str] = Field(default_factory=list)
    project_state_path: str = "./.scopecraft/state.json"
    project_mind_map_path: str | None = None
    created_at: datetime | None = None

    @field_validator("project_id")
    @classmethod
    def _project_id(cls, value: str) -> str:
        if not is_project_id(value):
            raise ValueError(
                "must be 3 to 64 lowercase letters, digits or '-', starting with a letter or digit"
            )
        return value

    @field_validator("project_name")
    @classmethod
    def _project_name(cls, value: str) -> str:
        if value != value.strip() or "/" in value or "\\" in value or value.startswith("."):
            raise ValueError(
                "is used as a folder name: no '/', '\\', leading '.' or surrounding spaces"
            )
        return value

    @field_validator("allowed_cloud_models")
    @classmethod
    def _allowed_cloud_models(cls, value: list[str]) -> list[str]:
        if any(not name.strip() for name in value):
            raise ValueError("model names must not be empty")
        if len(set(value)) != len(value):
            raise ValueError("lists the same model twice")
        return value

    @field_validator("sn_release")
    @classmethod
    def _sn_release(cls, value: str | None) -> str | None:
        return None if value is None else _check_name(value, "snRelease")
