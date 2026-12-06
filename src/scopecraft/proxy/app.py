"""The proxy's HTTP app: OpenAI-compatible endpoints per project (guide 6a, 7.3).

Endpoints:

* `POST /p/<projectId>/v1/chat/completions` and `GET /p/<projectId>/v1/models`:
  requests from an identified project's OpenCode provider.
* `POST /v1/chat/completions` and `GET /v1/models`: no project id, so the
  request is unidentified: served locally, cloud blocked.
* `GET /health`: liveness and version, for `scopecraft doctor`.

Every request is checked before anything else: the `Host` header must name a
loopback address (or the configured listen host), which stops a web page from
reaching the proxy through DNS rebinding; and when `proxy.localToken` is set,
the `X-Scopecraft-Token` header must match it (not needed for `/health`).

M4 serves every chat request with the local model. Responses carry
`X-Scopecraft-Route` and `X-Scopecraft-Cloud` headers so the cloud decision is
visible, and each request writes one metadata-only log line.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import errno
import hmac
import json
import socket
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.telemetry import TelemetryConfig
from starlette.background import BackgroundTask
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from scopecraft import __version__
from scopecraft.config.loader import cloud_models
from scopecraft.config.models import GlobalConfig, split_listen
from scopecraft.config.registry import RegistryError, load_registry, resolve_project
from scopecraft.proxy import approval_web
from scopecraft.proxy.cloud_client import has_answer
from scopecraft.proxy.cloud_route import (
    CloudRuntime,
    cloud_status_payload,
    run_cloud,
    with_prefix,
)
from scopecraft.proxy.filters import StreamFilter, strip_reply
from scopecraft.proxy.lmstudio import Lease, ModelManager
from scopecraft.proxy.models_info import models_info_text, proxy_reply
from scopecraft.proxy.router import (
    RequestContext,
    RouteDecision,
    asks_models_info,
    decide_route,
    identify_request,
)
from scopecraft.proxy.settings_guard import WEAKENED_CODE
from scopecraft.proxy.upstream import (
    LocalClient,
    PreparedRequest,
    UpstreamError,
    pick_local_model,
    refused_fields,
    requested_slot,
)
from scopecraft.proxy.upstream import prepare_local_request as prepare
from scopecraft.util.logging import FieldValue, log_event

#: A background request's second chance (D24): given LM Studio's refusal, the request to
#: send without `local.backgroundRequest` (or None: not a refusal of those fields), and
#: what to call when that request was accepted.
_Retry = tuple[
    Callable[[UpstreamError], PreparedRequest | None],
    Callable[[], None],
]

TOKEN_HEADER = "X-Scopecraft-Token"  # noqa: S105 - a header name, not a secret
ROUTE_HEADER = "X-Scopecraft-Route"
CLOUD_HEADER = "X-Scopecraft-Cloud"
TRIGGER_HEADER = "X-Scopecraft-Trigger"

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

#: FastAPI's built-in OpenTelemetry, all off (M9 dependency audit). Its spans and logs
#: would hold request paths and exception messages, and `FASTAPI_OTEL_AUTO_CONFIGURE`
#: in the environment would add exporters; an explicit setting overrides that variable.
NO_TELEMETRY: TelemetryConfig = {
    "tracing": False,
    "metrics": False,
    "logs": False,
    "operation_spans": False,
    "auto_configure": False,
}


def _error(status: int, message: str, code: str, headers: dict[str, str] | None = None) -> Response:
    """An OpenAI-style error reply, which OpenCode shows to the user.

    Some messages (the router's refusals) already start with "scopecraft proxy: ";
    `with_prefix` adds it only when it is missing, so it is never shown twice.
    """
    body = {"error": {"message": with_prefix(message), "type": "proxy_error", "code": code}}
    return JSONResponse(body, status_code=status, headers=headers)


def _host_name(host_header: str) -> str:
    """'127.0.0.1:8787' -> '127.0.0.1'; '[::1]:8787' -> '::1'; lowercase."""
    value = host_header.strip().lower()
    if value.startswith("["):
        return value[1 : value.find("]")] if "]" in value else ""
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def _ms_since(start: float) -> int:
    return int((time.monotonic() - start) * 1000)


def _usage(payload: Any) -> dict[str, FieldValue]:
    """Token counts from an OpenAI `usage` object, if present and well-formed."""
    usage = payload.get("usage") if isinstance(payload, dict) else None
    if not isinstance(usage, dict):
        return {}
    out: dict[str, FieldValue] = {}
    for key in ("prompt_tokens", "completion_tokens"):
        value = usage.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            out[key] = value
    return out


def _stream_usage(line: str) -> dict[str, FieldValue]:
    """Token counts from an SSE `data:` line that carries a usage object."""
    if not line.startswith("data:") or '"usage"' not in line:
        return {}
    try:
        return _usage(json.loads(line[5:]))
    except ValueError:
        return {}


def _check_body(raw: bytes) -> tuple[dict[str, Any] | None, str]:
    """Parse a chat request body; return (body, "") or (None, problem)."""
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return None, "the request body is not valid JSON"
    if not isinstance(body, dict):
        return None, "the request body must be a JSON object"
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        return None, "the request needs a non-empty 'messages' list"
    if not all(isinstance(m, dict) for m in messages):
        return None, "every entry in 'messages' must be an object"
    if "stream" in body and not isinstance(body["stream"], bool):
        return None, "'stream' must be true or false"
    return body, ""


def create_app(
    config: GlobalConfig,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    registry: Path | None = None,
    cloud: CloudRuntime | None = None,
    front_ends: Callable[[CloudRuntime], None] | None = None,
    local_models: ModelManager | None = None,
) -> FastAPI:
    """Build the proxy app.

    `transport`, `registry`, `cloud` and `local_models` are for tests; by default the
    cloud runtime is built from the config (the key from `cloud.apiKeyEnv`). A test
    that passes a `transport` (a fake LM Studio for chat requests) gets model loading
    turned off unless it passes its own `local_models` manager.
    `front_ends` is called once at start-up, on the event loop, to register the
    approval front end (`proxy start` passes the terminal or web one).
    """
    local_client = LocalClient(config.local, transport=transport)
    if local_models is None:  # loads and swaps local models (M10b)
        local_models = ModelManager(
            config.local, transport=transport, enabled=False if transport is not None else None
        )
    runtime = cloud if cloud is not None else CloudRuntime.build(config)
    try:  # projects registered later are marked in their approvals (M9 review, finding 2)
        registered = load_registry(registry)
    except RegistryError:
        registered = {}  # unreadable: every project counts as new and is marked
    runtime.settings.known_at_start = frozenset(registered)
    # Record every registered project's settings now, not at its first request: a change
    # made between start and that request is then compared too (M9 security review 2,
    # finding 2). One broken project must not stop the proxy; it is judged when used.
    unrecorded: set[str] = set()
    for known_id in sorted(registered):
        try:
            recorded = runtime.settings.check(config, resolve_project(known_id, registry=registry))
        except Exception:
            recorded = None
        if recorded is None:  # not readable now: marked like a new project when it is
            unrecorded.add(known_id)
    runtime.settings.unrecorded_at_start = frozenset(unrecorded)
    listen_host, listen_port = split_listen(config.proxy.listen)
    allowed_hosts = _LOOPBACK_HOSTS | {listen_host.lower()}
    token = config.proxy.local_token.encode()
    strip_blocks = config.local.strip_leading_blocks
    # Models that refused `local.backgroundRequest` once: their background requests go
    # without it until the proxy restarts (D24). Model ids only, never content.
    background_refused: set[str] = set()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if front_ends is not None:
            front_ends(runtime)
        yield
        await runtime.aclose()
        await local_client.aclose()
        await local_models.aclose()

    app = FastAPI(
        title="scopecraft proxy",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        telemetry=NO_TELEMETRY,
    )
    app.state.cloud = runtime
    app.state.local_models = local_models
    app.add_middleware(ContainErrors)

    def guard(request: Request, endpoint: str, *, need_token: bool = True) -> Response | None:
        """Host and token checks; return an error reply, or None to continue."""
        host = request.headers.get("host", "")
        if _host_name(host) not in allowed_hosts:
            log_event("rejected", reason="bad_host", endpoint=endpoint, status=403)
            return _error(403, "requests must be addressed to a loopback host", "bad_host")
        if need_token and token:
            given = request.headers.get(TOKEN_HEADER, "").encode()
            if not hmac.compare_digest(given, token):
                log_event("rejected", reason="bad_token", endpoint=endpoint, status=401)
                return _error(
                    401, f"missing or wrong {TOKEN_HEADER} header (proxy.localToken)", "bad_token"
                )
        return None

    def identify(project_id: str | None) -> RequestContext:
        """The request's project, with the cloud blocked when its safety settings got
        weaker since the proxy first saw it (threat review F2)."""
        ctx = identify_request(config, project_id, registry=registry)
        # Checked even while the cloud is blocked, so the first settings seen are
        # remembered (a project first seen with allowCloud: false stays that way).
        checked = runtime.settings.check(config, ctx.project)
        if not ctx.cloud_allowed or checked is None or not checked.weakened:
            return ctx
        return dataclasses.replace(
            ctx,
            cloud_allowed=False,
            cloud_block_code=WEAKENED_CODE,
            block_detail=checked.block_message(),
        )

    def cross_site(request: Request, endpoint: str) -> Response | None:
        """Refuse a POST a web page could have sent (guide 7.3; M6 security review).

        A page can send a `text/plain` POST to 127.0.0.1 without a CORS preflight,
        and it passes the Host check. Agents send `application/json` and either no
        `Origin` or a loopback one, so anything else is refused.
        """
        origin = request.headers.get("origin", "").strip()
        if origin and _origin_host(origin) not in allowed_hosts:
            log_event("rejected", reason="bad_origin", endpoint=endpoint, status=403)
            return _error(403, "requests from web pages are not accepted (Origin)", "bad_origin")
        content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type != "application/json":
            log_event("rejected", reason="bad_content_type", endpoint=endpoint, status=415)
            return _error(
                415, "the request body must be sent as application/json", "bad_content_type"
            )
        return None

    @app.exception_handler(StarletteHTTPException)
    async def not_found(request: Request, exc: StarletteHTTPException) -> Response:
        # Unknown paths and wrong methods get the same OpenAI-style error shape.
        log_event("rejected", reason="not_found", endpoint="other", status=exc.status_code)
        return _error(
            exc.status_code,
            f"no such endpoint: {request.method} {request.url.path}"
            if exc.status_code == 404
            else str(exc.detail),
            "not_found",
        )

    if config.cloud.approval_mode == "web":
        # The browser cannot send the token header; the page has its own checks.
        approval_web.register_routes(
            app,
            runtime.approvals,
            guard=lambda request, endpoint: guard(request, endpoint, need_token=False),
            origins=approval_web.allowed_origins(listen_port, allowed_hosts),
        )

    @app.get("/cloud/status")
    async def cloud_status(request: Request) -> Response:
        """Cloud settings, key presence, model availability and usage, for `scopecraft doctor`.

        Loopback only, with the token when one is set. It asks the provider for
        its model list (`GET /models`), which carries no prompt content.
        """
        if (problem := guard(request, "cloud_status")) is not None:
            return problem
        origin = request.headers.get("origin", "").strip()
        # A simple cross-site GET carries no Origin, but browsers mark it with
        # Sec-Fetch-Site; doctor and other local tools send neither.
        fetch_site = request.headers.get("sec-fetch-site", "").strip().lower()
        if (origin and _origin_host(origin) not in allowed_hosts) or fetch_site in {
            "cross-site",
            "same-site",
        }:
            log_event("rejected", reason="bad_origin", endpoint="cloud_status", status=403)
            return _error(403, "requests from web pages are not accepted (Origin)", "bad_origin")
        return JSONResponse(await cloud_status_payload(config, runtime))

    @app.get("/health")
    async def health(request: Request) -> Response:
        if (problem := guard(request, "health", need_token=False)) is not None:
            return problem
        return JSONResponse({"status": "ok", "service": "scopecraft-proxy", "version": __version__})

    async def models(request: Request, project_id: str | None) -> Response:
        if (problem := guard(request, "models")) is not None:
            return problem
        # The same identification as chat requests, so the header reports a
        # settings_weakened block too (M9 security review 4, finding 3).
        ctx = await asyncio.to_thread(identify, project_id)
        ids = [config.local.model]
        if config.local.second_model is not None:
            ids.append(config.local.second_model)
        data = [{"id": model, "object": "model", "owned_by": "scopecraft"} for model in ids]
        return JSONResponse({"object": "list", "data": data}, headers=_route_headers(ctx))

    async def chat(request: Request, project_id: str | None) -> Response:
        start = time.monotonic()
        if (problem := guard(request, "chat")) is not None:
            return problem
        if (problem := cross_site(request, "chat")) is not None:
            return problem
        # identify() reads project.json and the profile: off the event loop, so a slow
        # or odd file cannot stall every other request (M9 security review 2, finding 1).
        ctx = await asyncio.to_thread(identify, project_id)
        headers = _route_headers(ctx)

        def recheck() -> tuple[str, tuple[str, ...]]:
            """The project's cloud block code and allowed cloud models as they are now
            (read again after approval, right before the send)."""
            now = identify(project_id)
            return now.cloud_block_code, cloud_models(config, now.project)

        meta: dict[str, FieldValue] = {
            "project": project_id or None,
            "route": "local",
            "cloud": ctx.cloud_status,
            "reason": ctx.cloud_block_code or None,
            "endpoint": "chat",
        }

        body, problem_text = _check_body(await request.body())
        if body is None:
            log_event("request", **meta, status=400, error=None, latency_ms=_ms_since(start))
            return _error(400, problem_text, "bad_body", headers)

        # A hidden agent's request (title, summary, compaction) asks for `loaded` (M10b).
        background = requested_slot(body) == "loaded"
        if asks_models_info(body) and not background:
            # The proxy answers by itself: no model call, nothing sent anywhere (D23).
            text = models_info_text(
                config,
                cloud_allowed=ctx.cloud_allowed,
                block_code=ctx.cloud_block_code,
                key_present=runtime.client.key_present,
            )
            meta["route"] = "proxy"
            log_event("request", **meta, status=200, latency_ms=_ms_since(start))
            reply_headers = {**headers, ROUTE_HEADER: "proxy"}
            return proxy_reply(text, stream=body.get("stream") is True, headers=reply_headers)

        decision = decide_route(
            config, ctx, body, key_present=runtime.client.key_present, background=background
        )
        headers = _decision_headers(decision)
        meta.update(
            cloud="blocked" if decision.block_code else "allowed",
            reason=decision.block_code or None,
            trigger=decision.trigger,
            tools=bool(body.get("tools")),
            stream=body.get("stream") is True,
        )
        if decision.refuse:
            meta["route"] = "none"
            log_event("request", **meta, status=403, latency_ms=_ms_since(start))
            # A too-large request is refused because of its size: say so in the code, so
            # the user is not sent to the cloud setting. The block reason stays in the
            # message and in the log line's `reason=`.
            if decision.trigger == "context_overflow":
                code = "context_overflow"
            else:
                code = decision.block_code or "cloud_blocked"
            return _error(403, decision.message, code, headers)
        if decision.route == "cloud" and decision.trigger is not None:
            return await run_cloud(
                runtime,
                config,
                ctx,
                decision.body,
                trigger=decision.trigger,
                headers=headers,
                meta=meta,
                start=start,
                recheck=recheck,
            )

        follower = background
        if follower:  # follow the chat's model
            followed = await local_models.resolve_loaded()
            model: str | None = followed
            slot = local_models.slot_of(followed)
            meta["followed"] = True
        else:
            slot, model = pick_local_model(decision.body, config.local)
        meta["local_model"] = slot
        if model is None:
            log_event("request", **meta, status=400, latency_ms=_ms_since(start))
            return _error(
                400,
                "this chat uses the second local model (local2), but local.secondModel is "
                "not set. Pick the main model in the chat, or set a second one with "
                "`scopecraft models set` in Terminal and restart the proxy.",
                "no_second_model",
                headers,
            )
        # Background requests (title, summary, compaction) get `local.backgroundRequest`
        # over the agent's own fields, e.g. no thinking (D24); `plain` is the same request
        # without them, sent once if the model refuses them.
        fields = config.local.background_request if follower else {}
        if fields and model in background_refused:
            meta["background_fields"] = "skipped"
            fields = {}
        elif fields:
            meta["background_fields"] = "set"
        prepared = prepare(decision.body, config.local, model, background_fields=fields)
        plain = prepare(decision.body, config.local, model) if fields else None
        retry_model = model
        unloads_before = local_models.unloads  # read again once the model is loaded

        def refused(exc: UpstreamError) -> PreparedRequest | None:
            """The request to send again when the model refused the background fields."""
            if plain is None or not refused_fields(exc):
                return None
            # The proxy unloaded a model since this request started, or the user's chats
            # now want another one: this 400 can be the swap ending our request, not a
            # refused field. Asking again would make LM Studio load our model back on
            # demand, and the chat's own model would no longer fit. `wanted()` alone is
            # not enough: with several chats, the model asked for last need not be the
            # one being swapped in (security reviews of 3743eb8 and 39eda70).
            if local_models.unloads != unloads_before:
                return None
            if local_models.wanted() not in (None, retry_model):
                return None
            meta["background_fields"] = "dropped"
            return plain

        def accepted_plain() -> None:
            """The plain request worked: skip the fields for this model from now on."""
            background_refused.add(retry_model)

        meta.update(
            est_prompt_tokens=prepared.est_prompt_tokens,
            max_tokens=prepared.max_tokens,
            clamped=prepared.clamped,
        )

        async def to_cloud(exc: UpstreamError | None) -> Response:
            """`local_error`: the local model failed before any output reached the agent."""
            if exc is not None:
                log_event(
                    "upstream_error",
                    **meta,
                    status=exc.status,
                    upstream_status=exc.upstream_status,
                    error=exc.kind,
                    latency_ms=_ms_since(start),
                )
            else:
                log_event(
                    "upstream_error", **meta, error="upstream_body", latency_ms=_ms_since(start)
                )
            cloud_headers = {**headers, ROUTE_HEADER: "cloud", TRIGGER_HEADER: "local_error"}
            return await run_cloud(
                runtime,
                config,
                ctx,
                decision.body,
                trigger="local_error",
                headers=cloud_headers,
                meta=meta,
                start=start,
                recheck=recheck,
            )

        # A hidden agent's request (title, summary, compaction) never escalates on a local
        # failure: unloading its model during a swap the proxy itself started would
        # otherwise turn a title into a cloud request (M10 security review, finding 2).
        fallback = decision.cloud_on_local_error and not follower
        # Load the model (or swap it in) first; a load failure is a local failure.
        try:
            lease = await local_models.acquire(prepared.body["model"], follower=follower)
        except UpstreamError as exc:
            if fallback:
                return await to_cloud(exc)
            return _upstream_failure(exc, headers, meta, start)
        unloads_before = local_models.unloads
        if prepared.stream:
            return await _stream(
                prepared, headers, meta, start, fallback, to_cloud, lease, (refused, accepted_plain)
            )
        try:
            try:
                payload = await local_client.complete(prepared)
            except UpstreamError as exc:
                again = refused(exc)
                if again is None:
                    raise
                payload = await local_client.complete(again)
                accepted_plain()
        except UpstreamError as exc:
            lease.release()
            if fallback:
                return await to_cloud(exc)
            return _upstream_failure(exc, headers, meta, start)
        finally:
            lease.release()  # the answer is complete (or failed); a swap may go ahead
        if fallback and not has_answer(payload):
            return await to_cloud(None)
        log_event("request", **meta, status=200, latency_ms=_ms_since(start), **_usage(payload))
        return JSONResponse(strip_reply(payload, strip_blocks), headers=headers)

    async def _stream(
        prepared: PreparedRequest,
        headers: dict[str, str],
        meta: dict[str, FieldValue],
        start: float,
        fallback: bool,
        to_cloud: Callable[[UpstreamError | None], Awaitable[Response]],
        lease: Lease,
        retry: _Retry,
    ) -> Response:
        """Relay a streamed local answer. `lease` is released when the stream ends,
        however it ends (also when the agent goes away before it starts)."""
        try:
            return await _stream_held(
                prepared, headers, meta, start, fallback, to_cloud, lease, retry
            )
        except BaseException:
            lease.release()
            raise

    async def _stream_held(
        prepared: PreparedRequest,
        headers: dict[str, str],
        meta: dict[str, FieldValue],
        start: float,
        fallback: bool,
        to_cloud: Callable[[UpstreamError | None], Awaitable[Response]],
        lease: Lease,
        retry: _Retry,
    ) -> Response:
        refused, accepted_plain = retry
        try:
            try:
                upstream = await local_client.open_stream(prepared)
            except UpstreamError as exc:
                again = refused(exc)
                if again is None:
                    raise
                upstream = await local_client.open_stream(again)
                accepted_plain()
        except UpstreamError as exc:
            lease.release()
            if fallback:
                return await to_cloud(exc)
            return _upstream_failure(exc, headers, meta, start)

        held: list[str] = []
        lines = upstream.lines()
        if fallback:
            # Hold the reply until it has an answer, so an empty or broken local
            # reply can still go to the cloud before the agent saw any byte.
            answered = False
            try:
                async for line in lines:
                    held.append(line)
                    if _line_has_answer(line):
                        answered = True
                        break
            except UpstreamError as exc:
                await upstream.aclose()
                lease.release()
                return await to_cloud(exc)
            if not answered:
                await upstream.aclose()
                lease.release()
                return await to_cloud(None)

        async def relay() -> AsyncIterator[str]:
            usage: dict[str, FieldValue] = {}
            error: str | None = None
            stream_filter = StreamFilter(strip_blocks)
            try:
                for line in held:
                    usage = _stream_usage(line) or usage
                    for out in stream_filter.process(line):
                        yield out
                async for line in lines:
                    usage = _stream_usage(line) or usage
                    for out in stream_filter.process(line):
                        yield out
            except UpstreamError as exc:
                error = exc.kind
                for out in stream_filter.finish():
                    yield out
                event = {
                    "error": {
                        "message": with_prefix(exc.message),
                        "type": "proxy_error",
                        "code": exc.kind,
                    }
                }
                yield f"data: {json.dumps(event)}\n\n"
            finally:
                lease.release()  # first: a cancelled aclose() must not skip it (review)
                await upstream.aclose()
                log_event(
                    "request" if error is None else "stream_error",
                    **meta,
                    status=200,
                    error=error,
                    latency_ms=_ms_since(start),
                    **usage,
                )

        async def release_lease() -> None:  # async: Starlette runs it on the event loop
            lease.release()

        stream_headers = {**headers, "Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        # The background task also runs when the agent disconnects before the stream
        # starts (then `relay`'s finally never runs); release() is idempotent.
        return StreamingResponse(
            relay(),
            media_type="text/event-stream",
            headers=stream_headers,
            background=BackgroundTask(release_lease),
        )

    def _upstream_failure(
        exc: UpstreamError, headers: dict[str, str], meta: dict[str, FieldValue], start: float
    ) -> Response:
        log_event(
            "upstream_error",
            **meta,
            status=exc.status,
            upstream_status=exc.upstream_status,
            error=exc.kind,
            latency_ms=_ms_since(start),
        )
        return _error(exc.status, exc.message, exc.kind, headers)

    @app.get("/v1/models")
    async def models_unidentified(request: Request) -> Response:
        return await models(request, None)

    @app.get("/p/{project_id}/v1/models")
    async def models_project(request: Request, project_id: str) -> Response:
        return await models(request, project_id)

    @app.post("/v1/chat/completions")
    async def chat_unidentified(request: Request) -> Response:
        return await chat(request, None)

    @app.post("/p/{project_id}/v1/chat/completions")
    async def chat_project(request: Request, project_id: str) -> Response:
        return await chat(request, project_id)

    return app


class ContainErrors:
    """No unexpected exception leaves the proxy app (M9 log review).

    An exception that escapes an ASGI app is printed by uvicorn to stderr with its
    traceback and message, and a message can carry request text (a pydantic error
    shows its input, a KeyError its key). This middleware catches it, writes one
    metadata-only log line, and answers with an OpenAI-style 500 that names only the
    exception's class; if the reply had already started (a stream), it ends the
    stream with one error event. Nothing is re-raised, so uvicorn has nothing to print.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False
        streaming = False
        finished = False

        async def tracked(message: Message) -> None:
            nonlocal started, streaming, finished
            if message["type"] == "http.response.start":
                started = True
                headers = dict(message.get("headers") or [])
                streaming = headers.get(b"content-type", b"").startswith(b"text/event-stream")
            elif message["type"] == "http.response.body" and not message.get("more_body"):
                finished = True
            await send(message)

        try:
            await self.app(scope, receive, tracked)
        except Exception as exc:
            name = exc.__class__.__name__
            log_event("request", endpoint=_endpoint_name(scope), status=500, error="internal")
            message = f"scopecraft proxy: internal error ({name}); the request was stopped"
            event = {"error": {"message": message, "type": "proxy_error", "code": "internal"}}
            with contextlib.suppress(Exception):  # the client may be gone
                if not started:
                    body = json.dumps(event).encode()
                    await send(
                        {
                            "type": "http.response.start",
                            "status": 500,
                            "headers": [(b"content-type", b"application/json")],
                        }
                    )
                    await send({"type": "http.response.body", "body": body})
                elif not finished:
                    tail = f"data: {json.dumps(event)}\n\n".encode() if streaming else b""
                    await send({"type": "http.response.body", "body": tail})


def _endpoint_name(scope: Scope) -> str:
    """The log's `endpoint` code for a request path."""
    path = str(scope.get("path", ""))
    if path.endswith("/chat/completions"):
        return "chat"
    if path.endswith("/models"):
        return "models"
    if path.startswith("/approve"):
        return "approve"
    return {"/health": "health", "/cloud/status": "cloud_status"}.get(path, "other")


def _route_headers(ctx: RequestContext) -> dict[str, str]:
    return {ROUTE_HEADER: ctx.route, CLOUD_HEADER: ctx.cloud_header()}


def _decision_headers(decision: RouteDecision) -> dict[str, str]:
    route = "none" if decision.refuse else decision.route
    cloud = f"blocked; reason={decision.block_code}" if decision.block_code else "allowed"
    headers = {ROUTE_HEADER: route, CLOUD_HEADER: cloud}
    if decision.trigger is not None:
        headers[TRIGGER_HEADER] = decision.trigger
    return headers


def _origin_host(origin: str) -> str:
    """The host name of an `Origin` header value ('' when it has none, e.g. 'null')."""
    return (urlsplit(origin).hostname or "").lower()


def _line_has_answer(line: str) -> bool:
    """True if an SSE line carries answer text, a refusal or a tool call."""
    if not line.startswith("data:"):
        return False
    data = line[5:].strip()
    if data == "[DONE]":
        return False
    try:
        event = json.loads(data)
    except ValueError:
        return True  # not ours to judge; relay it as the M4 proxy did
    return isinstance(event, dict) and has_answer(event)


# --- running the server ----------------------------------------------------------------


class ProxyStartError(Exception):
    """The proxy cannot start (for example, the port is taken)."""


def bind_socket(host: str, port: int) -> socket.socket:
    """Bind the listening socket before the server starts, so errors are clear.

    Binding here (instead of inside uvicorn) turns "address already in use"
    into one readable message, and leaves no window between check and use.
    """
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
    except OSError as exc:
        sock.close()
        if exc.errno == errno.EADDRINUSE:
            raise ProxyStartError(
                f"port {port} on {host} is already in use; is another `scopecraft proxy start` "
                "running? Stop it, or change proxy.listen"
            ) from None
        raise ProxyStartError(f"cannot listen on {host}:{port} ({exc.strerror})") from None
    sock.set_inheritable(True)
    return sock


def serve(app: FastAPI, sock: socket.socket) -> None:
    """Run the app on an already-bound socket until interrupted.

    uvicorn's access log is off: it would print every request path, and the
    proxy writes its own metadata-only line per request instead.
    """
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            log_level="warning",
            access_log=False,
            server_header=False,
            lifespan="on",
        )
    )
    server.run(sockets=[sock])
