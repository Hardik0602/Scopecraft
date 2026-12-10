"""Regression tests for the M5 code review (2026-11-28): every reproduced case.

Items 1 to 4 sent confidential text to the cloud; 5 to 9 failed closed but broke use
or could restore the wrong name. Synthetic data only.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from redaction_fixture import leak_profile
from scopecraft.redaction.engine import (
    REASON_PLACEHOLDER_IN_INPUT,
    REASON_TOOL_NAME,
    REASON_UNSUPPORTED_CONTENT,
    RedactionBlocked,
    TextRedactor,
    redact_payload,
    restore_response,
)
from scopecraft.redaction.mapping import RedactionMap
from scopecraft.redaction.profile import RedactionProfile, parse_profile
from scopecraft.redaction.stream import ChunkRestorer


def _args_body(arguments: Any) -> dict[str, Any]:
    call = {
        "id": "call_1",
        "type": "function",
        "function": {"name": "edit", "arguments": json.dumps(arguments)},
    }
    return {"messages": [{"role": "assistant", "content": None, "tool_calls": [call]}]}


def _redact(body: dict[str, Any], mapping: RedactionMap | None = None) -> dict[str, Any]:
    return redact_payload(body, leak_profile(), mapping or RedactionMap())


def _wire(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _args_of(payload: dict[str, Any]) -> Any:
    return json.loads(payload["messages"][0]["tool_calls"][0]["function"]["arguments"])


# --- 1. protocol keys are exempt only at their protocol positions ---------------


def test_protocol_key_names_inside_tool_arguments_are_content() -> None:
    out = _redact(
        _args_body(
            {
                "id": "jane.doe@acme.example",
                "type": "Acme Widgets outage",
                "detail": "10.20.30.40",
                "role": "x_acme_widget_order",
                "model": "AcmeLink",
            }
        )
    )
    wire = _wire(out)
    for seed in ("jane.doe@acme.example", "Acme Widgets", "10.20.30.40", "x_acme", "AcmeLink"):
        assert seed not in wire


def test_unknown_fields_anywhere_are_content() -> None:
    body = {
        "messages": [
            {"role": "user", "content": "hi", "metadata": {"id": "jane.doe@acme.example"}}
        ],
        "metadata": {"type": "Project Bluebird", "detail": "x_acme_widget"},
        "user": "jane.doe@acme.example",
    }
    wire = _wire(_redact(body))
    for seed in ("jane.doe", "Bluebird", "x_acme"):
        assert seed not in wire


def test_protocol_positions_are_kept() -> None:
    body = _args_body({"x": 1})
    body["model"] = "anything"
    body["messages"].append({"role": "tool", "tool_call_id": "call_1", "content": "ok"})
    out = _redact(body)
    assert "model" not in out
    assert out["messages"][0]["tool_calls"][0]["id"] == "call_1"
    assert out["messages"][0]["tool_calls"][0]["type"] == "function"
    assert out["messages"][1]["tool_call_id"] == "call_1"


# --- 2. unquoted secrets -------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "DB_PASSWORD=FAKEhunter2",
        "password: FAKEhunter2",
        "aws_secret_access_key = FAKEwJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        "[default]\naws_access_key_id = AKIAFAKE000000000000\naws_secret_access_key = FAKE/abc+def",
        "secretKey: FAKE-sk-0009",
    ],
)
def test_unquoted_secrets_are_redacted(text: str) -> None:
    wire = _wire(_redact({"messages": [{"role": "user", "content": text}]}))
    assert "FAKE" not in wire


@pytest.mark.parametrize(
    "text",
    [
        "if (password == x) { }",
        "var token = getToken();",
        "token = null;",
        "def f(password: str) -> None:",
        "var password = gs.getProperty('x_acme_widget.pw');",
        "PASSWORD=$DB_PASS",
    ],
)
def test_code_around_secret_names_is_left_alone(text: str) -> None:
    out = _redact({"messages": [{"role": "user", "content": text}]})
    assert "<SECRET_" not in out["messages"][0]["content"]


# --- 3. PGP private key blocks -------------------------------------------------------


def test_pgp_private_key_block_is_redacted() -> None:
    text = "-----BEGIN PGP PRIVATE KEY BLOCK-----\nFAKEKEY0000\n-----END PGP PRIVATE KEY BLOCK-----"
    out = _redact({"messages": [{"role": "user", "content": text}]})
    assert out["messages"][0]["content"] == "<SECRET_1>"


def test_unterminated_pgp_block_blocks() -> None:
    with pytest.raises(RedactionBlocked):
        _redact(
            {
                "messages": [
                    {"role": "user", "content": "-----BEGIN PGP PRIVATE KEY BLOCK-----\nFAKE"}
                ]
            }
        )


# --- 4. every value under a secret-named key ----------------------------------------


def test_number_under_secret_name_is_redacted() -> None:
    out = _redact(_args_body({"password": 123456, "pin_token": 4.5, "retries": 3}))
    args = _args_of(out)
    assert args["password"] == "<SECRET_1>" and args["pin_token"] == "<SECRET_2>"
    assert args["retries"] == 3
    assert "123456" not in _wire(out)


def test_everything_nested_under_a_secret_name_is_redacted() -> None:
    out = _redact(_args_body({"credentials": {"pass": "FAKEhunter2", "list": ["FAKEa", 7]}}))
    wire = _wire(out)
    assert "FAKE" not in wire
    assert _args_of(out)["credentials"]["list"][1] == "<SECRET_3>"


def test_restore_gives_secret_numbers_back_as_text() -> None:
    mapping = RedactionMap()
    out = _redact(_args_body({"password": 123456}), mapping)
    restored, _ = restore_response(
        {"arguments": out["messages"][0]["tool_calls"][0]["function"]["arguments"]}, mapping
    )
    assert json.loads(restored["arguments"]) == {"password": "123456"}


# --- 5. tool names cannot hold placeholders -------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {
            "messages": [{"role": "user", "content": "x"}],
            "tools": [{"type": "function", "function": {"name": "acme_lookup", "parameters": {}}}],
        },
        {
            "messages": [{"role": "user", "content": "x"}],
            "tool_choice": {"type": "function", "function": {"name": "acme_lookup"}},
        },
        {
            "messages": [
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": "c",
                            "type": "function",
                            "function": {"name": "acme_lookup", "arguments": "{}"},
                        }
                    ],
                }
            ]
        },
        {"messages": [{"role": "user", "name": "acme_bot", "content": "x"}]},
    ],
)
def test_confidential_tool_or_participant_name_blocks(body: dict[str, Any]) -> None:
    with pytest.raises(RedactionBlocked) as exc:
        _redact(body)
    assert exc.value.reason == REASON_TOOL_NAME


def test_ordinary_tool_names_pass() -> None:
    body = {
        "messages": [{"role": "user", "content": "x"}],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "scopecraft_search_vault",
                    "description": "Search the x_acme_widget docs",
                    "parameters": {"type": "object"},
                },
            }
        ],
    }
    out = _redact(body)
    assert out["tools"][0]["function"]["name"] == "scopecraft_search_vault"
    assert "x_acme" not in out["tools"][0]["function"]["description"]


# --- 6. an invented placeholder does not block the next turn --------------------------


def test_unknown_placeholder_is_defused_so_history_still_redacts() -> None:
    mapping = RedactionMap()
    _redact({"messages": [{"role": "user", "content": "x_acme_widget_order"}]}, mapping)
    reply = {"choices": [{"message": {"content": "Use <FIELD_9> on <TABLE_1>."}}]}
    restored, unknown = restore_response(reply, mapping)
    text = restored["choices"][0]["message"]["content"]
    assert text == "Use [unknown: FIELD_9] on x_acme_widget_order."
    assert unknown == ["<FIELD_9>"]
    # The agent sends the reply back as history: no placeholder-in-input block.
    _redact({"messages": [{"role": "assistant", "content": text}]}, RedactionMap())


# --- 7. a placeholder under a secret-named key is input like any other ----------------


def test_placeholder_under_secret_name_blocks() -> None:
    with pytest.raises(RedactionBlocked) as exc:
        _redact(_args_body({"password": "<TABLE_3>"}))
    assert exc.value.reason == REASON_PLACEHOLDER_IN_INPUT


# --- 8. content parts: allow-list ------------------------------------------------------


@pytest.mark.parametrize(
    "kind", ["video_url", "image_url", "input_audio", "file", "document", None]
)
def test_only_text_parts_are_allowed(kind: str | None) -> None:
    part: dict[str, Any] = {"type": kind, "data": "x"} if kind else {"data": "x"}
    with pytest.raises(RedactionBlocked) as exc:
        _redact({"messages": [{"role": "user", "content": [part]}]})
    assert exc.value.reason == REASON_UNSUPPORTED_CONTENT


def test_text_and_refusal_parts_are_redacted() -> None:
    body = {
        "messages": [
            {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "x_acme_widget"},
                    {"type": "refusal", "refusal": "AcmeLink"},
                ],
            }
        ]
    }
    wire = _wire(_redact(body))
    assert "x_acme" not in wire and "AcmeLink" not in wire


# --- 9. terms are whole words ------------------------------------------------------------


def test_terms_match_whole_words_only() -> None:
    profile = RedactionProfile.model_validate({"terms": ["ACE"]})
    redactor = TextRedactor(profile, RedactionMap())
    assert (
        redactor.redact("Replace the interface for ACE.") == "Replace the interface for <TERM_1>."
    )


def test_term_next_to_underscore_still_matches() -> None:
    redactor = TextRedactor(leak_profile(), RedactionMap())
    assert "AcmeLink" not in redactor.redact("var AcmeLink_url = 1;")


# --- smaller points -------------------------------------------------------------------


def test_allowlist_accepts_emails_ips_and_hosts() -> None:
    profile = parse_profile(
        "allowlist: [noreply@servicenow.example, 127.0.0.1, docs.service-now.com]\n",
        Path("profile.yaml"),
    )
    redactor = TextRedactor(profile, RedactionMap())
    text = "mail noreply@servicenow.example on 127.0.0.1"
    assert redactor.redact(text) == text


def test_flushed_chunks_carry_the_envelope() -> None:
    mapping = RedactionMap()
    mapping.placeholder_for("TABLE", "x_acme_widget")
    restorer = ChunkRestorer(mapping)
    restorer.restore(
        {
            "id": "chatcmpl-1",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "m",
            "choices": [{"index": 0, "delta": {"content": "a <TABLE_"}, "finish_reason": None}],
        }
    )
    flushed = restorer.flush()
    assert flushed[0]["id"] == "chatcmpl-1" and flushed[0]["model"] == "m"
    assert flushed[0]["created"] == 1 and flushed[0]["object"] == "chat.completion.chunk"


def test_json_escaped_placeholder_in_arguments_is_restored() -> None:
    mapping = RedactionMap()
    mapping.placeholder_for("TABLE", "x_acme_widget")
    reply = {"arguments": '{"table": "\\u003cTABLE_1\\u003e", "other": "\\u003cTABLE_8\\u003e"}'}
    restored, unknown = restore_response(reply, mapping)
    assert json.loads(restored["arguments"]) == {
        "table": "x_acme_widget",
        "other": "[unknown: TABLE_8]",
    }
    assert unknown == ["<TABLE_8>"]


# === second review (2026-11-28) =========================================================


def _login_tool(schema: dict[str, Any]) -> dict[str, Any]:
    return {
        "messages": [{"role": "user", "content": "x"}],
        "tools": [{"type": "function", "function": {"name": "login", "parameters": schema}}],
    }


def test_schema_of_a_secret_named_parameter_stays_readable() -> None:
    schema = {
        "type": "object",
        "properties": {
            "password": {"type": "string", "minLength": 8, "description": "The login password"},
            "api_key": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["password"],
    }
    out = _redact(_login_tool(schema))
    assert out["tools"][0]["function"]["parameters"] == schema


def test_schema_values_under_a_secret_named_parameter_are_secret() -> None:
    schema = {
        "type": "object",
        "properties": {
            "password": {
                "type": "string",
                "default": "FAKE-default-pw",
                "examples": ["FAKE-example-pw"],
                "enum": ["FAKE-enum-pw", 1234],
                "const": "FAKE-const-pw",
            },
            "mode": {"type": "string", "default": "fast", "enum": ["fast", "slow"]},
        },
    }
    out = _redact(_login_tool(schema))
    params = out["tools"][0]["function"]["parameters"]
    assert "FAKE" not in _wire(out) and "1234" not in _wire(out)
    assert params["properties"]["password"]["type"] == "string"
    assert params["properties"]["mode"] == {
        "type": "string",
        "default": "fast",
        "enum": ["fast", "slow"],
    }


def test_schema_text_is_still_redacted() -> None:
    schema = {"type": "object", "properties": {"x_acme_widget": {"description": "AcmeLink id"}}}
    wire = _wire(_redact(_login_tool(schema)))
    assert "x_acme" not in wire and "AcmeLink" not in wire


@pytest.mark.parametrize(
    "text",
    [
        "DB_PASSWORD=$ecret123",
        "DB_PASSWORD=%Pa55word",
        "password: $Secret1",
        "DB_PASSWORD=p@ss;w0rd(1)",
        "API_KEY=abc,def-FAKE",
        "export API_KEY=FAKE x y",
        "DB_PASSWORD=getToken()",
    ],
)
def test_env_style_values_are_redacted_whole(text: str) -> None:
    value = text.split("=", 1)[1] if "=" in text else text.split(": ", 1)[1]
    value = value.removeprefix("export ").strip()
    out = _redact({"messages": [{"role": "user", "content": text}]})["messages"][0]["content"]
    assert value not in out
    for piece in (",def-FAKE", ";w0rd(1)", "x y"):
        if piece in text:
            assert piece not in out


@pytest.mark.parametrize(
    "text",
    [
        "PASSWORD=$DB_PASS",
        "PASSWORD=${DB_PASS}",
        "set PASSWORD=%PW%",
        "token: Optional[str]",
        "password = os.environ['X']",
        "password = getToken();",
        "password = None",
    ],
)
def test_references_and_code_are_not_secrets(text: str) -> None:
    out = _redact({"messages": [{"role": "user", "content": text}]})["messages"][0]["content"]
    assert out == text


def test_escaped_placeholders_in_streamed_arguments_at_every_split() -> None:
    from scopecraft.redaction.stream import FieldRestorer

    mapping = RedactionMap()
    mapping.placeholder_for("TABLE", "x_acme_widget")
    text = '{"t": "\\u003cTABLE_1\\u003e", "u": "\\u003CTABLE_4\\u003E", "v": "<TABLE_1>"}'
    expected = '{"t": "x_acme_widget", "u": "[unknown: TABLE_4]", "v": "x_acme_widget"}'
    for a in range(len(text) + 1):
        for b in range(a, len(text) + 1):
            unknown: list[str] = []
            f = FieldRestorer(mapping, json_escape=True, unknown=unknown)
            out = f.feed(text[:a]) + f.feed(text[a:b]) + f.feed(text[b:]) + f.flush()
            assert (out, unknown) == (expected, ["<TABLE_4>"]), (a, b)


def test_escaped_markers_outside_arguments_are_plain_text() -> None:
    from scopecraft.redaction.stream import FieldRestorer

    mapping = RedactionMap()
    mapping.placeholder_for("TABLE", "x_acme_widget")
    f = FieldRestorer(mapping, unknown=[])
    assert f.feed("see \\u003cTABLE_1\\u003e") + f.flush() == "see \\u003cTABLE_1\\u003e"


@pytest.mark.parametrize(
    "body",
    [
        {
            "messages": [{"role": "user", "content": "x"}],
            "tools": [{"type": "custom", "custom": {"name": "acme_lookup"}}],
        },
        {
            "messages": [{"role": "user", "content": "x"}],
            "tool_choice": {"type": "custom", "custom": {"name": "acme_lookup"}},
        },
    ],
)
def test_non_function_tools_block(body: dict[str, Any]) -> None:
    with pytest.raises(RedactionBlocked) as exc:
        _redact(body)
    assert exc.value.reason == REASON_UNSUPPORTED_CONTENT


def test_tool_name_block_points_at_the_allowlist_and_the_allowlist_works() -> None:
    body = {
        "messages": [{"role": "user", "content": "x"}],
        "tools": [{"type": "function", "function": {"name": "acme_lookup", "parameters": {}}}],
    }
    with pytest.raises(RedactionBlocked) as exc:
        _redact(body)
    assert "allowlist" in str(exc.value)
    profile = parse_profile("termWords: [acme]\nallowlist: [acme_lookup]\n", Path("profile.yaml"))
    out = redact_payload(body, profile, RedactionMap())
    assert out["tools"][0]["function"]["name"] == "acme_lookup"


# === third review (2026-11-28) ==========================================================


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("DB_PASSWORD=p@ss;w0rd(1)\r\n", "p@ss;w0rd(1)"),
        ("A=1\r\nDB_PASSWORD=abc,def-FAKE\r\nB=2\r\n", "abc,def-FAKE"),
        ("DB_PASSWORD=$UPER!pass", "$UPER!pass"),
        ("DB_PASSWORD=%ADMIN%2024", "%ADMIN%2024"),
        ("password: $HOME!xyz9", "$HOME!xyz9"),
        ("DB_PASSWORD=${A}xyz", "${A}xyz"),
    ],
)
def test_crlf_and_reference_prefixed_values_are_redacted_whole(text: str, secret: str) -> None:
    out = _redact({"messages": [{"role": "user", "content": text}]})["messages"][0]["content"]
    assert secret not in out
    for piece in (";w0rd(1)", ",def-FAKE", "!pass", "2024", "!xyz9", "}xyz"):
        if piece in secret:
            assert piece not in out


@pytest.mark.parametrize(
    "text",
    [
        "PASSWORD=$DB_PASS",
        "PASSWORD=$DB_PASS\r\n",
        "PASSWORD=${DB_PASS}",
        "JF_PASSWORD: ${{ secrets.JF }}",
        "set PASSWORD=%PW%",
        "f(password=$DB_PASS, x)",
        "password: $DB_PASS;",
    ],
)
def test_whole_value_references_are_not_secrets(text: str) -> None:
    out = _redact({"messages": [{"role": "user", "content": text}]})["messages"][0]["content"]
    assert out == text


@pytest.mark.parametrize(
    ("arguments", "value"),
    [
        ('{"p": "C:\\\\u003cTABLE_1\\u003e"}', "C:\\u003cTABLE_1>"),  # literal backslash + "u003c"
        (
            '{"p": "\\\\\\u003cTABLE_1\\u003e"}',
            "\\x_acme_widget",
        ),  # escaped backslash + placeholder
        ('{"p": "\\u003cTABLE_1\\u003e"}', "x_acme_widget"),
    ],
)
def test_escaped_placeholder_needs_an_even_number_of_backslashes(
    arguments: str, value: str
) -> None:
    from scopecraft.redaction.engine import restore_text
    from scopecraft.redaction.stream import FieldRestorer

    mapping = RedactionMap()
    mapping.placeholder_for("TABLE", "x_acme_widget")
    plain = restore_text(arguments, mapping, json_escape=True)
    assert json.loads(plain)["p"] == value
    restored, _ = restore_response({"arguments": arguments}, mapping)
    assert json.loads(restored["arguments"])["p"] == value
    for a in range(len(arguments) + 1):
        for b in range(a, len(arguments) + 1):
            f = FieldRestorer(mapping, json_escape=True, unknown=[])
            out = f.feed(arguments[:a]) + f.feed(arguments[a:b]) + f.feed(arguments[b:]) + f.flush()
            assert out == plain, (a, b)


# === security review (2026-11-28, /security-review 43caf15..HEAD and 41a220f..HEAD) ====

SEED = "Globex Corp x_acme_widget gsk_FAKE00000000000000000000000000000000000000"


@pytest.mark.parametrize(
    "body",
    [
        {"messages": [{"role": SEED, "content": "x"}]},
        {"messages": [{"role": "user", "content": "x"}], "tool_choice": SEED},
        {"messages": [{"role": "user", "content": "x"}], "function_call": SEED},
        {
            "messages": [
                {
                    "role": "assistant",
                    "tool_calls": [
                        {"id": "c1", "type": SEED, "function": {"name": "edit", "arguments": "{}"}}
                    ],
                }
            ]
        },
        {
            "messages": [
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": "c1",
                            "type": "function",
                            "index": SEED,
                            "function": {"name": "e", "arguments": "{}"},
                        }
                    ],
                }
            ]
        },
        {
            "messages": [{"role": "user", "content": "x"}],
            "tools": [{"type": "function", "function": {"name": "e", "strict": SEED}}],
        },
        {"messages": [{"role": "user", "content": [{"type": SEED, "text": "x"}]}]},
    ],
)
def test_protocol_fields_outside_their_allowed_values_block(body: dict[str, Any]) -> None:
    with pytest.raises(RedactionBlocked) as exc:
        _redact(body)
    assert "Globex" not in str(exc.value) and "FAKE" not in str(exc.value)


def test_tool_call_ids_are_renumbered_and_still_pair() -> None:
    body = {
        "model": SEED,
        "messages": [
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": SEED,
                        "type": "function",
                        "function": {"name": "read", "arguments": "{}"},
                    },
                    {
                        "id": "call_x",
                        "type": "function",
                        "function": {"name": "read", "arguments": "{}"},
                    },
                ],
            },
            {"role": "tool", "tool_call_id": SEED, "content": "a"},
            {"role": "tool", "tool_call_id": "call_x", "content": "b"},
        ],
    }
    out = _redact(body)
    calls = out["messages"][0]["tool_calls"]
    assert [c["id"] for c in calls] == ["call_1", "call_2"]
    assert [m["tool_call_id"] for m in out["messages"][1:]] == ["call_1", "call_2"]
    assert "model" not in out
    wire = _wire(out)
    assert "Globex" not in wire and "gsk_" not in wire and "x_acme" not in wire


@pytest.mark.parametrize(
    ("text", "secrets"),
    [
        ("https://svc_user:FAKE-pw-9!x@dev1.service-now.com/api", ["FAKE-pw-9!x", "svc_user"]),
        ("https://admin:FAKEpw123@globex.example.internal/x", ["FAKEpw123"]),
        ("r.setBasicAuth(this.user, 'FAKE-p@ss-007');", ["FAKE-p@ss-007"]),
        ("r.setRequestHeader('Authorization', 'Basic ' + 'RkFLRTpGQUtF');", ["RkFLRTpGQUtF"]),
        (
            "var pw = 'FAKE-pw-1'; pass = 'FAKE-pw-2'; db_pass=FAKE-pw-3",
            ["FAKE-pw-1", "FAKE-pw-2", "FAKE-pw-3"],
        ),
        (
            "key = a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2",
            ["a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2"],
        ),
        ("x = 'abcdefghijklmnopqrstuvwxyz012345abcd'", ["abcdefghijklmnopqrstuvwxyz012345abcd"]),
        ("hmac = 'FAKE-h'; signature: FAKE-s; auth = 'FAKE-a'", ["FAKE-h", "FAKE-s", "FAKE-a"]),
    ],
)
def test_new_secret_shapes_are_redacted_and_never_reach_the_map(
    text: str, secrets: list[str]
) -> None:
    mapping = RedactionMap()
    wire = _wire(_redact({"messages": [{"role": "user", "content": text}]}, mapping))
    saved = _wire(mapping.to_json())
    for secret in secrets:
        assert secret not in wire
        assert secret not in saved


def test_url_host_after_credentials_is_still_redacted() -> None:
    out = _redact(
        {"messages": [{"role": "user", "content": "https://u:FAKE-p@globex.example.internal/x"}]}
    )
    assert out["messages"][0]["content"] == "https://<SECRET_1>@<HOST_1>/x"


@pytest.mark.parametrize(
    "text",
    [
        "var bypass = 'ok'; compass = 'north';",
        "author: John",
        "sys a1a1a1a1b2b2b2b2c3c3c3c3d4d4d4d4",
    ],
)
def test_words_containing_pass_and_sys_ids_are_not_secrets(text: str) -> None:
    out = _redact({"messages": [{"role": "user", "content": text}]})["messages"][0]["content"]
    assert "<SECRET_" not in out


@pytest.mark.parametrize(
    ("text", "hidden"),
    [
        ("host fe80::1ff:fe23:4567:890a down", "fe80::1ff:fe23:4567:890a"),
        ("addr 2001:db8::1 here", "2001:db8::1"),
        ("zone fe80::1%en0", "fe80::1%en0"),
    ],
)
def test_ipv6_addresses_are_redacted(text: str, hidden: str) -> None:
    out = _redact({"messages": [{"role": "user", "content": text}]})["messages"][0]["content"]
    assert hidden not in out and "<IP_" in out


@pytest.mark.parametrize("text", ["at 10:30:00 today", "std::vector a::b", "see ::"])
def test_times_and_scope_operators_are_not_ipv6(text: str) -> None:
    assert (
        _redact({"messages": [{"role": "user", "content": text}]})["messages"][0]["content"] == text
    )


def test_streamed_reasoning_and_refusal_are_restored() -> None:
    mapping = RedactionMap()
    mapping.placeholder_for("TABLE", "x_acme_widget")
    restorer = ChunkRestorer(mapping)
    first = restorer.restore(
        {
            "choices": [
                {"index": 0, "delta": {"reasoning_content": "use <TAB"}, "finish_reason": None}
            ]
        }
    )
    second = restorer.restore(
        {
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "reasoning_content": "LE_1>",
                        "reasoning": "<TABLE_1>",
                        "refusal": "no <TABLE_1>",
                    },
                    "finish_reason": None,
                }
            ]
        }
    )
    a, b = first["choices"][0]["delta"], second["choices"][0]["delta"]
    assert a["reasoning_content"] + b["reasoning_content"] == "use x_acme_widget"
    assert b["reasoning"] == "x_acme_widget" and b["refusal"] == "no x_acme_widget"


def test_allowlist_cannot_contain_a_term() -> None:
    from scopecraft.redaction.profile import ProfileError

    with pytest.raises(ProfileError) as exc:
        parse_profile("terms: [Globex]\nallowlist: [globex_lookup]\n", Path("profile.yaml"))
    assert "contains one of the terms" in str(exc.value)
    assert "globex" not in str(exc.value).lower().replace("profile.yaml", "")


def test_unknown_profile_key_name_is_not_shown() -> None:
    from scopecraft.redaction.profile import ProfileError

    for text in ("Initech Secret Project: 1\n", "detect: {Initech: true}\n"):
        with pytest.raises(ProfileError) as exc:
            parse_profile(text, Path("profile.yaml"))
        assert "Initech" not in str(exc.value) and "unknown key" in str(exc.value)


def test_paths_do_not_expand_environment_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    from scopecraft.util.paths import expand

    monkeypatch.setenv("SCOPECRAFT_CLOUD_API_KEY", "gsk_FAKE00000000000000000000000000000000000000")
    assert "gsk_" not in str(expand("$SCOPECRAFT_CLOUD_API_KEY/map.json"))
    assert "gsk_" not in str(expand("${SCOPECRAFT_CLOUD_API_KEY}"))


# === final security review (2026-11-28, /security-review a1e2e6b..HEAD) =================


@pytest.mark.parametrize(
    ("text", "hidden"),
    [
        ("server 10.1.2.3.", "10.1.2.3"),
        ("server 10.1.2.3. Next", "10.1.2.3"),
        ("relay fe80::1ff:fe23:4567:890a.", "fe80::1ff:fe23:4567:890a"),
        ("relay 2001:db8::1.", "2001:db8::1"),
        ("at fe80::1ff:fe23:4567:890a: x", "fe80::1ff:fe23:4567:890a"),
        ("mapped ::ffff:10.1.2.3.", "10.1.2.3"),
    ],
)
def test_ip_address_before_sentence_punctuation_is_redacted(text: str, hidden: str) -> None:
    out = _redact({"messages": [{"role": "user", "content": text}]})["messages"][0]["content"]
    assert hidden not in out
    assert out.endswith((".", ". Next", ": x"))


@pytest.mark.parametrize("text", ["v 1.2.3.4.5 x", "at 10:30:00.", "std::vector."])
def test_version_strings_times_and_scope_operators_stay(text: str) -> None:
    assert (
        _redact({"messages": [{"role": "user", "content": text}]})["messages"][0]["content"] == text
    )


@pytest.mark.parametrize(
    ("url", "password"),
    [
        ("https://svc:FAKE/pw9@globex.example.internal/x", "FAKE/pw9"),
        ("https://svc:FAKE@pw9@globex.example.internal/x", "FAKE@pw9"),
    ],
)
def test_url_password_with_slash_or_at_never_reaches_wire_or_map(url: str, password: str) -> None:
    mapping = RedactionMap()
    out = _redact({"messages": [{"role": "user", "content": url}]}, mapping)
    assert out["messages"][0]["content"] == "https://<SECRET_1>@<HOST_1>/x"
    saved = _wire(mapping.to_json())
    for piece in password.replace("@", "/").split("/"):
        assert piece not in saved
    assert "svc" not in saved


def test_host_port_path_with_an_email_is_not_credentials() -> None:
    out = _redact(
        {
            "messages": [
                {
                    "role": "user",
                    "content": "https://acme-dev.service-now.example:8080/path/jane@acme.example",
                }
            ]
        }
    )
    assert out["messages"][0]["content"] == "https://<HOST_1>:8080/path/<EMAIL_1>"


@pytest.mark.parametrize(
    "text",
    ["k ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", "secret_a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2"],
)
def test_upper_case_and_prefixed_hex_tokens_are_secrets(text: str) -> None:
    out = _redact({"messages": [{"role": "user", "content": text}]})["messages"][0]["content"]
    assert "<SECRET_1>" in out
    assert "ABCDEFGHIJ" not in out and "a1b2c3d4e5f6" not in out


def test_long_constant_names_are_not_secrets() -> None:
    text = "MAX_RETRIES_FOR_THE_WIDGET_ORDER_QUEUE_2"
    assert (
        _redact({"messages": [{"role": "user", "content": text}]})["messages"][0]["content"] == text
    )


@pytest.mark.parametrize(
    "text",
    ["Initech.Corp: 1\n", "detect: {'acme.internal.Initech': true}\n", "a.b.Initech.c: 1\n"],
)
def test_dotted_unknown_key_shows_nothing_of_itself(text: str) -> None:
    from scopecraft.redaction.profile import ProfileError

    with pytest.raises(ProfileError) as exc:
        parse_profile(text, Path("profile.yaml"))
    message = str(exc.value)
    for part in ("Initech", "acme", "internal", "Corp"):
        assert part not in message


def test_a_term_equal_to_a_role_does_not_break_requests() -> None:
    profile = RedactionProfile.model_validate({"terms": ["user", "function"]})
    body = {
        "messages": [{"role": "user", "content": "hello user"}],
        "tools": [{"type": "function", "function": {"name": "read", "parameters": {}}}],
    }
    out = redact_payload(body, profile, RedactionMap())
    assert out["messages"][0]["role"] == "user"
    assert out["messages"][0]["content"] == "hello <TERM_1>"
    assert out["tools"][0]["type"] == "function"
