"""Change a few values in the global config file without losing its comments (D23).

PyYAML cannot write a file back with its comments, so `set_values` edits the text line
by line: it finds `<section>:` at the start of a line, then `<key>:` one indent level
below, and replaces only the value (a trailing `# comment` stays). A key that is not
there is added under its section; a section that is not there is added at the end.

`update_global_config` is the fail-closed wrapper the CLI uses: the old file must be a
valid config, the new text must be one too, the changed values must read back exactly
as asked and every other value must read back unchanged. Only then is the file
replaced (atomically, mode 0600), after a copy of the old one is kept as `<name>.bak`.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from scopecraft.config.loader import ConfigError, parse_global
from scopecraft.config.models import GlobalConfig
from scopecraft.util.fsutil import read_small_file, write_atomic

#: A plain YAML scalar that needs no quotes (model ids such as `google/gemma-4-26b-a4b-qat`).
_PLAIN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:@+-]*")
_SECTION_RE = re.compile(r"(?P<name>[A-Za-z][A-Za-z0-9]*):[ \t]*(?:#.*)?$")
_KEY_RE = re.compile(r"(?P<indent>[ ]+)(?P<key>[A-Za-z][A-Za-z0-9]*):(?P<rest>.*)$")


class ConfigEditError(Exception):
    """The file could not be changed safely; nothing was written."""


@dataclass(frozen=True)
class Change:
    """Set `<section>.<key>` (camelCase, as in the file) to `value`. None writes `null`
    over a key that is there and adds nothing when it is not.

    `after` names a key in the same section to put a new key after (else first).
    """

    section: str
    key: str
    value: str | None
    after: str | None = None


def yaml_scalar(value: str) -> str:
    """`value` as a YAML string scalar: plain when that reads back as the same string,
    otherwise double-quoted (JSON string syntax is valid YAML)."""
    if _PLAIN_RE.fullmatch(value) and yaml.safe_load(value) == value:
        return value
    return json.dumps(value)


def _is_content(line: str) -> bool:
    stripped = line.strip()
    return bool(stripped) and not stripped.startswith("#")


def _split_comment(rest: str) -> tuple[str, str]:
    """Split what follows `key:` into (value, comment) where the comment keeps its
    leading spaces (`"  # note"`), or "" when there is none."""
    body = rest.lstrip(" \t")
    lead = len(rest) - len(body)
    if body.startswith(("'", '"')):
        quote = body[0]
        end = body.find(quote, 1)
        while quote == '"' and end > 0 and body[end - 1] == "\\":
            end = body.find(quote, end + 1)
        if end < 0:
            raise ConfigEditError("a quoted value is not closed")
        value_end = lead + end + 1
    else:
        match = re.search(r"[ \t]#", body)
        value = body[: match.start()] if match else body
        value_end = lead + len(value.rstrip())
    return rest[:value_end].strip(), rest[value_end:].rstrip()


def _section_bounds(lines: list[str], section: str) -> tuple[int, int] | None:
    """(index of `section:`, index after its last line), or None if it is not there."""
    start = None
    for i, line in enumerate(lines):
        if line[:1] in (" ", "\t", "#") or not line.strip():
            continue
        match = _SECTION_RE.match(line.rstrip("\n"))
        if start is not None:
            return start, _trim_end(lines, start, i)
        if match and match.group("name") == section:
            start = i
        elif line.startswith(f"{section}:"):
            raise ConfigEditError(
                f"`{section}:` is written on one line; put each of its keys on its own line"
            )
    if start is None:
        return None
    return start, _trim_end(lines, start, len(lines))


def _trim_end(lines: list[str], start: int, end: int) -> int:
    """Move `end` back over blank and comment lines, so a new key goes into the block."""
    while end > start + 1 and not _is_content(lines[end - 1]):
        end -= 1
    return end


def _indent_of(lines: list[str], start: int, end: int) -> str:
    for line in lines[start + 1 : end]:
        match = _KEY_RE.match(line.rstrip("\n"))
        if match and _is_content(line):
            return match.group("indent")
    return "  "


def _find_key(lines: list[str], start: int, end: int, indent: str, key: str) -> int | None:
    for i in range(start + 1, end):
        match = _KEY_RE.match(lines[i].rstrip("\n"))
        if match and match.group("indent") == indent and match.group("key") == key:
            return i
    return None


def _apply(lines: list[str], change: Change) -> list[str]:
    bounds = _section_bounds(lines, change.section)
    if bounds is None:
        if change.value is None:
            return lines
        if lines and not lines[-1].endswith("\n"):
            lines = [*lines[:-1], lines[-1] + "\n"]
        return [
            *lines,
            f"{change.section}:\n",
            f"  {change.key}: {yaml_scalar(change.value)}\n",
        ]
    start, end = bounds
    indent = _indent_of(lines, start, end)
    index = _find_key(lines, start, end, indent, change.key)
    if index is not None:
        nxt = index + 1
        if nxt < len(lines) and _is_content(lines[nxt]):
            deeper = len(lines[nxt]) - len(lines[nxt].lstrip(" ")) > len(indent)
            if deeper:
                raise ConfigEditError(
                    f"{change.section}.{change.key} spans several lines; "
                    "edit it by hand or put it on one line"
                )
        line = lines[index].rstrip("\n")
        match = _KEY_RE.match(line)
        if match is None:  # cannot happen: _find_key matched this line
            raise ConfigEditError(f"{change.section}.{change.key} could not be read")
        old_value, comment = _split_comment(match.group("rest"))
        new_value = "null" if change.value is None else yaml_scalar(change.value)
        if comment:
            # Keep the comment where it was when the new value fits; else one space.
            pad = max(1, len(old_value) - len(new_value) + _lead(comment))
            comment = " " * pad + comment.lstrip(" \t")
        newline = "\n" if lines[index].endswith("\n") else ""
        lines = list(lines)
        lines[index] = f"{indent}{change.key}: {new_value}{comment}{newline}"
        return lines
    if change.value is None:
        return lines
    position = start + 1
    if change.after is not None:
        anchor = _find_key(lines, start, end, indent, change.after)
        if anchor is not None:
            position = anchor + 1
    new_line = f"{indent}{change.key}: {yaml_scalar(change.value)}\n"
    return [*lines[:position], new_line, *lines[position:]]


def _lead(text: str) -> int:
    return len(text) - len(text.lstrip(" \t"))


def set_values(text: str, changes: list[Change]) -> str:
    """Return `text` with `changes` applied (see the module docstring)."""
    lines = text.splitlines(keepends=True)
    for change in changes:
        lines = _apply(lines, change)
    return "".join(lines)


def _value_at(data: dict[str, Any], section: str, key: str) -> Any:
    part = data.get(section)
    return part.get(key) if isinstance(part, dict) else None


def update_global_config(path: Path, changes: list[Change]) -> GlobalConfig:
    """Apply `changes` to the config file at `path` and return the new config.

    Raises ConfigEditError (nothing written) when the old file is not a valid config,
    the edit cannot be made safely, or the result does not read back as intended.
    OSError from writing passes through.
    """
    try:
        old_text = read_small_file(path).decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigEditError(f"cannot read {path} ({exc.__class__.__name__})") from None
    try:
        old = parse_global(old_text, path, allow_non_loopback=True)
    except ConfigError as exc:
        raise ConfigEditError(
            f"{exc.format()}\nfix the file first (`scopecraft doctor` shows the problem)"
        ) from None
    new_text = set_values(old_text, changes)
    try:
        new = parse_global(new_text, path, allow_non_loopback=True)
    except ConfigError as exc:
        raise ConfigEditError(
            f"the new value is not valid, nothing changed:\n{exc.format()}"
        ) from None

    old_data = old.model_dump(by_alias=True, mode="json")
    new_data = new.model_dump(by_alias=True, mode="json")
    changed = {(c.section, c.key) for c in changes}
    for change in changes:
        if _value_at(new_data, change.section, change.key) != change.value:
            raise ConfigEditError(
                f"{change.section}.{change.key} did not read back as written; "
                "nothing changed (edit the file by hand)"
            )
    for section, values in old_data.items():
        others = values if isinstance(values, dict) else {}
        for key, value in others.items():
            if (section, key) not in changed and _value_at(new_data, section, key) != value:
                raise ConfigEditError(
                    f"the edit would also change {section}.{key}; nothing changed "
                    "(edit the file by hand)"
                )
    backup = path.with_name(path.name + ".bak")
    write_atomic(backup, old_text.encode("utf-8"))
    write_atomic(path, new_text.encode("utf-8"))
    path.chmod(0o600)
    return new
