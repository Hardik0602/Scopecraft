"""The cloud route of one chat request , from routing decision to reply.

`run_cloud` is called by the app once `decide_route` (or a local failure) chose
the cloud. In order, and stopping at the first problem, with nothing sent:

1. merge the project's settings (`effective_config`) and its allowed models;
2. redact the request, check the map is git-ignored, run the second secrets
   pass, cap the answer length (`proxy/cloud.py`);
3. refuse it if it can never fit the plan's token limits (`check_size`);
4. join identical pending work, or start it (`InFlight`). The shared work
   asks for approval and only on "approved" (or approval turned off by config)
   calls the cloud client, then restores the reply;
5. answer the agent: an OpenAI-style error before any byte, or the reply. A
   streamed reply starts only after the cloud stream has produced its first
   answer chunk, so every failure up to then is a clean error.

The shared work writes one `cloud_call` log line (approval outcome, placeholder
counts per kind, attempts, the model by position, unknown placeholders, token
counts); each requester writes its own `request` line. Neither holds content.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
from fastapi.responses import JSONResponse, Response, StreamingResponse

from scopecraft.config.loader import effective_config
from scopecraft.config.models import GlobalConfig
from scopecraft.proxy.approval import ApprovalInfo, ApprovalQueue, Broadcast, InFlight, WorkFailed
from scopecraft.proxy.cloud import (
    CloudReplyBlocked,
    PreparedCloud,
    StreamRestorer,
    prepare_cloud,
    restore_reply,
)
from scopecraft.proxy.cloud_client import Attempt, CloudClient, key_label, read_key
from scopecraft.proxy.limits import CloudLimiter, LimitRefused
from scopecraft.proxy.router import RequestContext
from scopecraft.proxy.settings_guard import WEAKENED_CODE, SettingsGuard
from scopecraft.proxy.upstream import UpstreamError
from scopecraft.redaction.engine import RedactionBlocked
from scopecraft.util.logging import VOCABULARY, FieldValue, log_event

PREFIX = "scopecraft proxy: "

_APPROVAL_CODES = {
    "denied": "approval_denied",
    "timeout": "approval_timeout",
    "error": "approval_error",
}


def with_prefix(message: str) -> str:
    return message if message.startswith(PREFIX) else PREFIX + message


def error_response(
    status: int, message: str, code: str, headers: dict[str, str] | None = None
) -> JSONResponse:
    """An OpenAI-style error reply, which the agent shows to the user."""
    body = {"error": {"message": with_prefix(message), "type": "proxy_error", "code": code}}
    return JSONResponse(body, status_code=status, headers=headers)


def error_event(message: str, code: str) -> str:
    """The one SSE event that ends a stream that broke part-way."""
    body = {"error": {"message": with_prefix(message), "type": "proxy_error", "code": code}}
    return f"data: {json.dumps(body)}\n\n"


def _sse(chunk: dict[str, Any]) -> str:
    return f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"


# --- items the shared work publishes ---------------------------------------------------


@dataclass(frozen=True)
class Fail:
    status: int
    code: str
    message: str


@dataclass(frozen=True)
class Reply:
    payload: dict[str, Any]


@dataclass(frozen=True)
class Started:
    """The cloud stream produced its first answer chunk; `Chunk`s follow."""


@dataclass(frozen=True)
class Chunk:
    text: str


# --- runtime -----------------------------------------------------------------------


@dataclass
class CloudRuntime:
    """Everything the cloud route shares across requests while the proxy runs."""

    client: CloudClient
    limiter: CloudLimiter
    approvals: ApprovalQueue
    inflight: InFlight
    # Each project's safety settings as first seen while the proxy runs.
    settings: SettingsGuard = field(default_factory=SettingsGuard)

    @classmethod
    def build(
        cls,
        config: GlobalConfig,
        *,
        key: str | None = None,
        read_env_key: bool = True,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> CloudRuntime:
        """Build the runtime. `scopecraft proxy start` passes the key (`load_key`); without
        one, it comes from `cloud.apiKeyEnv` only when the Keychain is not configured."""
        cloud = config.cloud
        if key is None and read_env_key and cloud.configured and not cloud.api_key_keychain_service:
            key = read_key(cloud)
        limiter = CloudLimiter(cloud, clock=clock, sleep=sleep)
        client = CloudClient(cloud, limiter, key=key, transport=transport, sleep=sleep)
        approvals = ApprovalQueue(
            required=cloud.require_approval,
            timeout_seconds=float(cloud.approval_timeout_seconds),
            clock=clock,
        )
        return cls(client=client, limiter=limiter, approvals=approvals, inflight=InFlight())

    async def aclose(self) -> None:
        await self.inflight.cancel_all()
        await self.client.aclose()


async def cloud_status_payload(config: GlobalConfig, runtime: CloudRuntime) -> dict[str, Any]:
    """What `GET /cloud/status` returns. Never the key, never content."""
    cloud = config.cloud
    usage = runtime.limiter.usage()
    data: dict[str, Any] = {
        "enabled": cloud.enabled,
        "configured": cloud.configured,
        "provider": cloud.provider_label,
        "models": list(cloud.models),
        "keyVariable": cloud.api_key_env,
        "keySource": key_label(cloud),
        "keyPresent": runtime.client.key_present,
        "requireApproval": cloud.require_approval,
        "approvalMode": cloud.approval_mode,
        "pendingApprovals": len(runtime.approvals.pending()),
        "usage": {
            "tokensLastDay": usage.tokens_last_day,
            "requestsLastDay": usage.requests_last_day,
            "tokensLastMinute": usage.tokens_last_minute,
            "requestsLastMinute": usage.requests_last_minute,
            "maxTokensPerDay": usage.max_tokens_per_day,
            "maxTokensPerMinute": usage.max_tokens_per_minute,
            "maxRequestsPerMinute": usage.max_requests_per_minute,
        },
        "modelList": None,
        # The local model ids this proxy was started with, for `scopecraft models`.
        "localModels": {"main": config.local.model, "second": config.local.second_model},
    }
    if cloud.enabled and cloud.configured and runtime.client.key_present:
        try:
            listing = await runtime.client.list_models()
        except UpstreamError as exc:
            data["modelList"] = {"error": exc.kind, "message": exc.message}
        else:
            data["modelList"] = {
                "status": listing.status,
                "clientBlocked": listing.client_blocked,
                "listed": {name: name in listing.ids for name in cloud.models},
            }
    return data


# --- the route ---------------------------------------------------------------------

#: Returns (cloud block code or "", the cloud models allowed now or None for unchanged).
Recheck = Callable[[], tuple[str, tuple[str, ...] | None]]


def _unchanged() -> tuple[str, tuple[str, ...] | None]:
    return "", None


def _code_field(code: str) -> dict[str, FieldValue]:
    """Log a failure code as `error` (upstream problems) or `reason` (blocks and refusals)."""
    return {"error": code} if code in VOCABULARY["error"] else {"reason": code}


def _count_fields(counts: dict[str, int]) -> dict[str, FieldValue]:
    return {f"red_{kind.lower()}": n for kind, n in counts.items()}


def _attempt_fields(attempts: list[Attempt]) -> dict[str, FieldValue]:
    if not attempts:
        return {}
    return {"attempts": len(attempts), "model_index": attempts[-1].model_index}


def _usage_fields(payload: dict[str, Any]) -> dict[str, FieldValue]:
    usage = payload.get("usage")
    out: dict[str, FieldValue] = {}
    if isinstance(usage, dict):
        for key in ("prompt_tokens", "completion_tokens"):
            value = usage.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                out[key] = value
    return out


async def _work(
    runtime: CloudRuntime,
    prepared: PreparedCloud,
    info: ApprovalInfo,
    models: tuple[str, ...],
    stream: bool,
    log_base: dict[str, FieldValue],
    timeout_seconds: int,
    recheck: Recheck,
    broadcast: Broadcast,
) -> None:
    """The shared work: approval, the cloud call, restore. Publishes items; never raises."""
    fields: dict[str, FieldValue] = {
        **log_base,
        **_count_fields(prepared.counts),
        "est_tokens": prepared.est_tokens,
    }
    start = time.monotonic()
    sending: float | None = None  # when the provider part began (after approval)

    def ms_since(moment: float) -> int:
        return int((time.monotonic() - moment) * 1000)

    def log(**more: FieldValue) -> None:
        # latency_ms is the whole work; approval_ms the user's part of it, provider_ms
        # everything after approval: waiting for the plan's per-minute limits, then the
        # cloud call with its retries and fallbacks (None when nothing was sent).
        timing: dict[str, FieldValue] = {"latency_ms": ms_since(start)}
        timing["approval_ms"] = fields.get("approval_ms")
        timing["provider_ms"] = ms_since(sending) if sending is not None else None
        log_event("cloud_call", **{**fields, **more, **timing})

    outcome = await runtime.approvals.ask(info)
    fields["approval"] = outcome
    fields["approval_ms"] = ms_since(start)
    if outcome not in {"approved", "skipped_by_config"}:
        code = _APPROVAL_CODES[outcome]
        message = {
            "denied": "the cloud request was denied in the proxy's approval prompt; nothing "
            "was sent. Ask again, or keep the work local.",
            "timeout": f"no answer in the proxy's approval prompt within {timeout_seconds} s "
            "(cloud.approvalTimeoutSeconds), so the cloud request was denied; nothing was sent.",
            "error": "the proxy could not ask for approval (check its terminal); nothing was sent.",
        }[outcome]
        await broadcast.publish(Fail(403, code, message))
        log(status=403, reason=code)
        return

    # The project's settings may have changed while the user was deciding (for example
    # `allowCloud: false`, or a model removed from `allowedCloudModels`), so check them
    # again right before anything is sent, and send only to models still allowed.
    try:
        block, allowed_now = await asyncio.to_thread(recheck)  # reads files: off the loop
    except Exception:
        block, allowed_now = "project_invalid", ()
    if not block and allowed_now is not None:
        models = tuple(name for name in models if name in allowed_now)
        if not models:
            block = "no_allowed_model"
    if block:
        await broadcast.publish(
            Fail(
                403,
                block,
                "cloud use for this project changed while the request waited for approval "
                f"(reason: {block}); nothing was sent.",
            )
        )
        log(status=403, reason=block)
        return

    sending = time.monotonic()
    try:
        if not stream:
            reply = await runtime.client.complete(prepared.payload, models, prepared.est_tokens)
            restored = restore_reply(reply.payload, prepared.mapping)
            await broadcast.publish(Reply(restored.payload))
            log(
                status=200,
                unknown_placeholders=restored.unknown,
                **_attempt_fields(reply.attempts),
                **_usage_fields(reply.payload),
            )
            return

        cloud_stream = await runtime.client.open_stream(
            prepared.payload, models, prepared.est_tokens
        )
        restorer = StreamRestorer(prepared.mapping)
        await broadcast.publish(Started())
        usage: dict[str, FieldValue] = {}
        try:
            async for event in cloud_stream.events():
                if event == "[DONE]":
                    for chunk in restorer.finish():
                        await broadcast.publish(Chunk(_sse(chunk)))
                    await broadcast.publish(Chunk("data: [DONE]\n\n"))
                    break
                if isinstance(event, dict):
                    usage = _usage_fields(event) or usage
                    await broadcast.publish(Chunk(_sse(restorer.restore(event))))
        except (UpstreamError, CloudReplyBlocked) as exc:
            code = exc.kind if isinstance(exc, UpstreamError) else exc.code
            await broadcast.publish(Fail(502, code, exc.message))
            log(
                status=200,
                error=code if isinstance(exc, UpstreamError) else None,
                reason=code if isinstance(exc, CloudReplyBlocked) else None,
                unknown_placeholders=restorer.unknown,
                **_attempt_fields(cloud_stream.attempts),
            )
            return
        finally:
            await cloud_stream.aclose()
        log(
            status=200,
            unknown_placeholders=restorer.unknown,
            **_attempt_fields(cloud_stream.attempts),
            **usage,
        )
    except UpstreamError as exc:
        await broadcast.publish(Fail(exc.status, exc.kind, exc.message))
        log(
            status=exc.status,
            upstream_status=exc.upstream_status,
            error=exc.kind,
            **_attempt_fields(exc.attempts),
        )
    except LimitRefused as exc:
        await broadcast.publish(Fail(429, exc.code, exc.message))
        log(status=429, reason=exc.code)
    except CloudReplyBlocked as exc:
        await broadcast.publish(Fail(502, exc.code, exc.message))
        log(status=502, reason=exc.code)


async def run_cloud(
    runtime: CloudRuntime,
    config: GlobalConfig,
    ctx: RequestContext,
    body: dict[str, Any],
    *,
    trigger: str,
    headers: dict[str, str],
    meta: dict[str, FieldValue],
    start: float,
    recheck: Recheck | None = None,
) -> Response:
    """Serve one chat request through the cloud route (see the module docstring).

    `recheck` returns the cloud block code for the request's project as it is now and
    the cloud models it may use now (`None`: unchanged); it runs again after approval,
    and only models allowed both before and after approval are tried.
    """
    stream = body.get("stream") is True
    meta = {**meta, "route": "cloud", "trigger": trigger, "stream": stream}

    def done(status: int, **more: FieldValue) -> None:
        latency = int((time.monotonic() - start) * 1000)
        log_event("request", **{**meta, **more, "status": status, "latency_ms": latency})

    effective = effective_config(config, ctx.project)
    models = effective.cloud_models
    if not models or not effective.cloud_allowed or ctx.project.config is None:
        # decide_route already checked this; a second check costs nothing.
        done(403, reason="no_allowed_model")
        return error_response(
            403, "no cloud model is allowed for this project", "no_allowed_model", headers
        )

    try:
        prepared = await prepare_cloud(body, effective)
    except RedactionBlocked as exc:
        done(403, reason=exc.reason)
        return error_response(
            403, f"cloud request blocked by redaction: {exc}", exc.reason, headers
        )

    # Judge the profile this payload was really redacted with, not another read of the
    # file: one swapped between reads must not pass.
    checked = await asyncio.to_thread(runtime.settings.check, config, ctx.project, prepared.profile)
    if checked is not None and checked.weakened:
        done(403, reason=WEAKENED_CODE)
        return error_response(403, checked.block_message(), WEAKENED_CODE, headers)
    settings_lines = checked.approval_lines() if checked is not None else ()

    try:
        runtime.limiter.check_size(prepared.est_tokens)
    except LimitRefused as exc:
        status = 413 if exc.code == "too_large_minute" else 429
        done(status, reason=exc.code)
        return error_response(status, exc.message, exc.code, headers)

    info = ApprovalInfo(
        project_id=ctx.project.config.project_id,
        project_name=ctx.project.config.project_name,
        models=models,
        trigger=trigger,
        est_tokens=prepared.est_tokens,
        counts=dict(prepared.counts),
        payload=prepared.payload,
        settings=settings_lines,
    )
    log_base: dict[str, FieldValue] = {
        "project": ctx.project_id,
        "route": "cloud",
        "trigger": trigger,
        "stream": stream,
    }
    timeout = config.cloud.approval_timeout_seconds

    async def producer(broadcast: Broadcast) -> None:
        await _work(
            runtime,
            prepared,
            info,
            models,
            stream,
            log_base,
            timeout,
            recheck or _unchanged,
            broadcast,
        )

    broadcast, joined = runtime.inflight.start(prepared.digest, producer)
    meta["joined"] = joined
    items = broadcast.subscribe()
    first = await anext(items, None)

    if isinstance(first, Reply):
        done(200)
        return JSONResponse(first.payload, headers=headers)
    if isinstance(first, Fail):
        done(first.status, **_code_field(first.code))
        return error_response(first.status, first.message, first.code, headers)
    if not isinstance(first, Started):
        message = first.message if isinstance(first, WorkFailed) else "the cloud request ended"
        done(502, error="internal")
        return error_response(502, message, "internal", headers)

    async def relay() -> AsyncIterator[str]:
        error: str | None = None
        try:
            async for item in items:
                if isinstance(item, Chunk):
                    yield item.text
                elif isinstance(item, Fail | WorkFailed):
                    code = item.code if isinstance(item, Fail) else "internal"
                    error = "stream_broken"
                    yield error_event(item.message, code)
                    return
        finally:
            done(200, error=error)

    stream_headers = {**headers, "Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    return StreamingResponse(relay(), media_type="text/event-stream", headers=stream_headers)
