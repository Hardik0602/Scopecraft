# M8 checks on the Mac (user-run)

Synthetic projects and files only. No cloud key is needed except in the optional part of check 3.

## 1. PATH (choice A, [VALIDATE]); do this first

In a terminal:

    brew install pipx
    pipx install ~/Desktop/servicenow-assist
    pipx ensurepath

Open a **new** terminal window:

    scopecraft --version

Expected: `scopecraft 0.1.0`.

Then, with LM Studio's server and the proxy running (`scopecraft proxy start` in its own terminal):

1. Quit OpenChamber with Cmd-Q and start it again from the Dock.
2. Open `~/scopecraft-m7-check`.
3. Ask: *Run the shell command `scopecraft --version` and show me its output.*

Expected: `scopecraft 0.1.0`. Paste what the assistant shows. **If it says the command is not found, stop and tell Claude**; do not try other fixes first.

## 2. Doctor's OpenCode check

    cd ~/scopecraft-m7-check && scopecraft doctor

Expected, among the usual lines:

    [ OK ] redaction map: ... cannot be committed (git-ignored or not in a repo)
    [ OK ] opencode: opencode.json points at http://127.0.0.1:8787/p/p-vfaizhu2/v1; `opencode models` lists only scopecraft/local

`~/scopecraft-m7-check/opencode.json` still names the dev venv's Python for the search tool; that is fine while the venv exists. Paste the `project`, `redaction map` and `opencode` lines.

## 3. Fresh machine (choice B): a second Mac, future scope (D18)

Checks 1 and 2 were done on 2026-11-29. This check runs on another Mac that has never had Scopecraft, OpenCode or LM Studio set up.

1. Before you start, commit and push the M8 work, so the second Mac can clone it.
2. On the second Mac, follow `docs/setup.md` from step 1, **using only what it says** (including installing LM Studio and downloading the model). Write down every step that was unclear, wrong or failed, with the exact message.
3. Use a new project folder with synthetic content, for example `~/acme-widgets` containing the `widget.js` from setup.md step 11.

If someone else does this run, give them `docs/setup-test-report.md`: it asks for everything below in plain language (and tells them never to paste a key). Paste their filled-in report into a new Claude Code session and point it at the fresh-machine item in the ideas list of `docs/decisions.md` (M8 is closed, D18).

Paste back:

- each unclear or failed step, with the exact error;
- `scopecraft --version` and the full `scopecraft doctor` output in the project folder;
- the proxy's log lines for the first session (metadata only);
- whether OpenChamber (from the Dock) or OpenCode asked for permission to read the vault folder outside the project;
- whether a longer session compacted before the 16K context (OpenChamber shows it), or whether the proxy log showed `route=none` with `trigger=context_overflow`;
- optional: the `/cloud` check from setup.md step 11 with the key in the second Mac's Keychain (approve with `y`);
- whether the mind map in Obsidian shows the recorded decision.

Expected: a working session as defined in `docs/plans/M8.md` (choice C).

