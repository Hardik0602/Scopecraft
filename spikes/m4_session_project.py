#!/usr/bin/env python3
"""M4 step 11: set up a scratch project for a real OpenChamber/OpenCode session via the proxy.

Throwaway helper until `scopecraft init` exists (M7). Run it yourself, from the repo,
with the repo's venv (it registers the project in your ~/.scopecraft/projects.json):

    .venv/bin/python spikes/m4_session_project.py ~/scopecraft-m4-check

It writes into the given folder (created if needed; existing files are overwritten
only with --force):

* .scopecraft/project.json   projectId "acme-m4-check", confidential, cloud not allowed
* opencode.json              the trimmed config from M0 (spikes/s2_opencode/proj-trim-oc),
                             with the scopecraft proxy as the only provider
                             (http://<proxy.listen>/p/<projectId>/v1), the model's context
                             limit set to local.maxContextTokens, every hidden agent pinned
                             to it, and the search_vault MCP server
* AGENTS.md                  a copy of templates/AGENTS.md
* widget.js                  a small synthetic script to read and edit

Nothing here reads or prints a key. The project and its files are synthetic.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from scopecraft.config.loader import ConfigError, load_global
from scopecraft.config.models import split_listen
from scopecraft.config.registry import RegistryError, register

REPO = Path(__file__).resolve().parents[1]
TRIMMED = REPO / "spikes/s2_opencode/proj-trim-oc/opencode.json"
PROJECT_ID = "acme-m4-check"
PROVIDER = "scopecraft"
MODEL_KEY = "local"
OUTPUT_LIMIT = 4096

WIDGET_JS = """\
// Synthetic example for the M4 session check (x_acme_widget is an invented app).
var gr = new GlideRecord('x_acme_widget_order');
gr.addQuery('u_acme_priority', 1);
gr.query();
while (gr.next()) {
    gs.info('Urgent order: ' + gr.getValue('number'));
}
"""


def opencode_config(project: Path, base_url: str, model_name: str, context: int) -> dict:
    config = json.loads(TRIMMED.read_text(encoding="utf-8"))
    config["providers"] = {
        PROVIDER: {
            "name": "scopecraft proxy",
            "package": "@opencode/ai/providers/openai-compatible",
            "settings": {"baseURL": base_url},
            "models": {
                MODEL_KEY: {
                    "name": f"{model_name} (local, via scopecraft)",
                    "limit": {"context": context, "output": OUTPUT_LIMIT},
                }
            },
        }
    }
    config["model"] = f"{PROVIDER}/{MODEL_KEY}"
    for agent in config["agents"].values():
        agent["model"] = {"providerID": PROVIDER, "model": MODEL_KEY}
    for policy in config["policies"]:
        if policy["action"] == "provider.use" and policy["effect"] == "allow":
            policy["resource"] = PROVIDER
    scopecraft = REPO / ".venv/bin/scopecraft"
    config["mcp"] = {
        "servers": {
            "scopecraft": {
                "type": "local",
                "command": [str(scopecraft), "mcp", "serve", "--project-dir", str(project)],
            }
        }
    }
    config["permissions"].append(
        {"action": "scopecraft_search_vault", "resource": "*", "effect": "allow"}
    )
    return config


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--force", action="store_true", help="overwrite existing files")
    args = parser.parse_args()
    project = args.folder.expanduser().resolve()

    try:
        config = load_global()
    except ConfigError as exc:
        print(exc.format(), file=sys.stderr)
        return 2
    host, port = split_listen(config.proxy.listen)
    host_part = f"[{host}]" if ":" in host else host
    base_url = f"http://{host_part}:{port}/p/{PROJECT_ID}/v1"

    files = {
        project / ".scopecraft/project.json": json.dumps(
            {
                "projectId": PROJECT_ID,
                "projectName": "Acme M4 check",
                "isConfidential": True,
                "allowCloud": False,
                "appScope": "x_acme_widget",
            },
            indent=2,
        )
        + "\n",
        project / "opencode.json": json.dumps(
            opencode_config(project, base_url, config.local.model, config.local.max_context_tokens),
            indent=2,
        )
        + "\n",
        project / "AGENTS.md": (REPO / "templates/AGENTS.md").read_text(encoding="utf-8"),
        project / "widget.js": WIDGET_JS,
    }
    existing = [path for path in files if path.exists()]
    if existing and not args.force:
        names = ", ".join(str(p.relative_to(project)) for p in existing)
        print(f"error: {names} already exist in {project}; use --force", file=sys.stderr)
        return 2
    for path, text in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    try:
        register(PROJECT_ID, project, replace=True)
    except RegistryError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"Project ready: {project}")
    print(f"  OpenCode provider URL: {base_url}")
    print(f"  model: {config.local.model}, context limit {config.local.max_context_tokens}")
    print(f"  registered as {PROJECT_ID}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
