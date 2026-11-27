"""Text detection and replacement (guide 7.6), synthetic data only."""

from __future__ import annotations

import pytest

from redaction_fixture import leak_profile
from scopecraft.redaction.engine import (
    REASON_PLACEHOLDER_IN_INPUT,
    RedactionBlocked,
    TextRedactor,
    restore_text,
)
from scopecraft.redaction.mapping import RedactionMap
from scopecraft.redaction.profile import RedactionProfile


def _redactor() -> TextRedactor:
    return TextRedactor(leak_profile(), RedactionMap())


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("var gr = new GlideRecord('x_acme_widget_order');", "new GlideRecord('<TABLE_1>');"),
        ("current.u_acme_priority = 1;", "current.<FIELD_1> = 1;"),
        ("Built for Acme   Widgets.", "Built for <TERM_1>."),
        (
            "see https://acme-dev.service-now.example/x_acme_widget_list.do",
            "https://<HOST_1>/<TABLE_1>.do",
        ),
        ("host globex.example.internal is down", "host <HOST_1> is down"),
        ("mail jane.doe@acme.example now", "mail <EMAIL_1> now"),
        ("ping 10.20.30.40:8443", "ping <IP_1>:8443"),
        ("sys a1a1a1a1b2b2b2b2c3c3c3c3d4d4d4d4.", "sys <SYSID_1>."),
        ("open /Users/jdoe/Obsidian/ServiceNowVault/brazil", "/Users/<USER_1>/Obsidian"),
        ("C:\\Users\\jdoe\\vault", "C:\\Users\\<USER_1>\\vault"),
        ("var u = new AcmeWidgetUtils();", "new <NAME_1>();"),
        ("svc_globex_sync and acme-dev", "<NAME_1> and <NAME_2>"),
        ("var password = 'FAKE-p@ss-001';", "var password = '<SECRET_1>';"),
    ],
)
def test_detectors(text: str, expected: str) -> None:
    assert expected in _redactor().redact(text)


def test_out_of_the_box_names_are_kept() -> None:
    text = (
        "var gr = new GlideRecord('incident'); gr.addQuery('sys_id', x); "
        "var t = new GlideRecord('task'); g_form.setValue('state', 2); gs.info(current.number);"
    )
    assert _redactor().redact(text) == text


def test_allowlist_beats_prefix_and_term_word_rules() -> None:
    profile = RedactionProfile.model_validate(
        {"termWords": ["acme"], "allowlist": ["x_acme_shared", "AcmeOOB"]}
    )
    redactor = TextRedactor(profile, RedactionMap())
    assert (
        redactor.redact("x_acme_shared AcmeOOB x_acme_widget") == "x_acme_shared AcmeOOB <TABLE_1>"
    )


def test_listed_names_are_redacted_even_without_a_prefix() -> None:
    profile = RedactionProfile.model_validate(
        {"tables": ["acme_orders"], "fields": ["cost_code"], "tablePrefixes": []}
    )
    out = TextRedactor(profile, RedactionMap()).redact(
        "gr = new GlideRecord('acme_orders'); gr.cost_code;"
    )
    assert "acme_orders" not in out and "cost_code" not in out


def test_switches_turn_detectors_off() -> None:
    profile = RedactionProfile.model_validate(
        {
            "detect": {
                "urlHosts": False,
                "emails": False,
                "ipAddresses": False,
                "sysIds": False,
                "homePaths": False,
            },
            "hostSuffixes": [],
        }
    )
    text = "x@y.example http://a.example 10.0.0.1 a1a1a1a1b2b2b2b2c3c3c3c3d4d4d4d4 /Users/jdoe"
    assert TextRedactor(profile, RedactionMap()).redact(text) == text


def test_shared_home_folders_are_not_users() -> None:
    assert _redactor().redact("/Users/Shared/x") == "/Users/Shared/x"


def test_no_profile_still_redacts_secrets_and_built_in_rules() -> None:
    out = TextRedactor(None, RedactionMap()).redact(
        "x_acme_widget u_acme_priority https://acme-dev.service-now.example "
        "password = 'FAKE-p@ss-001' AcmeLink"
    )
    assert "x_acme" not in out and "u_acme" not in out and "acme-dev" not in out
    assert "FAKE" not in out
    assert "AcmeLink" in out  # company terms need a profile


def test_same_original_same_placeholder_across_strings() -> None:
    redactor = _redactor()
    a = redactor.redact("x_acme_widget_order")
    b = redactor.redact("GlideRecord('x_acme_widget_order')")
    assert a == "<TABLE_1>" and "<TABLE_1>" in b


def test_deterministic_with_a_fresh_map() -> None:
    text = "AcmeLink x_acme_widget u_acme_priority jane.doe@acme.example 10.20.30.40"
    assert _redactor().redact(text) == _redactor().redact(text)


def test_placeholders_are_never_rewritten_by_later_rules() -> None:
    profile = RedactionProfile.model_validate({"termWords": ["table", "name", "secret"]})
    redactor = TextRedactor(profile, RedactionMap())
    out = redactor.redact("x_acme_widget and password = 'FAKE-p@ss-001' and TableName")
    assert out == "<TABLE_1> and password = '<SECRET_1>' and <NAME_1>"
    assert restore_text(out, redactor.mapping) == (
        "x_acme_widget and password = 'FAKE-p@ss-001' and TableName"
    )


@pytest.mark.parametrize("text", ["keep <TABLE_1> as is", "odd <FOO_3> marker"])
def test_input_with_placeholder_shaped_text_is_blocked(text: str) -> None:
    with pytest.raises(RedactionBlocked) as exc:
        _redactor().redact(text)
    assert exc.value.reason == REASON_PLACEHOLDER_IN_INPUT


def test_jelly_and_xml_round_trip() -> None:
    text = (
        '<j:jelly xmlns:j="jelly:core" xmlns:g="glide">\n'
        '  <g:evaluate var="jvar_o">var gr = new GlideRecord("x_acme_widget_order");</g:evaluate>\n'
        "  <td>${jvar_o.u_acme_cost_center}</td>\n</j:jelly>"
    )
    redactor = _redactor()
    out = redactor.redact(text)
    assert "x_acme" not in out and "u_acme" not in out
    assert "<g:evaluate" in out and "<j:jelly" in out
    assert restore_text(out, redactor.mapping) == text


def test_markdown_code_fence_round_trip() -> None:
    text = "Use this:\n\n```js\nvar u = new AcmeWidgetUtils();\n```\nfor Project Bluebird."
    redactor = _redactor()
    out = redactor.redact(text)
    reply = f"Sure:\n{out}\nAlso <TABLE_99>."
    unknown: list[str] = []
    restored = restore_text(reply, redactor.mapping, unknown=unknown)
    assert restored == f"Sure:\n{text}\nAlso [unknown: TABLE_99]."
    assert unknown == ["<TABLE_99>"]
