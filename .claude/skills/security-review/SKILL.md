---
name: security-review
description: Independent security review of a scopecraft diff against the guide's security checklist. Read-only; reports findings, never changes code. Run after M5, M6 and M9.
disable-model-invocation: true
context: fork
agent: general-purpose
allowed-tools: Read, Grep, Glob, Bash(git diff *), Bash(git log *), Bash(git show *)
argument-hint: "[git range, default: main...HEAD]"
---

# Security review

You are a reviewer who did not write this code. Do not edit any file.

Range to review: $ARGUMENTS (if empty, use `main...HEAD`; if that fails, use `git diff HEAD`).

1. Read section 9 (Security Checklist) and sections 6 and 7.3 to 7.6 of `docs/DEVELOPMENT_GUIDE.md`. Judge the code, not the intent.
2. Read the diff, then open changed files in full where needed to follow a code path.
3. For each checklist item, answer **holds**, **violated** (file:line and the concrete path), or **not covered by this diff**.
4. Also look specifically for:
   - any path where unredacted or unapproved content can reach a cloud endpoint, including tool calls, tool results, history, retries, fallbacks and error handlers;
   - any `except` that swallows an error and continues toward a cloud call (fail-open);
   - routing that reads `/cloud` markers or keywords from the whole history instead of the latest user message;
   - a request whose project cannot be identified, or whose `project.json` is missing or invalid, being treated as cloud-allowed;
   - secrets, prompts, payloads or redaction maps reaching logs, exceptions, state or disk;
   - tests weakened, skipped, marked `xfail`, or with loosened assertions in this range (`git log -p -- tests/`).
5. Output findings ordered by severity, each with file:line, what can happen, and a minimal fix. End with "No blocking findings" only if that is true.