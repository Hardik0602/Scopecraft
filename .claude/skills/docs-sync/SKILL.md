---
name: docs-sync
description: Use whenever a scopecraft CLI command, flag, config key, default, file path or user-visible behavior is added, renamed, removed or changed. Updates every document that mentions it in the same change.
---

# Keep the docs in sync

These files describe the same commands and config keys and must agree:

| File | What it holds |
|---|---|
| `docs/DEVELOPMENT_GUIDE.md` | spec: section 5 gitignore, 6 config, 7.x components, 7.8 CLI table, 7.9 setup |
| `docs/PROJECT_OVERVIEW.md` | user-facing description, setup (section 7), FAQ (section 10) |
| `docs/EXECUTION_PLAN.md` | section 7, daily use and maintenance |
| `config.example.yaml` | every global config key, with a comment |
| `templates/AGENTS.md` | product file copied into user projects: commands the assistant runs, settings it reads |
| `src/scopecraft/config/models.py` | pydantic models (the real source of truth once M1 exists) |
| `docs/setup.md`, `README.md` | from M8 on |

## Steps
1. List the exact old and new names (e.g. `cloud.approvalTimeoutSeconds`, `scopecraft vault reindex`).
2. `grep -rn "<old name>"` across the repo, including `templates/` and `config.example.yaml`. Update every hit.
3. If a config key changed, check that `config.example.yaml`, guide section 6 and `models.py` list the same keys, types and defaults.
4. If a project setting changed, check that `.scopecraft/project.json` (guide section 6), `scopecraft init` and `templates/AGENTS.md` section 1 agree. `project.json` is the only place project settings live; AGENTS.md only says where to read them.
5. `templates/AGENTS.md` is read by a different assistant (OpenCode with a small local model). Keep its wording short and literal, and never put build instructions in it.
6. Report the list of files changed.