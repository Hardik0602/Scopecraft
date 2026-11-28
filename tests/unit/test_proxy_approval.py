"""Approval core (guide 7.5) and de-duplication with replay (Q7)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from scopecraft.proxy.approval import (
    ApprovalInfo,
    ApprovalQueue,
    Broadcast,
    InFlight,
    PendingApproval,
    WorkFailed,
)

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _info(**overrides: Any) -> ApprovalInfo:
    data: dict[str, Any] = {
        "project_id": "acme-widget-1a2b",
        "project_name": "Acme Widgets",
        "models": ("openai/gpt-oss-120b",),
        "trigger": "user_request",
        "est_tokens": 1200,
        "counts": {"TABLE": 1},
        "payload": {"messages": [{"role": "user", "content": "Explain <TABLE_1>"}]},
    }
    data.update(overrides)
    return ApprovalInfo(**data)


class Recorder:
    def __init__(self) -> None:
        self.new: list[PendingApproval] = []
        self.done: list[PendingApproval] = []

    def on_new(self, p: PendingApproval) -> None:
        self.new.append(p)

    def on_done(self, p: PendingApproval) -> None:
        self.done.append(p)


def _queue(timeout: float = 5.0, *, required: bool = True) -> tuple[ApprovalQueue, Recorder]:
    queue = ApprovalQueue(required=required, timeout_seconds=timeout)
    rec = Recorder()
    queue.add_front_end(rec.on_new, rec.on_done)
    return queue, rec


async def _answer_when_asked(queue: ApprovalQueue, approved: bool) -> None:
    while not queue.pending():
        await asyncio.sleep(0)
    assert queue.decide(queue.pending()[0].id, approved)


async def test_approve() -> None:
    queue, rec = _queue()
    info = _info()
    outcome, _ = await asyncio.gather(queue.ask(info), _answer_when_asked(queue, True))
    assert outcome == "approved"
    assert len(rec.new) == 1 and rec.done == rec.new
    assert rec.new[0].info.project_name == "Acme Widgets"
    assert queue.pending() == []
    assert info.payload == {}  # dropped once decided


async def test_deny() -> None:
    queue, _ = _queue()
    outcome, _ = await asyncio.gather(queue.ask(_info()), _answer_when_asked(queue, False))
    assert outcome == "denied"
    assert queue.pending() == []


async def test_timeout_is_not_approval() -> None:
    queue, rec = _queue(timeout=0.05)
    assert await queue.ask(_info()) == "timeout"
    late = rec.new[0]
    assert queue.decide(late.id, True) is False  # too late: nothing changes
    assert queue.pending() == []


async def test_front_end_failure_is_an_error() -> None:
    queue = ApprovalQueue(required=True, timeout_seconds=5)

    def broken(_p: PendingApproval) -> None:
        raise OSError("terminal gone")

    queue.add_front_end(broken)
    assert await queue.ask(_info()) == "error"
    assert queue.pending() == []


async def test_no_front_end_is_an_error() -> None:
    queue = ApprovalQueue(required=True, timeout_seconds=5)
    assert await queue.ask(_info()) == "error"


async def test_not_required_skips_and_asks_nobody() -> None:
    queue, rec = _queue(required=False)
    assert await queue.ask(_info()) == "skipped_by_config"
    assert rec.new == []


async def test_an_approval_applies_to_one_record_only() -> None:
    queue, rec = _queue()

    async def first_then_second() -> None:
        await _answer_when_asked(queue, True)
        while len(rec.new) < 2:
            await asyncio.sleep(0)
        # The first id no longer exists, so it cannot approve the second record.
        assert queue.decide(rec.new[0].id, True) is False
        assert queue.decide(rec.new[1].id, False)

    async def two_asks() -> list[str]:
        one = await queue.ask(_info())
        two = await queue.ask(_info())
        return [one, two]

    outcomes, _ = await asyncio.gather(two_asks(), first_then_second())
    assert outcomes == ["approved", "denied"]


async def test_decide_unknown_or_twice() -> None:
    queue, rec = _queue()
    assert queue.decide("nope", True) is False

    async def twice() -> None:
        await _answer_when_asked(queue, False)
        assert queue.decide(rec.new[0].id, True) is False

    outcome, _ = await asyncio.gather(queue.ask(_info()), twice())
    assert outcome == "denied"


async def test_ids_and_tokens_are_unguessable_and_distinct() -> None:
    queue, rec = _queue(timeout=0.01)
    for _ in range(20):
        await queue.ask(_info())
    ids = {p.id for p in rec.new}
    tokens = {p.csrf for p in rec.new}
    assert len(ids) == len(tokens) == 20
    assert all(len(i) >= 20 for i in ids) and not ids & tokens


async def test_pending_order_and_lookup() -> None:
    queue, _rec = _queue()
    tasks = [asyncio.create_task(queue.ask(_info(trigger=f"t{i}"))) for i in range(3)]
    while len(queue.pending()) < 3:
        await asyncio.sleep(0)
    assert [p.info.trigger for p in queue.pending()] == ["t0", "t1", "t2"]
    first = queue.pending()[0]
    assert queue.get(first.id) is first
    for p in list(queue.pending()):
        queue.decide(p.id, False)
    assert await asyncio.gather(*tasks) == ["denied"] * 3
    assert queue.get(first.id) is None


async def test_cancelled_request_leaves_nothing_pending() -> None:
    queue, rec = _queue()
    task = asyncio.create_task(queue.ask(_info()))
    while not queue.pending():
        await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert queue.pending() == [] and len(rec.done) == 1


async def test_seconds_left() -> None:
    queue, rec = _queue(timeout=0.01)
    await queue.ask(_info())
    p = rec.new[0]
    assert p.deadline - p.created == pytest.approx(0.01)
    assert p.seconds_left(p.deadline - 5.5) == 5
    assert p.seconds_left(p.deadline + 10) == 0


# --- Broadcast and InFlight --------------------------------------------------------------


async def _collect(b: Broadcast) -> list[Any]:
    return [item async for item in b.subscribe()]


async def test_broadcast_replays_to_early_and_late_subscribers() -> None:
    b = Broadcast()
    early = asyncio.create_task(_collect(b))
    await b.publish("a")
    await b.publish("b")
    late = asyncio.create_task(_collect(b))
    await b.publish("c")
    await b.close()
    assert await early == await late == ["a", "b", "c"]
    assert await _collect(b) == ["a", "b", "c"]  # after the end, too


async def test_identical_work_runs_once_and_both_get_the_reply() -> None:
    flight = InFlight()
    runs: list[str] = []
    gate = asyncio.Event()

    async def producer(b: Broadcast) -> None:
        runs.append("run")
        await gate.wait()  # e.g. waiting for approval
        await b.publish({"chunk": 1})
        await b.publish("[DONE]")

    first, joined1 = flight.start("digest-1", producer)
    second, joined2 = flight.start("digest-1", producer)
    assert (joined1, joined2) == (False, True) and first is second
    a, b = asyncio.create_task(_collect(first)), asyncio.create_task(_collect(second))
    gate.set()
    assert await a == await b == [{"chunk": 1}, "[DONE]"]
    assert runs == ["run"]
    assert len(flight) == 0


async def test_different_digests_run_separately() -> None:
    flight = InFlight()
    runs: list[str] = []

    async def producer(b: Broadcast) -> None:
        runs.append("run")
        await b.publish("ok")

    x, _ = flight.start("d1", producer)
    y, _ = flight.start("d2", producer)
    assert await _collect(x) == await _collect(y) == ["ok"]
    assert runs == ["run", "run"]


async def test_work_after_the_first_finished_is_new_work() -> None:
    flight = InFlight()
    runs: list[int] = []

    async def producer(b: Broadcast) -> None:
        runs.append(1)
        await b.publish("ok")

    first, _ = flight.start("d", producer)
    await _collect(first)
    await asyncio.sleep(0)
    _second, joined = flight.start("d", producer)
    assert joined is False
    await _collect(_second)
    assert runs == [1, 1]


async def test_a_subscriber_leaving_does_not_cancel_the_work() -> None:
    flight = InFlight()
    gate = asyncio.Event()

    async def producer(b: Broadcast) -> None:
        await b.publish("first")
        await gate.wait()
        await b.publish("second")

    broadcast, _ = flight.start("d", producer)
    leaver = asyncio.create_task(_collect(broadcast))
    await asyncio.sleep(0.01)
    leaver.cancel()
    stayer = asyncio.create_task(_collect(broadcast))
    gate.set()
    assert await stayer == ["first", "second"]


async def test_producer_failure_is_published_not_raised() -> None:
    flight = InFlight()

    async def producer(_b: Broadcast) -> None:
        raise ValueError("boom with <TABLE_1>")

    broadcast, _ = flight.start("d", producer)
    items = await _collect(broadcast)
    assert len(items) == 1 and isinstance(items[0], WorkFailed)
    assert "TABLE" not in items[0].message  # only the exception type is reported
    assert len(flight) == 0


async def test_cancel_all_ends_the_work() -> None:
    flight = InFlight()

    async def producer(_b: Broadcast) -> None:
        await asyncio.Event().wait()

    broadcast, _ = flight.start("d", producer)
    await asyncio.sleep(0)
    await flight.cancel_all()
    items = await _collect(broadcast)
    assert isinstance(items[0], WorkFailed)
