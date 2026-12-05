# Execution Plan: Building Scopecraft with Claude Code

Claude Code is used only to build the project. The finished tool runs on OpenChamber/OpenCode, LM Studio and a cloud API key (Groq for now, D5). Read `docs/DEVELOPMENT_GUIDE.md` for the specification of each part; this file says in what order to do the work and how to run each session.

Nothing here gives time estimates. Size labels (S, M, L) are rough relative effort only.

---

## 1. Before you start

**On your Mac**
- Claude Code installed and signed in. Run it on the Mac, not a cloud sandbox: the spikes need your LM Studio, OpenCode, OpenChamber and network.
- Python 3.11 or newer, git, and `make`.
- LM Studio with a local MLX model downloaded (M0 chose Gemma 4 26B A4B, about 15 GB; fallback Qwen2.5 Coder 14B, about 8 GB).
- OpenCode and OpenChamber installed.
- Obsidian installed.
- A Groq API key from console.groq.com/keys (D5). **Do not export it in your shell profile** (`~/.zshrc`, `~/.zprofile`): Claude Code inherits your shell environment, and permission rules cannot block every command that could read a variable. Keep the key in the macOS Keychain, set to ask before every read; the proxy reads it from there at start (`cloud.apiKeyKeychainService`, M9). A key exported in a terminal can be read by other programs of the user (M9, F7), so export it only for a user-run spike script, in a terminal you close right after:
  ```
  security add-generic-password -s groq -a "$USER" -T "" -w   # once; asks for the key; every later read asks you
  ```

**Decide now (you can change later)**
- Your ServiceNow release (for `instance.release`; currently `brazil`), and check that the docs repo has that branch: `git ls-remote --heads https://github.com/ServiceNow/ServiceNowDocs.git`. If the branch has another name, map it with `docs.branchMap`.
- ~~A project name.~~ Chosen in M0: Scopecraft, CLI `scopecraft` (D7). The working title "ServiceNow Assist" was close to ServiceNow's own "Now Assist" product. Renaming later touches the CLI name, so decide before M1 if you can (Q5 in `docs/decisions.md`).

## 2. Create the repo (once)

Use a folder name without spaces; spaces break `make` and many shell scripts.

```
mkdir servicenow-assist && cd servicenow-assist
git init
```

Put the files from this package in place:

```
CLAUDE.md
.gitignore
.claude/settings.json
.claude/skills/start-milestone/SKILL.md
.claude/skills/finish-milestone/SKILL.md
.claude/skills/security-review/SKILL.md
.claude/skills/record-decision/SKILL.md
.claude/skills/docs-sync/SKILL.md
.claude/skills/synthetic-test-data/SKILL.md
config.example.yaml
templates/AGENTS.md
docs/DEVELOPMENT_GUIDE.md
docs/PROJECT_OVERVIEW.md
docs/EXECUTION_PLAN.md
docs/decisions.md
```

Then:

```
git status                       # only the files above
git add .
git commit -m "Add project spec, instructions, skills and templates"
```

Do this before any key or config file exists, so `.gitignore` is in force from the first commit. In Claude Code, run `/permissions` once and check that the allow, ask and deny rules from `.claude/settings.json` show up; the rule syntax may differ between versions. Type `/` and check that `start-milestone`, `finish-milestone` and `security-review` are listed. The deny rules reduce accidents. They are not a sandbox.

## 3. How every session runs

1. Open Claude Code in the repo folder, in plan mode.
2. Run `/start-milestone M<N>`. Claude reads `CLAUDE.md`, the guide, this plan and `docs/decisions.md`, then proposes a plan.
3. Read the plan. Correct it. Approve it.
4. Claude implements with tests and runs `make check` (available from M1).
5. Run `/finish-milestone M<N>`. Claude checks each acceptance criterion, updates `docs/decisions.md`, and lists what it could not run.
6. Read the diff yourself. Run the commands Claude gives you for anything it could not run (LM Studio, OpenCode, the real API).
7. Commit. Clear the chat context before the next milestone; the repo is the memory.

Rules for you:
- Synthetic data only until M5, M6 and M9 pass. No real client code, names or URLs in tests, prompts or fixtures.
- Review redaction (M5), proxy and approval (M6) yourself, then run `/security-review` in a fresh session.
- If a spike disproves an assumption, stop and decide before building on it.

## 4. The plan, in order

### Phase 0: prove the risky assumptions (M0, no product code)

Some items need your hands; Claude Code can write throwaway scripts for the rest (in `spikes/`; results go in `spikes/output/`, which is git-ignored). Record every result in `docs/decisions.md`.

| Spike | Who runs it | Pass means | If it fails |
|---|---|---|---|
| S1 Local model benchmark: tokens per second, memory, heat over 10+ minutes on a ServiceNow scripting prompt | You (LM Studio), Claude writes the prompt set | You find the speed and quality usable. Set your own bar; as a starting point, replies start within a few seconds and stay steady for 10 minutes | Try a smaller model or a shorter context; if nothing is usable, local-first needs a rethink |
| S2 OpenCode with a custom provider pointed at a stub server that logs every request; record the token size of the first request (A13) and whether a per-project base URL or header reaches the stub (A14) | Claude writes the stub; you run OpenCode | You can see every request OpenCode sends; its base prompt leaves room in `local.maxContextTokens`; a per-project URL or header works | Find the provider config syntax in OpenCode's docs; if custom providers are not possible, stop. If the prompt is too big, raise `maxContextTokens` or pick a model with a longer context. If per-project routing is impossible, decide another way to identify projects before M4 |
| S3 Bypass check: does OpenCode send any other model calls (titles, summaries, sub-agents)? | Same stub | All calls reach the stub, or the extra calls can be disabled or routed | If some calls cannot be routed, redaction cannot be guaranteed; decide whether to accept this or choose another harness |
| S4 Approval pause: how long OpenCode and OpenChamber wait on a slow response | Same stub with a delay | They wait at least the approval timeout, or a retry path works | Shorten the timeout, send keep-alive data, or use the "waiting, please retry" error path |
| S5 `search_vault` as an MCP tool registered in OpenCode | You and Claude | OpenCode lists and calls the tool | Fall back to injecting retrieved context in the proxy |
| S6 Docs repo: size, branch list (is `brazil` there?), empty-file count, 10 sample searches; Obsidian speed with the real file count | Claude writes a script; you open the result in Obsidian | Size is workable and Obsidian is responsive | Sparse checkout, exclude sections, keep only the active release |
| S7 Link format: can raw-GitHub links convert to relative links? | Claude | Conversion works on a sample | Leave links as they are; accept that internal links open on the web |
| S8 Redaction prototype on synthetic scripts | Claude writes it; you review the leak report | Zero seeded identifiers or secrets in the output | Improve patterns; if logic leaks cannot be contained, say so in the README |
| S9 Cloud model check: call `nvidia/nemotron-3-super-120b-a12b` with 20 synthetic ServiceNow prompts, including tool calls; record latency and the rate limit you hit; find the HTTP status for Kimi, Ultra and GLM | You run the real calls in a terminal with the key loaded (never inside Claude Code); Claude writes the script and scores the results you paste back | Good answers, working tool calls, usable speed | Try another provider through `baseUrl`; keep sensitive projects local-only |
| S10 NVIDIA terms: read the current terms for the free endpoints on production use and prompt data | You | You are comfortable with the stated terms for your use | Do not use it on client work; switch provider or keep projects local-only |

**Gate to leave Phase 0:** every assumption in `docs/decisions.md` is marked confirmed, changed or rejected; you have chosen a local model and a cloud model; and you have accepted or changed the proposed answers to the open design questions due by M1 (Q1, Q5).

### Phase 1: foundation (M1 to M4)

| Milestone | Size | Outcome |
|---|---|---|
| M1 Skeleton and config | M | Repo layout, tooling, `make check`, global and project config models and validation, basic `scopecraft doctor` |
| M2 Vault sync | L | `scopecraft vault sync` builds the Obsidian vault for your release from the config; exclude patterns, `custom/` untouched |
| M3 Retrieval | M | Search index including `custom/` notes, `vault search`, `vault reindex`, the `search_vault` MCP tool |
| M4 Proxy, local only | M | OpenCode runs a normal coding session through the proxy against LM Studio, with streaming and tool calls; requests are matched to their project |

**Gate to leave Phase 1:** you can open a real session in OpenChamber, ask a ServiceNow question, see the assistant search the vault and answer with the local model. No cloud involved yet.

### Phase 2: safety and cloud (M5 and M6)

| Milestone | Size | Outcome |
|---|---|---|
| M5 Redaction engine | L | Detection, placeholders, restore (including streaming), second-pass secret scan, fail-closed, `redact-preview` |
| M6 Routing, cloud fallback and approval | L | Routing rules (on the latest user message only), cloud client (Groq) with rate and token limits and retry, approval in terminal and web modes, project opt-out |

**Gate to leave Phase 2 (nothing confidential before this):** the seeded-leak test shows zero leaks; every error path blocks; `allowCloud: false` and an unidentified project provably make no outbound call; with approval on, nothing is sent before approval; a real session survives an approval pause or the documented retry works. You have reviewed this code yourself and had a `/security-review` pass.

### Phase 3: project memory and packaging (M7 and M8)

| Milestone | Size | Outcome |
|---|---|---|
| M7 State and mind map | M | `scopecraft init`, `scopecraft state add`, append-only log, Obsidian Canvas mind map in the vault |
| M8 Integration and docs | M | `docs/setup.md`, README with honest limits, templates and overview in sync with the real commands |

**Gate:** a fresh machine, following `docs/setup.md` only, reaches a working session. (Moved to future scope by the user on 2026-11-29, D18: Phase 3 closed without it; the run is in the ideas list in `docs/decisions.md`.)

### Phase 4: hardening (M9)

Threat review against the security checklist in the guide, dependency audit, log review for leaks, error-message review, performance pass on the Mac.

**Gate for real client work:** M5, M6 and M9 pass, and you have read the cloud provider's current terms (Groq, A11) and the client's contract allows sending redacted code to it. Otherwise set `allowCloud: false` for that project.

## 5. Prompts to start each session

The skills replace these prompts. Use the prompts only if a skill does not load.

**M0** (same as `/start-milestone M0`)
> Read CLAUDE.md, docs/DEVELOPMENT_GUIDE.md, docs/EXECUTION_PLAN.md and docs/decisions.md. We are on M0, the feasibility spikes. Do not write product code. For each spike S1 to S10, tell me what throwaway script or prompt set you will write, what I must run myself on my Mac, and what output to paste back. Then wait for my approval.

**M1 to M9** (same as `/start-milestone M<N>`)
> Read CLAUDE.md, docs/DEVELOPMENT_GUIDE.md, docs/EXECUTION_PLAN.md and docs/decisions.md. We are on M<N>. State the milestone in two or three sentences, list the acceptance criteria, propose a plan with the files you will create, and list anything you cannot verify without my machine. Do not write code until I approve.

**After a milestone, in a fresh session (same as `/security-review`; for M5, M6, M9)**
> Read the security checklist in docs/DEVELOPMENT_GUIDE.md section 9 and review this diff only. List any path where unredacted or unapproved content could reach a cloud endpoint, any place a secret could be logged, and any test that was weakened. Do not change code.

## 6. Keeping it honest

- Update `docs/decisions.md` at the end of every session (`/finish-milestone` does this).
- Update `templates/AGENTS.md`, `config.example.yaml` and `docs/PROJECT_OVERVIEW.md` whenever a command or config key changes.
- Never merge a milestone with failing `make check`.
- If Claude says something works, ask for the command it ran and the output it saw.
- If Claude Code starts working on a later milestone without being asked, stop it and bring it back to the current one.

## 7. After the build: daily use and maintenance

- **Setup:** follow `docs/setup.md`; it installs the `scopecraft` command with pipx (it must be on PATH, because the assistant runs it too).
- **Start:** LM Studio server, then `scopecraft proxy start` in its own terminal (allow the Keychain prompt if you use the cloud), then open the project in OpenChamber.
- **Update Scopecraft:** `git pull` in the source folder, then `pipx install --force --pip-args="-c <source folder>/constraints.txt" <source folder>` (the exact versions tested, M9); `scopecraft doctor` checks the result.
- **New project:** `scopecraft init` in the project folder and answer its questions (they are saved in `.scopecraft/project.json`); it writes `opencode.json` and copies `AGENTS.md` when they are missing (existing ones are left alone and the OpenCode entries are printed), and creates the mind map under `projects/<projectName>/` in the vault. Then `scopecraft doctor` in the folder checks that OpenCode offers only the proxy's model.
- **Project history:** check that `scopecraft state add` entries appear (the assistant records them); `scopecraft mindmap update` rebuilds the map.
- **Change a project setting:** rerun `scopecraft init` or edit `.scopecraft/project.json`. If the change makes the cloud less strict (not confidential, cloud on, fewer names in the redaction profile), restart the proxy: until then it blocks the cloud for that project (`settings_weakened`).
- **Change release:** edit `instance.release` in `~/.scopecraft/config.yaml`, then `scopecraft vault sync`.
- **Add your own knowledge:** put notes in `<vault>/custom/`, then `scopecraft vault reindex`. Check what the assistant will find with `scopecraft vault search "<words>"`.
- **Leave out parts of the official docs:** set `docs.exclude`, then `scopecraft vault sync`.
- **Check what the cloud would see:** `scopecraft redact-preview <file>` in the project folder (after editing the redaction profile, too).
- **Monthly:** `scopecraft vault sync`; `scopecraft doctor` warns when the vault is old.
- **Dependencies (in the source folder, M9):** `make audit` checks the pinned versions in `constraints.txt` for known vulnerabilities (needs pipx and the network). To move to newer versions: `make lock`, `make install`, `make check`, `make audit`, then update the pipx install as above.
- **Model changes:** `scopecraft models set` changes the main and second local model and `cloud.model` (it keeps the config's comments and updates each project's `opencode.json`); restart the proxy afterwards. Edit `fallbackModels` in the config by hand. Change a cloud model after a direct test call works; then, with the proxy running, `scopecraft doctor` checks that the provider lists it (D23).
- **Ask for the cloud:** start a message with `/cloud`; approve the exact redacted payload in the proxy's terminal (`y`) or, in web mode, on `http://127.0.0.1:8787/approve` with the code the proxy's terminal shows. No answer within `cloud.approvalTimeoutSeconds` is a denial.

## 8. Known open items

- ~~Whether the docs repo has a `brazil` branch.~~ Yes (M0, D2).
- ~~Final project name.~~ Scopecraft (D7).
- ~~Whether `nemotron-3-super-120b-a12b` is good enough, and why the other NVIDIA models fail.~~ They were retired (HTTP 410); Groq `openai/gpt-oss-120b` tested best (M0, A10, D5).
- ~~NVIDIA's terms and prompt data handling for the free endpoints.~~ Not acceptable for client work (A11); provider switched to Groq (D5).
- ~~How the proxy handles Groq's free-plan token limits for large requests (Q8, M6).~~ Measured and built in M6 (D14).
- ~~Whether OpenCode tolerates the approval pause, and whether it can be fully routed through the proxy.~~ Yes with the project config (A3 in M4, A4 in M6); `scopecraft doctor` checks the routing per project (M8).
- ~~Whether OpenCode's base prompt fits the local context (A13), and how the proxy identifies each project (A14).~~ Answered in M0: fits only when trimmed, context raised to 16384 (D3); project id in the provider URL works (A14).