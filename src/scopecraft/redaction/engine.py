"""Redaction engine: detect, replace and restore confidential text.

Three layers:

* `TextRedactor.redact` replaces what one profile matches in one string.
* `redact_payload` walks an OpenAI chat request body by position (system, user and
  assistant history, content parts, tool calls, tool results, tool definitions),
  then runs the second-pass secrets scan on every string it would send.
* `redact_for_cloud` is the entry point for the proxy's cloud route (M6): it checks
  the project, loads its profile and map, redacts, and saves the map.

Everything fails closed: any error becomes `RedactionBlocked` with a short reason
code, and the caller must not send anything. Messages and reason codes never hold
original text.

`restore_text` and `restore_response` put the originals back in a cloud reply;
`stream.py` does the same across stream chunks.
"""

from __future__ import annotations

import ipaddress
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from scopecraft.config.loader import EffectiveConfig
from scopecraft.redaction import secrets as secret_patterns
from scopecraft.redaction.mapping import (
    ESCAPED_PLACEHOLDER_RE,
    PLACEHOLDER_RE,
    MapOutsideProjectError,
    MappingError,
    RedactionMap,
    allowed_map_folder,
    is_placeholder,
    looks_like_placeholder,
    make_placeholder,
    open_map,
    read_map,
)
from scopecraft.redaction.profile import ProfileError, RedactionProfile, load_profile

#: Reason codes carried by RedactionBlocked (safe to log).
REASON_NO_PROJECT = "redaction_no_project"
REASON_PROFILE = "redaction_profile_error"
REASON_MAP = "redaction_map_error"
REASON_PLACEHOLDER_IN_INPUT = "redaction_placeholder_in_input"
REASON_LEAK_SCAN = "redaction_secret_survived"
REASON_BAD_PAYLOAD = "redaction_bad_payload"
REASON_UNSUPPORTED_CONTENT = "redaction_unsupported_content"
REASON_TOOL_NAME = "redaction_tool_name"
REASON_INTERNAL = "redaction_internal_error"
REASON_MAP_NOT_IGNORED = "redaction_map_not_ignored"
REASON_MAP_OUTSIDE_PROJECT = "redaction_map_outside_project"
REASONS = frozenset(
    {
        REASON_NO_PROJECT,
        REASON_PROFILE,
        REASON_MAP,
        REASON_PLACEHOLDER_IN_INPUT,
        REASON_LEAK_SCAN,
        REASON_BAD_PAYLOAD,
        REASON_UNSUPPORTED_CONTENT,
        REASON_TOOL_NAME,
        REASON_INTERNAL,
        REASON_MAP_NOT_IGNORED,
        REASON_MAP_OUTSIDE_PROJECT,
    }
)


class RedactionBlocked(Exception):
    """Redaction failed, so the cloud call must not happen.

    `reason` is a code from REASONS (safe to log); `str()` is a message for the
    user that names the problem but never an original value.
    """

    def __init__(self, reason: str, message: str) -> None:
        self.reason = reason if reason in REASONS else REASON_INTERNAL
        # True once the message says where in the request the problem is.
        self.located = False
        super().__init__(message)


# --- text detection -------------------------------------------------------------

_WORD_CHARS = r"A-Za-z0-9_$\-"
_IDENT = r"A-Za-z0-9_$"
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+")
_URL_HOST_RE = re.compile(
    r"\b[a-z][a-z0-9+.\-]*://(?:[^\s/@'\"<>]*@)?(?P<val>[A-Za-z0-9.\-]+|\[[0-9A-Fa-f:.]+\])",
    re.IGNORECASE,
)
_HOST_AFTER_AT_RE = re.compile(r"^@(?P<val>[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+)")
_OCTET = r"(?:25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9]?[0-9])"
# The lookahead lets a sentence end right after the address ("... to 10.1.2.3.").
_IPV4_RE = re.compile(rf"(?<![0-9.]){_OCTET}(?:\.{_OCTET}){{3}}(?![0-9]|\.[0-9])")
# IPv6 candidates (hex groups and colons, optional zone or embedded IPv4); each one is
# checked with `ipaddress`, so times such as 10:30:00 or C++ `a::b` names do not count.
# A candidate may end in a `.` or `:` of the surrounding sentence; `_ipv6_prefix`
# trims those before the check, so "... fe80::1." and "fe80::1: x" are still found.
_IPV6_CANDIDATE_RE = re.compile(
    r"(?<![0-9A-Za-z:.])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f.:]{0,16}(?:%[A-Za-z0-9]+)?"
    r"(?![0-9A-Za-z])"
)


def _is_ipv6(value: str) -> bool:
    address = value.split("%", 1)[0]
    if address == "::" or not any(c.isdigit() for c in address):
        return False
    try:
        ipaddress.IPv6Address(address)
    except ValueError:
        return False
    return True


def _ipv6_prefix(value: str) -> int:
    """Length of the IPv6 address at the start of `value` (0 if none): trailing `.`
    and `:` from the sentence are dropped until the address checks out."""
    end = len(value)
    while end > 0:
        if _is_ipv6(value[:end]):
            return end
        if value[end - 1] not in ".:":
            return 0
        end -= 1
    return 0


_SYS_ID_RE = re.compile(r"(?<![0-9A-Za-z])[0-9a-f]{32}(?![0-9A-Za-z])")
_HOME_RE = re.compile(
    r"(?:/Users/|/home/|\b[A-Za-z]:\\{1,2}Users\\{1,2})(?P<val>[^/\\\s'\"<>:;,]+)"
)
#: Home folder names that identify nobody.
_SHARED_HOMES = frozenset({"Shared", "Public", "Default", "All Users"})


@dataclass(frozen=True)
class _Rule:
    """One detector: a regex, the placeholder kind, and which group holds the value."""

    name: str
    kind: str
    regex: re.Pattern[str]
    group: str | int = 0
    allowlisted: bool = True  # skip matches listed in the profile's allowlist
    # Returns how much of the match to replace (0 = none); default: all of it.
    measure: Callable[[str], int] | None = None


def _alternation(values: list[str], *, spaces: bool = False) -> str:
    """Regex alternation of literal values, longest first so the longest wins."""
    parts = []
    for value in sorted(values, key=len, reverse=True):
        if spaces:
            parts.append(r"\s+".join(re.escape(word) for word in value.split()))
        else:
            parts.append(re.escape(value))
    return "|".join(parts)


def _build_rules(profile: RedactionProfile | None) -> list[_Rule]:
    """The detectors for `profile`, in the order they run (after secrets).

    With no profile only the profile-free detectors run (emails, URL hosts, IPs,
    sys_ids, home paths, scoped and custom-field prefixes at their defaults).
    """
    profile = profile or RedactionProfile()
    detect = profile.detect
    rules: list[_Rule] = []
    if detect.emails:
        rules.append(_Rule("email", "EMAIL", _EMAIL_RE))
    if detect.url_hosts:
        rules.append(_Rule("url host", "HOST", _URL_HOST_RE, "val"))
        # After `scheme://<SECRET_n>@` the host starts a new text segment with `@`.
        rules.append(_Rule("url host after credentials", "HOST", _HOST_AFTER_AT_RE, "val"))
    if profile.host_suffixes:
        suffixes = _alternation(profile.host_suffixes)
        rules.append(
            _Rule(
                "host",
                "HOST",
                re.compile(
                    rf"(?<![A-Za-z0-9.\-])(?:[A-Za-z0-9\-]+\.)*(?:{suffixes})(?![A-Za-z0-9\-])",
                    re.IGNORECASE,
                ),
            )
        )
    if detect.ip_addresses:
        rules.append(_Rule("ip", "IP", _IPV4_RE))
        rules.append(_Rule("ipv6", "IP", _IPV6_CANDIDATE_RE, measure=_ipv6_prefix))
    if detect.sys_ids:
        rules.append(_Rule("sys_id", "SYSID", _SYS_ID_RE))
    if detect.home_paths:
        rules.append(_Rule("home path", "USER", _HOME_RE, "val"))
    if profile.terms:
        rules.append(
            _Rule(
                "term",
                "TERM",
                # Whole words only ("ACE" must not hit "Replace"); termWords covers
                # names inside identifiers.
                re.compile(
                    rf"(?<![A-Za-z0-9])(?:{_alternation(profile.terms, spaces=True)})"
                    r"(?![A-Za-z0-9])",
                    re.IGNORECASE,
                ),
                allowlisted=False,
            )
        )
    for kind, names, prefixes in (
        ("TABLE", profile.tables, profile.table_prefixes),
        ("FIELD", profile.fields, profile.field_prefixes),
    ):
        if names:
            rules.append(
                _Rule(
                    f"listed {kind.lower()}",
                    kind,
                    re.compile(
                        rf"(?<![{_IDENT}])(?:{_alternation(names)})(?![{_IDENT}])", re.IGNORECASE
                    ),
                    allowlisted=False,
                )
            )
        if prefixes:
            rules.append(
                _Rule(
                    f"{kind.lower()} prefix",
                    kind,
                    re.compile(
                        rf"(?<![{_IDENT}])(?:{_alternation(prefixes)})[A-Za-z0-9]+(?:_[A-Za-z0-9]+)*"
                        rf"(?![{_IDENT}])",
                        re.IGNORECASE,
                    ),
                )
            )
    if profile.term_words:
        words = _alternation(profile.term_words)
        rules.append(
            _Rule(
                "term word",
                "NAME",
                re.compile(
                    rf"(?<![{_WORD_CHARS}])[{_WORD_CHARS}]*(?:{words})[{_WORD_CHARS}]*(?![{_WORD_CHARS}])",
                    re.IGNORECASE,
                ),
            )
        )
    return rules


class TextRedactor:
    """Redacts strings with one profile and one map (one request)."""

    def __init__(self, profile: RedactionProfile | None, mapping: RedactionMap) -> None:
        self.mapping = mapping
        self._rules = _build_rules(profile)
        self._allow = frozenset(profile.allowlist) if profile else frozenset()

    @property
    def allowlist(self) -> frozenset[str]:
        return self._allow

    def redact(self, text: str) -> str:
        """Return `text` with every match replaced by a placeholder.

        Raises RedactionBlocked if the input already holds placeholder-shaped text,
        because the reply could not be restored unambiguously.
        """
        if not text:
            return text
        if looks_like_placeholder(text):
            raise RedactionBlocked(
                REASON_PLACEHOLDER_IN_INPUT,
                "the request already contains text shaped like a redaction placeholder, "
                "so the reply could not be restored safely",
            )
        # Segments of (text, is_placeholder); rules only ever touch plain segments,
        # so a later rule can never rewrite an earlier placeholder.
        segments: list[tuple[str, bool]] = [(text, False)]
        segments = self._apply(segments, self._secret_spans)
        for rule in self._rules:
            segments = self._apply(segments, self._rule_spans(rule))
        return "".join(part for part, _ in segments)

    # Span finders return (start, end, kind) for the parts of one plain segment to replace.
    @staticmethod
    def _secret_spans(text: str) -> list[tuple[int, int, str]]:
        return [(s.start, s.end, "SECRET") for s in secret_patterns.find_secrets(text)]

    def _rule_spans(self, rule: _Rule) -> Callable[[str], list[tuple[int, int, str]]]:
        def spans(text: str) -> list[tuple[int, int, str]]:
            found = []
            for match in rule.regex.finditer(text):
                value = match.group(rule.group)
                if not value:
                    continue
                if rule.allowlisted and value in self._allow:
                    continue
                if rule.kind == "USER" and value in _SHARED_HOMES:
                    continue
                start, end = match.start(rule.group), match.end(rule.group)
                if rule.measure is not None:
                    length = rule.measure(value)
                    if length <= 0:
                        continue
                    end = start + length
                found.append((start, end, rule.kind))
            return found

        return spans

    def _apply(
        self,
        segments: list[tuple[str, bool]],
        finder: Callable[[str], list[tuple[int, int, str]]],
    ) -> list[tuple[str, bool]]:
        out: list[tuple[str, bool]] = []
        for part, done in segments:
            if done or not part:
                out.append((part, done))
                continue
            position = 0
            for start, end, kind in finder(part):
                if start < position:
                    continue  # overlaps the previous replacement
                if start > position:
                    out.append((part[position:start], False))
                out.append((self.mapping.placeholder_for(kind, part[start:end]), True))
                position = end
            if position < len(part):
                out.append((part[position:], False))
        return out


# --- payload coverage -------------------------------------------------------------
#
# The request is walked by position, not by key name. Protocol fields are exempt only
# where the chat-completions format puts them (a message's `role`, a tool call's `id`,
# the top-level `model`, ...). Anywhere else, including inside tool-call arguments and
# any field this walker does not know, every key and every value is content.

#: Content part types whose text redaction can read. Every other part type blocks.
ALLOWED_PART_TYPES = frozenset({"text", "refusal"})


class _Visitor:
    """What the walker does with each kind of string it finds."""

    def text(self, value: str) -> str:  # content: message text, descriptions, JSON values
        raise NotImplementedError

    def key(self, value: str) -> str:  # a key in free-form JSON
        raise NotImplementedError

    def name(self, value: str) -> str:  # a tool, function or participant name
        raise NotImplementedError

    def secret(self, value: str | int | float) -> Any:  # a value under a secret-named key
        raise NotImplementedError

    def call_id(self, value: str) -> str:  # a tool-call id (`id`, `tool_call_id`)
        raise NotImplementedError

    def protocol(self, value: str) -> str:  # a checked protocol word (role, type, ...)
        raise NotImplementedError


class _Redacting(_Visitor):
    def __init__(self, redactor: TextRedactor) -> None:
        self.redactor = redactor
        self._call_ids: dict[str, str] = {}

    def protocol(self, value: str) -> str:
        # Already checked against a fixed set; redacting it (a profile term `user`)
        # would turn a role into a placeholder and block every request.
        return value

    def call_id(self, value: str) -> str:
        # Ids come from the local model and are echoed back by the agent, so they could
        # carry anything. They only have to match within one request (an assistant's
        # tool call and the tool result answering it), so each distinct id becomes
        # call_1, call_2, ... and nothing written into an id can leave.
        if value not in self._call_ids:
            self._call_ids[value] = f"call_{len(self._call_ids) + 1}"
        return self._call_ids[value]

    def text(self, value: str) -> str:
        return self.redactor.redact(value)

    def key(self, value: str) -> str:
        return self.redactor.redact(value)

    def name(self, value: str) -> str:
        # Names must match ^[A-Za-z0-9_-]+$ for the cloud API, so a placeholder cannot
        # stand in for them: a confidential tool name blocks instead. A name listed
        # exactly in the profile's allowlist is sent as it is.
        if value in self.redactor.allowlist:
            return value
        if self.redactor.redact(value) != value:
            raise RedactionBlocked(
                REASON_TOOL_NAME,
                "a tool, function or participant name contains a confidential name, and "
                "names cannot be replaced by placeholders; nothing was sent. If the name "
                "itself is not confidential, add it exactly to the redaction profile's "
                "allowlist (check with `scopecraft redact-preview`)",
            )
        return value

    def secret(self, value: str | int | float) -> Any:
        original = value if isinstance(value, str) else repr(value)
        if not original:
            return value
        if looks_like_placeholder(original):
            self.redactor.redact(original)  # raises the placeholder-in-input error
        return self.redactor.mapping.placeholder_for("SECRET", original)


class _Collecting(_Visitor):
    """Gathers every string the cloud would see, for the second-pass scan."""

    def __init__(self) -> None:
        self.strings: list[str] = []
        self.unreplaced_secret_values = 0

    def text(self, value: str) -> str:
        self.strings.append(value)
        return value

    key = text
    name = text
    call_id = text
    protocol = text

    def secret(self, value: str | int | float) -> Any:
        if not (isinstance(value, str) and (value == "" or is_placeholder(value))):
            self.unreplaced_secret_values += 1
        self.strings.append(str(value))
        return value


def _bad(what: str) -> RedactionBlocked:
    return RedactionBlocked(REASON_BAD_PAYLOAD, f"the request is not a valid chat request ({what})")


def _walk_free(value: Any, v: _Visitor, *, secret: bool = False) -> Any:
    """Free-form JSON: every key and value is content. Under a secret-named key, every
    string and number below it is a secret."""
    if isinstance(value, str):
        return v.secret(value) if secret else v.text(value)
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int | float):
        return v.secret(value) if secret else value
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, item in value.items():
            if not isinstance(k, str):
                raise _bad("a key is not text")
            new_key = v.key(k)
            if new_key in out:
                raise _bad("two keys became the same after redaction")
            out[new_key] = _walk_free(item, v, secret=secret or secret_patterns.is_secret_name(k))
        return out
    if isinstance(value, list):
        return [_walk_free(item, v, secret=secret) for item in value]
    raise _bad("a value is not JSON")


def _walk_known(
    obj: Any, v: _Visitor, handlers: Mapping[str, Callable[[Any, _Visitor], Any]], what: str
) -> dict[str, Any]:
    """An object with known protocol keys; unknown keys are walked as free content."""
    if not isinstance(obj, dict):
        raise _bad(f"{what} is not an object")
    out: dict[str, Any] = {}
    for k, item in obj.items():
        if not isinstance(k, str):
            raise _bad("a key is not text")
        if k in handlers:
            result = handlers[k](item, v)
            if result is not _DROP:
                out[k] = result
        else:
            new_key = v.key(k)
            if new_key in out:
                raise _bad("two keys became the same after redaction")
            out[new_key] = _walk_free(item, v, secret=secret_patterns.is_secret_name(k))
    return out


# Protocol fields are never free text: each one is checked against what the chat
# format allows, and anything else blocks. Nothing passes through them unredacted.
ROLES = frozenset({"system", "developer", "user", "assistant", "tool", "function"})
TOOL_CHOICE_WORDS = frozenset({"auto", "none", "required"})
FUNCTION_CALL_WORDS = frozenset({"auto", "none"})
#: Returned by a handler to leave the field out of the redacted request.
_DROP = object()


def _one_of(allowed: frozenset[str], what: str) -> Callable[[Any, _Visitor], Any]:
    def check(value: Any, v: _Visitor) -> Any:
        if not isinstance(value, str) or value not in allowed:
            raise _bad(f"{what} is not one of: {', '.join(sorted(allowed))}")
        return v.protocol(value)  # never redacted; seen by the second pass

    return check


_role = _one_of(ROLES, "a message role")
_function_type = _one_of(frozenset({"function"}), "a tool type")


def _call_id(value: Any, v: _Visitor) -> Any:
    if not isinstance(value, str) or not value:
        raise _bad("a tool call id is not text")
    return v.call_id(value)


def _index(value: Any, _v: _Visitor) -> Any:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _bad("a tool call index is not a number")
    return value


def _flag(value: Any, _v: _Visitor) -> Any:
    if value is not None and not isinstance(value, bool):
        raise _bad("a flag is not true or false")
    return value


def _drop(_value: Any, _v: _Visitor) -> Any:
    """The request's `model`: the proxy chooses the cloud model (M6), so it is not sent."""
    return _DROP


def _name(value: Any, v: _Visitor) -> Any:
    if not isinstance(value, str):
        raise _bad("a name is not text")
    return v.name(value)


def _text_or_none(value: Any, v: _Visitor) -> Any:
    if value is None:
        return None
    if not isinstance(value, str):
        raise _bad("a text field is not text")
    return v.text(value)


def _arguments(value: Any, v: _Visitor) -> Any:
    """Tool-call arguments are a JSON string: walk it as free JSON and keep it JSON."""
    if not isinstance(value, str):
        return _walk_free(value, v)
    try:
        parsed = json.loads(value)
    except (json.JSONDecodeError, RecursionError):
        return v.text(value)
    if not isinstance(parsed, dict | list):
        return v.text(value)
    return json.dumps(_walk_free(parsed, v), ensure_ascii=False)


def _function_call(value: Any, v: _Visitor) -> Any:
    return _walk_known(value, v, {"name": _name, "arguments": _arguments}, "a function call")


def _tool_call(value: Any, v: _Visitor) -> Any:
    handlers = {"id": _call_id, "type": _function_type, "index": _index, "function": _function_call}
    return _walk_known(value, v, handlers, "a tool call")


def _located(exc: RedactionBlocked, what: str, index: int, item: Any) -> RedactionBlocked:
    """Say where placeholder-shaped text was found: list position and message role.

    Only the position and a role from the fixed set are added, never text. Without
    it the user cannot tell which part of a request holds the text (M6: it was the
    AGENTS.md example placeholders in OpenCode's system prompt).
    """
    if exc.reason != REASON_PLACEHOLDER_IN_INPUT or exc.located:
        return exc
    role = item.get("role") if isinstance(item, dict) else None
    where = f"{what}[{index}]" + (f", role {role}" if role in ROLES else "")
    located = RedactionBlocked(
        exc.reason,
        f"{exc} (found in {where}: for example a pasted redacted payload, or a file or "
        "instruction that shows placeholder examples; remove that text and try again)",
    )
    located.located = True
    return located


def _list_of(
    item: Callable[[Any, _Visitor], Any], what: str, *, locate: bool = False
) -> Callable[[Any, _Visitor], Any]:
    def walk(value: Any, v: _Visitor) -> Any:
        if value is None:
            return None
        if not isinstance(value, list):
            raise _bad(f"{what} is not a list")
        out = []
        for index, x in enumerate(value):
            try:
                out.append(item(x, v))
            except RedactionBlocked as exc:
                if not locate:
                    raise
                raise _located(exc, what, index, x) from None
        return out

    return walk


def _content_part(value: Any, v: _Visitor) -> Any:
    if not isinstance(value, dict):
        raise _bad("a content part is not an object")
    kind = value.get("type")
    if kind not in ALLOWED_PART_TYPES:
        shown = kind if isinstance(kind, str) and kind.replace("_", "").isalnum() else "unknown"
        raise RedactionBlocked(
            REASON_UNSUPPORTED_CONTENT,
            f"the request contains a '{shown[:40]}' part; redaction can read only text, so "
            "images, audio, video and files cannot go to the cloud",
        )
    return _walk_known(
        value,
        v,
        {
            "type": _one_of(ALLOWED_PART_TYPES, "a content part type"),
            "text": _text_or_none,
            "refusal": _text_or_none,
        },
        "a content part",
    )


def _content(value: Any, v: _Visitor) -> Any:
    if value is None or isinstance(value, str):
        return _text_or_none(value, v)
    if isinstance(value, list):
        return [_content_part(part, v) for part in value]
    raise _bad("message content is neither text nor a list of parts")


def _message(value: Any, v: _Visitor) -> Any:
    handlers = {
        "role": _role,
        "content": _content,
        "name": _name,
        "tool_call_id": _call_id,
        "tool_calls": _list_of(_tool_call, "tool_calls"),
        "function_call": _function_call,
        "refusal": _text_or_none,
    }
    return _walk_known(value, v, handlers, "a message")


#: JSON Schema keywords that hold actual values rather than describe them.
SCHEMA_VALUE_KEYS = frozenset({"default", "examples", "enum", "const"})


def _walk_schema(value: Any, v: _Visitor, *, secret_property: bool = False) -> Any:
    """A tool's JSON Schema (`parameters`).

    A schema describes values, so a property named `password` keeps its `type`,
    `minLength` and `description` readable (they are redacted as ordinary content).
    Only the keywords that hold values (`default`, `examples`, `enum`, `const`) are
    secrets under a secret-named property.
    """
    if isinstance(value, list):
        return [_walk_schema(item, v, secret_property=secret_property) for item in value]
    if not isinstance(value, dict):
        return _walk_free(value, v)
    out: dict[str, Any] = {}
    for k, item in value.items():
        if not isinstance(k, str):
            raise _bad("a key is not text")
        new_key = v.key(k)
        if new_key in out:
            raise _bad("two keys became the same after redaction")
        if k in SCHEMA_VALUE_KEYS:
            out[new_key] = _walk_free(item, v, secret=secret_property)
        elif k in ("properties", "patternProperties", "$defs", "definitions") and isinstance(
            item, dict
        ):
            props: dict[str, Any] = {}
            for name, sub in item.items():
                if not isinstance(name, str):
                    raise _bad("a key is not text")
                new_name = v.key(name)
                if new_name in props:
                    raise _bad("two keys became the same after redaction")
                props[new_name] = _walk_schema(
                    sub, v, secret_property=secret_patterns.is_secret_name(name)
                )
            out[new_key] = props
        else:
            out[new_key] = _walk_schema(item, v, secret_property=secret_property)
    return out


def _function_def(value: Any, v: _Visitor) -> Any:
    handlers = {
        "name": _name,
        "description": _text_or_none,
        "parameters": lambda x, vis: _walk_schema(x, vis),
        "strict": _flag,
    }
    return _walk_known(value, v, handlers, "a function definition")


def _tool(value: Any, v: _Visitor) -> Any:
    """Only `function` tools are understood; any other tool type blocks (fail closed:
    the walker would not know which of its fields are names)."""
    if not isinstance(value, dict):
        raise _bad("a tool is not an object")
    if value.get("type", "function") != "function":
        kind = value.get("type")
        shown = kind if isinstance(kind, str) and kind.replace("_", "").isalnum() else "unknown"
        raise RedactionBlocked(
            REASON_UNSUPPORTED_CONTENT,
            f"the request offers a '{shown[:40]}' tool; only function tools can be redacted",
        )
    return _walk_known(value, v, {"type": _function_type, "function": _function_def}, "a tool")


def _tool_choice(value: Any, v: _Visitor) -> Any:
    if value is None:
        return value
    if isinstance(value, str):
        return _one_of(TOOL_CHOICE_WORDS, "tool_choice")(value, v)
    if isinstance(value, dict) and value.get("type", "function") != "function":
        raise RedactionBlocked(
            REASON_UNSUPPORTED_CONTENT, "tool_choice names a tool type other than function"
        )
    return _walk_known(
        value,
        v,
        {
            "type": _function_type,
            "function": lambda f, vis: _walk_known(f, vis, {"name": _name}, "a function"),
        },
        "tool_choice",
    )


_BODY_HANDLERS: dict[str, Callable[[Any, _Visitor], Any]] = {
    "model": _drop,
    "messages": _list_of(_message, "messages", locate=True),
    "tools": _list_of(_tool, "tools", locate=True),
    "functions": _list_of(_function_def, "functions", locate=True),
    "tool_choice": _tool_choice,
    "function_call": lambda x, vis: (
        _one_of(FUNCTION_CALL_WORDS, "function_call")(x, vis)
        if isinstance(x, str)
        else _walk_known(x, vis, {"name": _name}, "function_call")
    ),
}


def _walk_body(body: Any, v: _Visitor) -> dict[str, Any]:
    if not isinstance(body, dict) or not isinstance(body.get("messages"), list):
        raise _bad("no message list")
    return _walk_known(body, v, _BODY_HANDLERS, "the request")


def redact_payload(
    body: Any, profile: RedactionProfile | None, mapping: RedactionMap
) -> dict[str, Any]:
    """Redact a chat request body into a new object (`body` is not changed).

    Raises RedactionBlocked on any problem, including a secret-like string that
    survived redaction (second pass).
    """
    result = _walk_body(body, _Redacting(TextRedactor(profile, mapping)))
    check_second_pass(result)
    return result


def check_second_pass(payload: dict[str, Any]) -> None:
    """Block if anything secret-like is left in any string the cloud would see.

    Walks the payload the same way as the first pass and scans each string
    separately: every key and value, including the protocol words (checked against
    fixed sets) and the renumbered tool-call ids. A value under a secret-named key
    that is not a placeholder also blocks.
    """
    collector = _Collecting()
    _walk_body(payload, collector)
    kinds = {
        kind
        for text in collector.strings
        for kind in secret_patterns.second_pass(text, is_placeholder)
    }
    if collector.unreplaced_secret_values:
        kinds.add("value under a secret-named key")
    if kinds:
        raise RedactionBlocked(
            REASON_LEAK_SCAN,
            "secret-like text survived redaction ("
            + ", ".join(sorted(kinds))
            + "); nothing was sent",
        )


# --- cloud entry point ------------------------------------------------------------


@dataclass
class RedactionResult:
    """A redacted request and what is needed to restore its reply."""

    payload: dict[str, Any]
    # Only the placeholders this request sent, including its secrets; memory only.
    mapping: RedactionMap
    counts: dict[str, int] = field(default_factory=dict)  # distinct placeholders per kind
    # The profile this request was redacted with (None: built-in rules only). The proxy
    # judges this one, not another read of the file (M9 security review, finding 1).
    profile: RedactionProfile | None = None


def placeholder_counts(payload: Any) -> dict[str, int]:
    """Distinct placeholders per kind in `payload` (numbers only, safe to log)."""
    seen = set(PLACEHOLDER_RE.findall(json.dumps(payload, ensure_ascii=False)))
    counts: dict[str, int] = {}
    for kind, _number in seen:
        counts[kind] = counts.get(kind, 0) + 1
    return counts


def profile_for(effective: EffectiveConfig) -> RedactionProfile | None:
    """The project's profile; None (secrets and built-in rules only) is allowed only
    when a non-confidential project has no profile file. Raises RedactionBlocked."""
    try:
        return load_profile(effective.redaction_profile)
    except ProfileError as exc:
        missing = not effective.redaction_profile.exists()
        if missing and not effective.is_confidential:
            return None
        raise RedactionBlocked(REASON_PROFILE, str(exc)) from None


def redact_for_cloud(
    body: Any, effective: EffectiveConfig, *, lock_timeout: float | None = None
) -> RedactionResult:
    """Redact a chat request for the cloud. Fails closed: any error raises RedactionBlocked.

    The project must be identified (its map lives in the project). Confidential
    projects need a valid profile; a non-confidential project with no profile file
    still gets secrets, hosts, emails and the other built-in rules redacted.
    `lock_timeout` bounds the wait for the project's map lock.
    """
    try:
        if not effective.project.identified or effective.redaction_map is None:
            raise RedactionBlocked(
                REASON_NO_PROJECT, "the request's project is not identified; nothing was sent"
            )
        profile = profile_for(effective)
        # Everything that can fail runs inside the block, so the map is saved only
        # when the whole request was redacted.
        root = effective.project.root
        if root is None:  # an identified project always has one; never skip the check
            raise RedactionBlocked(
                REASON_NO_PROJECT, "the request's project has no folder; nothing was sent"
            )
        with open_map(
            effective.redaction_map, inside=allowed_map_folder(root), timeout=lock_timeout
        ) as mapping:
            payload = redact_payload(body, profile, mapping)
            sent = {
                m.group(0) for m in PLACEHOLDER_RE.finditer(json.dumps(payload, ensure_ascii=False))
            }
            # The reply may restore only what this request sent.
            result = RedactionResult(
                payload, mapping.restricted_to(sent), placeholder_counts(payload), profile
            )
        return result
    except RedactionBlocked:
        raise
    except MapOutsideProjectError as exc:
        raise RedactionBlocked(REASON_MAP_OUTSIDE_PROJECT, str(exc)) from None
    except MappingError as exc:
        raise RedactionBlocked(REASON_MAP, str(exc)) from None
    except Exception as exc:  # fail closed on anything unexpected
        raise RedactionBlocked(
            REASON_INTERNAL, f"redaction failed ({exc.__class__.__name__}); nothing was sent"
        ) from None


@dataclass
class Preview:
    """What `scopecraft redact-preview` shows: the redacted text and where it came from."""

    text: str
    counts: dict[str, int]
    notes: list[str]


def preview_text(text: str, effective: EffectiveConfig) -> Preview:
    """Redact `text` as a cloud call from this project would, without saving anything.

    The project's map is read (so placeholders match what the proxy would send) but
    never written. Outside a project an empty map is used. The same profile rules as
    `redact_for_cloud` apply. Raises RedactionBlocked, as a cloud call would block.
    """
    notes: list[str] = []
    try:
        profile = profile_for(effective)
        if profile is None:
            notes.append(
                f"no profile at {effective.redaction_profile}: only secrets and the built-in "
                "rules were applied (allowed because the project is not confidential)"
            )
        else:
            notes.append(f"profile: {effective.redaction_profile}")
        if effective.project.identified and effective.redaction_map is not None:
            mapping = read_map(effective.redaction_map)
            notes.append(f"map: {effective.redaction_map} (read only, not changed)")
        else:
            mapping = RedactionMap()
            notes.append(
                "not in an identified scopecraft project: placeholders numbered from 1 "
                "(cloud calls from an unidentified project are blocked anyway)"
            )
        payload = redact_payload(
            {"messages": [{"role": "user", "content": text}]}, profile, mapping
        )
        redacted = payload["messages"][0]["content"]
        if not isinstance(redacted, str):
            raise RedactionBlocked(REASON_INTERNAL, "redaction produced no text")
        return Preview(redacted, placeholder_counts(redacted), notes)
    except RedactionBlocked:
        raise
    except MappingError as exc:
        raise RedactionBlocked(REASON_MAP, str(exc)) from None
    except Exception as exc:
        raise RedactionBlocked(
            REASON_INTERNAL, f"redaction failed ({exc.__class__.__name__})"
        ) from None


# --- restore -----------------------------------------------------------------------


def unknown_marker(kind: str, number: str) -> str:
    """What an unknown placeholder becomes in a restored reply.

    Not placeholder-shaped on purpose: when the agent sends the reply back as history,
    it must not trip the placeholder-in-input block and stop the conversation from
    using the cloud. Still clearly not code, so it is noticed.
    """
    return f"[unknown: {kind}_{number}]"


def restore_text(
    text: str, mapping: RedactionMap, *, json_escape: bool = False, unknown: list[str] | None = None
) -> str:
    """Replace every placeholder in `text`: known ones with their original, unknown ones
    (not sent by this request) with `[unknown: KIND_n]`.

    `json_escape` is for text inside a JSON string (streamed tool-call arguments):
    originals are escaped so the arguments stay valid JSON. Unknown placeholders are
    appended to `unknown`.
    """

    def value_for(kind: str, number: str) -> str:
        placeholder = make_placeholder(kind, int(number))
        original = mapping.original_for(placeholder)
        if original is None:
            if unknown is not None:
                unknown.append(placeholder)
            return unknown_marker(kind, number)
        return json.dumps(original, ensure_ascii=False)[1:-1] if json_escape else original

    if json_escape:
        # Inside a JSON string a model may write `\u003cTABLE_1\u003e` for `<TABLE_1>`.
        # The regex only matches after an even number of backslashes (kept as they are):
        # `C:\\u003c...` is a literal backslash followed by the text "u003c".
        text = ESCAPED_PLACEHOLDER_RE.sub(
            lambda m: m.group("bs") + value_for(m.group("kind"), m.group("num")), text
        )
    return PLACEHOLDER_RE.sub(lambda m: value_for(m.group(1), m.group(2)), text)


def _restore_arguments(text: str, mapping: RedactionMap, unknown: list[str]) -> str:
    """Whole tool-call arguments: parse, restore every key and value, re-encode.

    Parsing first also restores a placeholder the model wrote with JSON escapes
    (`\\u003cTABLE_1\\u003e`). Text that is not JSON is restored JSON-escaped.
    """
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, RecursionError):
        return restore_text(text, mapping, json_escape=True, unknown=unknown)
    if not isinstance(parsed, dict | list):
        return restore_text(text, mapping, json_escape=True, unknown=unknown)
    return json.dumps(restore_value(parsed, mapping, unknown), ensure_ascii=False)


def restore_value(
    value: Any, mapping: RedactionMap, unknown: list[str], key: str | None = None
) -> Any:
    """Restore placeholders in every string and key of a JSON value.

    A string under the key `arguments` is treated as tool-call arguments (JSON text).
    """
    if isinstance(value, str):
        if key == "arguments":
            return _restore_arguments(value, mapping, unknown)
        return restore_text(value, mapping, unknown=unknown)
    if isinstance(value, dict):
        return {
            restore_text(k, mapping, unknown=unknown): restore_value(v, mapping, unknown, k)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [restore_value(item, mapping, unknown, key) for item in value]
    return value


def restore_response(body: Any, mapping: RedactionMap) -> tuple[Any, list[str]]:
    """Restore a whole (non-streamed) cloud reply. Returns (reply, unknown placeholders)."""
    unknown: list[str] = []
    return restore_value(body, mapping, unknown), unknown
