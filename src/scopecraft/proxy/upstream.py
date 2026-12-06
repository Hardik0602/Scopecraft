"""Client for the local model server (LM Studio's OpenAI-compatible API).

The proxy forwards chat requests here. Before sending, `prepare_local_request`:

* replaces `model` with a configured id (the proxy, not the agent, picks the model):
  `local.secondModel` when the agent asked for the `local2` model, else `local.model`
  (`pick_local_model`, D23);
* adds `local.requestDefaults` fields the request does not set itself;
* on a background request (the hidden agents' `loaded` model), sets the
  `local.backgroundRequest` fields over the request's own (D24);
* caps the requested output tokens so prompt + answer fit in
  `local.maxContextTokens` (OpenCode asks for 32,000; see decisions.md ideas).
  The prompt size is a chars/4 estimate, so this never refuses a request:
  `context_overflow` routing is M6's job, and LM Studio reports a prompt that
  really is too long.

Everything else, including `tools`, `tool_choice` and the messages, is passed
through unchanged. Failures become `UpstreamError` with a message the agent can
show the user; no stack traces, and nothing here logs content.
"""

from __future__ import annotations

import copy
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Literal, TypeGuard

import httpx

from scopecraft import __version__
from scopecraft.config.models import LocalConfig
from scopecraft.opencode_config import LOADED_MODEL_KEY, SECOND_MODEL_KEY

#: The output-token cap never goes below this, even when the prompt estimate
#: says the context is nearly full: the estimate is rough, and a request with
#: room for only a handful of tokens is better rejected by LM Studio itself.
MIN_OUTPUT_TOKENS = 256

#: Characters per token for the prompt-size estimate (the M0 measurements used chars/4).
CHARS_PER_TOKEN = 4

#: Request fields that cap the answer length (the newer and the older OpenAI name).
OUTPUT_LIMIT_FIELDS = ("max_completion_tokens", "max_tokens")

LocalSlot = Literal["main", "second"]
#: What the agent asked for: one of the two models, or `loaded` (the hidden agents, M10b).
Requested = Literal["main", "second", "loaded"]

#: Longest piece of an upstream error message passed back to the agent.
_ERROR_EXCERPT_CHARS = 300

ErrorKind = Literal[
    "unreachable",
    "timeout",
    "upstream_status",
    "upstream_body",
    "stream_broken",
    "model_load_failed",
    # cloud only (proxy/cloud_client.py)
    "cloud_no_key",
    "cloud_no_model",
    "cloud_key_rejected",
    "cloud_client_blocked",
    "cloud_rate_limited",
    "cloud_empty",
    "cloud_too_large",
]


class UpstreamError(Exception):
    """The local model server could not answer.

    `status` is the HTTP status the proxy should return to the agent;
    `kind` is a log-safe code (util/logging `error` vocabulary).
    """

    def __init__(
        self,
        kind: ErrorKind,
        message: str,
        *,
        status: int = 502,
        upstream_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.kind: ErrorKind = kind
        self.message = message
        self.status = status
        self.upstream_status = upstream_status
        # Cloud sends made before this error (model position and status only; for the log).
        self.attempts: list[Any] = []


@dataclass(frozen=True)
class PreparedRequest:
    """A chat request ready for the local server, plus metadata for the log."""

    body: dict[str, Any]
    est_prompt_tokens: int
    max_tokens: int
    clamped: bool

    @property
    def stream(self) -> bool:
        return self.body.get("stream") is True


def estimate_prompt_tokens(body: dict[str, Any]) -> int:
    """Rough prompt size: characters of messages and tool definitions divided by 4."""
    parts = [body.get("messages", []), body.get("tools", []), body.get("functions", [])]
    text = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
    return len(text) // CHARS_PER_TOKEN


def _is_count(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def requested_slot(body: dict[str, Any]) -> Requested:
    """Which local model the agent asked for: "second" for `local2` (also written
    `<provider>/local2`), "loaded" for `loaded` (the hidden agents, M10b), "main" for
    anything else, including no `model` at all."""
    model = body.get("model")
    key = model.rsplit("/", 1)[-1] if isinstance(model, str) else None
    if key == SECOND_MODEL_KEY:
        return "second"
    if key == LOADED_MODEL_KEY:
        return "loaded"
    return "main"


def pick_local_model(body: dict[str, Any], local: LocalConfig) -> tuple[LocalSlot, str | None]:
    """(slot, model id) for a request for the main or second model; the id is None when
    the agent asked for the second model and `local.secondModel` is not set (the caller
    refuses it). A `loaded` request is resolved by `ModelManager.resolve_loaded`."""
    slot: LocalSlot = "second" if requested_slot(body) == "second" else "main"
    return slot, local.second_model if slot == "second" else local.model


def prepare_local_request(
    body: dict[str, Any],
    local: LocalConfig,
    model: str | None = None,
    *,
    background_fields: dict[str, Any] | None = None,
) -> PreparedRequest:
    """Return a copy of `body` adjusted for the local model (see module docstring).

    `model` is the id to send (from `pick_local_model`); None means `local.model`.
    `background_fields` (a background request's `local.backgroundRequest`, D24) are set
    over whatever the request and `local.requestDefaults` say.
    The caller's dict is never modified.
    """
    out = dict(body)
    for key, value in local.request_defaults.items():
        if key not in out:
            out[key] = copy.deepcopy(value)
    for key, value in (background_fields or {}).items():
        out[key] = copy.deepcopy(value)
    out["model"] = model or local.model

    est = estimate_prompt_tokens(out)
    limit = max(local.max_context_tokens - est, MIN_OUTPUT_TOKENS)
    clamped = False
    for field in OUTPUT_LIMIT_FIELDS:
        requested = out.get(field)
        # A non-integer value is left for the server to judge (and reject).
        if _is_count(requested) and requested > limit:
            out[field] = limit
            clamped = True
    caps = [value for field in OUTPUT_LIMIT_FIELDS if _is_count(value := out.get(field))]
    if not caps:
        # No cap requested: set one, so the answer cannot run past the context.
        out["max_tokens"] = limit
        caps = [limit]
    effective = min(caps)
    return PreparedRequest(body=out, est_prompt_tokens=est, max_tokens=effective, clamped=clamped)


def error_excerpt(response: httpx.Response) -> str:
    """The upstream server's own error message, shortened; '' if there is none."""
    try:
        payload = response.json()
    except ValueError:
        text = response.text.strip()
    else:
        error = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(error, dict):
            text = str(error.get("message", ""))
        elif isinstance(error, str):
            text = error
        else:
            text = ""
    text = " ".join(text.split())
    if len(text) > _ERROR_EXCERPT_CHARS:
        text = text[: _ERROR_EXCERPT_CHARS - 1] + "…"
    return text


def new_local_http_client(
    local: LocalConfig,
    *,
    timeout: httpx.Timeout,
    transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.AsyncClient:
    """An HTTP client for LM Studio on this machine (`local.endpoint`'s host; loopback
    unless `local.allowNonLoopback`). HTTP clients are built only here and in the cloud
    client (tests/unit/test_cloud_egress.py); `proxy/lmstudio.py` uses this one."""
    return httpx.AsyncClient(
        timeout=timeout,
        headers={"User-Agent": f"scopecraft/{__version__}"},
        transport=transport,
        # LM Studio is local; never pick up a system proxy for it.
        trust_env=False,
    )


class LocalClient:
    """Async client for `local.endpoint`. One instance is shared by all requests."""

    def __init__(
        self, local: LocalConfig, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.local = local
        self._url = local.endpoint.rstrip("/") + "/chat/completions"
        self._client = new_local_http_client(
            local, timeout=httpx.Timeout(float(local.request_timeout_seconds)), transport=transport
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    def _connection_error(self, exc: httpx.HTTPError) -> UpstreamError:
        if isinstance(exc, httpx.TimeoutException):
            return UpstreamError(
                "timeout",
                f"the local model at {self.local.endpoint} did not answer within "
                f"{self.local.request_timeout_seconds} s (local.requestTimeoutSeconds)",
                status=504,
            )
        return UpstreamError(
            "unreachable",
            f"the local model server is not reachable at {self.local.endpoint} "
            f"({exc.__class__.__name__}); start LM Studio's local server and load "
            f"{self.local.model}",
            status=502,
        )

    def _status_error(self, response: httpx.Response) -> UpstreamError:
        excerpt = error_excerpt(response)
        detail = f": {excerpt}" if excerpt else ""
        # A 400 is about the request itself (e.g. the prompt is too long), so the
        # agent gets a 400 too; anything else is the server's problem.
        status = 400 if response.status_code == 400 else 502
        return UpstreamError(
            "upstream_status",
            f"the local model server returned HTTP {response.status_code}{detail}",
            status=status,
            upstream_status=response.status_code,
        )

    async def complete(self, prepared: PreparedRequest) -> dict[str, Any]:
        """Send a non-streaming request and return the JSON reply unchanged."""
        try:
            response = await self._client.post(self._url, json=prepared.body)
        except httpx.HTTPError as exc:
            raise self._connection_error(exc) from None
        if response.status_code != 200:
            raise self._status_error(response)
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            raise UpstreamError(
                "upstream_body",
                "the local model server returned a reply that is not a JSON object",
                upstream_status=response.status_code,
            )
        return payload

    async def open_stream(self, prepared: PreparedRequest) -> LocalStream:
        """Start a streaming request; raise UpstreamError before any byte reaches the agent.

        The caller must iterate the returned stream (or call `aclose`) so the
        connection is released.
        """
        request = self._client.build_request("POST", self._url, json=prepared.body)
        try:
            response = await self._client.send(request, stream=True)
        except httpx.HTTPError as exc:
            raise self._connection_error(exc) from None
        if response.status_code != 200:
            try:
                await response.aread()
            except httpx.HTTPError:
                pass
            finally:
                await response.aclose()
            raise self._status_error(response)
        return LocalStream(response, self)


class LocalStream:
    """An open streaming reply. Yields server-sent-event lines, each ending in '\\n'."""

    def __init__(self, response: httpx.Response, client: LocalClient) -> None:
        self._response = response
        self._client = client

    async def lines(self) -> AsyncIterator[str]:
        """Yield each SSE line as received (blank lines included, so events stay separate).

        A dropped connection or timeout mid-stream raises UpstreamError("stream_broken").
        """
        try:
            async for line in self._response.aiter_lines():
                yield line + "\n"
        except httpx.HTTPError as exc:
            reason = self._client._connection_error(exc).message
            raise UpstreamError(
                "stream_broken", f"the local model's reply stopped part-way: {reason}"
            ) from None
        finally:
            await self._response.aclose()

    async def aclose(self) -> None:
        await self._response.aclose()


#: LM Studio statuses that mean "this request's fields are not accepted": a background
#: request refused with one of them is sent once more without `local.backgroundRequest`.
FIELD_REFUSAL_STATUSES = frozenset({400, 422})


def refused_fields(exc: UpstreamError) -> bool:
    """Did the local server refuse the request itself (not fail to answer it)?"""
    return exc.upstream_status in FIELD_REFUSAL_STATUSES
