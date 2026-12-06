# Scopecraft: Project Overview

*A local-first AI development assistant for ServiceNow developers.*

> **Status:** Built and tested through milestone M11 (see `docs/decisions.md` for the evidence); the setup guide in `docs/setup.md` was followed on a second Mac on 2026-12-04 to a working session, after the fixes in D22 (that Mac already had Homebrew, git and Obsidian). The hardening milestone (M9: threat review, dependency audit, log and error review, performance) is done, and sixteen independent security reviews (M9 to M11) had no blocking finding; use the cloud route with real client code only if the provider's terms and the client's contract allow sending redacted code (otherwise `allowCloud: false`).
>
> **Independence notice:** "Scopecraft" is the project name (chosen in M0, D7; the working title was "ServiceNow Assist"). This is an independent project. It is not made by, endorsed by, or affiliated with ServiceNow, and it is not ServiceNow's own "Now Assist" product. ServiceNow is a trademark of ServiceNow, Inc.

---

## 1. The Problem

ServiceNow developers increasingly want AI help with scripting, flows, integrations and architecture. Two things get in the way:

1. **Confidentiality.** Real projects contain customer-specific table names, field names, instance URLs, credentials and business logic. Pasting that into a cloud AI tool may breach a client contract or security policy.
2. **Accuracy.** General AI models often get ServiceNow details wrong, such as invented API methods or advice for the wrong release, because platform behavior changes between releases.

## 2. The Idea

Run the AI **on the developer's own computer** by default, give it a **local copy of the official ServiceNow documentation** for the right release, and put a **safety gate** in front of any cloud model so that, when the cloud is genuinely needed, sensitive details are masked first and the developer can review what is sent.

* **Local first.** A model runs on the developer's Mac. Day-to-day questions are answered locally.
* **Grounded in official docs.** The assistant looks things up in a local, release-specific copy of the documentation instead of guessing.
* **Controlled cloud fallback.** For hard problems the assistant can use a stronger cloud model, but only through a gate that redacts sensitive data and, by default, asks the developer to approve the exact text before it leaves. Cloud use can be switched off globally or per project.

## 3. Who It Is For

ServiceNow developers, architects and administrators, especially those on confidential, sensitive or commercial projects who want AI support while limiting what is exposed.

## 4. What You Get

| Capability | What it means in practice |
|---|---|
| **Local AI assistant** | Ask for Business Rules, Script Includes, client scripts, flows, integration designs and reviews, answered by a model running on your machine |
| **Release-aware knowledge** | A local vault of ServiceNow documentation built for the release your instance runs; you set the release once in a config file |
| **Conditional redaction** | For confidential projects, custom table prefixes, company-specific fields, hostnames, instance URLs, credentials and secrets are replaced by placeholders before any cloud call, then restored in the answer |
| **Hybrid routing** | Local by default; escalates to a cloud model on clear rules (you ask with `/cloud`, the local model fails, the request is too large, or your latest message is a complex architecture task) |
| **Project history** | Each project keeps an append-only log of decisions and a generated mind map, so the assistant can pick up context between sessions |
| **Coding standards built in** | The assistant is instructed to follow ServiceNow best practices (scoped apps, no hardcoded values, GlideRecord/GlideAjax practices, ACL awareness) and to flag security, performance and upgrade-safety concerns |

## 5. How It Works

```
 Developer  (OpenChamber web/desktop UI, or OpenCode in the terminal)
        |
        v
 +-----------------------------------+
 |  Local proxy (the single gate)    |
 |   - identifies the project        |
 |   - reads your settings           |
 |   - chooses local or cloud        |
 |   - redacts / restores sensitive  |
 |     names on cloud calls          |
 |   - asks you to approve cloud     |
 |     payloads (by default)         |
 +----------+------------------+-----+
            |                  |
            v                  v
   Local model            Cloud model
   (LM Studio, MLX)       (only when a rule triggers
   default                 and the project allows it)

 Documentation lookups: the assistant searches the local vault
 (a fast local index over markdown notes) through a search tool.
```

**The building blocks**

* **OpenCode** is an open-source AI coding agent that runs in the terminal. **OpenChamber** is a web and desktop interface for it. They are the same agent and the same sessions; use whichever you prefer.
* **LM Studio** runs open models locally on Apple Silicon through Apple's MLX framework and offers them over an OpenAI-compatible API. The proxy loads the model a chat needs in LM Studio and, when two models do not fit in memory together, unloads the other one first, so you can switch models per chat without managing LM Studio by hand.
* **The local proxy** is a small Python service. The agent talks only to the proxy, so redaction and routing cannot be skipped by the agent. Each project talks to the proxy through its own address, so the proxy knows which project's settings apply. The proxy, not the instruction file, is what enforces the safety rules.
* **The knowledge vault** is a folder of markdown notes built from ServiceNow's official documentation repository for LLM use (Apache 2.0 licensed, one branch per release family, republished by ServiceNow roughly monthly). A local search index on top keeps lookups fast. The vault is an Obsidian vault: a normal folder of markdown notes that you browse and search in Obsidian. The assistant reads the files and a local index directly, so Obsidian does not need to be running for it to work.
* **The config files** hold the settings: a global file (`~/.scopecraft/config.yaml`) with the ServiceNow release and model settings, and a per-project file (`.scopecraft/project.json`) written by `scopecraft init` with that project's confidentiality and cloud settings. A command reads the global file to build or update the vault. The vault only changes when you run that command.
* **The instruction file** (`AGENTS.md`) in each project tells the assistant the coding standards and working rules. It guides behavior; it does not enforce anything, and it holds no settings.
* **The project history** is a decision log (the source of truth) plus a mind map generated from it. The mind map is for the human; the assistant reads the log.

### A typical session

1. The developer starts LM Studio's local server and the proxy, then opens the project in OpenChamber or OpenCode.
2. They ask, for example, "Design an asynchronous Business Rule that creates a task when an incident is escalated."
3. The assistant searches the vault for the configured release, then drafts the answer and code with the local model.
4. If a routing rule calls for a stronger model and the project allows it, the proxy masks sensitive names and **pauses to ask for approval** (in the proxy's terminal, or on a small local web page). If approved, it sends the masked text and restores the real names in the reply. If denied, or if nobody answers before the timeout, nothing is sent.
5. The developer gets the answer. The assistant records the key decision with a command that also regenerates the mind map.

### The mind map

A script generates the mind map from the decision log as an Obsidian Canvas file (`.canvas`) inside the same Obsidian vault as the documentation, under `projects/<projectName>/`. Documentation and project maps are viewed in one app, and map nodes can link to documentation notes. The script creates the file without Obsidian; Obsidian is the viewer.

The documentation lives in a folder per release and is managed by the sync command. Your own notes go in a `custom/` folder that the sync never touches but the search index includes. The mind maps live in `projects/` and are never touched by the sync.

## 6. Privacy and Safety Model

* **Local by default.** Questions go to the local model unless a routing rule triggers a cloud call.
* **Cloud fallback is on by default and can be turned off.** Set `allowCloud: false` for a project (in `.scopecraft/project.json`), or disable cloud globally, to keep everything local.
* **Unknown project means local only.** If the proxy cannot tell which project a request belongs to, or the project's settings are missing or invalid, the request never goes to the cloud.
* **Redaction before cloud.** Sensitive identifiers become reversible placeholders; the mapping stays on the developer's machine.
* **Fail closed.** If redaction fails for any reason, the cloud call is blocked rather than sent. So is a cloud call from a project whose redaction map (the list of real names behind the placeholders) could be committed to git: add `.scopecraft/` to the project's `.gitignore`.
* **Approval (default on).** The developer sees the exact redacted text and approves it before it leaves. This can be turned off in the config; if it is, redaction still applies.
* **Secrets stay out of files.** The proxy reads the API key straight from the macOS Keychain when it starts (macOS asks you to allow it), so it is never in a program's environment, where other programs could read it, never stored in config and never committed to git. Your company-specific redaction terms live in `~/.scopecraft/`, outside any repository.
* **Project mind maps share your Obsidian vault.** They contain project decisions, so for confidential projects do not keep that vault in a cloud-synced folder, or write the maps to a separate vault with a config setting.

**What redaction cannot do.** Redaction hides names and secrets. It cannot hide *proprietary business logic*, because the logic itself is what the model needs to read. For work where the logic is the confidential part, keep the project local-only. Redaction reduces risk; it does not guarantee zero leakage. Only text can be checked: a request that contains images, audio, video or attached files is never sent to the cloud, and neither is one whose tool names contain a confidential name (unless that exact name is in the profile's allowlist).

## 7. Requirements and Setup

**Requirements**
* An Apple Silicon Mac (the design targets a MacBook Air with 24GB of memory). Tested in M0: Gemma 4 26B A4B (a mixture-of-experts model, about 15 GB) gave the best speed and answers on 24GB; Qwen2.5 Coder 14B (about 8 GB) is the lighter fallback.
* LM Studio, OpenCode, OpenChamber, Python 3.11 or newer, and git. Obsidian is used to browse the documentation vault and view project mind maps.
* Optionally, an API key for a cloud model provider. The default is Groq, which serves open models through an OpenAI-compatible interface and has a free plan; the default model is `openai/gpt-oss-120b`, the best of the cloud models tested in Phase 0. Groq was chosen over NVIDIA's free hosted API because NVIDIA's free terms rule out confidential (client) data and allow it to use prompts to improve its models.

**One-time setup, in order** (the exact commands and checks are in `docs/setup.md`)
1. Install the tools above, then install the `scopecraft` command with `pipx`, so both you and the assistant can run it.
2. Download the local model named in `local.model` (default Gemma 4 26B A4B, `google/gemma-4-26b-a4b-qat`; Qwen2.5 Coder 14B if memory is tight; `local.model` must be the id LM Studio's server lists) in LM Studio, load it with a context length of at least `local.maxContextTokens` (default 16384), and start its local server.
3. Run `scopecraft setup`: it creates the config file (`~/.scopecraft/config.yaml`) with your release and three model names (a main and an optional second local model, picked from what LM Studio serves, and the cloud model), and the redaction profile (`~/.scopecraft/redaction/default.yaml`). Add your company terms to the profile; check it with `scopecraft redact-preview <file>`. Change the models any time with `scopecraft models set` (then restart the proxy); in a chat, `/sc-models` shows them.
4. If using a cloud model, create an API key (for Groq, at console.groq.com/keys), and store it in the macOS Keychain under the service named by `cloud.apiKeyKeychainService` (default `groq`), set to ask before every read; never export it in a terminal or your shell profile.
5. Run `scopecraft vault sync` to build the documentation vault and its search index for your release, then open that folder as a vault in Obsidian.
6. Start the proxy with `scopecraft proxy start` in its own terminal (it reads the cloud key from the Keychain, and macOS asks you to allow it); it runs until Ctrl-C, listens only on 127.0.0.1 by default, says where the key came from, asks for cloud approvals in that terminal (or, with `cloud.approvalMode: web`, on a page at `http://127.0.0.1:8787/approve` that needs the code the terminal shows), and prints one metadata-only line per request. With the proxy running, `scopecraft doctor` checks that the cloud provider lists your models.
7. Run `scopecraft doctor` to check the whole setup.

**Per project:** run `scopecraft init` in the project folder and answer its questions (confidential or not, cloud allowed or not, app scope, release). It saves them in `.scopecraft/project.json` (git-ignored by default), creates the decision log and the mind map, and, when they are missing, writes the project's OpenCode config (`opencode.json`: the proxy as the only model provider, the trimmed tool set and the documentation search tool) and copies the instruction file `AGENTS.md`. Existing files are never changed; the OpenCode entries are printed instead. Running `scopecraft doctor` in the project then checks that OpenCode offers no model except the proxy's, so nothing can bypass redaction and approval. The assistant records decisions with `scopecraft state add`, which also updates the mind map; `scopecraft mindmap update` rebuilds it. Then open the folder in OpenChamber or OpenCode.

**Where things live:** global settings in `~/.scopecraft/` (config, redaction profile, docs cache, search index); the Obsidian vault at `~/Obsidian/ServiceNowVault` by default (official docs per release, your `custom/` notes, and project mind maps under `projects/`); per-project files in each project's `.scopecraft/` folder (project settings, decision log, redaction map); API keys only in the Keychain or an environment variable set where the proxy runs. Nothing needs a system folder.

## 8. Roadmap

**Phase 0: prove the risky assumptions**
* Measure a local model's speed, memory use and heat on a fanless laptop.
* Confirm the agent can be pointed at the proxy, that all traffic, including tool output, goes through it, that its base prompt fits the local model's context, and that the proxy can tell projects apart.
* Check the documentation repository's size, available release branches and quality.
* Test the redaction on synthetic scripts and measure leaks.
* Confirm the approval prompt works without the agent timing out.
* Test cloud models on synthetic ServiceNow prompts, including tool calls, and choose the default (done: Groq `openai/gpt-oss-120b`).
* Check the cloud provider's current terms on production use and prompt data.

**Phases 1 to 4: working product**
* Foundation: config, documentation vault builder, local search over the vault, proxy with the local model.
* Safety and cloud: redaction, routing, approval.
* Project history and generated mind map; agent integration and instruction file; setup guide.
* Hardening: security review, dependency audit, performance pass.

**Later**
* Deploying to a development instance through ServiceNow's SDK, REST, or an MCP server, with human approval before any write.
* Generated tests using the Automated Test Framework.
* Web and mobile dashboards.

## 9. Limitations (stated plainly)

* A small local model is weaker than a cloud model on complex design work. That is why the fallback exists.
* Redaction cannot hide proprietary business logic (see section 6).
* The documentation is a snapshot. ServiceNow republishes it roughly monthly, your vault updates only when you sync, and it may lag your instance.
* The instruction file guides the assistant but does not enforce anything; the proxy enforces redaction, routing and approval.
* The assistant can edit files, the project's settings included. The proxy blocks the cloud for a project whose settings or redaction profile got less strict since it started, until it is restarted, and each approval shows the project's redaction settings.
* Recording decisions in the project history depends on the assistant following its instructions, so check that entries appear.
* All generated code must be reviewed and tested in a non-production instance before use.
* The free cloud plan (Groq) has tight limits: about 30 requests and 8,000 tokens a minute and 200,000 tokens a day, which is roughly one large request a minute and a few dozen a day; large requests may not fit at all. The proxy refuses a request that cannot fit before asking you to approve it, and counts the last 24 hours. Groq's terms say it does not train on your prompts and keeps nothing by default except abuse and reliability logs for up to 30 days, with data processed in the US. Check that each client's contract allows sending redacted code to a third party, and keep sensitive projects local-only.
* A very large vault can make Obsidian slow to open and index. One release is about 52,800 notes (397 MB for brazil), which Obsidian indexed in under 2 minutes in testing; keep only the release you use in the vault. The search index for it is about 390 MB, kept outside the vault.
* The project depends on third-party tools (OpenCode, OpenChamber, LM Studio, Obsidian) that change over time, and was tested on one setup (MacBook Air, 24 GB, OpenCode 2.3.2, OpenChamber 2.7.3). OpenCode itself connects to opencode.ai on every run to download its model list (identified in M9); that is not a model call through the proxy, and two optional environment settings in `docs/setup.md` stop it.

## 10. Frequently Asked Questions

**Is this a ServiceNow product?** No. It is an independent project that uses ServiceNow's publicly available documentation repository.

**Does my code go to the cloud?** Only if a routing rule triggers escalation and the project allows cloud use. Then it is redacted first, and by default you approve the exact text before it is sent.

**Can I make sure nothing ever leaves my machine?** Yes. Set the project (`allowCloud: false` in `.scopecraft/project.json`) or the whole install (`cloud.enabled: false`) to local-only.

**Is the knowledge vault slow because it is plain files?** No. The files are the stored form; a local search index gives fast lookups. The main speed limit is the local model, so only a few relevant chunks are given to it at a time.

**Do I need Obsidian?** It is the viewer for both the documentation vault and the project mind maps, so you will want it. The assistant itself reads the files and the local index directly and does not need Obsidian running.

**Which ServiceNow release does it support?** Whichever releases the documentation repository publishes. You set your release once in the config file.

**What happens when my instance upgrades?** Change the release in the config and re-run the vault command. The new release's vault is built next to the old one.

**How do I change the release, or add or remove knowledge?** Release: edit `instance.release` in `~/.scopecraft/config.yaml`, then run `scopecraft vault sync`. Your own notes: add or delete markdown files in the vault's `custom/` folder, then run `scopecraft vault reindex`; search results label them as your own notes, never as official documentation. To see what the assistant will find, run `scopecraft vault search "<words>"`. Leave parts of the official docs out: set `docs.exclude` in the config, then run `scopecraft vault sync`. Do not hand-edit files in the release folders; the sync owns them and can overwrite changes. A project can pin its own release with `snRelease` in `.scopecraft/project.json`; null means it follows the global config.

**Does it connect to my ServiceNow instance?** Not in the first version. Direct instance integration is a later phase and will require human approval for any write.

## 11. Summary

Scopecraft combines a local model, release-specific official documentation, and a redacting, approval-gated path to cloud models, so ServiceNow developers can get AI help grounded in the right docs while limiting what is exposed. Its limits are listed above and in the README; the hardening milestone (M9) is still to come.