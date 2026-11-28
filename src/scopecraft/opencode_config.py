"""The project's OpenCode config (`opencode.json`) that `scopecraft init` writes or prints.

Contents (guide 7.9; measured in M0, A3, A13, A14; used in the M4 and M6 sessions):

* the scopecraft proxy as the only provider, at the project URL `/p/<projectId>/v1`,
  with the model's context limit set to `local.maxContextTokens`;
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

OPENCODE_FILE_NAME = "opencode.json"
PROVIDER_ID = "scopecraft"
MODEL_KEY = "local"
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


def _rule(action: str, effect: str) -> dict[str, str]:
    return {"action": action, "resource": "*", "effect": effect}


def build_opencode_config(
    config: GlobalConfig, project_id: str, project_dir: Path, mcp_command: list[str]
) -> dict[str, Any]:
    """The whole `opencode.json` for a project. `mcp_command` starts scopecraft
    (e.g. its absolute path); `mcp serve --project-dir <dir>` is appended."""
    model = {"providerID": PROVIDER_ID, "model": MODEL_KEY}
    return {
        "$schema": "https://opencode.ai/config.json",
        "providers": {
            PROVIDER_ID: {
                "name": "scopecraft proxy",
                "package": "@opencode/ai/providers/openai-compatible",
                "settings": {"baseURL": project_base_url(config, project_id)},
                "models": {
                    MODEL_KEY: {
                        "name": f"{config.local.model} (local, via scopecraft)",
                        "limit": {
                            "context": config.local.max_context_tokens,
                            "output": OUTPUT_LIMIT_TOKENS,
                        },
                    }
                },
            }
        },
        "model": f"{PROVIDER_ID}/{MODEL_KEY}",
        "agents": {name: {"model": dict(model)} for name in PINNED_AGENTS},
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
