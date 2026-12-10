"""The cloud route through the whole proxy (M6 acceptance), against a mocked LM Studio and
a mocked cloud provider. Every test asserts what the cloud mock received, and when.

Synthetic data only (synthetic-test-data skill); the cloud key is fake.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest

from redaction_fixture import LEAK_PROFILE_YAML, PROJECT_ID
from scopecraft.config import registry as reg
from scopecraft.config.models import GlobalConfig
from scopecraft.proxy.app import CLOUD_HEADER, ROUTE_HEADER, TRIGGER_HEADER, create_app
from scopecraft.proxy.approval import PendingApproval
from scopecraft.proxy.cloud_route import CloudRuntime
from scopecraft.util import logging as sclog

pytestmark = pytest.mark.anyio

BASE = "http://127.0.0.1:8787"
FAKE_KEY = "gsk_FAKE0000000000000000000000000000000000000000000000000"
CLOUD_BASE = "https://api.cloud.example/v1"
MAIN, FB1 = "acme/remote-large", "acme/remote-small"
NO_CLOUD_ID = "globex-hr-9z9z"
CONFIDENTIAL = (
    "Fix x_acme_widget_order.u_acme_priority for Project Bluebird on acme-dev.service-now.example"
)
SEEDS = [
    "x_acme_widget_order",
    "u_acme_priority",
    "Project Bluebird",
    "acme-dev.service-now.example",
]
CORPUS = Path(__file__).resolve().parents[1] / "fixtures" / "leak_corpus"
CORPUS_SEEDS: dict[str, dict[str, list[str]]] = json.loads((CORPUS / "seeds.yaml").read_text())[
    "files"
]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


# --- fakes -----------------------------------------------------------------------------


def _reply(content: str) -> dict[str, Any]:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
    }


def _sse(*events: Any) -> bytes:
    return "".join(
        f"data: {e if isinstance(e, str) else json.dumps(e)}\n\n" for e in events
    ).encode()


def _delta(**delta: Any) -> dict[str, Any]:
    return {"id": "c", "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": delta}]}


Handler = Callable[[httpx.Request], httpx.Response]


@dataclass
class Fake:
    """A scripted server: handlers in order (the last one repeats); records requests."""

    handlers: list[Handler]
    requests: list[httpx.Request] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        handler = self.handlers.pop(0) if len(self.handlers) > 1 else self.handlers[0]
        return handler(request)

    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(r.content) for r in self.requests]


def ok_cloud(content: str = "Use <TABLE_1> with GlideRecord.") -> Handler:
    def handle(request: httpx.Request) -> httpx.Response:
        if json.loads(request.content).get("stream"):
            body = _sse(
                _delta(role="assistant"),
                _delta(content=content[:6]),
                _delta(content=content[6:]),
                "[DONE]",
            )
            return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json=_reply(content))

    return handle


def ok_local(request: httpx.Request) -> httpx.Response:
    if json.loads(request.content).get("stream"):
        body = _sse(_delta(role="assistant", content="local "), _delta(content="answer"), "[DONE]")
        return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})
    return httpx.Response(200, json=_reply("local answer"))


def local_down(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused", request=request)


def local_empty(request: httpx.Request) -> httpx.Response:
    if json.loads(request.content).get("stream"):
        body = _sse(_delta(role="assistant"), _delta(content=""), "[DONE]")
        return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})
    return httpx.Response(200, json=_reply(""))


class FakeClock:
    """Time that only moves when the code under test sleeps (retries, limits)."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds
        await asyncio.sleep(0)


class Approver:
    """Test front end: answers every approval with `answer`, or leaves it for the test."""

    def __init__(self, answer: bool | None) -> None:
        self.answer = answer
        self.asked: list[PendingApproval] = []
        self.runtime: CloudRuntime | None = None

    def on_new(self, pending: PendingApproval) -> None:
        self.asked.append(pending)
        if self.answer is not None and self.runtime is not None:
            asyncio.get_running_loop().call_soon(
                self.runtime.approvals.decide, pending.id, self.answer
            )


@dataclass
class Proxy:
    app: Any
    runtime: CloudRuntime
    cloud: Fake
    local: Fake
    approver: Approver
    root: Path

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url=BASE)


@pytest.fixture
def log_stream() -> Iterator[io.StringIO]:
    stream = io.StringIO()
    sclog.configure(stream)
    yield stream
    logging.getLogger(sclog.LOGGER_NAME).handlers.clear()


@pytest.fixture
def make(tmp_path: Path, log_stream: io.StringIO) -> Callable[..., Proxy]:
    def build(
        *,
        cloud: dict[str, Any] | None = None,
        cloud_handlers: list[Handler] | None = None,
        local_handlers: list[Handler] | None = None,
        answer: bool | None = True,
        key: str | None = FAKE_KEY,
        project: dict[str, Any] | None = None,
        profile: str = LEAK_PROFILE_YAML,
    ) -> Proxy:
        profile_path = tmp_path / "profiles" / "default.yaml"
        profile_path.parent.mkdir(parents=True, exist_ok=True)
        profile_path.write_text(profile)
        cloud_cfg = {"baseUrl": CLOUD_BASE, "model": MAIN, "fallbackModels": [FB1], **(cloud or {})}
        cfg = GlobalConfig.model_validate(
            {"cloud": cloud_cfg, "redaction": {"defaultProfile": str(profile_path)}}
        )
        registry = tmp_path / "projects.json"
        root = tmp_path / "acme-project"
        _write_project(root, PROJECT_ID, **{"allowCloud": True, **(project or {})})
        reg.register(PROJECT_ID, root, registry=registry)
        other = tmp_path / "globex-project"
        _write_project(other, NO_CLOUD_ID, allowCloud=False)
        reg.register(NO_CLOUD_ID, other, registry=registry)

        cloud_fake = Fake(cloud_handlers or [ok_cloud()])
        local_fake = Fake(local_handlers or [ok_local])

        clock = FakeClock()
        runtime = CloudRuntime.build(
            cfg,
            key=key,
            read_env_key=False,
            transport=httpx.MockTransport(cloud_fake),
            sleep=clock.sleep,
            clock=clock,
        )
        approver = Approver(answer)
        approver.runtime = runtime
        runtime.approvals.add_front_end(approver.on_new)
        app = create_app(
            cfg, transport=httpx.MockTransport(local_fake), registry=registry, cloud=runtime
        )
        return Proxy(app, runtime, cloud_fake, local_fake, approver, root)

    return build


def _write_project(root: Path, project_id: str, **values: Any) -> None:
    (root / ".scopecraft").mkdir(parents=True, exist_ok=True)
    data = {"projectId": project_id, "projectName": "Acme Widgets", **values}
    (root / ".scopecraft" / "project.json").write_text(json.dumps(data))


def _chat(
    text: str, *, stream: bool = False, history: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    messages = [{"role": "system", "content": "You help with ServiceNow."}, *(history or [])]
    messages.append({"role": "user", "content": text})
    return {
        "model": "scopecraft/any",
        "stream": stream,
        "messages": messages,
        "max_completion_tokens": 4096,
    }


def _url(project_id: str | None = PROJECT_ID) -> str:
    return f"/p/{project_id}/v1/chat/completions" if project_id else "/v1/chat/completions"


def _content(response: httpx.Response) -> str:
    if response.headers.get("content-type", "").startswith("text/event-stream"):
        text = ""
        for line in response.text.splitlines():
            if line.startswith("data: ") and line != "data: [DONE]":
                event = json.loads(line[6:])
                for choice in event.get("choices", []):
                    text += choice.get("delta", {}).get("content") or ""
        return text
    return str(response.json()["choices"][0]["message"]["content"])


def _no_seed_in(text: str, seeds: list[str] = SEEDS) -> None:
    lowered = text.lower()
    for seed in seeds:
        assert seed.lower() not in lowered, seed


# --- user_request ------------------------------------------------------------------------


@pytest.mark.parametrize("stream", [False, True])
async def test_cloud_marker_redacts_approves_sends_and_restores(
    make: Callable[..., Proxy], log_stream: io.StringIO, stream: bool
) -> None:
    proxy = make()
    async with proxy.client() as c:
        r = await c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}", stream=stream))
    assert r.status_code == 200, r.text
    assert (r.headers[ROUTE_HEADER], r.headers[CLOUD_HEADER], r.headers[TRIGGER_HEADER]) == (
        "cloud",
        "allowed",
        "user_request",
    )
    assert len(proxy.approver.asked) == 1
    assert proxy.local.requests == []
    sent = proxy.cloud.requests[0]
    _no_seed_in(sent.content.decode())
    body = json.loads(sent.content)
    assert body["model"] == MAIN and "/cloud" not in sent.content.decode()
    assert sent.headers["authorization"] == f"Bearer {FAKE_KEY}"
    # The reply's placeholder is restored for the agent.
    assert "x_acme_widget_order" in _content(r)
    _no_seed_in(log_stream.getvalue())
    assert "approval=approved" in log_stream.getvalue() and "red_table=" in log_stream.getvalue()


async def test_nothing_is_sent_before_approval(make: Callable[..., Proxy]) -> None:
    proxy = make(answer=None)
    async with proxy.client() as c:
        task = asyncio.create_task(c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}")))
        while not proxy.approver.asked:
            await asyncio.sleep(0.001)
        await asyncio.sleep(0.05)
        assert proxy.cloud.requests == []  # waiting for the user: nothing sent
        proxy.runtime.approvals.decide(proxy.approver.asked[0].id, True)
        r = await task
    assert r.status_code == 200 and len(proxy.cloud.requests) == 1


async def test_the_approval_shows_the_exact_payload_that_is_sent(
    make: Callable[..., Proxy],
) -> None:
    proxy = make(answer=None)
    async with proxy.client() as c:
        task = asyncio.create_task(c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}")))
        while not proxy.approver.asked:
            await asyncio.sleep(0.001)
        pending = proxy.approver.asked[0]
        shown = json.loads(json.dumps(pending.info.payload))
        assert pending.info.models == (MAIN, FB1)
        proxy.runtime.approvals.decide(pending.id, True)
        await task
    sent = proxy.cloud.bodies()[0]
    assert sent.pop("model") == MAIN
    assert sent == shown


@pytest.mark.parametrize("stream", [False, True])
async def test_denial_sends_nothing(make: Callable[..., Proxy], stream: bool) -> None:
    proxy = make(answer=False)
    async with proxy.client() as c:
        r = await c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}", stream=stream))
    assert r.status_code == 403 and r.json()["error"]["code"] == "approval_denied"
    assert "nothing was sent" in r.json()["error"]["message"]
    assert proxy.cloud.requests == [] and proxy.local.requests == []


async def test_timeout_sends_nothing(make: Callable[..., Proxy], log_stream: io.StringIO) -> None:
    proxy = make(answer=None)
    proxy.runtime.approvals.timeout_seconds = 0.05
    async with proxy.client() as c:
        r = await c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}"))
    assert r.status_code == 403 and r.json()["error"]["code"] == "approval_timeout"
    assert "cloud.approvalTimeoutSeconds" in r.json()["error"]["message"]
    assert proxy.cloud.requests == []
    assert "approval=timeout" in log_stream.getvalue()


async def test_no_front_end_means_nothing_is_sent(make: Callable[..., Proxy]) -> None:
    proxy = make()
    proxy.runtime.approvals._on_new.clear()
    async with proxy.client() as c:
        r = await c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}"))
    assert r.json()["error"]["code"] == "approval_error" and proxy.cloud.requests == []


async def test_approval_off_by_config_sends_and_logs_it(
    make: Callable[..., Proxy], log_stream: io.StringIO
) -> None:
    proxy = make(cloud={"requireApproval": False})
    async with proxy.client() as c:
        r = await c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}"))
    assert r.status_code == 200 and proxy.approver.asked == []
    _no_seed_in(proxy.cloud.requests[0].content.decode())
    assert "approval=skipped_by_config" in log_stream.getvalue()


async def test_cloud_marker_in_history_only_stays_local(make: Callable[..., Proxy]) -> None:
    proxy = make()
    history = [
        {"role": "user", "content": "/cloud design the integration"},
        {"role": "assistant", "content": "Here is a design."},
    ]
    async with proxy.client() as c:
        r = await c.post(_url(), json=_chat("rename the variable", history=history))
    assert r.headers[ROUTE_HEADER] == "local" and proxy.cloud.requests == []
    assert "/cloud" not in proxy.local.requests[0].content.decode()


# --- blocked cloud: provably no outbound call ----------------------------------------------


@pytest.mark.parametrize(
    ("url_id", "cloud", "code"),
    [
        (NO_CLOUD_ID, {}, "allow_cloud_false"),
        (None, {}, "no_project_id"),
        ("unknown-project-1", {}, "unknown_project"),
        (PROJECT_ID, {"enabled": False}, "cloud_disabled"),
    ],
)
async def test_blocked_cloud_never_reaches_the_cloud(
    make: Callable[..., Proxy], url_id: str | None, cloud: dict[str, Any], code: str
) -> None:
    proxy = make(cloud=cloud)
    async with proxy.client() as c:
        marker = await c.post(_url(url_id), json=_chat(f"/cloud {CONFIDENTIAL}"))
        keyword = await c.post(_url(url_id), json=_chat(f"architecture of {CONFIDENTIAL}"))
        big = await c.post(_url(url_id), json=_chat("x " * 40000))
    assert marker.status_code == 403 and marker.json()["error"]["code"] == code
    assert marker.headers[ROUTE_HEADER] == "none"
    assert keyword.status_code == 200 and keyword.headers[ROUTE_HEADER] == "local"
    assert keyword.headers[CLOUD_HEADER] == f"blocked; reason={code}"
    assert big.status_code == 403 and "local.maxContextTokens" in big.json()["error"]["message"]
    # The size is the cause, so the code names it; the block reason is still in the text.
    assert big.json()["error"]["code"] == "context_overflow"
    assert f"reason: {code}" in big.json()["error"]["message"]
    # The router's refusal text already carries the prefix: it must appear once only.
    for refused in (marker, big):
        message = refused.json()["error"]["message"]
        assert message.startswith("scopecraft proxy: ")
        assert message.count("scopecraft proxy:") == 1
    assert proxy.cloud.requests == [] and proxy.approver.asked == []


@pytest.mark.parametrize("url_id", [NO_CLOUD_ID, None])
async def test_local_error_with_cloud_blocked_stays_a_local_error(
    make: Callable[..., Proxy], url_id: str | None
) -> None:
    proxy = make(local_handlers=[local_down])
    async with proxy.client() as c:
        r = await c.post(_url(url_id), json=_chat("hello"))
    assert r.status_code == 502 and r.json()["error"]["code"] == "unreachable"
    assert proxy.cloud.requests == []


async def test_missing_key_blocks(make: Callable[..., Proxy]) -> None:
    proxy = make(key=None)
    async with proxy.client() as c:
        r = await c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}"))
    assert r.status_code == 403 and r.json()["error"]["code"] == "cloud_no_key"
    assert proxy.cloud.requests == []


async def test_disallowed_models_block(make: Callable[..., Proxy]) -> None:
    proxy = make(project={"allowedCloudModels": ["acme/other-model"]})
    async with proxy.client() as c:
        r = await c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}"))
    assert r.json()["error"]["code"] == "no_allowed_model" and proxy.cloud.requests == []


async def test_allowed_models_narrow_what_is_sent(make: Callable[..., Proxy]) -> None:
    proxy = make(project={"allowedCloudModels": [FB1]})
    async with proxy.client() as c:
        r = await c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}"))
    assert r.status_code == 200
    assert [b["model"] for b in proxy.cloud.bodies()] == [FB1]


# --- other triggers -----------------------------------------------------------------------


async def test_keyword_goes_to_the_cloud(make: Callable[..., Proxy]) -> None:
    proxy = make()
    async with proxy.client() as c:
        r = await c.post(_url(), json=_chat(f"Give me a design review of {CONFIDENTIAL}"))
    assert r.headers[TRIGGER_HEADER] == "complex_architecture"
    assert len(proxy.cloud.requests) == 1 and proxy.local.requests == []


async def test_overflow_goes_to_the_cloud(make: Callable[..., Proxy]) -> None:
    proxy = make(cloud={"maxTokensPerMinute": 30000, "maxTokensPerDay": 300000})
    async with proxy.client() as c:
        r = await c.post(_url(), json=_chat("y " * 34000))
    assert r.status_code == 200 and r.headers[TRIGGER_HEADER] == "context_overflow"
    assert proxy.cloud.bodies()[0]["max_completion_tokens"] == 4096  # passed unchanged


async def test_too_large_for_the_plan_is_refused_before_approval(
    make: Callable[..., Proxy],
) -> None:
    proxy = make()
    async with proxy.client() as c:
        r = await c.post(_url(), json=_chat("y " * 34000))
    assert r.status_code == 413 and r.json()["error"]["code"] == "too_large_minute"
    assert proxy.approver.asked == [] and proxy.cloud.requests == []


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("local", [local_down, local_empty])
async def test_local_error_goes_to_the_cloud(
    make: Callable[..., Proxy], stream: bool, local: Handler
) -> None:
    proxy = make(local_handlers=[local])
    async with proxy.client() as c:
        r = await c.post(_url(), json=_chat(CONFIDENTIAL, stream=stream))
    assert r.status_code == 200, r.text
    assert r.headers[TRIGGER_HEADER] == "local_error"
    assert r.headers["X-Scopecraft-Route"] == "cloud"  # not the first, local decision
    assert len(proxy.local.requests) == 1 and len(proxy.cloud.requests) == 1
    _no_seed_in(proxy.cloud.requests[0].content.decode())


async def test_local_answer_is_not_sent_to_the_cloud(make: Callable[..., Proxy]) -> None:
    proxy = make()
    async with proxy.client() as c:
        r = await c.post(_url(), json=_chat("hello", stream=True))
    assert _content(r) == "local answer" and proxy.cloud.requests == []


async def test_local_error_trigger_off(make: Callable[..., Proxy]) -> None:
    proxy = make(cloud={"triggers": ["user_request"]}, local_handlers=[local_down])
    async with proxy.client() as c:
        r = await c.post(_url(), json=_chat("hello"))
    assert r.status_code == 502 and proxy.cloud.requests == []


# --- provider failures: backoff and fallback, without leaking content -----------------------


def _status(code: int, body: str = "", **headers: str) -> Handler:
    return lambda _r: httpx.Response(code, text=body, headers=headers)


def _timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("slow", request=request)


@pytest.mark.parametrize(
    ("handlers", "models", "status"),
    [
        ([_status(429, **{"retry-after": "1"}), ok_cloud()], [MAIN, MAIN], 200),
        ([_status(429), _status(429), ok_cloud()], [MAIN, MAIN, FB1], 200),
        ([_status(403, "model not enabled"), ok_cloud()], [MAIN, FB1], 200),
        ([_timeout, ok_cloud()], [MAIN, FB1], 200),
        ([_status(403, "error code: 1010")], [MAIN], 502),
        ([_timeout, _timeout], [MAIN, FB1], 504),
    ],
)
async def test_backoff_and_fallback(
    make: Callable[..., Proxy],
    log_stream: io.StringIO,
    handlers: list[Handler],
    models: list[str],
    status: int,
) -> None:
    proxy = make(cloud_handlers=handlers)
    async with proxy.client() as c:
        r = await c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}"))
    assert r.status_code == status, r.text
    assert [b["model"] for b in proxy.cloud.bodies()] == models
    assert len(proxy.approver.asked) == 1  # one approval covers the retry and fallback
    for body in proxy.cloud.requests:
        _no_seed_in(body.content.decode())
    _no_seed_in(r.text if status != 200 else "")
    _no_seed_in(log_stream.getvalue())
    assert FAKE_KEY not in log_stream.getvalue() and FAKE_KEY not in r.text


async def test_limiter_never_exceeds_requests_per_minute(make: Callable[..., Proxy]) -> None:
    proxy = make(cloud={"maxRequestsPerMinute": 2, "requireApproval": False})
    async with proxy.client() as c:
        results = [await c.post(_url(), json=_chat(f"/cloud question {i}")) for i in range(2)]
        proxy.runtime.client.cloud = proxy.runtime.client.cloud.model_copy(
            update={"request_timeout_seconds": 1}
        )
        third = await c.post(_url(), json=_chat("/cloud question 3"))
    assert [r.status_code for r in results] == [200, 200]
    assert third.status_code == 429 and third.json()["error"]["code"] == "limit_wait_timeout"
    assert len(proxy.cloud.requests) == 2


# --- reply handling -------------------------------------------------------------------------


async def test_unknown_placeholder_in_a_tool_call_is_not_passed_on(
    make: Callable[..., Proxy],
) -> None:
    message = {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {
                    "name": "edit",
                    "arguments": json.dumps({"new": "current.<FIELD_9> = 1"}),
                },
            }
        ],
    }
    reply = {"choices": [{"index": 0, "message": message, "finish_reason": "tool_calls"}]}
    proxy = make(cloud_handlers=[lambda _r: httpx.Response(200, json=reply)])
    async with proxy.client() as c:
        r = await c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}"))
    assert r.status_code == 502 and r.json()["error"]["code"] == "cloud_reply_unknown_placeholder"


async def test_streamed_tool_call_is_restored(make: Callable[..., Proxy]) -> None:
    args = json.dumps({"path": "a.js", "new": "new GlideRecord('<TABLE_1>')"})
    pieces = [args[i : i + 5] for i in range(0, len(args), 5)]
    events: list[Any] = [
        _delta(
            role="assistant",
            tool_calls=[
                {
                    "index": 0,
                    "id": "call_x",
                    "type": "function",
                    "function": {"name": "edit", "arguments": ""},
                }
            ],
        )
    ]
    events += [_delta(tool_calls=[{"index": 0, "function": {"arguments": p}}]) for p in pieces]
    events += [
        {"id": "c", "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
        "[DONE]",
    ]

    def handler(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=_sse(*events), headers={"content-type": "text/event-stream"}
        )

    proxy = make(cloud_handlers=[handler])
    async with proxy.client() as c:
        r = await c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}", stream=True))
    out = ""
    for line in r.text.splitlines():
        if line.startswith("data: {"):
            for choice in json.loads(line[6:])["choices"]:
                for call in choice.get("delta", {}).get("tool_calls") or []:
                    out += call["function"].get("arguments", "")
    assert json.loads(out)["new"] == "new GlideRecord('x_acme_widget_order')"
    assert r.text.rstrip().endswith("data: [DONE]")


# --- duplicates (Q7) -------------------------------------------------------------------------


async def test_identical_pending_requests_share_one_approval_and_one_send(
    make: Callable[..., Proxy], log_stream: io.StringIO
) -> None:
    proxy = make(answer=None)
    body = _chat(f"/cloud {CONFIDENTIAL}", stream=True)
    async with proxy.client() as c:
        first = asyncio.create_task(c.post(_url(), json=body))
        while not proxy.approver.asked:
            await asyncio.sleep(0.001)
        second = asyncio.create_task(c.post(_url(), json=body))
        await asyncio.sleep(0.05)
        assert len(proxy.approver.asked) == 1
        proxy.runtime.approvals.decide(proxy.approver.asked[0].id, True)
        r1, r2 = await first, await second
    assert len(proxy.cloud.requests) == 1
    assert _content(r1) == _content(r2) and "x_acme_widget_order" in _content(r1)
    assert "joined=true" in log_stream.getvalue()


async def test_different_requests_are_asked_separately(make: Callable[..., Proxy]) -> None:
    proxy = make()
    async with proxy.client() as c:
        await c.post(_url(), json=_chat("/cloud first"))
        await c.post(_url(), json=_chat("/cloud second"))
    assert len(proxy.approver.asked) == 2 and len(proxy.cloud.requests) == 2


# --- redaction blocks ---------------------------------------------------------------------


async def test_placeholder_in_input_blocks(make: Callable[..., Proxy]) -> None:
    proxy = make()
    async with proxy.client() as c:
        r = await c.post(_url(), json=_chat("/cloud what is <TABLE_3>?"))
    assert r.status_code == 403 and r.json()["error"]["code"] == "redaction_placeholder_in_input"
    assert proxy.cloud.requests == [] and proxy.approver.asked == []


async def test_map_not_git_ignored_blocks(make: Callable[..., Proxy]) -> None:
    import subprocess

    proxy = make()
    subprocess.run(["git", "init", "-q", str(proxy.root)], check=True)
    async with proxy.client() as c:
        r = await c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}"))
    assert r.json()["error"]["code"] == "redaction_map_not_ignored"
    assert proxy.cloud.requests == []


async def test_invalid_profile_blocks(make: Callable[..., Proxy]) -> None:
    proxy = make(profile="version: 1\nterms: [Acme Widgets]\nunknownKey: 1\n")
    async with proxy.client() as c:
        r = await c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}"))
    assert r.json()["error"]["code"] == "redaction_profile_error"
    assert proxy.cloud.requests == []


@pytest.mark.parametrize("name", sorted(CORPUS_SEEDS))
async def test_leak_corpus_through_the_proxy(make: Callable[..., Proxy], name: str) -> None:
    proxy = make(cloud={"maxTokensPerMinute": 30000, "maxTokensPerDay": 300000})
    text = (CORPUS / name).read_text()
    seeds = [s for key in ("identifiers", "terms", "secrets") for s in CORPUS_SEEDS[name][key]]
    async with proxy.client() as c:
        r = await c.post(_url(), json=_chat(f"/cloud Review this file:\n{text}"))
    assert r.status_code == 200, r.text
    _no_seed_in(proxy.cloud.requests[0].content.decode(), seeds)
    _no_seed_in(json.dumps(proxy.cloud.bodies()[0], ensure_ascii=False), seeds)


# --- cross-site guard -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("headers", "status", "code"),
    [
        ({"Origin": "https://evil.example"}, 403, "bad_origin"),
        ({"Origin": "null"}, 403, "bad_origin"),
        ({"Content-Type": "text/plain"}, 415, "bad_content_type"),
        ({"Content-Type": "application/x-www-form-urlencoded"}, 415, "bad_content_type"),
    ],
)
async def test_cross_site_requests_are_refused(
    make: Callable[..., Proxy], headers: dict[str, str], status: int, code: str
) -> None:
    proxy = make()
    async with proxy.client() as c:
        r = await c.post(
            _url(),
            content=json.dumps(_chat(f"/cloud {CONFIDENTIAL}")),
            headers={"Content-Type": "application/json", **headers},
        )
    assert r.status_code == status and r.json()["error"]["code"] == code
    assert proxy.cloud.requests == [] and proxy.local.requests == []


@pytest.mark.parametrize("origin", [None, "http://localhost:3000", "http://127.0.0.1:8787"])
async def test_agents_and_loopback_origins_are_accepted(
    make: Callable[..., Proxy], origin: str | None
) -> None:
    proxy = make()
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if origin:
        headers["Origin"] = origin
    async with proxy.client() as c:
        r = await c.post(_url(), content=json.dumps(_chat("hello")), headers=headers)
    assert r.status_code == 200


# --- /cloud/status (for scopecraft doctor) -----------------------------------------------------


def _models_list(*ids: str) -> Handler:
    return lambda _r: httpx.Response(200, json={"data": [{"id": i} for i in ids]})


async def test_cloud_status_lists_models_and_usage_without_the_key(
    make: Callable[..., Proxy],
) -> None:
    proxy = make(cloud_handlers=[_models_list(MAIN)])
    async with proxy.client() as c:
        r = await c.get("/cloud/status")
    assert r.status_code == 200
    data = r.json()
    assert data["keyPresent"] is True and data["models"] == [MAIN, FB1]
    assert data["modelList"]["listed"] == {MAIN: True, FB1: False}
    assert data["usage"]["maxTokensPerDay"] == 200000
    assert FAKE_KEY not in r.text
    req = proxy.cloud.requests[0]
    assert req.method == "GET" and req.url.path.endswith("/models") and req.content == b""


async def test_cloud_status_without_a_key_calls_nobody(make: Callable[..., Proxy]) -> None:
    proxy = make(key=None)
    async with proxy.client() as c:
        data = (await c.get("/cloud/status")).json()
    assert data["keyPresent"] is False and data["modelList"] is None
    assert proxy.cloud.requests == []


async def test_cloud_status_refuses_web_pages(make: Callable[..., Proxy]) -> None:
    proxy = make()
    async with proxy.client() as c:
        r = await c.get("/cloud/status", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and proxy.cloud.requests == []


async def test_provider_413_reaches_the_agent_as_413(make: Callable[..., Proxy]) -> None:
    proxy = make(cloud_handlers=[_status(413, "Request too large on tokens per minute")])
    async with proxy.client() as c:
        r = await c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}"))
    assert r.status_code == 413 and r.json()["error"]["code"] == "cloud_too_large"
    assert len(proxy.cloud.requests) == 1


async def test_agent_answer_length_is_passed_unchanged(make: Callable[..., Proxy]) -> None:
    proxy = make()
    async with proxy.client() as c:
        await c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}"))
    assert proxy.cloud.bodies()[0]["max_completion_tokens"] == 4096


TEMPLATE_AGENTS = Path(__file__).resolve().parents[2] / "templates" / "AGENTS.md"


def test_agents_template_holds_no_placeholder_shaped_text() -> None:
    # OpenCode sends AGENTS.md in every system prompt; placeholder-shaped text there
    # blocked every cloud request (found in the M6 Mac check, 2026-11-28).
    import re

    assert not re.search(r"<[A-Z]{2,10}_[0-9]{1,9}>", TEMPLATE_AGENTS.read_text())


async def test_cloud_works_with_the_agents_template_as_system_prompt(
    make: Callable[..., Proxy],
) -> None:
    proxy = make()
    body = _chat(f"/cloud {CONFIDENTIAL}")
    body["messages"][0] = {"role": "system", "content": TEMPLATE_AGENTS.read_text()}
    async with proxy.client() as c:
        r = await c.post(_url(), json=body)
    assert r.status_code == 200, r.text
    _no_seed_in(proxy.cloud.requests[0].content.decode())


def test_agents_template_stays_small() -> None:
    # It is sent with every request: at 16 KB (~4,000 tokens) the first OpenCode
    # request did not fit a free plan's 8,000 tokens a minute (M6 Mac check, Q9).
    assert len(TEMPLATE_AGENTS.read_bytes()) <= 7000


# --- security review fixes (M6, d3498d2..HEAD) ------------------------------------------


@pytest.mark.parametrize("site", ["cross-site", "same-site"])
async def test_cloud_status_refuses_cross_site_fetches(
    make: Callable[..., Proxy], site: str
) -> None:
    # A simple cross-site GET carries no Origin; Sec-Fetch-Site still marks it.
    proxy = make(cloud_handlers=[_models_list(MAIN)])
    async with proxy.client() as c:
        r = await c.get("/cloud/status", headers={"Sec-Fetch-Site": site})
        ok = await c.get("/cloud/status", headers={"Sec-Fetch-Site": "none"})
    assert r.status_code == 403 and ok.status_code == 200
    assert len(proxy.cloud.requests) == 1  # only the allowed call listed the models


async def test_project_turned_off_during_approval_sends_nothing(
    make: Callable[..., Proxy],
) -> None:
    proxy = make(answer=None)
    async with proxy.client() as c:
        task = asyncio.create_task(c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}")))
        while not proxy.approver.asked:
            await asyncio.sleep(0.001)
        # The user switches the project to local-only while the approval is open.
        _write_project(proxy.root, PROJECT_ID, allowCloud=False)
        proxy.runtime.approvals.decide(proxy.approver.asked[0].id, True)
        r = await task
    assert r.status_code == 403 and r.json()["error"]["code"] == "allow_cloud_false"
    assert "nothing was sent" in r.json()["error"]["message"]
    assert proxy.cloud.requests == []


async def test_requests_differing_only_in_a_secret_are_not_joined(
    make: Callable[..., Proxy],
) -> None:
    proxy = make(answer=None, cloud_handlers=[ok_cloud("Rotate <SECRET_1> now.")])
    first = _chat('/cloud why does SCOPECRAFT_CLOUD_API_KEY="gsk_FAKE' + "a" * 48 + '" fail?')
    second = _chat('/cloud why does SCOPECRAFT_CLOUD_API_KEY="gsk_FAKE' + "b" * 48 + '" fail?')
    async with proxy.client() as c:
        t1 = asyncio.create_task(c.post(_url(), json=first))
        while len(proxy.approver.asked) < 1:
            await asyncio.sleep(0.001)
        t2 = asyncio.create_task(c.post(_url(), json=second))
        for _ in range(2000):  # a joined request never asks: fail instead of hanging
            if len(proxy.approver.asked) >= 2:
                break
            await asyncio.sleep(0.001)
        if len(proxy.approver.asked) < 2:
            t1.cancel()
            t2.cancel()
            pytest.fail("the second request joined the first one (one approval for two secrets)")
        for pending in proxy.approver.asked:
            proxy.runtime.approvals.decide(pending.id, True)
        r1, r2 = await t1, await t2
    assert len(proxy.cloud.requests) == 2
    assert "a" * 48 in _content(r1) and "b" * 48 not in _content(r1)
    assert "b" * 48 in _content(r2) and "a" * 48 not in _content(r2)


async def test_model_removed_during_approval_is_not_tried(make: Callable[..., Proxy]) -> None:
    # Security re-review (M6): only models allowed both before and after approval.
    proxy = make(answer=None, cloud_handlers=[_status(503), _status(503), ok_cloud()])
    async with proxy.client() as c:
        task = asyncio.create_task(c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}")))
        while not proxy.approver.asked:
            await asyncio.sleep(0.001)
        assert proxy.approver.asked[0].info.models == (MAIN, FB1)
        # The user narrows the project to the main model while the approval is open.
        _write_project(proxy.root, PROJECT_ID, allowCloud=True, allowedCloudModels=[MAIN])
        proxy.runtime.approvals.decide(proxy.approver.asked[0].id, True)
        r = await task
    assert [b["model"] for b in proxy.cloud.bodies()] == [MAIN, MAIN]  # no fallback
    assert r.status_code == 502


async def test_all_models_removed_during_approval_sends_nothing(
    make: Callable[..., Proxy],
) -> None:
    proxy = make(answer=None)
    async with proxy.client() as c:
        task = asyncio.create_task(c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}")))
        while not proxy.approver.asked:
            await asyncio.sleep(0.001)
        _write_project(proxy.root, PROJECT_ID, allowCloud=True, allowedCloudModels=["acme/other"])
        proxy.runtime.approvals.decide(proxy.approver.asked[0].id, True)
        r = await task
    assert r.status_code == 403 and r.json()["error"]["code"] == "no_allowed_model"
    assert proxy.cloud.requests == []


# --- weakened project settings (M9 threat review F2) -----------------------------------


def _weaker_profile() -> str:
    """The leak profile without one term: what a steered agent might write."""
    assert "Project Bluebird, " in LEAK_PROFILE_YAML
    return LEAK_PROFILE_YAML.replace("Project Bluebird, ", "")


async def test_weakened_profile_blocks_the_cloud_until_restart(
    make: Callable[..., Proxy], tmp_path: Path, log_stream: io.StringIO
) -> None:
    proxy = make()
    async with proxy.client() as c:
        first = await c.post(_url(), json=_chat("How do I query incidents?"))  # local
        assert first.status_code == 200 and proxy.cloud.requests == []
        (tmp_path / "profiles" / "default.yaml").write_text(_weaker_profile())
        r = await c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}"))
        local = await c.post(_url(), json=_chat("And for problems?"))
    assert r.status_code == 403
    error = r.json()["error"]
    assert error["code"] == "settings_weakened"
    assert r.headers[CLOUD_HEADER] == "blocked; reason=settings_weakened"
    assert "1 terms fewer in the redaction profile" in error["message"]
    assert "restart the proxy" in error["message"]
    _no_seed_in(error["message"])
    assert proxy.cloud.requests == [] and proxy.approver.asked == []
    assert local.status_code == 200  # the local route is not affected
    assert "reason=settings_weakened" in log_stream.getvalue()
    # A restarted proxy (a new runtime) accepts the settings as they are now.
    restarted = make(profile=_weaker_profile())
    async with restarted.client() as c:
        again = await c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}"))
    assert again.status_code == 200, again.text
    assert len(restarted.cloud.requests) == 1


async def test_project_made_non_confidential_blocks_the_cloud(
    make: Callable[..., Proxy],
) -> None:
    proxy = make()
    async with proxy.client() as c:
        await c.post(_url(), json=_chat("How do I query incidents?"))
        _write_project(proxy.root, PROJECT_ID, allowCloud=True, isConfidential=False)
        r = await c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}"))
    assert r.status_code == 403 and r.json()["error"]["code"] == "settings_weakened"
    assert "isConfidential changed to false" in r.json()["error"]["message"]
    assert proxy.cloud.requests == []


async def test_cloud_turned_on_after_the_first_request_needs_a_restart(
    make: Callable[..., Proxy],
) -> None:
    proxy = make(project={"allowCloud": False})  # as the proxy saw it at start
    async with proxy.client() as c:
        first = await c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}"))
        assert first.json()["error"]["code"] == "allow_cloud_false"
        _write_project(proxy.root, PROJECT_ID, allowCloud=True)
        r = await c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}"))
    assert r.status_code == 403 and r.json()["error"]["code"] == "settings_weakened"
    assert proxy.cloud.requests == []


async def test_settings_weakened_during_approval_send_nothing(
    make: Callable[..., Proxy], tmp_path: Path
) -> None:
    proxy = make(answer=None)
    async with proxy.client() as c:
        task = asyncio.create_task(c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}")))
        while not proxy.approver.asked:
            await asyncio.sleep(0.001)
        (tmp_path / "profiles" / "default.yaml").write_text(_weaker_profile())
        proxy.runtime.approvals.decide(proxy.approver.asked[0].id, True)
        r = await task
    assert r.status_code == 403 and r.json()["error"]["code"] == "settings_weakened"
    assert "nothing was sent" in r.json()["error"]["message"]
    assert proxy.cloud.requests == []


async def test_the_approval_shows_the_redaction_settings_and_stronger_changes(
    make: Callable[..., Proxy], tmp_path: Path
) -> None:
    proxy = make()
    async with proxy.client() as c:
        await c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}"))
        stronger = LEAK_PROFILE_YAML.replace("terms: [", "terms: [Initech Payroll, ")
        (tmp_path / "profiles" / "default.yaml").write_text(stronger)
        r = await c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL} again"))
    assert r.status_code == 200, r.text
    first, second = (pending.info.settings for pending in proxy.approver.asked)
    assert first[0].startswith("redaction: confidential project; profile ")
    assert "4 terms, 4 term words" in first[0] and len(first) == 1
    assert "5 terms, 4 term words" in second[0]
    assert second[1].endswith("(not weaker): 1 more terms")


# --- log review (M9 step 5) -------------------------------------------------------------


def _cloud_call_line(log: str) -> dict[str, str]:
    lines = [line for line in log.splitlines() if "event=cloud_call" in line]
    assert len(lines) == 1, lines
    return dict(part.split("=", 1) for part in lines[0].split()[1:])


async def test_cloud_call_logs_the_approval_wait_and_the_provider_time_apart(
    make: Callable[..., Proxy], log_stream: io.StringIO
) -> None:
    proxy = make(answer=None)
    async with proxy.client() as c:
        task = asyncio.create_task(c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}")))
        while not proxy.approver.asked:
            await asyncio.sleep(0.001)
        await asyncio.sleep(0.12)  # the user takes a moment
        proxy.runtime.approvals.decide(proxy.approver.asked[0].id, True)
        assert (await task).status_code == 200
    line = _cloud_call_line(log_stream.getvalue())
    approval, provider, total = (int(line[k]) for k in ("approval_ms", "provider_ms", "latency_ms"))
    assert approval >= 100
    assert provider < approval and approval + provider <= total + 1


async def test_a_denied_request_logs_no_provider_time(
    make: Callable[..., Proxy], log_stream: io.StringIO
) -> None:
    proxy = make(answer=False)
    async with proxy.client() as c:
        await c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}"))
    line = _cloud_call_line(log_stream.getvalue())
    assert line["approval"] == "denied" and "approval_ms" in line
    assert "provider_ms" not in line


def _echo(code: int) -> Handler:
    """A provider error whose text repeats the whole request (the worst case for a log)."""
    return lambda r: httpx.Response(code, text=r.content.decode())


class _Exploding:
    """A StreamFilter stand-in that fails part-way, with request text in its message."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.lines = 0

    def __call__(self, _blocks: Any) -> _Exploding:
        return self

    def process(self, line: str) -> list[str]:
        self.lines += 1
        if self.lines > 1:
            raise ValueError(f"cannot filter {self.text}")
        return [line]

    def finish(self) -> list[str]:
        return []


LEAK_PATHS = (
    "cloud_ok",
    "cloud_ok_stream",
    "denied",
    "timeout",
    "provider_429",
    "provider_403",
    "provider_413",
    "provider_timeout",
    "local_error_to_cloud",
    "local_error_local_only",
    "redaction_blocked",
    "handler_exception",
    "stream_exception",
)


@pytest.mark.parametrize("path", LEAK_PATHS)
@pytest.mark.parametrize("name", sorted(CORPUS_SEEDS))
async def test_no_log_line_or_terminal_output_holds_content(
    make: Callable[..., Proxy],
    log_stream: io.StringIO,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    path: str,
) -> None:
    """M9 log review: the leak corpus through every route and error path. Nothing the
    proxy, uvicorn, httpx, asyncio or any other logger writes, and nothing printed to
    stdout or stderr, holds a seeded name, a fake secret or the cloud key."""
    caplog.set_level(logging.DEBUG)
    text = (CORPUS / name).read_text()
    seeds = [s for key in ("identifiers", "terms", "secrets") for s in CORPUS_SEEDS[name][key]]
    limits = {"maxTokensPerMinute": 30000, "maxTokensPerDay": 300000}
    options: dict[str, Any] = {"cloud": limits}
    message, url, stream = f"/cloud Review this file:\n{text}", _url(), False
    if path == "cloud_ok_stream":
        stream = True
    elif path == "denied":
        options["answer"] = False
    elif path == "timeout":
        options["answer"] = None
    elif path.startswith("provider_") and path != "provider_timeout":
        options["cloud_handlers"] = [_echo(int(path.rsplit("_", 1)[1]))]
    elif path == "provider_timeout":
        options["cloud_handlers"] = [_timeout]
    elif path == "local_error_to_cloud":
        options["local_handlers"] = [local_down]
        message = f"Review this file:\n{text}"
    elif path == "local_error_local_only":
        options["local_handlers"] = [local_down]
        message, url = f"Review this file:\n{text}", _url(NO_CLOUD_ID)
    elif path == "redaction_blocked":
        message += "\nAlso see <TABLE_77>."  # placeholder-shaped input blocks redaction
    elif path == "handler_exception":
        message = f"Review this file:\n{text}"

        def explode(*_args: Any, **_kwargs: Any) -> Any:
            raise ValueError(f"cannot prepare {text}")

        monkeypatch.setattr("scopecraft.proxy.app.prepare", explode)
    elif path == "stream_exception":
        message, stream = f"Review this file:\n{text}", True
        monkeypatch.setattr("scopecraft.proxy.app.StreamFilter", _Exploding(text))

    proxy = make(**options)
    if path == "timeout":
        proxy.runtime.approvals.timeout_seconds = 0.05
    async with proxy.client() as c:  # an exception escaping the app would raise here
        r = await c.post(url, json=_chat(message, stream=stream))

    if path in {"handler_exception", "stream_exception"}:
        assert ("ValueError" in r.text) and ("internal" in r.text)
        _no_seed_in(r.text, seeds)
        assert "error=internal" in log_stream.getvalue()
    captured = capsys.readouterr()
    written = "\n".join(
        [log_stream.getvalue(), caplog.text, captured.out, captured.err]
        + [record.getMessage() for record in caplog.records]
    )
    # Project ids are logged by design; the fixture's ids are made of company words,
    # real ones are random (`p-` + 8 characters, D16), so they are masked here.
    written = written.replace(PROJECT_ID, "<id>").replace(NO_CLOUD_ID, "<id>")
    _no_seed_in(written, [*seeds, FAKE_KEY])
    assert "Traceback" not in written


async def test_a_profile_swapped_between_reads_is_judged_by_what_redaction_used(
    make: Callable[..., Proxy], monkeypatch: pytest.MonkeyPatch
) -> None:
    """M9 security review, finding 1: the guard read the profile file, then redaction
    read it again. A swap loop could make the guard see the full profile and redaction a
    weakened one; with approval off that request went out with company terms."""
    from scopecraft.redaction.profile import parse_profile

    proxy = make(cloud={"requireApproval": False})
    async with proxy.client() as c:
        await c.post(_url(), json=_chat("How do I query incidents?"))  # first seen: full
        weaker = parse_profile(_weaker_profile(), Path("default.yaml"))
        # The file on disk stays full; only redaction's own read sees the weaker one.
        monkeypatch.setattr("scopecraft.redaction.engine.load_profile", lambda _path: weaker)
        r = await c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}"))
    assert r.status_code == 403 and r.json()["error"]["code"] == "settings_weakened"
    assert "1 terms fewer" in r.json()["error"]["message"]
    assert proxy.cloud.requests == []


async def test_a_project_registered_after_start_is_marked_in_the_approval(
    make: Callable[..., Proxy], tmp_path: Path
) -> None:
    """M9 security review, finding 2: a project the agent registers while the proxy runs
    has no earlier settings to compare with, so its approval says so plainly."""
    proxy = make(answer=False)
    late_id = "initech-ops-3c4d"
    late_root = tmp_path / "initech-project"
    _write_project(late_root, late_id, allowCloud=True, isConfidential=False)
    reg.register(late_id, late_root, registry=tmp_path / "projects.json")
    async with proxy.client() as c:
        await c.post(_url(late_id), json=_chat(f"/cloud {CONFIDENTIAL}"))
        await c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}"))
    late, known = (pending.info for pending in proxy.approver.asked)
    assert late.project_id == late_id and known.project_id == PROJECT_ID
    assert late.settings[0].startswith("NEW PROJECT: not recorded when this proxy started")
    assert "NOT confidential" in late.settings[1]
    assert not any("NEW PROJECT" in line for line in known.settings)
    assert proxy.cloud.requests == []  # both denied


async def test_a_slow_settings_check_does_not_stall_other_requests(
    make: Callable[..., Proxy], monkeypatch: pytest.MonkeyPatch
) -> None:
    """M9 security review 2, finding 1: the guard reads files the agent can point
    anywhere (a stalled mount, a FIFO); it runs off the event loop, so /health and other
    requests are still answered while it waits."""
    import time

    from scopecraft.proxy.settings_guard import SettingsGuard

    proxy = make()
    original = SettingsGuard.check

    def slow(self: SettingsGuard, *args: Any, **kwargs: Any) -> Any:
        time.sleep(0.8)  # a blocking read, as a stalled file would be
        return original(self, *args, **kwargs)

    monkeypatch.setattr(SettingsGuard, "check", slow)
    async with proxy.client() as c:
        started = time.monotonic()
        chat = asyncio.create_task(c.post(_url(), json=_chat("How do I query incidents?")))
        await asyncio.sleep(0.05)  # the chat request is now inside the slow check
        health = await c.get("/health")
        # On the event loop the check would block this coroutine too, for 0.8 s.
        waited = time.monotonic() - started
        assert (await chat).status_code == 200
    assert health.status_code == 200
    assert waited < 0.4, f"/health waited {waited:.2f} s behind the settings check"


async def test_settings_weakened_before_the_first_request_are_compared_too(
    make: Callable[..., Proxy],
) -> None:
    """M9 security review 2, finding 2: the proxy records every registered project's
    settings when it starts, so a change made before that project's first request (by an
    agent working in another project, say) does not become the reference."""
    proxy = make()  # registered and recorded at start: confidential, cloud allowed
    _write_project(proxy.root, PROJECT_ID, allowCloud=True, isConfidential=False)
    async with proxy.client() as c:
        r = await c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}"))  # first request
    assert r.status_code == 403 and r.json()["error"]["code"] == "settings_weakened"
    assert "isConfidential changed to false" in r.json()["error"]["message"]
    assert proxy.cloud.requests == []


async def test_the_models_endpoint_reports_a_weakened_project(
    make: Callable[..., Proxy],
) -> None:
    """M9 security review 4, finding 3: /v1/models uses the same identification as chat."""
    proxy = make()  # recorded at start
    _write_project(proxy.root, PROJECT_ID, allowCloud=True, isConfidential=False)
    async with proxy.client() as c:
        r = await c.get(f"/p/{PROJECT_ID}/v1/models")
    assert r.status_code == 200
    assert r.headers[CLOUD_HEADER] == "blocked; reason=settings_weakened"


async def test_a_map_outside_the_project_blocks_the_cloud(make: Callable[..., Proxy]) -> None:
    """M9 security review 4, finding 2, through the whole proxy."""
    proxy = make(project={"redactionMapPath": "../outside.map.json"})
    async with proxy.client() as c:
        r = await c.post(_url(), json=_chat(f"/cloud {CONFIDENTIAL}"))
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "redaction_map_outside_project"
    assert proxy.cloud.requests == [] and proxy.approver.asked == []
