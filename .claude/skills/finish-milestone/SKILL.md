---
name: finish-milestone
description: Close out the current scopecraft milestone. Runs make check, verifies acceptance criteria one by one, updates decisions.md, checks doc sync, and writes the hand-off summary. Never commits.
disable-model-invocation: true
argument-hint: "[M0-M9]"
---

# Finish milestone $ARGUMENTS

1. Read `docs/plans/$ARGUMENTS.md`. If any step is unticked, list them and ask whether to finish them first or record them as not done.
2. Run `make check` (from M1 on). If it fails, fix the code and rerun. Never weaken, skip or `xfail` a safety test to get green; if you think a test is wrong, stop and ask.
3. Run `git status`, and `git check-ignore -v` on every new source or fixture folder, so nothing under `src/` or `tests/` is silently ignored.
4. Go through the acceptance criteria for $ARGUMENTS in `docs/DEVELOPMENT_GUIDE.md` section 8. Mark each one, in the plan file and in your reply:
   - **verified**: the command you ran and the relevant output line;
   - **needs the user's Mac**: the exact command and the output that would mean pass;
   - **not done**: why.
5. Run the `docs-sync` skill if any CLI command, flag or config key was added, renamed or removed.
6. Use the `record-decision` skill to add every decision and spike result from this milestone (including the plan's Notes) to `docs/decisions.md`.
7. Scan `git diff` for real-looking secrets, hosts, company names or client identifiers. Test data must be synthetic only.
8. Add `Status: finished <YYYY-MM-DD>` at the top of `docs/plans/$ARGUMENTS.md`.
9. For M5, M6 and M9, remind the user to run `/security-review` in a fresh session before committing.
10. Reply with: what changed (files), what you ran and saw, what is still unverified, and a suggested commit message. Do not commit, and do not start the next milestone.