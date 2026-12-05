# Setup test report

Thank you for testing the Scopecraft setup guide. The goal is to find out whether someone with a fresh Mac can follow [`setup.md`](../../setup.md) on their own, and where it is unclear or wrong. **Problems you hit are the useful part**, so write them all down, even small ones.

## How to use this form

1. Copy this whole page into a note or an email before you start (on GitHub: the **Raw** button, then select all and copy).
2. Follow `setup.md` from step 0, exactly as written. Do not look elsewhere for help unless you are stuck; if you do, write down what you looked up.
3. Fill in each section below as you go. Replace `...` with your answer. Paste Terminal output as it is (select it in Terminal, Cmd + C, then Cmd + V here).
4. Take screenshots where it helps (**Cmd + Shift + 4**, then drag over the area; the picture lands on your Desktop) and send them with the form.
5. Send the filled-in form and screenshots back to the person who asked you to test.

**With an AI helper** ([`testing-with-an-ai-helper.md`](../../testing-with-an-ai-helper.md)): your AI keeps a copy of this form in `~/scopecraft-test` and fills it in with you, so you do not need to copy it anywhere. Read what it wrote before you send it.

## Rules

- **Never paste your Groq API key, any password, or your Mac's login password** into this form or a screenshot. If a key appears on screen, leave it out of the screenshot. If you think a key was shared by mistake, delete it at console.groq.com and create a new one.
- **Use only made-up examples**: the test project `acme-widgets` and the questions in the guide. No real company code, names or customer data.
- Terminal output may show your Mac user name in folder paths (`/Users/<name>/...`). That is fine to send.

---

## About your Mac

- Chip (Apple menu > About This Mac): Apple M5
- Memory: 24 GB
- macOS version: 26.5.2
- Free disk space before you started: about 717 GiB (measured by the AI before pipx and OpenCode were installed; 705 GiB after the docs vault)
- Was anything already installed? (Homebrew, git, Python, LM Studio, OpenCode, OpenChamber, Obsidian): Homebrew, Apple's developer tools with git 2.50.1, Homebrew Python 3.14.6 and Obsidian 1.12.7 were already on the Mac. pipx, OpenCode, LM Studio and OpenChamber were not. **Note:** this was not a clean start. Before the AI helper page was used, the AI had already done steps 1 (pipx, OpenCode) and 3, and 5 to 7; see the HELP LOG.
- Before you started, did `git --version` in Terminal print a version, or ask to install developer tools? It printed a version (`git version 2.50.1 (Apple Git-155)`); `xcode-select -p` prints `/Library/Developer/CommandLineTools`.
- Had you used git with GitHub on this Mac before? No. For this test, git's GitHub sign-in was set up on 3 December with the GitHub CLI (`gh auth login`, `gh auth setup-git`), which the guide does not use; see the HELP LOG.
- How comfortable are you with Terminal? (never used it / a little / often): a little

## Step by step

For every step write **done** or **stuck**, and note anything unclear, wrong, or different from the guide: a button or label with another name, a message the guide did not mention, a step that took very long.

| Step | Done or stuck? | Notes (unclear, different, slow, errors) |
|---|---|---|
| 0. Before you start | done | Checked by the AI: M5, 24 GB, ample disk space, admin account. |
| 1. Homebrew, git, Python, OpenCode | done | Homebrew and git were already there. The AI ran `brew install pipx` and the OpenCode install. The OpenCode install was refused until its formula was trusted, which the guide does not mention; the pipx install changed `python3` to 3.15.2 (HELP LOG 2 to 4). |
| 2. Install the apps | done | Tester. The first download from lmstudio.ai was Bionic, not LM Studio; the guide has no link for OpenChamber (HELP LOG 5, 6). |
| 3. Get Scopecraft, install the command | done | AI: git clone (Way 2) to `~/scopecraft`, `pipx install`, `pipx ensurepath`. Later updated to commit 4dd7746 and reinstalled with step 12's command (HELP LOG 1, 7). |
| 4. Local model in LM Studio | done, with a difference | Tester. LM Studio 0.4.29. Model downloaded (MLX 4-bit, 15 GB; LM Studio did not ask which version), loaded in the Developer view with context 16384, server running on 127.0.0.1:1234. The server's model id is `google/gemma-4-26b-a4b-qat`, not the guide's `gemma-4-26b-a4b-it-qat-mlx`; config left unchanged by the tester's choice (HELP LOG 11). |
| 5. Settings file | done | AI copied the template unchanged: `release: brazil` (the tester was not sure) and the Gemma model (24 GB Mac). |
| 6. Redaction profile, cloud key | done (no key) | AI copied the redaction template unchanged. Cloud key skipped: everything stays local. |
| 7. Documentation vault | done | AI ran `vault sync` (with the older commit 34e9e81) and the search check; the search was checked again with 4dd7746. Opening the vault in Obsidian: tester, done (the mind map was viewed there in step 11) (HELP LOG 8). |
| 8. Start the proxy | done, with warnings | Tester, in their own Terminal window (needed step-by-step help to open Terminal and paste the command). It printed the model warning (HELP LOG 11) and `warning: no cloud key: there is no Keychain item with service 'groq'`, then `scopecraft proxy 0.1.0 listening on http://127.0.0.1:8787`. No macOS Keychain window appeared (no item exists), so there was nothing to Deny; the guide only describes the case with a key. Startup output under HELP LOG 12. |
| 9. Doctor | done: 0 failed, 2 warnings | AI, in the home folder. WARN `local model server` (model id, HELP LOG 11) and WARN `cloud` (no key, expected). `project` and `opencode` SKIP outside a project, as the guide says. |
| 10. Set up a project | done | AI ran `mkdir ~/acme-widgets`; tester ran `cd` and `scopecraft init` in a second window (scope typed as `x_acme_widgets ` with an extra s and a trailing space, instead of `x_acme_widget`; harmless for the test). Doctor in the project (AI): 0 failed, the same 2 warnings; `project`, `redaction map` and `opencode` OK, and `opencode models lists only scopecraft/local` as the guide wants, with OpenCode 2.4.4. |
| 11. First session | done, after a fix | Tester in OpenChamber 2.8.2. First try failed (HELP LOG 14); after changing `local.model` (HELP LOG 15), a new chat answered in about 1.5 minutes after one docs search, but with a wrong class name (`AbstractAjaxv2`); `e-0001` recorded with that error and shown on the mind map. No permission prompts reported. Optional parts: cloud check not possible (no key); "stop OpenCode's own model list download" skipped by the tester's choice. |

If you got stuck, also write: what you did just before, the exact error message (paste it), and what you did to get past it.

Not stuck for long anywhere; every problem and how it was solved is in the HELP LOG under "AI notes" at the end (the main one: the model name, HELP LOG 11, 14, 15).

## Things to copy from Terminal

**Step 1:** the "Next steps" lines Homebrew printed at the end of its install (paste them):

```
Not applicable: Homebrew was already installed.
```

**Step 1 and 3:** the output of these commands:

```
brew --version:        Homebrew 7.0.19
git --version:         git version 2.50.1 (Apple Git-155)
opencode --version:    opencode v2.4.4
scopecraft --version:  scopecraft 0.1.0
```

**Step 4:** LM Studio's version (LM Studio menu > About LM Studio): 0.4.29 (build 2, read from the app bundle by the AI)
Which model you downloaded: Gemma 4 26B A4B QAT from lmstudio.ai/models/google/gemma-4-26b-a4b-qat; LM Studio picked `lmstudio-community/gemma-4-26B-A4B-it-QAT-MLX-4bit` (15 GB) by itself. Server id: `google/gemma-4-26b-a4b-qat` (HELP LOG 11).
Did you find the Context Length setting and the option to remember it? Context Length: yes (the server reported `loaded_context_length: 16384`). The remember option: not confirmed by the tester.

**Step 2:** OpenChamber's version (OpenChamber menu > About OpenChamber): 2.8.2 (read from the app bundle by the AI)
Where did you download OpenChamber from? `OpenChamber-2.8.2-mac-arm64.dmg`; the AI pointed to openchamber.dev/download or github.com/openchamber/openchamber/releases. Signed and notarized (team 5J7WJGPA2Q).

**Step 7:** the last lines of `scopecraft vault sync` (the summary):

```
Synced release brazil (branch brazil, commit 08d5adb69e29) into /Users/drove/Obsidian/ServiceNowVault/brazil
  notes:   52828 added, 0 updated, 0 removed, 0 unchanged (52828 in total)
  skipped: 19 empty, 0 not UTF-8, 0 by docs.exclude, 2 not markdown or symlinks
  links:   234879 converted to vault links, 20616 left as web links
  skipped files are listed in the release folder's .sync-manifest.json
  index:   built 52828 docs notes, 0 custom notes, 215493 sections (392.2 MB) in 21.5 s
  note: docs.includeNowSdkExplain is set, but the Now SDK export is not built yet; skipped
  note: built a new search index: there was no index yet
```

and the first two result lines of `scopecraft vault search "GlideRecord addQuery"`:

```
[1] official docs: brazil/api-reference/server-api-reference/c_GlideRecordAPI.md
    GlideRecord - Global > GlideRecord - addQuery(String name, Object operator, Object value) > Scoped equivalent
(5 result(s) in 2 ms; words searched: GlideRecord, addQuery)
```

**Step 10:** the whole output of `scopecraft init`, and of `scopecraft doctor` run in the `acme-widgets` folder afterwards:

```
scopecraft init
Project name [acme-widgets]: Acme Widgets
Is the project confidential (client code or data)? [Y/n]: y
May the proxy send redacted requests to the cloud model? [y/N]: n
Application scope (blank for none): x_acme_widgets 
ServiceNow release (blank = instance.release, brazil): 
Target module or area (blank for none): 
Write opencode.json for OpenCode? [Y/n]: y
Copy the AGENTS.md instruction file? [Y/n]: y
Project Acme Widgets set up (id p-dkncoshd) in /Users/drove/acme-widgets
  settings:  .scopecraft/project.json (confidential, cloud not allowed)
  registry:  /Users/drove/.scopecraft/projects.json
  state:     ./.scopecraft/state.json
  mind map:  /Users/drove/Obsidian/ServiceNowVault/projects/Acme Widgets/mindmap.canvas (0 entries)
  AGENTS.md: written
  opencode.json: written
  .scopecraft/ is git-ignored (.scopecraft/.gitignore); commit it only to a private repo, and only if the client allows it
Next: run `scopecraft doctor` in this folder (it also checks the OpenCode setup), then open the folder in OpenChamber or OpenCode.

scopecraft doctor   (in ~/acme-widgets, run by the AI)
[ OK ] python: 3.15.2
[ OK ] global config: /Users/drove/.scopecraft/config.yaml (release brazil)
[ OK ] git: git version 2.50.1 (Apple Git-155)
[WARN] local model server: reachable, but gemma-4-26b-a4b-it-qat-mlx is not listed (served: google/gemma-4-26b-a4b-qat, text-embedding-nomic-embed-text-v1.5)
       fix: download and load gemma-4-26b-a4b-it-qat-mlx in LM Studio, or set local.model to a served model
[ OK ] proxy: running at http://127.0.0.1:8787 (version 0.1.0)
[WARN] cloud: the running proxy has no key from the Keychain item 'groq', so every cloud request is refused
       fix: store the key as docs/setup.md step 6 says, then stop the proxy and start it again (on a Mac it asks the Keychain, and macOS asks you to allow it)
[ OK ] cloud key: the proxy reads it from the Keychain item 'groq' at start (not checked here; the `cloud` line shows whether the running proxy has it)
[ OK ] vault: brazil at /Users/drove/Obsidian/ServiceNowVault/brazil: 52828 notes, commit 08d5adb69e29, last sync 2026-12-04T07:14:43Z (0 days ago)
[ OK ] search index: /Users/drove/.scopecraft/index/brazil.sqlite: 52828 docs notes, 0 custom notes, last updated 2026-12-04T07:15:14Z
[ OK ] redaction profile: /Users/drove/.scopecraft/redaction/default.yaml
[ OK ] project: Acme Widgets (p-dkncoshd), release brazil, confidential true, cloud blocked (project.json has allowCloud: false)
[ OK ] redaction map: /Users/drove/acme-widgets/.scopecraft/redaction.map.json cannot be committed (git-ignored or not in a repo)
[ OK ] opencode: opencode.json points at http://127.0.0.1:8787/p/p-dkncoshd/v1; `opencode models` lists only scopecraft/local
[ OK ] project registry: 1 project(s) in /Users/drove/.scopecraft/projects.json

0 failed, 2 warning(s).
```

## First session (step 11)

- Did the model shown in OpenChamber say `(local, via scopecraft)`? Yes (OpenChamber 2.8.2, screenshot from the tester): the model list has one provider, **scopecraft proxy**, with one model `gemma-4-26b-a4b-it-qat-mlx (local, vi…` (cut off), 16.4K context, marked default. Details panel: Provider scopecraft proxy; Capabilities Tool calling, Reasoning; Input text, image; Output text. The list also offers "+ Add new provider" and "Run on several models" (not used).
- After the GlideAjax question, did you see a documentation search step (`search_vault`)? The tester could not tell. The AI checked OpenCode's chat database read-only (`~/.local/share/opencode/opencode.db`, the acme-widgets chat only): one `scopecraft_search_vault` call, query `GlideAjax Script Include client script`, completed in about 0.1 s. Results: `brazil/api-reference/scripts/p_AJAX.md` (first), `c_GlideAjaxAPI.md`, `index.md`, `c_GlideRecordClientSideAPI.md`, `scripts/r_UsefulFieldScripts.md`. The excerpts it got did not contain `AbstractAjaxProcessor`.
- Did the assistant open a note from the documentation? No: no file-read step in that chat. It answered from the search excerpts and its own knowledge, which is likely where `AbstractAjaxv2` came from (the first result, p_AJAX.md, has the right class name in the full note).
- **Did OpenChamber ask for permission** to read a file or folder outside the project (the documentation)? If yes, what did the message say, and what did you click? None reported by the tester.
- How long did the first answer take, roughly? About 1.5 minutes: the chat was created at 08:05:50 UTC and the answer finished at 08:07:29 (from OpenCode's database); the model's own work took about 78 s. Tokens: 12,588 in, 938 out. A first try before the model-name fix failed (HELP LOG 14).
- Did the answer look sensible to you? (You do not need to judge the code; "it looked like a real answer" is enough.) Second try (new chat, after HELP LOG 15): it answered with a full, real-looking answer (Script Include, Client Script with `getXMLAnswer()`, a summary table, security and performance notes). **But it has a factual error:** it says the Script Include must extend `AbstractAjaxv2`. The brazil docs in the vault say `AbstractAjaxProcessor` (`brazil/api-reference/scripts/p_AJAX.md`: "must extend the AbstractAjaxProcessor class and be Glide AJAX enabled"); `AbstractAjaxProcessor` appears in 10 docs notes, `AbstractAjaxv2` in none (AI checked with `scopecraft vault search` and grep). So its code would not work as written. This is the kind of mistake the README's "Limits" section warns about.
- After "Record that decision in the project state", what id did the assistant report (for example `e-0001`)? `e-0001` (type decision, status done, artifact "Coding Standard"). Written to `~/acme-widgets/.scopecraft/state.json` at 2026-12-04T08:12:25Z and to the mind map (`mindmap.canvas` contains e-0001), checked by the AI. **Note:** the recorded summary repeats the wrong class: "Standardize GlideAjax implementation using getXMLAnswer and AbstractAjaxv2." So a hallucination from the answer became a project "coding standard" without any check; the guide and `AGENTS.md` might ask the assistant to check facts against the docs before recording them.
- Did the decision appear on the mind map in Obsidian (`projects` > your project > `mindmap.canvas`)? Screenshot, please. Yes (tester). Screenshot: `step11-mindmap.png` in this folder. It shows a "Decisions (1)" node linked to the card "e-0001 · decision · done · 2026-12-04T08:12:25Z" with the summary and details (including the wrong `AbstractAjaxv2`).

Paste the lines the **proxy window** printed during these questions (they start with a date and `event=request`):

```
Not copied: the proxy window's request lines were not pasted before the proxy was stopped.
Only the start lines were kept (HELP LOG 12 and 15).
```

## Long chat test

Stay in the same chat and ask about 10 more questions, for example: *How do I write a Business Rule that runs after an incident is updated?*, *How do I count records with GlideAggregate?*, *What is a UI Policy?*, *How do I call a REST API from a Script Include?*, and follow-ups on the answers.

- How many questions did you ask in that chat? 10 after the first session's two: 8 different questions, 2 of them sent again after a compact (details below; from OpenCode's database, checked read-only by the AI).
- Did OpenChamber at some point say it was **compacting** or summarising the conversation? Not by itself: it never compacted on its own. Both compactions came from the tester typing `/compact` after an error.
- Did a request fail? If yes, paste the error shown in OpenChamber, and the proxy window's line for it (look for `route=none` or `context_overflow`):

```
{
  "error": {
    "message": "scopecraft proxy: scopecraft proxy: the request is about 16443 tokens, more than local.maxContextTokens (16384), and the cloud is blocked for this request (reason: allow_cloud_false). Start a new session or compact this one.",
    "type": "proxy_error",
    "code": "allow_cloud_false"
  }
}
```

What happened (OpenCode's database): the answer to the REST question hit the output token limit, OpenCode then sent its own follow-up ("Your last response hit the output token limit (stop reason: length) ...") to continue, and that request was about 16,443 tokens, just over `local.maxContextTokens` (16384); with the cloud not allowed, the proxy refused it. OpenChamber did not compact on its own before that. The message says "scopecraft proxy:" twice, and its `code` is `allow_cloud_false` although the cause is the size (the guide's step 13 looks for `trigger=context_overflow`). Proxy window line: not copied (the proxy was later stopped). Docs searches in the long chat: only one (`Business Rule pattern after update`); the GlideAggregate, UI Policy and REST answers used no docs search. The chat used 92,092 input and 4,979 output tokens in all.

Then the guide's step 13 fix: the tester typed `/compact` in the same chat. It worked (compaction recorded at 08:53:48 UTC). The tester asked the REST question again (08:55:37); it answered in about 2 minutes (08:57:46), with no error and no docs search. So 7 questions in all in that chat, the REST one twice. After that the chat totals were 108,763 input and 6,424 output tokens.

Three more questions in the same chat: "Can you show an example?" (09:05, answered in about 1.5 min), "What's the difference between a UI Policy and a Client Script?" (09:07, about 1.5 min), "How do I handle errors in a REST call from a Script Include?" (09:09). The third hit the same problem again: the answer hit the output token limit, OpenCode's automatic continue request was about 16,438 tokens, and the proxy refused it with the same `allow_cloud_false` message. The tester ran `/compact` again (09:10:58) and asked again (09:11:06); it answered in about 2.3 minutes. So: 10 questions sent after the first session (8 different ones, 2 resent after a compact); context overflow twice, both times after an answer was cut off by the output limit, never compacted automatically, both fixed with `/compact`. No docs search at all after the Business Rule question. Final chat totals: 161,029 input and 10,546 output tokens.

## Cloud check (optional, only if you created a Groq key)

Not done: no Groq key was created, and the project was set up with the cloud not allowed.

## Removing everything (step 14, when you are done)

- Which level did you do? (A: Scopecraft only / B: everything) B, on 4 December. The AI ran 14.1 (`opencode service stop`), 14.2, 14.4, 14.5 and 14.7 (one command per approval) and deleted the two installers in Downloads after the tester's yes; the tester stopped the proxy and quit the apps (14.1), dragged LM Studio and OpenChamber to the Trash, edited `~/.zshrc` and `~/.zprofile`, and emptied the Trash.
- Which steps did you skip because the tool was there before? 14.6 (Obsidian) and 14.8 (Homebrew; Apple's developer tools). 14.3 did not apply (no other projects). In 14.2, the Keychain line (no `groq` item) and the git credential line (git never asked for a token; GitHub sign-in was through the GitHub CLI, see "Left over" below).
- Did any command print an error other than `No such file or directory` or `Directory not empty`? Paste it: no error. `brew uninstall pipx` printed a warning and autoremoved packages:

```
Warning: The following openssl@4 configuration files have not been removed!
If desired, remove them manually with `rm -rf`:
  /opt/homebrew/etc/openssl@4
  ...
==> Autoremoving 2 unneeded formulae:
openssl@4
python@3.15
```

  `brew uninstall opencode-v2` autoremoved ripgrep and pcre2. The final `rmdir` printed `Directory not empty` for `~/.local/share`, `~/.local/state`, `~/.local`, `~/.config` and `~/.cache` (they still hold `gh`, an empty `~/.local/share/man` from pipx, and a `huggingface` cache not from this test).
- The final check: what did `scopecraft --version`, `opencode --version` and `brew --version` print after reopening Terminal? In the AI's shell: `scopecraft` and `opencode` not found, `Homebrew 7.0.19`. Tester's shell after editing the settings files: `zsh: command not found: scopecraft`, `zsh: command not found: opencode`, `Homebrew 7.0.19`. As expected.
- Did Homebrew's uninstaller list leftover files? Paste the list: not run (Homebrew was already there).
- If you got the files with git and it asked for a token: did you remove git's GitHub sign-in and delete the token on GitHub (step 14.2)? Not applicable: git did not ask for a token. See "Left over" below.
- AI's last look: none of the files and folders step 14 removes still exist (one listing); Obsidian.app and Homebrew remain on purpose.
- Left over from the test, not covered by step 14 (decided with the tester afterwards):
  - GitHub CLI `gh`, its sign-in and git's credential settings for github.com and gist.github.com: **kept** (tester's choice).
  - `python3`: relinked to Homebrew's 3.14.6 with `brew unlink python@3.14 && brew link python@3.14`, as before the test (checked: `python3 --version` prints 3.14.6).
  - `/opt/homebrew/etc/openssl@4` (Homebrew's leftover warning) and the empty `~/.local/share/man`: removed.
  - Homebrew's developer mode: turned back off on 3 December. The `anomalyco/tap` trust setting went away with `brew untap` (not checked separately).
  - Not from this test, left alone: `~/.cache/huggingface`.

## AI helper (only if an AI guided you)

See [`testing-with-an-ai-helper.md`](../../testing-with-an-ai-helper.md).

- Which AI did you use, and which version? Claude Code in the Claude desktop app (Code tab), model Claude Opus 5.5 (`claude-opus-5-5`). Not in Terminal, so the page's "restart me in a new Terminal window" steps did not apply; no restart was needed.
- Which steps did the AI run itself, and which did you do?
  - AI: step 0 checks; step 1 `brew install pipx` and the OpenCode install (before the AI helper page was used); step 3 (git clone, `pipx install`, `pipx ensurepath`, later the update); step 5 and step 6's redaction template (copies); step 7 (`vault sync`, search check); step 9 and the doctor in step 10; `mkdir ~/acme-widgets`; all checks (curl, doctor, OpenCode's database, the vault); the `local.model` change (with the tester's yes); step 14's 14.1 `opencode service stop`, 14.2, 14.4, 14.5, 14.7, the two installers.
  - Tester: step 2 (the apps), step 4 (LM Studio), step 7's Obsidian part, step 8 (the proxy, twice), `scopecraft init`, step 11 and the long chat test in OpenChamber (including `/compact` twice), the mind map check and screenshot, step 14's quitting apps, dragging apps to the Trash, editing the two settings files, emptying the Trash, the final version checks.
- Did it ever do or suggest something the guide did not say? What?
  - Installed the GitHub CLI and set up git's GitHub sign-in with it (to clone the private repository), on 3 December.
  - Trusted the OpenCode Homebrew formula (`brew trust --formula ...`), after a yes; the guide does not mention it.
  - Changed `local.model` to `google/gemma-4-26b-a4b-qat` (after a yes), to fix the model name mismatch.
  - Read OpenCode's chat database (read-only, the test chat only) to answer report questions the tester could not.
  - Checked the first answer's class name against the docs vault.
  - After removal: relinked Homebrew Python 3.14, and removed `/opt/homebrew/etc/openssl@4` and an empty folder (tester's choice).
- Did you say no to a command it wanted to run? Which one, and why? No command was refused. The tester first chose to leave `local.model` unchanged (to see what happens), and chose "skip" for step 11's optional model-list setting.
- Paste its final HELP LOG and summary (check that no key, token or password is in them): the HELP LOG is in "AI notes" at the end of this report (entries 1 to 17). Summary:

```
Summary (AI helper)

Result: setup worked on an M5 / 24 GB Mac in 1 to 2 hours of the tester's time,
but only after one fix the guide does not cover.

Hardest or most confusing parts:
1. Model name (HELP LOG 11, 14, 15). LM Studio serves the model as
   google/gemma-4-26b-a4b-qat; the guide and config.example.yaml use
   gemma-4-26b-a4b-it-qat-mlx. The first question failed: LM Studio tried to
   load a second copy and its memory guardrail stopped it. Fixed by changing
   local.model. The tester called this the hardest part.
2. Getting LM Studio itself (HELP LOG 5): lmstudio.ai gave the tester Bionic,
   a different app; and loading a model in a chat does not start the server.
3. Homebrew 7 refuses the OpenCode tap until it is trusted (HELP LOG 3).
4. Answer quality: the first answer named a class that does not exist
   (AbstractAjaxv2; the docs say AbstractAjaxProcessor). The assistant searched
   once, got the right note first, but did not open it; then it recorded the
   wrong class as a "Coding Standard" decision (e-0001). In the long chat it
   stopped searching the docs after the second question.
5. Long chat (report section): two context overflows, both right after an
   answer hit the output limit and OpenCode auto-continued. OpenChamber never
   compacted by itself; /compact fixed both. The error says "scopecraft proxy:"
   twice and has code allow_cloud_false although the cause is size.
6. Removal: ~/.zshrc also held an LM Studio CLI block not listed in 14.9;
   removing pipx also removed Python 3.15 and left python3 on Apple's 3.9.6
   (HELP LOG 16, 17).

This was not a clean fresh-Mac test: Homebrew, git, Python 3.14 and Obsidian were
already there, and the AI did steps 1, 3 and 5 to 7 before the AI helper page was
used (HELP LOG 9, 10).
```

## Overall

- Roughly how long did the whole setup take? 1 to 2 hours (tester's estimate, from installing the apps to the end of the long chat test, without breaks). Spread over 3 and 4 December, with the AI doing several steps.
- The hardest or most confusing part: the model name mismatch (tester): the first chat failed until `local.model` was changed (HELP LOG 11, 14, 15).
- Anything the guide should explain better, or that you had to work out yourself: nothing to add beyond the HELP LOG (tester).
- Anything else: ...

## AI notes

### CURRENT STEP

Step 11 main part done (e-0001 on the mind map). Optional parts: both skipped (model-list setting: tester's choice, so nothing to undo in 14.9 for it; cloud check: no key). Long chat test: done (10 questions; 2 overflows, both fixed with `/compact`; recorded). Overall: done. Removal (level B) done and checked; extras decided; "AI helper" section written. Next: the tester reads this report, checks it holds no key, token or password, and sends it with `step11-mindmap.png`; when they say it is sent, the AI runs `rm -rf ~/scopecraft-test` as its last command. Then (about 10 more questions in the same chat), then "Overall", then removal. Project id p-dkncoshd. First try failed (HELP LOG 14); `local.model` changed to `google/gemma-4-26b-a4b-qat` and proxy restarted at 2026-12-04T08:03:33Z (HELP LOG 15); doctor 0 failed, 1 warning. Then ask about step 11's two optional parts (cloud check: not possible, no key). Still open from step 7: the tester opens the vault in Obsidian. Still open from step 4: the tester's notes on LM Studio's Context Length and remember option. Known: the server's model id differs from `local.model` (HELP LOG 11), left unchanged on purpose.

The AI helper is Claude Code in the Claude desktop app (Code tab), not in Terminal. It cannot be "restarted from a new Terminal window"; a new Claude Code session started in `~/scopecraft-test` with the guide's continue line does the same.

### BEFORE LIST

Already on the Mac before the test (skip these in step 14):
- Homebrew (14.8: skip)
- Apple's developer tools with git (14.8 `sudo rm` line: skip)
- Obsidian (14.6: skip)
- Homebrew Python 3.14.6 (not removed by the guide)

Not there before; installed for the test (remove in step 14):
- pipx, OpenCode (14.7)
- LM Studio (14.4)
- OpenChamber (14.5)

Installed for the test but not covered by step 14 (to decide with the tester at the end, needs a yes):
- GitHub CLI `gh` (Homebrew), its sign-in (keychain, `~/.config/gh`) and git's credential settings for github.com and gist.github.com written by `gh auth setup-git`.
- Homebrew dependencies added or upgraded by `brew install pipx` and the OpenCode install: python@3.15, openssl@4, pcre2, ripgrep, and upgrades of ca-certificates, lz4, readline, sqlite, xz, zstd.
- The trust setting for `anomalyco/tap/opencode-v2`.
- A second clone at the Claude session's own folder (deleted with that session).

Git with GitHub before the test: no.

### HELP LOG

1. **Step 3 (Way 2), 3 Dec.** Cloning the private repository needed GitHub sign-in. There was no `gh` and no SSH key. The guide says git asks for a user name and token. What was done: the AI installed the GitHub CLI (`brew install gh`), the tester signed in with `gh auth login --web`. The first attempt stalled at gh's "Press Enter to open github.com/login/device" prompt; a second run without that prompt worked. Then `git clone` worked. Worked: yes. The guide's 14.2 git credential line does not cover this sign-in.
2. **Step 1, `brew install pipx`.** It installed python@3.15 (3.15.2) and printed `Warning: These files were overwritten during the brew link step: /opt/homebrew/bin/python3, pip3, ...` (backed up to `~/Library/Caches/Homebrew/Backup`). `python3` changed from 3.14.6 to 3.15.2; it also upgraded ca-certificates, lz4, readline, sqlite, xz and zstd and added openssl@4. The guide does not mention it. Worked: yes (3.15.2 is the version constraints.txt was frozen on).
3. **Step 1, OpenCode.** `brew install anomalyco/tap/opencode-v2` (after `brew tap`) failed: `Error: Refusing to load formula anomalyco/tap/opencode-v2 from untrusted tap anomalyco/tap. Run brew trust --formula anomalyco/tap/opencode-v2 or brew trust anomalyco/tap to trust it.` The guide does not mention it (Homebrew 7.0.19). What was done: after the tester's yes, `brew trust --formula anomalyco/tap/opencode-v2`, then the install. Worked: yes. Also: the AI's `brew cat` turned on Homebrew's developer mode; turned off again with `brew developer off`.
4. **Step 1, OpenCode version.** 2.4.4 installed; the guide was tested with 2.3.2. Not yet known whether it matters (step 9/10 doctor).
5. **Step 2, LM Studio.** The tester's download from lmstudio.ai was **Bionic** (Element Labs' separate agent app, 1.2.4), not LM Studio. The guide says only "LM Studio (lmstudio.ai)". What was done: the AI explained the difference; the tester installed LM Studio 0.4.29 from its DMG. Bionic was removed. Worked: yes. Suggestion: the guide should name the right download.
6. **Step 2, OpenChamber.** The guide gives no link. The AI found openchamber.dev/download and github.com/openchamber/openchamber/releases (Homebrew cask points to the same). Version 2.8.2; the guide was tested with 2.7.3. Some web sources say the app bundles its own OpenCode, while the guide says it uses the one from step 1; to check in step 11.
7. **Step 3, version.** The first clone was commit 34e9e81. On 4 Dec the AI helper page existed only in later commits, so `~/scopecraft` was updated with `git pull` to 4dd7746 and reinstalled with step 12's `pipx install --force ...` command. Steps 5 to 7 had been done with 34e9e81.
8. **Step 7.** Sync summary printed `note: docs.includeNowSdkExplain is set, but the Now SDK export is not built yet; skipped`, which the guide does not mention. 19 empty files and 2 others skipped. Search worked.
9. **Test start.** The tester's instruction named `~/Downloads/ServiceNow-Assist-main/docs/testing-with-an-ai-helper.md`; that folder did not exist. The page was read from the GitHub version of the repository. The preparation used `~/scopecraft` (a git clone, not the ZIP).
10. **AI rule broken before the page was read.** Before this page was used, the AI had read `CLAUDE.md`, `pyproject.toml`, `Makefile` and `config.example.yaml` in the repository while checking requirements, and earlier ran steps the page assigns to the AI anyway. From the preparation on, it reads only the three copies.
11. **Step 4, model download.** The tester found the model as `google/gemma-4-26b-a4b-qat` (lmstudio.ai/models/google/gemma-4-26b-a4b-qat); the guide's name `gemma-4-26b-a4b-it-qat-mlx` does not appear on that page. LM Studio did not ask which version to download: it picked the MLX one by itself (`lmstudio-community/gemma-4-26B-A4B-it-QAT-MLX-4bit`), which is right for this Mac. After loading (Developer view, context 16384, server running on 127.0.0.1:1234 only), `curl -s http://127.0.0.1:1234/v1/models` lists the model as **`google/gemma-4-26b-a4b-qat`**, not `gemma-4-26b-a4b-it-qat-mlx` as in step 4 and `local.model` in `config.example.yaml`. LM Studio's API shows `compatibility_type: mlx`, `quantization: 4bit`, `loaded_context_length: 16384`. So the guide's check ("the output contains the model's name") does not pass as written, and the proxy would ask for a model id the server does not have. Also, the tester first loaded the model in a chat, which does not start the server; the Developer view did. The tester chose to leave `local.model` as the guide sets it, to see what the next steps (proxy, doctor) report about it.
12. **Step 8, proxy start output** (tester's window, pasted):

    ```
    warning: reachable, but gemma-4-26b-a4b-it-qat-mlx is not listed (served: google/gemma-4-26b-a4b-qat, text-embedding-nomic-embed-text-v1.5)
      fix: download and load gemma-4-26b-a4b-it-qat-mlx in LM Studio, or set local.model to a served model
    Reading the cloud key from the Keychain item 'groq' (macOS should now ask you to allow it; if no window appears, that item does not ask before every read: see docs/setup.md step 6) ...
    warning: no cloud key: there is no Keychain item with service 'groq' for your macOS account
    scopecraft proxy 0.1.0 listening on http://127.0.0.1:8787
      project URL for OpenCode: http://127.0.0.1:8787/p/<projectId>/v1
      local model: gemma-4-26b-a4b-it-qat-mlx at http://127.0.0.1:1234/v1
      cloud: groq openai/gpt-oss-120b; NO key in the Keychain item 'groq': cloud requests will be refused; approval in the terminal (120 s, no answer = deny)
    Press Ctrl-C to stop. One metadata-only log line per request follows.
    2026-12-04T07:43:46Z event=proxy_start port=8787
    ```

    The proxy still tries the Keychain without a key. Its message says a missing window means the item "does not ask before every read", which is misleading when there is no item at all (the next line says so). The guide's step 8 says "Without a key ... click Deny, or skip step 6", but no window appears.
13. **Step 9, doctor output** (home folder):

    ```
    [ OK ] python: 3.15.2
    [ OK ] global config: /Users/drove/.scopecraft/config.yaml (release brazil)
    [ OK ] git: git version 2.50.1 (Apple Git-155)
    [WARN] local model server: reachable, but gemma-4-26b-a4b-it-qat-mlx is not listed (served: google/gemma-4-26b-a4b-qat, text-embedding-nomic-embed-text-v1.5)
           fix: download and load gemma-4-26b-a4b-it-qat-mlx in LM Studio, or set local.model to a served model
    [ OK ] proxy: running at http://127.0.0.1:8787 (version 0.1.0)
    [WARN] cloud: the running proxy has no key from the Keychain item 'groq', so every cloud request is refused
           fix: store the key as docs/setup.md step 6 says, then stop the proxy and start it again (on a Mac it asks the Keychain, and macOS asks you to allow it)
    [ OK ] cloud key: the proxy reads it from the Keychain item 'groq' at start (not checked here; the `cloud` line shows whether the running proxy has it)
    [ OK ] vault: brazil at /Users/drove/Obsidian/ServiceNowVault/brazil: 52828 notes, commit 08d5adb69e29, last sync 2026-12-04T07:14:43Z (0 days ago)
    [ OK ] search index: /Users/drove/.scopecraft/index/brazil.sqlite: 52828 docs notes, 0 custom notes, last updated 2026-12-04T07:15:14Z
    [ OK ] redaction profile: /Users/drove/.scopecraft/redaction/default.yaml
    [SKIP] project: /Users/drove is your home folder: its .scopecraft folder holds Scopecraft's global settings, not a project; run doctor in a project folder to check one
    [SKIP] opencode: needs a valid, identified project (see above)
    [ OK ] project registry: 0 project(s) in /Users/drove/.scopecraft/projects.json

    0 failed, 2 warning(s).
    ```

    The `cloud` WARN is expected without a key, but the guide's step 9 does not say a tester without a key will see it; its `fix:` tells them to store a key, although step 6 says the key is optional.
14. **Step 11, first question failed.** After the GlideAjax question, OpenChamber showed: `Opencode failed to send message with error: scopecraft proxy: the local model server returned HTTP 400: Failed to load model "gemma-4-26b-a4b-it-qat-mlx". Error: Model loading was stopped due to insufficient system resources. Continuing to load the model would likely overload your system and cause it to freeze. If you think this is incorrect, you can adjust the model loading guardrails in settings.` Cause (AI's reading): the proxy asks LM Studio for `gemma-4-26b-a4b-it-qat-mlx` (HELP LOG 11). That id is not loaded, so LM Studio tries to load a model for it on demand, next to the copy already loaded as `google/gemma-4-26b-a4b-qat` (still `loaded`, context 16384, afterwards), and its memory guardrail stops it (24 GB Mac; about 6 GB of swap in use at the time). The guide's step 13 has no entry for this. Not done: changing LM Studio's guardrails (that could freeze the Mac).
15. **Fix for 11 and 14, with the tester's yes.** The AI changed only `local.model` (line 29) in `~/.scopecraft/config.yaml` from `gemma-4-26b-a4b-it-qat-mlx` to `google/gemma-4-26b-a4b-qat`, the id LM Studio's server reports. The tester restarted the proxy (Ctrl + C, `scopecraft proxy start`); the model warning was gone and it printed `local model: google/gemma-4-26b-a4b-qat at http://127.0.0.1:1234/v1` (2026-12-04T08:03:33Z). Doctor in `~/acme-widgets`: `[ OK ] local model server: http://127.0.0.1:1234/v1/models serves google/gemma-4-26b-a4b-qat, loaded with 16384 context`, 0 failed, 1 warning (cloud, no key). `opencode.json` still labels the model `gemma-4-26b-a4b-it-qat-mlx (local, via scopecraft)`; doctor's opencode check still OK, so left as is. Suggestion: the guide (step 4 and `config.example.yaml`) should use the id LM Studio reports, or tell the tester to copy it from `curl -s http://127.0.0.1:1234/v1/models` into `local.model`.
16. **Step 14.9, Terminal settings.** `~/.zshrc` held the pipx lines the guide lists (`# Created by pipx on 2026-12-03 16:32:38` and the `.local/bin` PATH line), and also a block the guide does not mention: `# Added by LM Studio CLI (lms)`, `export PATH="$PATH:/Users/drove/.lmstudio/bin"`, `# End of LM Studio CLI section`. LM Studio added it on its own (no `lms` step in the guide). The tester removed both blocks in TextEdit. Suggestion: step 14.9 should list the LM Studio CLI block.
17. **Step 14.7, Python.** `brew uninstall pipx` also autoremoved python@3.15 and openssl@4 (and `brew uninstall opencode-v2` removed ripgrep and pcre2). After that, `python3` was Apple's 3.9.6 (`/usr/bin/python3`), not Homebrew's 3.14.6 as before the test, because installing pipx had replaced the unversioned python3 links (HELP LOG 2). Homebrew also left `/opt/homebrew/etc/openssl@4` config files and printed a warning about them. The guide's step 14 does not mention either.