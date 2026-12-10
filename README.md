<div align="center">

# Scopecraft

**A local-first AI assistant for ServiceNow developers.**

Answers come from a model running on your Mac, grounded in the official ServiceNow documentation for your release.
Optionally, bring your own cloud model: it is used only when you allow it, and only after confidential names and secrets have been redacted and you have approved the exact text.

![Version](https://img.shields.io/badge/version-0.1.0-blue)
![Platform](https://img.shields.io/badge/platform-macOS%20(Apple%20silicon)-lightgrey)
![Python](https://img.shields.io/badge/python-3.11%2B-3776AB)
![Local first](https://img.shields.io/badge/model-local%20first-2ea44f)

[Features](#features) ·
[How it works](#how-it-works) ·
[Quick start](#quick-start) ·
[Choosing models](#choosing-your-models) ·
[Commands](#commands) ·
[Security](#security-and-privacy) ·
[Limitations](#limitations)

</div>

---

> [!NOTE]
> Scopecraft is an independent project. It is not made by, endorsed by or affiliated with ServiceNow, and it is not ServiceNow's "Now Assist". ServiceNow is a trademark of ServiceNow, Inc.

## Features

- **Local by default.** Every request goes to a model you choose in LM Studio on your own Mac. Pick a main and an optional second local model, and switch between them per chat.
- **Grounded in the official docs.** `scopecraft vault sync` turns [ServiceNow's documentation repository](https://github.com/ServiceNow/ServiceNowDocs) for your release into Obsidian notes and a local search index. The assistant searches it through the `search_vault` tool, alongside your own notes.
- **Your own cloud model, optional.** No cloud provider is built in. Bring any provider with an OpenAI-compatible API and your own API key, or use none and keep everything local. When set up, hard or oversized requests can go to it, but only when the install and the project allow it, with names and secrets replaced by placeholders, and only after you approve the exact payload.
- **Project memory.** Decisions are recorded in an append-only log per project and drawn as an Obsidian Canvas mind map.
- **Self-checking setup.** `scopecraft doctor` checks every part of the install and tells you how to fix what it finds.

## How it works

```mermaid
flowchart TD
    A["OpenCode or OpenChamber<br/>(coding agent)"] --> P["Scopecraft proxy<br/>127.0.0.1:8787"]
    A -. "search_vault tool" .-> D[("Local docs index<br/>ServiceNow docs + your notes")]
    P -->|default| L["LM Studio<br/>local model"]
    P -->|"only if allowed,<br/>redacted and approved"| C["Your cloud model<br/>(optional)"]
```

The proxy sits between the agent and every model. It identifies the project behind each request and routes it:

1. **Local route (default).** The request goes to the local model in LM Studio.
2. **Cloud route.** Used only if you have set up a cloud provider, a rule applies, and cloud use is on for both the install and the project. A rule applies when you start a message with `/cloud`, the local model fails, the request is too large for it, or the message matches an architecture keyword. The proxy then:
   - replaces confidential names, hosts and secrets with placeholders;
   - shows you the exact redacted text in its terminal, and sends it only when you type `y`;
   - puts the real names back into the answer.

## Requirements

| Requirement | Details |
|---|---|
| **Mac** | Apple silicon (M1 or later), 16 GB of memory or more (24 GB for the recommended model), 20 GB of free disk space |
| **Software** | Homebrew, git, Python 3.11+, pipx, [LM Studio](https://lmstudio.ai), [OpenCode](https://opencode.ai) with or without the [OpenChamber](https://openchamber.dev) desktop app, and [Obsidian](https://obsidian.md) for reading the docs and mind maps |
| **Optional** | An account and API key at a cloud provider of your choice with an OpenAI-compatible API, for the cloud route |

## Quick start

The full, step-by-step guide is [`docs/setup.md`](docs/setup.md). It covers installing every tool, choosing a model, troubleshooting and removal. In short:

```bash
# 1. Get Scopecraft and install the command
git clone https://github.com/Hardik0602/Scopecraft.git ~/scopecraft
pipx install --pip-args="-c $HOME/scopecraft/constraints.txt" ~/scopecraft

# 2. Create the settings file (with LM Studio running and a model loaded). It asks for
#    your local models and, optionally, your cloud provider's API address and model id
scopecraft setup

# 3. Download the docs for your release and build the search index
scopecraft vault sync

# 4. Start the proxy (keep this terminal open: cloud approvals are asked here)
scopecraft proxy start

# 5. In another terminal: check the setup, then set up a project
scopecraft doctor
cd ~/my-project && scopecraft init
```

Then open the project in OpenCode or OpenChamber and pick a Scopecraft model. If you set up a cloud provider, store its API key in the macOS Keychain first, as [`docs/setup.md`](docs/setup.md) step 6 shows.

## Choosing your models

You decide which models Scopecraft uses, and you can change them any time with `scopecraft models set`:

- **Local models.** Any chat model LM Studio can run on your Mac: a main model and an optional second one, picked per chat. No model is built in: `scopecraft setup` lists what LM Studio serves and asks you to pick. Recommended: Gemma 4 26B A4B (about 15 GB, for 24 GB Macs) and Qwen2.5 Coder 14B (about 8 GB, for 16 GB Macs).
- **Cloud model (optional).** Any provider that offers an OpenAI-compatible API and a model that can call tools. You give `scopecraft setup` its API address and model id, and store your own API key in the macOS Keychain. No key or provider ships with Scopecraft, and without one nothing ever leaves your Mac.

> [!WARNING]
> **Test your models before relying on them.** Because you choose the models, answer quality, speed and limits vary with the model, your Mac and your provider's plan. Before real work, and after every model change, ask both the local and the cloud model a few questions whose answers you know, and run any code they write in a non-production instance. [`docs/setup.md`](docs/setup.md) step 11 has a short checklist.

## Commands

| Command | Description |
|---|---|
| `scopecraft setup` | Create the settings file: release, main and optional second local model, and your optional cloud provider and model |
| `scopecraft models` | Show the configured models; `scopecraft models set` changes them, including the cloud provider (`--cloud-url`, `--cloud`, `--no-cloud`); restart the proxy afterwards. In a chat, `/sc-models` shows them |
| `scopecraft doctor` | Check the whole setup and print fixes: config, LM Studio, proxy, cloud, vault, index, redaction profile and the current project |
| `scopecraft init` | Set up the current folder as a project (`opencode.json`, `AGENTS.md`, settings, decision log, mind map); rerun to change its settings |
| `scopecraft vault sync` | Build or update the docs vault and search index for `instance.release` |
| `scopecraft vault reindex` | Rebuild the search index, including your notes in `custom/` |
| `scopecraft vault search "<words>"` | Show what the assistant's docs search returns |
| `scopecraft proxy start` | Run the proxy in this terminal; cloud approvals are asked here |
| `scopecraft state add --type decision --summary "..."` | Record a project decision and redraw the mind map |
| `scopecraft mindmap update` | Redraw the mind map from the decision log |
| `scopecraft redact-preview <file>` | Show exactly what a cloud model would receive for a file; changes nothing |
| `scopecraft mcp serve` | Run the docs search tool; OpenCode starts it from `opencode.json` |

Every command has `--help`.

## Configuration

Global settings live in `~/.scopecraft/config.yaml`; every option is documented in [`config.example.yaml`](config.example.yaml). Each project has its own settings in `<project>/.scopecraft/`.

| What | Where |
|---|---|
| Global config, redaction profile, docs download, search index, project registry | `~/.scopecraft/` |
| Docs vault, your notes, project mind maps | `~/Obsidian/ServiceNowVault/` (`<release>/`, `custom/`, `projects/`) |
| Project settings, decision log, redaction map | `<project>/.scopecraft/` (git-ignored by default) |
| OpenCode config and assistant instructions | `<project>/opencode.json`, `<project>/AGENTS.md` |
| Your cloud API key | The macOS Keychain, item `scopecraft-cloud` (`cloud.apiKeyKeychainService`); the proxy reads it at start, and macOS asks you each time |

To keep a project entirely on your Mac, set `allowCloud: false` in its settings. To turn the cloud off everywhere, set `cloud.enabled: false`.

## Security and privacy

- **Only the proxy talks to a cloud model.** The project's `opencode.json` makes the proxy OpenCode's only model provider. A global OpenCode config with `provider.use` allow rules can override that, so `scopecraft doctor` checks what OpenCode actually offers in the project.
- **Fail closed.** Any redaction, mapping, policy, project-identification or approval error blocks the cloud call. Nothing is sent for a request whose project cannot be identified.
- **You see what leaves.** Every cloud request shows the redacted payload and the project's redaction settings, and waits for your approval. Use `scopecraft redact-preview` to check your own code ahead of time.
- **Tamper checks.** The proxy blocks the cloud for a project whose settings or redaction profile became less strict after it started (`settings_weakened`).
- **Text only.** Requests with images, audio, video or files are refused for the cloud route, not sent.
- **No secrets in the environment or logs.** The cloud key stays in the Keychain, and logs hold metadata only (project id, route, sizes, timings), never prompts, names or keys.
- **Pinned dependencies.** `constraints.txt` pins every library to the exact version that was tested and audited.

> [!IMPORTANT]
> Before using the cloud route with real client code, read your cloud provider's current terms (whether it trains on your prompts, how long it keeps them and where) and check that the client's contract allows sending redacted code to a third party. If it does not, set `allowCloud: false` for that project.

## Limitations

- **Redaction hides names and secrets, not logic.** The structure of your code, literal values, URL paths and JSON field names are sent as they are. If the logic itself is confidential, keep the project local. Secrets in a shape the patterns do not recognise can pass.
- **The instruction file is guidance, not enforcement.** `AGENTS.md` tells the assistant the rules; the proxy enforces redaction, routing and approval. The assistant may still skip a docs search or forget to record a decision.
- **Local models make mistakes.** The docs reduce invented classes and methods but do not eliminate them. Review and test every script in a non-production instance.
- **The docs are a snapshot.** Your vault changes only when you run `scopecraft vault sync`. The sync overwrites the release folders, so keep your own notes in `custom/`.
- **Cloud plans have limits.** Set `cloud.maxRequestsPerMinute`, `cloud.maxTokensPerMinute` and `cloud.maxTokensPerDay` to your plan's limits; the defaults are deliberately low. The proxy refuses a request that cannot fit before asking you to approve it.
- **Results depend on the models you choose.** Quality and speed vary by model and provider; test them before relying on them (see [Choosing your models](#choosing-your-models)).
- **OpenCode's own network use.** OpenCode downloads its model list from opencode.ai on every run. This is not a model call; [`docs/setup.md`](docs/setup.md) (end of step 11) shows how to turn it off.
- **Mind maps contain project decisions.** For confidential projects, keep the vault out of cloud-synced folders or set `mindmap.outputDir`.
- **Platform.** macOS on Apple silicon only. Supported versions: OpenCode 2.3.2 and 2.4.4, OpenChamber 2.7.3 and 2.8.2, and LM Studio 0.4.29.
- **Not included in 0.1.0.** Exporting Now SDK `explain` output, connecting to a ServiceNow instance, and Windows support.

## Documentation

| Document | Contents |
|---|---|
| [`docs/setup.md`](docs/setup.md) | Installation, daily use, troubleshooting and removal |
| [`config.example.yaml`](config.example.yaml) | Every global setting, with comments |
| [`CHANGELOG.md`](CHANGELOG.md) | What each version contains |

## Acknowledgements

The documentation that `scopecraft vault sync` downloads comes from [ServiceNow/ServiceNowDocs](https://github.com/ServiceNow/ServiceNowDocs). Scopecraft does not ship any of it; each user's sync downloads it directly.
