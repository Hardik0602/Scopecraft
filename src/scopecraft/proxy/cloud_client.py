"""Generic OpenAI-compatible cloud client for the provider the user sets up.

Only the proxy uses this client, and only with a payload that has already been
redacted, passed the second secrets scan and been approved (`proxy/cloud.py`).
It knows nothing about content: it sends a dict and returns dicts.

What it does on top of a plain POST:

* sends `User-Agent: scopecraft/<version>` (a Cloudflare firewall in front of an
  API can reject Python's default agent with 403 "error code: 1010") and the key
  as a bearer token;
* sets `model` to each allowed cloud model in turn;
* reserves every send with the limiter (`proxy/limits.py`), so a retry and a
  fallback model count against the limits too;
* retries the same model once on 429, 5xx or an empty reply, after
  `Retry-After` (at most `cloud.maxRetryWaitSeconds`) or a short jittered
  backoff; a 429's `Retry-After` also pauses every other cloud send;
* moves on to the next model (`cloud.fallbackModels`) on 403, 404, 410, 429,
  5xx, an empty reply or a timeout; with no model left it raises a clear error;
* stops at once, without trying other models, on 400 (the request itself),
  413 (too large for the plan's per-minute token limit; same for every model),
  401 (the key), a Cloudflare client block (a 403 with "error code: 1010",
  reported as such, never as a key or model problem) and a network failure;
* passes on only the fields the OpenAI chat format defines (plus the
  `reasoning` / `reasoning_content` fields, which are restored but never
  logged); provider extras (`x_...` fields) are dropped.

The key is never put in an error message, a log line or a reply.
"""

from __future__ import annotations

import asyncio
import json
import os
import pwd
import random
import re
import stat
import subprocess
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

import httpx

from scopecraft import __version__
from scopecraft.config.models import CloudConfig
from scopecraft.proxy.limits import CloudLimiter, Reservation
from scopecraft.proxy.upstream import UpstreamError, error_excerpt
from scopecraft.util import childenv

T = TypeVar("T")

#: Backoff before the single retry when the provider sends no `Retry-After`
#: (jittered up to +50%, never more than `cloud.maxRetryWaitSeconds`).
RETRY_BACKOFF_SECONDS = 2.0

#: The body a Cloudflare firewall returns when it blocks a client signature.
CLOUDFLARE_BLOCK = "error code: 1010"

#: Statuses after which the same model is retried once.
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
#: Statuses after which the next fallback model is tried.
FALLBACK_STATUSES = frozenset({403, 404, 410, 429, 500, 502, 503, 504})

_TOP_FIELDS = frozenset(
    {"id", "object", "created", "model", "choices", "usage", "system_fingerprint", "service_tier"}
)
_CHOICE_FIELDS = frozenset({"index", "message", "delta", "finish_reason", "logprobs"})
_MESSAGE_FIELDS = frozenset(
    {"role", "content", "tool_calls", "function_call", "refusal", "reasoning", "reasoning_content"}
)


#: Account and request ids in provider error messages (a 413 can name the user's
#: organization, `org_01...`): hidden before the message reaches the agent.
_PROVIDER_ID_RE = re.compile(
    r"\b(?P<kind>org|organization|proj|project|user|acct|account|req|request)_"
    r"[A-Za-z0-9]{6,}\b"
)


def provider_excerpt(response: httpx.Response) -> str:
    """The provider's error message, shortened, with account and request ids hidden."""
    return _PROVIDER_ID_RE.sub(lambda m: f"{m['kind']}_<hidden>", error_excerpt(response))


#: Seconds to wait for `security`: macOS may show a dialog and wait for the user.
KEYCHAIN_TIMEOUT_SECONDS = 120


def key_label(cloud: CloudConfig) -> str:
    """Where the proxy takes the key from, for messages (never the key)."""
    if cloud.api_key_keychain_service:
        return f"the Keychain item {cloud.api_key_keychain_service!r}"
    return f"${cloud.api_key_env}"


#: The macOS Keychain tool. Always this path, never found through PATH: a program of
#: the user could put its own `security` earlier on PATH, show the same macOS prompt
#: and keep a copy of the key.
SECURITY_TOOL = Path("/usr/bin/security")


def trusted_tool(path: Path) -> str | None:
    """`path` as a string if it is a system program: a regular file (not a link) owned by
    root that neither its group nor others can write; otherwise None."""
    try:
        info = path.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0:
        return None
    if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        return None
    return str(path)


def locate_security(platform: str) -> str | None:
    """`/usr/bin/security` on macOS when it is a system program; PATH is never searched."""
    if platform != "darwin":
        return None
    return trusted_tool(SECURITY_TOOL)


def find_security() -> str | None:
    """The macOS `security` tool at its fixed path, or None (tests replace this, so no
    test reads the user's real Keychain)."""
    return locate_security(sys.platform)


def keychain_account() -> str:
    """The macOS user name: the account docs/setup.md stores the item under (`$USER`)."""
    return pwd.getpwuid(os.getuid()).pw_name


def read_keychain_key(
    service: str, *, account: str | None = None, timeout: float = KEYCHAIN_TIMEOUT_SECONDS
) -> tuple[str | None, str]:
    """(key, "") from the Keychain item with this service, or (None, why not).

    macOS asks the user to allow the read unless the item trusts `security` already.
    The key goes from `security`'s output straight into this process's memory: never
    into an environment, which other programs of the user can read. Problems
    never include the output.
    """
    tool = find_security()
    if tool is None:
        return None, "the macOS Keychain tool (`security`) is not available here"
    try:
        result = subprocess.run(
            # Service AND account: a second item with the same service under another
            # account (made by another program, trusting `security`, so no prompt)
            # must not be the one picked.
            [
                tool,
                "find-generic-password",
                "-s",
                service,
                "-a",
                account or keychain_account(),
                "-w",
            ],
            env=childenv.child_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, f"the Keychain prompt was not answered within {timeout:g} s"
    except OSError as exc:
        return None, f"cannot run `security` ({exc.__class__.__name__})"
    if result.returncode == 44:  # errSecItemNotFound
        return None, f"there is no Keychain item with service {service!r} for your macOS account"
    if result.returncode != 0:
        return None, (
            f"the Keychain did not give the key (exit {result.returncode}; "
            "access denied or the prompt was cancelled?)"
        )
    try:
        value = result.stdout.decode("utf-8").strip()
    except UnicodeDecodeError:
        return None, f"the Keychain item {service!r} does not hold text"
    if not value or any(char.isspace() for char in value):
        return None, f"the Keychain item {service!r} is empty or holds more than one word"
    return value, ""


@dataclass(frozen=True)
class LoadedKey:
    """The cloud key for the proxy, where it came from, and notes for its terminal."""

    key: str | None = field(repr=False)  # never in a repr, a traceback or a log
    source: str = "none"  # "keychain", "environment" or "none"
    notes: tuple[str, ...] = ()


def load_key(cloud: CloudConfig) -> LoadedKey:
    """The key the proxy uses: from the Keychain when `cloud.apiKeyKeychainService` is
    set (the variable is then never used), else from `cloud.apiKeyEnv`."""
    in_environment = read_key(cloud) is not None
    if cloud.api_key_keychain_service:
        notes: list[str] = []
        if in_environment:
            notes.append(
                f"{cloud.api_key_env} is set in this terminal; it is not used, but any program "
                "you run can read it from this process. Close this terminal and start the "
                "proxy in a new one where it is not set (docs/setup.md step 8)"
            )
        key, problem = read_keychain_key(cloud.api_key_keychain_service)
        if key is None:
            return LoadedKey(None, "none", (f"no cloud key: {problem}", *notes))
        return LoadedKey(key, "keychain", tuple(notes))
    key = read_key(cloud)
    if key is None:
        return LoadedKey(None, "none")
    return LoadedKey(
        key,
        "environment",
        (
            f"the cloud key comes from ${cloud.api_key_env}: any program you run can read it "
            "from this process while it runs. On a Mac, set cloud.apiKeyKeychainService "
            "(docs/setup.md step 6)",
        ),
    )


def read_key(cloud: CloudConfig) -> str | None:
    """The cloud key from the variable named by `cloud.apiKeyEnv`, or None if unset or empty."""
    value = os.environ.get(cloud.api_key_env, "").strip()
    return value or None


def forget_key(cloud: CloudConfig) -> None:
    """Remove the key's variable from this process's environment.

    Called by `scopecraft proxy start` once the cloud client has read the key, so no
    program the proxy starts afterwards (git in a project folder, osascript) can
    inherit it, whatever environment the caller passes.
    """
    os.environ.pop(cloud.api_key_env, None)


def standard_fields(event: dict[str, Any]) -> dict[str, Any]:
    """Keep only the OpenAI chat-completion fields of a reply or a stream chunk."""
    out = {key: value for key, value in event.items() if key in _TOP_FIELDS}
    choices = out.get("choices")
    if isinstance(choices, list):
        kept: list[Any] = []
        for choice in choices:
            if not isinstance(choice, dict):
                continue
            item = {key: value for key, value in choice.items() if key in _CHOICE_FIELDS}
            for name in ("message", "delta"):
                part = item.get(name)
                if isinstance(part, dict):
                    item[name] = {k: v for k, v in part.items() if k in _MESSAGE_FIELDS}
            kept.append(item)
        out["choices"] = kept
    usage = out.get("usage")
    if usage is not None and not isinstance(usage, dict):
        del out["usage"]
    return out


def total_tokens(event: dict[str, Any]) -> int | None:
    """The provider's token count for a reply or final stream chunk, if it sent one."""
    # Some providers put the usage in an extension object (`x_<provider>`) instead.
    extensions = [
        value.get("usage")
        for name, value in event.items()
        if name.startswith("x_") and isinstance(value, dict)
    ]
    for usage in (event.get("usage"), *extensions):
        if isinstance(usage, dict):
            value = usage.get("total_tokens")
            if isinstance(value, int) and not isinstance(value, bool):
                return value
    return None


def has_answer(event: dict[str, Any]) -> bool:
    """True if a reply or chunk carries answer text, a refusal or a tool call."""
    choices = event.get("choices")
    if not isinstance(choices, list):
        return False
    for choice in choices:
        if not isinstance(choice, dict):
            continue
        for name in ("message", "delta"):
            part = choice.get(name)
            if not isinstance(part, dict):
                continue
            if part.get("tool_calls") or part.get("function_call"):
                return True
            for text_field in ("content", "refusal"):
                text = part.get(text_field)
                if isinstance(text, str) and text:
                    return True
    return False


@dataclass
class Attempt:
    """One send to the provider, for the log (model by position, never by content)."""

    model_index: int
    status: int | None
    outcome: str  # "ok", "retry", "fallback", "stop"


@dataclass
class ModelList:
    """The provider's `GET /models` answer, for `scopecraft doctor`."""

    status: int
    ids: list[str]
    # A 403 from the provider's firewall (Cloudflare), not about the key or a model.
    client_blocked: bool = False


@dataclass
class CloudReply:
    """A non-streamed cloud reply, already reduced to the standard fields."""

    payload: dict[str, Any]
    model: str
    attempts: list[Attempt] = field(default_factory=list)


class _Retryable(Exception):
    """An attempt failed in a way that allows a retry or the next model."""

    def __init__(
        self,
        error: UpstreamError,
        *,
        retry: bool,
        fallback: bool,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(error.message)
        self.error = error
        self.retry = retry
        self.fallback = fallback
        self.retry_after = retry_after


def _release_if_rejected(reservation: Reservation, error: UpstreamError) -> None:
    """A send the provider answered with an error status used no tokens: free its share.

    Without this, a reservation of the whole per-minute budget would make the retry
    or the fallback model wait a minute. A timeout or a network failure keeps its
    reservation (the provider may have processed it). A reply that reported usage
    was already settled, and `settle` works only once.
    """
    if error.upstream_status is not None and error.upstream_status != 200:
        reservation.settle(0)


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after", "").strip()
    try:
        seconds = float(value)
    except ValueError:
        return None
    return seconds if seconds >= 0 else None


class CloudStream:
    """An open streamed reply. `events()` yields chunk dicts; `"[DONE]"` ends it."""

    def __init__(
        self,
        response: httpx.Response,
        parser: AsyncIterator[tuple[dict[str, Any] | str, int | None]],
        buffered: list[tuple[dict[str, Any] | str, int | None]],
        model: str,
        attempts: list[Attempt],
        reservation: Reservation,
        client: CloudClient,
    ) -> None:
        self._response = response
        self._parser = parser
        self._buffered = buffered
        self.model = model
        self.attempts = attempts
        self._reservation = reservation
        self._client = client

    async def events(self) -> AsyncIterator[dict[str, Any] | str]:
        """Yield standard-field chunks, then "[DONE]". A break part-way raises UpstreamError."""
        tokens: int | None = None
        try:
            for item, count in self._buffered:
                tokens = count if count is not None else tokens
                yield item
                if item == "[DONE]":
                    return
            async for item, count in self._parser:
                tokens = count if count is not None else tokens
                yield item
                if item == "[DONE]":
                    return
            yield "[DONE]"
        except httpx.HTTPError as exc:
            reason = self._client._connection_error(exc).message
            raise UpstreamError(
                "stream_broken", f"the cloud model's reply stopped part-way: {reason}"
            ) from None
        finally:
            if tokens is not None:
                self._reservation.settle(tokens)
            await self._response.aclose()

    async def aclose(self) -> None:
        await self._response.aclose()


class CloudClient:
    """Async client for `cloud.baseUrl`. One instance is shared by all requests."""

    def __init__(
        self,
        cloud: CloudConfig,
        limiter: CloudLimiter,
        *,
        key: str | None,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        self.cloud = cloud
        self.limiter = limiter
        self._key = key
        self._sleep = sleep
        self._jitter = jitter
        base = cloud.base_url.rstrip("/")
        self._url = base + "/chat/completions"
        self.models_url = base + "/models"
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(float(cloud.request_timeout_seconds)),
            headers={"User-Agent": f"scopecraft/{__version__}"},
            transport=transport,
            # No system proxy or .netrc: only the configured URL and key are used.
            trust_env=False,
        )

    @property
    def key_present(self) -> bool:
        return self._key is not None

    async def aclose(self) -> None:
        await self._client.aclose()

    def _headers(self) -> dict[str, str]:
        if self._key is None:
            raise UpstreamError(
                "cloud_no_key",
                f"no cloud key: the proxy found none in {key_label(self.cloud)} when it "
                "started; store it there (docs/setup.md step 6) and restart the proxy",
                status=503,
            )
        return {"Authorization": f"Bearer {self._key}"}

    # --- errors ----------------------------------------------------------------------

    def _connection_error(self, exc: httpx.HTTPError) -> UpstreamError:
        if isinstance(exc, httpx.TimeoutException):
            return UpstreamError(
                "timeout",
                f"the cloud provider ({self.cloud.provider_label}) did not answer within "
                f"{self.cloud.request_timeout_seconds} s (cloud.requestTimeoutSeconds)",
                status=504,
            )
        return UpstreamError(
            "unreachable",
            f"the cloud provider ({self.cloud.provider_label}) is not reachable "
            f"({exc.__class__.__name__}); check the network",
            status=502,
        )

    def _classify(self, response: httpx.Response, model: str) -> UpstreamError | _Retryable:
        """Turn a non-200 response into a final error or a retryable one."""
        code = response.status_code
        excerpt = provider_excerpt(response)
        detail = f": {excerpt}" if excerpt else ""
        if code == 403 and CLOUDFLARE_BLOCK in response.text:
            return UpstreamError(
                "cloud_client_blocked",
                f"the cloud provider's firewall blocked the proxy's client "
                f"signature (HTTP 403, {CLOUDFLARE_BLOCK}); this is not a key or model problem",
                status=502,
                upstream_status=code,
            )
        if code == 401:
            return UpstreamError(
                "cloud_key_rejected",
                f"the cloud provider rejected the key in {key_label(self.cloud)} (HTTP 401)",
                status=502,
                upstream_status=code,
            )
        if code == 413:
            # e.g. "Request too large ... on tokens per minute". Every
            # fallback model has the same plan limit, so none is tried.
            return UpstreamError(
                "cloud_too_large",
                "the cloud provider refused the request as too large for its per-minute token "
                f"limit (HTTP 413){detail}. The prompt was larger than the proxy estimated: "
                "shorten or compact the conversation, or raise cloud.tokenEstimateFactor",
                status=413,
                upstream_status=code,
            )
        if code == 400:
            return UpstreamError(
                "upstream_status",
                f"the cloud provider rejected the request (HTTP 400){detail}",
                status=400,
                upstream_status=code,
            )
        error = UpstreamError(
            "cloud_rate_limited" if code == 429 else "upstream_status",
            f"the cloud model {model} returned HTTP {code}{detail}",
            status=429 if code == 429 else 502,
            upstream_status=code,
        )
        if code in FALLBACK_STATUSES or code in RETRY_STATUSES:
            return _Retryable(
                error,
                retry=code in RETRY_STATUSES,
                fallback=code in FALLBACK_STATUSES,
                retry_after=_retry_after(response),
            )
        return error

    def _empty(self, model: str) -> _Retryable:
        return _Retryable(
            UpstreamError(
                "cloud_empty",
                f"the cloud model {model} returned an empty reply",
                status=502,
            ),
            retry=True,
            fallback=True,
        )

    # --- the attempt loop --------------------------------------------------------------

    async def _wait_before_retry(self, failure: _Retryable) -> bool:
        """Sleep before the single retry; False if the provider asks for too long a wait."""
        cap = float(self.cloud.max_retry_wait_seconds)
        if failure.retry_after is not None:
            if failure.error.upstream_status == 429:
                self.limiter.hold(failure.retry_after)
            if failure.retry_after > cap:
                failure.error.message += (
                    f"; the provider asks to wait {int(failure.retry_after)} s, longer than "
                    f"cloud.maxRetryWaitSeconds ({int(cap)})"
                )
                return False
            wait = failure.retry_after
        else:
            wait = min(RETRY_BACKOFF_SECONDS * (1 + 0.5 * self._jitter()), cap)
        if wait > 0:
            await self._sleep(wait)
        return True

    async def _run(
        self,
        models: tuple[str, ...],
        est_tokens: int,
        attempt: Callable[[str, Reservation], Awaitable[T]],
    ) -> tuple[T, str, list[Attempt]]:
        if not models:
            raise UpstreamError("cloud_no_model", "no cloud model is allowed for this project")
        self._headers()  # fail before any reservation when there is no key
        attempts: list[Attempt] = []
        last: UpstreamError | None = None
        for index, model in enumerate(models):
            tries = 0
            while True:
                tries += 1
                reservation = await self.limiter.acquire(
                    est_tokens, timeout=float(self.cloud.request_timeout_seconds)
                )
                try:
                    result = await attempt(model, reservation)
                except _Retryable as failure:
                    last = failure.error
                    _release_if_rejected(reservation, failure.error)
                    if failure.retry and tries == 1 and await self._wait_before_retry(failure):
                        attempts.append(Attempt(index, failure.error.upstream_status, "retry"))
                        continue
                    if failure.fallback:
                        attempts.append(Attempt(index, failure.error.upstream_status, "fallback"))
                        break
                    attempts.append(Attempt(index, failure.error.upstream_status, "stop"))
                    failure.error.attempts = attempts
                    raise failure.error from None
                except UpstreamError as error:
                    _release_if_rejected(reservation, error)
                    attempts.append(Attempt(index, error.upstream_status, "stop"))
                    error.attempts = attempts
                    raise
                attempts.append(Attempt(index, 200, "ok"))
                return result, model, attempts
        if last is None:  # unreachable: every model either returned or recorded a failure
            raise UpstreamError("cloud_no_model", "no cloud model was tried")
        tried = len(models)
        last.message += (
            f" (tried {tried} cloud model{'s' if tried != 1 else ''}; "
            "no further fallback in cloud.fallbackModels)"
        )
        last.attempts = attempts
        raise last

    async def complete(
        self, payload: dict[str, Any], models: tuple[str, ...], est_tokens: int
    ) -> CloudReply:
        """Send a non-streamed request; return the reply reduced to the standard fields."""

        async def attempt(model: str, reservation: Reservation) -> dict[str, Any]:
            body = {**payload, "model": model, "stream": False}
            body.pop("stream_options", None)
            try:
                response = await self._client.post(self._url, json=body, headers=self._headers())
            except httpx.TimeoutException as exc:
                raise _Retryable(self._connection_error(exc), retry=False, fallback=True) from None
            except httpx.HTTPError as exc:
                raise self._connection_error(exc) from None
            if response.status_code != 200:
                problem = self._classify(response, model)
                raise problem
            try:
                data = response.json()
            except ValueError:
                data = None
            if not isinstance(data, dict):
                raise UpstreamError(
                    "upstream_body",
                    "the cloud provider returned a reply that is not a JSON object",
                    upstream_status=200,
                )
            tokens = total_tokens(data)
            if tokens is not None:
                reservation.settle(tokens)
            if not has_answer(data):
                raise self._empty(model)
            return standard_fields(data)

        data, model, attempts = await self._run(models, est_tokens, attempt)
        return CloudReply(payload=data, model=model, attempts=attempts)

    async def _parse(
        self, response: httpx.Response
    ) -> AsyncIterator[tuple[dict[str, Any] | str, int | None]]:
        """Parse SSE `data:` lines into (standard-field chunk, token count) or "[DONE]"."""
        async for line in response.aiter_lines():
            line = line.strip()
            if not line.startswith("data:"):
                continue
            data = line[len("data:") :].strip()
            if data == "[DONE]":
                yield "[DONE]", None
                return
            try:
                event = json.loads(data)
            except ValueError:
                raise UpstreamError(
                    "upstream_body", "the cloud provider sent a stream event that is not JSON"
                ) from None
            if not isinstance(event, dict):
                continue
            if "error" in event:
                raise UpstreamError(
                    "stream_broken", "the cloud provider reported an error part-way through"
                )
            yield standard_fields(event), total_tokens(event)

    async def open_stream(
        self, payload: dict[str, Any], models: tuple[str, ...], est_tokens: int
    ) -> CloudStream:
        """Start a streamed request. Errors, and an empty reply, are raised before any
        chunk is returned, so the caller can still answer with a clean error.

        Chunks before the first answer text or tool call (role-only or reasoning
        chunks) are read and held, so an empty stream counts as an empty reply.
        """

        async def attempt(model: str, reservation: Reservation) -> CloudStream:
            body = {**payload, "model": model, "stream": True}
            request = self._client.build_request(
                "POST", self._url, json=body, headers=self._headers()
            )
            try:
                response = await self._client.send(request, stream=True)
            except httpx.TimeoutException as exc:
                raise _Retryable(self._connection_error(exc), retry=False, fallback=True) from None
            except httpx.HTTPError as exc:
                raise self._connection_error(exc) from None
            if response.status_code != 200:
                try:
                    await response.aread()
                except httpx.HTTPError:
                    pass
                finally:
                    await response.aclose()
                raise self._classify(response, model)
            buffered: list[tuple[dict[str, Any] | str, int | None]] = []
            # One parser for the whole reply: the held chunks and the rest come from it.
            parser = self._parse(response)
            try:
                async for item, tokens in parser:
                    buffered.append((item, tokens))
                    if item == "[DONE]" or (isinstance(item, dict) and has_answer(item)):
                        break
            except httpx.TimeoutException as exc:
                await response.aclose()
                raise _Retryable(self._connection_error(exc), retry=False, fallback=True) from None
            except httpx.HTTPError as exc:
                await response.aclose()
                raise self._connection_error(exc) from None
            except UpstreamError:
                await response.aclose()
                raise
            if not any(isinstance(item, dict) and has_answer(item) for item, _ in buffered):
                counts = [tokens for _, tokens in buffered if tokens is not None]
                if counts:
                    reservation.settle(counts[-1])
                await response.aclose()
                raise self._empty(model)
            return CloudStream(response, parser, buffered, model, [], reservation, self)

        stream, _model, attempts = await self._run(models, est_tokens, attempt)
        stream.attempts = attempts
        return stream

    async def list_models(self) -> ModelList:
        """`GET /models` (no prompt content is sent): the status and the model ids listed."""
        try:
            response = await self._client.get(self.models_url, headers=self._headers())
        except httpx.HTTPError as exc:
            raise self._connection_error(exc) from None
        if response.status_code != 200:
            blocked = response.status_code == 403 and CLOUDFLARE_BLOCK in response.text
            return ModelList(response.status_code, [], client_blocked=blocked)
        try:
            data = response.json()
        except ValueError:
            return ModelList(response.status_code, [])
        items = data.get("data") if isinstance(data, dict) else None
        ids = [
            item["id"]
            for item in items or []
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        ]
        return ModelList(200, ids)
