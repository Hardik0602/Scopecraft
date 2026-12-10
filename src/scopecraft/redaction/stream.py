"""Streaming-safe restore: put originals back when a placeholder is split across chunks.

A streamed cloud reply can cut a placeholder anywhere (`<TAB` then `LE_1>`).
`FieldRestorer` holds back the shortest tail that could still become a placeholder,
emits everything before it with placeholders restored, and flushes the tail at the
end. `ChunkRestorer` applies one `FieldRestorer` per streamed field of an OpenAI
chat-completion chunk: each choice's `delta.content`, and each tool call's
`function.name` and `function.arguments` (the latter JSON-escaped).

Joining the restored output of any chunking gives exactly the restore of the
joined input (tested with random chunk boundaries).
"""

from __future__ import annotations

import re
from typing import Any

from scopecraft.redaction.engine import restore_text
from scopecraft.redaction.mapping import (
    ESCAPED_CLOSE,
    ESCAPED_OPEN,
    MAX_PLACEHOLDER_LEN,
    PLACEHOLDER_CLOSE,
    PLACEHOLDER_OPEN,
    RedactionMap,
)

#: Text fields of a streamed delta that may carry placeholders back to the agent.
_TEXT_DELTA_FIELDS = ("content", "refusal", "reasoning", "reasoning_content")
_ENVELOPE_KEYS = ("id", "object", "created", "model", "system_fingerprint")
_BODY_PREFIX_RE = re.compile(r"[A-Z]{0,10}(?:_[0-9]{0,9})?")


def _could_become_placeholder(
    tail: str, open_marker: str = PLACEHOLDER_OPEN, close_marker: str = PLACEHOLDER_CLOSE
) -> bool:
    """True when `tail` is a proper prefix of some placeholder with these markers.

    Markers are compared ignoring case, so escaped markers (`\\u003c` / `\\u003C`)
    match either hex case; the kind and number must be upper case and digits.
    """
    if len(tail) < len(open_marker):
        return open_marker.lower().startswith(tail.lower())
    if tail[: len(open_marker)].lower() != open_marker.lower():
        return False
    rest = tail[len(open_marker) :]
    match = _BODY_PREFIX_RE.match(rest)
    if match is None:
        return False
    closing = rest[match.end() :]
    if not closing:
        return True
    # Part of the closing marker may already be here (only for multi-character markers),
    # and only after "_<digits>".
    has_number = re.search(r"_[0-9]+$", match.group(0)) is not None
    closing, close_marker = closing.lower(), close_marker.lower()
    return has_number and closing != close_marker and close_marker.startswith(closing)


def _held_tail_length(text: str, markers: tuple[tuple[str, str], ...]) -> int:
    """Length of the longest suffix of `text` that could still become a placeholder."""
    for length in range(min(len(text), MAX_PLACEHOLDER_LEN - 1), 0, -1):
        tail = text[-length:]
        if any(_could_become_placeholder(tail, o, c) for o, c in markers):
            return length
    return 0


_PLAIN_MARKERS = ((PLACEHOLDER_OPEN, PLACEHOLDER_CLOSE),)
# Tool-call arguments are JSON text, where a model may escape the markers.
_JSON_MARKERS = (*_PLAIN_MARKERS, (ESCAPED_OPEN, ESCAPED_CLOSE))


class FieldRestorer:
    """Restores one streamed text field."""

    def __init__(
        self, mapping: RedactionMap, *, json_escape: bool = False, unknown: list[str]
    ) -> None:
        self._mapping = mapping
        self._json_escape = json_escape
        self._unknown = unknown
        self._pending = ""

    def feed(self, fragment: str) -> str:
        """Add a fragment; return the text that is safe to emit now (may be empty)."""
        text = self._pending + fragment
        held = _held_tail_length(text, _JSON_MARKERS if self._json_escape else _PLAIN_MARKERS)
        if held and self._json_escape:
            # Keep the backslashes just before a held tail with it: whether `\u003c`
            # is an escape depends on how many backslashes precede it.
            while held < len(text) and text[-held - 1] == "\\":
                held += 1
        ready, self._pending = (text[:-held], text[-held:]) if held else (text, "")
        return self._restore(ready)

    def flush(self) -> str:
        """Return whatever is still held back (the stream ended)."""
        text, self._pending = self._pending, ""
        return self._restore(text)

    @property
    def pending(self) -> bool:
        return bool(self._pending)

    def _restore(self, text: str) -> str:
        if not text:
            return text
        return restore_text(
            text, self._mapping, json_escape=self._json_escape, unknown=self._unknown
        )


class ChunkRestorer:
    """Restores the chunks of one streamed chat completion, in order.

    Call `restore(chunk)` for each parsed `data:` object and `flush()` once at the
    end; `flush()` returns chunks carrying any text still held back. A choice's
    held text is also released into the chunk that carries its `finish_reason`,
    so it arrives before the stream says it is done.
    """

    def __init__(self, mapping: RedactionMap) -> None:
        self._mapping = mapping
        self.unknown: list[str] = []
        self._fields: dict[tuple[Any, ...], FieldRestorer] = {}
        # id, model, created, ... of the last chunk, copied onto chunks flush() makes,
        # because some clients reject chunks without them.
        self._envelope: dict[str, Any] = {}

    def _field(self, key: tuple[Any, ...], *, json_escape: bool = False) -> FieldRestorer:
        if key not in self._fields:
            self._fields[key] = FieldRestorer(
                self._mapping, json_escape=json_escape, unknown=self.unknown
            )
        return self._fields[key]

    def restore(self, chunk: dict[str, Any]) -> dict[str, Any]:
        self._envelope.update({k: chunk[k] for k in _ENVELOPE_KEYS if k in chunk})
        choices = chunk.get("choices")
        if not isinstance(choices, list):
            return chunk
        for position, choice in enumerate(choices):
            if not isinstance(choice, dict):
                continue
            index = choice.get("index", position)
            delta = choice.get("delta")
            if isinstance(delta, dict):
                self._restore_delta(index, delta)
            if choice.get("finish_reason") is not None:
                if not isinstance(delta, dict):
                    delta = choice["delta"] = {}
                self._release(index, delta)
        return chunk

    def _restore_delta(self, index: Any, delta: dict[str, Any]) -> None:
        for name in _TEXT_DELTA_FIELDS:
            if isinstance(delta.get(name), str):
                delta[name] = self._field((index, name)).feed(delta[name])
        for position, call in enumerate(delta.get("tool_calls") or []):
            if not isinstance(call, dict) or not isinstance(call.get("function"), dict):
                continue
            call_index = call.get("index", position)
            function = call["function"]
            for name in ("name", "arguments"):
                if isinstance(function.get(name), str):
                    restorer = self._field(
                        (index, "tool", call_index, name), json_escape=name == "arguments"
                    )
                    function[name] = restorer.feed(function[name])

    def _release(self, index: Any, delta: dict[str, Any]) -> None:
        """Move held text of choice `index` into `delta`."""
        for key, restorer in self._fields.items():
            if key[0] != index or not restorer.pending:
                continue
            text = restorer.flush()
            if key[1] in _TEXT_DELTA_FIELDS:
                delta[key[1]] = (delta.get(key[1]) or "") + text
            else:
                _, _, call_index, name = key
                calls = delta.setdefault("tool_calls", [])
                calls.append({"index": call_index, "function": {name: text}})

    def flush(self) -> list[dict[str, Any]]:
        """Chunks with any text still held back, one per choice (empty if none)."""
        out: list[dict[str, Any]] = []
        indexes = sorted({key[0] for key, r in self._fields.items() if r.pending}, key=str)
        for index in indexes:
            delta: dict[str, Any] = {}
            self._release(index, delta)
            out.append(
                {
                    **self._envelope,
                    "choices": [{"index": index, "delta": delta, "finish_reason": None}],
                }
            )
        return out
