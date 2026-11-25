"""Tests for the local upstream client (proxy/upstream.py), against a mocked LM Studio."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest

from scopecraft.config.models import LocalConfig
from scopecraft.proxy.upstream import (
    MIN_OUTPUT_TOKENS,
    LocalClient,
    PreparedRequest,
    UpstreamError,
    estimate_prompt_tokens,
    prepare_local_request,
)

pytestmark = pytest.mark.anyio

ENDPOINT = "http://127.0.0.1:1234/v1"
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "read",
            "description": "Read a file",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
        },
    }
]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _local(**overrides: Any) -> LocalConfig:
    data: dict[str, Any] = {"endpoint": ENDPOINT, "model": "gemma-4-26b-a4b-it-qat-mlx"}
    data.update(overrides)
    return LocalConfig.model_validate(data)


def _body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": "scopecraft/anything",
        "messages": [{"role": "user", "content": "Explain x_acme_widget_order"}],
    }
    body.update(overrides)
    return body


# --- prepare_local_request -------------------------------------------------------------


def test_model_is_always_the_configured_local_model() -> None:
    prepared = prepare_local_request(_body(model="opencode/big-pickle"), _local())
    assert prepared.body["model"] == "gemma-4-26b-a4b-it-qat-mlx"


def test_caller_body_is_not_modified() -> None:
    body = _body(max_completion_tokens=32000)
    snapshot = json.dumps(body, sort_keys=True)
    prepare_local_request(body, _local(requestDefaults={"reasoning_effort": "none"}))
    assert json.dumps(body, sort_keys=True) == snapshot


def test_tools_and_messages_pass_through_unchanged() -> None:
    messages = [
        {"role": "system", "content": "You are helpful."},
        {"role": "user", "content": "Read the file"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "read", "arguments": '{"path":"a.js"}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": "var gr = new GlideRecord('task');"},
    ]
    body = _body(messages=messages, tools=TOOLS, tool_choice="auto", stream=True, temperature=0.2)
    out = prepare_local_request(body, _local()).body
    for key in ("messages", "tools", "tool_choice", "stream", "temperature"):
        assert out[key] == body[key]


def test_request_defaults_fill_only_missing_fields() -> None:
    local = _local(requestDefaults={"reasoning_effort": "none", "temperature": 0.1})
    out = prepare_local_request(_body(temperature=0.7), local).body
    assert out["reasoning_effort"] == "none"
    assert out["temperature"] == 0.7


def test_request_defaults_are_copied_not_shared() -> None:
    local = _local(requestDefaults={"stop": ["</done>"]})
    first = prepare_local_request(_body(), local).body
    first["stop"].append("mutated")
    assert prepare_local_request(_body(), local).body["stop"] == ["</done>"]


def test_large_output_request_is_clamped_to_fit_the_context() -> None:
    prepared = prepare_local_request(_body(max_completion_tokens=32000), _local())
    expected = 16384 - prepared.est_prompt_tokens
    assert prepared.clamped is True
    assert prepared.body["max_completion_tokens"] == expected
    assert prepared.max_tokens == expected
    assert "max_tokens" not in prepared.body


def test_both_limit_fields_are_clamped() -> None:
    prepared = prepare_local_request(_body(max_tokens=20000, max_completion_tokens=500), _local())
    assert prepared.body["max_completion_tokens"] == 500
    assert prepared.body["max_tokens"] == 16384 - prepared.est_prompt_tokens
    assert prepared.max_tokens == 500


def test_small_output_request_is_left_alone() -> None:
    prepared = prepare_local_request(_body(max_tokens=1000), _local())
    assert prepared.clamped is False
    assert prepared.body["max_tokens"] == 1000


def test_missing_limit_gets_one() -> None:
    prepared = prepare_local_request(_body(), _local())
    assert prepared.body["max_tokens"] == 16384 - prepared.est_prompt_tokens
    assert prepared.clamped is False


@pytest.mark.parametrize("value", [None, "32000", True])
def test_non_integer_limit_is_not_trusted(value: Any) -> None:
    prepared = prepare_local_request(_body(max_completion_tokens=value), _local())
    assert prepared.body["max_completion_tokens"] == value
    assert prepared.body["max_tokens"] == 16384 - prepared.est_prompt_tokens


def test_huge_prompt_keeps_the_minimum_output_and_is_not_refused() -> None:
    big = [{"role": "user", "content": "x" * (4 * 20000)}]
    prepared = prepare_local_request(_body(messages=big, max_tokens=4000), _local())
    assert prepared.est_prompt_tokens > 16384
    assert prepared.body["max_tokens"] == MIN_OUTPUT_TOKENS
    assert prepared.clamped is True


def test_estimate_counts_messages_and_tools() -> None:
    plain = estimate_prompt_tokens(_body())
    with_tools = estimate_prompt_tokens(_body(tools=TOOLS))
    assert 0 < plain < with_tools


# --- LocalClient ------------------------------------------------------------------------

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture
async def make_client() -> AsyncIterator[Callable[..., LocalClient]]:
    clients: list[LocalClient] = []

    def build(handler: Handler, **local: Any) -> LocalClient:
        client = LocalClient(_local(**local), transport=httpx.MockTransport(handler))
        clients.append(client)
        return client

    yield build
    for client in clients:
        await client.aclose()


def _prepared(**overrides: Any) -> PreparedRequest:
    return prepare_local_request(_body(**overrides), _local())


async def test_complete_posts_the_prepared_body(make_client: Callable[..., LocalClient]) -> None:
    seen: list[httpx.Request] = []
    reply = {"choices": [{"message": {"role": "assistant", "content": "hi"}}], "usage": {}}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=reply)

    prepared = _prepared(tools=TOOLS)
    assert await make_client(handler).complete(prepared) == reply
    assert str(seen[0].url) == f"{ENDPOINT}/chat/completions"
    assert json.loads(seen[0].content) == prepared.body
    assert seen[0].headers["user-agent"].startswith("scopecraft/")
    assert "authorization" not in seen[0].headers


async def test_unreachable_server(make_client: Callable[..., LocalClient]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(UpstreamError) as exc:
        await make_client(handler).complete(_prepared())
    assert exc.value.kind == "unreachable"
    assert exc.value.status == 502
    assert "not reachable at http://127.0.0.1:1234/v1" in exc.value.message
    assert "start LM Studio" in exc.value.message


async def test_timeout(make_client: Callable[..., LocalClient]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(UpstreamError) as exc:
        await make_client(handler, requestTimeoutSeconds=7).complete(_prepared())
    assert exc.value.kind == "timeout"
    assert exc.value.status == 504
    assert "within 7 s" in exc.value.message


@pytest.mark.parametrize(("upstream", "returned"), [(400, 400), (404, 502), (500, 502), (503, 502)])
async def test_error_status_is_reported_with_the_server_message(
    make_client: Callable[..., LocalClient], upstream: int, returned: int
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(upstream, json={"error": {"message": "context   length\nexceeded"}})

    with pytest.raises(UpstreamError) as exc:
        await make_client(handler).complete(_prepared())
    assert exc.value.kind == "upstream_status"
    assert exc.value.status == returned
    assert exc.value.upstream_status == upstream
    assert exc.value.message == (
        f"the local model server returned HTTP {upstream}: context length exceeded"
    )


async def test_long_error_message_is_shortened(make_client: Callable[..., LocalClient]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="E" * 5000)

    with pytest.raises(UpstreamError) as exc:
        await make_client(handler).complete(_prepared())
    assert len(exc.value.message) < 400
    assert exc.value.message.endswith("…")


@pytest.mark.parametrize("content", [b"not json", b"[1, 2]"])
async def test_reply_that_is_not_an_object(
    make_client: Callable[..., LocalClient], content: bytes
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=content)

    with pytest.raises(UpstreamError) as exc:
        await make_client(handler).complete(_prepared())
    assert exc.value.kind == "upstream_body"


SSE = (
    'data: {"choices":[{"delta":{"role":"assistant","content":"Hel"}}]}\n\n'
    'data: {"choices":[{"delta":{"content":"lo"}}]}\n\n'
    'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_1","type":"function",'
    '"function":{"name":"read","arguments":"{\\"path\\":\\"a.js\\"}"}}]}}]}\n\n'
    "data: [DONE]\n\n"
)


async def test_stream_yields_every_line_in_order(make_client: Callable[..., LocalClient]) -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(
            200, content=SSE.encode(), headers={"content-type": "text/event-stream"}
        )

    stream = await make_client(handler).open_stream(_prepared(stream=True, tools=TOOLS))
    lines = [line async for line in stream.lines()]
    assert "".join(lines) == SSE
    assert seen[0]["stream"] is True
    assert seen[0]["tools"] == TOOLS


async def test_stream_error_status_raises_before_any_line(
    make_client: Callable[..., LocalClient],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": "model not loaded"})

    with pytest.raises(UpstreamError) as exc:
        await make_client(handler).open_stream(_prepared(stream=True))
    assert exc.value.kind == "upstream_status"
    assert "model not loaded" in exc.value.message


async def test_stream_unreachable_raises_before_any_line(
    make_client: Callable[..., LocalClient],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(UpstreamError) as exc:
        await make_client(handler).open_stream(_prepared(stream=True))
    assert exc.value.kind == "unreachable"


class _BrokenStream(httpx.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b'data: {"choices":[{"delta":{"content":"Hel"}}]}\n\n'
        raise httpx.ReadError("connection reset")


async def test_stream_broken_part_way(make_client: Callable[..., LocalClient]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=_BrokenStream())

    stream = await make_client(handler).open_stream(_prepared(stream=True))
    received: list[str] = []
    with pytest.raises(UpstreamError) as exc:
        async for line in stream.lines():
            received.append(line)
    assert received[0].startswith("data: ")
    assert exc.value.kind == "stream_broken"
    assert "stopped part-way" in exc.value.message
