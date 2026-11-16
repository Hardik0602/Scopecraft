# Decisions and spike results

Record every spike result and design decision here, with evidence (numbers, commands run, HTTP statuses, dates). Newest first within each section. Mark each assumption **confirmed**, **changed** or **rejected**.

## Phase 0 assumptions

| # | Assumption | Status | Evidence | Date |
|---|---|---|---|---|
| A1 | A 7B to 14B 4-bit MLX model runs at acceptable speed and heat on the MacBook Air M5 (24GB) | open | | |
| A2 | OpenCode can use a custom OpenAI-compatible provider pointed at the proxy | open | | |
| A3 | OpenCode makes no model calls that bypass the proxy (titles, summaries, sub-agents) | open | | |
| A4 | OpenCode and OpenChamber tolerate a pending request while waiting for approval | open | | |
| A5 | OpenCode can register the `search_vault` MCP tool | open | | |
| A6 | The ServiceNowDocs repo is a workable size, has the user's release branch (`brazil`), and has an acceptable empty-file rate | open | | |
| A7 | Obsidian stays responsive with the real number of notes | open | | |
| A8 | Absolute raw-GitHub links in the docs can be converted to relative links | open | | |
| A9 | Redaction on synthetic ServiceNow scripts leaks nothing seeded | open | | |
| A10 | `nvidia/nemotron-3-super-120b-a12b` gives good ServiceNow answers and handles tool calls through the proxy | open | | |
| A11 | NVIDIA's free-endpoint terms allow the intended use; prompt data handling is acceptable | open | | |
| A12 | `https://integrate.api.nvidia.com/v1` is the correct base URL and the key works with it | open | | |
| A13 | OpenCode's system prompt plus tool definitions plus a typical turn fit in `local.maxContextTokens` with room for an answer (measure with the S2 stub: token count of the first request) | open | | |
| A14 | OpenCode accepts a per-project provider base URL (or custom header) in a project's `opencode.json`, so the proxy can tell which project each request comes from | open | | |

## Cloud model status (user-confirmed)

| Model ID | Status | HTTP status or note | Date |
|---|---|---|---|
| `nvidia/nemotron-3-super-120b-a12b` | working | | |
| `moonshotai/kimi-k3` | not working | cause unknown | |
| `nvidia/nemotron-3-ultra-550b-a55b` | not confirmed | | |
| `z-ai/glm-5.3` | not confirmed | | |

## Open design questions (decide before the milestone shown)

| # | Question | Proposed answer | Decide by |
|---|---|---|---|
| Q1 | Where do project settings live? | `.snassist/project.json` only; `snassist init` asks for the values; `templates/AGENTS.md` section 1 only says where to read them | M1 |
| Q2 | How does the proxy identify the project for a request (see A14)? | `snassist init` assigns a `projectId` and the project's OpenCode provider uses `http://127.0.0.1:8787/p/<projectId>/v1`; unknown or missing project = local only, cloud blocked | M4 |
| Q3 | What do `user_request` and `complex_architecture` match against? | The latest user message only, never the system prompt or history, so one `/cloud` does not send every later turn to the cloud | M6 |
| Q4 | Where does the redaction profile with company terms live? | `~/.snassist/redaction/default.yaml`, per-project override via `redactionProfilePath` in `project.json`; only `redaction/default.example.yaml` is in the repo | M5 |
| Q5 | Final project and CLI name (working title is close to ServiceNow's "Now Assist") | | M1 |

## Decisions

_None yet._

## Ideas for later (outside the current milestone)

_None yet._