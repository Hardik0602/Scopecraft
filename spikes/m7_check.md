# M7 check on the Mac (user-run)

Synthetic project only. Run from any terminal; no key is needed. `<repo>` is the scopecraft checkout.

1. Set up a new project (answer the questions; say yes to `opencode.json` and `AGENTS.md`):

       mkdir ~/scopecraft-m7-check && cd ~/scopecraft-m7-check
       <repo>/.venv/bin/scopecraft init

   Expected: `Project ... set up (id p-xxxxxxxx)`, the mind map path under
   `~/Obsidian/ServiceNowVault/projects/<name>/mindmap.canvas`, `opencode.json: written`,
   `AGENTS.md: written`. Paste the output.

2. Record entries with awkward text:

       <repo>/.venv/bin/scopecraft state add --type decision --summary 'Use "x_acme_widget" [v2] {draft} <b>bold?</b> [[link?]]' --details "$(printf 'Long reasons. %.0s' {1..80})" --artifact brazil/api-reference/c_GlideAjaxAPI.md --artifact x_acme_widget_order --status done
       <repo>/.venv/bin/scopecraft state add --type issue --summary 'GlideAjax call fails for #tag $x$ ==mark==' --status blocked
       <repo>/.venv/bin/scopecraft state add --type change --summary 'Switch to GlideAggregate' --supersedes e-0001

   Expected: `Recorded e-0001 ...`, `Mind map updated: ...` each time.

3. In Obsidian, open the vault and then `projects/<name>/mindmap.canvas`.
   Expected: the map renders; quotes, brackets, `<b>`, `[[...]]`, `#tag`, `$x$`, `==mark==` show as plain
   text; the long details are cut with `…`; e-0001 is red with "superseded by e-0003", e-0002
   (blocked) is yellow, e-0003 has a "supersedes" arrow to e-0001; the GlideAjax file node opens the docs note. Send a screenshot.

4. iCloud Desktop & Documents check:

       ls -d ~/Library/Mobile\ Documents/com~apple~CloudDocs/Desktop

   Expected: the folder, or "No such file or directory". Paste the line.

5. Optional: with LM Studio and `<repo>/.venv/bin/scopecraft proxy start` running, activate the venv
   (`source <repo>/.venv/bin/activate`) in the terminal you launch OpenChamber or `opencode` from, open
   `~/scopecraft-m7-check`, ask the assistant to record a decision. Expected: it runs
   `scopecraft state add`, the proxy log shows `project=p-...`, and the map gains the entry.
