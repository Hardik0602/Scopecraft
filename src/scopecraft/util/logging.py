"""Metadata-only event logger for the proxy (guide §7.3).

Logs must never hold prompts, replies, tool arguments, redaction maps, keys or
file paths. Instead of trusting every caller, this logger only accepts a fixed
set of fields, and each field only accepts values of a fixed shape:

* codes (event, route, cloud, reason, error, endpoint) come from fixed
  vocabularies below;
* the project id must look like a project id (`scopecraft init` ids);
* counts and timings must be integers; flags must be booleans.

Anything else is replaced by `<dropped>` (and an unknown field name is logged
as `dropped_fields=<n>`), so a mistake in a caller loses detail but can never
write content into the log. The logger never raises: a logging problem must not
break a request.

Lines look like::

    2026-11-25T10:00:00Z event=request project=acme-widgets route=local cloud=blocked
    reason=allow_cloud_false endpoint=chat stream=true status=200 latency_ms=812
"""

from __future__ import annotations

import contextlib
import logging
import re
import sys
from collections.abc import Callable, Mapping
from typing import TextIO

from scopecraft.util.timeutil import iso_utc, utc_now

LOGGER_NAME = "scopecraft"
DROPPED = "<dropped>"

# Same shape as `projectId` in project.json (config/models.py).
_PROJECT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,63}$")

#: Allowed values for each code field. Extend these when a new code is needed.
VOCABULARY: Mapping[str, frozenset[str]] = {
    "event": frozenset(
        {
            "request",
            "proxy_start",
            "proxy_stop",
            "upstream_error",
            "rejected",
            "stream_error",
            "cloud_call",
            # the proxy loaded (and maybe swapped) a local model in LM Studio (M10b)
            "model_load",
        }
    ),
    # which routing rule chose the cloud (or would have; guide 7.4)
    "trigger": frozenset(
        {"user_request", "local_error", "context_overflow", "complex_architecture"}
    ),
    # the user's answer for one cloud payload (proxy/approval.py)
    "approval": frozenset({"approved", "denied", "timeout", "error", "skipped_by_config"}),
    # "proxy": the proxy answered by itself (`/sc-models`, D23); no model was asked
    "route": frozenset({"local", "cloud", "none", "proxy"}),
    # which local model a local request used (D23)
    "local_model": frozenset({"main", "second"}),
    # local.backgroundRequest on a background request (D24): set on it, dropped after the
    # model refused it (sent again without), or skipped (that model refused it before)
    "background_fields": frozenset({"set", "dropped", "skipped"}),
    "cloud": frozenset({"allowed", "blocked"}),
    "reason": frozenset(
        {
            # why cloud is blocked for a request
            "cloud_disabled",
            "no_project_id",
            "invalid_project_id",
            "unknown_project",
            "registry_unusable",
            "project_missing",
            "project_invalid",
            "project_id_mismatch",
            "allow_cloud_false",
            "no_allowed_model",
            "cloud_no_key",
            "trigger_disabled",
            "settings_weakened",
            # redaction blocks (redaction/engine.py REASONS)
            "redaction_no_project",
            "redaction_profile_error",
            "redaction_map_error",
            "redaction_placeholder_in_input",
            "redaction_secret_survived",
            "redaction_bad_payload",
            "redaction_unsupported_content",
            "redaction_tool_name",
            "redaction_internal_error",
            "redaction_map_not_ignored",
            "redaction_map_outside_project",
            # a cloud reply that cannot be passed on (proxy/cloud.py)
            "cloud_reply_unknown_placeholder",
            # cloud limits (proxy/limits.py)
            "too_large_minute",
            "day_limit",
            "limit_wait_timeout",
            # approval outcomes that stop a cloud request
            "approval_denied",
            "approval_timeout",
            "approval_error",
            # why a request was rejected before any routing
            "bad_origin",
            "bad_content_type",
            "bad_token",
            "bad_host",
            "bad_body",
            "not_found",
            # the chat picked the second local model, but none is set (D23)
            "no_second_model",
        }
    ),
    "error": frozenset(
        {
            "unreachable",
            "timeout",
            "upstream_status",
            "upstream_body",
            "stream_broken",
            "internal",
            # LM Studio refused to load a model; its native API is missing (M10b)
            "model_load_failed",
            "load_api_missing",
            "cloud_no_key",
            "cloud_no_model",
            "cloud_key_rejected",
            "cloud_client_blocked",
            "cloud_rate_limited",
            "cloud_empty",
            "cloud_too_large",
        }
    ),
    "endpoint": frozenset({"chat", "models", "health", "approve", "cloud_status", "other"}),
}

_INT_FIELDS = frozenset(
    {
        "status",
        "upstream_status",
        "latency_ms",
        # cloud_call: the user's approval wait and the provider's part, apart (M9)
        "approval_ms",
        "provider_ms",
        "prompt_tokens",
        "completion_tokens",
        "est_prompt_tokens",
        "max_tokens",
        "port",
        # cloud route: placeholders sent, per kind (numbers only), and what came back
        "red_table",
        "red_field",
        "red_term",
        "red_name",
        "red_host",
        "red_secret",
        "red_email",
        "red_ip",
        "red_sysid",
        "red_user",
        "unknown_placeholders",
        "attempts",
        "model_index",
        "est_tokens",
        # model_load: instances unloaded to make room or to reload with a larger context
        "unloaded",
    }
)
# followed: the request asked for `loaded` and used the model the chat is on (M10b)
_BOOL_FIELDS = frozenset({"stream", "tools", "clamped", "joined", "followed"})
_ID_FIELDS = frozenset({"project"})

#: Every field name the logger accepts, in the order they are written.
FIELD_ORDER: tuple[str, ...] = (
    "event",
    "project",
    "route",
    "cloud",
    "reason",
    "trigger",
    "approval",
    "joined",
    "endpoint",
    "stream",
    "tools",
    "status",
    "upstream_status",
    "error",
    "latency_ms",
    "approval_ms",
    "provider_ms",
    "est_prompt_tokens",
    "max_tokens",
    "clamped",
    "prompt_tokens",
    "completion_tokens",
    "est_tokens",
    "red_table",
    "red_field",
    "red_term",
    "red_name",
    "red_host",
    "red_secret",
    "red_email",
    "red_ip",
    "red_sysid",
    "red_user",
    "unknown_placeholders",
    "attempts",
    "model_index",
    "port",
    "local_model",
    "followed",
    "background_fields",
    "unloaded",
)
FIELDS = frozenset(FIELD_ORDER)

FieldValue = str | int | bool | None


def _clean(name: str, value: FieldValue) -> str:
    """Return the text to log for one field, or DROPPED if the value is not allowed."""
    if name in _BOOL_FIELDS:
        return ("true" if value else "false") if isinstance(value, bool) else DROPPED
    if name in _INT_FIELDS:
        # bool is a subclass of int; a flag is not a count.
        if isinstance(value, int) and not isinstance(value, bool):
            return str(value)
        return DROPPED
    if name in _ID_FIELDS:
        if isinstance(value, str) and _PROJECT_ID_RE.fullmatch(value):
            return value
        return DROPPED
    allowed = VOCABULARY.get(name)
    if allowed is not None and isinstance(value, str) and value in allowed:
        return value
    return DROPPED


def format_event(event: str, fields: Mapping[str, FieldValue]) -> str:
    """Build one log line body (without timestamp) from allowed fields only.

    `None` values are left out. Unknown field names are counted, never written.
    """
    # The event name comes only from the first argument; an `event` key in
    # `fields` is treated like any unknown field.
    values = {**fields, "event": event}
    parts = [
        f"{name}={_clean(name, values[name])}"
        for name in FIELD_ORDER
        if name in values and values[name] is not None
    ]
    unknown = sum(1 for name in fields if name not in FIELDS or name == "event")
    if unknown:
        parts.append(f"dropped_fields={unknown}")
    return " ".join(parts)


#: Called after every line `log_event` writes (the terminal approval prompt uses it to
#: show itself again below a log line; M9). Listeners get no arguments, so no log
#: content can reach them.
_line_listeners: list[Callable[[], None]] = []


def add_line_listener(listener: Callable[[], None]) -> None:
    """Call `listener()` after each line `log_event` writes."""
    _line_listeners.append(listener)


def log_event(event: str, /, **fields: FieldValue) -> None:
    """Write one metadata-only event line. Never raises."""
    try:
        logging.getLogger(LOGGER_NAME).info(format_event(event, fields))
    except Exception:  # logging must never break a request
        return
    for listener in tuple(_line_listeners):
        with contextlib.suppress(Exception):  # a listener must never break a request
            listener()


class _UtcFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return f"{iso_utc(utc_now())} {record.getMessage()}"


def configure(stream: TextIO | None = None, level: int = logging.INFO) -> logging.Logger:
    """Send scopecraft events to `stream` (default stderr), replacing earlier handlers.

    The logger does not propagate to the root logger, so other libraries'
    handlers never see these lines and our lines never pick up their formats.
    """
    logger = logging.getLogger(LOGGER_NAME)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
    handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
    handler.setFormatter(_UtcFormatter())
    logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False
    return logger
