"""The project's OpenCode config (`opencode.json`) that `scopecraft init` writes or prints.

Contents (guide 7.9; measured in M0, A3, A13, A14; used in the M4 and M6 sessions):

* the scopecraft proxy as the only provider, at the project URL `/p/<projectId>/v1`,
  with the model's context limit set to `local.maxContextTokens`;
* every hidden agent (title, summary, compaction) and sub-agent pinned to it, and every
  other provider denied, so no model call can bypass the proxy (A3);
* the trimmed tool set (A13, D3): skills, web search and fetch, questions, Code Mode,
  sub-agents, OpenCode's maintenance tools and OpenChamber's own tools denied;
* the `search_vault` MCP server and the permission to call it without asking.
"""

from __future__ import annotations

import json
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
