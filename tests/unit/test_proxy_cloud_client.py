"""Cloud client (guide 7.4a): headers, retry once, fallback, Cloudflare block, timeouts,
empty replies, streaming, limits. Every provider is an `httpx.MockTransport`."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from config_fixture import TEST_MODEL
from scopecraft import __version__
from scopecraft.config.models import CloudConfig
from scopecraft.proxy.cloud_client import (
    CLOUDFLARE_BLOCK,
    CloudClient,
    has_answer,
    read_key,
    standard_fields,
    total_tokens,
)
from scopecraft.proxy.limits import CloudLimiter
from scopecraft.proxy.upstream import UpstreamError
from scopecraft.util.logging import VOCABULARY

pytestmark = pytest.mark.anyio

FAKE_KEY = "gsk_FAKE0000000000000000000000000000000000000000000000000"
BASE = "https://api.cloud.example/v1"
MAIN, FB1 = "acme/remote-large", "acme/remote-small"
PAYLOAD = {
    "messages": [{"role": "user", "content": "Explain <TABLE_1>"}],
    "stream_options": {"include_usage": True},
}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


Handler = Callable[[httpx.Request], httpx.Response]


class Provider:
    """A scripted provider: one handler per call, in order; records every request."""

    def __init__(self, *handlers: Handler) -> None:
        self.handlers = list(handlers)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if not self.handlers:
            raise AssertionError("unexpected extra request to the cloud")
        return self.handlers.pop(0)(request)

    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(r.content) for r in self.requests]


def _client(
    provider: Provider,
    clock: Clock,
    *,
    key: str | None = FAKE_KEY,
    **cloud: Any,
) -> CloudClient:
    data: dict[str, Any] = {"baseUrl": BASE, "model": TEST_MODEL}
    data.update(cloud)
    cfg = CloudConfig.model_validate(data)
    limiter = CloudLimiter(cfg, clock=clock.clock, sleep=clock.sleep)
    return CloudClient(
        cfg,
        limiter,
        key=key,
        transport=httpx.MockTransport(provider),
        sleep=clock.sleep,
        jitter=lambda: 0.0,
    )


def _reply(content: str = "Use GlideRecord.", **extra: Any) -> Handler:
    payload = {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "model": "m",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60},
        "x_acme": {"id": "req_1"},
    }
    payload.update(extra)
    return lambda _r: httpx.Response(200, json=payload)


def _status(code: int, body: str = "", **headers: str) -> Handler:
    return lambda _r: httpx.Response(code, text=body, headers=headers)


def _timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("timed out", request=request)


def _sse(*events: Any) -> Handler:
    lines = []
    for event in events:
        data = event if isinstance(event, str) else json.dumps(event)
        lines.append(f"data: {data}\n\n")
    content = "".join(lines).encode()
    return lambda _r: httpx.Response(
        200, content=content, headers={"content-type": "text/event-stream"}
    )


def _chunk(**delta: Any) -> dict[str, Any]:
    return {"id": "c", "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": delta}]}


# --- non-streamed --------------------------------------------------------------------


async def test_success_sends_model_agent_and_key_and_drops_extras() -> None:
    provider, clock = Provider(_reply()), Clock()
    client = _client(provider, clock)
    reply = await client.complete(PAYLOAD, (MAIN,), 100)
    req = provider.requests[0]
    assert str(req.url) == f"{BASE}/chat/completions"
    assert req.headers["user-agent"] == f"scopecraft/{__version__}"
    assert req.headers["authorization"] == f"Bearer {FAKE_KEY}"
    body = provider.bodies()[0]
    assert (body["model"], body["stream"]) == (MAIN, False)
    assert "stream_options" not in body
    assert "x_acme" not in reply.payload
    assert reply.payload["choices"][0]["message"]["content"] == "Use GlideRecord."
    assert [a.outcome for a in reply.attempts] == ["ok"]
    assert client.limiter.usage().tokens_last_day == 60  # settled to the provider's count
    await client.aclose()


async def test_429_with_retry_after_waits_then_retries_once() -> None:
    provider, clock = Provider(_status(429, "slow down", **{"retry-after": "3"}), _reply()), Clock()
    client = _client(provider, clock)
    reply = await client.complete(PAYLOAD, (MAIN,), 100)
    assert 3.0 in clock.slept
    assert [a.outcome for a in reply.attempts] == ["retry", "ok"]
    assert len(provider.requests) == 2
    assert client.limiter.usage().requests_last_day == 2  # the retry counts


async def test_429_twice_without_fallback_is_a_clear_error_and_no_loop() -> None:
    provider = Provider(_status(429), _status(429))
    client = _client(provider, Clock())
    with pytest.raises(UpstreamError) as exc:
        await client.complete(PAYLOAD, (MAIN,), 100)
    assert exc.value.kind == "cloud_rate_limited" and exc.value.status == 429
    assert "tried 1 cloud model" in exc.value.message
    assert len(provider.requests) == 2
    assert [a.outcome for a in exc.value.attempts] == ["retry", "fallback"]


async def test_429_retry_after_too_long_skips_the_wait() -> None:
    provider, clock = Provider(_status(429, **{"retry-after": "100"})), Clock()
    client = _client(provider, clock, maxRetryWaitSeconds=30)
    with pytest.raises(UpstreamError) as exc:
        await client.complete(PAYLOAD, (MAIN,), 100)
    assert len(provider.requests) == 1
    assert "100 s" in exc.value.message and "cloud.maxRetryWaitSeconds" in exc.value.message
    assert clock.slept == []


async def test_429_retry_after_too_long_moves_to_the_fallback_model() -> None:
    provider, clock = Provider(_status(429, **{"retry-after": "100"}), _reply()), Clock()
    client = _client(provider, clock, fallbackModels=[FB1], maxRetryWaitSeconds=30)
    reply = await client.complete(PAYLOAD, (MAIN, FB1), 100)
    assert reply.model == FB1
    assert [b["model"] for b in provider.bodies()] == [MAIN, FB1]
    # The 429's Retry-After also paused the limiter for every send.
    assert sum(clock.slept) >= 100


@pytest.mark.parametrize("code", [403, 404, 410])
async def test_model_errors_fall_back_without_retry(code: int) -> None:
    provider = Provider(_status(code, "model not available"), _reply())
    client = _client(provider, Clock(), fallbackModels=[FB1])
    reply = await client.complete(PAYLOAD, (MAIN, FB1), 100)
    assert (reply.model, len(provider.requests)) == (FB1, 2)
    assert [a.outcome for a in reply.attempts] == ["fallback", "ok"]


@pytest.mark.parametrize("code", [403, 404, 410])
async def test_model_errors_without_fallback_send_once(code: int) -> None:
    provider = Provider(_status(code, "model not available"))
    client = _client(provider, Clock())
    with pytest.raises(UpstreamError) as exc:
        await client.complete(PAYLOAD, (MAIN,), 100)
    assert len(provider.requests) == 1
    assert f"HTTP {code}" in exc.value.message and MAIN in exc.value.message


async def test_cloudflare_block_stops_and_is_not_a_key_problem() -> None:
    provider = Provider(_status(403, CLOUDFLARE_BLOCK))
    client = _client(provider, Clock(), fallbackModels=[FB1])
    with pytest.raises(UpstreamError) as exc:
        await client.complete(PAYLOAD, (MAIN, FB1), 100)
    assert exc.value.kind == "cloud_client_blocked"
    assert "not a key or model problem" in exc.value.message
    assert len(provider.requests) == 1  # no fallback: every model would be blocked


async def test_401_names_the_variable_never_the_key() -> None:
    provider = Provider(_status(401, f"invalid key {FAKE_KEY}"))
    client = _client(provider, Clock(), fallbackModels=[FB1])
    with pytest.raises(UpstreamError) as exc:
        await client.complete(PAYLOAD, (MAIN, FB1), 100)
    assert exc.value.kind == "cloud_key_rejected"
    assert (
        "Keychain item 'scopecraft-cloud'" in exc.value.message
        and FAKE_KEY not in exc.value.message
    )
    assert len(provider.requests) == 1


async def test_400_stops_with_400() -> None:
    provider = Provider(_status(400, '{"error": {"message": "bad tool schema"}}'))
    client = _client(provider, Clock(), fallbackModels=[FB1])
    with pytest.raises(UpstreamError) as exc:
        await client.complete(PAYLOAD, (MAIN, FB1), 100)
    assert (exc.value.status, len(provider.requests)) == (400, 1)
    assert "bad tool schema" in exc.value.message


async def test_5xx_retries_after_backoff_then_falls_back() -> None:
    provider, clock = Provider(_status(503), _status(503), _reply()), Clock()
    client = _client(provider, clock, fallbackModels=[FB1])
    reply = await client.complete(PAYLOAD, (MAIN, FB1), 100)
    assert clock.slept == [2.0]
    assert [b["model"] for b in provider.bodies()] == [MAIN, MAIN, FB1]
    assert [a.outcome for a in reply.attempts] == ["retry", "fallback", "ok"]


async def test_backoff_never_exceeds_the_cap() -> None:
    provider, clock = Provider(_status(500), _reply()), Clock()
    client = _client(provider, clock, maxRetryWaitSeconds=1)
    await client.complete(PAYLOAD, (MAIN,), 100)
    assert clock.slept == [1.0]


async def test_timeout_falls_back_without_retry() -> None:
    provider = Provider(_timeout, _reply())
    client = _client(provider, Clock(), fallbackModels=[FB1])
    reply = await client.complete(PAYLOAD, (MAIN, FB1), 100)
    assert [b["model"] for b in provider.bodies()] == [MAIN, FB1]
    assert reply.model == FB1


async def test_timeout_without_fallback_is_a_clear_error() -> None:
    provider = Provider(_timeout)
    client = _client(provider, Clock())
    with pytest.raises(UpstreamError) as exc:
        await client.complete(PAYLOAD, (MAIN,), 100)
    assert (exc.value.kind, exc.value.status) == ("timeout", 504)
    assert "cloud.requestTimeoutSeconds" in exc.value.message
    assert len(provider.requests) == 1


async def test_network_failure_stops() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    provider = Provider(down)
    client = _client(provider, Clock(), fallbackModels=[FB1])
    with pytest.raises(UpstreamError) as exc:
        await client.complete(PAYLOAD, (MAIN, FB1), 100)
    assert exc.value.kind == "unreachable" and len(provider.requests) == 1


async def test_empty_reply_retries_then_errors() -> None:
    provider, clock = Provider(_reply(""), _reply("")), Clock()
    client = _client(provider, clock)
    with pytest.raises(UpstreamError) as exc:
        await client.complete(PAYLOAD, (MAIN,), 100)
    assert exc.value.kind == "cloud_empty" and len(provider.requests) == 2


async def test_tool_call_reply_is_not_empty() -> None:
    message = {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {"id": "call_1", "type": "function", "function": {"name": "read", "arguments": "{}"}}
        ],
    }
    choices = [{"index": 0, "message": message, "finish_reason": "tool_calls"}]
    provider = Provider(lambda _r: httpx.Response(200, json={"choices": choices}))
    reply = await _client(provider, Clock()).complete(PAYLOAD, (MAIN,), 100)
    assert reply.payload["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == "read"


async def test_non_json_reply_is_an_error() -> None:
    provider = Provider(lambda _r: httpx.Response(200, text="<html>"))
    with pytest.raises(UpstreamError) as exc:
        await _client(provider, Clock()).complete(PAYLOAD, (MAIN,), 100)
    assert exc.value.kind == "upstream_body"


async def test_no_key_sends_nothing() -> None:
    provider = Provider()
    client = _client(provider, Clock(), key=None)
    assert client.key_present is False
    with pytest.raises(UpstreamError) as exc:
        await client.complete(PAYLOAD, (MAIN,), 100)
    assert (
        exc.value.kind == "cloud_no_key" and "Keychain item 'scopecraft-cloud'" in exc.value.message
    )
    assert provider.requests == [] and client.limiter.usage().requests_last_day == 0


async def test_no_model_sends_nothing() -> None:
    provider = Provider()
    with pytest.raises(UpstreamError) as exc:
        await _client(provider, Clock()).complete(PAYLOAD, (), 100)
    assert exc.value.kind == "cloud_no_model" and provider.requests == []


async def test_too_large_for_the_limits_sends_nothing() -> None:
    from scopecraft.proxy.limits import LimitRefused

    provider = Provider()
    client = _client(provider, Clock(), maxTokensPerMinute=1000, maxTokensPerDay=2000)
    with pytest.raises(LimitRefused):
        await client.complete(PAYLOAD, (MAIN,), 1001)
    assert provider.requests == []


# --- streamed ------------------------------------------------------------------------


async def _collect(stream: Any) -> list[Any]:
    return [item async for item in stream.events()]


async def test_stream_holds_reasoning_until_the_answer_and_passes_standard_fields() -> None:
    usage = {"id": "c", "choices": [], "x_acme": {"usage": {"total_tokens": 77}}}
    provider = Provider(
        _sse(
            _chunk(role="assistant"),
            _chunk(reasoning="thinking about <TABLE_1>"),
            {**_chunk(content="Use "), "x_acme": {"id": "r"}},
            _chunk(content="GlideRecord."),
            usage,
            "[DONE]",
        )
    )
    client = _client(provider, Clock())
    stream = await client.open_stream(PAYLOAD, (MAIN,), 100)
    body = provider.bodies()[0]
    assert (body["stream"], body["stream_options"]) == (True, {"include_usage": True})
    items = await _collect(stream)
    assert items[-1] == "[DONE]"
    chunks = [i for i in items if isinstance(i, dict)]
    assert all("x_acme" not in c for c in chunks)
    text = "".join(c["choices"][0]["delta"].get("content", "") for c in chunks if c["choices"])
    assert text == "Use GlideRecord."
    assert client.limiter.usage().tokens_last_day == 77


async def test_empty_stream_retries_then_falls_back() -> None:
    empty = _sse(_chunk(role="assistant"), _chunk(content=""), "[DONE]")
    provider = Provider(empty, empty, _sse(_chunk(content="ok"), "[DONE]"))
    client = _client(provider, Clock(), fallbackModels=[FB1])
    stream = await client.open_stream(PAYLOAD, (MAIN, FB1), 100)
    assert stream.model == FB1
    assert [a.outcome for a in stream.attempts] == ["retry", "fallback", "ok"]
    assert (await _collect(stream))[-1] == "[DONE]"


async def test_stream_429_before_any_byte_retries() -> None:
    provider = Provider(_status(429, **{"retry-after": "1"}), _sse(_chunk(content="hi"), "[DONE]"))
    stream = await _client(provider, Clock()).open_stream(PAYLOAD, (MAIN,), 100)
    assert [a.outcome for a in stream.attempts] == ["retry", "ok"]


async def test_stream_error_event_before_the_answer_is_an_error() -> None:
    provider = Provider(_sse({"error": {"message": "overloaded"}}))
    with pytest.raises(UpstreamError) as exc:
        await _client(provider, Clock()).open_stream(PAYLOAD, (MAIN,), 100)
    assert exc.value.kind == "stream_broken"


class _Broken(httpx.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b'data: {"choices": [{"index": 0, "delta": {"content": "Hel"}}]}\n\n'
        raise httpx.ReadError("connection reset")


async def test_stream_that_breaks_after_the_answer_started_raises_stream_broken() -> None:
    provider = Provider(lambda _r: httpx.Response(200, stream=_Broken()))
    stream = await _client(provider, Clock()).open_stream(PAYLOAD, (MAIN,), 100)
    seen: list[Any] = []
    with pytest.raises(UpstreamError) as exc:
        async for item in stream.events():
            seen.append(item)
    assert exc.value.kind == "stream_broken"
    assert seen and seen[0]["choices"][0]["delta"]["content"] == "Hel"


async def test_stream_without_done_still_ends_with_done() -> None:
    provider = Provider(_sse(_chunk(content="hi")))
    stream = await _client(provider, Clock()).open_stream(PAYLOAD, (MAIN,), 100)
    assert (await _collect(stream))[-1] == "[DONE]"


# --- models list, helpers -------------------------------------------------------------


async def test_list_models_sends_no_content() -> None:
    models = {"data": [{"id": MAIN}, {"id": FB1}, {"nope": 1}]}
    provider = Provider(lambda _r: httpx.Response(200, json=models))
    listing = await _client(provider, Clock()).list_models()
    assert (listing.status, listing.ids, listing.client_blocked) == (200, [MAIN, FB1], False)
    req = provider.requests[0]
    assert req.method == "GET" and req.content == b"" and str(req.url) == f"{BASE}/models"


async def test_list_models_status() -> None:
    provider = Provider(_status(401))
    listing = await _client(provider, Clock()).list_models()
    assert (listing.status, listing.ids, listing.client_blocked) == (401, [], False)
    blocked = await _client(Provider(_status(403, CLOUDFLARE_BLOCK)), Clock()).list_models()
    assert blocked.client_blocked is True


def test_read_key(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = CloudConfig.model_validate({"apiKeyEnv": "ACME_FAKE_CLOUD_KEY"})
    monkeypatch.delenv("ACME_FAKE_CLOUD_KEY", raising=False)
    assert read_key(cfg) is None
    monkeypatch.setenv("ACME_FAKE_CLOUD_KEY", "  ")
    assert read_key(cfg) is None
    monkeypatch.setenv("ACME_FAKE_CLOUD_KEY", FAKE_KEY)
    assert read_key(cfg) == FAKE_KEY


def test_standard_fields_and_helpers() -> None:
    event = {
        "id": "x",
        "x_acme": {"usage": {"total_tokens": 9}},
        "choices": [
            {"index": 0, "delta": {"content": "a", "channel": "analysis"}, "extra": 1},
            "junk",
        ],
        "usage": "bad",
    }
    out = standard_fields(event)
    assert out == {"id": "x", "choices": [{"index": 0, "delta": {"content": "a"}}]}
    assert total_tokens(event) == 9
    assert has_answer(out) and not has_answer({"choices": [{"delta": {"content": ""}}]})


def test_error_kinds_are_loggable() -> None:
    kinds = {
        "cloud_no_key",
        "cloud_no_model",
        "cloud_key_rejected",
        "cloud_client_blocked",
        "cloud_rate_limited",
        "cloud_empty",
    }
    assert kinds <= VOCABULARY["error"]


async def test_rejected_send_frees_its_tokens_for_the_retry() -> None:
    # 7,000 of 8,000 tokens a minute: without freeing the rejected send, the retry
    # and the fallback would each wait a full minute for the window.
    provider, clock = Provider(_status(503), _status(503), _reply()), Clock()
    client = _client(provider, clock, fallbackModels=[FB1], maxTokensPerMinute=8000)
    reply = await client.complete(PAYLOAD, (MAIN, FB1), 7000)
    assert reply.model == FB1
    assert sum(clock.slept) < 10  # only the 2 s backoff, no 60 s window wait


async def test_timeout_keeps_its_reservation() -> None:
    provider, clock = Provider(_timeout, _reply()), Clock()
    client = _client(provider, clock, fallbackModels=[FB1], maxTokensPerMinute=8000)
    await client.complete(PAYLOAD, (MAIN, FB1), 7000)
    assert sum(clock.slept) >= 60  # the provider may have used the timed-out tokens


async def test_provider_413_is_too_large_and_tries_no_fallback() -> None:
    body = (
        '{"error": {"message": "Request too large for model `acme/remote-large` on tokens '
        'per minute (TPM): Limit 8000, Requested 10927", "type": "tokens", '
        '"code": "rate_limit_exceeded"}}'
    )
    provider, clock = Provider(_status(413, body, **{"retry-after": "22"})), Clock()
    client = _client(provider, clock, fallbackModels=[FB1])
    with pytest.raises(UpstreamError) as exc:
        await client.complete(PAYLOAD, (MAIN, FB1), 7000)
    assert (exc.value.kind, exc.value.status) == ("cloud_too_large", 413)
    assert (
        "cloud.tokenEstimateFactor" in exc.value.message and "Requested 10927" in exc.value.message
    )
    assert len(provider.requests) == 1 and clock.slept == []
    assert client.limiter.usage().tokens_last_day == 0  # a refused send used no tokens


async def test_provider_account_ids_are_hidden_from_error_messages() -> None:
    """M9 error-message review: a provider's 413 names the user's organization id; the agent
    (and the next request's history) gets the message without it."""
    from scopecraft.proxy.cloud_client import provider_excerpt
    from scopecraft.redaction.mapping import looks_like_placeholder

    text = (
        "Request too large for model `acme/remote-large` in organization "
        "`org_01kfakeacme0000000000000` service tier `on_demand` on tokens per minute "
        "(TPM): Limit 8000, Requested 10927. Request id req_01FAKE9999zz; user_fakeuser01."
    )
    excerpt = provider_excerpt(httpx.Response(413, json={"error": {"message": text}}))
    assert "org_01kfakeacme" not in excerpt and "req_01FAKE" not in excerpt
    assert "user_fakeuser01" not in excerpt
    assert "org_<hidden>" in excerpt and "req_<hidden>" in excerpt
    assert "Limit 8000, Requested 10927" in excerpt  # the useful part stays
    assert "acme/remote-large" in excerpt and "on_demand" in excerpt
    assert not looks_like_placeholder("org_<hidden>")


# --- the key from the macOS Keychain (M9, F7) -----------------------------------------


def _fake_security(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> None:
    tool = tmp_path / "fake-security"
    tool.write_text("#!/bin/sh\n" + body)
    tool.chmod(0o755)
    monkeypatch.setattr("scopecraft.proxy.cloud_client.find_security", lambda: str(tool))


@pytest.mark.parametrize(
    ("body", "key", "problem"),
    [
        (f"echo {FAKE_KEY}\n", FAKE_KEY, ""),
        ("exit 44\n", None, "there is no Keychain item with service 'scopecraft-cloud'"),
        ("exit 51\n", None, "access denied or the prompt was cancelled"),
        ("echo\n", None, "is empty or holds more than one word"),
        ("echo two words\n", None, "is empty or holds more than one word"),
    ],
)
def test_read_keychain_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str, key: str | None, problem: str
) -> None:
    from scopecraft.proxy.cloud_client import read_keychain_key

    _fake_security(tmp_path, monkeypatch, body)
    got, why = read_keychain_key("scopecraft-cloud")
    assert got == key
    assert problem in why and FAKE_KEY not in why


def test_an_unanswered_keychain_prompt_times_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scopecraft.proxy.cloud_client import read_keychain_key

    _fake_security(tmp_path, monkeypatch, "sleep 5\n")
    assert read_keychain_key("scopecraft-cloud", timeout=0.3) == (
        None,
        "the Keychain prompt was not answered within 0.3 s",
    )


def test_no_keychain_tool_means_no_key() -> None:
    """The shared test setup removes the tool, so no test reads the real Keychain."""
    from scopecraft.proxy.cloud_client import load_key

    loaded = load_key(CloudConfig())
    assert (loaded.key, loaded.source) == (None, "none")
    assert "not available here" in loaded.notes[0]


def test_the_variable_is_ignored_while_the_keychain_is_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scopecraft.proxy.cloud_client import load_key

    monkeypatch.setenv(
        "SCOPECRAFT_CLOUD_API_KEY", "gsk_FAKEenv000000000000000000000000000000000000000000000"
    )
    _fake_security(tmp_path, monkeypatch, "exit 44\n")
    loaded = load_key(CloudConfig())
    assert loaded.key is None  # no fallback to the readable environment
    assert any("is set in this terminal; it is not used" in note for note in loaded.notes)
