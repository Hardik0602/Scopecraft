"""Terminal approval front end: prompt text, y/N, FIFO, type-ahead guard, end of input,
terminal-safe payload printing."""

from __future__ import annotations

import asyncio
import io
import queue
from typing import Any

import pytest

from scopecraft.proxy.approval import ApprovalInfo, ApprovalQueue
from scopecraft.proxy.approval_terminal import (
    TerminalApprover,
    describe,
    safe_for_terminal,
)

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class Keyboard:
    """A stdin replacement: `type` queues a line, `close` is end of input."""

    def __init__(self) -> None:
        self._lines: queue.Queue[str] = queue.Queue()

    def readline(self) -> str:
        return self._lines.get()

    def type(self, line: str) -> None:
        self._lines.put(line + "\n")

    def close(self) -> None:
        self._lines.put("")


def _info(**overrides: Any) -> ApprovalInfo:
    data: dict[str, Any] = {
        "project_id": "acme-widget-1a2b",
        "project_name": "Acme Widgets",
        "models": ("openai/gpt-oss-120b", "openai/gpt-oss-20b"),
        "trigger": "user_request",
        "est_tokens": 1234,
        "counts": {"TABLE": 2, "HOST": 1},
        "payload": {"messages": [{"role": "user", "content": "Explain <TABLE_1>"}]},
    }
    data.update(overrides)
    return ApprovalInfo(**data)


async def _setup(
    timeout: float = 5.0, grace: float = 0.0
) -> tuple[ApprovalQueue, Keyboard, io.StringIO, FakeClock]:
    approvals = ApprovalQueue(required=True, timeout_seconds=timeout)
    keyboard, out, clock = Keyboard(), io.StringIO(), FakeClock()
    TerminalApprover(
        approvals, readline=keyboard.readline, out=out, clock=clock, grace=grace
    ).start(asyncio.get_running_loop())
    return approvals, keyboard, out, clock


async def _until(condition: Any) -> None:
    for _ in range(2000):
        if condition():
            return
        await asyncio.sleep(0.001)
    raise AssertionError("condition not reached")


async def _ask_and_type(approvals: ApprovalQueue, keyboard: Keyboard, line: str) -> str:
    task = asyncio.create_task(approvals.ask(_info()))
    await _until(lambda: approvals.pending())
    keyboard.type(line)
    return await task


@pytest.mark.parametrize("line", ["y", "Y", "yes", " YES "])
async def test_yes_approves(line: str) -> None:
    approvals, keyboard, out, _ = await _setup()
    assert await _ask_and_type(approvals, keyboard, line) == "approved"
    assert "approved: sending." in out.getvalue()


@pytest.mark.parametrize("line", ["n", "", "no", "yy", "ok", "sure", "y please"])
async def test_anything_else_denies(line: str) -> None:
    approvals, keyboard, out, _ = await _setup()
    assert await _ask_and_type(approvals, keyboard, line) == "denied"
    assert "denied: nothing was sent." in out.getvalue()


async def test_prompt_shows_project_models_counts_and_payload() -> None:
    approvals, keyboard, out, _ = await _setup()
    await _ask_and_type(approvals, keyboard, "n")
    text = out.getvalue()
    assert "'Acme Widgets' (acme-widget-1a2b)" in text
    assert "openai/gpt-oss-120b, then openai/gpt-oss-20b" in text
    assert "1 HOST, 2 TABLE" in text and "about 1234 tokens" in text
    assert '"content": "Explain <TABLE_1>"' in text
    assert "trigger user_request" in text


async def test_timeout_says_so_and_denies() -> None:
    approvals, _keyboard, out, _ = await _setup(timeout=0.05)
    assert await approvals.ask(_info()) == "timeout"
    assert "no answer in time: denied" in out.getvalue()


async def test_approvals_are_asked_one_at_a_time_in_order() -> None:
    approvals, keyboard, out, _ = await _setup()
    first = asyncio.create_task(approvals.ask(_info(trigger="first")))
    second = asyncio.create_task(approvals.ask(_info(trigger="second")))
    await _until(lambda: len(approvals.pending()) == 2)
    assert out.getvalue().count("CLOUD APPROVAL") == 1
    assert "(1 more cloud request waiting" in out.getvalue()
    assert "denied automatically in 5 s" in out.getvalue() or "in 4 s" in out.getvalue()
    keyboard.type("y")
    assert await first == "approved"
    await _until(lambda: out.getvalue().count("CLOUD APPROVAL") == 2)
    keyboard.type("n")
    assert await second == "denied"


async def test_typeahead_does_not_approve_the_next_request() -> None:
    approvals, keyboard, out, clock = await _setup(grace=1.0)
    task = asyncio.create_task(approvals.ask(_info()))
    await _until(lambda: approvals.pending())
    keyboard.type("y")  # arrives at the same instant the prompt was shown
    await _until(lambda: "typed before this prompt" in out.getvalue())
    assert not task.done() and approvals.pending()
    clock.now += 2.0
    keyboard.type("y")
    assert await task == "approved"


async def test_a_late_yes_for_a_timed_out_request_does_not_approve_the_next() -> None:
    approvals, keyboard, out, clock = await _setup(timeout=0.05, grace=1.0)
    assert await approvals.ask(_info(trigger="old")) == "timeout"
    second = asyncio.create_task(approvals.ask(_info(trigger="new")))
    await _until(lambda: approvals.pending())
    keyboard.type("y")  # meant for the old request
    await _until(lambda: "typed before this prompt" in out.getvalue())
    clock.now += 2.0
    assert await second == "timeout"


async def test_input_with_nothing_waiting_is_ignored() -> None:
    approvals, keyboard, out, _ = await _setup()
    keyboard.type("y")
    await _until(lambda: "no cloud request is waiting" in out.getvalue())
    # A later request is still asked normally.
    assert await _ask_and_type(approvals, keyboard, "n") == "denied"


async def test_end_of_input_denies_now_and_later() -> None:
    approvals, keyboard, out, _ = await _setup()
    task = asyncio.create_task(approvals.ask(_info()))
    await _until(lambda: approvals.pending())
    keyboard.close()
    assert await task == "denied"
    assert "stdin closed" in out.getvalue()
    assert await approvals.ask(_info()) == "denied"


async def test_broken_output_does_not_approve() -> None:
    class Broken(io.StringIO):
        def write(self, _s: str) -> int:
            raise OSError("terminal gone")

    approvals = ApprovalQueue(required=True, timeout_seconds=0.05)
    keyboard = Keyboard()
    TerminalApprover(approvals, readline=keyboard.readline, out=Broken(), grace=0).start(
        asyncio.get_running_loop()
    )
    assert await approvals.ask(_info()) == "timeout"


def test_control_characters_are_escaped() -> None:
    evil = "ok\x1b[2J\x1b[1A‮evil\x9b31m\r\nline2\tend\u2028"
    safe = safe_for_terminal(evil)
    for raw in ("\x1b", "‮", "\x9b", "\r", "\u2028"):
        assert raw not in safe
    assert "\\u001b" in safe and "\\u202e" in safe and "\nline2\tend" in safe


def test_describe_escapes_the_payload() -> None:
    from scopecraft.proxy.approval import PendingApproval

    loop = asyncio.new_event_loop()
    try:
        info = _info(payload={"messages": [{"role": "tool", "content": "x\u009b2J fake prompt"}]})
        pending = PendingApproval("id", "csrf", info, 0.0, 10.0, loop.create_future())
        text = describe(pending, 10, 0)
    finally:
        loop.close()
    assert "\x9b" not in text and "\\u009b" in text
    assert text.rstrip().endswith("(denied automatically in 10 s):")


def test_describe_shows_the_redaction_settings() -> None:
    """M9 threat review F2 (a): the user sees which settings redacted the payload."""
    settings = (
        "redaction: NOT confidential project; profile /tmp/p.yaml: 0 terms, 0 term words",
        "changed since the proxy first served this project (not weaker): 2 more terms",
    )
    from scopecraft.proxy.approval import PendingApproval

    loop = asyncio.new_event_loop()
    try:
        future = loop.create_future()
        text = describe(
            PendingApproval("id", "csrf", _info(settings=settings), 0, 60, future), 60, 0
        )
    finally:
        loop.close()
    head = text.split("-" * 72)[0]
    assert settings[0] in head and settings[1] in head


async def test_a_log_line_below_the_prompt_brings_the_question_back() -> None:
    """M9 log review: proxy log lines (stderr) from other requests land below a waiting
    prompt; the question is printed again after them, without the payload."""
    from scopecraft.util import logging as sclog

    approvals, keyboard, out, clock = await _setup(grace=1.0)
    task = asyncio.create_task(approvals.ask(_info()))
    await _until(lambda: approvals.pending())
    shown = out.getvalue()
    sclog.log_event("request", status=200)
    sclog.log_event("request", status=200)  # a burst reprints once
    await _until(lambda: "(still waiting" in out.getvalue())
    added = out.getvalue()[len(shown) :]
    assert added.count("(still waiting for the cloud request above)") == 1
    assert "openai/gpt-oss-120b, then openai/gpt-oss-20b" in added
    assert "<TABLE_1>" not in added  # not the payload again
    clock.now += 1.1  # past the grace of the first prompt; the reprint did not restart it
    keyboard.type("y")
    assert await task == "approved"


async def test_no_reprint_when_nothing_is_waiting() -> None:
    from scopecraft.util import logging as sclog

    _, _, out, _ = await _setup()
    sclog.log_event("request", status=200)
    await asyncio.sleep(0.01)
    assert out.getvalue() == ""
