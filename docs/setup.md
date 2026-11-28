# Setting up Scopecraft

These steps take a Mac with none of the tools installed to a working session: OpenChamber or OpenCode answering ServiceNow questions with a local model, searching the docs vault, and recording decisions in the project's history. Do them in order. Each step ends with a check, so a problem shows up where it starts.

**You need:** an Apple Silicon Mac with 24 GB of memory (16 GB works with the lighter model in step 3), about 18 GB of free disk (the model about 15 GB; the docs clone, vault and search index about 1.3 GB together), and an internet connection for the downloads. A cloud key is optional (step 5).

Commands below assume the zsh shell that macOS uses by default.

---

## 1. Install the tools

Install [Homebrew](https://brew.sh) if you do not have it, then:

```bash
brew install python git pipx
```

```bash
brew install anomalyco/tap/opencode-v2
```

Download and install these apps from their own websites: **LM Studio** (lmstudio.ai), **OpenChamber** (the desktop app for OpenCode) and **Obsidian** (obsidian.md).

Check:

```bash
python3 --version
```

```bash
opencode --version
```

Python must be 3.11 or newer. Scopecraft was tested with OpenCode 2.3.2 and OpenChamber 2.7.3.

## 2. Install the `scopecraft` command

Get the Scopecraft source (clone the repository you were given, or copy the folder), then install it with pipx from that folder. pipx gives the command its own Python environment and puts `scopecraft` in `~/.local/bin`:

```bash
git clone <repository URL> ~/src/scopecraft
```

```bash
pipx install ~/src/scopecraft
```

```bash
pipx ensurepath
```

`pipx ensurepath` adds `~/.local/bin` to your PATH. Open a **new** terminal window, then check:

```bash
scopecraft --version
```

It prints `scopecraft 0.1.0`. The assistant also runs `scopecraft` itself (to record decisions), so the command must be on PATH, not only inside a virtual environment. If OpenChamber was open, quit it with Cmd-Q and start it again so it picks up the new PATH.

Keep the source folder: the config templates in steps 4 and 5 come from it, and updates are installed from it (section 12).

## 3. Load the local model in LM Studio

1. Open LM Studio, search for `gemma-4-26b-a4b-it-qat-mlx` (Gemma 4 26B A4B, MLX build, about 15 GB) and download it. On a Mac with less free memory use `qwen2.5-coder-14b-instruct-mlx` (about 8 GB) instead, and set `local.model` to it in step 4.
2. Load the model with a **context length of 16384** (the default `local.maxContextTokens`). In the model's settings, save 16384 as this model's default context, so a model that LM Studio loads on demand gets the same context. A model loaded at 8192 cuts every request short.
3. Start LM Studio's local server (Developer tab). It listens on `http://127.0.0.1:1234`.

Check: `curl -s http://127.0.0.1:1234/v1/models` lists the model. `scopecraft doctor` (step 9) checks the loaded context too.

## 4. Create the config file

The global config lives in `~/.scopecraft/`, outside any repository. Create the folder, keep it private, and copy the template:

```bash
mkdir -p ~/.scopecraft/redaction && chmod 700 ~/.scopecraft
```

```bash
cp ~/src/scopecraft/config.example.yaml ~/.scopecraft/config.yaml
```

Open `~/.scopecraft/config.yaml` and set `instance.release` to your instance's release family (for example `brazil`). Check that the docs repository has a branch with that name:

```bash
git ls-remote --heads https://github.com/ServiceNow/ServiceNowDocs.git
```

If the branch has another name, map it in `docs.branchMap`. Leave the other values at their defaults unless you have a reason; every key is explained in the file. Never put an API key in this file.

## 5. Create the redaction profile, and the cloud key (optional)

The redaction profile lists your company's names (company, product, internal system names) that must never reach a cloud model. It lives outside any repository:

```bash
cp ~/src/scopecraft/redaction/default.example.yaml ~/.scopecraft/redaction/default.yaml
```

Edit it and add your terms. A confidential project cannot use the cloud without a valid profile. You can check what it hides with `scopecraft redact-preview` once a project exists (step 10).

**Cloud key (optional).** Without one, everything runs locally and the cloud is never used. The default provider is Groq (free plan; model `openai/gpt-oss-120b`). Create a key at console.groq.com/keys and store it in the macOS Keychain (it asks for the key and does not echo it):

```bash
security add-generic-password -s groq -a "$USER" -w
```

**Do not** export the key in `~/.zshrc`, `~/.zprofile` or any other shell profile: every program you start, including coding agents, would inherit it. Step 8 loads it only in the terminal that runs the proxy. Before you send client code anywhere, check that the client's contract allows sending redacted code to a third party; if not, set that project to local only (step 10).

## 6. Build the docs vault and its search index

```bash
scopecraft vault sync
```

The first run clones the docs for your release (about 0.5 GB), writes about 52,800 notes into the vault (`docs.vaultPath`, default `~/Obsidian/ServiceNowVault/<release>/`) and builds the search index (`~/.scopecraft/index/<release>.sqlite`, about 0.4 GB). It takes a minute or two and ends with a summary (`added`, `updated`, `removed`, `skipped-empty`, and the index). Later runs only change what ServiceNow changed; run it about once a month.

Then open Obsidian, choose **Open folder as vault** and pick the vault folder (`~/Obsidian/ServiceNowVault`, the whole folder, not a release or project subfolder). The first indexing takes a minute or two.

Do not edit the notes in the release folder: the next sync overwrites them. Put your own notes in the vault's `custom/` folder instead (section 12).

## 7. Check the search

```bash
scopecraft vault search "GlideRecord addQuery"
```

The first line names the vault folder; the results are `official docs` notes such as `brazil/api-reference/...`, and the last line gives the time taken (well under a second).

## 8. Start the proxy

The proxy is the only way the assistant reaches a model. Run it in its own terminal window and leave it open:

```bash
export GROQ_API_KEY="$(security find-generic-password -s groq -w)"
```

```bash
scopecraft proxy start
```

Skip the `export` line if you have no cloud key. The proxy prints its address (`http://127.0.0.1:8787`), the local model, a cloud line saying whether it has the key (never the key itself), and then one metadata-only line per request (project id, route, token counts; never your prompts). With the default `cloud.approvalMode: terminal`, this is also the terminal where you approve cloud requests. Stop it with Ctrl-C.

## 9. Run the doctor

In another terminal:

```bash
scopecraft doctor
```

Every line should be `OK`. `WARN` lines are worth reading; `SKIP` lines are checks that do not apply yet (outside a project, the `project` and `opencode` checks are skipped). Any `FAIL` makes it exit 1 and prints a `fix:` line. With the proxy running, the `cloud` line also asks Groq (through the proxy, without sending any content) whether your models exist and the key works.

## 10. Set up a project

In the ServiceNow project folder (a Fluent project, a folder of scripts, or an empty folder):

```bash
scopecraft init
```

It asks for the project name, whether it is confidential, whether the cloud is allowed, the app scope (e.g. `x_acme_widget`), the release (blank = `instance.release`) and the module, and saves them in `.scopecraft/project.json`. It then:

- registers the project, so the proxy can tell its requests apart (each project has its own address, `http://127.0.0.1:8787/p/<projectId>/v1`);
- writes `.scopecraft/.gitignore`, so the settings, state and redaction map are not committed (commit them only to a private repo, and only if the client allows it);
- creates the decision log and the mind map in the vault (`projects/<projectName>/mindmap.canvas`), and warns if a confidential project's map would sit in a cloud-synced folder;
- asks to write `opencode.json` (the proxy as the only model provider, the hidden agents pinned to it, the trimmed tool set, and the `search_vault` docs tool) and to copy the `AGENTS.md` instruction file. A file that already exists is never changed; for `opencode.json` it prints the entries to add by hand instead.

Then check the project:

```bash
scopecraft doctor
```

The `project` line names the project and whether the cloud is allowed, `redaction map` says the map cannot be committed, and `opencode` says `opencode.json points at http://127.0.0.1:8787/p/<projectId>/v1; opencode models lists only scopecraft/local`. If `opencode` lists other models, OpenCode could send requests past the proxy, unredacted and unapproved; see Troubleshooting.

To see what a cloud model would receive for a file, after redaction: `scopecraft redact-preview <file>` in the project folder. It changes nothing.

## 11. First session

Open the project folder in OpenChamber (or run `opencode` in it, in a terminal). The model shown is `gemma-4-26b-a4b-it-qat-mlx (local, via scopecraft)`.

1. Ask: *How do I call a script include from a client script with GlideAjax?*
   - The assistant calls the docs search tool (`scopecraft_search_vault`), usually opens the top result's note in the vault, and answers. Local answers take from a few seconds to about a minute.
   - The proxy terminal shows lines such as `event=request project=p-... route=local ... status=200`.
2. Ask: *Record that decision in the project state.*
   - The assistant runs `scopecraft state add ...` and reports an id such as `e-0001`.
   - In Obsidian, `projects/<projectName>/mindmap.canvas` shows the entry under its type.

That is a working session.

**Optional cloud check** (needs the key in the proxy terminal and a project with cloud allowed). Use a made-up file, not client code; for example `widget.js` containing `var gr = new GlideRecord('x_acme_widget_order'); gr.addQuery('u_acme_priority', 1); gr.query();`. Run `scopecraft redact-preview widget.js` to see what would be sent, then start a message with `/cloud`: *`/cloud` Explain what widget.js does.* The proxy terminal shows the exact redacted text and asks; type `y` to send it. The answer comes back with the real names restored. If you do not answer within `cloud.approvalTimeoutSeconds` (120 s), nothing is sent and the assistant shows the proxy's error.

## 12. Day to day and changes

- **Start working:** LM Studio's server, then the proxy (step 8, with the key export if you use the cloud), then OpenChamber or OpenCode in the project folder.
- **Update Scopecraft:** `git pull` in the source folder, then `pipx install --force ~/src/scopecraft`. Existing projects keep working. `init` never overwrites a project's `AGENTS.md`; to take a newer one, delete it and rerun `scopecraft init` in the project.
- **Change release:** edit `instance.release` in `~/.scopecraft/config.yaml`, then `scopecraft vault sync`. The old release's folder stays in the vault until you delete it.
- **Your own knowledge:** add, edit or delete markdown notes in `<vault>/custom/`, then `scopecraft vault reindex`. Search results label them as your own notes, never as official documentation.
- **Leave parts of the docs out:** set `docs.exclude` (globs such as `["better-together/**"]`), then `scopecraft vault sync`.
- **Change a project's settings:** rerun `scopecraft init` in it, or edit `.scopecraft/project.json`.
- **Rebuild a mind map:** `scopecraft mindmap update` in the project.

## 13. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `scopecraft: command not found` in a terminal | `~/.local/bin` is not on PATH | Run `pipx ensurepath`, open a new terminal |
| The assistant says `scopecraft` is not found | OpenChamber or OpenCode started before PATH was set | Quit it with Cmd-Q and start it again |
| doctor: `local model server` warns about the context, or answers stop short | The model is loaded with less than 16384 context | Reload it at 16384 and save that as its default (step 3) |
| `proxy start`: the port is taken | Another proxy (or program) uses 127.0.0.1:8787 | Stop the other one, or change `proxy.listen` and rerun `scopecraft init` in each project (the address is in `opencode.json`) |
| doctor: `opencode` FAIL, other models listed | Your global OpenCode config allows other providers (it overrides the project's denies), or `opencode.json` was edited | Remove `provider.use` allow rules from the global OpenCode config; compare `opencode.json` with what `scopecraft init` prints |
| doctor: `opencode` WARN, `opencode models` failed | OpenCode's background service could not start | Run `opencode models` in the project to see the error |
| doctor: the search_vault server command does not exist | The Python environment named in `opencode.json` moved (for example after reinstalling) | Delete `opencode.json` and rerun `scopecraft init`, or fix the path in it |
| The assistant does not search the docs | It decides itself; it cannot be forced | Ask it to search the docs first |
| The proxy log shows `cloud=blocked reason=...` | Cloud not allowed for this request (see below) | Depends on the reason |
| A request is refused, and the proxy log shows `route=none` and `trigger=context_overflow` | The conversation no longer fits the local model's context, and the cloud is not allowed | Run `/compact` in OpenCode or start a new session |

Reasons in the proxy log (`reason=...`) and what to do:

- `no_project_id`, `unknown_project`, `invalid_project_id`, `project_missing`, `project_invalid`, `project_id_mismatch`, `registry_unusable`: the proxy could not identify the project, so it serves the request locally and never sends it to the cloud. Rerun `scopecraft init` in the project and check with `scopecraft doctor`.
- `allow_cloud_false`, `cloud_disabled`: cloud is off for this project or everywhere, by your settings.
- `cloud_no_key`: the proxy terminal has no key; export it there (step 8) and restart the proxy.
- `no_allowed_model`: the project's `allowedCloudModels` leaves no configured model.
- `trigger_disabled`: `/cloud` was used while `user_request` is not in `cloud.triggers`.
- `too_large_minute`, `day_limit`, `limit_wait_timeout`, `cloud_too_large`, `cloud_rate_limited`: the request does not fit the free plan's limits; continue locally or try later.
- `approval_denied`, `approval_timeout`, `approval_error`: nothing was sent.
- `redaction_map_not_ignored`: the project's redaction map could be committed; add `.scopecraft/` to the repository's `.gitignore`.
- `redaction_...` (others): redaction refused the request (for example a secret it could not replace, an image, or a confidential tool name); nothing was sent.
- `cloud_key_rejected`, `cloud_client_blocked`: Groq rejected the key, or its firewall blocked the client; `scopecraft doctor` (with the proxy running) checks both.

## 14. Removing Scopecraft

`pipx uninstall scopecraft` removes the command. Your data stays where it is until you delete it: `~/.scopecraft/` (config, redaction profile, docs clone, search index, project registry), the Obsidian vault, and each project's `.scopecraft/` folder, `opencode.json` and `AGENTS.md`. Delete the key with `security delete-generic-password -s groq`.
