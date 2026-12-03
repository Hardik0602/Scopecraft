"""Cloud approval (guide 7.5) and de-duplication of identical pending requests (Q7).

The proxy runs in its own process, so approval cannot appear in the agent's chat.
A cloud request that has been redacted and passed the second secrets pass waits
here until the user approves or denies it out of band (terminal or web page;
the front-ends are added by `ApprovalQueue.add_front_end`).

Rules this module enforces:

* nothing is sent before `ask` returns "approved" (the caller sends only then);
* deny, timeout (`cloud.approvalTimeoutSeconds`) and any error are not
  "approved", so they send nothing;
* an approval applies to one pending record (one redacted payload), never to a
  later one; a decided record is removed, and its payload reference is dropped;
* the payload lives in memory only: it is never written to disk or logged;
* with `cloud.requireApproval: false`, `ask` returns "skipped_by_config" (the
  caller logs that); redaction and fail-closed still apply.

De-duplication (Q7, A4): `opencode run` sends a byte-identical second request
while the first is still waiting. `InFlight` keys work by a digest of the
project id and the redacted payload: the second request joins the first one's
`Broadcast` instead of starting its own approval and cloud call, and receives
the same reply, replayed from memory. The work runs in its own task, so a
requester that disconnects does not cancel it for the others. The entry is
dropped as soon as the work ends; a later identical request is new work.
"""

from __future__ import annotations

import asyncio
import contextlib
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

Outcome = Literal["approved", "denied", "timeout", "error", "skipped_by_config"]

#: Letters and digits for the approval code, without look-alikes (0/O, 1/I/L).
APPROVAL_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
#: Length of the approval code the web page asks for (31**6, about 887 million codes).
APPROVAL_CODE_LENGTH = 6


def new_approval_code() -> str:
    """A random code shown only in the proxy's terminal (web mode, security review M6)."""
    return "".join(secrets.choice(APPROVAL_CODE_ALPHABET) for _ in range(APPROVAL_CODE_LENGTH))


@dataclass
class ApprovalInfo:
    """What the user is asked to approve. `payload` is the exact redacted request."""

    project_id: str
    project_name: str
    models: tuple[str, ...]
    trigger: str
    est_tokens: int
    counts: dict[str, int]
    payload: dict[str, Any]
    # The project's redaction settings and any change since the proxy first served it
    # (settings and counts only; proxy/settings_guard.py).
    settings: tuple[str, ...] = ()


@dataclass
class PendingApproval:
    """One request waiting for the user. `id`, `csrf` and `code` are unguessable.

    `code` is printed only in the proxy's terminal; the web page needs it to
    approve, so a local program that can read the page cannot approve on its own.
    """

    id: str
    csrf: str
    info: ApprovalInfo
    created: float
    deadline: float
    _future: asyncio.Future[bool] = field(repr=False)
    code: str = field(default_factory=new_approval_code, repr=False)
    wrong_codes: int = 0

    @property
    def decided(self) -> bool:
        return self._future.done()

    def seconds_left(self, now: float) -> int:
        return max(int(self.deadline - now), 0)


FrontEnd = Callable[[PendingApproval], None]


class ApprovalQueue:
    """Pending approvals, in memory, shared by every request of the running proxy."""

    def __init__(
        self,
        *,
        required: bool,
        timeout_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.required = required
        self.timeout_seconds = timeout_seconds
        self._clock = clock
        self._pending: dict[str, PendingApproval] = {}
        self._on_new: list[FrontEnd] = []
        self._on_done: list[FrontEnd] = []

    def add_front_end(self, on_new: FrontEnd, on_done: FrontEnd | None = None) -> None:
        """Register a way to ask the user (`on_new`) and to drop a decided record (`on_done`)."""
        self._on_new.append(on_new)
        if on_done is not None:
            self._on_done.append(on_done)

    def pending(self) -> list[PendingApproval]:
        """Undecided records, oldest first."""
        return [p for p in self._pending.values() if not p.decided]

    def seconds_left(self, pending: PendingApproval) -> int:
        """Whole seconds until `pending` times out, by the queue's own clock."""
        return pending.seconds_left(self._clock())

    def get(self, approval_id: str) -> PendingApproval | None:
        pending = self._pending.get(approval_id)
        return pending if pending is not None and not pending.decided else None

    def decide(self, approval_id: str, approved: bool) -> bool:
        """Record the user's answer. False if the id is unknown or already decided."""
        pending = self.get(approval_id)
        if pending is None:
            return False
        pending._future.set_result(approved)
        return True

    async def ask(self, info: ApprovalInfo) -> Outcome:
        """Ask the user about one payload and wait for the answer (or the timeout)."""
        if not self.required:
            return "skipped_by_config"
        loop = asyncio.get_running_loop()
        now = self._clock()
        pending = PendingApproval(
            id=secrets.token_urlsafe(16),
            csrf=secrets.token_urlsafe(24),
            info=info,
            created=now,
            deadline=now + self.timeout_seconds,
            _future=loop.create_future(),
        )
        self._pending[pending.id] = pending
        try:
            try:
                for on_new in self._on_new:
                    on_new(pending)
            except Exception:
                return "error"
            if not self._on_new:
                return "error"  # nobody can be asked, so nothing may be sent
            try:
                approved = await asyncio.wait_for(
                    asyncio.shield(pending._future), timeout=self.timeout_seconds
                )
            except TimeoutError:
                return "timeout"
            return "approved" if approved else "denied"
        except asyncio.CancelledError:
            raise
        except Exception:
            return "error"
        finally:
            if not pending._future.done():
                pending._future.cancel()
            self._pending.pop(pending.id, None)
            for on_done in self._on_done:
                with contextlib.suppress(Exception):
                    on_done(pending)
            # The payload exists only while the user is asked.
            pending.info.payload = {}


# --- de-duplication and replay (Q7) ----------------------------------------------------


@dataclass(frozen=True)
class WorkFailed:
    """Published when the shared work raised; subscribers turn it into an error reply."""

    message: str


class Broadcast:
    """Items produced once and replayed to every subscriber, early or late."""

    def __init__(self) -> None:
        self._items: list[Any] = []
        self._done = False
        self._changed = asyncio.Condition()

    @property
    def done(self) -> bool:
        return self._done

    async def publish(self, item: Any) -> None:
        async with self._changed:
            self._items.append(item)
            self._changed.notify_all()

    async def close(self) -> None:
        async with self._changed:
            self._done = True
            self._changed.notify_all()

    async def subscribe(self) -> AsyncIterator[Any]:
        """Yield every item from the first, waiting for new ones until the work is done."""
        index = 0
        while True:
            async with self._changed:
                while index >= len(self._items) and not self._done:
                    await self._changed.wait()
                if index >= len(self._items):
                    return
                item = self._items[index]
            index += 1
            yield item


Producer = Callable[[Broadcast], Awaitable[None]]


class InFlight:
    """Work in progress, keyed by request digest; identical requests share one run."""

    def __init__(self) -> None:
        self._entries: dict[str, Broadcast] = {}
        self._tasks: set[asyncio.Task[None]] = set()

    def __len__(self) -> int:
        return len(self._entries)

    def start(self, key: str, producer: Producer) -> tuple[Broadcast, bool]:
        """Return (broadcast, joined). `joined` is True when identical work was running."""
        existing = self._entries.get(key)
        if existing is not None and not existing.done:
            return existing, True
        broadcast = Broadcast()
        self._entries[key] = broadcast

        async def run() -> None:
            try:
                await producer(broadcast)
            except asyncio.CancelledError:
                await broadcast.publish(WorkFailed("the proxy is shutting down"))
                raise
            except Exception as exc:
                await broadcast.publish(
                    WorkFailed(f"the cloud request failed ({exc.__class__.__name__})")
                )
            finally:
                if self._entries.get(key) is broadcast:
                    del self._entries[key]
                await broadcast.close()

        task = asyncio.create_task(run())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return broadcast, False

    async def cancel_all(self) -> None:
        """Cancel running work (proxy shutdown)."""
        for task in list(self._tasks):
            task.cancel()
        for task in list(self._tasks):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
