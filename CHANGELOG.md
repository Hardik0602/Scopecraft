# Changelog

All notable changes to Scopecraft. Dates are when a version was tagged. The design decisions behind each item (D1 to D25) are in `docs/decisions.md`; the security reviews are in `docs/threat-review.md`.

## 0.1.0 (unreleased)

The first version: a local-first AI assistant for ServiceNow developers, built in milestones M0 to M12 and used on one Mac. To install it, follow `docs/setup.md`.

### What it does
- **A local model first.** OpenCode or OpenChamber talk to a small proxy (`scopecraft proxy start`) that sends requests to a model in LM Studio on your Mac. The proxy chooses the model; the agent cannot reach any other model.
- **Two local models, one per chat.** `scopecraft setup` asks for a main and a second local model (no model is built in: it lists what LM Studio serves and suggests one) and, optionally, a cloud model at the provider of your choice. `scopecraft models` shows them, `scopecraft models set` changes them, and `/sc-models` in a chat shows them. Pick either local model per chat; the proxy loads it in LM Studio and swaps it with the other one when both do not fit.
- **Fast chat titles on any model.** Background requests (chat titles, summaries) ask LM Studio for no "thinking" (`local.backgroundRequest`). A model that refuses that gets them as before.
- **Official ServiceNow documentation, searched locally.** `scopecraft vault sync` turns ServiceNow's documentation repository for your release into an Obsidian vault with a search index. The assistant searches it through the `search_vault` tool; `scopecraft vault search` shows what it finds, and your own notes in `custom/` are included and labelled as yours.
- **Your own cloud model, only when you ask, and only with approval.** No cloud provider is built in: you choose any OpenAI-compatible provider and use your own API key, and until you set one up everything stays local. Start a message with `/cloud`, or let a rule send a too-long request or an architecture question. Before anything leaves your Mac the proxy:
  - replaces confidential names, hosts and secrets with placeholders (your list in `~/.scopecraft/redaction/default.yaml`; check a file with `scopecraft redact-preview`);
  - shows you the exact text in its terminal and sends it only after you type `y`;
  - puts the real names back in the answer.

  Your API key is read from the macOS Keychain. Cloud use is off for any project with `allowCloud: false`, and for any request whose project cannot be identified.
- **Project history.** `scopecraft init` sets up a project; the assistant records decisions with `scopecraft state add` in an append-only log, and `scopecraft mindmap update` draws them as an Obsidian Canvas mind map.
- **Checks.** `scopecraft doctor` checks the settings, LM Studio, the proxy, the cloud key and models, the docs vault and index, and the project's OpenCode settings.

### Security
- Seventeen independent security reviews (M9 to M12) found no blocking issue; every finding was fixed or accepted in writing (`docs/threat-review.md`).
- Exact dependency versions in `constraints.txt`; `make audit` found no known vulnerabilities.
- Logs hold metadata only (project id, route, sizes, timings), never prompts, names or keys.

### Removed before release
- The web approval page (`cloud.approvalMode: web`): approval is in the proxy's terminal only (D25).

### Known limits
- A local model can still name a class or method that does not exist; check important details against the documentation.
- Apple Silicon Macs with 16 GB of memory or more only.
- Cloud plans have limits; set `cloud.maxRequestsPerMinute`, `cloud.maxTokensPerMinute` and `cloud.maxTokensPerDay` to yours (the defaults are deliberately low).
- You choose the local and cloud models, so quality and speed vary: test them before relying on them (`docs/setup.md`, step 11).
- Redaction hides names and secrets, not business logic. Keep projects whose logic is confidential local-only.
- Tested with OpenCode 2.3.2 and 2.4.4, OpenChamber 2.7.3 and 2.8.2, and LM Studio 0.4.29; newer versions may change.
- `docs/setup.md` was followed on a second Mac on 2026-12-04, before M10 changed several steps; a fully fresh Mac is still untested.
