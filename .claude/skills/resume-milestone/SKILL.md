---
name: resume-milestone
description: Continue a scopecraft milestone in a new session from its saved plan in docs/plans/, without re-planning.
disable-model-invocation: true
argument-hint: "[M0-M9]"
---

# Resume milestone $ARGUMENTS

1. Read `docs/plans/$ARGUMENTS.md`. If it does not exist, stop and tell the user to run `/start-milestone $ARGUMENTS`.
2. Read `CLAUDE.md` and `docs/decisions.md`. Read only the sections of `docs/DEVELOPMENT_GUIDE.md` that the remaining steps need.
3. Run `git status` and `git diff --stat` to see the uncommitted work. Open the changed files that belong to the last ticked step and the first unticked step.
4. Check that the ticked steps really are done: run `make check` (from M1 on). If something ticked is broken, untick it and say so.
5. Tell the user in a few lines: steps done, the step you will do next, anything from Notes or "Needs the user's Mac" that is still waiting on them.
6. Continue from the first unticked step, following the approved plan. Do not change the plan's scope. If a step turns out to need a change of plan, stop and ask; when agreed, edit the plan file and add a Note with the reason.
7. Keep ticking steps and adding Notes as you go. When every step is ticked, tell the user to run `/finish-milestone $ARGUMENTS`.