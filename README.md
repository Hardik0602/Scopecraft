# Scopecraft

A local-first AI assistant for ServiceNow developers. It runs a model on your Mac, looks answers up in a local copy of the official ServiceNow documentation for your release, and puts a redacting, approval-gated proxy in front of any cloud model.

> **Independence notice.** Scopecraft is an independent project. It is not made by, endorsed by or affiliated with ServiceNow, and it is not ServiceNow's "Now Assist". ServiceNow is a trademark of ServiceNow, Inc.

> **Status.** Milestones M0 to M9 are built and tested, plus M10 (post-M9: you choose the main local, second local and cloud model with `scopecraft setup` and `scopecraft models set`, pick either local model per chat, and the proxy loads and swaps them in LM Studio) and M11 (chat titles and summaries come back quickly on "thinking" models too). `docs/setup.md` was followed on a second Mac on 2026-12-04 to a working session, after the fixes in D22 (`docs/test-reports/2026-12-04-ai-helper/`). The hardening milestone (M9: threat review in `docs/threat-review.md`, pinned and audited dependencies, log and error review, performance pass) is done; sixteen independent security reviews (M9 to M11) found no blocking issue. **Before using the cloud route with real client code**, read your cloud provider's current terms and check that the client's contract allows sending redacted code to it; otherwise set `allowCloud: false` for that project (or `cloud.enabled: false` everywhere).

## How it works

```
OpenChamber or OpenCode (the coding agent)
        |
        v
scopecraft proxy, 127.0.0.1:8787   identifies the project, routes local or cloud,
        |                 |        redacts and restores names, asks you to approve
        v                 v
LM Studio (local,     your own cloud model, only when a rule asks for it,
default)              the project allows it, and you approve the redacted text

Docs: the agent calls the `search_vault` tool, which searches a local index of the
ServiceNow docs (markdown notes in an Obsidian vault).
```

- **Local by default.** Requests go to the local model you pick in LM Studio (none is built in; Gemma 4 26B A4B was tested and is suggested for 24 GB Macs).
- **Docs for your release.** `scopecraft vault sync` turns ServiceNow's documentation repository for LLMs ([ServiceNow/ServiceNowDocs](https://github.com/ServiceNow/ServiceNowDocs), Apache 2.0) into Obsidian notes and a SQLite search index.
- **Controlled cloud fallback.** A request goes to the cloud only when you start a message with `/cloud`, the local model fails, the request is too large for the local model, or your message matches an architecture keyword, and only if cloud use is on for the install and the project. The proxy then replaces confidential names and secrets with placeholders, shows you the exact text, and sends it only when you approve. Placeholders are restored in the answer.
- **Project history.** `scopecraft state add` appends decisions to the project's log and redraws an Obsidian Canvas mind map.

## Getting started

Follow [`docs/setup.md`](docs/setup.md). It installs the tools, the `scopecraft` command, the local model, the config, the docs vault and the proxy, then sets up a project and checks a first session.

## Commands

| Command | What it does |
|---|---|
| `scopecraft setup` | Creates the settings file: release and the three models (main local, optional second local, cloud), picked from what LM Studio serves |
| `scopecraft models` / `models set` | Shows or changes the three models; then restart the proxy. In a chat, `/sc-models` shows them |
| `scopecraft doctor` | Checks the whole setup and prints fixes: config, LM Studio, proxy, cloud, vault, index, redaction profile, the current project, its redaction map and its OpenCode config |
| `scopecraft init` | Sets up the current folder as a project (settings, registry, state, mind map, `opencode.json`, `AGENTS.md`); rerun to change settings |
| `scopecraft vault sync` | Builds or updates the docs vault and search index for `instance.release` |
| `scopecraft vault reindex` | Rebuilds the search index, including your notes in `custom/` |
| `scopecraft vault search "<words>"` | Shows what the assistant's docs search returns |
| `scopecraft proxy start` | Runs the proxy in this terminal; cloud approvals are asked here |
| `scopecraft state add --type decision --summary "..."` | Records a project decision and redraws the mind map |
| `scopecraft mindmap update` | Redraws the mind map from the state file |
| `scopecraft redact-preview <file>` | Shows what a cloud model would receive for a file; changes nothing |
| `scopecraft mcp serve` | The docs search tool; OpenCode starts it (from `opencode.json`) |

Every command has `--help`.

## Limits, stated plainly

- **The instruction file does not enforce anything.** `AGENTS.md` tells the assistant the rules; the proxy is what enforces redaction, routing and approval. The assistant can still ignore an instruction, forget to search the docs, or forget to record a decision, so check that state entries appear.
- **Redaction cannot hide business logic.** It replaces names, hosts, emails, IP addresses, sys_ids, home-folder user names and secrets. The logic of your code, literal values (a cost-center code, a threshold), URL paths and JSON field names go through as they are. If the logic is the confidential part, keep the project local only. Redaction reduces risk; it does not guarantee that nothing confidential leaves. Secrets in a shape the patterns do not know (for example a short random password under a name that is not secret-like) can pass; use `scopecraft redact-preview` to check your own code.
- **The assistant can edit files, including the project's settings.** The proxy blocks the cloud for a project whose settings or redaction profile got less strict since it started (`settings_weakened`, until you restart it), and every approval shows the project's redaction settings. Read the payload before you approve.
- **Only text goes to the cloud.** A request with images, audio, video or files, or with a confidential name in a tool name, is refused, not sent.
- **The proxy can only protect what goes through it.** The project's `opencode.json` makes the proxy OpenCode's only model provider, but a global OpenCode config with `provider.use` allow rules overrides it. `scopecraft doctor` checks what OpenCode really offers in the project. OpenCode itself also connects to opencode.ai on every run to download its model list; that is not a model call through Scopecraft, and two optional settings in `docs/setup.md` (end of step 11) stop it.
- **The local model gets ServiceNow details wrong sometimes.** It invents methods less often with the docs, but not never. Review and test every script in a non-production instance.
- **The docs are a snapshot.** ServiceNow republishes them about monthly; your vault changes only when you run `scopecraft vault sync`. The sync owns the release folders and overwrites hand edits there; put your own notes in `custom/`.
- **Cloud plans have limits.** Set `cloud.maxRequestsPerMinute`, `cloud.maxTokensPerMinute` and `cloud.maxTokensPerDay` to your plan's limits (the defaults are deliberately low). The proxy refuses a request that cannot fit before asking you to approve it. Its daily count starts again when the proxy restarts.
- **Third-party terms.** You choose the cloud provider and use your own key. Read its terms (whether it trains on your prompts, how long it keeps them and where). Check that each client's contract allows sending redacted code to a third party; if not, set `allowCloud: false` for that project.
- **Test your models.** You pick the local and cloud models, so quality and speed vary. Test both on questions you know the answers to before relying on them (`docs/setup.md`, step 11).
- **Mind maps hold project decisions.** They sit in your Obsidian vault by default; for confidential projects keep that vault out of cloud-synced folders or set `mindmap.outputDir`. `scopecraft init` warns when it can tell.
- **Tested on two setups.** Apple Silicon Macs with 24 GB (M5), OpenCode 2.3.2 and 2.4.4, OpenChamber 2.7.3 and 2.8.2, and LM Studio 0.4.29 with Gemma 4 26B A4B. Cloud approval is in the proxy's terminal (`y` or `n`), tested with real sessions; the web approval page was removed in M12 (D25). `docs/setup.md` was followed by a tester on a second Mac (local only, no cloud key; `docs/test-reports/2026-12-04-ai-helper/`), but that Mac already had Homebrew, git and Python, so a truly fresh Mac is still untested and some steps or app labels may not match what you see.
- **Not built:** the Now SDK `explain` export (`docs.includeNowSdkExplain` is accepted but only prints a notice), connections to a ServiceNow instance, and Windows support.

## Where things live

| What | Where |
|---|---|
| Global config, redaction profile, docs clone, search index, project registry | `~/.scopecraft/` |
| Docs vault, your notes, project mind maps | `~/Obsidian/ServiceNowVault/` (`<release>/`, `custom/`, `projects/`) |
| Project settings, decision log, redaction map | `<project>/.scopecraft/` (git-ignored by default) |
| OpenCode config and assistant instructions | `<project>/opencode.json`, `<project>/AGENTS.md` |
| Cloud key | the macOS Keychain; the proxy reads it at start, and macOS asks you each time (`cloud.apiKeyKeychainService`) |

## Documentation

- [`docs/setup.md`](docs/setup.md): setup, daily use, troubleshooting
- [`docs/PROJECT_OVERVIEW.md`](docs/PROJECT_OVERVIEW.md): what the project is and why
- [`docs/DEVELOPMENT_GUIDE.md`](docs/DEVELOPMENT_GUIDE.md): the build specification
- [`docs/decisions.md`](docs/decisions.md): test results and design decisions, with evidence
- [`config.example.yaml`](config.example.yaml): every global setting, with comments

Developing Scopecraft itself: `make install` (the exact versions in `constraints.txt`), then `make check` (lint, type check, tests). `make lock` re-resolves the versions; run `make check` and `make audit` (known vulnerabilities, needs pipx and the network) after it.
