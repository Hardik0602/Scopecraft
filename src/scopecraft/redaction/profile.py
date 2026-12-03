"""Redaction profile: what counts as confidential for a project.

The profile holds company terms, so it lives outside any repository (default
`~/.scopecraft/redaction/default.yaml`, or a project's `redactionProfilePath`).
The repo ships only `redaction/default.example.yaml`.

Validation is as strict as the config (unknown keys and wrong types are errors).
Error messages name the field, never the value: profile values are confidential.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import Field, ValidationError, field_validator, model_validator

from scopecraft.config.loader import Problem, problems_from_validation
from scopecraft.config.models import ConfigModel
from scopecraft.redaction.mapping import looks_like_placeholder
from scopecraft.util.fsutil import read_small_file

EXAMPLE_PROFILE_NAME = "redaction/default.example.yaml"

_PREFIX_RE = re.compile(r"^[a-z][a-z0-9]*_$")
_HOST_SUFFIX_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*$")
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$.]*$")
_TERM_WORD_RE = re.compile(r"^[A-Za-z0-9]{3,}$")


class ProfileError(Exception):
    """A redaction profile could not be used. `str()` gives a ready-to-print message.

    Any ProfileError blocks cloud calls for a confidential project.
    """

    def __init__(self, source: Path, problems: list[Problem]) -> None:
        self.source = source
        self.problems = problems
        super().__init__(self.format())

    def format(self) -> str:
        lines = [f"Invalid redaction profile: {self.source}"]
        lines += [f"  - {problem.format()}" for problem in self.problems]
        return "\n".join(lines)


class DetectConfig(ConfigModel):
    """Switches for detectors that need no list of names."""

    url_hosts: bool = True  # the host of every http(s) URL
    emails: bool = True
    ip_addresses: bool = True
    sys_ids: bool = True  # 32 lowercase hex characters
    home_paths: bool = True  # the user name in /Users/<name>, /home/<name>, C:\Users\<name>


def _check_text_list(values: list[str], what: str) -> list[str]:
    for index, value in enumerate(values):
        if not value.strip():
            raise ValueError(f"item {index} is empty")
        if "\n" in value or "\r" in value:
            raise ValueError(f"item {index} must be one line")
        if looks_like_placeholder(value):
            raise ValueError(f"item {index} looks like a redaction placeholder; {what} cannot")
    lowered = [v.lower() for v in values]
    if len(set(lowered)) != len(lowered):
        raise ValueError("has duplicate items (compared ignoring case)")
    return values


class RedactionProfile(ConfigModel):
    """A redaction profile file. Every list may be empty."""

    version: Literal[1] = 1
    # Phrases replaced as <TERM_n> wherever they appear (case-insensitive; any run of
    # spaces matches the spaces in a phrase). Company names, product names, systems.
    terms: list[str] = Field(default_factory=list)
    # Words that make any identifier containing them confidential (<NAME_n>):
    # "acme" catches AcmeWidgetUtils, svc_acme_sync, acme-dev. At least 3 characters.
    term_words: list[str] = Field(default_factory=list)
    # Custom table and field names that do not start with a prefix below.
    tables: list[str] = Field(default_factory=list)
    fields: list[str] = Field(default_factory=list)
    # Names starting with these prefixes are custom tables/scopes and custom fields.
    table_prefixes: list[str] = Field(default_factory=lambda: ["x_"])
    field_prefixes: list[str] = Field(default_factory=lambda: ["u_"])
    # Host names ending in these suffixes are replaced even outside a URL.
    host_suffixes: list[str] = Field(default_factory=lambda: ["service-now.com"])
    detect: DetectConfig = Field(default_factory=DetectConfig)
    # Out-of-the-box names that are never replaced, even when a rule above matches.
    # Compared exactly (case matters). Not applied to secrets, terms or listed names.
    allowlist: list[str] = Field(default_factory=list)

    @field_validator("terms")
    @classmethod
    def _terms(cls, values: list[str]) -> list[str]:
        return _check_text_list(values, "a term")

    @field_validator("term_words")
    @classmethod
    def _term_words(cls, values: list[str]) -> list[str]:
        _check_text_list(values, "a term word")
        for index, value in enumerate(values):
            if not _TERM_WORD_RE.match(value):
                raise ValueError(f"item {index} must be at least 3 letters or digits, no spaces")
        return values

    @field_validator("allowlist")
    @classmethod
    def _allowlist(cls, values: list[str]) -> list[str]:
        _check_text_list(values, "an allowlist item")
        for index, value in enumerate(values):
            if any(c.isspace() for c in value):
                raise ValueError(f"item {index} must be one word (no spaces)")
        return values

    @field_validator("tables", "fields")
    @classmethod
    def _identifiers(cls, values: list[str]) -> list[str]:
        _check_text_list(values, "a name")
        for index, value in enumerate(values):
            if not _IDENTIFIER_RE.match(value):
                raise ValueError(
                    f"item {index} must be a name (letters, digits, '_', '$', '.'; no spaces)"
                )
        return values

    @field_validator("table_prefixes", "field_prefixes")
    @classmethod
    def _prefixes(cls, values: list[str]) -> list[str]:
        for index, value in enumerate(values):
            if not _PREFIX_RE.match(value):
                raise ValueError(
                    f"item {index} must be lowercase letters or digits ending in '_' (like x_)"
                )
        return values

    @field_validator("host_suffixes")
    @classmethod
    def _host_suffixes(cls, values: list[str]) -> list[str]:
        _check_text_list(values, "a host suffix")
        for index, value in enumerate(values):
            if not _HOST_SUFFIX_RE.match(value):
                raise ValueError(f"item {index} must be a lowercase domain like service-now.com")
        return values

    @model_validator(mode="after")
    def _allowlist_does_not_hide_listed_names(self) -> RedactionProfile:
        listed = {name.lower() for name in self.tables + self.fields}
        if any(name.lower() in listed for name in self.allowlist):
            raise ValueError(
                "allowlist must not contain a name listed under tables or fields; "
                "a listed name is always redacted"
            )
        # The allowlist may override prefixes and termWords, never a term: a term is
        # always redacted in text, and an allowlisted tool name is sent as it is.
        for index, item in enumerate(self.allowlist):
            for term in self.terms:
                words = r"\s+".join(re.escape(w) for w in term.split())
                if re.search(rf"(?<![A-Za-z0-9])(?:{words})(?![A-Za-z0-9])", item, re.I):
                    raise ValueError(
                        f"allowlist item {index} contains one of the terms; a term is "
                        "always redacted, so remove the item or the term"
                    )
        return self


def parse_profile(text: str, source: Path) -> RedactionProfile:
    """Validate profile YAML text. `source` is used only in messages."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark is not None else ""
        raise ProfileError(
            source, [Problem("", f"YAML syntax error{where}", "check indentation and quoting")]
        ) from None
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ProfileError(
            source, [Problem("", "top level must be a mapping (terms:, termWords:, ...)", "")]
        )
    try:
        return RedactionProfile.model_validate(data)
    except ValidationError as exc:
        hint = f"see {EXAMPLE_PROFILE_NAME} for the expected format"
        problems = problems_from_validation(exc, RedactionProfile, hint)
        # One problem per error, in order; unknown keys are rebuilt from the path parts
        # so a dot inside the key cannot show part of its name.
        problems = [
            _hide_unknown_key(problem, err["loc"]) if err["type"] == "extra_forbidden" else problem
            for err, problem in zip(exc.errors(include_url=False), problems, strict=True)
        ]
        raise ProfileError(source, problems) from None


def _hide_unknown_key(problem: Problem, loc: tuple[int | str, ...]) -> Problem:
    """An unknown key's name is not shown: it may be a company term written as a key.

    The parent is taken from the path parts, never from the dotted string, so a key
    such as `acme.internal.Initech` shows nothing of itself.
    """
    parent = ".".join(str(part) for part in loc[:-1])
    where = "" if parent else " at the top level"
    return Problem(
        parent,
        f"unknown key{where} (its name is not shown, in case it is a company term)",
        problem.hint,
    )


def load_profile(path: Path) -> RedactionProfile:
    """Load and validate the profile at `path`. Raises ProfileError on any problem."""
    try:
        text = read_small_file(path).decode("utf-8")  # never blocks (M9 review 3)
    except FileNotFoundError:
        raise ProfileError(
            path,
            [
                Problem(
                    "",
                    "file not found",
                    f"create it from {EXAMPLE_PROFILE_NAME} (outside any git repository)",
                )
            ],
        ) from None
    except (OSError, UnicodeDecodeError) as exc:
        raise ProfileError(
            path, [Problem("", f"cannot read file ({exc.__class__.__name__})", "")]
        ) from None
    return parse_profile(text, path)
