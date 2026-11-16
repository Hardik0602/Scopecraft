---
name: start-milestone
description: Start work on one build milestone (M0 to M9) of snassist. Reads the spec, restates the milestone, lists acceptance criteria and proposes a plan, then stops for approval.
disable-model-invocation: true
argument-hint: "[M0-M9]"
---

# Start milestone $ARGUMENTS

Do not write or edit any code or product file in this skill. The output is a plan for the user to approve.

1. Read, in full: `CLAUDE.md`, `docs/DEVELOPMENT_GUIDE.md`, `docs/EXECUTION_PLAN.md`, `docs/decisions.md`.
2. Check the gate: every earlier milestone's gate in `docs/EXECUTION_PLAN.md` section 4 must be met according to `docs/decisions.md`. If it is not, say which item is open and stop.
3. If any `[VALIDATE]` assumption or open design question this milestone depends on is still `open` in `docs/decisions.md`, list it and ask whether to proceed.
4. Reply with exactly these sections:
   - **Milestone**: $ARGUMENTS stated in two or three sentences.
   - **Acceptance criteria**: copied from guide section 8, as a checklist.
   - **Plan**: ordered steps, each naming the files to create or change and the tests that cover it.
   - **Config keys or commands touched**: list them; each one triggers the `docs-sync` skill later.
   - **Needs the user's Mac**: anything you cannot run here (LM Studio, OpenCode, OpenChamber, Obsidian, the real NVIDIA key), with the exact command for the user to run and what output to paste back.
   - **Out of scope**: ideas you noticed that belong to later milestones (they go in `docs/decisions.md`, not code).
5. For M0 only: no product code. For each spike S1 to S10, say what throwaway script or prompt set you will write, where it lives (`spikes/`), and what the user runs.
6. Stop and wait for approval.