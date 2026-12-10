"""Redaction glue for the cloud route (proxy/cloud.py): map git-ignore check, worker
thread, lock timeout, output cap, digest, restore and unknown placeholders."""

from __future__ import annotations

import asyncio
import copy
import json
import math
import subprocess
from pathlib import Path
from typing import Any

import pytest

from redaction_fixture import PROJECT_ID, make_project
from scopecraft.config.loader import EffectiveConfig, effective_config
from scopecraft.config.models import GlobalConfig
from scopecraft.proxy.cloud import (
    CloudReplyBlocked,
    PreparedCloud,
    StreamRestorer,
    check_map_ignored,
    payload_digest,
    prepare_cloud,
    prepare_sync,
    restore_reply,
)
from scopecraft.proxy.upstream import estimate_prompt_tokens
from scopecraft.redaction.engine import REASONS, RedactionBlocked
from scopecraft.redaction.mapping import MappingError, allowed_map_folder, open_map
from scopecraft.util.logging import VOCABULARY

SECRET = "gsk_FAKE0000000000000000000000000000000000000000000000000"


def _body(
    text: str = "Query x_acme_widget_order on acme-dev.service-now.example",
) -> dict[str, Any]:
    return {
        "model": "scopecraft/anything",
        "stream": True,
        "max_completion_tokens": 32000,
        "messages": [
            {"role": "system", "content": "You help Acme Widgets."},
            {"role": "user", "content": text},
        ],
    }


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def eff(tmp_path: Path) -> EffectiveConfig:
    return make_project(tmp_path)


# --- map git-ignore check --------------------------------------------------------------


def test_map_outside_git_is_fine(eff: EffectiveConfig) -> None:
    check_map_ignored(eff)


def test_map_in_git_and_not_ignored_blocks(tmp_path: Path) -> None:
    eff = make_project(tmp_path)
    _git(tmp_path / "acme-project", "init", "-q")
    with pytest.raises(RedactionBlocked) as exc:
        check_map_ignored(eff)
    assert exc.value.reason == "redaction_map_not_ignored"
    assert ".gitignore" in str(exc.value)
    with pytest.raises(RedactionBlocked):
        prepare_sync(_body(), eff)
    assert eff.redaction_map is not None and not eff.redaction_map.exists()  # nothing saved


def test_map_in_git_and_ignored_is_fine(tmp_path: Path) -> None:
    eff = make_project(tmp_path)
    root = tmp_path / "acme-project"
    _git(root, "init", "-q")
    (root / ".gitignore").write_text(".scopecraft/\n")
    check_map_ignored(eff)
    prepare_sync(_body(), eff)


def test_missing_git_in_a_repo_blocks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    eff = make_project(tmp_path)
    monkeypatch.setattr("scopecraft.proxy.cloud.paths.git_work_tree", lambda _p: tmp_path)
    monkeypatch.setattr("scopecraft.proxy.cloud.shutil.which", lambda _name: None)
    with pytest.raises(RedactionBlocked) as exc:
        check_map_ignored(eff)
    assert exc.value.reason == "redaction_map_not_ignored"


# --- prepare -------------------------------------------------------------------------


def test_prepare_redacts_sizes_and_digests(eff: EffectiveConfig) -> None:
    body = _body()
    before = copy.deepcopy(body)
    prepared = prepare_sync(body, eff)
    assert body == before
    wire = json.dumps(prepared.payload)
    for original in ("x_acme_widget_order", "acme-dev.service-now.example", "Acme Widgets"):
        assert original not in wire
    assert "model" not in prepared.payload
    # The agent's answer length passes unchanged (providers count tokens used, not max_tokens).
    assert prepared.payload["max_completion_tokens"] == 32000
    raw = estimate_prompt_tokens(prepared.payload)
    assert prepared.est_tokens == math.ceil(raw * 1.0)  # default factor
    assert prepared.counts.get("TABLE") == 1
    assert len(prepared.digest) == 64


def test_request_without_a_cap_gets_none(eff: EffectiveConfig) -> None:
    body = _body()
    del body["max_completion_tokens"]
    prepared = prepare_sync(body, eff)
    assert "max_tokens" not in prepared.payload
    assert "max_completion_tokens" not in prepared.payload


def test_estimate_factor_comes_from_the_config(tmp_path: Path) -> None:
    eff = make_project(tmp_path)
    cfg = eff.global_config.model_copy(
        update={"cloud": eff.global_config.cloud.model_copy(update={"token_estimate_factor": 2.0})}
    )
    prepared = prepare_sync(_body(), effective_config(cfg, eff.project))
    assert prepared.est_tokens == math.ceil(estimate_prompt_tokens(prepared.payload) * 2.0)


def test_same_payload_same_digest_other_project_other_digest(eff: EffectiveConfig) -> None:
    a, b = prepare_sync(_body(), eff), prepare_sync(_body(), eff)
    assert a.digest == b.digest
    assert payload_digest("globex-portal-9z8y", a.payload, a.mapping.fingerprint()) != a.digest
    assert prepare_sync(_body("something else"), eff).digest != a.digest


def test_secret_never_reaches_the_payload_or_the_map(eff: EffectiveConfig) -> None:
    prepared = prepare_sync(_body(f'SCOPECRAFT_CLOUD_API_KEY="{SECRET}" fails'), eff)
    assert SECRET not in json.dumps(prepared.payload)
    assert eff.redaction_map is not None and SECRET not in eff.redaction_map.read_text()
    assert prepared.mapping.original_for("<SECRET_1>") == SECRET


def test_unidentified_project_is_blocked(tmp_path: Path) -> None:
    from scopecraft.config.loader import load_project

    eff = effective_config(GlobalConfig(), load_project(tmp_path / "nowhere"))
    with pytest.raises(RedactionBlocked) as exc:
        prepare_sync(_body(), eff)
    assert exc.value.reason == "redaction_no_project"


def test_prepare_cloud_runs_in_a_thread_and_fails_closed(
    eff: EffectiveConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared = asyncio.run(prepare_cloud(_body(), eff))
    assert isinstance(prepared, PreparedCloud)

    def boom(*_a: Any, **_k: Any) -> Any:
        raise ValueError("unexpected")

    monkeypatch.setattr("scopecraft.proxy.cloud.redact_for_cloud", boom)
    with pytest.raises(RedactionBlocked) as exc:
        asyncio.run(prepare_cloud(_body(), eff))
    assert exc.value.reason == "redaction_internal_error"


def test_map_lock_times_out(eff: EffectiveConfig) -> None:
    assert eff.redaction_map is not None and eff.project.root is not None
    inside = allowed_map_folder(eff.project.root)
    with open_map(eff.redaction_map, inside=inside):
        with (
            pytest.raises(MappingError) as exc,
            open_map(eff.redaction_map, inside=inside, timeout=0.2),
        ):
            pass
        assert "redaction.mapLockTimeoutSeconds" in str(exc.value)

        async def go() -> None:
            await prepare_cloud(_body(), eff)

        cfg = eff.global_config.model_copy(
            update={
                "redaction": eff.global_config.redaction.model_copy(
                    update={"map_lock_timeout_seconds": 1}
                )
            }
        )
        short = effective_config(cfg, eff.project)
        with pytest.raises(RedactionBlocked) as blocked:
            asyncio.run(prepare_cloud(_body(), short))
        assert blocked.value.reason == "redaction_map_error"


def test_redaction_reasons_are_loggable() -> None:
    assert REASONS | {"cloud_reply_unknown_placeholder"} <= VOCABULARY["reason"]


# --- restore -----------------------------------------------------------------------


def _reply(message: dict[str, Any]) -> dict[str, Any]:
    return {"id": "r", "choices": [{"index": 0, "message": message, "finish_reason": "stop"}]}


def _call(arguments: str) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "call_9",
                "type": "function",
                "function": {"name": "edit", "arguments": arguments},
            }
        ],
    }


def test_restore_reply_text_and_tool_arguments(eff: EffectiveConfig) -> None:
    prepared = prepare_sync(_body(), eff)
    text = _reply({"role": "assistant", "content": "Use <TABLE_1> on <HOST_1>."})
    restored = restore_reply(text, prepared.mapping)
    content = restored.payload["choices"][0]["message"]["content"]
    assert "x_acme_widget_order" in content and restored.unknown == 0
    args = json.dumps({"path": "a.js", "new": "gr = new GlideRecord('<TABLE_1>')"})
    call = restore_reply(_reply(_call(args)), prepared.mapping).payload
    assert (
        "x_acme_widget_order"
        in call["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"]
    )


def test_unknown_placeholder_in_text_is_counted(eff: EffectiveConfig) -> None:
    prepared = prepare_sync(_body(), eff)
    restored = restore_reply(
        _reply({"role": "assistant", "content": "see <FIELD_7>"}), prepared.mapping
    )
    assert restored.unknown == 1
    assert "[unknown: FIELD_7]" in restored.payload["choices"][0]["message"]["content"]


def test_unknown_placeholder_in_tool_arguments_is_refused(eff: EffectiveConfig) -> None:
    prepared = prepare_sync(_body(), eff)
    args = json.dumps({"new": "current.<FIELD_7> = 1"})
    with pytest.raises(CloudReplyBlocked) as exc:
        restore_reply(_reply(_call(args)), prepared.mapping)
    assert exc.value.code == "cloud_reply_unknown_placeholder"
    assert "tool call was not passed on" in exc.value.message


def _chunks_for_arguments(arguments: str, size: int) -> list[dict[str, Any]]:
    pieces = [arguments[i : i + size] for i in range(0, len(arguments), size)]
    chunks = [
        {
            "id": "c",
            "choices": [
                {
                    "index": 0,
                    "delta": {"tool_calls": [{"index": 0, "function": {"arguments": piece}}]},
                    "finish_reason": None,
                }
            ],
        }
        for piece in pieces
    ]
    chunks.append(
        {"id": "c", "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}
    )
    return chunks


def _arguments_out(chunks: list[dict[str, Any]]) -> str:
    out = []
    for chunk in chunks:
        for choice in chunk["choices"]:
            for call in choice.get("delta", {}).get("tool_calls") or []:
                out.append(call["function"].get("arguments", ""))
    return "".join(out)


@pytest.mark.parametrize("size", [1, 3, 7, 100])
def test_stream_restores_split_placeholders(eff: EffectiveConfig, size: int) -> None:
    prepared = prepare_sync(_body(), eff)
    args = json.dumps({"new": "gr = new GlideRecord('<TABLE_1>')"})
    restorer = StreamRestorer(prepared.mapping)
    out = [restorer.restore(c) for c in _chunks_for_arguments(args, size)]
    out += restorer.finish()
    assert "x_acme_widget_order" in _arguments_out(out)
    assert restorer.unknown == 0


@pytest.mark.parametrize("size", [1, 4, 100])
def test_stream_refuses_unknown_placeholder_in_tool_arguments(
    eff: EffectiveConfig, size: int
) -> None:
    prepared = prepare_sync(_body(), eff)
    args = json.dumps({"new": "current.<FIELD_7> = 1"})
    restorer = StreamRestorer(prepared.mapping)
    with pytest.raises(CloudReplyBlocked):
        for chunk in _chunks_for_arguments(args, size):
            restorer.restore(chunk)
        restorer.finish()


def test_stream_counts_unknown_placeholder_in_text(eff: EffectiveConfig) -> None:
    prepared = prepare_sync(_body(), eff)
    restorer = StreamRestorer(prepared.mapping)
    chunk = {"id": "c", "choices": [{"index": 0, "delta": {"content": "see <FIELD_7> "}}]}
    restorer.restore(chunk)
    restorer.finish()
    assert restorer.unknown == 1


def test_project_id_is_in_the_digest(eff: EffectiveConfig) -> None:
    prepared = prepare_sync(_body(), eff)
    assert (
        payload_digest(PROJECT_ID, prepared.payload, prepared.mapping.fingerprint())
        == prepared.digest
    )


def test_requests_differing_only_in_a_secret_get_different_digests(eff: EffectiveConfig) -> None:
    # Security review (M6): `<SECRET_n>` is numbered per request, so these redact to
    # the same payload; sharing one digest would replay the first request's reply,
    # restored with its secret, to the second session.
    def body(secret: str) -> dict[str, Any]:
        return _body(f'SCOPECRAFT_CLOUD_API_KEY="{secret}" fails on x_acme_widget_order')

    a = prepare_sync(body("gsk_FAKE" + "a" * 48), eff)
    b = prepare_sync(body("gsk_FAKE" + "b" * 48), eff)
    assert a.payload == b.payload
    assert a.digest != b.digest
    same = prepare_sync(body("gsk_FAKE" + "a" * 48), eff)
    assert same.digest == a.digest  # a true duplicate still joins
