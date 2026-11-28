"""Cloud request and token limits (guide 7.4a, Q8).

The cloud provider's free plan caps requests per minute, tokens per minute and
tokens per day (Groq: 30 RPM, 8,000 TPM, 200,000 a day for `gpt-oss-120b`).
The proxy keeps under the configured limits itself instead of learning about
them from HTTP 429s:

* `check_size` refuses, before any approval is asked for, a request that can
  never fit: larger than `cloud.maxTokensPerMinute`, or more than what is left
  of `cloud.maxTokensPerDay` in the last 24 hours.
* `acquire` waits until one more request fits in the last 60 seconds, both by
  count (`cloud.maxRequestsPerMinute`) and by tokens, then reserves it. Every
  send counts, including a retry and a fallback model.
* `hold` pauses every send after a 429 with `Retry-After`.

All three limits are sliding windows over past sends (60 seconds, and 24 hours
for the daily one). Groq refills its limits continuously rather than per
calendar day (M6 spike: its daily request limit gives one request back every
86.4 s, its minute limit about 133 tokens a second). A sliding window never
allows more than the limit in any window, so it stays within what such a
refilling limit allows. A token bucket was not used for the minute limits: a
full bucket plus its refill could pass twice the limit in one window.

Usage lives in memory only and starts at 0 when the proxy restarts. Nothing
here sees request content; it only counts.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from scopecraft.config.models import CloudConfig

#: Length of the sliding window for the per-minute limits, in seconds.
WINDOW_SECONDS = 60.0
#: Length of the sliding window for the daily token limit, in seconds.
DAY_SECONDS = 24 * 60 * 60.0

LimitCode = str  # one of: "too_large_minute", "day_limit", "limit_wait_timeout"


class LimitRefused(Exception):
    """A cloud request that the limits do not allow. `code` is safe to log."""

    def __init__(self, code: LimitCode, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Usage:
    """A snapshot of what the running proxy has sent to the cloud."""

    tokens_last_day: int
    requests_last_day: int
    tokens_last_minute: int
    requests_last_minute: int
    max_tokens_per_day: int
    max_tokens_per_minute: int
    max_requests_per_minute: int


@dataclass
class _Send:
    at: float
    tokens: int


class Reservation:
    """One reserved send. Call `settle` with the real token count once it is known."""

    def __init__(self, send: _Send) -> None:
        self._send = send
        self._settled = False

    @property
    def tokens(self) -> int:
        return self._send.tokens

    def settle(self, actual_tokens: int) -> None:
        """Replace the estimate with the provider's count (once; negative values ignored).

        The send is shared with both windows, so both see the new count.
        """
        if self._settled or actual_tokens < 0:
            return
        self._settled = True
        self._send.tokens = actual_tokens


def _hours_minutes(seconds: float) -> str:
    minutes = max(int(seconds // 60) + 1, 1)
    return f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min"


class CloudLimiter:
    """Request and token limits for the cloud route, shared by all projects.

    `clock` and `sleep` are injectable for tests; by default they are the
    monotonic clock and `asyncio.sleep`.
    """

    def __init__(
        self,
        cloud: CloudConfig,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._rpm = cloud.max_requests_per_minute
        self._tpm = cloud.max_tokens_per_minute
        self._tpd = cloud.max_tokens_per_day
        self._clock = clock
        self._sleep = sleep
        self._minute: deque[_Send] = deque()
        self._day: deque[_Send] = deque()
        self._held_until = 0.0
        self._lock = asyncio.Lock()

    # --- bookkeeping ---------------------------------------------------------------

    def _prune(self, now: float) -> None:
        while self._minute and self._minute[0].at <= now - WINDOW_SECONDS:
            self._minute.popleft()
        while self._day and self._day[0].at <= now - DAY_SECONDS:
            self._day.popleft()

    def _minute_tokens(self) -> int:
        return sum(send.tokens for send in self._minute)

    def _day_tokens(self) -> int:
        return sum(send.tokens for send in self._day)

    # --- public API ------------------------------------------------------------------

    def usage(self) -> Usage:
        self._prune(self._clock())
        return Usage(
            tokens_last_day=self._day_tokens(),
            requests_last_day=len(self._day),
            tokens_last_minute=self._minute_tokens(),
            requests_last_minute=len(self._minute),
            max_tokens_per_day=self._tpd,
            max_tokens_per_minute=self._tpm,
            max_requests_per_minute=self._rpm,
        )

    def _day_frees_in(self, now: float, tokens: int) -> float:
        """Seconds until enough of the last 24 hours' tokens leave the window."""
        excess = self._day_tokens() + tokens - self._tpd
        freed = 0
        for send in self._day:
            freed += send.tokens
            if freed >= excess:
                return max(send.at + DAY_SECONDS - now, 0.0)
        return DAY_SECONDS

    def check_size(self, tokens: int) -> None:
        """Raise `LimitRefused` if a request of `tokens` cannot be sent now or soon."""
        now = self._clock()
        self._prune(now)
        if tokens > self._tpm:
            raise LimitRefused(
                "too_large_minute",
                f"scopecraft proxy: the request is about {tokens} tokens, more than the cloud "
                f"plan allows in one minute (cloud.maxTokensPerMinute: {self._tpm}). "
                "Shorten the conversation or compact it, or keep this request local.",
            )
        used = self._day_tokens()
        if used + tokens > self._tpd:
            wait = self._day_frees_in(now, tokens)
            raise LimitRefused(
                "day_limit",
                f"scopecraft proxy: the request is about {tokens} tokens, but only "
                f"{max(self._tpd - used, 0)} of the {self._tpd} tokens allowed in 24 hours "
                f"(cloud.maxTokensPerDay) are left; enough are freed in about "
                f"{_hours_minutes(wait)}.",
            )

    def hold(self, seconds: float) -> None:
        """Send nothing for `seconds` (after a 429 with `Retry-After`)."""
        if seconds > 0:
            self._held_until = max(self._held_until, self._clock() + seconds)

    def _wait_needed(self, now: float, tokens: int) -> float:
        """Seconds until a send of `tokens` fits the per-minute limits (0 = now)."""
        waits = [self._held_until - now]
        if len(self._minute) >= self._rpm:
            # The oldest send that must leave the window for one more to fit.
            waits.append(self._minute[len(self._minute) - self._rpm].at + WINDOW_SECONDS - now)
        excess = self._minute_tokens() + tokens - self._tpm
        if excess > 0:
            freed = 0
            for send in self._minute:
                freed += send.tokens
                if freed >= excess:
                    waits.append(send.at + WINDOW_SECONDS - now)
                    break
        return max(max(waits), 0.0)

    async def acquire(self, tokens: int, *, timeout: float) -> Reservation:
        """Wait until one send of `tokens` fits the limits, reserve it and return it.

        Raises `LimitRefused` when the request does not fit the daily limit or the
        per-minute token limit at all (see `check_size`), or would have to wait
        longer than `timeout` seconds for the per-minute limits.
        """
        tokens = max(tokens, 0)
        deadline = self._clock() + timeout
        while True:
            async with self._lock:
                self.check_size(tokens)
                now = self._clock()
                wait = self._wait_needed(now, tokens)
                if wait <= 0:
                    send = _Send(at=now, tokens=tokens)
                    self._minute.append(send)
                    self._day.append(send)
                    return Reservation(send)
            if now + wait > deadline:
                raise LimitRefused(
                    "limit_wait_timeout",
                    f"scopecraft proxy: the cloud plan's per-minute limits are used up "
                    f"(cloud.maxRequestsPerMinute: {self._rpm}, cloud.maxTokensPerMinute: "
                    f"{self._tpm}); try again in about {int(wait) + 1} s.",
                )
            await self._sleep(wait)
