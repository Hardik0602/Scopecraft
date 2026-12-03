"""Placeholders and the reversible original <-> placeholder store.

Placeholders are typed and numbered (`<TABLE_1>`, `<FIELD_3>`). Within a project the
same original always gets the same placeholder, because the map is kept in the
project's `redactionMapPath` (JSON, mode 0600, never logged, never sent anywhere).

Secrets are the exception: `<SECRET_n>` entries live only in memory for one request
and are never written to the map file, so no secret is ever stored on disk by
redaction. Restore still works within that request.

Any problem reading or writing the map raises MappingError, which blocks the cloud
call. A map that cannot be read is never overwritten.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from scopecraft.util.fsutil import write_atomic
from scopecraft.util.paths import PROJECT_DIR_NAME

#: Placeholder kinds, in the order they are documented.
KINDS: tuple[str, ...] = (
    "TABLE",
    "FIELD",
    "TERM",
    "NAME",
    "HOST",
    "SECRET",
    "EMAIL",
    "IP",
    "SYSID",
    "USER",
)
#: Kinds kept only in memory for one request.
EPHEMERAL_KINDS = frozenset({"SECRET"})

# The placeholder format (Q6). Changing these two strings changes every placeholder.
PLACEHOLDER_OPEN = "<"
PLACEHOLDER_CLOSE = ">"

_O = re.escape(PLACEHOLDER_OPEN)
_C = re.escape(PLACEHOLDER_CLOSE)
_KIND_ALT = "|".join(KINDS)
#: A placeholder of a known kind; group 1 is the kind, group 2 the number.
PLACEHOLDER_RE = re.compile(rf"{_O}({_KIND_ALT})_([1-9][0-9]{{0,8}}){_C}")
# Anything shaped like a placeholder, known kind or not (input with these is blocked).
_PLACEHOLDER_LIKE_RE = re.compile(rf"{_O}[A-Z]{{2,10}}_[0-9]{{1,9}}{_C}")
#: The markers as a model may write them inside a JSON string (`\u003c`, `\u003e`).
ESCAPED_OPEN = "".join(f"\\u{ord(c):04x}" for c in PLACEHOLDER_OPEN)
ESCAPED_CLOSE = "".join(f"\\u{ord(c):04x}" for c in PLACEHOLDER_CLOSE)
#: A JSON-escaped placeholder of a known kind (hex digits in either case).
#: Only after an even number of backslashes (group `bs`, kept by the caller): after an
#: odd number the backslash before `u003c` is itself escaped, so it is not an escape.
ESCAPED_PLACEHOLDER_RE = re.compile(
    r"(?<!\\)(?P<bs>(?:\\\\)*)"
    rf"(?i:{re.escape(ESCAPED_OPEN)})(?P<kind>{_KIND_ALT})_(?P<num>[1-9][0-9]{{0,8}})"
    rf"(?i:{re.escape(ESCAPED_CLOSE)})"
)
#: Longest possible placeholder, used by the stream restorer to bound its buffer.
MAX_PLACEHOLDER_LEN = (
    max(len(PLACEHOLDER_OPEN), len(ESCAPED_OPEN))
    + max(map(len, KINDS))
    + 1
    + 9
    + max(len(PLACEHOLDER_CLOSE), len(ESCAPED_CLOSE))
)

MAP_VERSION = 1


class MappingError(Exception):
    """The redaction map could not be read or written. Blocks the cloud call.

    Messages name the file and the problem, never an original value.
    """


class MapOutsideProjectError(MappingError):
    """The map, or a folder on its way, now resolves outside the project's `.scopecraft/`."""


def allowed_map_folder(root: Path) -> Path:
    """The only folder a project's map may resolve into: `<real project root>/.scopecraft`.

    The root is resolved (a project reached through a link is fine), but `.scopecraft`
    itself is not: if it is a link (for example into an iCloud folder), a map inside it
    resolves elsewhere and is refused (M9 security review 5, finding 1).
    """
    return root.resolve() / PROJECT_DIR_NAME


def map_inside(path: Path, allowed: Path) -> bool:
    """True when `path`, after resolving every link, is inside `allowed`.

    A link loop or an unreadable folder counts as outside (fail closed).
    """
    try:
        return path.resolve().is_relative_to(allowed)
    except (OSError, RuntimeError):
        return False


def _require_inside(path: Path, allowed: Path | None) -> None:
    if allowed is not None and not map_inside(path, allowed):
        raise MapOutsideProjectError(
            f"redaction map {path} now resolves outside {allowed}/ (a folder on its way was "
            "replaced by a link); nothing was written and nothing was sent"
        )


def make_placeholder(kind: str, number: int) -> str:
    if kind not in KINDS or number < 1:
        raise MappingError(f"internal error: bad placeholder kind or number ({kind})")
    return f"{PLACEHOLDER_OPEN}{kind}_{number}{PLACEHOLDER_CLOSE}"


def is_placeholder(text: str) -> bool:
    """True when `text` is exactly one placeholder of a known kind."""
    return PLACEHOLDER_RE.fullmatch(text) is not None


def looks_like_placeholder(text: str) -> bool:
    """True when `text` contains anything shaped like a placeholder."""
    return _PLACEHOLDER_LIKE_RE.search(text) is not None


class RedactionMap:
    """The original <-> placeholder table for one project, for one request.

    Persisted kinds come from (and go back to) the map file; ephemeral kinds
    (secrets) exist only in this object.
    """

    def __init__(
        self, entries: dict[str, str] | None = None, counters: dict[str, int] | None = None
    ) -> None:
        self._forward: dict[str, str] = dict(entries or {})
        self._counters: dict[str, int] = dict(counters or {})
        self._back: dict[str, str] = {p: o for o, p in self._forward.items()}
        self.dirty = False

    def placeholder_for(self, kind: str, original: str) -> str:
        """The placeholder for `original`, creating the next number of `kind` if new."""
        if not original:
            raise MappingError("internal error: empty original")
        existing = self._forward.get(original)
        if existing is not None:
            return existing
        number = self._counters.get(kind, 0) + 1
        placeholder = make_placeholder(kind, number)
        self._counters[kind] = number
        self._forward[original] = placeholder
        self._back[placeholder] = original
        if kind not in EPHEMERAL_KINDS:
            self.dirty = True
        return placeholder

    def original_for(self, placeholder: str) -> str | None:
        return self._back.get(placeholder)

    def counts(self) -> dict[str, int]:
        """How many entries of each kind this map holds (for summaries; no values)."""
        out: dict[str, int] = {}
        for placeholder in self._back:
            match = PLACEHOLDER_RE.fullmatch(placeholder)
            if match:
                out[match.group(1)] = out.get(match.group(1), 0) + 1
        return out

    def to_json(self) -> dict[str, Any]:
        """The persisted part: no ephemeral kinds, and their counters restart per request."""
        entries = {
            original: placeholder
            for original, placeholder in self._forward.items()
            if _kind(placeholder) not in EPHEMERAL_KINDS
        }
        counters = {k: n for k, n in self._counters.items() if k not in EPHEMERAL_KINDS}
        return {"version": MAP_VERSION, "counters": counters, "entries": entries}

    def fingerprint(self) -> str:
        """A hash of every placeholder and its original (memory only; never logged).

        Two requests whose redacted payloads are identical can still mean different
        things: `<SECRET_n>` is numbered per request, so different secret values
        redact to the same text. Code that treats identical payloads as the same
        request must also compare this.
        """
        pairs = sorted(self._back.items())
        return hashlib.sha256(json.dumps(pairs, ensure_ascii=False).encode()).hexdigest()

    def restricted_to(self, placeholders: set[str]) -> RedactionMap:
        """A read-only-use copy that knows only `placeholders`.

        Used to restore a reply: a placeholder the model made up that happens to
        exist elsewhere in the project map must not be restored to that unrelated
        original (Q6, step 8: a model invented `FIELD_3`, which belonged to another
        file). Unknown placeholders stay visible in the reply instead.
        """
        clone = RedactionMap()
        clone._back = {p: o for p, o in self._back.items() if p in placeholders}
        clone._forward = {o: p for p, o in clone._back.items()}
        clone._counters = dict(self._counters)
        return clone


def _kind(placeholder: str) -> str:
    match = PLACEHOLDER_RE.fullmatch(placeholder)
    return match.group(1) if match else ""


def _parse_map(data: Any, path: Path) -> RedactionMap:
    """Validate the map file's JSON. Raises MappingError naming the problem only."""

    def bad(why: str) -> MappingError:
        return MappingError(
            f"redaction map {path} is not usable ({why}); cloud calls are blocked until it is "
            "fixed or moved away (a new map starts empty, so placeholders are renumbered)"
        )

    if not isinstance(data, dict) or data.get("version") != MAP_VERSION:
        raise bad("unknown format or version")
    if set(data) != {"version", "counters", "entries"}:
        raise bad("unexpected keys")
    counters, entries = data["counters"], data["entries"]
    if not isinstance(counters, dict) or not isinstance(entries, dict):
        raise bad("counters and entries must be objects")
    for kind, number in counters.items():
        if kind not in KINDS or kind in EPHEMERAL_KINDS:
            raise bad("unknown kind in counters")
        if not isinstance(number, int) or isinstance(number, bool) or number < 0:
            raise bad("counter is not a whole number")
    seen: set[str] = set()
    for original, placeholder in entries.items():
        if not isinstance(original, str) or not original or not isinstance(placeholder, str):
            raise bad("entry is not text")
        match = PLACEHOLDER_RE.fullmatch(placeholder)
        if match is None or match.group(1) in EPHEMERAL_KINDS:
            raise bad("entry holds an invalid placeholder")
        if int(match.group(2)) > counters.get(match.group(1), 0):
            raise bad("entry number is above its counter")
        if placeholder in seen:
            raise bad("two entries share a placeholder")
        seen.add(placeholder)
    return RedactionMap(entries, counters)


def read_map(path: Path) -> RedactionMap:
    """Read the map at `path` (an empty map if the file does not exist yet)."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return RedactionMap()
    except OSError as exc:
        raise MappingError(f"cannot read redaction map {path} ({exc.__class__.__name__})") from None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise MappingError(
            f"redaction map {path} is not valid JSON; cloud calls are blocked until it is "
            "fixed or moved away"
        ) from None
    return _parse_map(data, path)


def write_map(path: Path, mapping: RedactionMap) -> None:
    """Write the persisted part of `mapping` atomically with mode 0600."""
    data = json.dumps(mapping.to_json(), ensure_ascii=False, indent=1, sort_keys=True)
    try:
        write_atomic(path, data.encode("utf-8"))  # mkstemp creates the file with mode 0600
        path.chmod(0o600)
    except OSError as exc:
        raise MappingError(
            f"cannot write redaction map {path} ({exc.__class__.__name__})"
        ) from None


def _lock(fd: int, path: Path, timeout: float | None) -> None:
    """Take the exclusive lock on `fd`; wait at most `timeout` seconds (None = forever)."""
    if timeout is None:
        fcntl.flock(fd, fcntl.LOCK_EX)
        return
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise MappingError(
                    f"redaction map {path} has been locked by another request for more than "
                    f"{timeout:g} s (redaction.mapLockTimeoutSeconds); nothing was sent"
                ) from None
            time.sleep(_LOCK_POLL_SECONDS)


#: How often a waiting request retries the map lock.
_LOCK_POLL_SECONDS = 0.05


@contextlib.contextmanager
def open_map(
    path: Path, *, timeout: float | None = None, inside: Path | None = None
) -> Iterator[RedactionMap]:
    """Lock the project's map, yield it, and save it if new entries were added.

    The lock (`<map>.lock`, `fcntl`) serialises concurrent requests for one project
    so two requests never number the same original differently. With `timeout`
    a request waits at most that many seconds for the lock. If the body raises,
    nothing is saved. Any read, lock or write failure raises MappingError.

    With `inside` (see `allowed_map_folder`), the map's location is checked again
    after its folder is created, after the lock is taken and right before the write,
    so a folder swapped for a link after the cloud route's first check is refused
    with MapOutsideProjectError (M9 security review 5, finding 2).
    """
    lock_path = path.with_name(path.name + ".lock")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise MappingError(f"cannot lock redaction map {path} ({exc.__class__.__name__})") from None
    _require_inside(path, inside)
    try:
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as exc:
        raise MappingError(f"cannot lock redaction map {path} ({exc.__class__.__name__})") from None
    try:
        try:
            _lock(fd, path, timeout)
        except OSError as exc:
            raise MappingError(
                f"cannot lock redaction map {path} ({exc.__class__.__name__})"
            ) from None
        _require_inside(path, inside)
        mapping = read_map(path)
        yield mapping
        if mapping.dirty:
            _require_inside(path, inside)
            write_map(path, mapping)
            mapping.dirty = False
    finally:
        os.close(fd)  # closing the descriptor releases the lock
