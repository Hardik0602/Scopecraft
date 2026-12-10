"""Routing rules (guide 7.4): triggers, latest-user-message only, blocked behaviour."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from config_fixture import with_cloud
from scopecraft.config import registry as reg
from scopecraft.config.models import GlobalConfig
from scopecraft.proxy.router import (
    RequestContext,
    decide_route,
    identify_request,
    latest_user_index,
    message_text,
    strip_cloud_markers,
)
from scopecraft.util.logging import VOCABULARY

PID = "acme-widget-1a2b"
SYSTEM = {"role": "system", "content": "You help with x_acme_widget scripts."}


def _project(root: Path, **overrides: Any) -> Path:
    data = {"projectId": PID, "projectName": "Acme Widgets", "allowCloud": True}
    data.update(overrides)
    (root / ".scopecraft").mkdir(parents=True, exist_ok=True)
    (root / ".scopecraft" / "project.json").write_text(json.dumps(data))
    return root


def _config(**cloud: Any) -> GlobalConfig:
    return GlobalConfig.model_validate(with_cloud({"cloud": cloud}))


def _ctx(tmp_path: Path, config: GlobalConfig, **project: Any) -> RequestContext:
    target = tmp_path / "projects.json"
    reg.register(PID, _project(tmp_path / "acme", **project), registry=target)
    return identify_request(config, PID, registry=target)


def _unidentified(config: GlobalConfig, tmp_path: Path) -> RequestContext:
    return identify_request(config, None, registry=tmp_path / "none.json")


def _body(*messages: dict[str, Any]) -> dict[str, Any]:
    return {"model": "x", "stream": True, "messages": [SYSTEM, *messages]}


def _user(text: str) -> dict[str, Any]:
    return {"role": "user", "content": text}


@pytest.fixture
def cfg() -> GlobalConfig:
    return _config()


@pytest.fixture
def allowed(tmp_path: Path, cfg: GlobalConfig) -> RequestContext:
    return _ctx(tmp_path, cfg)


# --- user_request -------------------------------------------------------------------


@pytest.mark.parametrize("text", ["/cloud explain this", "  /cloud\nexplain", "/cloud"])
def test_marker_in_latest_user_message_goes_to_cloud(
    cfg: GlobalConfig, allowed: RequestContext, text: str
) -> None:
    d = decide_route(cfg, allowed, _body(_user(text)))
    assert (d.route, d.trigger, d.refuse, d.block_code) == ("cloud", "user_request", False, "")
    assert "/cloud" not in json.dumps(d.body)


@pytest.mark.parametrize("text", ["/cloudy weather", "please /cloud this", "x /cloud"])
def test_marker_must_be_a_leading_word(
    cfg: GlobalConfig, allowed: RequestContext, text: str
) -> None:
    d = decide_route(cfg, allowed, _body(_user(text)))
    assert (d.route, d.trigger) == ("local", None)
    assert d.body["messages"][-1]["content"] == text


def test_marker_in_content_parts(cfg: GlobalConfig, allowed: RequestContext) -> None:
    msg = {"role": "user", "content": [{"type": "text", "text": "/cloud review"}]}
    d = decide_route(cfg, allowed, _body(msg))
    assert (d.route, d.trigger) == ("cloud", "user_request")
    assert d.body["messages"][-1]["content"] == [{"type": "text", "text": "review"}]


def test_marker_only_counts_in_first_text_part(cfg: GlobalConfig, allowed: RequestContext) -> None:
    msg = {
        "role": "user",
        "content": [{"type": "text", "text": "hi"}, {"type": "text", "text": "/cloud"}],
    }
    assert decide_route(cfg, allowed, _body(msg)).route == "local"


def test_marker_in_history_only_stays_local(cfg: GlobalConfig, allowed: RequestContext) -> None:
    body = _body(
        _user("/cloud design this"),
        {"role": "assistant", "content": "Done."},
        _user("now fix the typo"),
    )
    d = decide_route(cfg, allowed, body)
    assert (d.route, d.trigger) == ("local", None)
    # The old marker is still removed before the body goes anywhere.
    assert d.body["messages"][1]["content"] == "design this"


@pytest.mark.parametrize("role", ["system", "assistant", "tool"])
def test_marker_outside_user_messages_is_ignored(
    cfg: GlobalConfig, allowed: RequestContext, role: str
) -> None:
    other: dict[str, Any] = {"role": role, "content": "/cloud everything"}
    if role == "tool":
        other["tool_call_id"] = "call_1"
    d = decide_route(cfg, allowed, _body(_user("hello"), other))
    assert (d.route, d.trigger) == ("local", None)
    assert d.body["messages"][-1]["content"] == "/cloud everything"


def test_marker_stays_cloud_after_a_tool_result(cfg: GlobalConfig, allowed: RequestContext) -> None:
    # Within one turn the latest user message is still the /cloud one.
    body = _body(
        _user("/cloud read x.js"),
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function"}]},
        {"role": "tool", "tool_call_id": "c1", "content": "file text"},
    )
    assert decide_route(cfg, allowed, body).route == "cloud"


def test_caller_body_is_not_modified(cfg: GlobalConfig, allowed: RequestContext) -> None:
    body = _body(_user("/cloud a"), _user("/cloud b"))
    before = copy.deepcopy(body)
    decide_route(cfg, allowed, body)
    assert body == before


def test_body_returned_as_is_without_marker() -> None:
    body = _body(_user("hello"))
    assert strip_cloud_markers(body) is body


# --- context_overflow -----------------------------------------------------------------


def test_large_prompt_goes_to_cloud(cfg: GlobalConfig, allowed: RequestContext) -> None:
    big = "x" * (cfg.local.max_context_tokens * 4 + 400)
    d = decide_route(cfg, allowed, _body(_user("summarize"), {"role": "tool", "content": big}))
    assert (d.route, d.trigger) == ("cloud", "context_overflow")
    assert d.est_prompt_tokens > cfg.local.max_context_tokens


def test_tools_count_toward_the_estimate(cfg: GlobalConfig, allowed: RequestContext) -> None:
    body = _body(_user("hi"))
    body["tools"] = [{"type": "function", "function": {"name": "t", "description": "d" * 70000}}]
    assert decide_route(cfg, allowed, body).trigger == "context_overflow"


def test_prompt_at_the_limit_stays_local(cfg: GlobalConfig, allowed: RequestContext) -> None:
    d = decide_route(cfg, allowed, _body(_user("hi")))
    assert (d.route, d.trigger) == ("local", None)
    assert d.est_prompt_tokens <= cfg.local.max_context_tokens


# --- complex_architecture -------------------------------------------------------------


@pytest.mark.parametrize(
    "text", ["Give me a DESIGN REVIEW of this", "what architecture fits?", "Integration  design"]
)
def test_keyword_in_latest_user_message(tmp_path: Path, text: str) -> None:
    cfg = _config(
        complexArchitecturePatterns=["architecture", "design review", r"integration\s+design"]
    )
    d = decide_route(cfg, _ctx(tmp_path, cfg), _body(_user(text)))
    assert (d.route, d.trigger) == ("cloud", "complex_architecture")


def test_keyword_in_system_history_or_tool_output_stays_local(
    cfg: GlobalConfig, allowed: RequestContext
) -> None:
    body = {
        "messages": [
            {"role": "system", "content": "Follow the architecture guide."},
            _user("Is this a good architecture?"),
            {"role": "assistant", "content": "A design review says yes."},
            {"role": "tool", "tool_call_id": "c", "content": "integration design doc"},
            _user("thanks, rename the variable"),
        ]
    }
    d = decide_route(cfg, allowed, body)
    assert (d.route, d.trigger) == ("local", None)


def test_regex_pattern(tmp_path: Path) -> None:
    cfg = _config(complexArchitecturePatterns=[r"\bERP\b"])
    ctx = _ctx(tmp_path, cfg)
    assert decide_route(cfg, ctx, _body(_user("sync with the ERP"))).route == "cloud"
    assert decide_route(cfg, ctx, _body(_user("an erpnext note"))).route == "local"


def test_text_parts_are_matched(cfg: GlobalConfig, allowed: RequestContext) -> None:
    msg = {"role": "user", "content": [{"type": "text", "text": "an architecture question"}]}
    assert decide_route(cfg, allowed, _body(msg)).trigger == "complex_architecture"


# --- precedence and disabled triggers -------------------------------------------------


def test_user_request_wins_over_other_triggers(cfg: GlobalConfig, allowed: RequestContext) -> None:
    big = "y" * (cfg.local.max_context_tokens * 4 + 400)
    body = _body({"role": "tool", "content": big}, _user("/cloud architecture"))
    assert decide_route(cfg, allowed, body).trigger == "user_request"


def test_overflow_wins_over_keyword(cfg: GlobalConfig, allowed: RequestContext) -> None:
    big = "y" * (cfg.local.max_context_tokens * 4 + 400)
    body = _body({"role": "tool", "content": big}, _user("architecture"))
    assert decide_route(cfg, allowed, body).trigger == "context_overflow"


def test_disabled_triggers_stay_local(tmp_path: Path) -> None:
    cfg = _config(triggers=["user_request"])
    ctx = _ctx(tmp_path, cfg)
    big = "y" * (cfg.local.max_context_tokens * 4 + 400)
    d = decide_route(cfg, ctx, _body({"role": "tool", "content": big}, _user("architecture")))
    assert (d.route, d.trigger, d.refuse, d.cloud_on_local_error) == ("local", None, False, False)


def test_marker_with_user_request_disabled_is_refused(tmp_path: Path) -> None:
    cfg = _config(triggers=["local_error"])
    d = decide_route(cfg, _ctx(tmp_path, cfg), _body(_user("/cloud please")))
    assert (d.route, d.refuse, d.block_code) == ("local", True, "trigger_disabled")
    assert "/cloud" in d.message
    assert d.body["messages"][-1]["content"] == "please"


# --- local_error ----------------------------------------------------------------------


def test_local_error_fallback_flag(cfg: GlobalConfig, allowed: RequestContext) -> None:
    d = decide_route(cfg, allowed, _body(_user("hi")))
    assert (d.route, d.cloud_on_local_error) == ("local", True)
    assert decide_route(cfg, allowed, _body(_user("/cloud hi"))).cloud_on_local_error is False


def test_local_error_needs_the_trigger(tmp_path: Path) -> None:
    cfg = _config(triggers=["user_request"])
    assert decide_route(cfg, _ctx(tmp_path, cfg), _body(_user("hi"))).cloud_on_local_error is False


# --- blocked cloud ----------------------------------------------------------------------


def _blocked_contexts(tmp_path: Path) -> list[tuple[GlobalConfig, RequestContext, str]]:
    cfg = _config()
    off = _config(enabled=False)
    return [
        (cfg, _ctx(tmp_path / "a", cfg, allowCloud=False), "allow_cloud_false"),
        (off, _ctx(tmp_path / "b", off), "cloud_disabled"),
        (cfg, _unidentified(cfg, tmp_path), "no_project_id"),
        (cfg, _ctx(tmp_path / "c", cfg, allowedCloudModels=["acme/none"]), "no_allowed_model"),
    ]


@pytest.mark.parametrize("case", range(4))
def test_blocked_user_request_is_refused(tmp_path: Path, case: int) -> None:
    cfg, ctx, code = _blocked_contexts(tmp_path)[case]
    d = decide_route(cfg, ctx, _body(_user("/cloud explain")))
    assert (d.route, d.refuse, d.block_code, d.trigger) == ("local", True, code, "user_request")
    assert code in d.message
    assert d.cloud_on_local_error is False


@pytest.mark.parametrize("case", range(4))
def test_blocked_overflow_is_refused(tmp_path: Path, case: int) -> None:
    cfg, ctx, code = _blocked_contexts(tmp_path)[case]
    big = "y" * (cfg.local.max_context_tokens * 4 + 400)
    d = decide_route(cfg, ctx, _body(_user("summarize"), {"role": "tool", "content": big}))
    assert (d.route, d.refuse, d.trigger) == ("local", True, "context_overflow")
    assert "local.maxContextTokens" in d.message and code in d.message


@pytest.mark.parametrize("case", range(4))
def test_blocked_keyword_stays_local(tmp_path: Path, case: int) -> None:
    cfg, ctx, code = _blocked_contexts(tmp_path)[case]
    d = decide_route(cfg, ctx, _body(_user("an architecture question")))
    assert (d.route, d.refuse, d.block_code) == ("local", False, code)
    assert d.trigger == "complex_architecture"
    assert d.cloud_on_local_error is False


def test_missing_key_blocks(cfg: GlobalConfig, allowed: RequestContext) -> None:
    d = decide_route(cfg, allowed, _body(_user("/cloud x")), key_present=False)
    assert (d.route, d.refuse, d.block_code) == ("local", True, "cloud_no_key")
    plain = decide_route(cfg, allowed, _body(_user("hi")), key_present=False)
    assert plain.cloud_on_local_error is False


def test_block_codes_are_loggable() -> None:
    assert {"cloud_no_key", "trigger_disabled", "no_allowed_model"} <= VOCABULARY["reason"]


# --- helpers and odd bodies -------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"messages": "nope"},
        {"messages": [None, 3, "x"]},
        {"messages": []},
        {"messages": [{"role": "user", "content": None}]},
        {"messages": [{"role": "user", "content": [None, {"type": "image_url"}]}]},
    ],
)
def test_odd_bodies_never_raise(cfg: GlobalConfig, allowed: RequestContext, body: Any) -> None:
    d = decide_route(cfg, allowed, body)
    assert d.route == "local" and not d.refuse


def test_latest_user_index_and_text() -> None:
    messages = [SYSTEM, _user("a"), {"role": "assistant", "content": "b"}]
    assert latest_user_index(messages) == 1
    assert latest_user_index([SYSTEM]) is None
    parts = {
        "content": [{"type": "text", "text": "a"}, {"type": "x"}, {"type": "text", "text": "b"}]
    }
    assert message_text(parts) == "a\nb"


# --- background requests (hidden agents, `loaded`; D23 2026-12-06) -----------------------


@pytest.mark.parametrize("blocked", [False, True])
def test_a_background_cloud_marker_is_answered_locally_not_refused(
    tmp_path: Path, cfg: GlobalConfig, blocked: bool
) -> None:
    """Review of a44c35e, finding 4: with the cloud blocked a user's `/cloud` is refused
    (403) so they know; a title request carrying that message is just answered locally."""
    ctx = _ctx(tmp_path, cfg, allowCloud=not blocked)
    d = decide_route(cfg, ctx, _body(_user("/cloud explain this")), background=True)
    assert (d.route, d.trigger, d.refuse) == ("local", None, False)
    assert not d.cloud_on_local_error
    assert "/cloud" not in json.dumps(d.body)
    users = decide_route(cfg, ctx, _body(_user("/cloud explain this")))
    assert users.refuse is blocked and (users.route == "cloud") is not blocked


def test_a_background_request_still_obeys_the_size_rule_and_blocks(
    tmp_path: Path, cfg: GlobalConfig
) -> None:
    big = _body(_user("x_acme_widget " * 6000))
    allowed = decide_route(cfg, _ctx(tmp_path / "a", cfg), big, background=True)
    assert (allowed.route, allowed.trigger) == ("cloud", "context_overflow")
    blocked = decide_route(cfg, _ctx(tmp_path / "b", cfg, allowCloud=False), big, background=True)
    assert blocked.route == "local" and blocked.block_code == "allow_cloud_false"
    # Review of a44c35e..d29465d, finding 2: blocked, the size rule refuses (403) as
    # for the user's own requests; it never answers locally with a cut-off prompt.
    assert (blocked.trigger, blocked.refuse) == ("context_overflow", True)


def test_a_background_request_never_falls_back_to_the_cloud_on_a_local_error(
    tmp_path: Path, cfg: GlobalConfig
) -> None:
    """Review of a44c35e..d29465d, finding 3: the router itself, not only its caller in
    `proxy/app.py`, keeps a failed background request (title, summary) off the cloud."""
    allowed = _ctx(tmp_path, cfg)
    assert decide_route(cfg, allowed, _body(_user("hi"))).cloud_on_local_error is True
    background = decide_route(cfg, allowed, _body(_user("hi")), background=True)
    assert (background.route, background.cloud_on_local_error) == ("local", False)
