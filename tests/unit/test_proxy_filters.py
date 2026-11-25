"""Tests for removing a leading thinking block from local answers (proxy/filters.py)."""

from __future__ import annotations

import json
import random
from typing import Any

import pytest

from scopecraft.config.models import LocalConfig, TextBlock
from scopecraft.proxy.filters import (
    LeadingBlockStripper,
    StreamFilter,
    strip_leading_block,
    strip_reply,
)

GEMMA = LocalConfig().strip_leading_blocks
OTHER = [TextBlock(start="<think>", end="</think>")]

# The content pieces Gemma 4 streamed after a tool result (user-run, 2026-11-25).
GEMMA_PIECES = [
    "<|channel>",
    "thought",
    "\n",
    "<channel|>",
    "To",
    " call",
    " a",
    " Script",
    " Include",
]
ANSWER = "To call a Script Include"


def _feed_all(pieces: list[str], blocks: list[TextBlock]) -> str:
    stripper = LeadingBlockStripper(blocks)
    return "".join(stripper.feed(p) for p in pieces) + stripper.finish()


def test_default_config_targets_gemma_markers() -> None:
    assert [(b.start, b.end) for b in GEMMA] == [("<|channel>", "<channel|>")]


def test_real_gemma_sequence_is_cleaned() -> None:
    assert _feed_all(GEMMA_PIECES, GEMMA) == ANSWER


def test_answer_without_a_block_is_unchanged() -> None:
    pieces = ["To", " call", " a", " Script", " Include"]
    stripper = LeadingBlockStripper(GEMMA)
    # The first piece cannot start a marker, so it is sent at once.
    assert stripper.feed("To") == "To"
    assert stripper.done
    assert _feed_all(pieces, GEMMA) == ANSWER


def test_text_that_only_looks_like_a_marker_start_is_released() -> None:
    stripper = LeadingBlockStripper(GEMMA)
    assert stripper.feed("<") == ""
    assert stripper.feed("|") == ""
    assert stripper.feed("x") == "<|x"
    assert stripper.feed(" rest") == " rest"


def test_marker_later_in_the_answer_is_kept() -> None:
    text = "Use the tag <|channel>thought<channel|> literally"
    assert strip_leading_block(text, GEMMA) == text


def test_block_without_end_marker_is_sent_unchanged() -> None:
    pieces = ["<|channel>", "thought", " and the whole answer"]
    assert _feed_all(pieces, GEMMA) == "".join(pieces)


def test_block_with_thoughts_is_removed() -> None:
    text = "<|channel>thought\nThe user wants GlideAjax.<channel|>Answer"
    assert strip_leading_block(text, GEMMA) == "Answer"


def test_only_one_leading_block_is_removed() -> None:
    text = "<|channel>a<channel|><|channel>b<channel|>Answer"
    assert strip_leading_block(text, GEMMA) == "<|channel>b<channel|>Answer"


def test_several_block_kinds() -> None:
    blocks = [*GEMMA, *OTHER]
    assert strip_leading_block("<think>hmm</think>Hi", blocks) == "Hi"
    assert strip_leading_block("<|channel>x<channel|>Hi", blocks) == "Hi"


def test_no_blocks_configured_changes_nothing() -> None:
    text = "<|channel>thought<channel|>Hi"
    assert strip_leading_block(text, []) == text


ALPHABET = ["<", "|", "c", "h", "a", "n", "e", "l", ">", "t", "o", "u", "g", "\n", " ", "x", "{"]


@pytest.mark.parametrize("seed", range(200))
def test_random_chunking_matches_unchunked(seed: int) -> None:
    rng = random.Random(seed)
    body = "".join(rng.choice(ALPHABET) for _ in range(rng.randint(0, 40)))
    prefix = rng.choice(["", "<|channel>thought\n<channel|>", "<|channel>", "<|chan", "<channel|>"])
    text = prefix + body
    expected = strip_leading_block(text, GEMMA)
    cuts = sorted(rng.sample(range(1, len(text)), min(len(text) - 1, rng.randint(0, 8))))
    pieces = [text[a:b] for a, b in zip([0, *cuts], [*cuts, len(text)], strict=True)]
    assert _feed_all(pieces, GEMMA) == expected
    # Nothing is ever lost or invented: the result is the text minus at most a block.
    assert text.endswith(expected)


# --- non-streaming replies ------------------------------------------------------------


def test_strip_reply_cleans_message_content_only() -> None:
    payload: dict[str, Any] = {
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": "<|channel>thought\n<channel|>Hello",
                    "reasoning_content": "<|channel>kept<channel|>",
                },
            },
            {"index": 1, "message": {"role": "assistant", "content": None, "tool_calls": []}},
        ]
    }
    out = strip_reply(payload, GEMMA)
    assert out["choices"][0]["message"]["content"] == "Hello"
    assert out["choices"][0]["message"]["reasoning_content"] == "<|channel>kept<channel|>"
    assert out["choices"][1]["message"]["content"] is None


@pytest.mark.parametrize("payload", [{}, {"choices": None}, {"choices": ["x", 3]}])
def test_strip_reply_ignores_odd_shapes(payload: dict[str, Any]) -> None:
    assert strip_reply(payload, GEMMA) == payload


# --- streams --------------------------------------------------------------------------


def _chunk(delta: dict[str, Any], finish: str | None = None, index: int = 0) -> str:
    chunk = {
        "id": "chatcmpl-1",
        "object": "chat.completion.chunk",
        "created": 1795595146,
        "model": "gemma-4-26b-a4b-it-qat-mlx",
        "choices": [{"index": index, "delta": delta, "logprobs": None, "finish_reason": finish}],
    }
    return f"data: {json.dumps(chunk)}\n"


def _sse(lines: list[str]) -> list[str]:
    """Lines as LocalStream yields them: each event followed by a blank line."""
    out: list[str] = []
    for line in lines:
        out += [line, "\n"]
    return out


def _run(lines: list[str], blocks: list[TextBlock] = GEMMA) -> list[str]:
    stream = StreamFilter(blocks)
    out: list[str] = []
    for line in lines:
        out += stream.process(line)
    return out + stream.finish()


def _content(lines: list[str]) -> str:
    text = ""
    for line in lines:
        if line.startswith("data: {"):
            for choice in json.loads(line[6:])["choices"]:
                text += choice["delta"].get("content") or ""
    return text


def _gemma_stream() -> list[str]:
    first = {"role": "assistant", "content": GEMMA_PIECES[0]}
    chunks = [_chunk(first)] + [_chunk({"content": p}) for p in GEMMA_PIECES[1:]]
    return _sse([*chunks, _chunk({}, finish="stop"), "data: [DONE]\n"])


def test_stream_real_gemma_sequence() -> None:
    out = _run(_gemma_stream())
    assert _content(out) == ANSWER
    first = json.loads(out[0][6:])
    assert first["choices"][0]["delta"] == {"role": "assistant"}  # role kept, marker gone
    assert first["id"] == "chatcmpl-1"
    assert out[-2:] == ["data: [DONE]\n", "\n"]


def test_stream_without_markers_is_passed_on_unchanged() -> None:
    lines = _sse(
        [
            _chunk({"role": "assistant", "content": "Hel"}),
            _chunk({"content": "lo <|channel>"}),
            _chunk({}, finish="stop"),
            "data: [DONE]\n",
        ]
    )
    assert _run(lines) == lines


def test_stream_tool_calls_pass_through_unchanged() -> None:
    call = {"index": 0, "id": "745239021", "type": "function"}
    call["function"] = {"name": "search_vault", "arguments": ""}
    lines = _sse(
        [
            _chunk({"role": "assistant", "tool_calls": [call]}),
            _chunk({"tool_calls": [{"index": 0, "function": {"arguments": '{"query":"x"}'}}]}),
            _chunk({}, finish="tool_calls"),
            "data: [DONE]\n",
        ]
    )
    assert _run(lines) == lines


def test_stream_held_text_is_flushed_when_the_answer_ends() -> None:
    lines = _sse([_chunk({"role": "assistant", "content": "<|"}), _chunk({}, finish="stop")])
    out = _run([*lines, "data: [DONE]\n"])
    assert _content(out) == "<|"
    assert json.loads(out[2][6:])["choices"][0]["finish_reason"] == "stop"


def test_stream_unfinished_block_is_flushed_before_done() -> None:
    lines = _sse([_chunk({"content": "<|channel>"}), _chunk({"content": "never closed"})])
    out = _run([*lines, "data: [DONE]\n"])
    assert _content(out) == "<|channel>never closed"
    assert out[-1] == "data: [DONE]\n"


def test_stream_unfinished_block_is_flushed_when_the_stream_breaks() -> None:
    out = _run(_sse([_chunk({"content": "<|channel>"}), _chunk({"content": "partial"})]))
    assert _content(out) == "<|channel>partial"


def test_stream_choices_are_filtered_separately() -> None:
    lines = _sse(
        [
            _chunk({"content": "<|channel>t<channel|>A"}, index=0),
            _chunk({"content": "B"}, index=1),
            "data: [DONE]\n",
        ]
    )
    out = _run(lines)
    assert [json.loads(line[6:])["choices"][0]["delta"].get("content") for line in out[:3:2]] == [
        "A",
        "B",
    ]


@pytest.mark.parametrize("line", [": keep-alive\n", "\n", "data: not json\n", "event: x\n"])
def test_other_lines_pass_through(line: str) -> None:
    assert StreamFilter(GEMMA).process(line) == [line]


@pytest.mark.parametrize("seed", range(100))
def test_stream_random_chunking_matches_unchunked(seed: int) -> None:
    rng = random.Random(seed)
    text = rng.choice(["<|channel>thought\n<channel|>", "", "<|chan"]) + "".join(
        rng.choice(ALPHABET) for _ in range(rng.randint(1, 30))
    )
    cuts = sorted(rng.sample(range(1, len(text)), min(len(text) - 1, rng.randint(0, 6))))
    pieces = [text[a:b] for a, b in zip([0, *cuts], [*cuts, len(text)], strict=True)]
    lines = _sse([_chunk({"content": p}) for p in pieces] + [_chunk({}, finish="stop")])
    out = _run([*lines, "data: [DONE]\n"])
    assert _content(out) == strip_leading_block(text, GEMMA)
