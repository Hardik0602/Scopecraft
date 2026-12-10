"""Secret and credential patterns, shared by config validation and redaction.

One list serves three users:

* `config.models.find_literal_secrets` asks "does this config value look like a key?"
  (`CREDENTIAL_SHAPES` and `looks_like_generic_token`).
* The redaction engine's first pass asks "which spans of this text are secret?"
  (`find_secrets`), and replaces each span with a `<SECRET_n>` placeholder.
* The second pass asks "did anything secret-like survive?" (`second_pass`), and the
  engine blocks the cloud call if it did.

Nothing here ever returns a secret value in a message: hits carry a kind and offsets,
and callers report kinds only.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class SecretPattern:
    """One secret shape.

    The secret is the text of the named groups `val`, `val2`, ... when the pattern
    has any, otherwise the whole match (so context such as `password =` is kept and
    only the value is replaced). `detect_only` patterns are never replaced by the
    first pass; they exist so the second pass blocks what the first could not cut out
    cleanly (for example a private key block with no END line).
    """

    kind: str
    regex: re.Pattern[str]
    detect_only: bool = False
    # A match for which this returns True is not a secret (e.g. `password = null`).
    skip: Callable[[re.Match[str]], bool] | None = None

    def value_groups(self) -> list[str]:
        return sorted(name for name in self.regex.groupindex if name.startswith("val"))


@dataclass(frozen=True, order=True)
class SecretSpan:
    """A secret found in a text: `text[start:end]` is the secret, `kind` names its shape."""

    start: int
    end: int
    kind: str


_Q = r"""['"]"""  # an opening or closing quote

# Known API key and credential shapes. A match anywhere in a value marks it as a key.
CREDENTIAL_SHAPES: tuple[SecretPattern, ...] = (
    SecretPattern("API key (gsk_ prefix)", re.compile(r"gsk_[A-Za-z0-9]{20,}")),
    SecretPattern("NVIDIA API key", re.compile(r"nvapi-[A-Za-z0-9_-]{20,}")),
    SecretPattern("OpenAI-style API key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")),
    SecretPattern("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}")),
    SecretPattern("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    SecretPattern("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    SecretPattern(
        "bearer token",
        re.compile(r"\bBearer\s+(?P<val>[A-Za-z0-9._~+/=\-]{8,})", re.IGNORECASE),
    ),
    SecretPattern(
        "private key",
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----.*?"
            r"-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----",
            re.DOTALL,
        ),
    ),
    # A BEGIN line on its own: the block above did not match (no END), so block the call.
    SecretPattern(
        "private key",
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----"),
        detect_only=True,
    ),
)

# Names whose quoted value is a secret: `password = "..."`, `"api_key": "..."`,
# `client_secret: '...'`. A prefix is allowed (`client_secret`, `svcPassword`).
CREDENTIAL_NAME_PATTERN = (
    r"(?:[A-Za-z0-9_$]*(?:password|passwd|passphrase|pwd|secret|secret[_-]?key|token"
    r"|api[_-]?key|access[_-]?key|private[_-]?key|credentials?|hmac|signature|auth)"
    # `pw` and `pass` only as a whole name or after `_` (`db_pass`), never inside a
    # word such as `bypass` or `compass`.
    r"|(?:[A-Za-z0-9$]*_)?(?:pw|pass))"
)
_CREDENTIAL_NAME_RE = re.compile(rf"^{CREDENTIAL_NAME_PATTERN}$", re.IGNORECASE)

# Values after a secret name that are references, not secrets: ${...} (incl. GitHub's
# ${{ secrets.X }}), $VAR and %VAR% in upper case, and &lt; (docs markup). A reference
# must be the WHOLE value: `$UPER!pass` and `%ADMIN%2024` only start like one and stay
# secret, as do `$ecret123` and `%Pa55word`. Case-sensitive on purpose (`(?-i:...)`):
# the patterns using it ignore case.
_REFERENCE = r"(?:\$\{\{[^}\r\n]*\}\}|\$\{[^}\r\n]*\}|\$[A-Z_][A-Z0-9_]*|%[A-Z_][A-Z0-9_]*%)"


def _not_a_reference(end: str) -> str:
    """Negative lookahead: the value is not a reference followed by `end`."""
    return rf"(?-i:(?!{_REFERENCE}{end}|&lt;))"


# What may follow a whole-value reference: at the end of a line (.env style), or
# inline: whitespace, a separator, a quote or a closing bracket.
_NOT_A_REFERENCE_LINE = _not_a_reference(r"[ \t]*;?[ \t]*\r?$")
_NOT_A_REFERENCE = _not_a_reference(r"(?=[\s;,'\"`)}\]]|$)")
_LITERAL_VALUE_RE = re.compile(
    r"(?:null|none|nil|true|false|undefined|str|int|bool|string|number|this|new)",
    re.IGNORECASE,
)
# A value that is code: an identifier path followed by a call, index or generic.
_CODE_VALUE_RE = re.compile(r"[A-Za-z_$][\w$.]*\s*[(\[]")

# Secrets recognised by their context in code rather than by their own shape.
CONTEXT_PATTERNS: tuple[SecretPattern, ...] = (
    SecretPattern(
        "secret assignment",
        re.compile(
            rf"\b{CREDENTIAL_NAME_PATTERN}\b{_Q}?\s*[:=]\s*(?P<q>{_Q})(?P<val>[^'\"\r\n]{{1,500}})(?P=q)",
            re.IGNORECASE,
        ),
    ),
    # .env / ini lines: `DB_PASSWORD=...` or `export API_KEY=...` at the start of a line.
    # The value runs to the end of the line, so punctuation inside a password
    # (`p@ss;w0rd(1)`, `abc,def`) cannot cut it short. For a lower-case name (a code
    # variable) a value that is code (`getToken()`, `os.environ[...]`) is skipped.
    SecretPattern(
        "secret assignment",
        re.compile(
            rf"^[ \t]*(?:export[ \t]+)?(?P<name>{CREDENTIAL_NAME_PATTERN})[ \t]*=(?![=>])[ \t]*"
            rf"{_NOT_A_REFERENCE_LINE}"
            # \r? so Windows line endings (CRLF) still end the line.
            r"(?P<val>[^\s'\"`](?:[^\r\n]*[^\s;])?)[ \t]*;?[ \t]*\r?$",
            re.IGNORECASE | re.MULTILINE,
        ),
        skip=lambda m: (
            (not m.group("name").isupper() and _CODE_VALUE_RE.match(m.group("val")) is not None)
            or _LITERAL_VALUE_RE.fullmatch(m.group("val")) is not None
        ),
    ),
    # Unquoted anywhere else: YAML `password: ...`, `aws_secret_access_key = ...`,
    # `token=abc` inline. The value runs to whitespace or punctuation. Not taken: a
    # comparison (`==`), a call, index or type (`getToken()`, `os.environ[...]`,
    # `Optional[str]`), a quote (the quoted pattern above), a `$VAR`, `${VAR}` or
    # `%VAR%` reference, or a literal such as null/true/str. This may also replace a
    # plain word after `password:` in prose, which is the accepted trade-off.
    SecretPattern(
        "secret assignment",
        re.compile(
            rf"\b{CREDENTIAL_NAME_PATTERN}\b{_Q}?[ \t]*[:=](?![=>])[ \t]*"
            rf"(?![\s'\"`]){_NOT_A_REFERENCE}"
            r"(?P<val>[^\s'\"`,;(){}\[\]<>]++)(?![(\[])",
            re.IGNORECASE,
        ),
        skip=lambda m: _LITERAL_VALUE_RE.fullmatch(m.group("val")) is not None,
    ),
    SecretPattern(
        "basic auth",
        re.compile(
            rf"setBasicAuth\(\s*(?P<q1>{_Q})(?P<val>[^'\"\r\n]{{1,200}})(?P=q1)\s*,"
            rf"\s*(?P<q2>{_Q})(?P<val2>[^'\"\r\n]{{1,500}})(?P=q2)"
        ),
    ),
    # The password argument is secret whatever the user argument is (`this.user`).
    SecretPattern(
        "basic auth",
        re.compile(
            rf"setBasicAuth\(\s*[^,()\r\n]{{1,200}}?,\s*(?P<q>{_Q})(?P<val>[^'\"\r\n]{{1,500}})(?P=q)"
        ),
    ),
    # A base64 credential concatenated after the word: `'Basic ' + 'RkFLRTpGQUtF'`.
    SecretPattern(
        "basic credentials",
        re.compile(
            rf"\bBasic\s*{_Q}\s*\+\s*(?P<q>{_Q})(?P<val>[A-Za-z0-9+/=]{{4,}})(?P=q)",
            re.IGNORECASE,
        ),
    ),
    # Credentials in a URL: `https://user:password@host/`. The user and password are
    # one secret; the host is redacted by the host rules. Runs before the email rule,
    # which would otherwise read `password@host` as an address.
    SecretPattern(
        "url credentials",
        re.compile(
            # The password runs to the LAST `@` before the host, so an unencoded `/`
            # or `@` inside it cannot cut it short. `host:8080/path` (a port) is not a
            # user and password.
            r"\b[a-z][a-z0-9+.\-]*://"
            r"(?P<val>[^\s/@'\"<>:]{1,200}:(?![0-9]+(?:[/?#\s]|$))[^\s'\"<>]{0,500}?)"
            r"@(?=[A-Za-z0-9.\-]+(?:[:/?#\s'\"<>)\]]|$))",
            re.IGNORECASE,
        ),
    ),
    SecretPattern(
        "auth header",
        re.compile(
            rf"{_Q}(?:authorization|proxy-authorization|x-api-key|api-key|x-auth-token)"
            rf"{_Q}\s*[,:]\s*(?P<q>{_Q})(?P<val>[^'\"\r\n]{{1,500}})(?P=q)",
            re.IGNORECASE,
        ),
    ),
    SecretPattern(
        "basic credentials",
        # Base64 after "Basic"; the lookahead needs a digit or +/= so prose such as
        # "Basic authentication" is not taken for a credential.
        re.compile(r"\bBasic\s+(?P<val>(?=[A-Za-z0-9+/=]*[0-9+/=])[A-Za-z0-9+/=]{8,})"),
    ),
)

# A long mixed-case alphanumeric run with digits: the shape of most opaque keys.
# '/' is left out on purpose so file paths (e.g. /private/var/.../T/x) never match.
_GENERIC_TOKEN_RE = re.compile(r"^[A-Za-z0-9_\-+=]{32,}$")
_GENERIC_TOKEN_IN_TEXT_RE = re.compile(
    r"(?<![A-Za-z0-9_\-+=/])[A-Za-z0-9_\-+=]{32,}(?![A-Za-z0-9_\-+=/])"
)

GENERIC_KIND = "opaque token"

#: Every pattern, in the order the first pass applies them.
ALL_PATTERNS: tuple[SecretPattern, ...] = CREDENTIAL_SHAPES + CONTEXT_PATTERNS


def looks_like_generic_token(value: str) -> bool:
    """True for a 32+ char run of key characters with upper, lower case and a digit."""
    return (
        _GENERIC_TOKEN_RE.match(value) is not None
        and any(c.isupper() for c in value)
        and any(c.islower() for c in value)
        and any(c.isdigit() for c in value)
    )


def is_secret_name(name: str) -> bool:
    """True when a field or key name says its value is a secret (`password`, `apiKey`)."""
    return _CREDENTIAL_NAME_RE.match(name) is not None


def credential_kind(value: str) -> str | None:
    """The kind of the first credential shape found in `value`, or None.

    Used for config values, where a match anywhere in the value is enough.
    """
    for pattern in CREDENTIAL_SHAPES:
        if pattern.regex.search(value):
            return pattern.kind
    return None


def _specific_spans(text: str, *, include_detect_only: bool) -> Iterable[SecretSpan]:
    """Spans of the named secret shapes (keys, assignments, headers, PEM blocks)."""
    for pattern in ALL_PATTERNS:
        if pattern.detect_only and not include_detect_only:
            continue
        groups = pattern.value_groups()
        for match in pattern.regex.finditer(text):
            if pattern.skip is not None and pattern.skip(match):
                continue
            if groups:
                for group in groups:
                    if match.group(group):
                        yield SecretSpan(match.start(group), match.end(group), pattern.kind)
            else:
                yield SecretSpan(match.start(), match.end(), pattern.kind)


def _generic_spans(text: str) -> Iterable[SecretSpan]:
    """Spans of long opaque tokens that match no named shape."""
    for match in _GENERIC_TOKEN_IN_TEXT_RE.finditer(text):
        token = match.group(0)
        if looks_like_generic_token(token):
            yield SecretSpan(match.start(), match.end(), GENERIC_KIND)
    for match in _HEX_OR_LOWER_TOKEN_RE.finditer(text):
        token = match.group(0)
        if _is_hex_or_lower_secret(token):
            yield SecretSpan(match.start(), match.end(), GENERIC_KIND)
    for match in _PREFIXED_HEX_RE.finditer(text):
        yield SecretSpan(match.start("val"), match.end("val"), GENERIC_KIND)


# Keys that are a single case: 40+ hex characters (HMAC, SHA keys), also after a
# prefix such as `secret_` or `key-`, or 32+ letters and digits mixed in one case
# (lower or upper). A 32-character hex value is a ServiceNow sys_id (its own rule,
# `detect.sysIds`), so it is not taken here.
_HEX_OR_LOWER_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_\-+=/])[A-Za-z0-9]{32,}(?![A-Za-z0-9_\-+=/])")
_HEX_RE = re.compile(r"[0-9a-fA-F]+")
_PREFIXED_HEX_RE = re.compile(r"[_\-](?P<val>[0-9a-fA-F]{40,})(?![0-9A-Za-z])")


def _is_hex_or_lower_secret(token: str) -> bool:
    if _HEX_RE.fullmatch(token):
        return len(token) >= 40
    one_case = token.islower() or token.isupper()
    has_digit = any(c.isdigit() for c in token)
    has_letter = any(c.isalpha() for c in token)
    return one_case and has_digit and has_letter


def _spans(text: str, *, include_detect_only: bool) -> list[SecretSpan]:
    """Named shapes first; a generic token is added only where no named shape matched.

    So `CLOUD_API_KEY=gsk_...` replaces the key and keeps the variable name, instead
    of the generic rule swallowing the whole line.
    """
    specific = _non_overlapping(_specific_spans(text, include_detect_only=include_detect_only))
    generic = [
        g
        for g in _generic_spans(text)
        if all(g.end <= s.start or g.start >= s.end for s in specific)
    ]
    return _non_overlapping([*specific, *generic])


def _non_overlapping(spans: Iterable[SecretSpan]) -> list[SecretSpan]:
    """Keep spans in text order; on overlap the earlier (then longer) span wins."""
    kept: list[SecretSpan] = []
    for span in sorted(spans, key=lambda s: (s.start, -(s.end - s.start))):
        if span.end <= span.start:
            continue
        if kept and span.start < kept[-1].end:
            continue
        kept.append(span)
    return kept


def find_secrets(text: str) -> list[SecretSpan]:
    """Secret spans to replace in `text`, sorted and non-overlapping."""
    return _spans(text, include_detect_only=False)


def second_pass(text: str, is_placeholder: Callable[[str], bool]) -> list[str]:
    """Kinds of secret-like text that survived redaction (empty list = clean).

    A hit whose secret part is exactly a placeholder (`password = "<SECRET_1>"`) is
    the first pass's own output and does not count. Only kinds are returned, never
    the text, so the result is safe to print and log.
    """
    survivors = (
        span
        for span in _spans(text, include_detect_only=True)
        if not is_placeholder(text[span.start : span.end])
    )
    return sorted({span.kind for span in _non_overlapping(survivors)})
