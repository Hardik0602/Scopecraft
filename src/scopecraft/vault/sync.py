"""`scopecraft vault sync`: build or update the docs vault for the configured release.

Order of work (guide 7.1), chosen so a failure never leaves the vault half-built:

1. Take a lock so two syncs cannot run at once.
2. Git: check the branch exists, then clone or fetch it. Nothing in the vault has
   been touched yet, so a network or git error leaves the vault as it was.
3. Scan `markdown/`: skip non-markdown files, symlinks, `docs.exclude` matches,
   empty files and files that are not UTF-8.
4. Convert every note and compare its hash with the manifest. Changed and new
   notes are written to a hidden staging folder in the vault.
5. Move staged notes into `<vaultPath>/<release>/`, remove notes whose source is
   gone or newly excluded, refresh `llms.txt` and the release `README.md`.
6. Write the manifest last. An interrupted run leaves the old manifest, so the
   next run redoes whatever did not finish.
7. Update the search index for the notes that changed (guide 7.1 step 8). A
   failure here leaves the vault synced; the summary carries the error, and the
   next sync or `scopecraft vault reindex` catches the index up.

The sync writes only inside `<vaultPath>/<release>/` and its own staging folder;
`custom/`, `projects/`, `.obsidian/` and `mindmap.outputDir` are never touched.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from scopecraft.config.models import GlobalConfig
from scopecraft.util.fsutil import write_atomic
from scopecraft.util.timeutil import iso_utc, utc_now
from scopecraft.vault.convert import (
    NoteSource,
    note_hash,
    parse_github_repo,
    read_front_matter,
    render_note,
    rewrite_links,
)
from scopecraft.vault.gitops import (
    GitError,
    clone_commit,
    ensure_branch,
    prune_old_commits,
    shallow_commits,
    update_clone,
)
from scopecraft.vault.index import IndexSummary, SearchIndexError, locate, update_docs_index
from scopecraft.vault.layout import (
    LLMS_FILE_NAME,
    README_FILE_NAME,
    SOURCE_ROOT,
    ExcludeMatcher,
    VaultError,
    VaultLayout,
    build_layout,
    is_real_dir,
    safe_relpath,
)
from scopecraft.vault.manifest import (
    Manifest,
    ManifestError,
    NoteEntry,
    load_manifest,
    write_manifest,
)

#: Bytes read from the start of a note when looking for the sync's front matter.
FRONT_MATTER_PEEK_BYTES = 4096

Clock = Callable[[], datetime]
Progress = Callable[[str], None]


@dataclass
class SyncSummary:
    """What one sync did; printed by the CLI."""

    release: str
    branch: str
    commit: str
    release_dir: Path
    added: int = 0
    updated: int = 0
    removed: int = 0
    unchanged: int = 0
    excluded: int = 0
    ignored: int = 0
    links_converted: int = 0
    links_left: int = 0
    skipped_empty: list[str] = field(default_factory=list)
    skipped_unreadable: list[str] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    index: IndexSummary | None = None
    index_error: str = ""

    @property
    def notes(self) -> int:
        return self.added + self.updated + self.unchanged


@dataclass
class Scan:
    """Result of walking `markdown/` in the clone."""

    notes: list[str] = field(default_factory=list)
    skipped_empty: list[str] = field(default_factory=list)
    skipped_unreadable: list[str] = field(default_factory=list)
    excluded: int = 0
    ignored: int = 0
    notices: list[str] = field(default_factory=list)


# --- lock ------------------------------------------------------------------------


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _read_pid(path: Path) -> int | None:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


@contextmanager
def sync_lock(path: Path) -> Iterator[None]:
    """Hold an exclusive lock file; a lock left by a dead process is taken over."""
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    try:
        fd = os.open(path, flags, 0o600)
    except FileExistsError:
        pid = _read_pid(path)
        if pid is not None and _pid_alive(pid):
            raise VaultError(
                f"another vault sync is running (pid {pid}); wait for it to finish, "
                f"or delete {path} if no sync is running"
            ) from None
        path.unlink(missing_ok=True)
        try:
            fd = os.open(path, flags, 0o600)
        except FileExistsError:
            raise VaultError(f"another vault sync just started ({path})") from None
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(f"{os.getpid()}\n")
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


# --- scan ------------------------------------------------------------------------


def scan_sources(source_root: Path, exclude: ExcludeMatcher, *, skip_empty: bool) -> Scan:
    """Walk `source_root` and sort every file into notes, skips and exclusions."""
    scan = Scan()
    for dirpath, dirnames, filenames in os.walk(source_root):  # does not follow symlinks
        dirnames.sort()
        folder = Path(dirpath)
        for name in sorted(filenames):
            full = folder / name
            rel = full.relative_to(source_root).as_posix()
            if full.is_symlink() or not name.endswith(".md"):
                scan.ignored += 1
                continue
            try:
                safe_relpath(rel)
            except VaultError as exc:
                scan.ignored += 1
                scan.notices.append(f"skipped {exc}")
                continue
            if exclude.matches(rel):
                scan.excluded += 1
                continue
            try:
                text = full.read_bytes().decode("utf-8")
            except UnicodeDecodeError:
                scan.skipped_unreadable.append(rel)
                continue
            if skip_empty and not text.strip():
                scan.skipped_empty.append(rel)
                continue
            scan.notes.append(rel)
    return scan


# --- vault writes ----------------------------------------------------------------


def _remove_tree(path: Path) -> None:
    """Remove a staging folder; a symlink is unlinked, never followed."""
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)


def _clear_staging(layout: VaultLayout) -> None:
    _remove_tree(layout.staging_dir)
    parent = layout.staging_dir.parent
    if is_real_dir(parent) and not any(parent.iterdir()):
        parent.rmdir()


class _ParentChecker:
    """Creates note folders and checks each one is really inside the release folder."""

    def __init__(self, layout: VaultLayout) -> None:
        self.layout = layout
        self.checked: set[Path] = set()

    def prepare(self, target: Path) -> None:
        parent = target.parent
        if parent in self.checked:
            return
        parent.mkdir(parents=True, exist_ok=True)
        self.layout.check_inside_release(target)
        self.checked.add(parent)


def _prune_empty_dirs(folder: Path, stop: Path) -> None:
    """Remove empty folders from `folder` up to (not including) `stop`."""
    while folder != stop and stop in folder.parents and is_real_dir(folder):
        if any(folder.iterdir()):
            return
        folder.rmdir()
        folder = folder.parent


def _owned_notes(layout: VaultLayout, repo_slug: str) -> set[str]:
    """Notes in the release folder whose front matter says this sync wrote them.

    Used only when there is no usable manifest, so the sync never deletes a file
    it cannot prove it wrote.
    """
    owned: set[str] = set()
    root = layout.release_dir
    if not is_real_dir(root):
        return owned
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in filenames:
            path = Path(dirpath) / name
            if not name.endswith(".md") or path.is_symlink():
                continue
            try:
                with path.open("rb") as handle:
                    head = handle.read(FRONT_MATTER_PEEK_BYTES).decode("utf-8", "ignore")
            except OSError:
                continue
            data = read_front_matter(head)
            if (
                data is not None
                and data.get("source_repo") == repo_slug
                and data.get("release") == layout.release
            ):
                owned.add(path.relative_to(root).as_posix())
    return owned


def _release_readme(layout: VaultLayout) -> str:
    return (
        f"# ServiceNow documentation: {layout.release}\n\n"
        f"This folder is written by `scopecraft vault sync` from the `{layout.branch}` "
        "branch of the ServiceNowDocs repository. The sync owns every file here and "
        "may overwrite or delete them, so do not edit notes in this folder.\n\n"
        "Put your own notes in the vault's custom notes folder (`docs.customDir`, "
        "default `custom/`) instead; the sync never touches it. After adding or "
        "changing notes there, run `scopecraft vault reindex`.\n"
    )


def _write_if_changed(path: Path, data: bytes) -> bool:
    if path.is_file() and not path.is_symlink() and path.read_bytes() == data:
        return False
    if path.is_symlink():
        path.unlink()
    write_atomic(path, data)
    return True


# --- main entry ------------------------------------------------------------------


def sync_vault(
    config: GlobalConfig, *, clock: Clock = utc_now, progress: Progress | None = None
) -> SyncSummary:
    """Build or update `<vaultPath>/<release>/`; raise VaultError on expected failures."""
    say = progress or (lambda _msg: None)
    layout = build_layout(config)
    try:
        locate(config)  # refuse a bad search.indexPath before anything is touched
    except SearchIndexError as exc:
        raise VaultError(f"{exc}. The vault was not changed.") from None
    docs = config.docs
    with sync_lock(layout.lock_path):
        say(f"Fetching branch {layout.branch} of {layout.repo} ...")
        try:
            ensure_branch(layout.repo, layout.branch)
            previous = clone_commit(layout.clone_dir)
            commit = update_clone(layout.repo, layout.branch, layout.clone_dir)
        except GitError as exc:
            raise VaultError(f"{exc}\nThe vault was not changed.") from None
        # Old commits would stay in the clone forever (about 90 MB per republish).
        # A clone left with several commits by an earlier version is pruned too.
        prune_note = ""
        if (previous is not None and previous != commit) or shallow_commits(layout.clone_dir) > 1:
            try:
                prune_old_commits(layout.clone_dir)
            except GitError as exc:
                prune_note = (
                    f"the docs clone kept its previous commit ({exc}); it works but uses "
                    "more disk space, and the next sync tries again"
                )
        source_root = layout.clone_dir / SOURCE_ROOT
        if not is_real_dir(source_root):
            raise VaultError(
                f"{source_root} not found: the branch has no {SOURCE_ROOT}/ folder. "
                "The vault was not changed."
            )

        say("Scanning notes ...")
        scan = scan_sources(
            source_root, ExcludeMatcher(docs.exclude), skip_empty=docs.skip_empty_files
        )
        summary = SyncSummary(
            release=layout.release,
            branch=layout.branch,
            commit=commit,
            release_dir=layout.release_dir,
            excluded=scan.excluded,
            ignored=scan.ignored,
            skipped_empty=scan.skipped_empty,
            skipped_unreadable=scan.skipped_unreadable,
            notices=list(scan.notices) + ([prune_note] if prune_note else []),
        )
        if docs.include_now_sdk_explain:
            summary.notices.append(
                "docs.includeNowSdkExplain is set, but the Now SDK export is not built yet; skipped"
            )

        old: Manifest | None
        try:
            old = load_manifest(layout.manifest_path)
        except ManifestError as exc:
            old = None
            summary.notices.append(f"{exc}; every note will be rewritten")
        if old is not None and (old.release != layout.release or old.repo != layout.repo):
            summary.notices.append("manifest is for another release or repo; rewriting every note")
            old = None

        source_repo = parse_github_repo(layout.repo)
        raw_prefix = source_repo.raw_prefix(layout.branch) if source_repo else None
        repo_slug = source_repo.slug if source_repo else layout.repo
        if raw_prefix is None:
            summary.notices.append("docs.repo is not a github.com URL; links are left as they are")

        now = iso_utc(clock())
        new_notes, staged = _stage_notes(
            layout, scan, source_root, old, raw_prefix, repo_slug, commit, now, summary, say
        )
        summary.added = sum(1 for rel in staged if not layout.note_path(rel).exists())
        summary.updated = len(staged) - summary.added

        say(f"Writing {len(staged)} changed note(s) into {layout.release_dir} ...")
        try:
            checker = _ParentChecker(layout)
            for rel in staged:
                target = layout.note_path(rel)
                checker.prepare(target)
                layout.staged_path(rel).replace(target)
            stale = _stale_notes(layout, old, new_notes, repo_slug)
            for rel in sorted(stale):
                if _remove_note(layout, rel, summary):
                    summary.removed += 1
            _write_extras(layout, new_notes, summary)
        except OSError as exc:
            raise VaultError(
                f"writing the vault failed ({exc.__class__.__name__}: {exc.strerror or exc}); "
                "some notes may be updated. Fix the cause and run `scopecraft vault sync` again"
            ) from None
        finally:
            _clear_staging(layout)

        changed = bool(staged or summary.removed or old is None)
        manifest = Manifest(
            release=layout.release,
            branch=layout.branch,
            repo=layout.repo,
            commit=commit,
            synced_at=now if changed or old is None else old.synced_at,
            checked_at=now,
            notes=new_notes,
            skipped_empty=scan.skipped_empty,
            skipped_unreadable=scan.skipped_unreadable,
            excluded=scan.excluded,
            links_converted=summary.links_converted,
            links_left=summary.links_left,
        )
        write_manifest(layout.manifest_path, manifest)
        try:
            summary.index = update_docs_index(config, clock=clock, progress=say)
        except SearchIndexError as exc:
            summary.index_error = str(exc)
    return summary


def _stage_notes(
    layout: VaultLayout,
    scan: Scan,
    source_root: Path,
    old: Manifest | None,
    raw_prefix: str | None,
    repo_slug: str,
    commit: str,
    now: str,
    summary: SyncSummary,
    say: Progress,
) -> tuple[dict[str, NoteEntry], list[str]]:
    """Convert every note; write changed ones to staging. The vault is not touched."""
    known = set(scan.notes)
    new_notes: dict[str, NoteEntry] = {}
    staged: list[str] = []
    _clear_staging(layout)
    say(f"Converting {len(scan.notes)} notes ...")
    try:
        for rel in scan.notes:
            text = (source_root / rel).read_text(encoding="utf-8")
            body, stats = rewrite_links(text, rel, raw_prefix, known)
            summary.links_converted += stats.converted
            summary.links_left += stats.left
            digest = note_hash(layout.release, rel, body)
            previous = old.notes.get(rel) if old is not None else None
            target = layout.note_path(rel)
            if previous is not None and previous.hash == digest and target.is_file():
                new_notes[rel] = previous
                summary.unchanged += 1
                continue
            source = NoteSource(layout.release, repo_slug, rel, commit, now)
            staged_path = layout.staged_path(rel)
            staged_path.parent.mkdir(parents=True, exist_ok=True)
            staged_path.write_text(render_note(body, source), encoding="utf-8")
            new_notes[rel] = NoteEntry(digest, commit, now)
            staged.append(rel)
    except (OSError, UnicodeDecodeError) as exc:
        _clear_staging(layout)
        raise VaultError(
            f"preparing notes failed ({exc.__class__.__name__}); the vault was not changed"
        ) from None
    return new_notes, staged


def _stale_notes(
    layout: VaultLayout, old: Manifest | None, new_notes: dict[str, NoteEntry], repo_slug: str
) -> set[str]:
    """Notes to delete: in the old manifest (or provably ours) but not in this sync."""
    previous = set(old.notes) if old is not None else _owned_notes(layout, repo_slug)
    return previous - set(new_notes)


def _remove_note(layout: VaultLayout, rel: str, summary: SyncSummary) -> bool:
    try:
        target = layout.note_path(rel)
    except VaultError as exc:
        summary.notices.append(f"not removing {exc}")
        return False
    if target.is_symlink() or not target.is_file():
        return False
    layout.check_inside_release(target)
    target.unlink()
    _prune_empty_dirs(target.parent, layout.release_dir)
    return True


def _write_extras(
    layout: VaultLayout, new_notes: dict[str, NoteEntry], summary: SyncSummary
) -> None:
    """Copy `llms.txt` and write the release README (both only when they changed)."""
    llms_source = layout.clone_dir / LLMS_FILE_NAME
    llms_target = layout.release_dir / LLMS_FILE_NAME
    if llms_source.is_file() and not llms_source.is_symlink():
        _write_if_changed(llms_target, llms_source.read_bytes())
    elif llms_target.is_file():
        llms_target.unlink()
    if README_FILE_NAME in new_notes:
        summary.notices.append(
            f"the docs have their own top-level {README_FILE_NAME}; "
            "the sync's README was not written"
        )
    else:
        layout.release_dir.mkdir(parents=True, exist_ok=True)
        _write_if_changed(layout.release_dir / README_FILE_NAME, _release_readme(layout).encode())
