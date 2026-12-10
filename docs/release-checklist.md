# Release checklist

For tagging a Scopecraft version and handing it to other people. Tick each item in your copy; the person releasing runs the `git` and `gh` commands, not an AI.

## Before the release
- [ ] **Licence decided.** `pyproject.toml` says `Proprietary` and there is no `LICENSE` file. Private sharing with people you pick needs nothing more. For anything wider, choose a licence, add a `LICENSE` file, set `license` in `pyproject.toml`, and add a short licence section to `README.md`. (ServiceNow's documentation, Apache 2.0, is downloaded by each user's `scopecraft vault sync`; Scopecraft does not ship it.)
- [ ] **Working tree clean and checks pass:**

  ```bash
  git status --short
  ```

  ```bash
  make check
  ```

  ```bash
  make audit
  ```

  `git status` prints nothing; `make check` passes; `make audit` finds no known vulnerabilities (or each one is accepted in `docs/threat-review.md`).
- [ ] **Docs match the code.** `README.md` status line (milestones, number of security reviews, tested app versions), `docs/PROJECT_OVERVIEW.md` status, and `CHANGELOG.md` say the same thing.
- [ ] **Pushed.** Testers download from GitHub, so `main` there must be the version you mean:

  ```bash
  git push origin main
  ```

- [ ] **A tester followed the current `docs/setup.md`.** Send them `docs/testing-with-an-ai-helper.md` (a Mac that has never had Homebrew, LM Studio or OpenCode is best). Fix what their HELP LOG shows, and add their report under `docs/test-reports/<date>-<name>/`. If a fix changes setup steps, decide whether it needs another run.
- [ ] **Version and date.** `pyproject.toml` `version` is the one being released; in `CHANGELOG.md`, replace `(unreleased)` with the date, and move anything new into that version's entry.

## The release
- [ ] **Tag it** (after the commit that dates the changelog is pushed):

  ```bash
  git tag -a v0.1.0 -m "Scopecraft 0.1.0"
  ```

  ```bash
  git push origin v0.1.0
  ```

- [ ] **Optional: a GitHub release** with the changelog entry as its text (repository page > **Releases** > **Draft a new release** > choose the tag).
- [ ] **Tell testers which version to use:** the tag's **Download ZIP** on GitHub, or `git checkout v0.1.0`.

## After the release
- [ ] Reinstall your own copy from the released version, so what you use is what you shipped:

  ```bash
  pipx install --force --pip-args="-c $HOME/Desktop/servicenow-assist/constraints.txt" ~/Desktop/servicenow-assist
  ```

  ```bash
  scopecraft --version
  ```

- [ ] Start a new `## <next version> (unreleased)` entry at the top of `CHANGELOG.md` for the next changes.
- [ ] Remove the tester's GitHub access if you added them as a collaborator.

## Rules that do not change with a release
- Before allowing cloud use for a client's project, check that the client's contract allows sending redacted code to the cloud provider the user chose; otherwise keep `allowCloud: false`.
- Tell users to read their own cloud provider's terms; no provider is built in (D26).
