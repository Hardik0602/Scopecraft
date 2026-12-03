"""Whole-request coverage and fail-closed behaviour (guide 7.6), synthetic data only."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from redaction_fixture import LEAK_PROFILE_YAML, leak_profile, make_project
from scopecraft.config.loader import effective_config, load_project
from scopecraft.config.models import GlobalConfig
from scopecraft.redaction.engine import (
    REASON_BAD_PAYLOAD,
    REASON_INTERNAL,
    REASON_LEAK_SCAN,
    REASON_MAP,
    REASON_NO_PROJECT,
    REASON_PLACEHOLDER_IN_INPUT,
    REASON_PROFILE,
    REASON_UNSUPPORTED_CONTENT,
    RedactionBlocked,
    redact_for_cloud,
    redact_payload,
    restore_response,
)
from scopecraft.redaction.mapping import RedactionMap

SEEDS = [
    "x_acme_widget_order",
    "u_acme_priority",
    "AcmeLink",
    "acme-dev.service-now.example",
    "FAKE-p@ss-001",
    "jdoe",
    "jane.doe@acme.example",
    "Project Bluebird",
]


def _body() -> dict[str, Any]:
    """A chat request with seeds in every place a request can carry text."""
    return {
        "model": "scopecraft",
        "stream": True,
        "messages": [
            {"role": "system", "content": "You help Acme Widgets with Project Bluebird."},
            {"role": "user", "content": "Fix the AcmeLink rule on x_acme_widget_order."},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4z",
                        "type": "function",
                        "function": {
                            "name": "read",
                            "arguments": json.dumps(
                                {
                                    "filePath": "/Users/jdoe/acme/br.js",
                                    "u_acme_priority": 1,
                                    "password": "FAKE-p@ss-001",
                                }
                            ),
                        },
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call_Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4z",
                "content": "current.u_acme_priority = 1; // https://acme-dev.service-now.example",
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": "Attached file br.js:\nvar password = 'FAKE-p@ss-001';",
                    },
                    {"type": "text", "text": "Mail jane.doe@acme.example when done."},
                ],
            },
        ],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "read",
                    "description": "Read a file in /Users/jdoe/acme",
                    "parameters": {
                        "type": "object",
                        "properties": {"filePath": {"type": "string"}},
                    },
                },
            }
        ],
        "max_completion_tokens": 4096,
    }


def _assert_no_seeds(payload: Any) -> None:
    text = json.dumps(payload, ensure_ascii=False).lower()
    leaks = [seed for seed in SEEDS if seed.lower() in text]
    assert leaks == []


def test_every_part_of_the_request_is_redacted() -> None:
    out = redact_payload(_body(), leak_profile(), RedactionMap())
    _assert_no_seeds(out)


def test_structure_is_kept() -> None:
    body = _body()
    out = redact_payload(body, leak_profile(), RedactionMap())
    assert [m["role"] for m in out["messages"]] == [m["role"] for m in body["messages"]]
    call = out["messages"][2]["tool_calls"][0]
    # Ids are renumbered per request and still pair the call with its result.
    assert call["id"] == "call_1"
    assert out["messages"][3]["tool_call_id"] == call["id"]
    assert "model" not in out  # the proxy sets the cloud model (M6)
    assert call["function"]["name"] == "read"
    args = json.loads(call["function"]["arguments"])  # still valid JSON
    assert args["filePath"] == "/Users/<USER_1>/<NAME_1>/br.js"
    assert "<FIELD_1>" in args and args["password"] == "<SECRET_1>"
    assert out["stream"] is True and out["max_completion_tokens"] == 4096
    assert out["messages"][4]["content"][0]["type"] == "text"


def test_body_is_not_changed() -> None:
    body = _body()
    before = json.dumps(body)
    redact_payload(body, leak_profile(), RedactionMap())
    assert json.dumps(body) == before


def test_round_trip_of_a_reply() -> None:
    mapping = RedactionMap()
    out = redact_payload(_body(), leak_profile(), mapping)
    reply = {
        "id": "chatcmpl-1",
        "choices": [
            {
                "index": 0,
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": out["messages"][1]["content"],
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "edit",
                                "arguments": out["messages"][2]["tool_calls"][0]["function"][
                                    "arguments"
                                ],
                            },
                        }
                    ],
                },
            }
        ],
    }
    restored, unknown = restore_response(reply, mapping)
    message = restored["choices"][0]["message"]
    assert message["content"] == "Fix the AcmeLink rule on x_acme_widget_order."
    assert json.loads(message["tool_calls"][0]["function"]["arguments"]) == json.loads(
        _body()["messages"][2]["tool_calls"][0]["function"]["arguments"]
    )
    assert unknown == []


def test_restored_arguments_stay_valid_json_for_originals_with_quotes() -> None:
    mapping = RedactionMap()
    placeholder = mapping.placeholder_for("SECRET", 'FAKE"quote\\back')
    reply = {
        "choices": [
            {
                "message": {
                    "tool_calls": [{"function": {"arguments": json.dumps({"value": placeholder})}}]
                }
            }
        ]
    }
    restored, _ = restore_response(reply, mapping)
    args = restored["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"]
    assert json.loads(args) == {"value": 'FAKE"quote\\back'}


# --- fail closed ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("not a dict", REASON_BAD_PAYLOAD),
        ({"messages": "x"}, REASON_BAD_PAYLOAD),
        ({"messages": [{"role": "user", "content": {1, 2}}]}, REASON_BAD_PAYLOAD),
        (
            {"messages": [{"role": "user", "content": "keep <TABLE_1>"}]},
            REASON_PLACEHOLDER_IN_INPUT,
        ),
        (
            {
                "messages": [
                    {
                        "role": "user",
                        "content": [{"type": "image_url", "image_url": {"url": "data:x"}}],
                    }
                ]
            },
            REASON_UNSUPPORTED_CONTENT,
        ),
        (
            {
                "messages": [
                    {"role": "user", "content": [{"type": "file", "file": {"file_data": "x"}}]}
                ]
            },
            REASON_UNSUPPORTED_CONTENT,
        ),
    ],
)
def test_bad_requests_block(body: Any, reason: str) -> None:
    with pytest.raises(RedactionBlocked) as exc:
        redact_payload(body, leak_profile(), RedactionMap())
    assert exc.value.reason == reason


def test_secret_that_survives_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    # Simulate a first-pass bug: the secrets finder returns nothing.
    monkeypatch.setattr("scopecraft.redaction.secrets.find_secrets", lambda text: [])
    body = {
        "messages": [
            {"role": "user", "content": "k = 'gsk_FAKE00000000000000000000000000000000000000'"}
        ]
    }
    with pytest.raises(RedactionBlocked) as exc:
        redact_payload(body, leak_profile(), RedactionMap())
    assert exc.value.reason == REASON_LEAK_SCAN
    assert "FAKE" not in str(exc.value)


def test_unterminated_private_key_blocks() -> None:
    body = {"messages": [{"role": "user", "content": "-----BEGIN PRIVATE KEY-----\nFAKEKEY..."}]}
    with pytest.raises(RedactionBlocked) as exc:
        redact_payload(body, leak_profile(), RedactionMap())
    assert exc.value.reason == REASON_LEAK_SCAN


def test_long_tool_call_ids_do_not_block() -> None:
    out = redact_payload(_body(), leak_profile(), RedactionMap())
    assert out["messages"][3]["tool_call_id"].startswith("call_")


# --- redact_for_cloud --------------------------------------------------------------


def test_redact_for_cloud_saves_the_map_without_secrets(tmp_path: Path) -> None:
    effective = make_project(tmp_path)
    result = redact_for_cloud(_body(), effective)
    _assert_no_seeds(result.payload)
    assert result.counts["SECRET"] == 1 and result.counts["TABLE"] >= 1
    assert effective.redaction_map is not None
    saved = effective.redaction_map.read_text()
    assert "x_acme_widget_order" in saved and "FAKE-p@ss-001" not in saved
    # The result's map still restores this request's secret.
    assert result.mapping.original_for("<SECRET_1>") == "FAKE-p@ss-001"
    # Same placeholders on the next request.
    again = redact_for_cloud(_body(), effective)
    assert again.payload == result.payload


def test_unidentified_project_blocks(tmp_path: Path) -> None:
    effective = effective_config(GlobalConfig(), load_project(tmp_path / "nowhere"))
    with pytest.raises(RedactionBlocked) as exc:
        redact_for_cloud(_body(), effective)
    assert exc.value.reason == REASON_NO_PROJECT


@pytest.mark.parametrize("profile_text", [None, "termz: [x]", "terms: [unclosed"])
def test_confidential_project_without_a_valid_profile_blocks(
    tmp_path: Path, profile_text: str | None
) -> None:
    effective = make_project(tmp_path, profile_text=profile_text)
    with pytest.raises(RedactionBlocked) as exc:
        redact_for_cloud(_body(), effective)
    assert exc.value.reason == REASON_PROFILE
    assert effective.redaction_map is not None and not effective.redaction_map.exists()


def test_non_confidential_project_without_a_profile_still_redacts_built_ins(tmp_path: Path) -> None:
    effective = make_project(tmp_path, profile_text=None, confidential=False)
    result = redact_for_cloud(_body(), effective)
    text = json.dumps(result.payload)
    assert "FAKE-p@ss-001" not in text and "x_acme_widget_order" not in text and "jdoe" not in text


def test_non_confidential_project_with_an_invalid_profile_blocks(tmp_path: Path) -> None:
    effective = make_project(tmp_path, profile_text="termz: [x]", confidential=False)
    with pytest.raises(RedactionBlocked) as exc:
        redact_for_cloud(_body(), effective)
    assert exc.value.reason == REASON_PROFILE


def test_corrupt_map_blocks(tmp_path: Path) -> None:
    effective = make_project(tmp_path)
    assert effective.redaction_map is not None
    effective.redaction_map.write_text("{broken")
    with pytest.raises(RedactionBlocked) as exc:
        redact_for_cloud(_body(), effective)
    assert exc.value.reason == REASON_MAP
    assert effective.redaction_map.read_text() == "{broken"


def test_unwritable_map_blocks(tmp_path: Path) -> None:
    effective = make_project(tmp_path)
    assert effective.redaction_map is not None
    folder = effective.redaction_map.parent
    redact_for_cloud({"messages": []}, effective)  # creates the lock file
    folder.chmod(0o500)
    try:
        with pytest.raises(RedactionBlocked) as exc:
            redact_for_cloud(_body(), effective)
        assert exc.value.reason == REASON_MAP
    finally:
        folder.chmod(0o700)


@pytest.mark.parametrize(
    "target",
    [
        "scopecraft.redaction.engine.TextRedactor.redact",
        "scopecraft.redaction.engine._walk_free",
        "scopecraft.redaction.engine._content_part",
        "scopecraft.redaction.engine.check_second_pass",
        "scopecraft.redaction.engine.load_profile",
        "scopecraft.redaction.engine.placeholder_counts",
        "scopecraft.redaction.mapping.RedactionMap.placeholder_for",
        "scopecraft.redaction.mapping._read_map_at",
        "scopecraft.redaction.mapping._write_map_at",
        "scopecraft.redaction.secrets.find_secrets",
    ],
)
def test_any_internal_error_blocks_and_saves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    effective = make_project(tmp_path)

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("injected failure with FAKE-p@ss-001 inside")

    monkeypatch.setattr(target, boom)
    with pytest.raises(RedactionBlocked) as exc:
        redact_for_cloud(_body(), effective)
    assert exc.value.reason in {REASON_INTERNAL, REASON_PROFILE, REASON_MAP}
    assert "FAKE" not in str(exc.value)
    assert effective.redaction_map is not None
    assert (
        not effective.redaction_map.exists() or "x_acme" not in effective.redaction_map.read_text()
    )


def test_leak_profile_fixture_matches_the_file_text() -> None:
    assert "termWords" in LEAK_PROFILE_YAML and leak_profile().term_words


def test_reply_restores_only_placeholders_this_request_sent(tmp_path: Path) -> None:
    """Q6 (M5 step 8): a model invented a placeholder that existed elsewhere in the map."""
    effective = make_project(tmp_path)
    # An earlier request puts u_globex_badge_id into the project map as <FIELD_1>.
    redact_for_cloud({"messages": [{"role": "user", "content": "gr.u_globex_badge_id"}]}, effective)
    result = redact_for_cloud(
        {"messages": [{"role": "user", "content": "Add a column to x_acme_widget_order"}]},
        effective,
    )
    reply = {"choices": [{"message": {"content": "${jvar.<FIELD_1>} on <TABLE_1>"}}]}
    restored, unknown = restore_response(reply, result.mapping)
    content = restored["choices"][0]["message"]["content"]
    assert content == "${jvar.[unknown: FIELD_1]} on x_acme_widget_order"
    assert unknown == ["<FIELD_1>"]
    assert "u_globex_badge_id" not in json.dumps(restored)


@pytest.mark.parametrize(
    ("body", "where"),
    [
        (
            {
                "messages": [
                    {"role": "system", "content": "You help with ServiceNow."},
                    {"role": "user", "content": "Explain"},
                    {"role": "tool", "tool_call_id": "c1", "content": "row <TABLE_4> of Acme"},
                ]
            },
            "messages[2], role tool",
        ),
        (
            {
                "messages": [{"role": "user", "content": [{"type": "text", "text": "<FIELD_2>"}]}],
            },
            "messages[0], role user",
        ),
        (
            {
                "messages": [{"role": "user", "content": "hi"}],
                "tools": [
                    {"type": "function", "function": {"name": "read", "description": "<HOST_1>"}}
                ],
            },
            "tools[0]",
        ),
    ],
)
def test_placeholder_in_input_says_where_but_not_what(body: dict[str, Any], where: str) -> None:
    """M9 error-message review: the block names the message position and role (never
    the text), so the user can find what to remove."""
    with pytest.raises(RedactionBlocked) as exc:
        redact_payload(body, leak_profile(), RedactionMap())
    assert exc.value.reason == "redaction_placeholder_in_input"
    message = str(exc.value)
    assert f"(found in {where}:" in message
    for text in ("<TABLE_4>", "TABLE_4", "<FIELD_2>", "<HOST_1>", "Acme", "row"):
        assert text not in message
    assert message.count("found in") == 1  # one location, the outermost
