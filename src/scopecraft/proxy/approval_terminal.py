"""Terminal approval (guide 7.5, `cloud.approvalMode: terminal`).

The proxy runs in the foreground of its own terminal. For each pending cloud
request this front end prints what would be sent and asks `y/N`:

* the project name and id, the trigger, the models that may receive the
  payload (the main model and any fallback; one approval covers them all),
  the estimated tokens, the placeholder counts per kind, and how long the
  answer may take;
* the exact redacted payload, as indented JSON.

Only `y` or `yes` approves; any other answer denies. Approvals are asked one at
a time, oldest first. When stdin closes (end of input) every waiting and later
request is denied: nobody can answer, so nothing may be sent.

Two safety details:

* Text typed before a prompt appeared (type-ahead, or a `y` meant for a request
  that just timed out) must not approve the next request. A line that arrives
  within `TYPEAHEAD_GRACE_SECONDS` of the prompt is ignored and the prompt is
  shown again.
* The payload can hold text from files and tool output, so control and format
  characters (ANSI escapes, bidi overrides) are printed escaped (`\\u001b`); a
  payload cannot rewrite the terminal or fake the prompt.

stdin is read in a daemon thread; every decision is handed to the event loop,
so all state is touched on the loop's thread only.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
import threading
import time
import unicodedata
from collections import deque
from collections.abc import Callable
from typing import TextIO

from scopecraft.proxy.approval import ApprovalQueue, PendingApproval
from scopecraft.util import logging as sclog

#: Input that arrives this soon after a prompt was shown is treated as type-ahead.
TYPEAHEAD_GRACE_SECONDS = 1.0

_YES = frozenset({"y", "yes"})


def safe_for_terminal(text: str) -> str:
    """Escape control and format characters, keeping newlines and tabs."""
    out: list[str] = []
    for char in text:
        if char in "\n\t":
            out.append(char)
        elif unicodedata.category(char) in {"Cc", "Cf", "Zl", "Zp"}:
            out.append(f"\\u{ord(char):04x}" if ord(char) <= 0xFFFF else f"\\U{ord(char):08x}")
        else:
            out.append(char)
    return "".join(out)


def describe(pending: PendingApproval, seconds_left: int, waiting: int) -> str:
    """The text shown for one approval: summary, payload, prompt."""
    info = pending.info
    models = ", then ".join(info.models)
    counts = ", ".join(f"{n} {kind}" for kind, n in sorted(info.counts.items())) or "none"
    payload = json.dumps(info.payload, indent=2, ensure_ascii=False)
    summary = (
        f"project {info.project_name!r} ({info.project_id}) | trigger {info.trigger} | "
        f"about {info.est_tokens} tokens | placeholders: {counts}"
    )
    more = f" ({waiting} more waiting)" if waiting else ""
    lines = [
        "",
        "=" * 72,
        f"CLOUD APPROVAL{more}: {summary}",
        f"would be sent to: {models}",
        *info.settings,
        "-" * 72,
        payload,
        "-" * 72,
        summary,
        f"Send this to {models}? Type y to send, anything else to deny "
        f"(denied automatically in {seconds_left} s): ",
    ]
    return safe_for_terminal("\n".join(lines))


class TerminalApprover:
    """Asks for each pending approval in the proxy's terminal."""

    def __init__(
        self,
        queue: ApprovalQueue,
        *,
        readline: Callable[[], str] | None = None,
        out: TextIO | None = None,
        clock: Callable[[], float] = time.monotonic,
        grace: float = TYPEAHEAD_GRACE_SECONDS,
    ) -> None:
        self._queue = queue
        self._readline = readline or sys.stdin.readline
        self._out = out or sys.stdout
        self._clock = clock
        self._grace = grace
        self._waiting: deque[PendingApproval] = deque()
        self._current: PendingApproval | None = None
        self._shown_at = 0.0
        self._closed = False
        # Ids of approvals answered here (so on_done can tell an answer from a timeout).
        self._answered: set[str] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._reprompt_due = False

    # --- setup -----------------------------------------------------------------------

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        """Register with the queue and start reading stdin (call once, on the loop)."""
        self._loop = loop
        self._queue.add_front_end(self.on_new, self.on_done)
        # Log lines (stderr) from other requests land below a waiting prompt (stdout);
        # show the prompt line again after them, so the question stays the last line.
        sclog.add_line_listener(self._after_log_line)
        self._thread = threading.Thread(
            target=self._read_forever, name="scopecraft-approval-stdin", daemon=True
        )
        self._thread.start()

    def _read_forever(self) -> None:
        loop = self._loop
        if loop is None:
            return
        while True:
            try:
                line = self._readline()
            except (OSError, ValueError):
                line = ""
            if line == "":  # end of input: nobody can answer any more
                loop.call_soon_threadsafe(self._end_of_input)
                return
            read_at = self._clock()
            loop.call_soon_threadsafe(self._answer, line, read_at)

    def _after_log_line(self) -> None:
        """A log line was written (any thread): reprint the prompt line soon, once."""
        loop = self._loop
        if loop is None or self._current is None or self._reprompt_due:
            return
        self._reprompt_due = True
        with contextlib.suppress(RuntimeError):  # the loop is closed: nothing to show
            loop.call_soon_threadsafe(self._reprompt)

    def _reprompt(self) -> None:
        self._reprompt_due = False
        current = self._current
        if current is None or self._closed:
            return
        # Only the question, not the payload again. The type-ahead clock is not reset:
        # this is the same prompt, so an answer typed now is a real answer.
        models = ", then ".join(current.info.models)
        left = self._queue.seconds_left(current)
        self._write(
            safe_for_terminal(
                f"(still waiting for the cloud request above) Send it to {models}? Type y to "
                f"send, anything else to deny (denied automatically in {left} s): "
            )
        )

    # --- front end (called on the loop by ApprovalQueue) ---------------------------------

    def _write(self, text: str) -> None:
        try:
            self._out.write(text)
            self._out.flush()
        except (OSError, ValueError):
            pass

    def _show_next(self) -> None:
        while self._waiting and self._current is None:
            candidate = self._waiting.popleft()
            if self._queue.get(candidate.id) is None:
                continue  # decided or expired while waiting
            self._current = candidate
            self._shown_at = self._clock()
            left = self._queue.seconds_left(candidate)
            self._write(describe(candidate, left, len(self._waiting)))

    def on_new(self, pending: PendingApproval) -> None:
        if self._closed:
            # stdin is gone: deny as soon as the queue starts waiting.
            asyncio.get_running_loop().call_soon(self._queue.decide, pending.id, False)
            return
        self._waiting.append(pending)
        if self._current is not None:
            count = len(self._waiting)
            self._write(
                f"\n({count} more cloud request{'s' if count != 1 else ''} waiting; "
                "answer the one above first)\n"
            )
        self._show_next()

    def on_done(self, pending: PendingApproval) -> None:
        if pending is self._current:
            if pending.id not in self._answered:
                self._write("\nno answer in time: denied, nothing was sent.\n")
            self._answered.discard(pending.id)
            self._current = None
            self._show_next()
        else:
            self._answered.discard(pending.id)
            with contextlib.suppress(ValueError):
                self._waiting.remove(pending)

    # --- input (handed to the loop by the reader thread) ---------------------------------

    def _answer(self, line: str, read_at: float) -> None:
        current = self._current
        if current is None:
            if line.strip():
                self._write("(no cloud request is waiting for approval; input ignored)\n")
            return
        if read_at - self._shown_at < self._grace:
            self._write(
                "\n(input typed before this prompt appeared was ignored; answer again)\n"
                + describe(current, self._queue.seconds_left(current), len(self._waiting))
            )
            self._shown_at = self._clock()
            return
        approved = line.strip().lower() in _YES
        self._answered.add(current.id)
        if self._queue.decide(current.id, approved):
            self._write("approved: sending.\n" if approved else "denied: nothing was sent.\n")

    def _end_of_input(self) -> None:
        self._closed = True
        self._write("\n(stdin closed: every cloud request will be denied)\n")
        for pending in [self._current, *self._waiting]:
            if pending is not None:
                self._answered.add(pending.id)
                self._queue.decide(pending.id, False)
