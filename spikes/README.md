# M0 feasibility spikes

Throwaway scripts that test the assumptions A1 to A14 in `docs/decisions.md`. They are not product code and nothing in `src/` may import them.

- Scripts here are committed. Everything they produce goes to `spikes/output/`, which git ignores.
- Python standard library only, unless a section says otherwise. Run them from the repo root with `python3`.
- Test data is synthetic only (see `.claude/skills/synthetic-test-data/SKILL.md`).
- No script reads `.env*`, `~/.snassist/` or the Keychain. The only script that uses a real key is S9, and it reads it from the environment variable you name, in a terminal you open yourself. Never run S9 against the real API from inside Claude Code.

| Spike | Script | Who runs it | Assumptions |
|---|---|---|---|
| S1 local model benchmark | `s1_local_bench/bench.py` | user (LM Studio) | A1 |
| S2 to S4 OpenCode stub (requests, prompt size, project id, slow responses) | `s2_stub_server.py`, `s2_opencode/` | user (OpenCode, OpenChamber) | A2, A3, A4, A13, A14 |
| S5 `search_vault` MCP tool | `s5_mcp_stub.py` | user (OpenCode) | A5 |
| S6 docs repo size, branches, empty files, sample searches | `s6_docs_repo.py` | Claude Code | A6, A7 |
| S7 link format | `s7_links.py` | Claude Code | A8 |
| S8 redaction prototype | `s8_redact.py` | Claude Code | A9 |
| S9 cloud model check | `s9_cloud/` | user (real key, own terminal) | A10, A12 |
| S10 NVIDIA terms | none | user reads, Claude summarizes | A11 |

Each spike's usage is in its script's `--help` and its docstring.

## S2 to S5 with OpenCode

Copy the test projects outside this repo first, so OpenCode does not read this repo's `CLAUDE.md` or skills:

```bash
cp -R spikes/s2_opencode ~/snassist-s2
```

Start the stub (add `--delay 150` or `--delay 150 --keepalive` for S4, `--call-tool search_vault` for S5,
`--replay-to-lmstudio http://127.0.0.1:1234/v1 --replay-model <id>` for exact token counts):

```bash
python3 spikes/s2_stub_server.py --port 8787
```

Then open `~/snassist-s2/proj-a` (or `proj-b`, `proj-header`, `proj-trim`) in OpenCode or OpenChamber.
Each request is printed and logged to `spikes/output/s2/requests.jsonl`.

To add the S5 MCP tool to a copied project, add this to its `opencode.json` (use the absolute path of this repo):

```json
"mcp": {"servers": {"snvault": {"type": "local", "command": ["python3", "/ABSOLUTE/PATH/servicenow-assist/spikes/s5_mcp_stub.py"]}}}
```

and append `{"action": "snvault_search_vault", "resource": "*", "effect": "allow"}` to its `permissions`.

## S1 local benchmark

Load the model with at least the configured context (16384, D3), start LM Studio's server, then run the
benchmark for 12 minutes. Keep the Mac otherwise idle so the heat reading means something.

```bash
lms load deepseek/deepseek-r1-0528-qwen3-8b --context-length 16384
```

```bash
lms server start
```

```bash
python3 spikes/s1_local_bench/bench.py --model deepseek/deepseek-r1-0528-qwen3-8b --minutes 12 --label r1-8b
```

Add `--tool-check` to run four tool-call probes (read, search_vault, edit, and a question that needs no tool) before the timed loop; results go to `toolcheck.json` and the summary.

Requests alternate between a short prompt and a long one (about 10K extra tokens of ServiceNow docs, a
different slice each time). Results: `spikes/output/s1/<run>/summary.txt`, `requests.csv`, `samples.csv`
and `answers.md`. To compare another model, load it the same way and rerun with its id and another `--label`.

## S1b docs check (local model with doc excerpts)

`spikes/s1_local_bench/rag_check.py` asks the 8 S1 questions again, each with the top 3 excerpts from the S6
index for a fixed per-question query, so every model sees the same docs. Check the excerpts without a model:

```bash
python3 spikes/s1_local_bench/rag_check.py --show-retrieval
```

Run one model (results in `spikes/output/s1/rag-<label>/answers.md`):

```bash
python3 spikes/s1_local_bench/rag_check.py --model qwen2.5-coder-14b-instruct-mlx --label qwen14b
```

## S9 cloud check (NVIDIA, OpenRouter and Groq, free tiers)

Run these in **your own terminal**, never inside Claude Code. Keys come from the Keychain into one terminal
only (D1); the scripts read the variable named in `spikes/s9_cloud/providers.json`, never print it, and scrub
it from error text. OpenRouter requests carry `provider.data_collection: "deny"` and stop before the free
daily cap (50 requests/day without credits); the scripts count requests per day in `spikes/output/s9/`.
Groq (`--provider groq`) is paced at 4 requests a minute to stay under its free 8,000 tokens a minute.

1. Probe which models answer and call a tool: `probe_models.py --provider nvidia` / `--provider openrouter`.
2. Run the 20 prompts on the best model per provider: `run_prompts.py --provider <p> --model <id>`.
3. Optional, NVIDIA only: find the rate limit with `run_prompts.py --provider nvidia --model <id> --burst 45`.
4. `score.py` summarizes all runs into `spikes/output/s9/summary.txt` (no network, no key).
