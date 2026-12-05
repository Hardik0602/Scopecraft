"""The project's OpenCode config (`opencode.json`) that `scopecraft init` writes or prints.

Contents (guide 7.9; measured in M0, A3, A13, A14; used in the M4 and M6 sessions):

* the scopecraft proxy as the only provider, at the project URL `/p/<projectId>/v1`,
  offering the main local model (`local`) and, when `local.secondModel` is set, the
  second one (`local2`, D23), each with its context limit set to `local.maxContextTokens`;
* every hidden agent (title, summary, compaction) and sub-agent pinned to it, and every
  other provider denied, so no model call can bypass the proxy (A3);
* the trimmed tool set (A13, D3): skills, web search and fetch, questions, Code Mode,
  sub-agents, OpenCode's maintenance tools and OpenChamber's own tools denied;
* the `search_vault` MCP server and the permission to call it without asking.

`inspect_opencode_config` and `parse_model_list` check an existing file and the output of
`opencode models` for `scopecraft doctor` (M8).
"""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scopecraft.config.models import GlobalConfig, split_listen
from scopecraft.util.fsutil import read_small_file, write_atomic

OPENCODE_FILE_NAME = "opencode.json"
PROVIDER_ID = "scopecraft"
MODEL_KEY = "local"
#: The second local model's key; the proxy maps it to `local.secondModel` (D23).
SECOND_MODEL_KEY = "local2"
#: "Whichever Scopecraft model is loaded now". The hidden agents are pinned to it, so a
#: title or summary never makes LM Studio swap models, and the proxy can tell their
#: requests apart (M10b; the proxy resolves it, proxy/lmstudio.py and router.py).
LOADED_MODEL_KEY = "loaded"
MCP_SERVER_NAME = "scopecraft"
#: Answer size OpenCode asks for per request (it budgets the rest of the context itself).
OUTPUT_LIMIT_TOKENS = 4096

PINNED_AGENTS = ("title", "summary", "compaction", "general", "explore")

DENIED_POLICIES = ("skill.use", "websearch.use")

DENIED_PERMISSIONS = (
    "webfetch",
    "websearch",
    "question",
    "skill",
    "execute",
    "subagent",
    "opencode_list_mcp_resources",
    "opencode_models",
    "opencode_read_mcp_resource",
    "opencode_session_move",
    "opencode_session_rename",
    "opencode_worktree_create",
    "opencode_worktree_list",
    "opencode_worktree_remove",
    "openchamber",
    "openchamber_knowledge",
    "openchamber_render",
    "openchamber_schedule",
    "openchamber_secret",
    "openchamber_web",
)


def project_base_url(config: GlobalConfig, project_id: str) -> str:
    """`http://<proxy.listen>/p/<projectId>/v1` (IPv6 hosts in brackets)."""
    host, port = split_listen(config.proxy.listen)
    host_part = f"[{host}]" if ":" in host else host
    return f"http://{host_part}:{port}/p/{project_id}/v1"


def provider_models(config: GlobalConfig) -> dict[str, Any]:
    """The scopecraft provider's `models` entry: the main local model, the second one
    when set, and `loaded` (for the hidden agents). Labels show the model ids so the
    user can tell them apart."""
    limit = {"context": config.local.max_context_tokens, "output": OUTPUT_LIMIT_TOKENS}
    models: dict[str, Any] = {
        MODEL_KEY: {"name": f"{config.local.model} (local, via scopecraft)", "limit": dict(limit)}
    }
    if config.local.second_model is not None:
        models[SECOND_MODEL_KEY] = {
            "name": f"{config.local.second_model} (local, via scopecraft)",
            "limit": dict(limit),
        }
    models[LOADED_MODEL_KEY] = {
        "name": "for background tasks only: whichever local model is loaded (via scopecraft)",
        "limit": dict(limit),
    }
    return models


def hidden_agent_model_key(config: GlobalConfig) -> str:
    """The model the hidden agents and sub-agents are pinned to: always `loaded`. With
    two local models they then follow the chat's model (no swaps); in every setup the
    proxy can tell their requests apart, so `/cloud` and the keywords in the user's
    message never send a title or summary to the cloud (D23, 2026-12-06)."""
    del config  # the same in every setup; kept so callers need not change
    return LOADED_MODEL_KEY


def pinned_agents(config: GlobalConfig) -> dict[str, Any]:
    """The `agents` entry: every hidden agent and sub-agent on the scopecraft provider."""
    model = {"providerID": PROVIDER_ID, "model": hidden_agent_model_key(config)}
    return {name: {"model": dict(model)} for name in PINNED_AGENTS}


def _rule(action: str, effect: str) -> dict[str, str]:
    return {"action": action, "resource": "*", "effect": effect}


def build_opencode_config(
    config: GlobalConfig, project_id: str, project_dir: Path, mcp_command: list[str]
) -> dict[str, Any]:
    """The whole `opencode.json` for a project. `mcp_command` starts scopecraft
    (e.g. its absolute path); `mcp serve --project-dir <dir>` is appended."""
    return {
        "$schema": "https://opencode.ai/config.json",
        "providers": {
            PROVIDER_ID: {
                "name": "scopecraft proxy",
                "package": "@opencode/ai/providers/openai-compatible",
                "settings": {"baseURL": project_base_url(config, project_id)},
                "models": provider_models(config),
            }
        },
        "model": f"{PROVIDER_ID}/{MODEL_KEY}",
        "agents": pinned_agents(config),
        "policies": [
            {"action": "provider.use", "resource": "*", "effect": "deny"},
            {"action": "provider.use", "resource": PROVIDER_ID, "effect": "allow"},
            *(_rule(action, "deny") for action in DENIED_POLICIES),
        ],
        "permissions": [
            *(_rule(action, "deny") for action in DENIED_PERMISSIONS),
            _rule(f"{MCP_SERVER_NAME}_search_vault", "allow"),
        ],
        "mcp": {
            "servers": {
                MCP_SERVER_NAME: {
                    "type": "local",
                    "command": [*mcp_command, "mcp", "serve", "--project-dir", str(project_dir)],
                }
            }
        },
    }


def render_opencode_config(data: dict[str, Any]) -> str:
    return json.dumps(data, indent=2) + "\n"


# --- Checking an existing opencode.json (`scopecraft doctor`, M8) ---------------------

#: One line of `opencode models` output: `<provider>/<model>` (model ids may hold `/`).
#: Measured with OpenCode 2.3.2 on 2026-11-29: one id per line, nothing else on stdout.
_MODEL_LINE_RE = re.compile(r"^[A-Za-z0-9._@:-]+/\S+$")


@dataclass
class ConfigReport:
    """What `inspect_opencode_config` found. `provider_id` is the provider that points at
    this project's proxy URL (None when there is none); failures mean a model call could
    go elsewhere or reach the proxy as another project; warnings are setup problems."""

    provider_id: str | None = None
    failures: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _same_url(a: Any, b: str) -> bool:
    return isinstance(a, str) and a.strip().rstrip("/") == b.rstrip("/")


def _uses_provider(model: Any, provider_id: str) -> bool:
    """An agent or default model entry, in the dict form `init` writes or as a string."""
    if isinstance(model, dict):
        return model.get("providerID") == provider_id
    return isinstance(model, str) and model.startswith(f"{provider_id}/")


def _model_key(model: Any) -> str | None:
    """The model key of an agent or default model entry (`local`, `loaded`, ...): the
    part after the last `/`, as the proxy reads it (`upstream.requested_slot`)."""
    if isinstance(model, dict):
        key = model.get("model")
        return key if isinstance(key, str) else None
    return model.rsplit("/", 1)[-1] if isinstance(model, str) and "/" in model else None


def _has_rule(rules: Any, action: str, resource: str, effect: str) -> bool:
    if not isinstance(rules, list):
        return False
    wanted = {"action": action, "resource": resource, "effect": effect}
    return any(
        isinstance(rule, dict) and all(rule.get(k) == v for k, v in wanted.items())
        for rule in rules
    )


def _find_provider(providers: Any, expected_url: str) -> tuple[str | None, list[str]]:
    """The provider id whose `settings.baseURL` is `expected_url`, and the other
    proxy-shaped URLs seen (`/p/<id>/v1`), for the error message."""
    if not isinstance(providers, dict):
        return None, []
    others: list[str] = []
    for provider_id, entry in providers.items():
        settings = entry.get("settings") if isinstance(entry, dict) else None
        url = settings.get("baseURL") if isinstance(settings, dict) else None
        if _same_url(url, expected_url):
            return str(provider_id), []
        if isinstance(url, str) and "/p/" in url:
            others.append(url.strip())
    return None, others


def _check_mcp(data: dict[str, Any], project_dir: Path, report: ConfigReport) -> None:
    """The `search_vault` server entry: present, runnable, serving this folder."""
    servers = data.get("mcp", {}).get("servers") if isinstance(data.get("mcp"), dict) else None
    entries = list(servers.values()) if isinstance(servers, dict) else []
    commands = [
        e["command"]
        for e in entries
        if isinstance(e, dict)
        and isinstance(e.get("command"), list)
        and all(isinstance(part, str) for part in e["command"])
        and "mcp" in e["command"]
        and "serve" in e["command"]
    ]
    if not commands:
        report.warnings.append(
            "no `scopecraft mcp serve` server in `mcp.servers`, so the assistant cannot "
            "search the docs vault"
        )
        return
    command: list[str] = commands[0]
    program = command[0] if command else ""
    runnable = Path(program).is_file() if Path(program).is_absolute() else shutil.which(program)
    if not runnable:
        report.warnings.append(
            f"the search_vault server command {program!r} does not exist (moved or "
            "deleted install?), so searches will fail"
        )
    if "--project-dir" in command:
        position = command.index("--project-dir") + 1
        named = command[position] if position < len(command) else ""
        if not named or Path(named).expanduser().resolve() != project_dir.resolve():
            report.warnings.append(
                f"the search_vault server serves another folder ({named or 'none'}); "
                "copied from another project?"
            )
    permissions = data.get("permissions")
    if not _has_rule(permissions, f"{MCP_SERVER_NAME}_search_vault", "*", "allow"):
        report.warnings.append(
            f"no `permissions` allow for {MCP_SERVER_NAME}_search_vault, so OpenCode asks "
            "before every search"
        )


def inspect_opencode_config(data: Any, expected_url: str, project_dir: Path) -> ConfigReport:
    """Check a parsed `opencode.json` against what `build_opencode_config` writes.

    Hand-merged files pass as long as they keep the parts that matter: a provider at
    this project's URL, the default model and every pinned agent on it, and the
    policies that deny every other provider (A3).
    """
    report = ConfigReport()
    if not isinstance(data, dict):
        report.failures.append("it is not a JSON object")
        return report
    provider_id, others = _find_provider(data.get("providers"), expected_url)
    report.provider_id = provider_id
    if provider_id is None:
        found = f" (it uses {', '.join(others)})" if others else ""
        report.failures.append(f"no provider points at this project's URL {expected_url}{found}")
        return report
    if not _uses_provider(data.get("model"), provider_id):
        report.failures.append(f"the default `model` is not on the {provider_id!r} provider")
    agents = data.get("agents")
    agents = agents if isinstance(agents, dict) else {}

    def agent_model(name: str) -> Any:
        entry = agents.get(name)
        return entry.get("model") if isinstance(entry, dict) else None

    unpinned = [
        name for name in PINNED_AGENTS if not _uses_provider(agent_model(name), provider_id)
    ]
    if unpinned:
        report.failures.append(
            f"agents not pinned to the {provider_id!r} provider: {', '.join(unpinned)}"
        )
    else:
        # Pinned to the provider but not to `loaded` (a project made before 2026-12-06):
        # the proxy cannot tell their requests from the user's, so a `/cloud` message also
        # sends its title or summary to the cloud (D23; security review of a44c35e).
        old_pins = [
            name for name in PINNED_AGENTS if _model_key(agent_model(name)) != LOADED_MODEL_KEY
        ]
        if old_pins:
            report.warnings.append(
                f"background agents ({', '.join(old_pins)}) are not on the "
                f"{LOADED_MODEL_KEY!r} model, so a /cloud message can also send their "
                "background requests to the cloud; run `scopecraft models set` (Enter keeps "
                "the models) "
                "to update this project"
            )
    policies = data.get("policies")
    if not (
        _has_rule(policies, "provider.use", "*", "deny")
        and _has_rule(policies, "provider.use", provider_id, "allow")
    ):
        report.failures.append(
            f"`policies` do not deny every provider except {provider_id!r} (provider.use)"
        )
    _check_mcp(data, project_dir, report)
    return report


def parse_model_list(stdout: str) -> list[str]:
    """The model ids in `opencode models` output; other lines are ignored."""
    return [line.strip() for line in stdout.splitlines() if _MODEL_LINE_RE.match(line.strip())]


# --- Refreshing the model list in an existing opencode.json (`scopecraft models set`) ---


@dataclass(frozen=True)
class ModelsRefresh:
    """What `refresh_models` did to one project's opencode.json."""

    path: Path
    outcome: str  # "updated", "unchanged" or "skipped"
    detail: str = ""


def refresh_models(config: GlobalConfig, project_dir: Path, project_id: str) -> ModelsRefresh:
    """Put the current model list (`provider_models`) into the project's opencode.json.

    Only the scopecraft provider's `models` entry changes, plus the model of each pinned
    agent that uses the provider's `local` or `loaded` model (it becomes
    `hidden_agent_model_key`, M10b), and only in a file that parses as JSON and passes
    `inspect_opencode_config` without a failure (so a file the user changed in ways that
    matter is never rewritten). Anything else is skipped with the reason; the caller
    prints the entry to add by hand.
    """
    path = project_dir / OPENCODE_FILE_NAME
    if path.is_symlink():  # rewriting would replace the link with a copy of its target
        return ModelsRefresh(path, "skipped", "it is a link, not a file")
    try:
        # Never blocks and never reads more than a settings file: the assistant can write
        # here, and a FIFO in its place would hang `models set` (security review, a9fbc56).
        raw = read_small_file(path).decode("utf-8")
    except FileNotFoundError:
        return ModelsRefresh(path, "skipped", "no opencode.json")
    except (OSError, UnicodeDecodeError) as exc:
        return ModelsRefresh(path, "skipped", f"cannot read it ({exc.__class__.__name__})")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return ModelsRefresh(path, "skipped", "not plain JSON (comments?)")
    report = inspect_opencode_config(data, project_base_url(config, project_id), project_dir)
    if report.failures or report.provider_id is None:
        return ModelsRefresh(path, "skipped", "; ".join(report.failures) or "no provider")
    provider = data["providers"][report.provider_id]
    wanted = provider_models(config)
    changed = provider.get("models") != wanted
    provider["models"] = wanted
    hidden = hidden_agent_model_key(config)
    ours = (MODEL_KEY, LOADED_MODEL_KEY)
    for name in PINNED_AGENTS:
        entry = data["agents"][name]  # pinned to the provider: inspect_opencode_config passed
        model = entry["model"]
        if isinstance(model, dict):
            if model.get("model") in ours and model.get("model") != hidden:
                model["model"] = hidden
                changed = True
        elif model in {f"{report.provider_id}/{key}" for key in ours}:
            wanted_id = f"{report.provider_id}/{hidden}"
            changed = changed or model != wanted_id
            entry["model"] = wanted_id
    if not changed:
        return ModelsRefresh(path, "unchanged")
    mode = path.stat().st_mode & 0o777
    write_atomic(path, render_opencode_config(data).encode("utf-8"))
    path.chmod(mode)
    return ModelsRefresh(path, "updated")
