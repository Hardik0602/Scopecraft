# Workflow: building scopecraft with Claude Code

How to work on this repo day to day: one-time setup, the loop for each milestone, every command with examples, and what to do when something goes wrong.

---

## 1. The big picture

- The build is split into milestones **M0 to M9** (see `docs/EXECUTION_PLAN.md` section 4).
- Each milestone runs in **fresh Claude Code sessions**. The repo is the memory, not the chat:
  - `docs/plans/M<n>.md`: the approved plan and progress checklist for a milestone
  - `docs/decisions.md`: spike results, decisions, open questions
  - git history: the code
- You drive each milestone with four commands:

| Command | When | What it does |
|---|---|---|
| `/start-milestone M<n>` | Once, at the start of a milestone | Checks gates, proposes a plan, waits for approval, saves the plan |
| `/resume-milestone M<n>` | Each later session within the same milestone | Reads the saved plan and carries on from the first unticked step |
| `/finish-milestone M<n>` | Once, when all steps are ticked | Runs checks, verifies acceptance criteria, updates decisions.md, writes a summary |
| `/security-review` | After M5, M6 and M9 only, in a new session | Independent read-only review of the diff against the security checklist |

Claude loads three more skills by itself when they apply: `record-decision`, `docs-sync` and `synthetic-test-data`. You never type these.

```
fresh session → /start-milestone → approve → build
                                              ↓ (session ends early?)
                                   fresh session → /resume-milestone → build
                                              ↓ (all steps ticked)
                                   /finish-milestone → [/security-review] → review diff → commit
                                              ↓
                                         next milestone
```

---

## 2. One-time setup (already done if `git log` shows commits)

```bash
# Tools
xcode-select --install            # git and make
brew install python@3.11 node     # Python for scopecraft, Node for npx @servicenow/sdk
# Install from their websites: Claude Code, LM Studio, OpenCode, OpenChamber, Obsidian

# Cloud key (Groq, D5) goes in the Keychain, never in ~/.zshrc or ~/.zprofile
security add-generic-password -s groq -a "$USER" -w
echo ${GROQ_API_KEY:+set}         # must print nothing in a normal terminal

# Repo
cd ~/path/to/servicenow-assist
git status                        # clean
```

Check Claude Code picks up the repo settings:

```bash
claude
```
- Type `/` and confirm `start-milestone`, `resume-milestone`, `finish-milestone` and `security-review` are listed.
- Run `/permissions` and confirm the allow, ask and deny rules from `.claude/settings.json` appear.
- Exit with `/exit` or Ctrl+D.

---

## 3. Starting a milestone

```bash
cd ~/path/to/servicenow-assist
git status                        # should be clean; commit or stash first if not
claude
```

Inside Claude Code:

1. Press **Shift+Tab** until the mode shows **plan mode**.
2. Run:
   ```
   /start-milestone M1
   ```
3. Claude reads `CLAUDE.md`, the guide, the execution plan and `decisions.md`, then either:
   - **stops**, because an earlier gate isn't met or an assumption it depends on is still open (fix that first), or
   - **replies with a plan**: milestone summary, acceptance criteria, numbered steps with files and tests, config keys touched, things only your Mac can run, and what's out of scope.

### Reviewing the plan
Before approving, check:
- Every step names the files and the tests.
- Nothing belongs to a later milestone.
- Commands for your Mac are exact and say what output to paste back.
- It uses simple choices (SQLite FTS, plain files) over heavier ones.

To correct it, reply in plain words, for example:
```
Step 4 is too big, split config loading from validation. Drop the keyring work, that's M6.
```

To approve, accept the plan when Claude Code asks, or say:
```
Approved.
```

Claude then writes the plan to `docs/plans/M1.md`, leaves plan mode, and starts step 1.

---

## 4. While Claude builds

Claude writes code and tests step by step and ticks each step in `docs/plans/M<n>.md` once its tests pass. Your jobs during this stage:

**Answer permission prompts.** Commands outside the allow list need your approval. `git add` and `git commit` always ask. Read the command before approving.

**Run things that need your Mac.** When Claude gives you a command, run it in a **separate terminal** and paste the output back. For example:
```bash
# Example: LM Studio reachable (M1 doctor check)
curl -s http://127.0.0.1:1234/v1/models | head
```

**Calls that use a real cloud key** (M0 spike S9, later M6 checks): only ever in a separate terminal, never inside Claude Code.
```bash
export GROQ_API_KEY="$(security find-generic-password -s groq -w)"
python3 spikes/s9_cloud/probe_models.py --provider groq   # example; use the script Claude names
unset GROQ_API_KEY                       # when done
```

**Keep it on track.** If Claude starts work from a later milestone, stop it:
```
Stop. That's M4 work. Add it to "Ideas for later" in decisions.md and go back to step 3.
```

**Ask for proof.** When Claude says something works:
```
Show me the command you ran and the output.
```

---

## 5. Continuing the next day, or when the context fills up

Close the session (`/exit`), then start a fresh one:

```bash
cd ~/path/to/servicenow-assist
claude
```
```
/resume-milestone M1
```

Claude:
1. reads `docs/plans/M1.md` and `decisions.md`;
2. checks the uncommitted work (`git status`, `git diff --stat`) and runs `make check`;
3. unticks anything that turns out to be broken;
4. tells you what's done, what's next and what's waiting on you;
5. carries on from the first unticked step without re-planning.

Don't run `/start-milestone` again for a milestone that already has a plan file; the skill will tell you so. If the plan itself needs to change, Claude asks first, edits the plan file and adds a note explaining why.

**Optional checkpoint commits within a big milestone:**
```bash
git add . && git commit -m "M2: steps 1-4 (manifest, convert)"
```

---

## 6. Finishing a milestone

When every step in the plan file is ticked, run (any mode):
```
/finish-milestone M1
```

Claude:
1. lists any unticked steps and asks what to do about them;
2. runs `make check` (ruff, type check, pytest) until it passes, without weakening safety tests;
3. checks no source or fixture folder is accidentally git-ignored;
4. marks each acceptance criterion as **verified** (with the command and output), **needs your Mac** (with the exact command), or **not done**;
5. syncs the docs if a command or config key changed;
6. records decisions in `docs/decisions.md`;
7. scans the diff for anything that looks like a real secret or client name;
8. marks the plan file `Status: finished`;
9. gives you a summary and a suggested commit message.

It doesn't commit.

### Your review before committing
```bash
git status
git diff --stat
git diff -- tests/                 # did any test get weaker?
git diff -- src/scopecraft/proxy src/scopecraft/redaction   # read carefully from M4 on
```

Run any "needs your Mac" commands from the summary and confirm they pass.

---

## 7. Security review (after M5, M6 and M9 only)

Before committing those milestones, start a **new** session, so the reviewer hasn't seen the code being written:

```bash
claude
```
```
/security-review
```

Or name a range explicitly:
```
/security-review main...HEAD
```

It runs in its own context and can only read and run `git diff`, `git log` and `git show`. It reports findings by severity with file:line and a suggested fix, and ends with "No blocking findings" only if that's true.

If there are blocking findings, fix them in a normal session:
```bash
claude
```
```
Fix the findings from the security review: <paste findings>. Keep the plan in docs/plans/M6.md and add a note for each fix.
```
Then run `/finish-milestone M6` again and repeat the security review.

---

## 8. Commit and move on

```bash
git add .
git commit -m "M1: project skeleton and config"      # use Claude's suggested message
git push                                             # Claude can't push; you do
```

Then start the next milestone in a **fresh** session (back to section 3):
```bash
claude
```
```
/start-milestone M2
```

---

## 9. M0 is different: the feasibility spikes

M0 produces no product code. Claude writes throwaway scripts in `spikes/`, results go to `spikes/output/` (git-ignored), and findings go in `docs/decisions.md`.

```
/start-milestone M0
```

| Spike | What you do on your Mac |
|---|---|
| S1 Local model benchmark | Start LM Studio's server with your model, run Claude's prompt set, watch speed and heat for 10+ minutes, paste the numbers back |
| S2 to S4 OpenCode stub | Start Claude's stub server, point OpenCode at it, use it normally, then paste the stub's request log, including the first request's size (A13) and whether a per-project URL works (A14) |
| S5 MCP tool | Register the test `search_vault` server in OpenCode and confirm it's listed and called |
| S6 Docs repo | Run `git ls-remote --heads https://github.com/ServiceNow/ServiceNowDocs.git \| grep brazil`, run Claude's size script, open the result in Obsidian and note how it feels |
| S7 Link format | Usually done by Claude alone |
| S8 Redaction prototype | Read the leak report Claude produces |
| S9 Cloud model | Run Claude's script in a separate terminal with the key loaded (section 4) and paste the results back |
| S10 NVIDIA terms | Read the current terms on build.nvidia.com and tell Claude what they say |

Leaving M0 means every assumption A1 to A14 in `decisions.md` is marked confirmed, changed or rejected, a local model and a cloud model are chosen, and Q1 and Q5 are decided.

```
/finish-milestone M0
```

**If a spike fails, stop.** Read the "If it fails" column in `docs/EXECUTION_PLAN.md` section 4, decide what to do, and record the decision before starting M1.

---

## 10. Quick reference

### Commands inside Claude Code
| You type | Use |
|---|---|
| Shift+Tab | Toggle plan mode (use it for `/start-milestone`) |
| `/start-milestone M<n>` | Begin a milestone |
| `/resume-milestone M<n>` | Continue a milestone in a new session |
| `/finish-milestone M<n>` | Close a milestone |
| `/security-review [range]` | After M5, M6 and M9, in a new session |
| `/permissions` | Check the allow, ask and deny rules |
| `/clear` | Clear context (prefer `/exit` and a new session between milestones) |
| `/exit` | End the session |

### Commands in your terminal
| Command | Use |
|---|---|
| `git status`, `git diff --stat` | See what changed |
| `git diff -- tests/` | Check no test got weaker |
| `git add . && git commit -m "..."` | Commit after review |
| `git push` | Push (Claude is blocked from this) |
| `export GROQ_API_KEY="$(security find-generic-password -s groq -w)"` | Load the key, only in a separate terminal for real cloud calls |
| `unset GROQ_API_KEY` | Remove it afterwards |

### Where things are
| Path | What |
|---|---|
| `docs/plans/M<n>.md` | Plan and progress for each milestone |
| `docs/decisions.md` | Assumptions, decisions, open questions, ideas for later |
| `docs/DEVELOPMENT_GUIDE.md` | The spec (sections 8 and 9: acceptance criteria and security checklist) |
| `docs/EXECUTION_PLAN.md` | Milestone order, gates, what to do when a spike fails |
| `.claude/skills/` | The skills behind the slash commands |
| `.claude/settings.json` | What Claude may and may not run |
| `spikes/` | M0 throwaway scripts (`spikes/output/` is git-ignored) |

---

## 11. When something goes wrong

| Problem | What to do |
|---|---|
| A slash command isn't listed when you type `/` | Run `claude` from the repo root; check the file is at `.claude/skills/<name>/SKILL.md` |
| `/start-milestone` refuses because a gate isn't met | Finish or record the missing item in `decisions.md`, or ask Claude what's missing |
| `/start-milestone` says a plan already exists | Use `/resume-milestone`, or tell it you want to re-plan from scratch |
| The session is slow or has forgotten things | `/exit`, new session, `/resume-milestone M<n>` |
| `make check` keeps failing | Let Claude fix the code; if it proposes loosening a safety test, say no |
| Claude wants to read `.env`, `~/.scopecraft` or your shell profile | Deny it; that's what the deny rules are for |
| `echo ${GROQ_API_KEY:+set}` prints `set` in a normal terminal | Remove the export from your shell profile and open a new terminal |
| A spike disproves an assumption | Stop, decide, record it in `decisions.md` before continuing |
| You want to change scope mid-milestone | Ask Claude to update `docs/plans/M<n>.md` with a note, or add the idea to "Ideas for later" |