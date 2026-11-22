---
name: start-milestone
description: Start work on one build milestone (M0 to M9) of scopecraft. Reads the spec, restates the milestone, lists acceptance criteria and proposes a plan, then stops for approval and saves the approved plan to docs/plans/.
disable-model-invocation: true
argument-hint: "[M0-M9]"
---

# Start milestone $ARGUMENTS

Do not write or edit any code or product file in this skill. The output is a plan for the user to approve.

1. If `docs/plans/$ARGUMENTS.md` already exists, stop and tell the user to run `/resume-milestone $ARGUMENTS` instead, unless they say they want a new plan.
2. Read, in full: `CLAUDE.md`, `docs/DEVELOPMENT_GUIDE.md`, `docs/EXECUTION_PLAN.md`, `docs/decisions.md`.
3. Check the gate: every earlier milestone's gate in `docs/EXECUTION_PLAN.md` section 4 must be met according to `docs/decisions.md`. If it is not, say which item is open and stop.
4. If any `[VALIDATE]` assumption or open design question this milestone depends on is still `open` in `docs/decisions.md`, list it and ask whether to proceed.
5. Reply with exactly these sections:
   - **Milestone**: $ARGUMENTS stated in two or three sentences.
   - **Acceptance criteria**: copied from guide section 8, as a checklist.
   - **Plan**: ordered, numbered steps, each naming the files to create or change and the tests that cover it. Keep each step small enough to finish and verify on its own.
   - **Config keys or commands touched**: list them; each one triggers the `docs-sync` skill later.
   - **Needs the user's Mac**: anything you cannot run here (LM Studio, OpenCode, OpenChamber, Obsidian, the real NVIDIA key), with the exact command for the user to run and what output to paste back.
   - **Out of scope**: ideas you noticed that belong to later milestones (they go in `docs/decisions.md`, not code).
6. For M0 only: no product code. For each spike S1 to S10, say what throwaway script or prompt set you will write, where it lives (`spikes/`), and what the user runs.
7. Stop and wait for approval.
8. After the user approves (with any corrections applied), write the final plan to `docs/plans/$ARGUMENTS.md` in this shape, then start step 1:

       # $ARGUMENTS plan (approved <YYYY-MM-DD>)
       ## Acceptance criteria
       - [ ] ...
       ## Steps
       - [ ] 1. <step> — files: ... — tests: ...
       - [ ] 2. ...
       ## Needs the user's Mac
       - [ ] <command> — expected: ...
       ## Notes
       (decisions made during the build, blockers, things to tell the user)

   While building, tick each step (`- [x]`) as soon as it is done and its tests pass, and add a line under Notes for anything the next session must know.