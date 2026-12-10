# Threat review (M9)

A review of Scopecraft against the security checklist in `docs/DEVELOPMENT_GUIDE.md` §9, done in M9 (started 2026-11-29 on commit `d44d495`). It lists what must be protected, where untrusted input enters, what proves each checklist item, and what was found. Findings are fixed in M9 step 2; each fix gets a regression test that fails on the old code.

Every test cited as `tests/<file>.py::<name>` is checked to exist by `tests/unit/test_threat_review_refs.py`, so this file cannot silently point at a test that was renamed or removed.

## 1. Method

- Read the proxy (`proxy/app.py`, `router.py`, `cloud_route.py`, `cloud.py`, `cloud_client.py` key handling, `approval*.py`), the config loader, every `subprocess` call in `src/`, every place that writes a file, and every place that builds a network client.
- Checked these questions by experiment rather than by reading alone:
  - With a scratch git repo whose `.git/config` sets `core.fsmonitor` to a script, does a git command the proxy runs execute the script, and does the script see the proxy's environment? (Section 5, F1.)
  - Scanned all of the git history for secret-shaped strings with Scopecraft's own secret patterns (`redaction/secrets.py`), printing only file, kind and a masked prefix. All 45 named key shapes (Groq, NVIDIA, AWS, GitHub, OpenAI-style, Slack, private keys) carry a `FAKE`/`EXAMPLE` marker; the generic "secret assignment" hits are placeholders, `$(security ...)` commands and code. No tracked file matches the secret or local-data rules in `.gitignore` (`git ls-files -ci --exclude-standard` is empty; only `redaction/default.example.yaml` is tracked under `redaction/`).
- Not covered by this review: the code of OpenCode, OpenChamber, LM Studio and Obsidian; the provider's side; the Mac itself (FileVault, other users).

## 2. Assets

| Asset | Where it lives | Who may see it |
|---|---|---|
| Cloud API key | the proxy's process environment (exported in the proxy's terminal from the Keychain) and its memory | the proxy only; never the agent, logs or files |
| Confidential project content (client code, names, hosts) | the project folder; requests the agent sends to the proxy | the local model; the cloud only redacted and approved |
| Redaction map (every confidential original seen in a project) | `.scopecraft/redaction.map.json`, 0600, git-ignored | the proxy (and the user) |
| Redaction profile (company terms) | `~/.scopecraft/redaction/default.yaml` or the project's `redactionProfilePath` | the proxy and `redact-preview` |
| Approval payloads | proxy memory while the user decides | the user, in the proxy's terminal (the approval page was removed in M12, D25) |
| Project decisions (state and mind map) | `.scopecraft/state.json`, the Canvas file in the vault | the user, the agent, Obsidian |
| The routing guarantee | `opencode.json` in the project (provider, pinned agents, deny policies) | — |

## 3. Trust boundaries and entry points

| Entry point | Who can reach it | Main controls |
|---|---|---|
| Proxy HTTP (`/p/<id>/v1/...`, `/v1/...`) | any process on this Mac; a web page through the browser | loopback bind, `Host` check (DNS rebinding), cross-site guard (`Origin`, `application/json`), optional `proxy.localToken` |
| ~~Approval page (`/approve`, web mode)~~ | any process on this Mac; a web page | removed in M12 (D25); `/approve` now answers 404 |
| Terminal approval prompt | the person at the proxy's terminal; text inside payloads | `y`/`yes` only, 1 s type-ahead guard, control and format characters escaped |
| `GET /cloud/status` | any process on this Mac | `Host` check, refuses `Origin`/`Sec-Fetch-Site` from web pages, never the key or content |
| `scopecraft mcp serve` (stdio) | OpenCode, on behalf of the model | query words quoted (no FTS5 syntax), no query text logged, results labelled by source |
| Files the agent can write (it has edit and shell tools) | the model, and anything that steers it (docs text, tool output, file content) | proxy rereads `project.json` per request; `opencode.json` checked by `scopecraft doctor`; see F1, F2 |
| Docs content (the public ServiceNowDocs repo) and custom notes | upstream authors, the user | treated as data: content triggers read only the latest user message; notes reach the agent as tool results |
| `vault sync` git work | GitHub (the docs repo's content) | https only, no credentials in the URL, `GIT_TERMINAL_PROMPT=0`, clone config written by git itself, path and symlink guards |
| Cloud provider replies | the provider | only OpenAI fields kept, placeholders restored only if this request sent them, invented placeholders in tool calls refused |

## 4. Checklist (guide §9)

Status: **holds** (proved by the cited tests and code), **finding** (see section 5), or **open** (later M9 step).

| # | Item | Status | Evidence |
|---|---|---|---|
| 1 | No code path sends unredacted confidential content to a cloud endpoint | holds (F2 fixed) | `proxy/cloud_route.py` `run_cloud` redacts before anything else; `tests/integration/test_proxy_cloud_route.py::test_leak_corpus_through_the_proxy`, `tests/integration/test_redaction_leaks.py::test_zero_leaks_and_exact_round_trip`. F2: the agent can weaken the project's redaction settings |
| 2 | Cloud impossible when `allowCloud` is false, cloud disabled, or project unidentified | holds | `proxy/router.py` `cloud_block_code`; `tests/integration/test_proxy_cloud_route.py::test_blocked_cloud_never_reaches_the_cloud`, `tests/integration/test_proxy_app.py::test_no_project_id_is_served_locally_and_blocked`, `tests/integration/test_proxy_app.py::test_cloud_disabled_marks_every_project_blocked`, `tests/integration/test_proxy_cloud_route.py::test_project_turned_off_during_approval_sends_nothing` |
| 3 | Missing or invalid `project.json` or redaction profile never results in a cloud call | holds | `tests/unit/test_project_identification.py::test_missing_project_json`, `tests/unit/test_project_identification.py::test_schema_invalid`, `tests/unit/test_redaction_payload.py::test_confidential_project_without_a_valid_profile_blocks`, `tests/integration/test_proxy_cloud_route.py::test_invalid_profile_blocks` |
| 4 | Redaction or approval failures block the call | holds | `tests/unit/test_redaction_payload.py::test_any_internal_error_blocks_and_saves_nothing`, `tests/unit/test_proxy_approval.py::test_front_end_failure_is_an_error`, `tests/integration/test_proxy_cloud_route.py::test_no_front_end_means_nothing_is_sent`, `tests/integration/test_proxy_cloud_route.py::test_map_not_git_ignored_blocks` |
| 5 | With approval on, nothing is sent before explicit approval; denial and timeout send nothing | holds | `tests/integration/test_proxy_cloud_route.py::test_nothing_is_sent_before_approval`, `tests/integration/test_proxy_cloud_route.py::test_denial_sends_nothing`, `tests/integration/test_proxy_cloud_route.py::test_timeout_sends_nothing`, `tests/unit/test_proxy_approval_terminal.py::test_typeahead_does_not_approve_the_next_request` (the web page's code check went with the page, M12) |
| 6 | Routing content triggers read only the latest user message | holds, with F5 | `tests/unit/test_proxy_routing_rules.py::test_marker_in_history_only_stays_local`, `tests/unit/test_proxy_routing_rules.py::test_marker_outside_user_messages_is_ignored`, `tests/unit/test_proxy_routing_rules.py::test_keyword_in_system_history_or_tool_output_stays_local`, `tests/integration/test_proxy_cloud_route.py::test_cloud_marker_in_history_only_stays_local` |
| 7 | Redaction covers tool calls, tool results, history and attachments | holds | `tests/unit/test_redaction_payload.py::test_every_part_of_the_request_is_redacted`, `tests/integration/test_redaction_leaks.py::test_zero_leaks_and_exact_round_trip` (each corpus file in every request position) |
| 8 | The proxy binds to loopback only by default and loads no external resources (the approval page was removed in M12, D25) | holds | `tests/unit/test_models.py::test_listen_non_loopback_rejected_unless_allowed`, `tests/integration/test_proxy_app.py::test_non_loopback_host_header_is_rejected`, `tests/integration/test_proxy_cloud_route.py::test_cross_site_requests_are_refused`, `tests/integration/test_proxy_app.py::test_the_approval_page_is_gone` |
| 9 | No secrets in config, logs, state, the vault or git history; map is 0600; profiles outside the repo | holds (F1, F4 fixed; F7 open) | config: `tests/unit/test_models.py::test_literal_key_anywhere_is_rejected`; logs: `tests/integration/test_proxy_app.py::test_logs_never_contain_prompts_replies_or_tool_arguments`, `tests/unit/test_logging.py::test_content_never_reaches_the_log`; state: `tests/unit/test_state_store.py::test_secrets_are_rejected_without_echoing_them`; map: `tests/unit/test_redaction_mapping.py::test_map_file_is_private`, `tests/unit/test_redaction_mapping.py::test_secrets_are_never_persisted`; history: section 1 scan; profile inside a git tree warns (`config/loader.py` `effective_config`). F1: the key can reach a git hook. F4: other private files' modes are untested |
| 10 | Logs hold metadata only; approval payloads exist only in memory | holds (F9 fixed) | `util/logging.py` whitelists fields and values; `tests/unit/test_logging.py::test_values_of_the_wrong_shape_are_dropped`; payload dropped once decided: `tests/unit/test_proxy_approval.py::test_approve`; the leak corpus through 13 routes and error paths leaves nothing in any logger, stdout or stderr: `tests/integration/test_proxy_cloud_route.py::test_no_log_line_or_terminal_output_holds_content` (section 8) |
| 11 | Vault sync cannot write or delete outside its release folder, and never touches `custom/`, `projects/`, `.obsidian/` or `mindmap.outputDir` | holds | `tests/integration/test_vault_sync.py::test_protected_folders_never_touched`, `tests/integration/test_vault_sync.py::test_tampered_manifest_cannot_delete_outside_release`, `tests/integration/test_vault_sync.py::test_symlinked_folder_in_release_is_refused`, `tests/unit/test_vault_layout.py::test_unsafe_relpaths_rejected`, `tests/unit/test_vault_layout.py::test_mindmap_output_inside_release_rejected` |
| 12 | Search results label `custom` notes as the user's own | holds | `tests/unit/test_vault_search.py::test_custom_notes_are_labelled`, `tests/unit/test_vault_search.py::test_files_that_are_not_indexed_are_never_found` |
| 13 | `scopecraft init` warns when a confidential project's mind map would sit in a cloud-synced folder | holds | `tests/unit/test_project_init.py::test_cloud_sync_warning_for_confidential_projects_only`, `tests/unit/test_mindmap.py::test_cloud_sync_markers`, `tests/unit/test_mindmap.py::test_icloud_settings_are_read_from_finder` |
| 14 | Mind-map output is valid JSON, with all text from state entries safely encoded | holds | `tests/unit/test_mindmap.py::test_seeded_fuzz_always_gives_valid_json`, `tests/unit/test_mindmap.py::test_markdown_in_state_text_is_shown_literally` |
| 15 | Documentation and tool content is data; it cannot change routing, redaction or approval | holds (F2 fixed) | routing: item 6; search queries cannot inject FTS5 syntax: `tests/unit/test_vault_search.py::test_query_text_is_never_fts_syntax`; payload text cannot rewrite the approval prompt: `tests/unit/test_proxy_approval_terminal.py::test_describe_escapes_the_payload`; placeholder-shaped input blocks: `tests/integration/test_proxy_cloud_route.py::test_placeholder_in_input_blocks`. F2: content that steers the agent can make it edit the project's settings |
| 16 | Dependencies pinned and audited | holds | `constraints.txt` (exact pins, `make lock`): `tests/unit/test_constraints.py::test_every_dependency_is_pinned_within_its_range`; `make audit` clean on PyPI and OSV (section 7); no network on import: `tests/unit/test_no_network_on_import.py::test_importing_scopecraft_opens_no_connection`; FastAPI telemetry off: `tests/integration/test_proxy_app.py::test_fastapi_telemetry_is_off_even_when_the_environment_asks` (F8) |
| — | Guide §2 rule 3: the proxy is the only egress to cloud models | holds | only `proxy/cloud_client.py` reads `cloud.baseUrl` or builds a client for it: `tests/unit/test_cloud_egress.py::test_only_the_cloud_client_can_reach_the_cloud` (F3) |

## 5. Findings

| # | Severity | Finding | Status |
|---|---|---|---|
| F1 | high | Git hooks in a project can read the cloud key | fixed (step 2) |
| F2 | medium | The agent can weaken a project's cloud settings | fixed with options (a) and (b), user decision 2026-11-29 |
| F3 | low | Nothing enforces "only the proxy calls the cloud" | fixed (step 2) |
| F4 | low | File modes of private files other than the map and registry are untested | fixed (step 2) |
| F5 | info | Keyword trigger also reads text attached to the user's message | accepted |
| F6 | info | OpenCode's temp folder in the system prompt is not redacted | accepted |
| F7 | **high** | Another process of the same user CAN read the proxy's environment, cloud key included | fixed 2026-12-03 (D20): the proxy reads the key from the Keychain; checked on the Mac |
| F8 | low | FastAPI's built-in OpenTelemetry could be switched on from the environment | fixed (step 4) |
| F9 | medium | An unexpected exception in a proxy handler reached uvicorn, which prints its message | fixed (step 5) |
| F10 | info | OpenCode downloads its model catalog from `opencode.ai` on every run | documented as an optional setting (user decision 2026-11-30); both setup.md checks print 0 on the user's Mac; an OpenChamber question with it is open |

### F1: git hooks in a project can read the cloud key (high)

On every cloud request the proxy runs `git rev-parse --show-toplevel` in the folders of the redaction map and the redaction profile (`util/paths.py` `git_work_tree`, called from `config/loader.py` `effective_config` and `proxy/cloud.py` `check_map_ignored`) and `git check-ignore` in the project's repo. These child processes inherit the proxy's whole environment, which holds the cloud key. Git reads the project repo's own `.git/config`, and `core.fsmonitor` there names a program git runs.

Reproduced on 2026-11-29 (git 2.56.1) in a scratch repo with a fake key: with `core.fsmonitor` set to a script, `FAKE_KEY=sk-fake-123 git -C <repo> check-ignore -q -- <map>` ran the script and the script wrote `FAKE_KEY=sk-fake-123` to a file.

Anything that can write the project's `.git/config` can therefore get the key: the agent itself (it has shell and edit tools, and text in docs, tool output or files can steer it), or any tool the user runs in the project. The design keeps the key away from the agent (guide §2 rule 1, D1); this breaks that. The macOS notification (`osascript`, web mode) also inherits the environment, though it runs a fixed program.

Fix (step 2): the proxy removes the key's variable from its own environment as soon as it has read it, so no child process can inherit it; every `subprocess` call in `src/` gets an environment without `cloud.apiKeyEnv` (defence in depth for commands run where the key is set, such as doctor's `opencode models`); git commands run in a project folder pass `-c core.fsmonitor=false`. Regression test: a project repo with an fsmonitor hook; the cloud route runs, and the hook neither runs nor sees the key.

**Fixed (2026-11-29):** `util/childenv.py` (`child_env`, `PROJECT_GIT_OPTIONS`); the loader hides `cloud.apiKeyEnv` whenever it loads the global config; all 7 `subprocess` calls in `src/` pass `env=childenv.child_env()`; `proxy start` calls `proxy/cloud_client.forget_key` after the cloud client read the key. Tests (each fails on the old code except the check of the checker): `tests/unit/test_childenv.py::test_a_project_fsmonitor_hook_never_runs_during_the_cloud_checks`, `tests/unit/test_childenv.py::test_project_git_calls_get_no_key_and_no_fsmonitor`, `tests/unit/test_childenv.py::test_docs_git_gets_no_key`, `tests/unit/test_childenv.py::test_loading_the_config_hides_the_key_variable`, `tests/unit/test_cli_proxy.py::test_start_takes_the_cloud_key_out_of_its_environment`; check of the checker: `tests/unit/test_childenv.py::test_the_hook_test_would_catch_the_old_behaviour`. F7 decides whether the key must also leave the proxy's initial environment.

### F2: the agent can weaken a project's cloud settings (medium; the user decides, choice D)

The proxy reads `project.json` again on every request (guide §6a), and the agent can edit it. By changing `isConfidential` to false, pointing `redactionProfilePath` at a profile with no company terms (or a file that does not exist), or setting `allowCloud: true`, the next cloud request is redacted with the built-in rules only: company terms would reach the approval prompt unredacted. The global `~/.scopecraft/config.yaml` is read only when the proxy starts, and `proxy start` prints `approval OFF` when `cloud.requireApproval` is false, so a change there needs a restart the user would see.

What still holds: approval is on by default and the prompt shows the exact payload, so the user can see company terms in it before anything is sent. What does not: the prompt does not say that the project's redaction settings changed.

Options (not built; the user decides):

- (a) The approval prompt and page show the project's redaction settings (confidential or not, which profile, how many terms) and say plainly when they differ from what the proxy saw the first time it served that project.
- (b) The proxy refuses the cloud route for a project whose settings got weaker since the proxy first saw them (confidential to not, another profile, a profile with fewer terms), until the user restarts the proxy or runs a command to accept the change.
- (c) `scopecraft init` writes OpenCode rules that deny the agent's edit tools on `.scopecraft/**` and `opencode.json` **[VALIDATE]** whether OpenCode 2.3.2 permissions take path patterns. The shell tool can still write the files, so this only stops accidents.

Recommended: (a) and (b).

**Fixed with (a) and (b) (user decision 2026-11-29):** `proxy/settings_guard.py`. The proxy records each identified project's settings on its first request (also while the cloud is blocked, so a project first seen with `allowCloud: false` cannot be switched on unnoticed) and compares every later request and the recheck after approval. Weaker settings block the cloud with `settings_weakened` and a message naming what changed (settings and counts only) and how to accept it (restart the proxy). Profiles are compared by what they cover, not by path, and cached by content hash. Every approval (terminal; web was removed in M12) shows the redaction settings and any change that is not weaker. Tests: `tests/unit/test_settings_guard.py::test_weaker_settings_are_found`, `tests/unit/test_settings_guard.py::test_an_edit_of_the_same_size_is_seen`, `tests/integration/test_proxy_cloud_route.py::test_weakened_profile_blocks_the_cloud_until_restart`, `tests/integration/test_proxy_cloud_route.py::test_project_made_non_confidential_blocks_the_cloud`, `tests/integration/test_proxy_cloud_route.py::test_cloud_turned_on_after_the_first_request_needs_a_restart`, `tests/integration/test_proxy_cloud_route.py::test_settings_weakened_during_approval_send_nothing`, `tests/integration/test_proxy_cloud_route.py::test_the_approval_shows_the_redaction_settings_and_stronger_changes` (all five fail on the old code), `tests/unit/test_proxy_approval_terminal.py::test_describe_shows_the_redaction_settings`, `test_proxy_approval_web.py` test_page_shows_the_redaction_settings_escaped (removed in M12).

Still possible, and accepted: settings weakened *before* the proxy first serves the project (the approval shows them), and a project registered after the proxy started, which has nothing to compare with (since the security review its approval starts with a `NEW PROJECT` line; with `cloud.requireApproval: false` nothing else stops it). **Corrected after the security review (finding 1):** the first version judged one read of the profile file and redaction did another, so a profile swapped between the two reads in a loop could pass with approval off. The cloud route now judges the profile redaction actually used (`RedactionResult.profile`), before approval; `tests/integration/test_proxy_cloud_route.py::test_a_profile_swapped_between_reads_is_judged_by_what_redaction_used`. The global `config.yaml` is read only at `proxy start`, which prints `approval OFF` when approval is off.

### F3: nothing enforces "only the proxy calls the cloud" (low)

Today only `proxy/cloud_client.py` reads `cloud.baseUrl` and builds an HTTP client for it, but a later change could add another one without any test failing. **Fixed:** `tests/unit/test_cloud_egress.py::test_only_the_cloud_client_can_reach_the_cloud`, with `tests/unit/test_cloud_egress.py::test_the_checker_catches_another_path_to_the_cloud`. The fix as planned: a structural test that fails if any other module under `src/` reads `cloud.base_url`, `cloud.api_key_env` from the environment, or creates an HTTP client outside `proxy/cloud_client.py`, `proxy/upstream.py` (LM Studio) and `doctor.py` (local probes).

### F4: file modes of private files are only partly tested (low)

`project.json`, `state.json`, the mind map and the search index are written through `util/fsutil.write_atomic` (`mkstemp`, so 0600) or with an explicit 0600, and folders under `~/.scopecraft/` are created 0700. Only the map, the registry, the state file and the index had tests for this. **Fixed:** `tests/unit/test_project_init.py::test_private_files_are_readable_only_by_the_user` (project.json, state, mind map, registry 0600; opencode.json and AGENTS.md 0644). It passes on the old code too: the modes were right, now they are guarded.

### F5: the keyword trigger also reads text attached to the user's message (info, accepted)

`complex_architecture` matches the whole text of the latest user message. When the user attaches a file to their message, OpenCode puts its text in that message, so a keyword in the attached file can choose the cloud. Redaction and approval still apply, and the file was added by the user. Accepted; no change.

### F6: OpenCode's temp folder in the system prompt is not redacted (info, accepted)

OpenCode's system prompt names a per-user macOS temp folder such as `/private/var/folders/<xx>/<random>/T/opencode` (ideas list, M6). It holds no user name, only a random per-user folder name, so `detect.homePaths` is left as it is. Accepted; no change.

### F7: can another process of the same user read the proxy's environment? (yes: high)

If macOS lets one process read another's initial environment (for example `ps -E`), the agent's shell could read the key from the proxy directly, whatever F1's fix does, because removing a variable inside Python does not change the copy the kernel shows. A first check here showed nothing for a child process; it must be checked from a different Terminal window, which is the real case. If it is readable, the fix is to stop putting the key in the proxy's environment (the proxy reads it from the Keychain or from stdin at start), which changes `docs/setup.md` step 8 and needs the user's decision.

**Answered (user-run 2026-11-30):** with `FAKE_PROBE=fake-value sleep 120` in one Terminal window, `ps -Eww -o pid,command | grep -c FAKE_PROBE` in a second window printed `1` (only the `grep` line itself), so on this Mac (macOS 26.7.3) a process of the same user cannot read another's environment with `ps -E`. F1's fix is enough; the key can stay in the proxy terminal's environment as `docs/setup.md` step 8 says.

**Wrong, corrected 2026-12-03 (second security review, finding 3):** that probe used `sleep`, an Apple platform binary, which macOS protects; the proxy runs on Homebrew's Python, which it does not. User-run with the real proxy (key exported in its window, `scopecraft proxy start`), from a second Terminal window: `pgrep -f 'scopecraft proxy start'` → `60730`, `ps -Eww -p "$(pgrep -f 'scopecraft proxy start')" | grep -c GROQ_API_KEY` → `1`. The value is there, not just the name: `... | grep -o 'GROQ_API_KEY=gsk_' | head -1` → `GROQ_API_KEY=gsk_` (only the 4-character key prefix printed). So any process of the user, including the agent's shell in OpenCode or OpenChamber, can read the cloud key from the running proxy's initial environment; `forget_key` only clears Python's copy. This breaks the design's premise that the key never reaches the agent (guide §2 rule 1, D1) under the documented setup. No evidence that anything other than this check read it. Not fixed yet: how the key reaches the proxy is the user's decision (CLAUDE.md: stop and tell the user).

**Fixed (user decision 2026-12-03, D20):** `cloud.apiKeyKeychainService` (default `groq`): `proxy start` reads the key with `security find-generic-password -s groq -w`, so it never enters an environment; the Keychain item is created with `-T ""` so macOS asks before every read, which also stops the agent's shell from reading it silently; the variable is used only with the service set to `""`, with a warning. Tests: `tests/unit/test_cli_proxy.py::test_start_takes_the_cloud_key_out_of_its_environment` (a key variable left in the terminal is ignored, flagged, removed, and `security` never sees it), `tests/unit/test_cli_proxy.py::test_a_denied_keychain_prompt_means_no_key`, `tests/unit/test_proxy_cloud_client.py::test_the_variable_is_ignored_while_the_keychain_is_configured`, `tests/unit/test_proxy_cloud_client.py::test_read_keychain_key`. Remaining limit: a same-user program that can attach a debugger to the proxy. Checked on the Mac (user-run 2026-12-03): `ps -Eww` on the running proxy prints `0`; the Keychain item recreated with `-T ""` brings up the macOS password window for `security find-generic-password` and for `proxy start` (the old item answered silently).

### F8: FastAPI's built-in OpenTelemetry could be switched on from the environment (low)

FastAPI 0.165 depends on `opentelemetry-api` and records spans, metrics and logs for every request through it; its logs include exception messages and stack traces. With only the API installed (no SDK, no exporter, as in `constraints.txt`) all of it is a no-op: the global tracer provider is the API's `ProxyTracerProvider`. But `FASTAPI_OTEL_AUTO_CONFIGURE=true` plus an `OTEL_EXPORTER_OTLP_ENDPOINT` in the proxy's environment asks FastAPI to add OTLP exporters (today it fails at start-up because the exporter packages are missing; with them installed it would export). **Fixed:** `create_app` passes `telemetry=NO_TELEMETRY` (tracing, metrics, logs, operation spans and auto-configuration all off; an explicit setting overrides the variable). Test: `tests/integration/test_proxy_app.py::test_fastapi_telemetry_is_off_even_when_the_environment_asks` (fails on the old code).

### F9: an unexpected exception in a proxy handler reached uvicorn (medium)

Expected failures are caught and logged as metadata, but any other exception in a chat handler, or in a stream after it started, left the FastAPI app. Starlette then re-raises it so the server can log it, and uvicorn prints `Exception in ASGI application` with the traceback and the exception's message to the proxy's stderr. Messages can carry request text: a pydantic `ValidationError` shows its input, a `KeyError` its key, a `ValueError` whatever the code put in it. **Fixed:** `proxy/app.py` `ContainErrors`, the outermost middleware inside Starlette's: it logs `event=request status=500 error=internal`, answers with an OpenAI-style 500 naming only the exception's class (or ends a started stream with one error event), and re-raises nothing. The shared cloud work already reported only the class name (`proxy/approval.py` `InFlight`). Tests: `tests/integration/test_proxy_cloud_route.py::test_no_log_line_or_terminal_output_holds_content` with paths `handler_exception` and `stream_exception` (all 16 cases fail without the middleware: the exception, with corpus text, escapes the app).

### F10: OpenCode downloads its model catalog from `opencode.ai` on every run (info; the user decides)

The HTTPS connection to `104.18.10.66` / `104.18.11.66` seen since M0 (A3) was reproduced on 2026-11-30 with OpenCode 2.3.2: `opencode run --standalone` in a scratch copy of the M0 trimmed project against the S2 stub, every outside TCP connection recorded with `lsof` every 0.1 s. Those addresses are Cloudflare's for `opencode.ai`, `models.opencode.ai` and `api.opencode.ai` (`dig`). OpenCode's binary holds the catalog URL `https://models.opencode.ai/experimental/v2.0/api.json` and three switches, read only from the environment:

| Run (each `opencode run --standalone`, exit 0, stub answered) | Outside connections |
|---|---|
| default (3 runs) | 1 or 2 to 104.18.x:443 |
| `OPENCODE_DISABLE_MODELS_FETCH=1` | 1 |
| `OPENCODE_DISABLE_AUTOUPDATE=1` | 1 |
| `OPENCODE_DISABLE_FREE_MODELS=1` | 1 |
| models fetch + autoupdate | 1 |
| free models + autoupdate | 1 |
| config `"update": "disable"` in the project's `opencode.json` | 1 |
| **free models + models fetch** (2 runs), and all three (3 runs) | **none** |

So the connection is the model catalog and the free-model list. Its content cannot be read (TLS), but no other outside connection was made, prompts went only to the stub, and both switches are about models, so it is most likely a catalog download with no session content. It cannot be turned off from `opencode.json`, so `scopecraft init` cannot write it: the variables must be set where OpenCode's background service and OpenChamber start (for OpenChamber from the Dock, the login session's environment, e.g. `launchctl setenv`). `opencode models` answers through that service, so setting them on one command changes nothing (checked: still 11 `opencode/...` models). With the free models off, OpenCode would also stop offering the keyless `opencode/...` models, the bypass path of A3 (the project's deny rules and doctor's check already cover it). Not verified: OpenChamber with these variables set, and whether OpenCode works normally without its catalog over longer sessions. **User decision 2026-11-30:** document both as an optional step in `docs/setup.md` (end of step 11, undo in §14.9); the Mac check is in `docs/plans/M9.md`.

## 6. Accepted limits (unchanged, stated in the README)

- Redaction cannot hide business logic, literal values, URL paths or JSON field names (A9). Short random values under names that are not secret-like can pass (guide §7.6).
- The rules in `templates/AGENTS.md` only guide the assistant; the proxy enforces routing, redaction and approval.
- OpenCode opens HTTPS connections to `opencode.ai` on every run (A3); M9 step 7 looks at it.
- A global OpenCode config can override the project's deny rules (A3); `scopecraft doctor` detects it.
- Any process of the user can send requests to the proxy (unless `proxy.localToken` is set) and so can queue cloud approvals for a registered project; the user still sees and decides each payload.

## 7. Dependency audit (M9 step 4, 2026-11-30)

- **Pins:** `constraints.txt`, 35 exact versions (runtime and dev), written by `make lock` from a clean venv on Python 3.15.2, macOS 26.7.3 arm64. `make check` passed on exactly these versions.
- **Vulnerabilities:** `make audit` (`pip-audit` 2.10.1 with `--strict --no-deps`, through `pipx run`) against PyPI's advisory data and against OSV: no known vulnerabilities in any pin, on 2026-11-30. pip-audit suggests hashes as well; hashes are in the ideas list.
- **Network on import:** none, for the CLI, the proxy app (also when built), the cloud client, the MCP server and doctor (`tests/unit/test_no_network_on_import.py`).
- **Licences:** all permissive. MPL-2.0 (file-level copyleft) for `certifi` (runtime) and `pathspec` (dev only): fine for unmodified use. No GPL or AGPL package.
- **Starlette's `TestClient` warning** (`Using httpx with starlette.testclient is deprecated; install httpx2`): affects 5 test files only, nothing at runtime. Decision: keep `TestClient` on `httpx` and the warning visible (not filtered) until Starlette drops the support; switching means a new dev dependency, so it is in the ideas list.

Runtime closure (what `pipx install` puts in the user's venv; dev-only packages are listed after it):

| Package | Version | Licence | Pulled in by | What it is for |
|---|---|---|---|---|
| typer | 0.29.3 | MIT | pyproject | the CLI |
| pydantic | 2.14.4 | MIT | pyproject, fastapi, typer | config, profile and state validation |
| pydantic_core | 2.50.5 | MIT | pydantic | pydantic's compiled core |
| PyYAML | 6.0.4 | MIT | pyproject | reading config and profiles (`safe_load` only) |
| httpx | 0.29.0 | BSD-3-Clause | pyproject | HTTP client for LM Studio, the cloud and doctor's probes |
| httpcore | 1.0.9 | BSD-3-Clause | httpx | httpx's transport |
| h11 | 0.16.0 | MIT | httpcore, uvicorn | HTTP/1.1 protocol |
| certifi | 2026.11.20 | MPL-2.0 | httpx, httpcore | CA certificates for the https cloud call |
| idna | 3.20 | BSD-3-Clause | httpx, anyio | international host names |
| anyio | 4.16.0 | MIT | httpx, starlette, fastapi | async support |
| fastapi | 0.165.0 | MIT | pyproject | the proxy's HTTP app |
| starlette | 1.10.0 | BSD-3-Clause | fastapi | fastapi's web toolkit |
| opentelemetry-api | 1.45.2 | Apache-2.0 | fastapi | FastAPI's tracing API; turned off (F8), no SDK or exporter installed |
| annotated-doc | 0.0.7 | MIT | fastapi, typer | parameter docs in type hints |
| annotated-types | 0.8.0 | MIT | pydantic | constraint types |
| typing-inspection | 0.4.5 | MIT | pydantic, fastapi | type introspection |
| typing_extensions | 4.16.0 | PSF-2.0 | many | typing backports |
| uvicorn | 0.55.0 | BSD-3-Clause | pyproject | runs the proxy app |
| click | 8.5.1 | BSD-3-Clause | uvicorn | uvicorn's own CLI (not used by Scopecraft's CLI) |
| rich | 15.0.0 | MIT | typer | terminal output of `--help` and errors |
| markdown-it-py | 4.3.0 | MIT | rich | markdown in rich |
| mdurl | 0.1.2 | MIT | markdown-it-py | URL helpers |
| Pygments | 2.21.0 | BSD-2-Clause | rich (and pytest) | syntax colours |
| shellingham | 1.5.4 | ISC | typer | shell detection for completion |

Dev only (never installed by `pipx install`): pytest 9.2.0 (MIT) with iniconfig 2.3.1, pluggy 1.7.0 (MIT) and packaging 26.4 (Apache-2.0 OR BSD-2-Clause); mypy 2.4.1 (MIT) with mypy_extensions 1.2.0, librt 0.17.0, ast_serialize 0.13.1 (MIT) and pathspec 1.1.1 (MPL-2.0); ruff 0.17.6 (MIT); types-PyYAML 6.0.12.20261122 (Apache-2.0).

## 8. Log review (M9 step 5, 2026-11-30)

Everything Scopecraft's long-running processes write:

| Writer | Where | What it may hold | Status |
|---|---|---|---|
| `util/logging.log_event` (`scopecraft` logger) | proxy stderr | whitelisted fields only: codes from fixed vocabularies, project ids by shape, numbers, flags | holds; new fields `approval_ms`, `provider_ms` |
| uvicorn (`uvicorn.error`, level warning; access log off) | proxy stderr | start-up and protocol warnings; tracebacks of exceptions that escape the app | F9 fixed: no exception escapes |
| FastAPI telemetry (OpenTelemetry) | nowhere (no SDK) | spans, metrics, logs with exception messages | F8 fixed: turned off |
| httpx (`httpx` logger, INFO) | not configured by the proxy, so not shown | request method and URL (the cloud URL, LM Studio URL); no body, no headers | holds (no key: it is a header) |
| Terminal approval (`approval_terminal`) | proxy stdout | the redacted payload, escaped, on purpose; the settings line | by design; the prompt line is reprinted after log lines |
| ~~Web approval (`approval_web`)~~ | proxy stdout | approval URL and the 6-character code, on purpose | removed in M12 (D25) |
| ~~macOS notification (web mode)~~ | Notification Center | project id and URL only | removed in M12 (D25) |
| `scopecraft mcp serve` notes | MCP stderr (OpenCode keeps it) | `scopecraft mcp: cannot search: <index problem>`, `internal error in <method> (<class>)`: paths and release names, never query text | holds (`tests/integration/test_mcp_server.py::test_unexpected_failure_is_reported_without_the_query`) |
| CLI commands (`typer.echo`) | the user's terminal | messages for the user who ran the command (`redact-preview` prints the redacted text by design) | step 6 reviews the messages |

Test of the whole: `tests/integration/test_proxy_cloud_route.py::test_no_log_line_or_terminal_output_holds_content` sends every file of the leak corpus through 13 paths (cloud success, streamed, denied, approval timeout, provider 429, 403 and 413 that echo the whole request, provider timeout, local error to cloud, local error with cloud blocked, a redaction block, an exception in a handler, an exception mid-stream) and captures the proxy's log, every other logger at DEBUG (uvicorn, httpx, asyncio), stdout and stderr: no seed, no fake secret, no key, no traceback (104 cases).

Also in step 5 (ideas list, M6): `cloud_call` logs `approval_ms` and `provider_ms` apart (`tests/integration/test_proxy_cloud_route.py::test_cloud_call_logs_the_approval_wait_and_the_provider_time_apart`), and the terminal prompt's question is printed again after a log line lands below it (`tests/unit/test_proxy_approval_terminal.py::test_a_log_line_below_the_prompt_brings_the_question_back`).

## 9. Error-message review (M9 step 6, 2026-11-30)

Every expected failure was run, its message read, and the result fixed in a test.

- **Config problems** (a literal key, a YAML syntax error, a wrong type and a misspelt key, a missing file) through all nine commands that load the config: non-zero exit, no traceback, the file to fix, the field, and a fix; the key is never echoed; nothing is written, `init` included. `tests/unit/test_error_messages.py::test_a_broken_config_stops_every_command_with_a_fix` (36 cases).
- **Command problems** (no index, a bad release name, an out-of-range `-k`, `state add` and `mindmap update` outside a project, `redact-preview` of a missing file, `init` without a terminal, an unknown entry type, a secret in a state entry, `--supersedes` of a missing entry): `tests/unit/test_error_messages.py::test_command_failures_are_clear`. Changed: `redact-preview` said `Cannot read <file> (FileNotFoundError).`; it now says `no such file; check the path`, `it is a folder` or `it is not UTF-8 text`.
- **Redaction block location** (ideas list, M6): `redaction_placeholder_in_input` now says where the text is, as `found in messages[2], role tool` or `tools[0]`, with what to do; never the text. `tests/unit/test_redaction_payload.py::test_placeholder_in_input_says_where_but_not_what`, `tests/unit/test_error_messages.py::test_a_blocked_preview_says_where_but_never_shows_the_text`.
- **Provider ids** (ideas list, M6): Groq's 413 message names the user's organization (`org_01...`), and the proxy passes provider excerpts to the agent, whose history goes back to the cloud. Account and request ids (`org_`, `organization_`, `proj_`, `project_`, `user_`, `acct_`, `account_`, `req_`, `request_` followed by 6 or more letters and digits) now show as `org_<hidden>`; limits and model names stay. `tests/unit/test_proxy_cloud_client.py::test_provider_account_ids_are_hidden_from_error_messages`.
- **Proxy and MCP errors** were reviewed in M4 to M6 and are covered by tests: OpenAI-shaped errors with a code (`tests/integration/test_proxy_app.py::test_bad_body_is_rejected_without_calling_lm_studio`), the key's variable named but never the key (`tests/unit/test_proxy_cloud_client.py::test_401_names_the_variable_never_the_key`), MCP tool errors without config values (`tests/integration/test_mcp_server.py::test_config_problem_is_a_tool_error_without_values`); unexpected proxy errors since F9.
- **Doctor and `init` in the home folder** (found by the user's doctor run, 2026-11-30): the home folder's `.scopecraft` is the global folder, but doctor took it for a project (`[FAIL] project: ~/.scopecraft/project.json not found`) and told the user to run `scopecraft init` there, which would have written project files into the global folder. Every new user would have seen it at `docs/setup.md` step 9, since a new Terminal window opens in the home folder. `paths.is_global_folder`: doctor reports SKIP with an explanation, `init` refuses the home folder. Tests: `tests/unit/test_cli_doctor.py::test_doctor_in_the_home_folder_is_not_a_project`, `tests/unit/test_project_init.py::test_the_home_folder_cannot_become_a_project` (both fail on the old code).
- **Accepted:** an unexpected bug in a CLI command (not an expected failure) still prints a plain Python traceback to the user's own terminal, with Typer's pretty tracebacks off, so no local variables are shown. It helps a bug report and goes nowhere else. The proxy's request handling no longer does this (F9).

## 10. Independent security review (fresh session, 2026-11-30)

`/security-review` ran in a fresh session on the uncommitted M9 working tree (the range `d44d495..HEAD` was empty: nothing was committed). It ran the security tests (345 passed), not `make check` or `make audit`, and edited nothing. **No blocking finding for the default configuration (`cloud.requireApproval: true`).** Its six findings and what was done:

| # | Severity | Finding | Done |
|---|---|---|---|
| 1 | medium | The settings guard judged one read of the profile, redaction did a second; a swap loop plus `requireApproval: false` could send company terms | Fixed: the cloud route judges `RedactionResult.profile` (the one used), before approval. `tests/integration/test_proxy_cloud_route.py::test_a_profile_swapped_between_reads_is_judged_by_what_redaction_used` (with the guard reading the file again, the request went out: `200`) |
| 2 | low | A project registered while the proxy runs is trusted when first seen | Marked: the proxy reads the registry at start; a later project's approval starts with `NEW PROJECT: registered after this proxy started ...`. Refusing such projects would also block a real new project until restart; **user decision 2026-11-30: keep the mark** (approval is on by default and shows it with the payload). `tests/integration/test_proxy_cloud_route.py::test_a_project_registered_after_start_is_marked_in_the_approval` |
| 3 | nit | A line break in `redactionProfilePath` could add fake lines to the terminal prompt | Fixed: the path is printed with `repr`. `tests/unit/test_settings_guard.py::test_a_line_break_in_the_profile_path_cannot_add_prompt_lines` |
| 4 | nit | `child_env()` hid nothing before a config loaded | Fixed: `GROQ_API_KEY` (the default of `cloud.apiKeyEnv`) is hidden from the start. `tests/unit/test_childenv.py::test_the_default_key_variable_is_hidden_before_any_config_loads` |
| 5 | nit | The guard's profile cache never shrank | Fixed: one entry per path. `tests/unit/test_settings_guard.py::test_the_profile_cache_keeps_one_entry_per_path` |
| 6 | nit | The F1 tests skipped without git | Fixed: they fail instead (Scopecraft requires git) |

The new tests for findings 3, 4 and 5 fail with their fix undone (checked by reverting those lines in a copy and restoring the files). Its checklist verdicts match section 4; items 7, 8 and 12 to 14 were outside the diff it reviewed.

## 11. Second security review (fresh session, 2026-12-03, `d44d495..8ae91e7`)

`/security-review d44d495..8ae91e7` (fresh session, the committed M9 work including the section 10 fixes): **no blocking finding**; no path where unredacted or unapproved content reaches the cloud, nothing fails open, and every checklist item in the range holds (7 to 11 and 15, 16 checked; 12 to 14 outside the diff). Its four findings:

| # | Severity | Finding | Done |
|---|---|---|---|
| 1 | low (availability) | `identify()` read the profile on the event loop; a path the agent points at a FIFO, `/dev/zero`, a huge file or a stalled mount could freeze the whole proxy (approval timeouts included). The cache could also grow one entry per path | Fixed: `identify()`, the recheck after approval and the cloud route's check run in worker threads (the guard holds a lock); the profile is opened non-blocking and read only if the open file is regular and at most 1 MB (else unreadable); the cache keeps at most 32 paths. Tests: `tests/unit/test_settings_guard.py::test_a_fifo_as_profile_does_not_block_and_counts_as_unreadable`, `tests/unit/test_settings_guard.py::test_an_oversized_profile_counts_as_unreadable`, `tests/unit/test_settings_guard.py::test_the_cache_holds_a_bounded_number_of_paths`, `tests/integration/test_proxy_cloud_route.py::test_a_slow_settings_check_does_not_stall_other_requests` (all four fail on `8ae91e7`; the last waited 0.83 s) |
| 2 | low (F2 design gap) | A project's reference settings were taken at its first request, so a change made between proxy start and that request became the reference | Fixed: `create_app` records every registered project's settings at start (a broken project is skipped and judged when used). Only changes made while the proxy is stopped remain unseen. `tests/integration/test_proxy_cloud_route.py::test_settings_weakened_before_the_first_request_are_compared_too` (fails on `8ae91e7`) |
| 3 | info | F7 was answered with a `sleep` process, an Apple platform binary, not the proxy (Homebrew Python) | Open: user-run check against the real proxy, `ps -Eww -p "$(pgrep -f 'scopecraft proxy start')" \| grep -c GROQ_API_KEY` from another window, expected `0` |
| 4 | nit | `pyproject.toml` allowed FastAPI versions without `fastapi.telemetry`; the pins have no hashes | Fixed: `fastapi>=0.165,<1` (the tested version). Hashes stay in the ideas list |

## 12. Third security review (fresh session, 2026-12-03, `8ae91e7..a73aaa6`)

`/security-review 8ae91e7..a73aaa6` (the second-review fixes and the Keychain change, D20): **no blocking finding**; checklist items 1 to 4, 9, 10 hold, 16 partly (no hashes). Its findings and what was done:

| # | Severity | Finding | Done |
|---|---|---|---|
| 1 | medium | `security` was found through PATH (`shutil.which`); a program of the user could plant one earlier on PATH (`~/.local/bin`, `/opt/homebrew/bin` are user-writable), get the real prompt answered, and keep the key, defeating D20 | Fixed: only `/usr/bin/security`, and only when it is a regular file (not a link) owned by root that neither group nor others can write (`cloud_client.trusted_tool`, `locate_security`). Shown here: with a planted `security` first on PATH, `shutil.which` returned the planted file, `locate_security('darwin')` returns `/usr/bin/security`. Tests: `tests/unit/test_review3_fixes.py::test_a_security_earlier_on_path_is_never_used`, `tests/unit/test_review3_fixes.py::test_only_a_root_owned_file_nobody_else_can_write_is_trusted` |
| 2 | low | The lookup matched the service only; a second `groq` item under another account (trusting `security`, so no prompt) could be picked | Fixed: `-a <macOS user name>` as well (setup.md stores it with `-a "$USER"`); the start line now says a window should appear. `tests/unit/test_review3_fixes.py::test_the_lookup_names_the_account` |
| 3 | low (availability) | `project.json`, the registry and the profile were read with blocking reads (a FIFO hangs `proxy start` or a worker); the guard held its one lock across file reads | Fixed: `util/fsutil.read_small_file` (non-blocking open, regular file only, at most 1 MB) for the global config, `project.json`, the registry and the redaction profile; the guard reads files outside its lock, which now covers only its cache and remembered settings. `tests/unit/test_review3_fixes.py::test_read_small_file`, `tests/unit/test_review3_fixes.py::test_a_fifo_as_project_json_is_an_invalid_project_not_a_hang`, `tests/unit/test_review3_fixes.py::test_a_fifo_as_registry_or_profile_is_an_error_not_a_hang`, `tests/unit/test_review3_fixes.py::test_a_slow_profile_does_not_hold_up_another_project` |
| 4 | low / info | A registered project whose settings could not be read at start got its reference later, unmarked | Fixed: such ids are kept (`unrecorded_at_start`) and their approvals start with `NEW PROJECT: not recorded when this proxy started (registered later, or its settings could not be read then) ...`. `tests/unit/test_review3_fixes.py::test_a_project_unreadable_at_start_is_marked_later` |
| 5 | nits | `LoadedKey`'s repr included the key; guide 7.4a still said the bearer key comes from `apiKeyEnv`; no hashes | Fixed the first two (`field(repr=False)`, `tests/unit/test_review3_fixes.py::test_the_loaded_key_is_not_in_its_repr`; guide line). Hashes stay in the ideas list |

The new test module imports names that did not exist at `a73aaa6`, so it cannot run against that commit; finding 1's premise was shown directly (above).

## 13. Fourth security review (fresh session, 2026-12-03, `d44d495..34e9e81`, the whole of M9)

`/security-review d44d495..34e9e81` (431 security tests passed there): **no blocking finding**; checklist items 1 to 11 and 15 hold (2 and 15 stronger than before M9), 16 partly (no hashes), 12 to 14 outside the diff. Its findings, recorded after M9 was finished; the user chose to fix 2 to 5 (2026-12-03):

| # | Severity | Finding | Status |
|---|---|---|---|
| 1 | low | A project registered after `proxy start` is only marked `NEW PROJECT`; with `cloud.requireApproval: false` nothing else stops it | Already accepted (user decision 2026-11-30, §10). Possible fix: with approval off, refuse projects not known at start until restart |
| 2 | low | The guard does not track `redactionMapPath`, and that path is not restricted: the agent can move the map (company terms in plain text, mode 0600) outside every git tree, e.g. into a cloud-synced folder | **Fixed 2026-12-03** (user chose to fix 2 to 5): the map must be inside `<projectRoot>/.scopecraft/` after resolving links, else `redaction_map_outside_project` before redaction; doctor FAILs. `tests/unit/test_review4_fixes.py::test_a_map_outside_the_project_folder_blocks`, `tests/unit/test_review4_fixes.py::test_a_symlinked_map_pointing_outside_blocks`, `tests/unit/test_review4_fixes.py::test_doctor_fails_on_a_map_outside_the_project`, `tests/integration/test_proxy_cloud_route.py::test_a_map_outside_the_project_blocks_the_cloud` (on `34e9e81` that request was sent: 200) |
| 3 | info | `/v1/models` uses `identify_request`, so its `X-Scopecraft-Cloud` header says `allowed` for a project blocked with `settings_weakened` (that endpoint never sends) | **Fixed:** `/v1/models` uses `identify()` in a thread. `tests/integration/test_proxy_cloud_route.py::test_the_models_endpoint_reports_a_weakened_project` (fails on `34e9e81`) |
| 4 | info | If `docs.clonePath` ever pointed at a real repository, `update_clone`'s `reset --hard` and `clean -ffdx` would already damage it; the M9 prune now also removes the reflog that could recover it | **Fixed:** every clone gets the marker `.git/scopecraft-docs-clone`; an existing clone without it is adopted only if its origin is `docs.repo`, otherwise the sync refuses before fetch, reset, clean or prune (the other repository's URL is never printed). `tests/unit/test_review4_fixes.py::test_a_repository_scopecraft_did_not_clone_is_left_alone`, `tests/unit/test_review4_fixes.py::test_a_new_clone_is_marked_and_an_older_one_is_adopted`, `tests/unit/test_review4_fixes.py::test_a_marked_clone_may_move_to_another_docs_repo` |
| 5 | info | `forget_key` stops only child processes; in environment-variable mode the key stays readable with `ps -E` | **Fixed (docs):** `config.example.yaml` and guide §7.3 say the key stays readable with `ps -E` in that mode |
| 6 | info | `constraints.txt` has no hashes | Ideas list (already) |
| 7 | nit | `TerminalApprover._after_log_line` reads `_current` and `_reprompt_due` from other threads without a lock (worst case one extra or missing reprompt line) | Open |

## 14. Fifth security review (fresh session, 2026-12-03, `34e9e81..6078e51`, the fourth-review fixes)

`/security-review 34e9e81..HEAD` (2142 passed, 1 old skip there): **no blocking finding**; checklist items 1 to 4 and 9 to 11 hold (9 and 11 stronger), the rest outside the diff; no weakened test. The user chose to fix 1 to 3 (2026-12-03):

| # | Severity | Finding | Status |
|---|---|---|---|
| 1 | low | `check_map_inside_project` compared against the *resolved* `.scopecraft`, so a `.scopecraft` folder that is itself a link (e.g. into iCloud) passed. Related: a project under an iCloud-synced `~/Desktop` or `~/Documents` has its map synced | **Fixed:** the allowed folder is `<resolved project root>/.scopecraft`, so a linked `.scopecraft` resolves elsewhere and blocks (`redaction_map_outside_project`); a project root reached through a link is still fine. Doctor WARNs when the map looks cloud-synced (same test as the mind map). `tests/unit/test_review5_fixes.py::test_a_linked_scopecraft_folder_blocks`, `::test_a_project_reached_through_a_link_is_fine`, `::test_doctor_warns_about_a_map_in_a_synced_folder` |
| 2 | low | The location check ran before the map lock; a folder swapped for a link in between would get the map written outside the project | **Fixed:** `open_map(..., inside=)` checks again after creating the folder, after taking the lock and right before writing (`MapOutsideProjectError` → `redaction_map_outside_project`). `::test_a_map_folder_swapped_for_a_link_is_refused_before_writing`, `::test_a_swap_while_the_map_is_open_is_refused_at_write_time`. A swap in the microseconds between that check and `write_atomic` remains possible; a process able to do it can read the map anyway |
| 3 | nit | A failed clone-marker write (read-only `.git`, full disk) escaped as `OSError`, so a stack trace | **Fixed:** `_mark_as_ours` raises `GitError` with the reason; nothing is fetched, reset or left behind. `::test_a_new_clone_whose_marker_cannot_be_written_is_a_git_error`, `::test_an_old_clone_whose_marker_cannot_be_written_is_left_as_it_was` |
| 4 | info | A user's own clone of exactly `docs.repo`, placed at `<clonePath>/<branch>`, is still adopted and reset | Accepted in D21 |

Each test above (except the "reached through a link" one, which guards against over-blocking) fails on `6078e51`.

## 15. Sixth security review (fresh session, 2026-12-03, `6078e51..fd2be30`, the fifth-review fixes)

`/security-review 6078e51..HEAD` (2149 passed, 1 old skip there): **no blocking finding**; checklist items 1 to 4 and 9 to 11 hold (9 stronger), the rest outside the diff; no weakened test. The user chose "fix all you can" (2026-12-03):

| # | Severity | Finding | Status |
|---|---|---|---|
| 1 | low | After the last location check, `write_atomic` still went by path: a folder swapped for a link in that gap got the map written outside (§14 #2 had accepted this) | **Fixed:** `open_map` walks from the project's real `.scopecraft` and opens (creating if missing) each folder with `O_NOFOLLOW`, then locks, reads and writes the map only through that folder handle (`openat`/`renameat`, temp file `O_EXCL`, mode 0600). A link met on the walk raises `MapOutsideProjectError` (on macOS only since the §16 fix: there it was `redaction_map`, still blocked). The path-based `write_map` is removed; the fail-closed test `test_redaction_payload.py::test_any_internal_error_blocks_and_saves_nothing` now injects into `_read_map_at` and `_write_map_at`. `tests/unit/test_review6_fixes.py::test_a_swap_after_the_last_check_cannot_redirect_the_write` (on `fd2be30` the map landed outside), `::test_a_swap_before_the_folder_walk_is_refused` (on `fd2be30` the lock file landed outside). What remained (closed in §16): a folder renamed out of the project after the walk kept its handle |
| 2 | nit | The block message and doctor's hint said to reset `redactionMapPath` even when `.scopecraft` is a link | **Fixed:** both say to replace the link with a real `.scopecraft` folder. `::test_a_linked_scopecraft_folder_gets_the_right_fix`, `::test_a_map_path_outside_still_gets_the_redaction_map_path_fix` |
| 3 | nit | `open_map` created folders before its first check, so empty folders could appear outside | **Fixed:** check first, then create folders only through the walk. `::test_no_folder_is_created_outside_before_the_check` |
| 4 | nit | `open_map(inside=None)` skipped the check; `redact_for_cloud` passed `None` for a project without a root | **Fixed:** `inside` is required; a project without a root is `redaction_no_project`. `::test_open_map_requires_the_project_folder` |
| 5 | info | A hard link to the map in a synced folder is not detected | Not changed: the next save replaces the file (the hard link keeps the old copy), and a process that can make the link can copy the map |

Each test above except `test_a_map_path_outside_still_gets_the_redaction_map_path_fix` (guards the old hint) fails on `fd2be30`.

## 16. Seventh security review (fresh session, 2026-12-03, `fd2be30..5b88dac`, the sixth-review fixes)

`/security-review fd2be30..HEAD` (2156 passed, 1 old skip there): **no blocking finding**; checklist items 1, 2 (stronger), 4, 9 and 10 hold, the rest outside the diff; no weakened test. Both findings fixed (2026-12-03, under the user's "fix all you can"):

| # | Severity | Finding | Status |
|---|---|---|---|
| 1 | low | On macOS, opening a folder that is a link with `O_DIRECTORY\|O_NOFOLLOW` fails with `ENOTDIR`, not `ELOOP`, so a swap during the folder walk was blocked as `redaction_map` (wrong hint) and §15's claim was untrue there; no test swapped inside the walk | **Fixed:** on `ELOOP`, or `ENOTDIR` where `lstat` shows a link, the walk (and the lock and read opens) raise `MapOutsideProjectError`. `tests/unit/test_review7_fixes.py::test_a_swap_during_the_folder_walk_gets_the_outside_reason` (on `5b88dac`: `redaction_map_error`) |
| 2 | info | The last checks went by path: a folder renamed out of the project after the walk still passed (the path no longer exists, so it resolves inside), and the write followed the handle to the new place | **Fixed:** after the lock and before the write, the folder handle's device and inode must match the folder the path names (`_require_same_folder`), else `MapOutsideProjectError`. `::test_a_folder_moved_out_while_the_map_is_open_is_refused`, `::test_a_folder_moved_out_before_the_read_is_refused` (both not refused on `5b88dac`); `::test_a_normal_request_still_saves_the_map` guards the normal case. `test_review6_fixes.py::test_a_swap_after_the_last_check_cannot_redirect_the_write` now expects a refusal instead of a save into the moved folder (stricter) |

What remains is a rename in the instant between the handle check and the `renameat`, by a process that could copy the map anyway.

These fixes are in `b6cfdef` and have not had a fresh-session review of their own yet (`/security-review 5b88dac..HEAD`).

## 17. Security review of M10 (fresh session, 2026-12-05, `d6dba1e..a9fbc56`: `local2`, `setup`, `models`, `/sc-models`)

`/security-review d6dba1e..HEAD` (296 tests of the changed areas passed there): **no blocking finding**; the routing, identification, redaction, approval, secrets and log items it covers hold. Both findings fixed (2026-12-05):

| # | Severity | Finding | Status |
|---|---|---|---|
| 1 | low | Guide §7.3 still said the proxy ignores `model` and `/v1/models` lists one model, and listed route header values without `proxy` | **Fixed (docs):** §7.3 says `local2` picks `local.secondModel` (400 when unset), any other value sends `local.model` and is never forwarded, the cloud route ignores `model`, `/v1/models` lists both, and `X-Scopecraft-Route` can be `proxy` (`/sc-models`) |
| 2 | nit | `refresh_models` read `opencode.json` with `read_text()`: a FIFO the assistant put there hung `scopecraft models set`; a link was replaced by a copy of its target | **Fixed:** read with `read_small_file` (never blocks, regular file, 1 MB cap); a link is skipped and left alone. Doctor's `opencode` check reads it the same way (it already skipped a FIFO through `is_file()`). `tests/unit/test_opencode_config.py::test_refresh_skips_a_fifo_instead_of_hanging` (hung on `a9fbc56`), `::test_refresh_skips_a_linked_file_and_leaves_it` (replaced on `a9fbc56`) |
| 3 | — | The assistant's shell can run `scopecraft models set --cloud <id>` | Already accepted in D23 (takes effect only after the user restarts the proxy; same provider and base URL; `allowedCloudModels` applies; `templates/AGENTS.md` tells the assistant not to) |

## 18. Security review of M10b (fresh session, 2026-12-06, `a9fbc56..3aa6a61`: proxy-managed model loading)

`/security-review a9fbc56..HEAD` (137 tests of the changed areas passed there): **no blocking finding**; the cloud, identification, loopback, secrets, log and content-trigger items it covers hold. All three findings fixed (2026-12-06):

| # | Severity | Finding | Status |
|---|---|---|---|
| 1 | low (availability) | A stream's lease released by `BackgroundTask(lease.release)` ran in a worker thread, where `asyncio.get_running_loop()` raised, so the in-use count dropped but waiting swaps were never woken; it mattered when a client disconnect cancelled `relay`'s `await upstream.aclose()` before its `lease.release()` | **Fixed:** the release goes through the proxy's event loop from any thread (`call_soon_threadsafe`), the background task is an async function, and `relay` releases before `aclose()`. `tests/integration/test_model_loading.py::test_a_lease_released_from_a_worker_thread_wakes_a_waiting_swap` (raised "no running event loop" on `3aa6a61`) |
| 2 | low | A failed model load became a new `local_error` cloud source with no cloud-allowed test; a hidden agent's `loaded` request (no lease) whose model a swap unloaded could escalate a title's conversation to the cloud (approval prompt the user did not cause, or a send with `requireApproval: false`) | **Fixed:** `loaded` requests never fall back to the cloud (`fallback = cloud_on_local_error and not follower`). `::test_a_hidden_agents_failure_never_goes_to_the_cloud` (on `3aa6a61` the title was approved and sent: 200), `::test_a_chats_load_failure_goes_to_the_cloud_only_through_approval[False/True]` (a chat's load failure reaches the cloud only through approval; denied sends nothing) |
| 3 | nit | `resolve_loaded` listed LM Studio's models even with `manageLoading: false` (and a 404 there turned management off) | **Fixed:** with management off it returns the last-asked model or `local.model`. `::test_with_loading_off_a_hidden_agent_never_asks_lm_studio` |

## 19. Security review of the M10b fixes (fresh session, 2026-12-06, `3aa6a61..8c5dff3`)

`/security-review 3aa6a61..HEAD` (22 model-loading tests passed there): **no blocking finding**; every checklist item it covers holds, and the range only narrows when the cloud may be used. Findings:

| # | Severity | Finding | Status |
|---|---|---|---|
| 1 | info (not from this diff) | A hidden agent's request (title, summary) carries the user's latest message, and routing decides `/cloud`, size and keywords before the proxy knows it is a hidden agent: a `/cloud` message also sent its title to the cloud (a second approval prompt, or a redacted send with `requireApproval: false`) | **Changed (user decision 2026-12-06, "ignore"):** background (`loaded`) requests ignore `/cloud` and the complex-architecture keywords (the marker is still removed); the size rule still applies, through redaction and approval, so a long chat's compaction can still use the cloud; `/sc-models` in one is not answered by the proxy. The hidden agents are pinned to `loaded` in every setup (also with one model), so the proxy can always tell them apart. `tests/integration/test_model_loading.py::test_a_title_request_ignores_cloud_and_keywords[...]` (both sent to the cloud on `8c5dff3`), `::test_sc_models_in_a_background_request_is_not_answered_by_the_proxy` (answered on `8c5dff3`), `::test_a_background_request_too_big_for_the_local_model_may_use_the_cloud` (guards the size rule). A client could mark its own request `loaded` to avoid these triggers: that only removes cloud paths |
| 2 | nit | Releasing a model lease from a thread after the event loop closed raised `RuntimeError` | **Fixed:** suppressed (nothing waits on a closed loop). `::test_a_release_after_the_proxy_stopped_is_quiet` (raised on `8c5dff3`) |

## 20. Security review of the background-request routing (fresh session, 2026-12-06, `8c5dff3..a44c35e`)

`/security-review 8c5dff3..HEAD`: **no blocking finding**; the commit only removes ways to reach the cloud, and `background` (from the request's `model` field) can only remove triggers, never clear a block. All four findings handled (2026-12-06):

| # | Severity | Finding | Status |
|---|---|---|---|
| 1 | low | A one-model project made before 2026-12-06 keeps its hidden agents on `local`, so a `/cloud` message still sends its title or summary to the cloud (redacted; approval unless `requireApproval: false`) until `scopecraft models set` runs, and doctor did not notice | **Fixed:** `inspect_opencode_config` warns when a pinned agent is not on `loaded` (doctor's `opencode` line), naming `scopecraft models set`. `tests/unit/test_opencode_config.py::test_doctor_warns_when_the_hidden_agents_are_not_on_loaded` (no warning on `a44c35e`) |
| 2 | nit | Guide §7.9 still said "The hidden agents stay on `local`", and §7.8 that `models set` re-pins "to `loaded` or `local`" | **Fixed (docs)** |
| 3 | nit | A user who picks `loaded` for their own chat gets `/cloud` silently ignored (fails safe) | **Changed:** the entry is labelled "for background tasks only: whichever local model is loaded", and setup.md step 11 and guide §7.4 say `/cloud` and the keywords do nothing there (the proxy cannot tell such a chat from a hidden agent, so it cannot refuse instead). `::test_the_loaded_entry_says_it_is_for_background_tasks` |
| 4 | nit | No test of a background `/cloud` with the cloud blocked | **Added:** `tests/unit/test_proxy_routing_rules.py::test_a_background_cloud_marker_is_answered_locally_not_refused[False/True]` and `::test_a_background_request_still_obeys_the_size_rule_and_blocks` (behaviour was already right; both pass on `a44c35e`) |

## 21. Security review of the review-twenty fixes (fresh session, 2026-12-06, `a44c35e..d29465d`)

`/security-review a44c35e..HEAD` (`f61ab38`, `d29465d`): **no blocking finding**; nothing in the range adds a way to reach the cloud, and the new doctor check only reports. User chose to fix findings 2 to 4 and keep finding 1 as a warning (2026-12-06):

| # | Severity | Finding | Status |
|---|---|---|---|
| 1 | low | Doctor only warns (exit 0) when a project's hidden agents are not on `loaded`, so the extra cloud send of a `/cloud` message (redacted; approval unless `requireApproval: false`) is easy to miss | **Accepted** (user): a failure would also make `scopecraft models set` skip the very projects it re-pins |
| 2 | nit | The background size-rule test did not check that a blocked `context_overflow` is refused | **Fixed:** `tests/unit/test_proxy_routing_rules.py::test_a_background_request_still_obeys_the_size_rule_and_blocks` now asserts the refusal (it already held) |
| 3 | nit | Only `proxy/app.py` stopped a background request from falling back to the cloud after a local error; `decide_route` still returned `cloud_on_local_error=True` | **Fixed:** the router clears it for background requests. `tests/unit/test_proxy_routing_rules.py::test_a_background_request_never_falls_back_to_the_cloud_on_a_local_error` (fails on `d29465d`); `::test_a_background_cloud_marker_is_answered_locally_not_refused[False]` tightened (fails on `d29465d`) |
| 4 | nit | Doctor's `_model_key` split on the first `/` while the proxy uses the last (false warnings only), and the warning named only "title or summary" | **Fixed:** split on the last `/`; the warning says "background requests". `tests/unit/test_opencode_config.py::test_doctor_reads_the_model_key_like_the_proxy` and `::test_doctor_warns_when_the_hidden_agents_are_not_on_loaded` (both fail on `d29465d`) |

## 22. Security review of the §21 fixes (fresh session, 2026-12-06, `d29465d..7d01365`)

`/security-review d29465d..HEAD` (one commit, `7d01365`): **no blocking finding**; the router change only removes a route to the cloud (defence in depth beside `proxy/app.py`), and no test was weakened. Both nits fixed (2026-12-06):

| # | Severity | Finding | Status |
|---|---|---|---|
| 1 | nit | `_model_key` read string entries after the last `/` but returned the dict form's `model` value whole, so `{"model": "extra/loaded"}` gave a false doctor warning (fail-safe) | **Fixed:** both forms take the part after the last `/`. `tests/unit/test_opencode_config.py::test_doctor_reads_the_model_key_like_the_proxy` (the dict case fails on `7d01365`) |
| 2 | nit | The doctor warning string was split into pieces at odd places (cosmetic) | **Fixed:** same text, split cleanly |

## 23. Security review of M11 (fresh session, 2026-12-06, `7d01365..3743eb8`)

`/security-review 7d01365..HEAD` (one commit, `3743eb8`: `local.backgroundRequest` and its retry, D24): **no blocking finding**; both sends of the retry use the local client, and the fields come only from the global config. All three findings fixed (2026-12-06):

| # | Severity | Finding | Status |
|---|---|---|---|
| 1 | medium | A background request ended by a model switch gets LM Studio's 400, which the retry took for a refused field: sending it again could make LM Studio load the old model back on demand while the proxy loaded the new one, so the user's own chat failed (`model_load_failed`) and, with the cloud allowed, could take the `local_error` route (redacted; unasked with `requireApproval: false`). It also marked the model as refusing the field | **Fixed:** no retry once the user's chats ask for another model (`ModelManager.wanted()`, which changes before the swap starts). `tests/integration/test_model_loading.py::test_a_title_ended_by_a_switch_is_not_sent_again[False/True]` (the chat got a 503 on `3743eb8`), with a fake that ends requests on unload and loads models on demand like LM Studio |
| 2 | nit | The "never to the cloud" test had no approver, so it could not see an approved send | **Fixed:** `::test_a_refusal_never_sends_a_background_request_to_the_cloud` uses an approver that says yes and asserts it was never asked |
| 3 | nit | "Never asks LM Studio's native API with loading off" was no longer checked with the default `backgroundRequest` | **Fixed:** asserted in `::test_another_refusal_is_sent_once_more_and_not_remembered` |

What remains: a swap that starts in the moment between that check and the retry reaching LM Studio can still meet it. Finding 1's fix was incomplete; see §24.

## 24. Security review of the §23 fixes (fresh session, 2026-12-06, `3743eb8..39eda70`)

`/security-review 3743eb8..HEAD` (one commit, `39eda70`): **no blocking finding**. Both findings fixed (2026-12-06):

| # | Severity | Finding | Status |
|---|---|---|---|
| 1 | medium | The §23 check compared the model asked for last, which is not always the one being swapped in: with chat B waiting for the second model and chat C asking for the main one again, B's swap ended a title on the main model, the title was sent again, the main model was loaded back, and B failed (503) or, with the cloud allowed and `requireApproval: false`, went to the cloud unasked (redacted) | **Fixed:** the proxy counts the unloads it starts (`ModelManager.unloads`, before the call) and never sends a background request again if one started since that request's model was ready; the `wanted()` check stays. `tests/integration/test_model_loading.py::test_a_title_ended_by_a_waiting_switch_is_not_sent_again` (streamed or not, cloud on or off; all four fail on `39eda70`) |
| 2 | low (since M6) | An answer that came from the cloud after a local failure carried `X-Scopecraft-Route: local` (the log line was right) | **Fixed:** `cloud`, as for every cloud route. `tests/integration/test_proxy_cloud_route.py::test_local_error_goes_to_the_cloud` asserts it (fails on `39eda70`) |

## 25. Security review of the §24 fixes (fresh session, 2026-12-06, `39eda70..1a8ff6e`)

`/security-review 39eda70..HEAD` (one commit, `1a8ff6e`): **no blocking finding**; the retry guard holds for streamed and plain requests, and if it is ever wrong it only skips a retry. Both findings are wording, fixed in the docs with no code change:

| # | Severity | Finding | Status |
|---|---|---|---|
| 1 | low | `X-Scopecraft-Route` says `cloud` on an error of the cloud route where nothing was sent; guide §7.3 promised `none` for refused requests | **Fixed (docs):** §7.3 now says `cloud` means the cloud route was chosen. No data leaks, and nothing in `src/` reads the header |
| 2 | nit | Guide §7.3 and D24 said "since the request began"; the code counts from when the request's model was ready | **Fixed (docs)** |

Accepted: a swap that starts its unload between the check and LM Studio receiving the retry can still make LM Studio load the old model back. At worst the waiting chat fails or takes the normal `local_error` route, with redaction and any configured approval. It needs a model that refuses `local.backgroundRequest`; neither model tested does.

## 26. Web approval removed (M12, 2026-12-10)

The user tried web approval on 2026-12-10 and found it too clunky; terminal `y`/`n` is better (D25). Removed: `proxy/approval_web.py` (the `/approve` page and decision endpoint, the macOS notification, the approval code, page token and wrong-code counter), the web front end and the redirected-stdout refusal in `proxy start`. `cloud.approvalMode` stays as a key that accepts only `terminal`, so existing config files keep loading; `web` is refused with a message (`tests/unit/test_models.py::test_web_approval_was_removed`, `tests/unit/test_cli_proxy.py::test_web_mode_was_removed`). The page is gone: `tests/integration/test_proxy_app.py::test_the_approval_page_is_gone`. Checklist item 8 now reads "the proxy binds to loopback only"; earlier sections that cite the page's tests say they were removed in M12. Approval itself (nothing sent before `y`, deny and timeout send nothing, type-ahead ignored) is unchanged and still tested.

Security review of M12 (fresh session, 2026-12-10, `41961b5..1bbfb63`): **no blocking finding**; approval still fails closed (no or a failing front end is an `error`), and the removal makes the surface smaller. Three wording nits fixed: the §3 entry-point row for the page, the note in §5 F2, and a docstring in `proxy/app.py`.
