"""SQLite FTS5 search index over the docs vault and the user's custom notes (guide 7.2).

One index file per release, `<search.indexPath>/<release>.sqlite`, always outside
the Obsidian vault and the docs clone. It holds:

* `notes`: one row per indexed note: vault-relative path, source (`docs` for the
  synced official documentation, `custom` for the user's own notes), title,
  release, and the file's size and modification time (to spot changed files).
* `chunks`: each note split at its headings (`chunk.py`), with a content hash so
  a section that appears in several notes is shown only once.
* `chunks_fts`: an FTS5 index over chunk title, heading and body that reads its
  text from `chunks` (external content), ranked with BM25.

What goes in:

* docs: every `.md` note in `<vaultPath>/<release>/` whose front matter shows the
  sync wrote it for this release and repo, minus `docs.exclude` matches. A file
  someone put there by hand is never presented as official documentation.
* custom: every `.md` note under `<vaultPath>/<docs.customDir>/`, except notes
  whose front matter `release:` names another release.

Writers never write to the vault; notes are only read. `rebuild_index` builds a
new file and renames it into place, so a search running at the same time sees
the old or the new index, never a half-built one (`scopecraft vault reindex`).
`update_docs_index` re-reads only the docs notes whose size or modification time
changed, and falls back to a full rebuild when there is no usable index
(`scopecraft vault sync`). A lock file keeps two writers from running at once
(`fcntl`, so macOS and Linux only).

Readers (`search.py`) open the file read-only through `open_readonly`.
"""

from __future__ import annotations

import fcntl
import os
import sqlite3
import stat
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from scopecraft.config.models import GlobalConfig, check_release_name
from scopecraft.util import paths
from scopecraft.util.timeutil import iso_utc, utc_now
from scopecraft.vault.chunk import ParsedNote, parse_note
from scopecraft.vault.convert import parse_github_repo
from scopecraft.vault.layout import README_FILE_NAME, ExcludeMatcher, is_real_dir

#: Bump when the tables or their meaning change; an older index is then rebuilt.
INDEX_SCHEMA_VERSION = 1

SOURCE_DOCS = "docs"
SOURCE_CUSTOM = "custom"

#: BM25 weights for the title, heading and body columns. A match in a title or a
#: heading says more about what a chunk covers than a match in its body.
BM25_WEIGHTS = (4.0, 3.0, 1.0)

#: Seconds a reader waits while a writer commits.
BUSY_TIMEOUT_SECONDS = 5.0

#: A progress line is printed every this many notes during a full build.
PROGRESS_EVERY = 10_000

_SCHEMA = (
    "CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID",
    """CREATE TABLE notes(
        id INTEGER PRIMARY KEY,
        path TEXT NOT NULL UNIQUE,
        source TEXT NOT NULL,
        release TEXT,
        title TEXT NOT NULL,
        size INTEGER NOT NULL,
        mtime_ns INTEGER NOT NULL
    )""",
    """CREATE TABLE chunks(
        id INTEGER PRIMARY KEY,
        note_id INTEGER NOT NULL,
        title TEXT NOT NULL,
        heading TEXT NOT NULL,
        body TEXT NOT NULL,
        digest TEXT NOT NULL
    )""",
    "CREATE INDEX chunks_by_note ON chunks(note_id)",
    """CREATE VIRTUAL TABLE chunks_fts USING fts5(
        title, heading, body,
        content='chunks', content_rowid='id',
        tokenize='porter unicode61 remove_diacritics 2'
    )""",
)

# Keep the FTS index in step with `chunks` after the first build.
_TRIGGERS = (
    """CREATE TRIGGER chunks_ai AFTER INSERT ON chunks BEGIN
        INSERT INTO chunks_fts(rowid, title, heading, body)
        VALUES (new.id, new.title, new.heading, new.body);
    END""",
    """CREATE TRIGGER chunks_ad AFTER DELETE ON chunks BEGIN
        INSERT INTO chunks_fts(chunks_fts, rowid, title, heading, body)
        VALUES ('delete', old.id, old.title, old.heading, old.body);
    END""",
)

Progress = Callable[[str], None]
Clock = Callable[[], datetime]


class SearchIndexError(Exception):
    """An expected search-index failure. `str()` is a ready-to-print message."""


def _quiet(_message: str) -> None:
    """Progress callback that prints nothing."""


# --- location ------------------------------------------------------------------


@dataclass(frozen=True)
class IndexLocation:
    """Where one release's index lives and which notes it covers."""

    release: str
    vault_path: Path
    custom_dir_name: str
    index_path: Path
    repo_slug: str
    exclude: tuple[str, ...]

    @property
    def release_dir(self) -> Path:
        return self.vault_path / self.release

    @property
    def custom_dir(self) -> Path:
        return self.vault_path / self.custom_dir_name

    @property
    def lock_path(self) -> Path:
        return self.index_path.with_name(f".{self.index_path.name}.lock")

    def identity(self) -> dict[str, str]:
        """Settings an index is built for; if any differ, the index is rebuilt."""
        return {
            "schemaVersion": str(INDEX_SCHEMA_VERSION),
            "release": self.release,
            "vaultPath": str(self.vault_path),
            "customDir": self.custom_dir_name,
            "repo": self.repo_slug,
        }


def locate(config: GlobalConfig, release: str | None = None) -> IndexLocation:
    """Resolve the index for `release` (default `instance.release`) and check its folder.

    The index must not sit inside the vault (Obsidian would show and sync it) or
    inside the docs clone (`git clean` there could delete it).
    """
    name = config.instance.release if release is None else release
    try:
        check_release_name(name)
    except ValueError as exc:
        raise SearchIndexError(str(exc)) from None
    vault_path = paths.expand(config.docs.vault_path)
    index_dir = paths.expand(config.search.index_path)
    hint = "set search.indexPath to a folder of its own, e.g. ~/.scopecraft/index"
    if paths.is_within(index_dir, vault_path):
        raise SearchIndexError(
            f"search.indexPath ({index_dir}) is inside the vault ({vault_path}); {hint}"
        )
    clone_root = paths.expand(config.docs.clone_path)
    if paths.is_within(index_dir, clone_root):
        raise SearchIndexError(
            f"search.indexPath ({index_dir}) is inside docs.clonePath ({clone_root}); {hint}"
        )
    source = parse_github_repo(config.docs.repo)
    return IndexLocation(
        release=name,
        vault_path=vault_path,
        custom_dir_name=config.docs.custom_dir,
        index_path=paths.index_file(index_dir, name),
        repo_slug=source.slug if source is not None else config.docs.repo,
        exclude=tuple(config.docs.exclude),
    )


def _no_index_message(loc: IndexLocation) -> str:
    return (
        f"no search index for release {loc.release} at {loc.index_path}; run "
        f"`scopecraft vault reindex --release {loc.release}` (or `scopecraft vault sync` "
        "for instance.release)"
    )


# --- summaries -------------------------------------------------------------------


@dataclass
class IndexSummary:
    """What one index build or update did; printed by the CLI."""

    release: str
    index_path: Path
    rebuilt: bool = False
    added: int = 0
    updated: int = 0
    removed: int = 0
    docs_notes: int = 0
    custom_notes: int = 0
    chunks: int = 0
    size_bytes: int = 0
    excluded: int = 0
    symlinks: int = 0
    custom_other_release: int = 0
    not_synced: list[str] = field(default_factory=list)
    unreadable: list[str] = field(default_factory=list)
    custom_bad_release: list[str] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    seconds: float = 0.0


@dataclass(frozen=True)
class IndexInfo:
    """What an existing index file says about itself (for `scopecraft doctor`)."""

    path: Path
    meta: dict[str, str]
    docs_notes: int
    custom_notes: int
    chunks: int

    @property
    def built_at(self) -> str:
        return self.meta.get("builtAt", "")

    @property
    def updated_at(self) -> str:
        return self.meta.get("updatedAt", "")


# --- reading notes -----------------------------------------------------------------


@dataclass(frozen=True)
class _File:
    rel: str
    path: Path
    size: int
    mtime_ns: int


def _markdown_files(root: Path, summary: IndexSummary) -> Iterator[_File]:
    """`.md` files under `root` in a stable order; hidden names and symlinks are skipped."""
    if not is_real_dir(root):
        return
    for dirpath, dirnames, filenames in os.walk(root):  # does not follow symlinks
        folder = Path(dirpath)
        kept: list[str] = []
        for name in sorted(dirnames):
            if name.startswith("."):
                continue
            if (folder / name).is_symlink():
                summary.symlinks += 1
                continue
            kept.append(name)
        dirnames[:] = kept
        for name in sorted(filenames):
            if name.startswith(".") or not name.endswith(".md"):
                continue
            path = folder / name
            try:
                info = path.lstat()
            except OSError:
                continue
            if stat.S_ISLNK(info.st_mode):
                summary.symlinks += 1
                continue
            if stat.S_ISREG(info.st_mode):
                yield _File(path.relative_to(root).as_posix(), path, info.st_size, info.st_mtime_ns)


def _read_note(file: _File, shown_path: str, summary: IndexSummary) -> ParsedNote | None:
    try:
        text = file.path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        summary.unreadable.append(shown_path)
        return None
    return parse_note(text, file.path.stem)


def _written_by_sync(note: ParsedNote, loc: IndexLocation) -> bool:
    block = note.first_block
    return block.get("release") == loc.release and block.get("source_repo") == loc.repo_slug


def _custom_releases(note: ParsedNote) -> set[str] | None:
    """Releases named by a custom note's front matter `release:` field.

    An empty set means the note applies to every release (no field, or an empty
    one); None means the field is not a name or a list of names.
    """
    value = note.first_block.get("release")
    if value is None:
        return set()
    items = value if isinstance(value, list) else [value]
    if not all(isinstance(v, str | int | float) and not isinstance(v, bool) for v in items):
        return None
    names = {str(v).strip().casefold() for v in items}
    names.discard("")
    return names


# --- writing ---------------------------------------------------------------------


@contextmanager
def _write_lock(loc: IndexLocation) -> Iterator[None]:
    """Hold an exclusive lock for writing one release's index; released on exit or crash."""
    loc.index_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(loc.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SearchIndexError(
                f"another search index update for release {loc.release} is running; "
                "wait for it to finish and try again"
            ) from None
        yield
    finally:
        os.close(fd)


def _remove_db_files(path: Path, *, keep_main: bool = False) -> None:
    """Delete a database file and any journal SQLite left next to it."""
    suffixes = ("-journal", "-wal", "-shm") if keep_main else ("", "-journal", "-wal", "-shm")
    for suffix in suffixes:
        Path(f"{path}{suffix}").unlink(missing_ok=True)


def _insert_note(
    conn: sqlite3.Connection,
    path: str,
    source: str,
    release: str | None,
    note: ParsedNote,
    file: _File,
) -> int:
    cursor = conn.execute(
        "INSERT INTO notes(path, source, release, title, size, mtime_ns) VALUES (?, ?, ?, ?, ?, ?)",
        (path, source, release, note.title, file.size, file.mtime_ns),
    )
    note_id = cursor.lastrowid
    conn.executemany(
        "INSERT INTO chunks(note_id, title, heading, body, digest) VALUES (?, ?, ?, ?, ?)",
        [(note_id, note.title, c.heading, c.body, c.digest) for c in note.chunks],
    )
    return len(note.chunks)


def _delete_note(conn: sqlite3.Connection, note_id: int) -> None:
    conn.execute("DELETE FROM chunks WHERE note_id = ?", (note_id,))
    conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))


def _write_meta(conn: sqlite3.Connection, values: dict[str, str]) -> None:
    conn.executemany("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", values.items())


def _count(conn: sqlite3.Connection, summary: IndexSummary) -> None:
    counts = dict(conn.execute("SELECT source, count(*) FROM notes GROUP BY source").fetchall())
    summary.docs_notes = int(counts.get(SOURCE_DOCS, 0))
    summary.custom_notes = int(counts.get(SOURCE_CUSTOM, 0))
    summary.chunks = int(conn.execute("SELECT count(*) FROM chunks").fetchone()[0])


def _index_docs(
    conn: sqlite3.Connection, loc: IndexLocation, summary: IndexSummary, say: Progress
) -> None:
    exclude = ExcludeMatcher(loc.exclude)
    for file in _markdown_files(loc.release_dir, summary):
        shown = f"{loc.release}/{file.rel}"
        if exclude.matches(file.rel):
            summary.excluded += 1
            continue
        note = _read_note(file, shown, summary)
        if note is None:
            continue
        if not _written_by_sync(note, loc):
            if file.rel != README_FILE_NAME:  # the sync's own README has no front matter
                summary.not_synced.append(shown)
            continue
        _insert_note(conn, shown, SOURCE_DOCS, loc.release, note, file)
        summary.added += 1
        if summary.added % PROGRESS_EVERY == 0:
            say(f"  {summary.added} notes read ...")


def _index_custom(conn: sqlite3.Connection, loc: IndexLocation, summary: IndexSummary) -> None:
    for file in _markdown_files(loc.custom_dir, summary):
        shown = f"{loc.custom_dir_name}/{file.rel}"
        note = _read_note(file, shown, summary)
        if note is None:
            continue
        releases = _custom_releases(note)
        if releases is None:
            summary.custom_bad_release.append(shown)
            continue
        if releases and loc.release.casefold() not in releases:
            summary.custom_other_release += 1
            continue
        _insert_note(conn, shown, SOURCE_CUSTOM, loc.release if releases else None, note, file)


def _rebuild_locked(
    loc: IndexLocation, summary: IndexSummary, say: Progress, now: str
) -> IndexSummary:
    """Build a complete index in a temp file and rename it into place (lock held)."""
    summary.rebuilt = True
    tmp = loc.index_path.with_name(f".{loc.index_path.name}.{os.getpid()}.tmp")
    _remove_db_files(tmp)
    try:
        os.close(
            os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        )  # private from the start
        conn = sqlite3.connect(tmp, isolation_level=None)
        try:
            conn.execute("PRAGMA journal_mode=OFF")  # a temp file: on failure it is deleted
            conn.execute("PRAGMA synchronous=OFF")
            for statement in _SCHEMA:
                conn.execute(statement)
            conn.execute("BEGIN")
            say(f"Reading notes in {loc.release_dir} ...")
            _index_docs(conn, loc, summary, say)
            say(f"Reading custom notes in {loc.custom_dir} ...")
            _index_custom(conn, loc, summary)
            say("Building the full-text index ...")
            conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES ('rebuild')")
            for statement in _TRIGGERS:
                conn.execute(statement)
            weights = ", ".join(str(w) for w in BM25_WEIGHTS)
            conn.execute(
                "INSERT INTO chunks_fts(chunks_fts, rank) VALUES ('rank', ?)", (f"bm25({weights})",)
            )
            conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES ('optimize')")
            _write_meta(conn, {**loc.identity(), "builtAt": now, "updatedAt": now})
            conn.execute("COMMIT")
            _count(conn, summary)
            conn.execute("VACUUM")
        finally:
            conn.close()
        _remove_db_files(loc.index_path, keep_main=True)  # stale journal of the old file
        tmp.replace(loc.index_path)
    except (sqlite3.Error, OSError) as exc:
        raise SearchIndexError(
            f"building the search index failed ({exc.__class__.__name__}: {exc}); "
            "the previous index, if any, was kept"
        ) from None
    finally:
        _remove_db_files(tmp)
    summary.size_bytes = loc.index_path.stat().st_size
    return summary


def _check_release_dir(loc: IndexLocation) -> None:
    if not is_real_dir(loc.release_dir):
        raise SearchIndexError(
            f"no synced notes for release {loc.release} at {loc.release_dir}; run "
            "`scopecraft vault sync` first (it syncs instance.release)"
        )


def rebuild_index(
    config: GlobalConfig,
    release: str | None = None,
    *,
    clock: Clock = utc_now,
    progress: Progress | None = None,
) -> IndexSummary:
    """Rebuild the whole index for `release` from the notes on disk (`vault reindex`).

    Safe to run at any time: notes are only read, and the old index stays in use
    until the new one is complete.
    """
    loc = locate(config, release)
    _check_release_dir(loc)
    started = time.monotonic()
    summary = IndexSummary(release=loc.release, index_path=loc.index_path)
    with _write_lock(loc):
        _rebuild_locked(loc, summary, progress or _quiet, iso_utc(clock()))
    summary.seconds = time.monotonic() - started
    return summary


def _open_for_update(loc: IndexLocation) -> tuple[sqlite3.Connection | None, str]:
    """Open an existing index for writing; (None, reason) if it must be rebuilt instead."""
    if not loc.index_path.is_file():
        return None, "there was no index yet"
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(
            f"{loc.index_path.as_uri()}?mode=rw",
            uri=True,
            isolation_level=None,
            timeout=BUSY_TIMEOUT_SECONDS,
        )
        meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
    except sqlite3.Error:
        if conn is not None:
            conn.close()
        return None, "the existing index could not be read"
    changed = sorted(key for key, value in loc.identity().items() if meta.get(key) != value)
    if changed:
        conn.close()
        return None, f"the existing index was built for other settings ({', '.join(changed)})"
    return conn, ""


def _update_locked(
    conn: sqlite3.Connection, loc: IndexLocation, summary: IndexSummary, now: str
) -> None:
    """Bring the docs part of an open index in line with the release folder."""
    prefix = f"{loc.release}/"
    known = {
        path.removeprefix(prefix): (note_id, size, mtime_ns)
        for note_id, path, size, mtime_ns in conn.execute(
            "SELECT id, path, size, mtime_ns FROM notes WHERE source = ?", (SOURCE_DOCS,)
        )
    }
    exclude = ExcludeMatcher(loc.exclude)
    seen: set[str] = set()
    conn.execute("BEGIN IMMEDIATE")
    try:
        for file in _markdown_files(loc.release_dir, summary):
            if exclude.matches(file.rel):
                summary.excluded += 1
                continue
            seen.add(file.rel)
            old = known.get(file.rel)
            if old is not None and old[1:] == (file.size, file.mtime_ns):
                continue
            shown = prefix + file.rel
            note = _read_note(file, shown, summary)
            if old is not None:
                _delete_note(conn, old[0])
            if note is None or not _written_by_sync(note, loc):
                if note is not None and file.rel != README_FILE_NAME:
                    summary.not_synced.append(shown)
                if old is not None:
                    summary.removed += 1
                continue
            _insert_note(conn, shown, SOURCE_DOCS, loc.release, note, file)
            if old is None:
                summary.added += 1
            else:
                summary.updated += 1
        for rel, (note_id, _size, _mtime) in known.items():
            if rel not in seen:
                _delete_note(conn, note_id)
                summary.removed += 1
        _write_meta(conn, {"updatedAt": now})
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    _count(conn, summary)


def update_docs_index(
    config: GlobalConfig,
    release: str | None = None,
    *,
    clock: Clock = utc_now,
    progress: Progress | None = None,
) -> IndexSummary:
    """Update the docs notes of `release` after a sync; rebuild if there is no usable index.

    Only notes whose size or modification time changed are read again, so a sync
    that changed a few notes updates the index in about a second. Custom notes are
    left as they are (`scopecraft vault reindex` refreshes them).
    """
    loc = locate(config, release)
    _check_release_dir(loc)
    say = progress or _quiet
    started = time.monotonic()
    summary = IndexSummary(release=loc.release, index_path=loc.index_path)
    now = iso_utc(clock())
    with _write_lock(loc):
        conn, reason = _open_for_update(loc)
        if conn is None:
            say(f"Building the search index ({reason}) ...")
            _rebuild_locked(loc, summary, say, now)
            summary.notices.append(f"built a new search index: {reason}")
        else:
            say("Updating the search index ...")
            try:
                with closing(conn):
                    _update_locked(conn, loc, summary, now)
            except sqlite3.Error as exc:
                raise SearchIndexError(
                    f"updating the search index failed ({exc.__class__.__name__}: {exc}); "
                    "it was left as it was"
                ) from None
            summary.size_bytes = loc.index_path.stat().st_size
    summary.seconds = time.monotonic() - started
    return summary


# --- reading the index -------------------------------------------------------------


def open_readonly(loc: IndexLocation) -> sqlite3.Connection:
    """Open the index read-only; check it was made by this version for this release.

    Raises SearchIndexError (with the command that fixes it) if there is no usable index.
    """
    if not loc.index_path.is_file():
        raise SearchIndexError(_no_index_message(loc))
    try:
        conn = sqlite3.connect(
            f"{loc.index_path.as_uri()}?mode=ro", uri=True, timeout=BUSY_TIMEOUT_SECONDS
        )
    except sqlite3.Error as exc:
        raise SearchIndexError(
            f"cannot open the search index {loc.index_path} ({exc.__class__.__name__}); "
            f"run `scopecraft vault reindex --release {loc.release}`"
        ) from None
    try:
        meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
    except sqlite3.Error as exc:
        conn.close()
        raise SearchIndexError(
            f"the search index {loc.index_path} is not readable ({exc.__class__.__name__}); "
            f"run `scopecraft vault reindex --release {loc.release}`"
        ) from None
    if meta.get("schemaVersion") != str(INDEX_SCHEMA_VERSION) or meta.get("release") != (
        loc.release
    ):
        conn.close()
        raise SearchIndexError(
            f"the search index {loc.index_path} was made by another scopecraft version or "
            f"for another release; run `scopecraft vault reindex --release {loc.release}`"
        )
    return conn


def read_index_info(loc: IndexLocation) -> IndexInfo | None:
    """Return what the index says about itself, or None if there is no index file."""
    if not loc.index_path.is_file():
        return None
    try:
        conn = sqlite3.connect(
            f"{loc.index_path.as_uri()}?mode=ro", uri=True, timeout=BUSY_TIMEOUT_SECONDS
        )
        with closing(conn):
            meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
            counts = dict(conn.execute("SELECT source, count(*) FROM notes GROUP BY source"))
            chunks = int(conn.execute("SELECT count(*) FROM chunks").fetchone()[0])
    except sqlite3.Error as exc:
        raise SearchIndexError(
            f"the search index {loc.index_path} is not readable ({exc.__class__.__name__})"
        ) from None
    return IndexInfo(
        path=loc.index_path,
        meta={str(k): str(v) for k, v in meta.items()},
        docs_notes=int(counts.get(SOURCE_DOCS, 0)),
        custom_notes=int(counts.get(SOURCE_CUSTOM, 0)),
        chunks=chunks,
    )


def identity_mismatch(loc: IndexLocation, info: IndexInfo) -> list[str]:
    """Settings that differ between the config and the index (empty if it matches)."""
    return sorted(key for key, value in loc.identity().items() if info.meta.get(key) != value)
