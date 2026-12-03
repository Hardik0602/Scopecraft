"""Refuse the cloud when a project's safety settings got weaker (M9 threat review, F2).

The proxy reads `project.json` again on every request (guide 6a), and the agent can
edit that file and the redaction profile it names. Text in docs, tool output or
files can steer the agent to do so. Without this guard, setting
`isConfidential: false`, pointing `redactionProfilePath` at a profile without the
company terms, or turning `allowCloud` on would apply to the very next cloud
request.

So the proxy remembers each project's safety settings as it first saw them while it
runs (`SettingsGuard`). When a later request finds them weaker, the cloud is
blocked for that project with `settings_weakened` until the user restarts the proxy,
which accepts the current settings. Stronger settings (more terms, cloud turned
off) are fine. The settings are also described in the approval prompt, with any
change since the first request (option a of F2).

Weaker means any of: confidential to not confidential; `allowCloud` false to true;
a cloud model allowed that was not; a term, term word, table, field, prefix or
host suffix gone from the profile; a detector turned off; an allowlist item added;
or a profile that could be read before and no longer can (for a non-confidential
project that means built-in rules only). Descriptions name settings and counts,
never a term, a name or other profile content.
"""

from __future__ import annotations

import hashlib
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path

from scopecraft.config.loader import ProjectContext, cloud_models, effective_config
from scopecraft.config.models import GlobalConfig
from scopecraft.redaction.profile import ProfileError, RedactionProfile, parse_profile
from scopecraft.util.fsutil import read_small_file

#: Block code when settings got weaker; in util/logging VOCABULARY.
WEAKENED_CODE = "settings_weakened"

#: A profile larger than this is treated as unreadable (real ones are a few KB). The
#: path comes from project.json, which the agent can edit (M9 security review 2).
MAX_PROFILE_BYTES = 1024 * 1024

#: Parsed profiles kept, one per path; the oldest path is dropped first.
MAX_CACHED_PROFILES = 32


def _read_profile_bytes(path: Path) -> bytes | None:
    """The profile file's bytes, or None when it is not a readable regular file of at
    most MAX_PROFILE_BYTES (`util.fsutil.read_small_file`: never blocks on a FIFO)."""
    try:
        return read_small_file(path, MAX_PROFILE_BYTES)
    except OSError:
        return None


_SPACES_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class ProfileSummary:
    """What a redaction profile covers, normalized the way the engine compares it."""

    readable: bool
    terms: frozenset[str]
    term_words: frozenset[str]
    tables: frozenset[str]
    fields: frozenset[str]
    table_prefixes: frozenset[str]
    field_prefixes: frozenset[str]
    host_suffixes: frozenset[str]
    detectors: frozenset[str]  # names of the detectors that are on
    allowlist: frozenset[str]

    @classmethod
    def of(cls, profile: RedactionProfile | None) -> ProfileSummary:
        """Summarize `profile`; None (missing or invalid) is summarized as unreadable."""
        # An unreadable profile is never compared item by item (see `weaker`).
        source = profile if profile is not None else RedactionProfile()
        detect = source.detect.model_dump()
        return cls(
            readable=profile is not None,
            # Terms match case-insensitively with any run of spaces (guide 7.6).
            terms=frozenset(_SPACES_RE.sub(" ", t.strip().lower()) for t in source.terms),
            term_words=frozenset(w.lower() for w in source.term_words),
            tables=frozenset(source.tables),
            fields=frozenset(source.fields),
            table_prefixes=frozenset(source.table_prefixes),
            field_prefixes=frozenset(source.field_prefixes),
            host_suffixes=frozenset(s.lower() for s in source.host_suffixes),
            detectors=frozenset(name for name, on in detect.items() if on),
            allowlist=frozenset(source.allowlist),
        )


#: (label, attribute) of the profile lists that must not lose items.
_COVERAGE = (
    ("terms", "terms"),
    ("term words", "term_words"),
    ("tables", "tables"),
    ("fields", "fields"),
    ("table prefixes", "table_prefixes"),
    ("field prefixes", "field_prefixes"),
    ("host suffixes", "host_suffixes"),
    ("detectors on", "detectors"),
)


@dataclass(frozen=True)
class SafetySettings:
    """The settings of one project that decide what may reach the cloud."""

    confidential: bool
    allow_cloud: bool
    cloud_models: frozenset[str]
    profile_path: Path
    profile: ProfileSummary

    def describe(self) -> str:
        """One line for the approval prompt: settings and counts, never content."""
        profile = self.profile
        if not profile.readable:
            coverage = "cannot be read, so only the built-in rules apply"
        else:
            coverage = (
                f"{len(profile.terms)} terms, {len(profile.term_words)} term words, "
                f"{len(profile.tables)} tables, {len(profile.fields)} fields, "
                f"{len(profile.detectors)} of 5 detectors on, "
                f"{len(profile.allowlist)} allowlisted names"
            )
        kind = "confidential" if self.confidential else "NOT confidential"
        # The path comes from project.json, which the agent can edit: quoted with repr,
        # so a line break in it cannot add fake lines to the prompt (M9 review, finding 3).
        return f"redaction: {kind} project; profile {str(self.profile_path)!r}: {coverage}"


def weaker(before: SafetySettings, now: SafetySettings) -> tuple[str, ...]:
    """What got weaker from `before` to `now`, as short phrases (no content)."""
    found: list[str] = []
    if before.confidential and not now.confidential:
        found.append("isConfidential changed to false")
    if not before.allow_cloud and now.allow_cloud:
        found.append("allowCloud changed to true")
    if now.cloud_models - before.cloud_models:
        found.append("more cloud models allowed")
    old, new = before.profile, now.profile
    if old.readable and not new.readable:
        found.append("the redaction profile can no longer be read")
    elif new.readable:
        for label, name in _COVERAGE:
            lost = len(getattr(old, name) - getattr(new, name))
            if lost:
                found.append(f"{lost} {label} fewer in the redaction profile")
        added = len(new.allowlist - old.allowlist)
        if added:
            found.append(f"{added} more allowlisted names in the redaction profile")
    return tuple(found)


def changed(before: SafetySettings, now: SafetySettings) -> tuple[str, ...]:
    """Differences that are not weaker (shown in the approval prompt)."""
    found: list[str] = []
    if before.profile_path != now.profile_path:
        found.append("another redaction profile file")
    if not before.confidential and now.confidential:
        found.append("isConfidential changed to true")
    old, new = before.profile, now.profile
    if new.readable:
        for label, name in _COVERAGE:
            gained = len(getattr(new, name) - getattr(old, name))
            if gained:
                found.append(f"{gained} more {label}")
        removed = len(old.allowlist - new.allowlist)
        if removed:
            found.append(f"{removed} fewer allowlisted names")
    return tuple(found)


class _Unset:
    """Marks "no profile given" (None is a real value: built-in rules only)."""


_UNSET = _Unset()


@dataclass(frozen=True)
class GuardResult:
    """The outcome of one check. `weakened` empty means the cloud may proceed."""

    settings: SafetySettings
    weakened: tuple[str, ...] = ()
    changed: tuple[str, ...] = ()
    # Registered after the proxy started: nothing earlier to compare with (M9 security
    # review, finding 2), so the approval says so plainly.
    new_project: bool = False

    def approval_lines(self) -> tuple[str, ...]:
        """Lines for the approval prompt and page (no content, only settings and counts)."""
        lines = [self.settings.describe()]
        if self.new_project:
            lines.insert(
                0,
                "NEW PROJECT: not recorded when this proxy started (registered later, or "
                "its settings could not be read then), so its settings could not be compared "
                "with earlier ones; check that it is one of yours",
            )
        if self.changed:
            lines.append(
                "changed since the proxy first served this project (not weaker): "
                + "; ".join(self.changed)
            )
        return tuple(lines)

    def block_message(self) -> str:
        return (
            "the project's cloud settings got weaker since the proxy started serving it ("
            + "; ".join(self.weakened)
            + "), so the cloud is blocked for it; nothing was sent. If you made this "
            "change, restart the proxy (Ctrl-C, then `scopecraft proxy start`) to accept it"
        )


@dataclass
class SettingsGuard:
    """Remembers each project's settings as first seen while the proxy runs.

    check() runs in worker threads. Files are read without the lock (a slow file then
    holds up only its own request, M9 security review 3); the lock guards only the
    profile cache and the remembered settings.
    """

    _first: dict[str, SafetySettings] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    # Project ids registered when the proxy started (None: not known, nothing marked).
    known_at_start: frozenset[str] | None = None
    # Registered at start, but their settings could not be read then: like a new project,
    # nothing earlier to compare with, so their approvals are marked too (review 3, 4).
    unrecorded_at_start: frozenset[str] = frozenset()
    # The last parsed profile per path, with the hash of its content: a request does not
    # parse an unchanged profile again, and a file rewritten in a loop keeps one entry.
    _profiles: dict[Path, tuple[str, RedactionProfile | None]] = field(default_factory=dict)

    def _profile(self, path: Path) -> RedactionProfile | None:
        data = _read_profile_bytes(path)  # outside the lock: never blocks the others
        if data is None:
            return None
        digest = hashlib.sha256(data).hexdigest()
        with self._lock:
            cached = self._profiles.get(path)
        if cached is not None and cached[0] == digest:
            return cached[1]
        try:
            profile: RedactionProfile | None = parse_profile(data.decode("utf-8"), path)
        except (ProfileError, UnicodeDecodeError):
            profile = None
        with self._lock:
            self._profiles.pop(path, None)
            self._profiles[path] = (digest, profile)
            while len(self._profiles) > MAX_CACHED_PROFILES:  # oldest path first
                del self._profiles[next(iter(self._profiles))]
        return profile

    def read(
        self,
        global_config: GlobalConfig,
        project: ProjectContext,
        used: RedactionProfile | _Unset | None = _UNSET,
    ) -> SafetySettings:
        """The project's safety settings as they are now.

        `used` is the profile a request was actually redacted with (None: built-in
        rules only); when given, the file is not read again.
        """
        effective = effective_config(global_config, project)
        path = effective.redaction_profile
        profile = self._profile(path) if isinstance(used, _Unset) else used
        return SafetySettings(
            confidential=project.is_confidential,
            allow_cloud=project.allow_cloud,
            cloud_models=frozenset(cloud_models(global_config, project)),
            profile_path=path,
            profile=ProfileSummary.of(profile),
        )

    def check(
        self,
        global_config: GlobalConfig,
        project: ProjectContext,
        used: RedactionProfile | _Unset | None = _UNSET,
    ) -> GuardResult | None:
        """Compare with the first time this project was seen (None: not identified).

        The first check of a project records its settings and passes. Pass `used`
        (the profile redaction loaded) on the cloud route: a profile swapped between
        two reads of the file is then judged by what was really applied.
        """
        project_id = project.project_id
        if not project.identified or project_id is None:
            return None
        now = self.read(global_config, project, used)  # file reads: outside the lock
        new = project_id in self.unrecorded_at_start or (
            self.known_at_start is not None and project_id not in self.known_at_start
        )
        with self._lock:
            first = self._first.setdefault(project_id, now)
        if first is now:
            return GuardResult(now, new_project=new)
        return GuardResult(
            now, weakened=weaker(first, now), changed=changed(first, now), new_project=new
        )
