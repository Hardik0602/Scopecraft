"""Append-only project state (guide 7.7).

The state file (`project.json` `projectStatePath`, default `.scopecraft/state.json`)
is a JSON list of entries. This module offers exactly two operations: `read()` and
`append()`. There is no API to edit or delete an entry; a later entry can only mark
an earlier one as replaced through `supersedes`.

Safety rules:

* Every write goes through a temp file and a rename (readers never see half a file),
  under an exclusive `fcntl` lock on `<state>.lock` so two appends never lose one.
* The whole file is validated before each write. A file that does not parse or does
  not validate is an error and is never overwritten, so nothing is lost.
* Text that looks like a secret is rejected. Messages name the field and the kind of
  secret, never the value.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from scopecraft.redaction.secrets import second_pass
from scopecraft.util.fsutil import write_atomic
from scopecraft.util.timeutil import iso_utc, parse_iso_utc, utc_now

EntryType = Literal["decision", "change", "issue", "question", "milestone"]
EntryStatus = Literal["open", "done", "blocked"]
ENTRY_TYPES: tuple[str, ...] = get_args(EntryType)
ENTRY_STATUSES: tuple[str, ...] = get_args(EntryStatus)

#: Entry ids are `e-0001`, `e-0002`, ... in the order they were appended.
_ENTRY_ID_RE = re.compile(r"^e-(\d{4,})$")

# Size limits keep one entry readable and the mind map small. They are format
# rules of the state file, not user settings.
MAX_SUMMARY_CHARS = 500
MAX_DETAILS_CHARS = 5000
MAX_ARTIFACTS = 20
MAX_ARTIFACT_CHARS = 300

#: How long an append waits for another append to finish before giving up.
LOCK_TIMEOUT_SECONDS = 10.0
_LOCK_POLL_SECONDS = 0.05


class StateError(Exception):
    """The state file cannot be read, validated, locked or written, or an entry is invalid."""


def entry_id(number: int) -> str:
    """The id of the `number`-th entry (1-based): `e-0001`."""
    return f"e-{number:04d}"


def _no_secrets(value: str, field: str) -> str:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(f"{field} is not valid text (undecodable characters)") from None
    kinds = second_pass(value, lambda _text: False)
    if kinds:
        raise ValueError(
            f"{field} looks like it contains a secret ({', '.join(kinds)}); "
            "describe it without the value"
        )
    return value


class NewEntry(BaseModel):
    """What a caller gives `append()`: everything except the id and the timestamp."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    type: EntryType
    summary: str = Field(min_length=1, max_length=MAX_SUMMARY_CHARS)
    details: str = Field(default="", max_length=MAX_DETAILS_CHARS)
    artifacts: tuple[str, ...] = Field(default=(), max_length=MAX_ARTIFACTS)
    status: EntryStatus = "open"
    supersedes: str | None = None

    @field_validator("summary")
    @classmethod
    def _summary(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return _no_secrets(value, "summary")

    @field_validator("details")
    @classmethod
    def _details(cls, value: str) -> str:
        return _no_secrets(value, "details")

    @field_validator("artifacts")
    @classmethod
    def _artifacts(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for item in value:
            if not item.strip():
                raise ValueError("artifact names must not be blank")
            if len(item) > MAX_ARTIFACT_CHARS:
                raise ValueError(f"artifact names must be at most {MAX_ARTIFACT_CHARS} characters")
            _no_secrets(item, "artifacts")
        if len(set(value)) != len(value):
            raise ValueError("lists the same artifact twice")
        return value

    @field_validator("supersedes")
    @classmethod
    def _supersedes(cls, value: str | None) -> str | None:
        if value is not None and not _ENTRY_ID_RE.fullmatch(value):
            raise ValueError("must be an entry id such as e-0001")
        return value


class StateEntry(NewEntry):
    """One stored entry."""

    id: str
    timestamp: str

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        if not _ENTRY_ID_RE.fullmatch(value):
            raise ValueError("must be an entry id such as e-0001")
        return value

    @field_validator("timestamp")
    @classmethod
    def _timestamp(cls, value: str) -> str:
        parse_iso_utc(value)  # raises ValueError for any other format
        return value

    def to_json(self) -> dict[str, Any]:
        """The entry as stored, keys in a fixed order."""
        return {
            "id": self.id,
            "timestamp": self.timestamp,
            "type": self.type,
            "status": self.status,
            "summary": self.summary,
            "details": self.details,
            "artifacts": list(self.artifacts),
            "supersedes": self.supersedes,
        }


def _first_error(exc: ValidationError) -> str:
    err = exc.errors()[0]
    where = ".".join(str(part) for part in err["loc"]) or "entry"
    message = str(err["msg"]).removeprefix("Value error, ")
    return f"{where}: {message}"


def validate_new(data: dict[str, Any]) -> NewEntry:
    """Build a `NewEntry` from plain values; raises StateError with a readable message.

    `artifacts` may be given as a list (as the CLI and JSON give it).
    """
    if isinstance(data.get("artifacts"), list):
        data = {**data, "artifacts": tuple(data["artifacts"])}
    try:
        return NewEntry.model_validate(data)
    except ValidationError as exc:
        raise StateError(f"invalid state entry: {_first_error(exc)}") from None


def parse_state(text: str, source: Path) -> tuple[StateEntry, ...]:
    """Parse and validate a whole state file; raises StateError on any problem."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise StateError(f"{source} is not valid JSON (line {exc.lineno})") from None
    if not isinstance(data, list):
        raise StateError(f"{source} must hold a JSON list of entries")
    entries: list[StateEntry] = []
    for position, item in enumerate(data, start=1):
        if not isinstance(item, dict):
            raise StateError(f"{source}: entry {position} is not an object")
        artifacts = item.get("artifacts", [])
        if not isinstance(artifacts, list):
            raise StateError(f"{source}: entry {position}: artifacts must be a list")
        try:
            entry = StateEntry.model_validate({**item, "artifacts": tuple(artifacts)})
        except ValidationError as exc:
            raise StateError(f"{source}: entry {position}: {_first_error(exc)}") from None
        if entry.id != entry_id(position):
            raise StateError(
                f"{source}: entry {position} has id {entry.id}, expected {entry_id(position)}"
            )
        if entry.supersedes is not None and _number(entry.supersedes) >= position:
            raise StateError(
                f"{source}: entry {entry.id} supersedes {entry.supersedes}, which is not earlier"
            )
        entries.append(entry)
    return tuple(entries)


def serialize(entries: tuple[StateEntry, ...]) -> bytes:
    """The canonical file content for `entries` (same entries, same bytes)."""
    text = json.dumps([e.to_json() for e in entries], ensure_ascii=False, indent=2)
    return (text + "\n").encode("utf-8")


def _number(value: str) -> int:
    match = _ENTRY_ID_RE.fullmatch(value)
    if match is None:  # callers validate first; this keeps the type checker honest
        raise StateError(f"not an entry id: {value!r}")
    return int(match.group(1))


class StateStore:
    """The state file of one project. Only `read()` and `append()`; no edits."""

    def __init__(self, path: Path, *, clock: Callable[[], datetime] = utc_now) -> None:
        self._path = path
        self._clock = clock

    @property
    def path(self) -> Path:
        return self._path

    def create(self) -> bool:
        """Create an empty state file if there is none. True if it was created."""
        with self._locked():
            if self._path.exists():
                return False
            self._write(())
            return True

    def read(self) -> tuple[StateEntry, ...]:
        """All entries, oldest first. A missing file has no entries."""
        try:
            text = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ()
        except (OSError, UnicodeDecodeError) as exc:
            raise StateError(f"cannot read {self._path} ({exc.__class__.__name__})") from None
        return parse_state(text, self._path)

    def append(self, new: NewEntry) -> StateEntry:
        """Validate the file, add `new` at the end, write it back; return the stored entry."""
        with self._locked():
            entries = self.read()
            if new.supersedes is not None and _number(new.supersedes) > len(entries):
                raise StateError(f"supersedes {new.supersedes}, but there is no such entry")
            entry = StateEntry.model_validate(
                {
                    **new.model_dump(),
                    "id": entry_id(len(entries) + 1),
                    "timestamp": iso_utc(self._clock()),
                }
            )
            self._write((*entries, entry))
            return entry

    def _write(self, entries: tuple[StateEntry, ...]) -> None:
        try:
            write_atomic(self._path, serialize(entries))  # mkstemp gives mode 0600
        except OSError as exc:
            raise StateError(f"cannot write {self._path} ({exc.__class__.__name__})") from None

    @contextmanager
    def _locked(self) -> Iterator[None]:
        lock_path = self._path.with_name(self._path.name + ".lock")
        try:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as exc:
            raise StateError(f"cannot lock {self._path} ({exc.__class__.__name__})") from None
        try:
            deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise StateError(
                            f"{self._path} has been locked by another command for more than "
                            f"{LOCK_TIMEOUT_SECONDS:g} s; try again"
                        ) from None
                    time.sleep(_LOCK_POLL_SECONDS)
            yield
        finally:
            os.close(fd)  # closing the descriptor releases the lock
