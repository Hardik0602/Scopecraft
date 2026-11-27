"""Streaming restore across chunk boundaries (guide 7.6, section 10 fuzz tests).

Random tests use a fixed seed (standard library `random`), so failures repeat.
"""

from __future__ import annotations

import itertools
import json
import random
from typing import Any

import pytest

from scopecraft.redaction.engine import restore_text
from scopecraft.redaction.mapping import RedactionMap
from scopecraft.redaction.stream import ChunkRestorer, FieldRestorer, _could_become_placeholder

SEED = 20261125


def _mapping() -> RedactionMap:
    m = RedactionMap()
    m.placeholder_for("TABLE", "x_acme_widget_order")
    m.placeholder_for("FIELD", "u_acme_priority")
    m.placeholder_for("SECRET", 'FAKE"p@ss\\001')
    for n in range(2, 13):
        m.placeholder_for("TERM", f"AcmeTerm{n}")
    return m


def _stream(text: str, cuts: list[int], mapping: RedactionMap, *, json_escape: bool = False) -> str:
    restorer = FieldRestorer(mapping, json_escape=json_escape, unknown=[])
    out, last = [], 0
    for cut in [*cuts, len(text)]:
        out.append(restorer.feed(text[last:cut]))
        last = cut
    out.append(restorer.flush())
    return "".join(out)


REPLY = "gr = new GlideRecord('<TABLE_1>'); gr.<FIELD_1> = 1; // <TERM_12> <TABLE_99> a<b <TABLE_"


def test_every_single_split_point() -> None:
    mapping = _mapping()
    expected = restore_text(REPLY, mapping)
    assert "x_acme_widget_order" in expected and "[unknown: TABLE_99]" in expected
    for cut in range(len(REPLY) + 1):
        assert _stream(REPLY, [cut], mapping) == expected, cut


def test_one_character_at_a_time() -> None:
    mapping = _mapping()
    assert _stream(REPLY, list(range(1, len(REPLY))), mapping) == restore_text(REPLY, mapping)


def test_random_chunking_matches_unchunked() -> None:
    rng = random.Random(SEED)
    mapping = _mapping()
    pieces = [
        "<TABLE_1>",
        "<FIELD_1>",
        "<TERM_12>",
        "<SECRET_1>",
        "<TABLE_99>",
        "<",
        ">",
        "_",
        "TABLE",
        "1",
        " ",
        "x",
        "<TAB",
        "LE_1",
        "\n",
        "<<",
        "<TERM_1",
        "2>",
    ]
    for _ in range(500):
        text = "".join(rng.choice(pieces) for _ in range(rng.randint(0, 30)))
        cuts = sorted(rng.sample(range(len(text) + 1), k=min(len(text), rng.randint(0, 8))))
        assert _stream(text, cuts, mapping) == restore_text(text, mapping), (text, cuts)


def test_random_placeholder_like_strings_never_break_restore() -> None:
    rng = random.Random(SEED + 1)
    mapping = _mapping()
    alphabet = "<>_TABLEFIELDSCRT0123456789 xa"
    for _ in range(500):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 40)))
        unknown: list[str] = []
        restored = restore_text(text, mapping, unknown=unknown)
        # Only known placeholders change; unknown placeholder-like text stays as it is.
        known = [p for p in ("<TABLE_1>", "<FIELD_1>", "<SECRET_1>") if p in text]
        assert all(p not in restored for p in known)
        assert all(f"[unknown: {p[1:-1]}]" in restored for p in unknown)
        if not known and not unknown:
            assert restored == text
        cuts = sorted(rng.sample(range(len(text) + 1), k=min(len(text), 5)))
        assert _stream(text, cuts, mapping) == restored


def test_json_escaped_restore_in_arguments() -> None:
    mapping = _mapping()
    arguments = json.dumps({"value": "<SECRET_1>", "table": "<TABLE_1>"})
    for cut in range(len(arguments) + 1):
        out = _stream(arguments, [cut], mapping, json_escape=True)
        assert json.loads(out) == {"value": 'FAKE"p@ss\\001', "table": "x_acme_widget_order"}


def test_held_tail_rules() -> None:
    assert _could_become_placeholder("<")
    assert _could_become_placeholder("<TAB")
    assert _could_become_placeholder("<TABLE_")
    assert _could_become_placeholder("<TABLE_12")
    assert not _could_become_placeholder("<TABLE_1>")
    assert not _could_become_placeholder("<table")
    assert not _could_become_placeholder("< ")
    assert not _could_become_placeholder("x")


def test_held_text_is_bounded() -> None:
    restorer = FieldRestorer(_mapping(), unknown=[])
    assert restorer.feed("abc <TABLE_") == "abc "
    assert restorer.feed("1> done") == "x_acme_widget_order done"
    assert restorer.feed("<") == ""
    assert restorer.feed("not a placeholder") == "<not a placeholder"


# --- chunk-level restore ------------------------------------------------------------


def _chunk(delta: dict[str, Any], finish: str | None = None, index: int = 0) -> dict[str, Any]:
    return {"id": "c1", "choices": [{"index": index, "delta": delta, "finish_reason": finish}]}


def _collect(
    chunks: list[dict[str, Any]], mapping: RedactionMap
) -> tuple[str, dict[int, dict[str, str]], list[str]]:
    restorer = ChunkRestorer(mapping)
    out = [restorer.restore(json.loads(json.dumps(c))) for c in chunks] + restorer.flush()
    content = ""
    calls: dict[int, dict[str, str]] = {}
    for chunk in out:
        for choice in chunk["choices"]:
            delta = choice.get("delta") or {}
            content += delta.get("content") or ""
            for call in delta.get("tool_calls") or []:
                slot = calls.setdefault(call["index"], {"name": "", "arguments": ""})
                for key in ("name", "arguments"):
                    slot[key] += call.get("function", {}).get(key) or ""
    return content, calls, restorer.unknown


def test_content_split_across_chunks_with_finish_reason() -> None:
    mapping = _mapping()
    chunks = [
        _chunk({"role": "assistant", "content": "Use <TAB"}),
        _chunk({"content": "LE_1> and <FIE"}),
        _chunk({"content": "LD_1"}),
        _chunk({"content": ">. Also <TABLE_"}, finish="stop"),
    ]
    content, _, unknown = _collect(chunks, mapping)
    assert content == "Use x_acme_widget_order and u_acme_priority. Also <TABLE_"
    assert unknown == []


def test_finish_chunk_releases_held_text_before_the_end() -> None:
    restorer = ChunkRestorer(_mapping())
    restorer.restore(_chunk({"content": "x <TABLE_"}))
    last = restorer.restore(_chunk({}, finish="stop"))
    assert last["choices"][0]["delta"]["content"] == "<TABLE_"
    assert restorer.flush() == []


def test_tool_call_arguments_split_across_chunks() -> None:
    mapping = _mapping()
    arguments = json.dumps({"filePath": "<TABLE_1>.js", "password": "<SECRET_1>"})
    parts = [arguments[i : i + 3] for i in range(0, len(arguments), 3)]
    chunks = [
        _chunk(
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "edit", "arguments": ""},
                    }
                ]
            }
        )
    ] + [_chunk({"tool_calls": [{"index": 0, "function": {"arguments": p}}]}) for p in parts]
    chunks.append(_chunk({}, finish="tool_calls"))
    _, calls, _ = _collect(chunks, mapping)
    assert calls[0]["name"] == "edit"
    assert json.loads(calls[0]["arguments"]) == {
        "filePath": "x_acme_widget_order.js",
        "password": 'FAKE"p@ss\\001',
    }


def test_unknown_placeholders_are_reported_and_defused() -> None:
    content, _, unknown = _collect(
        [_chunk({"content": "see <TABLE_7"}), _chunk({"content": ">"})], _mapping()
    )
    assert content == "see [unknown: TABLE_7]"
    assert unknown == ["<TABLE_7>"]


@pytest.mark.parametrize("chunk", [{"object": "x"}, {"choices": None}, {"choices": ["odd"]}])
def test_chunks_without_deltas_pass_through(chunk: dict[str, Any]) -> None:
    assert ChunkRestorer(_mapping()).restore(dict(chunk)) == chunk


def test_random_chunking_of_a_whole_stream() -> None:
    rng = random.Random(SEED + 2)
    mapping = _mapping()
    text = "Rename <TABLE_1> to <TERM_7>; set <FIELD_1>. Password <SECRET_1>. " * 3
    expected = restore_text(text, mapping)
    for _ in range(200):
        cuts = sorted(rng.sample(range(1, len(text)), k=rng.randint(1, 20)))
        bounds = [0, *cuts, len(text)]
        chunks = [_chunk({"content": text[a:b]}) for a, b in itertools.pairwise(bounds)]
        if rng.random() < 0.5:
            chunks[-1]["choices"][0]["finish_reason"] = "stop"
        content, _, _ = _collect(chunks, mapping)
        assert content == expected
