"""Secret patterns shared by config validation and the redaction engine.

All values are synthetic fakes (synthetic-test-data skill).
"""

from __future__ import annotations

import itertools
import re

import pytest

from scopecraft.redaction.secrets import (
    GENERIC_KIND,
    credential_kind,
    find_secrets,
    is_secret_name,
    looks_like_generic_token,
    second_pass,
)

PLACEHOLDER = re.compile(r"<SECRET_\d+>")


def _secret_texts(text: str) -> list[str]:
    return [text[s.start : s.end] for s in find_secrets(text)]


def _replace(text: str) -> str:
    out = text
    for n, span in enumerate(reversed(find_secrets(text)), start=1):
        out = out[: span.start] + f"<SECRET_{n}>" + out[span.end :]
    return out


def _is_placeholder(value: str) -> bool:
    return PLACEHOLDER.fullmatch(value) is not None


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        (
            "key = 'gsk_FAKE00000000000000000000000000000000000000000000000000'",
            "gsk_FAKE00000000000000000000000000000000000000000000000000",
        ),
        (
            "var k = 'nvapi-FAKE000000000000000000000000000000000000000000000000000000';",
            "nvapi-FAKE000000000000000000000000000000000000000000000000000000",
        ),
        ("sk-FAKE0000000000000000000000", "sk-FAKE0000000000000000000000"),
        (
            "token ghp_FAKE00000000000000000000000000000000 here",
            "ghp_FAKE00000000000000000000000000000000",
        ),
        ("AKIAFAKE000000000000", "AKIAFAKE000000000000"),
        ("xoxb-FAKE-0000000000", "xoxb-FAKE-0000000000"),
        ("h = 'Bearer FAKE.TOKEN.VALUE';", "FAKE.TOKEN.VALUE"),
        ('var password = "FAKE-p@ss-001";', "FAKE-p@ss-001"),
        ('var api_key = "FAKE-api-key-0003";', "FAKE-api-key-0003"),
        ("var client_secret = 'FAKE-client-secret-0004';", "FAKE-client-secret-0004"),
        ('{"apiKey": "FAKE-json-key-0005"}', "FAKE-json-key-0005"),
        ("svcPassword: 'FAKE-yaml-pass-0006'", "FAKE-yaml-pass-0006"),
        (
            "headers['Authorization'] = 'x'; r.setRequestHeader('X-Api-Key', 'FAKE-hdr-0007');",
            "FAKE-hdr-0007",
        ),
        ("Authorization: Basic RkFLRTpGQUtFLXBhc3M=", "RkFLRTpGQUtFLXBhc3M="),
        ("Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4z", "Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4z"),
    ],
)
def test_finds_each_secret_shape(text: str, secret: str) -> None:
    assert secret in "".join(_secret_texts(text))
    assert secret not in _replace(text)


def test_assignment_keeps_the_name_and_quotes() -> None:
    assert _replace('var password = "FAKE-p@ss-001";') == 'var password = "<SECRET_1>";'


def test_basic_auth_call_replaces_user_and_password() -> None:
    text = "r.setBasicAuth('svc_globex_sync', 'FAKE-basic-pass-002');"
    assert _secret_texts(text) == ["svc_globex_sync", "FAKE-basic-pass-002"]


def test_authorization_header_value_is_one_span() -> None:
    text = "r.setRequestHeader('Authorization', 'Bearer FAKE.TOKEN.VALUE');"
    assert _secret_texts(text) == ["Bearer FAKE.TOKEN.VALUE"]


def test_private_key_block_is_one_span_including_escaped_newlines() -> None:
    text = (
        "var k = '-----BEGIN PRIVATE KEY-----\\nFAKEKEYAAAAAAAAAAAAAAAAAAAAAAAAAAAA\\n"
        "-----END PRIVATE KEY-----';"
    )
    spans = _secret_texts(text)
    assert len(spans) == 1
    assert spans[0].startswith("-----BEGIN") and spans[0].endswith("KEY-----")


def test_private_key_without_end_is_left_for_the_second_pass() -> None:
    text = "-----BEGIN RSA PRIVATE KEY-----\nFAKEKEY"
    assert find_secrets(text) == []
    assert second_pass(text, _is_placeholder) == ["private key"]


@pytest.mark.parametrize(
    "text",
    [
        "Basic authentication is configured on the REST message.",
        "if (token == 'x') { }",
        "var token = gs.getProperty('x_acme_widget.token');",
        "/private/var/folders/3d/Xczj3bdx3rl94t4gc7vty5680000gn/T/pytest-4/vault",
        "a1a1a1a1b2b2b2b2c3c3c3c3d4d4d4d4",
        "x_acme_widget_order_line_item_status_value",
        "var gr = new GlideRecord('incident'); gr.addQuery('active', true);",
    ],
)
def test_ordinary_code_is_not_secret(text: str) -> None:
    assert find_secrets(text) == []
    assert second_pass(text, _is_placeholder) == []


def test_second_pass_is_clean_after_replacement() -> None:
    text = (
        'var password = "FAKE-p@ss-001";\n'
        "r.setRequestHeader('Authorization', 'Bearer FAKE.TOKEN.VALUE');\n"
        "r.setBasicAuth('svc_user', 'FAKE-basic-pass-002');\n"
        "var k = 'gsk_FAKE00000000000000000000000000000000000000000000000000';\n"
    )
    assert second_pass(text, _is_placeholder) != []
    assert second_pass(_replace(text), _is_placeholder) == []


def test_second_pass_reports_kinds_not_values() -> None:
    kinds = second_pass(
        "x = 'gsk_FAKE00000000000000000000000000000000000000000000000000'", _is_placeholder
    )
    assert kinds == ["API key (gsk_ prefix)"]
    assert all("FAKE" not in k for k in kinds)


def test_spans_never_overlap() -> None:
    text = "password = 'Bearer FAKE.TOKEN.VALUE' ; Authorization: 'Bearer FAKE.TOKEN.VALUE2'"
    spans = find_secrets(text)
    for a, b in itertools.pairwise(spans):
        assert a.end <= b.start


def test_helpers() -> None:
    assert (
        credential_kind("prefix gsk_FAKE00000000000000000000000000000000000000 x")
        == "API key (gsk_ prefix)"
    )
    assert credential_kind("gemma-4-26b-a4b-it-qat-mlx") is None
    assert looks_like_generic_token("Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4z")
    assert not looks_like_generic_token("abcdefghijabcdefghijabcdefghij12")
    assert (
        is_secret_name("client_secret") and is_secret_name("apiKey") and is_secret_name("password")
    )
    assert not is_secret_name("u_acme_priority")
    assert GENERIC_KIND == "opaque token"


def test_named_shape_wins_over_the_generic_rule() -> None:
    text = "SCOPECRAFT_CLOUD_API_KEY=gsk_FAKE00000000000000000000000000000000000000000000000000"
    assert _replace(text) == "SCOPECRAFT_CLOUD_API_KEY=<SECRET_1>"
