"""Loading and swapping the local models in LM Studio (M10b, D23).

A 24 GB Mac holds Gemma 4 26B (15.6 GB) or Qwen2.5 Coder 14B (8.3 GB), not both, and
LM Studio does not unload one model to load another: it refuses the load ("insufficient
system resources"). With `local.manageLoading` (the default), the proxy makes sure the
model a local request needs is loaded before sending it:

* loaded already, with a context of at least `local.maxContextTokens`: nothing to do;
* otherwise it asks LM Studio to load it at `local.maxContextTokens`. If LM Studio
  refuses for lack of memory, it unloads Scopecraft's other configured model and tries
  once more. Models the user loaded that Scopecraft does not manage are never unloaded;
  when they leave no room, the error names them;
* a swap waits until the user's chat answers still running on the other model have
  finished (never for a hidden agent's request: unloading its model just ends it), and
  only one check or swap runs at a time. Requests for a model a chat is answering on go
  straight through.

Hidden agents (title, summary, compaction, sub-agents) ask for the `loaded` model id;
`resolve_loaded` maps it to the Scopecraft model asked for most recently (or loaded
now, else the main one), so they never cause a swap of their own.

It talks to LM Studio's native REST API (`/api/v1/models`, `/models/load`,
`/models/unload`, measured in the M10b spike): loading a model that is already loaded
would make a second instance (`<key>:2`), so the list is always read first. Without that
API (an older LM Studio), management turns itself off and requests go through as before.
Nothing here sends or logs prompt content.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from scopecraft.config.models import LocalConfig
from scopecraft.proxy.upstream import (
    LocalSlot,
    UpstreamError,
    error_excerpt,
    new_local_http_client,
)
from scopecraft.util.logging import log_event

#: How long a hidden-agent request (`loaded`) waits, when the proxy has not served any
#: model yet, for the chat's own request to say which model it wants. OpenCode sends the
#: title request at the same moment as the first message.
FOLLOW_GRACE_SECONDS = 0.5

#: Read timeout for listing models and for unloading one (loading uses
#: `local.loadTimeoutSeconds`).
_LIST_TIMEOUT_SECONDS = 10.0

#: LM Studio's error type for a load it refused (e.g. not enough memory).
_LOAD_FAILED = "model_load_failed"

Instances = dict[str, list[tuple[str, int | None]]]


def native_api_base(endpoint: str) -> str:
    """LM Studio's native REST API root for an OpenAI-style `local.endpoint`.

    `http://127.0.0.1:1234/v1` -> `http://127.0.0.1:1234/api/v1` (same host and port).
    """
    parts = urlsplit(endpoint)
    return urlunsplit((parts.scheme, parts.netloc, "/api/v1", "", ""))


def parse_instances(payload: Any) -> Instances:
    """`GET /api/v1/models` -> {model key: [(instance id, context length), ...]} for
    every model with at least one loaded instance."""
    loaded: Instances = {}
    models = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(models, list):
        raise ValueError("no models list")
    for entry in models:
        if not isinstance(entry, dict) or not isinstance(entry.get("key"), str):
            continue
        found: list[tuple[str, int | None]] = []
        for instance in entry.get("loaded_instances") or []:
            if not isinstance(instance, dict) or not isinstance(instance.get("id"), str):
                continue
            config = instance.get("config")
            context = config.get("context_length") if isinstance(config, dict) else None
            found.append((instance["id"], context if isinstance(context, int) else None))
        if found:
            loaded[entry["key"]] = found
    return loaded


class Lease:
    """One request's use of a local model; `release()` when its answer is complete."""

    def __init__(self, release: Callable[[], None] | None = None) -> None:
        self._release = release

    def release(self) -> None:
        if self._release is not None:
            release, self._release = self._release, None
            release()


class ModelManager:
    """Keeps the model each local request needs loaded in LM Studio (module docstring).

    One instance per proxy; used from the event loop only.
    """

    def __init__(
        self,
        local: LocalConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        enabled: bool | None = None,
    ) -> None:
        self.local = local
        # `enabled` overrides `local.manageLoading` (tests whose fake LM Studio only
        # answers chat requests turn it off).
        self.enabled = local.manage_loading if enabled is None else enabled
        self._api = native_api_base(local.endpoint)
        self._client = new_local_http_client(
            local,
            timeout=httpx.Timeout(_LIST_TIMEOUT_SECONDS, read=float(local.load_timeout_seconds)),
            transport=transport,
        )
        self._cond = asyncio.Condition()
        self._in_use: dict[str, int] = {}
        self._busy = False  # a check or swap is running
        self._preferred: str | None = None  # the model asked for most recently
        self._wakeups: set[asyncio.Task[None]] = set()  # kept so they are not collected
        # How many unloads the proxy has started. A background request that fails after
        # this changed may have been ended by a swap (security review of 39eda70).
        self.unloads = 0

    async def aclose(self) -> None:
        await self._client.aclose()

    # --- which model ------------------------------------------------------------------

    def managed(self) -> list[str]:
        """The configured local models: main first, then the second one if set."""
        models = [self.local.model]
        if self.local.second_model is not None:
            models.append(self.local.second_model)
        return models

    def wanted(self) -> str | None:
        """The model the user's chats asked for most recently (None before the first).
        It changes as soon as a chat asks for another model, before any swap starts."""
        return self._preferred

    def slot_of(self, model: str) -> LocalSlot:
        return "second" if model == self.local.second_model else "main"

    async def resolve_loaded(self) -> str:
        """The model for a request that asked for `loaded` (the hidden agents)."""
        if not self.enabled:  # never ask LM Studio when loading is not managed
            return self._preferred or self.local.model
        if self._preferred is None:
            await asyncio.sleep(FOLLOW_GRACE_SECONDS)  # let the chat's own request arrive
        if self._preferred is not None:
            return self._preferred
        try:
            loaded = await self._list()
        except UpstreamError:
            return self.local.model
        for model in self.managed():
            if model in loaded:
                return model
        return self.local.model

    # --- leases -----------------------------------------------------------------------

    async def acquire(self, model: str, *, follower: bool = False) -> Lease:
        """Make sure `model` is loaded, then count this request as using it.

        A `follower` (a hidden agent's `loaded` request: title, summary) is not counted:
        a swap never waits for it, and unloading its model just ends it. In the M10b
        user check a title request on a thinking model ran for over two minutes and held
        up the user's switch to the other model.

        Raises UpstreamError when LM Studio cannot be reached or cannot load it.
        """
        if not follower:
            self._preferred = model
        if not self.enabled:
            return Lease()
        async with self._cond:
            while True:
                if not self._busy:
                    if self._in_use.get(model, 0) > 0:  # a chat is answering on it: loaded
                        return self._take(model, follower)
                    if not any(n > 0 for m, n in self._in_use.items() if m != model):
                        self._busy = True
                        break
                    # A chat is answering on another model: go ahead only if ours is
                    # loaded too (both fit), else wait for that answer to finish.
                    if await self._loaded_enough_unlocked(model):
                        return self._take(model, follower)
                await self._cond.wait()
        try:
            await self._ensure_loaded(model)
        except BaseException:
            async with self._cond:
                self._busy = False
                self._cond.notify_all()
            raise
        async with self._cond:
            self._busy = False
            lease = self._take(model, follower)
            self._cond.notify_all()
        return lease

    def _take(self, model: str, follower: bool = False) -> Lease:
        if follower:
            return Lease()  # never holds up a swap
        self._in_use[model] = self._in_use.get(model, 0) + 1
        loop = asyncio.get_running_loop()  # _take runs inside acquire(), on the loop

        def release() -> None:
            # May run outside the event loop (Starlette runs a plain background function
            # in a worker thread), so the count and the wake-up go through the loop
            # (M10 security review, finding 1).
            def done() -> None:
                self._in_use[model] -= 1
                task = loop.create_task(self._notify())
                self._wakeups.add(task)
                task.add_done_callback(self._wakeups.discard)

            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is loop:
                done()
            else:
                # A closed loop (the proxy is stopping) raises; then nothing waits.
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(done)

        return Lease(release)

    async def _notify(self) -> None:
        async with self._cond:
            self._cond.notify_all()

    async def _loaded_enough_unlocked(self, model: str) -> bool:
        """Is `model` loaded with enough context? Reads the list without holding the
        condition's lock, so other requests are not held up meanwhile."""
        self._cond.release()
        try:
            loaded = await self._list()
        except UpstreamError:
            return False
        finally:
            await self._cond.acquire()
        return any(_enough(ctx, self.local.max_context_tokens) for _, ctx in loaded.get(model, []))

    # --- LM Studio calls --------------------------------------------------------------

    async def _ensure_loaded(self, model: str) -> None:
        want = self.local.max_context_tokens
        loaded = await self._list()
        if not self.enabled:  # the native API is missing: LM Studio loads on first use
            return
        mine = loaded.get(model, [])
        if any(_enough(ctx, want) for _, ctx in mine):
            return
        started = time.monotonic()
        unloaded = 0
        for instance, _ in mine:  # loaded with too small a context: load it again
            await self._unload(instance)
            unloaded += 1
        refused = await self._load(model, want)
        made_room: list[str] = []
        if refused is not None:  # not enough memory: make room from Scopecraft's models only
            for other in self.managed():
                if other == model or not loaded.get(other):
                    continue
                for instance, _ in loaded[other]:
                    await self._unload(instance)
                    unloaded += 1
                made_room.append(other)
            refused = await self._load(model, want) if made_room else refused
        if refused is not None:
            foreign = sorted(key for key in loaded if key not in self.managed())
            self._log(model, started, unloaded, error="model_load_failed")
            hint = (
                f" Models loaded outside Scopecraft take the memory: {', '.join(foreign)}; "
                "unload them in LM Studio."
                if foreign
                else ""
            )
            if made_room:
                hint += f" ({', '.join(made_room)} was unloaded to make room.)"
            raise UpstreamError(
                "model_load_failed",
                f"LM Studio could not load {model}: {refused}.{hint}",
                status=503,
            )
        self._log(model, started, unloaded)

    def _log(self, model: str, started: float, unloaded: int, error: str | None = None) -> None:
        log_event(
            "model_load",
            local_model=self.slot_of(model),
            unloaded=unloaded,
            error=error,
            latency_ms=int((time.monotonic() - started) * 1000),
        )

    async def _list(self) -> Instances:
        response = await self._call("GET", "/models")
        if response.status_code == 404:  # an LM Studio without the native API
            self.enabled = False
            log_event("model_load", error="load_api_missing")
            return {}
        if response.status_code != 200:
            raise self._status_error("list the loaded models", response)
        try:
            return parse_instances(response.json())
        except ValueError:
            raise UpstreamError(
                "upstream_body", "LM Studio's model list could not be read", status=502
            ) from None

    async def _load(self, model: str, context: int) -> str | None:
        """Load `model`; None on success, else LM Studio's reason when it refused for
        lack of resources. Any other failure raises UpstreamError."""
        response = await self._call(
            "POST", "/models/load", json={"model": model, "context_length": context}
        )
        if response.status_code == 200:
            return None
        if _error_type(response) == _LOAD_FAILED:
            return error_excerpt(response) or "not enough memory"
        raise self._status_error(f"load {model}", response)

    async def _unload(self, instance: str) -> None:
        self.unloads += 1  # before the call: LM Studio ends the model's requests during it
        response = await self._call("POST", "/models/unload", json={"instance_id": instance})
        if response.status_code not in (200, 404):  # 404: already gone
            raise self._status_error(f"unload {instance}", response)

    async def _call(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            return await self._client.request(method, self._api + path, **kwargs)
        except httpx.TimeoutException:
            raise UpstreamError(
                "timeout",
                f"LM Studio did not finish loading a model within "
                f"{self.local.load_timeout_seconds} s (local.loadTimeoutSeconds)",
                status=504,
            ) from None
        except httpx.HTTPError as exc:
            raise UpstreamError(
                "unreachable",
                f"the local model server is not reachable at {self.local.endpoint} "
                f"({exc.__class__.__name__}); start LM Studio's local server",
                status=502,
            ) from None

    def _status_error(self, what: str, response: httpx.Response) -> UpstreamError:
        excerpt = error_excerpt(response)
        detail = f": {excerpt}" if excerpt else ""
        return UpstreamError(
            "upstream_status",
            f"LM Studio could not {what} (HTTP {response.status_code}){detail}",
            status=502,
            upstream_status=response.status_code,
        )


def _enough(context: int | None, want: int) -> bool:
    """A loaded instance is usable when its context is unknown or at least `want`."""
    return context is None or context >= want


def _error_type(response: httpx.Response) -> str | None:
    try:
        error = response.json().get("error")
    except (ValueError, AttributeError):
        return None
    return error.get("type") if isinstance(error, dict) else None
