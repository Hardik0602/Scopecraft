"""Tests for the metadata-only event logger (util/logging.py)."""

from __future__ import annotations

import io
import logging
import re
from collections.abc import Iterator

import pytest

from scopecraft.util import logging as sclog

# Synthetic content that must never reach a log line.
SENTINEL_PROMPT = "Update x_acme_widget_order u_acme_priority for AcmeLink"
FAKE_KEY = "gsk_FAKE00000000000000000000000000000000000000000000000000"


@pytest.fixture
def captured() -> Iterator[io.StringIO]:
    stream = io.StringIO()
    sclog.configure(stream)
    yield stream
    logger = logging.getLogger(sclog.LOGGER_NAME)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)


def test_line_has_timestamp_and_fields_in_fixed_order(captured: io.StringIO) -> None:
    sclog.log_event(
        "request",
        latency_ms=812,
        status=200,
        stream=True,
        project="acme-widgets",
        route="local",
        cloud="blocked",
        reason="allow_cloud_false",
        endpoint="chat",
    )
    line = captured.getvalue().strip()
    assert re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ event=request project=acme-widgets route=local "
        r"cloud=blocked reason=allow_cloud_false endpoint=chat stream=true status=200 "
        r"latency_ms=812",
        line,
    )


def test_none_values_are_left_out() -> None:
    assert sclog.format_event("request", {"project": None, "status": 200}) == (
        "event=request status=200"
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("project", SENTINEL_PROMPT),
        ("project", "../../etc/passwd"),
        ("project", "Acme"),
        ("route", SENTINEL_PROMPT),
        ("reason", "project.json has allowCloud: false"),
        ("reason", "hello"),
        ("error", FAKE_KEY),
        ("endpoint", "/p/acme-widgets/v1/chat/completions"),
        ("status", "200"),
        ("latency_ms", 1.5),
        ("prompt_tokens", True),
        ("stream", 1),
        ("stream", "true"),
    ],
)
def test_values_of_the_wrong_shape_are_dropped(field: str, value: object) -> None:
    line = sclog.format_event("request", {field: value})  # type: ignore[dict-item]
    assert line == f"event=request {field}={sclog.DROPPED}"


def test_unknown_event_name_is_dropped() -> None:
    assert sclog.format_event(SENTINEL_PROMPT, {}) == f"event={sclog.DROPPED}"


def test_unknown_field_names_are_counted_not_written() -> None:
    line = sclog.format_event(
        "request", {"prompt": SENTINEL_PROMPT, "api_key": FAKE_KEY, "status": 200}
    )
    assert line == "event=request status=200 dropped_fields=2"
    assert "prompt" not in line
    assert "api_key" not in line


def test_content_never_reaches_the_log(captured: io.StringIO) -> None:
    # Every way a careless caller could pass content: as a value of each field,
    # as an unknown field, and as the event name.
    for field in sclog.FIELD_ORDER:
        sclog.log_event("request", **{field: SENTINEL_PROMPT})
        sclog.log_event("request", **{field: FAKE_KEY})
    sclog.log_event("request", messages=SENTINEL_PROMPT, authorization=FAKE_KEY)
    sclog.log_event(SENTINEL_PROMPT)
    output = captured.getvalue()
    assert output.count("\n") == 2 * len(sclog.FIELD_ORDER) + 2
    for word in ("x_acme_widget_order", "u_acme_priority", "AcmeLink", "gsk_FAKE"):
        assert word not in output


def test_every_vocabulary_value_is_logged_as_is() -> None:
    for field, values in sclog.VOCABULARY.items():
        for value in values:
            if field == "event":
                assert sclog.format_event(value, {}) == f"event={value}"
            else:
                line = sclog.format_event("request", {field: value})
                assert line == f"event=request {field}={value}"


def test_event_keyword_cannot_override_the_event_name(captured: io.StringIO) -> None:
    sclog.log_event("request", event="proxy_start")
    assert captured.getvalue().strip().endswith("event=request dropped_fields=1")


def test_codes_are_simple_tokens() -> None:
    # Vocabulary values are written unquoted, so they must not contain spaces or '='.
    for values in sclog.VOCABULARY.values():
        for value in values:
            assert re.fullmatch(r"[a-z][a-z0-9_]*", value)


def test_log_event_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("handler failed")

    monkeypatch.setattr(logging.Logger, "info", broken)
    sclog.log_event("request", status=200)


def test_configure_replaces_handlers_and_does_not_propagate() -> None:
    first, second = io.StringIO(), io.StringIO()
    sclog.configure(first)
    logger = sclog.configure(second)
    try:
        sclog.log_event("proxy_start", port=8787)
        assert first.getvalue() == ""
        assert second.getvalue().strip().endswith("event=proxy_start port=8787")
        assert len(logger.handlers) == 1
        assert logger.propagate is False
    finally:
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
