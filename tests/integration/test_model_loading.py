"""The proxy loads and swaps local models in a fake LM Studio (M10b).

The fake behaves like LM Studio did in the M10b spike on a 24 GB Mac: a load that does
not fit is refused with `model_load_failed`, and loading a model that is already loaded
makes a second instance (`<key>:2`).
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from config_fixture import with_cloud
from scopecraft.config import registry as reg
from scopecraft.config.models import GlobalConfig
from scopecraft.proxy import lmstudio
from scopecraft.proxy.app import create_app
from scopecraft.proxy.approval import PendingApproval
from scopecraft.proxy.cloud_route import CloudRuntime
from scopecraft.proxy.lmstudio import Lease, ModelManager, native_api_base, parse_instances
from scopecraft.util import logging as sclog

pytestmark = pytest.mark.anyio

PID = "acme-widget-1a2b"
BASE = "http://127.0.0.1:8787"
MAIN = "acme/main-26b"
SECOND = "acme/coder-14b"
FOREIGN = "acme/other-8b"
BIG_FOREIGN = "acme/other-20b"
SIZES_GB = {MAIN: 15.6, SECOND: 8.3, FOREIGN: 5.0, BIG_FOREIGN: 12.0}
CAPACITY_GB = 20.0  # one of MAIN and SECOND fits, never both
CONTEXT = 16384
REPLY = {
    "id": "c1",
    "object": "chat.completion",
    "choices": [{"index": 0, "message": {"role": "assistant", "content": "OK"}}],
    "usage": {"prompt_tokens": 10, "completion_tokens": 1, "total_tokens": 11},
}
TEXT_SSE = (
    'data: {"choices":[{"index":0,"delta":{"role":"assistant","content":"OK"}}]}\n\n'
    "data: [DONE]\n\n"
)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class FakeLMStudio:
    """LM Studio's native model API plus its chat endpoint, with limited memory."""

    def __init__(self, loaded: dict[str, int] | None = None, *, native_api: bool = True) -> None:
        self.instances: dict[str, list[tuple[str, int]]] = {
            key: [(key, context)] for key, context in (loaded or {}).items()
        }
        self.native_api = native_api
        self.calls: list[tuple[str, str]] = []
        self.chats: list[str] = []
        self.chat_bodies: list[dict[str, Any]] = []
        self.answering: dict[str, int] = {}
        self.unloaded_while_answering: list[str] = []
        self.hold: asyncio.Event | None = None
        self.hold_only: str | None = None  # hold only requests whose text contains this
        # 400 for a chat request that sets this field to this value
        self.refuse_field: tuple[str, Any] | None = None
        # As LM Studio: unloading a model ends its running requests with a 400, a chat for
        # an unloaded model loads it on demand (small context), and a load takes a moment.
        self.like_lm_studio = False

    def used(self) -> float:
        return sum(SIZES_GB[key] * len(found) for key, found in self.instances.items())

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body: dict[str, Any] = json.loads(request.content) if request.content else {}
        if path.startswith("/api/v1/") and not self.native_api:
            return httpx.Response(404, json={"error": "Unexpected endpoint or method."})
        if path == "/api/v1/models":
            self.calls.append(("list", ""))
            return httpx.Response(200, json={"models": self._listing()})
        if path == "/api/v1/models/load":
            if self.like_lm_studio:
                await asyncio.sleep(0.05)
            return self._load(body["model"], body.get("context_length", 4096))
        if path == "/api/v1/models/unload":
            return self._unload(body["instance_id"])
        if path == "/v1/chat/completions":
            return await self._chat(body)
        return httpx.Response(404)

    def _listing(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "llm",
                "key": key,
                "size_bytes": int(size * 1e9),
                "loaded_instances": [
                    {"id": iid, "config": {"context_length": ctx}}
                    for iid, ctx in self.instances.get(key, [])
                ],
            }
            for key, size in SIZES_GB.items()
        ]

    def _load(self, model: str, context: int) -> httpx.Response:
        self.calls.append(("load", model))
        if model not in SIZES_GB:
            return httpx.Response(404, json={"error": {"type": "model_not_found"}})
        if self.used() + SIZES_GB[model] > CAPACITY_GB:
            message = "Model loading was stopped due to insufficient system resources."
            return httpx.Response(
                500, json={"error": {"type": "model_load_failed", "message": message}}
            )
        found = self.instances.setdefault(model, [])
        iid = model if not found else f"{model}:{len(found) + 1}"
        found.append((iid, context))
        return httpx.Response(200, json={"type": "llm", "instance_id": iid, "status": "loaded"})

    def _unload(self, iid: str) -> httpx.Response:
        self.calls.append(("unload", iid))
        for key, found in self.instances.items():
            if any(i == iid for i, _ in found):
                if self.answering.get(key):
                    self.unloaded_while_answering.append(iid)
                    if self.like_lm_studio and self.hold is not None:
                        self.hold.set()
                self.instances[key] = [(i, c) for i, c in found if i != iid]
                return httpx.Response(200, json={"instance_id": iid})
        return httpx.Response(404, json={"error": {"type": "model_not_found"}})

    async def _chat(self, body: dict[str, Any]) -> httpx.Response:
        model = body["model"]
        self.chats.append(model)
        self.chat_bodies.append(body)
        if (
            self.refuse_field is not None
            and body.get(self.refuse_field[0], ...) == (self.refuse_field[1])
        ):
            message = f"Unsupported value for '{self.refuse_field[0]}'"
            return httpx.Response(400, json={"error": {"message": message}})
        fits = self.used() + SIZES_GB.get(model, 0) <= CAPACITY_GB
        if self.like_lm_studio and not self.instances.get(model) and fits:
            self.instances[model] = [(model, 4096)]  # loaded on demand
        if not self.instances.get(model):
            return httpx.Response(400, json={"error": f"{model} is not loaded"})
        self.answering[model] = self.answering.get(model, 0) + 1
        try:
            if self.hold is not None and (self.hold_only is None or self.hold_only in str(body)):
                await self.hold.wait()
        finally:
            self.answering[model] -= 1
        if self.like_lm_studio and not self.instances.get(model):
            return httpx.Response(400, json={"error": "Model unloaded."})
        if body.get("stream"):
            return httpx.Response(
                200, content=TEXT_SSE.encode(), headers={"content-type": "text/event-stream"}
            )
        return httpx.Response(200, json=REPLY)

    def loaded(self) -> dict[str, list[tuple[str, int]]]:
        return {key: found for key, found in self.instances.items() if found}


@pytest.fixture
def log_stream() -> Iterator[io.StringIO]:
    stream = io.StringIO()
    sclog.configure(stream)
    yield stream
    logger = logging.getLogger(sclog.LOGGER_NAME)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)


class FakeCloud:
    """Records every request that reaches the cloud provider."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(200, json=REPLY)


class Approver:
    """Answers every cloud approval with `answer` and records what was asked."""

    def __init__(self, answer: bool) -> None:
        self.answer = answer
        self.asked: list[PendingApproval] = []
        self.runtime: CloudRuntime | None = None

    def on_new(self, pending: PendingApproval) -> None:
        self.asked.append(pending)
        if self.runtime is not None:
            asyncio.get_running_loop().call_soon(
                self.runtime.approvals.decide, pending.id, self.answer
            )


def _client(
    tmp_path: Path,
    fake: FakeLMStudio,
    local: dict[str, Any] | None = None,
    *,
    cloud: FakeCloud | None = None,
    approver: Approver | None = None,
    extra: dict[str, Any] | None = None,
) -> httpx.AsyncClient:
    """The proxy app; with `cloud`, the project allows the cloud (a fake provider)."""
    root = tmp_path / "acme"
    (root / ".scopecraft").mkdir(parents=True, exist_ok=True)
    project = {
        "projectId": PID,
        "projectName": "Acme Widgets",
        "allowCloud": cloud is not None,
        "isConfidential": False,
    }
    (root / ".scopecraft" / "project.json").write_text(json.dumps(project))
    registry = tmp_path / "projects.json"
    reg.register(PID, root, registry=registry)
    config = GlobalConfig.model_validate(
        with_cloud(
            {
                "local": {"model": MAIN, "secondModel": SECOND, **(local or {})},
                "redaction": {"defaultProfile": str(tmp_path / "no-profile.yaml")},
                **(extra or {}),
            }
        )
    )
    runtime = None
    if cloud is not None:
        runtime = CloudRuntime.build(
            config,
            key="gsk_FAKE0000000000000000000000000000000000000000000000000",
            read_env_key=False,
            transport=httpx.MockTransport(cloud),
        )
        if approver is not None:
            approver.runtime = runtime
            runtime.approvals.add_front_end(approver.on_new)
    transport = httpx.MockTransport(fake)
    app = create_app(
        config,
        transport=transport,
        registry=registry,
        cloud=runtime,
        local_models=ModelManager(config.local, transport=transport),
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE)


async def _chat(
    client: httpx.AsyncClient,
    model: str,
    *,
    stream: bool = False,
    text: str = "Say OK.",
    extra: dict[str, Any] | None = None,
) -> httpx.Response:
    body = {"model": model, "messages": [{"role": "user", "content": text}], "stream": stream}
    body.update(extra or {})
    return await client.post(f"/p/{PID}/v1/chat/completions", json=body)


def _lines(stream: io.StringIO, event: str) -> list[str]:
    return [line for line in stream.getvalue().splitlines() if f"event={event} " in line]


# --- loading ------------------------------------------------------------------------------


async def test_the_first_request_loads_the_model_at_the_configured_context(
    tmp_path: Path, log_stream: io.StringIO
) -> None:
    fake = FakeLMStudio()
    async with _client(tmp_path, fake) as client:
        response = await _chat(client, "scopecraft/local")
    assert response.status_code == 200
    assert fake.loaded() == {MAIN: [(MAIN, CONTEXT)]}
    assert fake.chats == [MAIN]
    (line,) = _lines(log_stream, "model_load")
    assert "local_model=main" in line and "unloaded=0" in line


async def test_a_loaded_model_is_used_as_it_is(tmp_path: Path) -> None:
    fake = FakeLMStudio({MAIN: CONTEXT})
    async with _client(tmp_path, fake) as client:
        assert (await _chat(client, "local")).status_code == 200
        assert (await _chat(client, "local", stream=True)).status_code == 200
    assert [call for call in fake.calls if call[0] != "list"] == []  # no load, no unload
    assert fake.loaded() == {MAIN: [(MAIN, CONTEXT)]}


async def test_a_model_loaded_with_too_small_a_context_is_loaded_again(tmp_path: Path) -> None:
    fake = FakeLMStudio({MAIN: 4096})
    async with _client(tmp_path, fake) as client:
        assert (await _chat(client, "local")).status_code == 200
    assert ("unload", MAIN) in fake.calls
    assert fake.loaded() == {MAIN: [(MAIN, CONTEXT)]}


async def test_two_requests_at_once_load_the_model_once(tmp_path: Path) -> None:
    """Loading an already-loaded model would make a second instance (spike)."""
    fake = FakeLMStudio()
    async with _client(tmp_path, fake) as client:
        first, second = await asyncio.gather(_chat(client, "local"), _chat(client, "local"))
    assert first.status_code == second.status_code == 200
    assert fake.calls.count(("load", MAIN)) == 1
    assert fake.loaded() == {MAIN: [(MAIN, CONTEXT)]}


# --- swapping -----------------------------------------------------------------------------


async def test_switching_models_unloads_the_other_one(
    tmp_path: Path, log_stream: io.StringIO
) -> None:
    fake = FakeLMStudio({MAIN: CONTEXT})
    async with _client(tmp_path, fake) as client:
        response = await _chat(client, "scopecraft/local2")
        back = await _chat(client, "scopecraft/local")
    assert response.status_code == back.status_code == 200
    assert fake.chats == [SECOND, MAIN]
    assert fake.loaded() == {MAIN: [(MAIN, CONTEXT)]}
    assert ("unload", MAIN) in fake.calls and ("unload", SECOND) in fake.calls
    lines = _lines(log_stream, "model_load")
    assert "local_model=second" in lines[0] and "unloaded=1" in lines[0]
    assert "local_model=main" in lines[1] and "unloaded=1" in lines[1]


async def test_both_stay_loaded_when_they_fit(tmp_path: Path) -> None:
    """On a big Mac nothing is unloaded: the load is tried first."""
    fake = FakeLMStudio({SECOND: CONTEXT})
    async with _client(tmp_path, fake, {"model": FOREIGN}) as client:  # 5 + 8.3 GB fit
        assert (await _chat(client, "local")).status_code == 200
    assert fake.loaded() == {SECOND: [(SECOND, CONTEXT)], FOREIGN: [(FOREIGN, CONTEXT)]}
    assert not any(call[0] == "unload" for call in fake.calls)


async def test_a_swap_waits_for_the_answer_in_progress(tmp_path: Path) -> None:
    fake = FakeLMStudio({MAIN: CONTEXT})
    fake.hold = asyncio.Event()
    async with _client(tmp_path, fake) as client:
        main_chat = asyncio.create_task(_chat(client, "local"))
        while not fake.answering.get(MAIN):
            await asyncio.sleep(0.01)
        second_chat = asyncio.create_task(_chat(client, "local2"))
        await asyncio.sleep(0.2)
        assert not any(call[0] == "unload" for call in fake.calls)  # still waiting
        fake.hold.set()
        first, second = await asyncio.gather(main_chat, second_chat)
    assert first.status_code == second.status_code == 200
    assert fake.unloaded_while_answering == []
    assert fake.loaded() == {SECOND: [(SECOND, CONTEXT)]}


async def test_a_switch_never_waits_for_a_hidden_agents_request(tmp_path: Path) -> None:
    """M10b user check: a title request on a thinking model ran for over two minutes on
    the second model, and the user's switch to the main model waited behind it."""
    fake = FakeLMStudio({SECOND: CONTEXT})
    fake.hold, fake.hold_only = asyncio.Event(), "Generate a title"
    async with _client(tmp_path, fake) as client:
        assert (await _chat(client, "local2")).status_code == 200
        title = asyncio.create_task(_chat(client, "loaded", text="Generate a title"))
        while not fake.answering.get(SECOND):
            await asyncio.sleep(0.01)
        switched = await asyncio.wait_for(_chat(client, "local"), timeout=5)
        assert switched.status_code == 200
        assert fake.loaded() == {MAIN: [(MAIN, CONTEXT)]}  # the title's model was unloaded
        fake.hold.set()
        await title


async def test_a_streamed_answer_holds_the_model_until_it_ends(tmp_path: Path) -> None:
    fake = FakeLMStudio({MAIN: CONTEXT})
    async with _client(tmp_path, fake) as client:
        streamed = await _chat(client, "local", stream=True)
        assert "OK" in streamed.text
        swapped = await _chat(client, "local2")  # the stream's lease was released
    assert swapped.status_code == 200
    assert fake.loaded() == {SECOND: [(SECOND, CONTEXT)]}


async def test_models_loaded_outside_scopecraft_are_never_unloaded(tmp_path: Path) -> None:
    # The user loaded BIG_FOREIGN themselves; with it, SECOND does not fit even after
    # Scopecraft's own MAIN is unloaded (12 + 8.3 > 20 GB).
    fake = FakeLMStudio({MAIN: CONTEXT, BIG_FOREIGN: CONTEXT})
    async with _client(tmp_path, fake) as client:
        response = await _chat(client, "local2")
    assert response.status_code == 503
    error = response.json()["error"]
    assert error["code"] == "model_load_failed"
    assert BIG_FOREIGN in error["message"] and "unload them in LM Studio" in error["message"]
    assert BIG_FOREIGN in fake.loaded() and f"{MAIN} was unloaded" in error["message"]
    assert ("unload", BIG_FOREIGN) not in fake.calls
    assert fake.chats == []


# --- the hidden agents follow ----------------------------------------------------------------


async def test_the_hidden_agents_follow_the_chats_model(
    tmp_path: Path, log_stream: io.StringIO
) -> None:
    fake = FakeLMStudio({MAIN: CONTEXT})
    async with _client(tmp_path, fake) as client:
        assert (await _chat(client, "scopecraft/local2")).status_code == 200
        loads = len([c for c in fake.calls if c[0] == "load"])
        title = await _chat(client, "scopecraft/loaded")
    assert title.status_code == 200
    assert fake.chats == [SECOND, SECOND]  # the title went to the loaded model
    assert len([c for c in fake.calls if c[0] == "load"]) == loads  # no swap for it
    request_lines = _lines(log_stream, "request")
    assert "local_model=second" in request_lines[-1] and "followed=true" in request_lines[-1]


async def test_a_cold_hidden_agent_uses_whichever_model_is_loaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lmstudio, "FOLLOW_GRACE_SECONDS", 0.0)
    fake = FakeLMStudio({SECOND: CONTEXT})
    async with _client(tmp_path, fake) as client:
        assert (await _chat(client, "loaded")).status_code == 200
    assert fake.chats == [SECOND]
    assert not any(call[0] in ("load", "unload") for call in fake.calls)


async def test_a_cold_hidden_agent_waits_for_the_chats_own_request(tmp_path: Path) -> None:
    """OpenCode sends the title request with the first message: no extra swap."""
    fake = FakeLMStudio()
    async with _client(tmp_path, fake) as client:
        title = asyncio.create_task(_chat(client, "loaded"))
        await asyncio.sleep(0.05)
        chat = asyncio.create_task(_chat(client, "local2"))
        await asyncio.gather(title, chat)
    assert fake.chats == [SECOND, SECOND]
    assert fake.calls.count(("load", SECOND)) == 1 and ("load", MAIN) not in fake.calls


# --- security review of M10 (a9fbc56..3aa6a61) ----------------------------------------------


async def test_a_lease_released_from_a_worker_thread_wakes_a_waiting_swap() -> None:
    """Finding 1: Starlette runs a plain background function in a thread; the release
    must still wake a request waiting to swap models."""
    fake = FakeLMStudio({MAIN: CONTEXT})
    config = GlobalConfig.model_validate({"local": {"model": MAIN, "secondModel": SECOND}})
    manager = ModelManager(config.local, transport=httpx.MockTransport(fake))
    lease = await manager.acquire(MAIN)  # a chat is answering on MAIN
    waiting = asyncio.create_task(manager.acquire(SECOND))
    await asyncio.sleep(0.05)
    assert not waiting.done()  # it waits for that answer
    await asyncio.to_thread(lease.release)  # as BackgroundTask(plain function) would
    second = await asyncio.wait_for(waiting, timeout=5)
    second.release()
    assert fake.loaded() == {SECOND: [(SECOND, CONTEXT)]}
    await manager.aclose()


async def test_a_hidden_agents_failure_never_goes_to_the_cloud(tmp_path: Path) -> None:
    """Finding 2: a title whose model cannot be loaded (or was unloaded by a swap) stays
    a local failure, even when the cloud is allowed and approvals are answered yes."""
    fake = FakeLMStudio({BIG_FOREIGN: CONTEXT})  # MAIN does not fit next to it
    cloud, approver = FakeCloud(), Approver(answer=True)
    async with _client(tmp_path, fake, cloud=cloud, approver=approver) as client:
        response = await _chat(client, "scopecraft/loaded", text="Generate a title")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "model_load_failed"
    assert cloud.requests == [] and approver.asked == []


@pytest.mark.parametrize("answer", [False, True])
async def test_a_chats_load_failure_goes_to_the_cloud_only_through_approval(
    tmp_path: Path, answer: bool
) -> None:
    """Finding 2: a chat request whose model cannot be loaded is a `local_error`, so with
    the cloud allowed it goes through the usual redaction and approval."""
    fake = FakeLMStudio({BIG_FOREIGN: CONTEXT})
    cloud, approver = FakeCloud(), Approver(answer=answer)
    async with _client(tmp_path, fake, cloud=cloud, approver=approver) as client:
        response = await _chat(client, "scopecraft/local")
    assert len(approver.asked) == 1
    assert fake.chats == []  # LM Studio was never asked to answer
    if answer:
        assert response.status_code == 200 and len(cloud.requests) == 1
        assert response.headers["X-Scopecraft-Trigger"] == "local_error"
    else:
        assert response.status_code == 403 and cloud.requests == []
        assert response.json()["error"]["code"] == "approval_denied"


async def test_with_loading_off_a_hidden_agent_never_asks_lm_studio(tmp_path: Path) -> None:
    """Finding 3: with manageLoading false, `loaded` resolves without the native API.
    (`backgroundRequest` off: its retry after LM Studio's 400 is tested in its own section.)"""
    fake = FakeLMStudio({SECOND: CONTEXT})
    local = {"manageLoading": False, "backgroundRequest": {}}
    async with _client(tmp_path, fake, local) as client:
        assert (await _chat(client, "loaded")).status_code == 400  # MAIN is not loaded
    assert fake.calls == []
    assert fake.chats == [MAIN]


# --- turned off, or not available ------------------------------------------------------------


async def test_turned_off_the_proxy_never_loads_or_unloads(tmp_path: Path) -> None:
    fake = FakeLMStudio({MAIN: CONTEXT})
    async with _client(tmp_path, fake, {"manageLoading": False}) as client:
        await _chat(client, "local2")
    assert fake.calls == []
    assert fake.chats == [SECOND]  # sent as before (LM Studio refuses, as it would)


async def test_without_the_native_api_requests_go_through(
    tmp_path: Path, log_stream: io.StringIO
) -> None:
    fake = FakeLMStudio({MAIN: CONTEXT}, native_api=False)
    async with _client(tmp_path, fake) as client:
        assert (await _chat(client, "local")).status_code == 200
        assert (await _chat(client, "local")).status_code == 200
    assert fake.chats == [MAIN, MAIN]
    (line,) = _lines(log_stream, "model_load")  # said once, then off
    assert "error=load_api_missing" in line


# --- small parts --------------------------------------------------------------------------


def test_native_api_base_and_listing() -> None:
    assert native_api_base("http://127.0.0.1:1234/v1") == "http://127.0.0.1:1234/api/v1"
    assert native_api_base("http://localhost:1234/v1/") == "http://localhost:1234/api/v1"
    payload = {
        "models": [
            {"key": MAIN, "loaded_instances": [{"id": MAIN, "config": {"context_length": 8}}]},
            {"key": SECOND, "loaded_instances": []},
            {"key": FOREIGN, "loaded_instances": [{"id": "x"}]},
            "junk",
        ]
    }
    assert parse_instances(payload) == {MAIN: [(MAIN, 8)], FOREIGN: [("x", None)]}
    with pytest.raises(ValueError):
        parse_instances({"data": []})


def test_a_lease_is_released_once() -> None:
    released: list[int] = []
    lease = Lease(lambda: released.append(1))
    lease.release()
    lease.release()
    assert released == [1]


def test_a_release_after_the_proxy_stopped_is_quiet() -> None:
    """Review of 8c5dff3, nit: releasing from a thread once the loop is closed."""
    fake = FakeLMStudio({MAIN: CONTEXT})
    config = GlobalConfig.model_validate({"local": {"model": MAIN, "secondModel": SECOND}})
    manager = ModelManager(config.local, transport=httpx.MockTransport(fake))
    loop = asyncio.new_event_loop()
    lease = loop.run_until_complete(manager.acquire(MAIN))
    loop.run_until_complete(manager.aclose())
    loop.close()
    lease.release()  # not on the (closed) loop: must not raise


# --- background requests and the cloud triggers (D23, user decision 2026-12-06) ------------


@pytest.mark.parametrize(
    "text",
    [
        "/cloud design the x_acme_widget integration",
        "Design an architecture for the x_acme_widget integration with an event-driven "
        "integration pattern across instances",
    ],
)
async def test_a_title_request_ignores_cloud_and_keywords(tmp_path: Path, text: str) -> None:
    """The user's `/cloud` or keywords are for their own request, not for the title that
    OpenCode asks for at the same time: no second approval, nothing sent."""
    fake = FakeLMStudio({MAIN: CONTEXT})
    cloud, approver = FakeCloud(), Approver(answer=True)
    config = {"cloud": {"complexArchitecturePatterns": ["architecture for"]}}
    async with _client(tmp_path, fake, cloud=cloud, approver=approver, extra=config) as client:
        title = await _chat(client, "scopecraft/loaded", text=text)
        chat = await _chat(client, "scopecraft/local", text=text)
    assert title.status_code == 200 and title.headers["X-Scopecraft-Route"] == "local"
    assert "/cloud" not in str(fake.chat_bodies[0])  # the marker is removed all the same
    assert chat.headers["X-Scopecraft-Route"] == "cloud"  # the user's own request: as before
    assert len(approver.asked) == 1 and len(cloud.requests) == 1


async def test_a_background_request_too_big_for_the_local_model_may_use_the_cloud(
    tmp_path: Path,
) -> None:
    """Compaction of a long chat: the size rule still applies, through approval."""
    fake = FakeLMStudio({MAIN: CONTEXT})
    cloud, approver = FakeCloud(), Approver(answer=True)
    limits = {"cloud": {"maxTokensPerMinute": 100000, "maxTokensPerDay": 1000000}}
    async with _client(tmp_path, fake, cloud=cloud, approver=approver, extra=limits) as client:
        response = await _chat(client, "scopecraft/loaded", text="x_acme_widget " * 6000)
    assert response.headers["X-Scopecraft-Route"] == "cloud"
    assert response.headers["X-Scopecraft-Trigger"] == "context_overflow"
    assert len(approver.asked) == 1 and len(cloud.requests) == 1


async def test_sc_models_in_a_background_request_is_not_answered_by_the_proxy(
    tmp_path: Path,
) -> None:
    fake = FakeLMStudio({MAIN: CONTEXT})
    async with _client(tmp_path, fake) as client:
        title = await _chat(client, "scopecraft/loaded", text="/sc-models")
        chat = await _chat(client, "scopecraft/local", text="/sc-models")
    assert title.headers["X-Scopecraft-Route"] == "local" and fake.chats == [MAIN]
    assert chat.headers["X-Scopecraft-Route"] == "proxy"


# --- background request fields (M11, D24) ------------------------------------------------------

LOW = {"reasoning_effort": "low"}  # what OpenCode's title request sends


async def test_background_requests_get_the_fields_and_user_chats_do_not(
    tmp_path: Path, log_stream: io.StringIO
) -> None:
    """The title request's own `low` is replaced by `none` (a thinking model then names the
    chat at once: M11 spike, 0.5 s instead of 39 s and an empty title); the user's own
    chat keeps exactly what the agent sent."""
    fake = FakeLMStudio({MAIN: CONTEXT})
    async with _client(tmp_path, fake) as client:
        assert (await _chat(client, "local", extra=LOW)).status_code == 200
        assert (await _chat(client, "loaded", extra=LOW)).status_code == 200
        assert (await _chat(client, "local")).status_code == 200
    user_low, title, user_plain = fake.chat_bodies
    assert user_low["reasoning_effort"] == "low"
    assert title["reasoning_effort"] == "none"
    assert "reasoning_effort" not in user_plain
    lines = _lines(log_stream, "request")
    assert ["background_fields=set" in line for line in lines] == [False, True, False]


@pytest.mark.parametrize("stream", [False, True])
async def test_a_model_that_refuses_the_fields_gets_the_request_again_without(
    tmp_path: Path, log_stream: io.StringIO, stream: bool
) -> None:
    """Any model works: one that refuses the field answers the request sent again without
    it, and from then on gets it without (once per proxy run, per model)."""
    fake = FakeLMStudio({MAIN: CONTEXT})
    fake.refuse_field = ("reasoning_effort", "none")
    async with _client(tmp_path, fake) as client:
        first = await _chat(client, "loaded", stream=stream, extra=LOW)
        second = await _chat(client, "loaded", stream=stream, extra=LOW)
    assert (first.status_code, second.status_code) == (200, 200)
    assert "OK" in first.text and "OK" in second.text
    sent = [b.get("reasoning_effort") for b in fake.chat_bodies]
    assert sent == ["none", "low", "low"]  # refused, sent again as the agent asked; remembered
    lines = _lines(log_stream, "request")
    assert "background_fields=dropped" in lines[0] and "background_fields=skipped" in lines[1]
    assert "Unsupported" not in log_stream.getvalue()  # LM Studio's text is not logged


async def test_another_refusal_is_sent_once_more_and_not_remembered(
    tmp_path: Path, log_stream: io.StringIO
) -> None:
    """LM Studio's wording for a refused field is unknown, so any 400 gets one retry. When
    that fails too, the field was not the cause: the model is not marked, and the error
    the agent sees is LM Studio's own."""
    fake = FakeLMStudio({SECOND: CONTEXT})
    async with _client(tmp_path, fake, {"manageLoading": False}) as client:
        first = await _chat(client, "loaded")  # MAIN is not loaded: 400 both times
        second = await _chat(client, "loaded")
    assert (first.status_code, second.status_code) == (400, 400)
    assert fake.calls == []  # loading off: LM Studio's native API is never asked
    assert "is not loaded" in first.json()["error"]["message"]
    assert [b.get("reasoning_effort") for b in fake.chat_bodies] == ["none", None] * 2
    errors = _lines(log_stream, "upstream_error")
    assert all("background_fields=dropped" in line for line in errors)


async def test_background_fields_can_be_turned_off(tmp_path: Path, log_stream: io.StringIO) -> None:
    fake = FakeLMStudio({MAIN: CONTEXT})
    async with _client(tmp_path, fake, {"backgroundRequest": {}}) as client:
        assert (await _chat(client, "loaded", extra=LOW)).status_code == 200
    assert fake.chat_bodies[0]["reasoning_effort"] == "low"
    assert "background_fields" not in log_stream.getvalue()


async def test_a_refusal_never_sends_a_background_request_to_the_cloud(
    tmp_path: Path,
) -> None:
    """With the cloud allowed, a background request LM Studio refuses twice is answered with
    the local error: the retry without the fields is the only second chance."""
    fake = FakeLMStudio({SECOND: CONTEXT})
    # An approver that would say yes: only the routing keeps this off the cloud.
    cloud, approver = FakeCloud(), Approver(True)
    local = {"manageLoading": False}
    async with _client(tmp_path, fake, local, cloud=cloud, approver=approver) as client:
        response = await _chat(client, "loaded")
    assert response.status_code == 400
    assert cloud.requests == [] and approver.asked == []


@pytest.mark.parametrize("stream", [False, True])
async def test_a_title_ended_by_a_switch_is_not_sent_again(
    tmp_path: Path, log_stream: io.StringIO, stream: bool
) -> None:
    """Security review of 7d01365..3743eb8, finding 1: switching models ends the running
    title request with a 400, which looked like a refused field. Sending it again made
    LM Studio load the old model back on demand while the proxy loaded the new one, so
    the user's own chat failed (and, with the cloud allowed, would have escalated)."""
    fake = FakeLMStudio({MAIN: CONTEXT})
    fake.like_lm_studio = True
    fake.hold, fake.hold_only = asyncio.Event(), "Generate a title"
    async with _client(tmp_path, fake) as client:
        assert (await _chat(client, "local")).status_code == 200
        title = asyncio.create_task(_chat(client, "loaded", text="Generate a title", stream=stream))
        while not fake.answering.get(MAIN):
            await asyncio.sleep(0.01)
        switched = await asyncio.wait_for(_chat(client, "local2", stream=stream), timeout=5)
        ended = await title
        assert switched.status_code == 200 and "OK" in switched.text
        assert fake.loaded() == {SECOND: [(SECOND, CONTEXT)]}  # MAIN was not loaded back
        assert ended.status_code == 400  # the title just ends, as before M11
        assert fake.chats == [MAIN, MAIN, SECOND]  # the title was sent once
        # Not remembered as a refusal: back on MAIN, titles still ask for no thinking.
        fake.hold = None
        assert (await _chat(client, "local")).status_code == 200
        assert (await _chat(client, "loaded", text="Generate a title")).status_code == 200
    titles = [line for line in log_stream.getvalue().splitlines() if "followed=true" in line]
    assert "background_fields=set" in titles[-1]


@pytest.mark.parametrize("cloud_on", [False, True])
@pytest.mark.parametrize("stream", [False, True])
async def test_a_title_ended_by_a_waiting_switch_is_not_sent_again(
    tmp_path: Path, log_stream: io.StringIO, stream: bool, cloud_on: bool
) -> None:
    """Security review of 3743eb8..39eda70, finding 1: the model asked for last is not
    always the one being swapped in. Chat B waits for SECOND while chat A answers on MAIN;
    chat C then asks for MAIN again. When A ends, B's swap unloads MAIN and ends the title
    there: sending it again loaded MAIN back, and B failed (or went to the cloud)."""
    fake = FakeLMStudio({MAIN: CONTEXT})
    fake.like_lm_studio = True
    cloud = FakeCloud() if cloud_on else None
    extra = {"cloud": {"enabled": True, "requireApproval": False}} if cloud_on else None
    a_ends, title_ends = asyncio.Event(), asyncio.Event()
    async with _client(tmp_path, fake, cloud=cloud, extra=extra) as client:
        fake.hold, fake.hold_only = a_ends, "long answer"
        chat_a = asyncio.create_task(_chat(client, "local", text="long answer"))
        while not fake.answering.get(MAIN):
            await asyncio.sleep(0.01)
        chat_b = asyncio.create_task(_chat(client, "local2", stream=stream))
        await asyncio.sleep(0.05)  # B has asked for SECOND and waits for A
        assert not chat_b.done()
        assert (await _chat(client, "local")).status_code == 200  # C: MAIN is wanted again
        fake.hold, fake.hold_only = title_ends, "Generate a title"
        title = asyncio.create_task(_chat(client, "loaded", text="Generate a title", stream=stream))
        while fake.answering.get(MAIN, 0) < 2:
            await asyncio.sleep(0.01)
        a_ends.set()
        await chat_a
        answer = await asyncio.wait_for(chat_b, timeout=5)
        ended = await asyncio.wait_for(title, timeout=5)
        assert answer.status_code == 200 and "OK" in answer.text
        assert answer.headers["X-Scopecraft-Route"] == "local"
        assert "X-Scopecraft-Trigger" not in answer.headers
        assert ended.status_code == 400
        assert fake.loaded() == {SECOND: [(SECOND, CONTEXT)]}
        assert fake.chats == [MAIN, MAIN, MAIN, SECOND]  # the title was sent once
        # Not remembered as a refusal.
        fake.hold = None
        assert (await _chat(client, "local")).status_code == 200
        assert (await _chat(client, "loaded", text="Generate a title")).status_code == 200
    assert cloud is None or cloud.requests == []
    titles = [line for line in log_stream.getvalue().splitlines() if "followed=true" in line]
    assert "background_fields=set" in titles[-1]
