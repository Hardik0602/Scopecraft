"""The proxy app against a mocked LM Studio: endpoints, projects, streaming, tools, guards."""

from __future__ import annotations

import io
import json
import logging
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from config_fixture import with_cloud, with_local
from scopecraft.config import registry as reg
from scopecraft.config.models import GlobalConfig
from scopecraft.proxy.app import CLOUD_HEADER, ROUTE_HEADER, TOKEN_HEADER, create_app
from scopecraft.proxy.cloud_route import CloudRuntime
from scopecraft.util import logging as sclog

PID = "acme-widget-1a2b"
NO_CLOUD = "globex-hr-9z9z"
MODEL = "google/gemma-4-26b-a4b-qat"
BASE = "http://127.0.0.1:8787"
# Synthetic content that must never reach the proxy log.
SECRET_PROMPT = "Fix x_acme_widget_order.u_acme_priority for Project Bluebird"
FAKE_TOKEN = "local-FAKE-token-001"
FAKE_CLOUD_KEY = "gsk_FAKE0000000000000000000000000000000000000000000000000"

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
TOOL_CALL_SSE = (
    'data: {"id":"c1","choices":[{"index":0,"delta":{"role":"assistant","content":null,'
    '"tool_calls":[{"index":0,"id":"call_1","type":"function","function":{"name":"read",'
    '"arguments":""}}]}}]}\n\n'
    'data: {"id":"c1","choices":[{"index":0,"delta":{"tool_calls":[{"index":0,'
    '"function":{"arguments":"{\\"path\\":\\"a.js\\"}"}}]}}]}\n\n'
    'data: {"id":"c1","choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}],'
    '"usage":{"prompt_tokens":2952,"completion_tokens":24,"total_tokens":2976}}\n\n'
    "data: [DONE]\n\n"
)
TEXT_SSE = (
    'data: {"choices":[{"index":0,"delta":{"role":"assistant","content":"Hel"}}]}\n\n'
    'data: {"choices":[{"index":0,"delta":{"content":"lo"}}]}\n\n'
    "data: [DONE]\n\n"
)
REPLY = {
    "id": "c2",
    "object": "chat.completion",
    "choices": [
        {
            "index": 0,
            "message": {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_9",
                        "type": "function",
                        "function": {"name": "read", "arguments": '{"path":"b.js"}'},
                    }
                ],
            },
            "finish_reason": "tool_calls",
        }
    ],
    "usage": {"prompt_tokens": 120, "completion_tokens": 15, "total_tokens": 135},
}


def _write_project(root: Path, project_id: str, allow_cloud: bool) -> Path:
    (root / ".scopecraft").mkdir(parents=True)
    data = {"projectId": project_id, "projectName": "Acme Widgets", "allowCloud": allow_cloud}
    (root / ".scopecraft" / "project.json").write_text(json.dumps(data))
    return root


class FakeLMStudio:
    """Records what the proxy sends and answers with a canned reply."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.respond: Callable[[httpx.Request], httpx.Response] = self.default

    def default(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body.get("stream"):
            return httpx.Response(
                200, content=TEXT_SSE.encode(), headers={"content-type": "text/event-stream"}
            )
        return httpx.Response(200, json=REPLY)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.respond(request)

    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(r.content) for r in self.requests]


@pytest.fixture
def log_stream() -> Iterator[io.StringIO]:
    stream = io.StringIO()
    sclog.configure(stream)
    yield stream
    logger = logging.getLogger(sclog.LOGGER_NAME)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)


@pytest.fixture
def registry(tmp_path: Path) -> Path:
    target = tmp_path / "projects.json"
    reg.register(PID, _write_project(tmp_path / "acme", PID, True), registry=target)
    reg.register(NO_CLOUD, _write_project(tmp_path / "globex", NO_CLOUD, False), registry=target)
    return target


@pytest.fixture
def lmstudio() -> FakeLMStudio:
    return FakeLMStudio()


MakeClient = Callable[..., TestClient]


def _no_cloud_call(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"unexpected cloud call to {request.url}")


@pytest.fixture
def make_client(
    registry: Path, lmstudio: FakeLMStudio, log_stream: io.StringIO
) -> Iterator[MakeClient]:
    opened: list[TestClient] = []

    def build(config: dict[str, Any] | None = None, base_url: str = BASE) -> TestClient:
        data = dict(config or {})
        # M4 tests are about the local route: without `local_error` a local failure
        # stays a local error (the fallback is tested in test_proxy_cloud_route.py).
        data.setdefault(
            "cloud", {"triggers": ["user_request", "context_overflow", "complex_architecture"]}
        )
        cfg = GlobalConfig.model_validate(with_local(with_cloud(data), MODEL))
        # A fake key keeps cloud "allowed" in the headers; any cloud call fails the test.
        cloud = CloudRuntime.build(
            cfg, key=FAKE_CLOUD_KEY, transport=httpx.MockTransport(_no_cloud_call)
        )
        app = create_app(
            cfg, transport=httpx.MockTransport(lmstudio), registry=registry, cloud=cloud
        )
        client = TestClient(app, base_url=base_url)
        client.__enter__()
        opened.append(client)
        return client

    yield build
    for client in opened:
        client.__exit__(None, None, None)


def _chat(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": "scopecraft/gemma",
        "messages": [{"role": "user", "content": SECRET_PROMPT}],
    }
    body.update(overrides)
    return body


def _log_lines(stream: io.StringIO) -> list[str]:
    return [line for line in stream.getvalue().splitlines() if line]


# --- projects and cloud marking ----------------------------------------------------


def test_project_request_is_matched_and_served_locally(
    make_client: MakeClient, lmstudio: FakeLMStudio, log_stream: io.StringIO
) -> None:
    response = make_client().post(f"/p/{PID}/v1/chat/completions", json=_chat())
    assert response.status_code == 200
    assert response.json() == REPLY
    assert response.headers[ROUTE_HEADER] == "local"
    assert response.headers[CLOUD_HEADER] == "allowed"
    assert str(lmstudio.requests[0].url) == "http://127.0.0.1:1234/v1/chat/completions"
    (line,) = _log_lines(log_stream)
    assert f"event=request project={PID} route=local cloud=allowed endpoint=chat" in line
    assert "status=200" in line
    assert "prompt_tokens=120 completion_tokens=15" in line


def test_project_with_cloud_off_is_marked_blocked(make_client: MakeClient) -> None:
    response = make_client().post(f"/p/{NO_CLOUD}/v1/chat/completions", json=_chat())
    assert response.status_code == 200
    assert response.headers[CLOUD_HEADER] == "blocked; reason=allow_cloud_false"


def test_no_project_id_is_served_locally_and_blocked(
    make_client: MakeClient, lmstudio: FakeLMStudio, log_stream: io.StringIO
) -> None:
    response = make_client().post("/v1/chat/completions", json=_chat())
    assert response.status_code == 200
    assert response.headers[ROUTE_HEADER] == "local"
    assert response.headers[CLOUD_HEADER] == "blocked; reason=no_project_id"
    assert len(lmstudio.requests) == 1
    (line,) = _log_lines(log_stream)
    assert "route=local cloud=blocked reason=no_project_id" in line
    assert "project=" not in line


@pytest.mark.parametrize(
    ("project_id", "code"),
    [("initech-0000", "unknown_project"), ("ACME", "invalid_project_id")],
)
def test_unknown_project_is_served_locally_and_blocked(
    make_client: MakeClient, lmstudio: FakeLMStudio, project_id: str, code: str
) -> None:
    response = make_client().post(f"/p/{project_id}/v1/chat/completions", json=_chat())
    assert response.status_code == 200
    assert response.headers[ROUTE_HEADER] == "local"
    assert response.headers[CLOUD_HEADER] == f"blocked; reason={code}"
    assert len(lmstudio.requests) == 1


def test_cloud_disabled_marks_every_project_blocked(make_client: MakeClient) -> None:
    client = make_client({"cloud": {"enabled": False}})
    response = client.post(f"/p/{PID}/v1/chat/completions", json=_chat())
    assert response.headers[CLOUD_HEADER] == "blocked; reason=cloud_disabled"


def test_models_lists_only_the_local_model(make_client: MakeClient) -> None:
    client = make_client()
    for path in (f"/p/{PID}/v1/models", "/v1/models"):
        response = client.get(path)
        assert response.status_code == 200
        assert [m["id"] for m in response.json()["data"]] == [MODEL]
    assert client.get("/v1/models").headers[CLOUD_HEADER] == "blocked; reason=no_project_id"


# --- passthrough ----------------------------------------------------------------------


def test_model_is_replaced_and_tools_pass_through(
    make_client: MakeClient, lmstudio: FakeLMStudio
) -> None:
    body = _chat(tools=TOOLS, tool_choice="auto", max_completion_tokens=32000)
    make_client().post(f"/p/{PID}/v1/chat/completions", json=body)
    (sent,) = lmstudio.bodies()
    assert sent["model"] == MODEL
    assert sent["tools"] == TOOLS
    assert sent["tool_choice"] == "auto"
    assert sent["messages"] == body["messages"]
    assert sent["max_completion_tokens"] < 16384


def test_agent_headers_are_not_forwarded(make_client: MakeClient, lmstudio: FakeLMStudio) -> None:
    make_client().post(
        f"/p/{PID}/v1/chat/completions",
        json=_chat(),
        headers={"Authorization": "Bearer FAKE.TOKEN.VALUE", "X-Custom": "acme"},
    )
    sent = lmstudio.requests[0].headers
    assert "authorization" not in sent
    assert "x-custom" not in sent


def test_tool_call_history_passes_through(make_client: MakeClient, lmstudio: FakeLMStudio) -> None:
    messages = [
        {"role": "user", "content": "Read b.js"},
        REPLY["choices"][0]["message"],  # type: ignore[index]
        {"role": "tool", "tool_call_id": "call_9", "content": "var gr = new GlideRecord('task');"},
    ]
    make_client().post(f"/p/{PID}/v1/chat/completions", json=_chat(messages=messages, tools=TOOLS))
    assert lmstudio.bodies()[0]["messages"] == messages


def test_stream_is_relayed_line_for_line(
    make_client: MakeClient, lmstudio: FakeLMStudio, log_stream: io.StringIO
) -> None:
    lmstudio.respond = lambda request: httpx.Response(
        200, content=TOOL_CALL_SSE.encode(), headers={"content-type": "text/event-stream"}
    )
    with make_client().stream(
        "POST", f"/p/{PID}/v1/chat/completions", json=_chat(stream=True, tools=TOOLS)
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers[CLOUD_HEADER] == "allowed"
        received = "".join(response.iter_text())
    assert received == TOOL_CALL_SSE
    (line,) = _log_lines(log_stream)
    assert "event=request" in line
    assert "stream=true tools=true status=200" in line
    assert "prompt_tokens=2952 completion_tokens=24" in line


def test_plain_text_stream(make_client: MakeClient) -> None:
    with make_client().stream("POST", "/v1/chat/completions", json=_chat(stream=True)) as response:
        assert "".join(response.iter_text()) == TEXT_SSE


# --- errors ----------------------------------------------------------------------------


def test_lm_studio_down(
    make_client: MakeClient, lmstudio: FakeLMStudio, log_stream: io.StringIO
) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    lmstudio.respond = refuse
    client = make_client()
    for body in (_chat(), _chat(stream=True)):
        response = client.post(f"/p/{PID}/v1/chat/completions", json=body)
        assert response.status_code == 502
        error = response.json()["error"]
        assert error["code"] == "unreachable"
        assert "not reachable" in error["message"]
        assert response.headers[ROUTE_HEADER] == "local"
    lines = _log_lines(log_stream)
    assert len(lines) == 2
    assert all("event=upstream_error" in line and "error=unreachable" in line for line in lines)


def test_upstream_error_status_keeps_lm_studio_message(
    make_client: MakeClient, lmstudio: FakeLMStudio, log_stream: io.StringIO
) -> None:
    lmstudio.respond = lambda request: httpx.Response(
        400, json={"error": {"message": "context length exceeded"}}
    )
    response = make_client().post(f"/p/{PID}/v1/chat/completions", json=_chat())
    assert response.status_code == 400
    assert "context length exceeded" in response.json()["error"]["message"]
    assert "upstream_status=400" in log_stream.getvalue()
    assert "context length" not in log_stream.getvalue()


class _BrokenStream(httpx.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b'data: {"choices":[{"delta":{"content":"Hel"}}]}\n\n'
        raise httpx.ReadError("connection reset")


def test_stream_broken_part_way_ends_with_an_error_event(
    make_client: MakeClient, lmstudio: FakeLMStudio, log_stream: io.StringIO
) -> None:
    lmstudio.respond = lambda request: httpx.Response(200, stream=_BrokenStream())
    with make_client().stream(
        "POST", f"/p/{PID}/v1/chat/completions", json=_chat(stream=True)
    ) as response:
        assert response.status_code == 200
        text = "".join(response.iter_text())
    assert text.startswith('data: {"choices":[{"delta":{"content":"Hel"}}]}\n\n')
    last = text.strip().splitlines()[-1]
    assert json.loads(last.removeprefix("data: "))["error"]["code"] == "stream_broken"
    assert "event=stream_error" in log_stream.getvalue()
    assert "error=stream_broken" in log_stream.getvalue()


@pytest.mark.parametrize(
    "content",
    [
        b"not json",
        b"[]",
        b"{}",
        b'{"messages": []}',
        b'{"messages": ["hi"]}',
        b'{"messages": [{"role": "user", "content": "hi"}], "stream": "true"}',
    ],
)
def test_bad_body_is_rejected_without_calling_lm_studio(
    make_client: MakeClient, lmstudio: FakeLMStudio, content: bytes
) -> None:
    response = make_client().post(
        f"/p/{PID}/v1/chat/completions",
        content=content,
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "bad_body"
    assert lmstudio.requests == []


def test_unknown_path_gets_an_openai_style_404(make_client: MakeClient) -> None:
    response = make_client().get("/v1/embeddings")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    assert make_client().get("/docs").status_code == 404


def test_the_approval_page_is_gone(make_client: MakeClient) -> None:
    """M12, D25: web approval was removed; its page and decision endpoint answer 404."""
    client = make_client()
    assert client.get("/approve").status_code == 404
    assert client.get("/approve/some-id").status_code == 404
    assert client.post("/approve/some-id", data={"decision": "approve"}).status_code == 404


# --- guards ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "base_url", ["http://testserver", "http://evil.example:8787", "http://192.168.1.5:8787"]
)
def test_non_loopback_host_header_is_rejected(
    make_client: MakeClient, lmstudio: FakeLMStudio, base_url: str
) -> None:
    client = make_client(base_url=base_url)
    for method, path in (("POST", "/v1/chat/completions"), ("GET", "/health")):
        response = client.request(method, path, json=_chat())
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "bad_host"
    assert lmstudio.requests == []


@pytest.mark.parametrize(
    "base_url", ["http://localhost:8787", "http://[::1]:8787", "http://127.0.0.1"]
)
def test_loopback_host_names_are_accepted(make_client: MakeClient, base_url: str) -> None:
    assert make_client(base_url=base_url).get("/health").status_code == 200


def test_local_token_is_required_when_set(
    make_client: MakeClient, lmstudio: FakeLMStudio, log_stream: io.StringIO
) -> None:
    client = make_client({"proxy": {"localToken": FAKE_TOKEN}})
    path = f"/p/{PID}/v1/chat/completions"
    assert client.post(path, json=_chat()).status_code == 401
    assert client.post(path, json=_chat(), headers={TOKEN_HEADER: "wrong"}).status_code == 401
    assert client.get("/v1/models").status_code == 401
    assert lmstudio.requests == []
    ok = client.post(path, json=_chat(), headers={TOKEN_HEADER: FAKE_TOKEN})
    assert ok.status_code == 200
    assert client.get("/health").status_code == 200  # no token needed
    assert "reason=bad_token" in log_stream.getvalue()
    assert FAKE_TOKEN not in log_stream.getvalue()
    assert TOKEN_HEADER.lower() not in lmstudio.requests[0].headers


def test_health(make_client: MakeClient) -> None:
    payload = make_client().get("/health").json()
    assert payload["status"] == "ok"
    assert payload["service"] == "scopecraft-proxy"


# --- logs hold metadata only -----------------------------------------------------------


def test_logs_never_contain_prompts_replies_or_tool_arguments(
    make_client: MakeClient, lmstudio: FakeLMStudio, log_stream: io.StringIO
) -> None:
    client = make_client()
    client.post(f"/p/{PID}/v1/chat/completions", json=_chat(tools=TOOLS))
    lmstudio.respond = lambda request: httpx.Response(
        200, content=TOOL_CALL_SSE.encode(), headers={"content-type": "text/event-stream"}
    )
    with client.stream(
        "POST", "/v1/chat/completions", json=_chat(stream=True, tools=TOOLS)
    ) as response:
        "".join(response.iter_text())
    client.post(f"/p/{PID}/v1/chat/completions", content=SECRET_PROMPT.encode())
    output = log_stream.getvalue()
    assert len(_log_lines(log_stream)) == 3
    for word in ("x_acme_widget_order", "u_acme_priority", "Bluebird", "a.js", "b.js", "read"):
        assert word not in output


# --- thinking markers (local.stripLeadingBlocks) ---------------------------------------


def _sse_event(delta: dict[str, Any], finish: str | None = None) -> str:
    choice = {"index": 0, "delta": delta, "finish_reason": finish}
    return f"data: {json.dumps({'id': 'c3', 'choices': [choice]})}\n\n"


# The content pieces Gemma 4 streamed after a tool result (user-run, 2026-11-25).
GEMMA_MARKER_SSE = (
    "".join(
        _sse_event({"content": piece})
        for piece in ["<|channel>", "thought", "\n", "<channel|>", "To", " call"]
    )
    + _sse_event({}, finish="stop")
    + "data: [DONE]\n\n"
)


def _stream_content(text: str) -> str:
    out = ""
    for line in text.splitlines():
        if line.startswith("data: {"):
            out += json.loads(line[6:])["choices"][0]["delta"].get("content") or ""
    return out


def test_gemma_thinking_markers_are_removed_from_streams(
    make_client: MakeClient, lmstudio: FakeLMStudio
) -> None:
    lmstudio.respond = lambda request: httpx.Response(
        200, content=GEMMA_MARKER_SSE.encode(), headers={"content-type": "text/event-stream"}
    )
    with make_client().stream(
        "POST", f"/p/{PID}/v1/chat/completions", json=_chat(stream=True)
    ) as response:
        text = "".join(response.iter_text())
    assert _stream_content(text) == "To call"
    assert "channel" not in text
    assert text.endswith("data: [DONE]\n\n")


def test_gemma_thinking_markers_are_removed_from_plain_replies(
    make_client: MakeClient, lmstudio: FakeLMStudio
) -> None:
    reply = {
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "<|channel>thought\n<channel|>Hi"},
            }
        ]
    }
    lmstudio.respond = lambda request: httpx.Response(200, json=reply)
    response = make_client().post(f"/p/{PID}/v1/chat/completions", json=_chat())
    assert response.json()["choices"][0]["message"]["content"] == "Hi"


def test_markers_are_kept_when_stripping_is_turned_off(
    make_client: MakeClient, lmstudio: FakeLMStudio
) -> None:
    lmstudio.respond = lambda request: httpx.Response(
        200, content=GEMMA_MARKER_SSE.encode(), headers={"content-type": "text/event-stream"}
    )
    client = make_client({"local": {"stripLeadingBlocks": []}})
    with client.stream("POST", "/v1/chat/completions", json=_chat(stream=True)) as response:
        assert "".join(response.iter_text()) == GEMMA_MARKER_SSE


def test_fastapi_telemetry_is_off_even_when_the_environment_asks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M9 dependency audit: FastAPI's OpenTelemetry stays off, so no span, metric or log
    with request paths or exception messages can be exported."""
    monkeypatch.setenv("FASTAPI_OTEL_AUTO_CONFIGURE", "true")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "https://collector.acme.example")
    app = create_app(GlobalConfig())
    settings = app._telemetry
    assert not any(
        settings[name]
        for name in ("tracing", "metrics", "logs", "operation_spans", "auto_configure")
    )
    assert not app._native_telemetry.enabled()


# --- the second local model (D23) ----------------------------------------------------

SECOND = "acme/local-light-14b"


@pytest.mark.parametrize("asked", ["local2", "scopecraft/local2"])
def test_local2_goes_to_the_second_model(
    make_client: MakeClient, lmstudio: FakeLMStudio, log_stream: io.StringIO, asked: str
) -> None:
    client = make_client({"local": {"secondModel": SECOND}})
    response = client.post(f"/p/{PID}/v1/chat/completions", json=_chat(model=asked))
    assert response.status_code == 200
    assert lmstudio.bodies()[0]["model"] == SECOND
    (line,) = _log_lines(log_stream)
    assert line.endswith("local_model=second")


@pytest.mark.parametrize("asked", ["local", "scopecraft/local", "scopecraft/gemma", None])
def test_any_other_model_name_goes_to_the_main_model(
    make_client: MakeClient, lmstudio: FakeLMStudio, log_stream: io.StringIO, asked: str | None
) -> None:
    body = _chat(model=asked) if asked is not None else _chat()
    if asked is None:
        del body["model"]
    client = make_client({"local": {"secondModel": SECOND}})
    assert client.post(f"/p/{PID}/v1/chat/completions", json=body).status_code == 200
    assert lmstudio.bodies()[0]["model"] == MODEL
    assert _log_lines(log_stream)[0].endswith("local_model=main")


def test_local2_without_a_second_model_is_refused_clearly(
    make_client: MakeClient, lmstudio: FakeLMStudio, log_stream: io.StringIO
) -> None:
    response = make_client().post(f"/p/{PID}/v1/chat/completions", json=_chat(model="local2"))
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "no_second_model"
    assert "scopecraft models set" in error["message"]
    assert error["message"].count("scopecraft proxy:") == 1
    assert lmstudio.requests == []
    (line,) = _log_lines(log_stream)
    assert "status=400" in line and "local_model=second" in line


def test_models_endpoint_lists_both_local_models(make_client: MakeClient) -> None:
    client = make_client({"local": {"secondModel": SECOND}})
    data = client.get(f"/p/{PID}/v1/models").json()["data"]
    assert [entry["id"] for entry in data] == [MODEL, SECOND]


# --- /sc-models: the proxy answers by itself (D23) ------------------------------------


def test_sc_models_is_answered_by_the_proxy_without_any_model_call(
    make_client: MakeClient, lmstudio: FakeLMStudio, log_stream: io.StringIO
) -> None:
    client = make_client({"local": {"secondModel": SECOND}})
    body = _chat(messages=[{"role": "user", "content": f"/sc-models {SECRET_PROMPT}"}])
    response = client.post(f"/p/{PID}/v1/chat/completions", json=body)
    assert response.status_code == 200
    assert response.headers[ROUTE_HEADER] == "proxy"
    text = response.json()["choices"][0]["message"]["content"]
    assert MODEL in text and SECOND in text and "acme/remote-large" in text
    assert "scopecraft models set" in text
    assert "allowed for this project" in text
    assert SECRET_PROMPT not in text
    assert lmstudio.requests == []
    (line,) = _log_lines(log_stream)
    assert "route=proxy" in line and "status=200" in line and SECRET_PROMPT not in line


def test_sc_models_streams_when_asked(make_client: MakeClient, lmstudio: FakeLMStudio) -> None:
    body = _chat(stream=True, messages=[{"role": "user", "content": "/sc-models"}])
    response = make_client().post(f"/p/{NO_CLOUD}/v1/chat/completions", json=body)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = [line for line in response.text.splitlines() if line.startswith("data: ")]
    assert events[-1] == "data: [DONE]"
    first = json.loads(events[0].removeprefix("data: "))
    text = first["choices"][0]["delta"]["content"]
    assert "Second local model: not set" in text
    assert "blocked for this project (reason: `allow_cloud_false`)" in text
    assert json.loads(events[1].removeprefix("data: "))["choices"][0]["finish_reason"] == "stop"
    assert lmstudio.requests == []


@pytest.mark.parametrize(
    "messages",
    [
        # an older message, then a new question
        [
            {"role": "user", "content": "/sc-models"},
            {"role": "assistant", "content": "..."},
            {"role": "user", "content": "How do I use GlideAggregate?"},
        ],
        # the last message is a tool result, not the user's
        [
            {"role": "user", "content": "/sc-models"},
            {"role": "tool", "tool_call_id": "call_1", "content": "/sc-models"},
        ],
        # not at the start, or another word
        [{"role": "user", "content": "please run /sc-models"}],
        [{"role": "user", "content": "/sc-modelsx"}],
    ],
)
def test_sc_models_only_counts_as_the_users_last_message(
    make_client: MakeClient, lmstudio: FakeLMStudio, messages: list[dict[str, Any]]
) -> None:
    response = make_client().post(f"/p/{PID}/v1/chat/completions", json=_chat(messages=messages))
    assert response.status_code == 200
    assert response.headers[ROUTE_HEADER] == "local"
    assert len(lmstudio.requests) == 1


def test_sc_models_never_claims_approval_when_it_is_off(make_client: MakeClient) -> None:
    """Security review M10, finding 2."""
    client = make_client(
        {
            "cloud": {
                "requireApproval": False,
                "triggers": ["user_request", "context_overflow", "complex_architecture"],
            }
        }
    )
    body = _chat(messages=[{"role": "user", "content": "/sc-models"}])
    text = client.post(f"/p/{PID}/v1/chat/completions", json=body).json()["choices"][0]
    content = text["message"]["content"]
    assert "WITHOUT approval" in content
    assert "after your approval" not in content


def test_sc_models_says_when_no_cloud_provider_is_set_up() -> None:
    from scopecraft.proxy.models_info import models_info_text

    text = models_info_text(
        GlobalConfig(), cloud_allowed=False, block_code="cloud_not_configured", key_present=False
    )
    assert "- Cloud model: none; cloud not set up, so everything stays local" in text
