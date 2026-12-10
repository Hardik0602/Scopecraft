# Setup test report

Thank you for testing the Scopecraft setup guide. The goal is to find out whether someone with a fresh Mac can follow [`setup.md`](setup.md) on their own, and where it is unclear or wrong. **Problems you hit are the useful part**, so write them all down, even small ones.

## How to use this form

1. Copy this whole page into a note or an email before you start (on GitHub: the **Raw** button, then select all and copy).
2. Follow `setup.md` from step 0, exactly as written. Do not look elsewhere for help unless you are stuck; if you do, write down what you looked up.
3. Fill in each section below as you go. Replace `...` with your answer. Paste Terminal output as it is (select it in Terminal, Cmd + C, then Cmd + V here).
4. Take screenshots where it helps (**Cmd + Shift + 4**, then drag over the area; the picture lands on your Desktop) and send them with the form.
5. Send the filled-in form and screenshots back to the person who asked you to test.

**With an AI helper** ([`testing-with-an-ai-helper.md`](testing-with-an-ai-helper.md)): your AI keeps a copy of this form in `~/scopecraft-test` and fills it in with you, so you do not need to copy it anywhere. Read what it wrote before you send it.

## Rules

- **Never paste your cloud API key, any password, or your Mac's login password** into this form or a screenshot. If a key appears on screen, leave it out of the screenshot. If you think a key was shared by mistake, delete it at your cloud provider and create a new one.
- **Use only made-up examples**: the test project `acme-widgets` and the questions in the guide. No real company code, names or customer data.
- Terminal output may show your Mac user name in folder paths (`/Users/<name>/...`). That is fine to send.

---

## About your Mac

- Chip (Apple menu > About This Mac): ...
- Memory: ...
- macOS version: ...
- Free disk space before you started: ...
- Was anything already installed? (Homebrew, git, Python, LM Studio, OpenCode, OpenChamber, Obsidian): ...
- Before you started, did `git --version` in Terminal print a version, or ask to install developer tools? ... (this decides which removal steps you run at the end)
- Had you used git with GitHub on this Mac before? ... (this decides whether you remove git's GitHub sign-in at the end)
- How comfortable are you with Terminal? (never used it / a little / often): ...

## Step by step

For every step write **done** or **stuck**, and note anything unclear, wrong, or different from the guide: a button or label with another name, a message the guide did not mention, a step that took very long.

| Step | Done or stuck? | Notes (unclear, different, slow, errors) |
|---|---|---|
| 0. Before you start | ... | ... |
| 1. Homebrew, git, Python, OpenCode | ... | ... |
| 2. Install the apps | ... | ... |
| 3. Get Scopecraft, install the command | ... | ... |
| 4. Local model in LM Studio | ... | ... |
| 5. Settings file | ... | ... |
| 6. Redaction profile, cloud key | ... | ... |
| 7. Documentation vault | ... | ... |
| 8. Start the proxy | ... | ... |
| 9. Doctor | ... | ... |
| 10. Set up a project | ... | ... |
| 11. First session | ... | ... |

If you got stuck, also write: what you did just before, the exact error message (paste it), and what you did to get past it.

...

## Things to copy from Terminal

**Step 1:** the "Next steps" lines Homebrew printed at the end of its install (paste them):

```
...
```

**Step 1 and 3:** the output of these commands:

```
brew --version:        ...
git --version:         ...
opencode --version:    ...
scopecraft --version:  ...
```

**Step 4:** LM Studio's version (LM Studio menu > About LM Studio): ...
Which model you downloaded: ...
Did you find the Context Length setting and the option to remember it? ...

**Step 2:** OpenChamber's version (OpenChamber menu > About OpenChamber): ...
Where did you download OpenChamber from? ...

**Step 7:** the last lines of `scopecraft vault sync` (the summary):

```
...
```

and the first two result lines of `scopecraft vault search "GlideRecord addQuery"`:

```
...
```

**Step 10:** the whole output of `scopecraft init`, and of `scopecraft doctor` run in the `acme-widgets` folder afterwards:

```
...
```

## First session (step 11)

- Did the model shown in OpenChamber say `(local, via scopecraft)`? ...
- After the GlideAjax question, did you see a documentation search step (`search_vault`)? ...
- Did the assistant open a note from the documentation? ...
- **Did OpenChamber ask for permission** to read a file or folder outside the project (the documentation)? If yes, what did the message say, and what did you click? ...
- How long did the first answer take, roughly? ...
- Did the answer look sensible to you? (You do not need to judge the code; "it looked like a real answer" is enough.) ...
- After "Record that decision in the project state", what id did the assistant report (for example `e-0001`)? ...
- Did the decision appear on the mind map in Obsidian (`projects` > your project > `mindmap.canvas`)? Screenshot, please. ...

Paste the lines the **proxy window** printed during these questions (they start with a date and `event=request`):

```
...
```

## Long chat test

Stay in the same chat and ask about 10 more questions, for example: *How do I write a Business Rule that runs after an incident is updated?*, *How do I count records with GlideAggregate?*, *What is a UI Policy?*, *How do I call a REST API from a Script Include?*, and follow-ups on the answers.

- How many questions did you ask in that chat? ...
- Did OpenChamber at some point say it was **compacting** or summarising the conversation? ...
- Did a request fail? If yes, paste the error shown in OpenChamber, and the proxy window's line for it (look for `route=none` or `context_overflow`):

```
...
```

## Cloud check (optional, only if you set up a cloud provider and its key)

- Did `scopecraft redact-preview widget.js` show placeholders such as `<TABLE_1>` instead of the made-up names? ...
- After `/cloud Explain what widget.js does.`, did the proxy window ask for approval? ...
- After typing `y`, did the answer appear in OpenChamber with the real (made-up) names? ...
- Paste the proxy window's lines for it (**check that no key is in them**):

```
...
```

## Removing everything (step 14, when you are done)

- Which level did you do? (A: Scopecraft only / B: everything) ...
- Which steps did you skip because the tool was there before? ...
- Did any command print an error other than `No such file or directory` or `Directory not empty`? Paste it:

```
...
```

- The final check: what did `scopecraft --version`, `opencode --version` and `brew --version` print after reopening Terminal? ...
- Did Homebrew's uninstaller list leftover files? Paste the list: ...
- If you got the files with git and it asked for a token: did you remove git's GitHub sign-in and delete the token on GitHub (step 14.2)? ...

## AI helper (only if an AI guided you)

See [`testing-with-an-ai-helper.md`](testing-with-an-ai-helper.md).

- Which AI did you use, and which version? ...
- Which steps did the AI run itself, and which did you do? ...
- Did it ever do or suggest something the guide did not say? What? ...
- Did you say no to a command it wanted to run? Which one, and why? ...
- Paste its final HELP LOG and summary (check that no key, token or password is in them):

```
...
```

## Overall

- Roughly how long did the whole setup take? ...
- The hardest or most confusing part: ...
- Anything the guide should explain better, or that you had to work out yourself: ...
- Anything else: ...
