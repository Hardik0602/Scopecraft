"""Cloud request and token limits (guide 7.4a, Q8): sliding windows, daily cap, hold."""

from __future__ import annotations

import asyncio
import random
from collections.abc import Coroutine
from typing import Any, TypeVar

import pytest

from scopecraft.config.models import CloudConfig
from scopecraft.proxy.limits import DAY_SECONDS, WINDOW_SECONDS, CloudLimiter, LimitRefused
from scopecraft.util.logging import VOCABULARY

T = TypeVar("T")


class FakeTime:
    """A monotonic clock and a sleep that only moves the clock."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds
        await asyncio.sleep(0)


def _limiter(t: FakeTime, **cloud: int) -> CloudLimiter:
    cfg = CloudConfig.model_validate(cloud)
    return CloudLimiter(cfg, clock=t.clock, sleep=t.sleep)


def run(coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


def test_sends_within_limits_do_not_wait() -> None:
    t = FakeTime()
    lim = _limiter(t, maxRequestsPerMinute=3)

    async def go() -> None:
        for _ in range(3):
            await lim.acquire(100, timeout=120)

    run(go())
    assert t.slept == []
    usage = lim.usage()
    assert (usage.requests_last_minute, usage.tokens_last_minute) == (3, 300)
    assert (usage.requests_last_day, usage.tokens_last_day) == (3, 300)


def test_request_limit_waits_for_the_oldest_to_leave_the_window() -> None:
    t = FakeTime()
    lim = _limiter(t, maxRequestsPerMinute=2)

    async def go() -> list[float]:
        times = []
        for gap in (0, 10, 0):
            t.now += gap
            await lim.acquire(10, timeout=120)
            times.append(t.now)
        return times

    times = run(go())
    assert times[2] == pytest.approx(times[0] + WINDOW_SECONDS)


def test_token_limit_waits_until_enough_tokens_leave_the_window() -> None:
    t = FakeTime()
    lim = _limiter(t, maxTokensPerMinute=8000)

    async def go() -> list[float]:
        out = []
        for tokens, gap in ((5000, 0), (2000, 5), (3000, 0)):
            t.now += gap
            await lim.acquire(tokens, timeout=120)
            out.append(t.now)
        return out

    times = run(go())
    # 3000 more needs the first 5000 to leave; the 2000 can stay.
    assert times[2] == pytest.approx(times[0] + WINDOW_SECONDS)


def test_too_large_for_one_minute_is_refused_at_once() -> None:
    t = FakeTime()
    lim = _limiter(t, maxTokensPerMinute=8000)
    with pytest.raises(LimitRefused) as exc:
        lim.check_size(8001)
    assert exc.value.code == "too_large_minute"
    assert "cloud.maxTokensPerMinute" in exc.value.message and "8001" in exc.value.message
    with pytest.raises(LimitRefused):
        run(lim.acquire(9000, timeout=120))
    assert t.slept == [] and lim.usage().requests_last_day == 0
    lim.check_size(8000)


def test_daily_limit_counts_the_last_24_hours() -> None:
    t = FakeTime()
    lim = _limiter(t, maxTokensPerMinute=8000, maxTokensPerDay=10000)

    async def go() -> None:
        await lim.acquire(6000, timeout=120)
        t.now += 3600
        await lim.acquire(3000, timeout=120)

    run(go())
    with pytest.raises(LimitRefused) as exc:
        lim.check_size(2000)
    assert exc.value.code == "day_limit" and "1000 of the 10000" in exc.value.message
    # The 6,000 sent first leave the window 24 h after they were sent: 23 h from now.
    assert "23 h" in exc.value.message
    t.now += DAY_SECONDS - 3600 - 1
    with pytest.raises(LimitRefused):
        lim.check_size(2000)
    t.now += 2
    lim.check_size(2000)
    usage = lim.usage()
    assert (usage.tokens_last_day, usage.requests_last_day) == (3000, 1)


def test_no_reset_at_midnight() -> None:
    # A calendar-day reset would allow 2 x maxTokensPerDay around midnight.
    t = FakeTime()
    lim = _limiter(t, maxTokensPerMinute=8000, maxTokensPerDay=8000)
    run(lim.acquire(8000, timeout=120))
    t.now += 60 * 60  # whatever the wall clock says, one hour later
    with pytest.raises(LimitRefused):
        lim.check_size(1)


def test_daily_limit_does_not_wait() -> None:
    t = FakeTime()
    lim = _limiter(t, maxTokensPerMinute=8000, maxTokensPerDay=8000)
    run(lim.acquire(8000, timeout=120))
    t.now += 61
    with pytest.raises(LimitRefused) as exc:
        run(lim.acquire(10, timeout=10**6))
    assert exc.value.code == "day_limit" and t.slept == []


def test_wait_longer_than_timeout_is_refused() -> None:
    t = FakeTime()
    lim = _limiter(t, maxRequestsPerMinute=1)

    async def go() -> None:
        await lim.acquire(1, timeout=120)
        await lim.acquire(1, timeout=30)

    with pytest.raises(LimitRefused) as exc:
        run(go())
    assert exc.value.code == "limit_wait_timeout"
    assert lim.usage().requests_last_day == 1


def test_hold_pauses_every_send() -> None:
    t = FakeTime()
    lim = _limiter(t)
    lim.hold(12)
    lim.hold(3)  # a shorter hold never shortens a longer one

    async def go() -> None:
        await lim.acquire(1, timeout=120)

    run(go())
    assert sum(t.slept) == pytest.approx(12)
    lim.hold(0)
    lim.hold(-5)


def test_settle_replaces_the_estimate() -> None:
    t = FakeTime()
    lim = _limiter(t, maxTokensPerMinute=8000)

    async def go() -> None:
        r = await lim.acquire(7000, timeout=120)
        r.settle(1500)
        r.settle(9999)  # only once
        await lim.acquire(6000, timeout=120)

    run(go())
    assert t.slept == []
    assert lim.usage().tokens_last_day == 7500


def test_settle_after_the_send_left_both_windows_changes_nothing() -> None:
    t = FakeTime()
    lim = _limiter(t)

    async def go() -> None:
        r = await lim.acquire(500, timeout=120)
        t.now += DAY_SECONDS + 1
        lim.usage()
        r.settle(5000)

    run(go())
    assert lim.usage().tokens_last_day == 0


def test_codes_are_loggable() -> None:
    assert {"too_large_minute", "day_limit", "limit_wait_timeout"} <= VOCABULARY["reason"]


def _check_windows(sends: list[tuple[float, int]], rpm: int, tpm: int) -> None:
    for i, (start, _tokens) in enumerate(sends):
        window = [s for s in sends[i:] if s[0] < start + WINDOW_SECONDS]
        assert len(window) <= rpm
        assert sum(tok for _at, tok in window) <= tpm


@pytest.mark.parametrize("seed", range(30))
def test_no_window_ever_exceeds_the_limits(seed: int) -> None:
    rng = random.Random(seed)
    rpm, tpm = rng.randint(1, 30), rng.randint(500, 8000)
    t = FakeTime()
    lim = _limiter(t, maxRequestsPerMinute=rpm, maxTokensPerMinute=tpm, maxTokensPerDay=10**9)
    sends: list[tuple[float, int]] = []

    async def go() -> None:
        for _ in range(120):
            t.now += rng.choice([0, 0, 0, rng.uniform(0, 20)])
            tokens = rng.randint(0, tpm)
            await lim.acquire(tokens, timeout=10**6)
            sends.append((t.now, tokens))

    run(go())
    _check_windows(sends, rpm, tpm)


@pytest.mark.parametrize("seed", range(10))
def test_concurrent_senders_never_exceed_the_limits(seed: int) -> None:
    rng = random.Random(seed)
    rpm, tpm = rng.randint(2, 10), rng.randint(1000, 8000)
    t = FakeTime()
    lim = _limiter(t, maxRequestsPerMinute=rpm, maxTokensPerMinute=tpm, maxTokensPerDay=10**9)
    sends: list[tuple[float, int]] = []

    async def one(tokens: int) -> None:
        await lim.acquire(tokens, timeout=10**6)
        sends.append((t.now, tokens))

    async def go() -> None:
        await asyncio.gather(*(one(rng.randint(1, tpm)) for _ in range(40)))

    run(go())
    assert len(sends) == 40
    _check_windows(sorted(sends), rpm, tpm)


def test_window_check_catches_a_limiter_that_never_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    # Check of the checker: with waiting disabled the property must fail.
    monkeypatch.setattr(CloudLimiter, "_wait_needed", lambda self, now, tokens: 0.0)
    with pytest.raises(AssertionError):
        test_no_window_ever_exceeds_the_limits(0)
