---
name: record-decision
description: Use whenever a spike result, design decision, changed assumption or out-of-scope idea needs to go into docs/decisions.md for the scopecraft build. Defines the format and evidence rules.
---

# Recording in docs/decisions.md

`docs/decisions.md` is the build's memory between sessions. Write to it; never rely on chat history.

## Assumption rows
- Change **Status** to `confirmed`, `changed` or `rejected` only with evidence: the command run, a number, an HTTP status, or a file count. "Seems fine" is not evidence.
- If the user ran it on their Mac, write "user-run" and paste the key line of their output.
- Fill **Date** (YYYY-MM-DD).
- If an assumption is `changed` or `rejected`, stop and tell the user before building on it.

## Decisions section
Newest first. One entry per decision:

    ### D<n>: <short title> (<YYYY-MM-DD>, M<k>)
    - **Decision:** one sentence.
    - **Why:** reasons and evidence.
    - **Alternatives considered:** what and why not.
    - **Affects:** files, config keys or commands. If a config key or command changed, run the docs-sync skill.

When a decision closes an item in "Open design questions", move it from there to here.

## Ideas for later
One line each, with the milestone where it might fit. Ideas never go into code during the current milestone.

## Never write
Real keys or tokens, real hostnames or instance URLs, client or company names, or real script excerpts. Use the names from the synthetic-test-data skill.