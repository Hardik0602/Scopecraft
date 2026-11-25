"""Remove a marked block from the start of a local model's answer.

Gemma 4 in LM Studio sometimes sends an (empty) thinking block as ordinary
answer text after a tool result, split over several stream chunks::

    "<|channel>"  "thought"  "\\n"  "<channel|>"  "To"  " call" ...

`local.stripLeadingBlocks` lists such blocks as start/end markers. A block is
removed only when the answer *begins* with its start marker, so the same text
later in an answer (in code, for example) is never touched. If the end marker
never arrives, nothing is removed: the held text is sent as it was, because
losing part of an answer is worse than showing a marker.

Only `content` is changed. `reasoning_content`, tool calls and every other
field pass through, and stream lines that need no change are passed on as they
were received.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from scopecraft.config.models import TextBlock

_DATA = "data:"


class LeadingBlockStripper:
    """Incremental remover for one answer (one choice of one reply).

    Feed the content pieces in order with `feed`; each call returns the text
    that may be sent now. Call `finish` at the end for anything still held.
    """

    def __init__(self, blocks: Sequence[TextBlock]) -> None:
        self._blocks = tuple(blocks)
        self._held = ""
        # "start": still deciding whether the answer opens with a block;
        # "inside": inside block `self._block`; "pass": nothing more to do.
        self._state = "start" if self._blocks else "pass"
        self._block: TextBlock | None = None

    @property
    def done(self) -> bool:
        return self._state == "pass"

    def feed(self, text: str) -> str:
        if self._state == "pass":
            return text
        self._held += text
        if self._state == "start":
            for block in self._blocks:
                if self._held.startswith(block.start):
                    self._state, self._block = "inside", block
                    break
            else:
                if any(block.start.startswith(self._held) for block in self._blocks):
                    return ""  # could still become a start marker: keep waiting
                return self._release()
        if self._state == "inside" and self._block is not None:
            end = self._held.find(self._block.end, len(self._block.start))
            if end < 0:
                return ""
            rest = self._held[end + len(self._block.end) :]
            self._held = ""
            self._state = "pass"
            return rest
        return ""

    def finish(self) -> str:
        """Text still held at the end of the answer (sent unchanged)."""
        return self._release()

    def _release(self) -> str:
        text, self._held = self._held, ""
        self._state = "pass"
        return text


def strip_leading_block(text: str, blocks: Sequence[TextBlock]) -> str:
    """Non-streaming form: `text` without a leading block (if complete)."""
    stripper = LeadingBlockStripper(blocks)
    return stripper.feed(text) + stripper.finish()


def strip_reply(payload: dict[str, Any], blocks: Sequence[TextBlock]) -> dict[str, Any]:
    """Apply the filter to each choice's `message.content` of a non-streaming reply."""
    if not blocks:
        return payload
    for choice in payload.get("choices") or []:
        message = choice.get("message") if isinstance(choice, dict) else None
        if isinstance(message, dict) and isinstance(message.get("content"), str):
            message["content"] = strip_leading_block(message["content"], blocks)
    return payload


class StreamFilter:
    """Applies `LeadingBlockStripper` to a server-sent-event stream, line by line."""

    def __init__(self, blocks: Sequence[TextBlock]) -> None:
        self._blocks = tuple(blocks)
        self._choices: dict[int, LeadingBlockStripper] = {}
        self._template: dict[str, Any] | None = None

    def _stripper(self, index: int) -> LeadingBlockStripper:
        if index not in self._choices:
            self._choices[index] = LeadingBlockStripper(self._blocks)
        return self._choices[index]

    def process(self, line: str) -> list[str]:
        """Return the line(s) to send in place of `line` (each ending in '\\n')."""
        if not self._blocks or not line.startswith(_DATA):
            return [line]
        data = line[len(_DATA) :].strip()
        if data == "[DONE]":
            return [*self._flush_all(), line]
        try:
            chunk = json.loads(data)
        except ValueError:
            return [line]
        choices = chunk.get("choices") if isinstance(chunk, dict) else None
        if not isinstance(choices, list):
            return [line]
        if self._template is None:
            self._template = {
                k: chunk[k] for k in ("id", "object", "created", "model") if k in chunk
            }

        changed = False
        for choice in choices:
            if not isinstance(choice, dict) or not isinstance(choice.get("index"), int):
                continue
            stripper = self._stripper(choice["index"])
            delta = choice.get("delta")
            if not isinstance(delta, dict):
                continue
            content = delta.get("content")
            if isinstance(content, str) and not stripper.done:
                out = stripper.feed(content)
                if choice.get("finish_reason") is not None:
                    out += stripper.finish()
                if out != content:
                    changed = True
                    if out:
                        delta["content"] = out
                    else:
                        del delta["content"]
            elif choice.get("finish_reason") is not None or delta.get("tool_calls"):
                # The answer text has ended (or turned into a tool call):
                # anything held is sent now, ahead of this chunk.
                held = stripper.finish()
                if held:
                    changed = True
                    delta["content"] = held + (content if isinstance(content, str) else "")
        if not changed:
            return [line]
        return [f"data: {json.dumps(chunk, ensure_ascii=False, separators=(',', ':'))}\n"]

    def _flush_all(self) -> list[str]:
        """Chunks for text still held when the stream ends (normally none)."""
        lines = []
        for index, stripper in sorted(self._choices.items()):
            held = stripper.finish()
            if held:
                chunk = {
                    **(self._template or {}),
                    "choices": [
                        {"index": index, "delta": {"content": held}, "finish_reason": None}
                    ],
                }
                text = json.dumps(chunk, ensure_ascii=False, separators=(",", ":"))
                lines += [f"data: {text}\n", "\n"]
        return lines

    def finish(self) -> list[str]:
        """Lines for held text when the stream ends without `[DONE]`."""
        return self._flush_all()
