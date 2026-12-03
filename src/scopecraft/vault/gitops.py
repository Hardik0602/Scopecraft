"""Git operations for the docs clone, via the `git` binary.

Each branch has its own shallow clone at `<clonePath>/<branch>/` (D-d). A first
clone goes into a temp folder that is renamed into place only when it is
complete; an update fetches first and resets only after the fetch succeeded. So
a network or git failure never leaves a half-updated clone, and the vault is not
touched until git work is done.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from scopecraft.util import childenv

#: Seconds to wait for `git ls-remote` (a small request). Clone and fetch have no
#: timeout because the first clone is ~400 MB; the user can stop them with Ctrl-C.
LS_REMOTE_TIMEOUT_SECONDS = 60

#: Lines of git's stderr kept in an error message.
STDERR_TAIL_LINES = 3


class GitError(Exception):
    """A git command failed. `str()` is a ready-to-print message."""


def _git_env() -> dict[str, str]:
    """Environment for git: never prompt for credentials, stable English messages."""
    env = childenv.child_env()  # never the cloud key (threat review F1)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["LC_ALL"] = "C"
    return env


def _git_binary() -> str:
    git = shutil.which("git")
    if git is None:
        raise GitError("git is not installed or not on PATH; install git and retry")
    return git


def run_git(
    args: list[str], *, cwd: Path | None = None, timeout: float | None = None
) -> subprocess.CompletedProcess[str]:
    """Run `git <args>`; raise GitError with the tail of stderr on failure."""
    command = [_git_binary(), *args]
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            env=_git_env(),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise GitError(f"git {args[0]} timed out after {timeout:.0f} s") from None
    except OSError as exc:
        raise GitError(f"cannot run git ({exc.__class__.__name__})") from None
    if result.returncode != 0:
        tail = "\n".join(result.stderr.strip().splitlines()[-STDERR_TAIL_LINES:])
        raise GitError(f"git {args[0]} failed (exit {result.returncode}): {tail}")
    return result


def remote_branches(repo: str) -> list[str]:
    """Branch names on the remote, sorted."""
    result = run_git(["ls-remote", "--heads", repo], timeout=LS_REMOTE_TIMEOUT_SECONDS)
    branches = []
    for line in result.stdout.splitlines():
        _sha, _, ref = line.partition("\t")
        if ref.startswith("refs/heads/"):
            branches.append(ref.removeprefix("refs/heads/"))
    return sorted(branches)


def ensure_branch(repo: str, branch: str) -> None:
    """Raise GitError listing the available branches if `branch` is not on the remote."""
    branches = remote_branches(repo)
    if branch not in branches:
        available = ", ".join(branches) or "(none)"
        raise GitError(
            f"branch {branch!r} not found in {repo}. Available branches: {available}. "
            "Set instance.release to one of them, or map it with docs.branchMap"
        )


def head_commit(clone_dir: Path) -> str:
    """The commit checked out in `clone_dir`."""
    return run_git(["rev-parse", "HEAD"], cwd=clone_dir).stdout.strip()


def clone_commit(clone_dir: Path) -> str | None:
    """The commit checked out in `clone_dir`, or None when there is no usable clone."""
    if not (clone_dir / ".git").is_dir():
        return None
    try:
        return head_commit(clone_dir)
    except GitError:
        return None


def shallow_commits(clone_dir: Path) -> int:
    """How many commits the clone's `.git/shallow` file lists (1 after a clean prune)."""
    try:
        return len((clone_dir / ".git" / "shallow").read_text(encoding="ascii").split())
    except (OSError, UnicodeDecodeError):
        return 0


def prune_old_commits(clone_dir: Path) -> None:
    """Drop every commit but the checked-out one, so the clone does not grow (M9).

    `git fetch --depth 1` adds the new commit's objects and keeps the old ones: the
    clone's `refs/remotes/origin/<branch>` (a fetch from an explicit URL never moves
    it), `ORIG_HEAD` and the reflog still point at the old commit, so `git gc` alone
    keeps it. Measured on the brazil clone: +11 MB for an upstream change to 5,000
    notes, back to 86 MB after this, in about 1 s. Raises GitError on failure.
    """
    remotes = run_git(["for-each-ref", "--format=%(refname)", "refs/remotes"], cwd=clone_dir)
    for ref in remotes.stdout.split():
        run_git(["update-ref", "-d", ref], cwd=clone_dir)
    run_git(["update-ref", "-d", "ORIG_HEAD"], cwd=clone_dir)  # no error when absent
    run_git(["reflog", "expire", "--expire=now", "--all"], cwd=clone_dir)
    run_git(["gc", "--quiet", "--prune=now"], cwd=clone_dir)


def _origin_url(clone_dir: Path) -> str:
    """The origin URL as configured (`remote get-url` would apply `insteadOf` rewrites)."""
    return run_git(["config", "--get", "remote.origin.url"], cwd=clone_dir).stdout.strip()


#: Written inside `.git` of every clone Scopecraft makes. A sync resets, cleans and prunes
#: only a clone that has it (M9 security review 4, finding 4).
CLONE_MARKER = "scopecraft-docs-clone"


def _mark_as_ours(clone_dir: Path) -> None:
    """Write the marker; a failure (read-only `.git`, full disk) is a GitError, not a trace.

    It runs before any fetch or reset of an adopted clone, and inside the temporary
    folder of a new one, so a failure changes nothing (M9 security review 5, finding 3).
    """
    try:
        (clone_dir / ".git" / CLONE_MARKER).write_text(
            "This clone is managed by `scopecraft vault sync`; local changes are overwritten.\n",
            encoding="utf-8",
        )
    except OSError as exc:
        raise GitError(
            f"cannot mark {clone_dir} as Scopecraft's docs clone ({exc.__class__.__name__}: "
            f"{exc.strerror or 'write failed'}); nothing was changed. Check that the folder "
            "is writable and the disk is not full"
        ) from None


def _check_ours(repo: str, clone_dir: Path) -> None:
    """Refuse to touch a repository Scopecraft did not clone.

    `reset --hard`, `clean -ffdx` and the prune (reflog expiry, `gc --prune=now`) would
    destroy work in a real repository that `docs.clonePath` pointed at by mistake. A
    clone from before the marker existed is adopted when its origin is `docs.repo`. The
    other repository's URL is never printed: it can hold credentials.
    """
    if (clone_dir / ".git" / CLONE_MARKER).is_file():
        return
    try:
        origin = _origin_url(clone_dir)
    except GitError:
        origin = ""
    if origin != repo:
        raise GitError(
            f"{clone_dir} is a git repository that Scopecraft did not clone (its origin is "
            "not docs.repo); a sync would overwrite it, so nothing was changed. Move it away "
            "or point docs.clonePath at another folder"
        )
    _mark_as_ours(clone_dir)


def update_clone(repo: str, branch: str, clone_dir: Path) -> str:
    """Create or update the shallow clone of `branch`; return the checked-out commit."""
    if (clone_dir / ".git").is_dir():
        _check_ours(repo, clone_dir)
        # Fetch from the configured URL directly; record it as origin only on success.
        run_git(["fetch", "--depth", "1", "--no-tags", repo, branch], cwd=clone_dir)
        if _origin_url(clone_dir) != repo:
            run_git(["remote", "set-url", "origin", repo], cwd=clone_dir)
        run_git(["reset", "--hard", "--quiet", "FETCH_HEAD"], cwd=clone_dir)
        run_git(["clean", "-ffdxq"], cwd=clone_dir)
        return head_commit(clone_dir)

    if clone_dir.exists() and (not clone_dir.is_dir() or any(clone_dir.iterdir())):
        raise GitError(
            f"{clone_dir} exists but is not a git clone; move it away or change docs.clonePath"
        )
    clone_dir.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = clone_dir.parent / f".{clone_dir.name}.clone-{os.getpid()}"
    shutil.rmtree(tmp_dir, ignore_errors=True)
    try:
        run_git(
            [
                "clone",
                "--depth",
                "1",
                "--single-branch",
                "--no-tags",
                "--branch",
                branch,
                "--quiet",
                repo,
                str(tmp_dir),
            ]
        )
        _mark_as_ours(tmp_dir)
        if clone_dir.exists():
            clone_dir.rmdir()  # empty, checked above
        tmp_dir.rename(clone_dir)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return head_commit(clone_dir)
