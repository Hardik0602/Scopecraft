"""Seeded-leak test (M5 acceptance): zero seeded names, hosts or fake secrets reach the
outbound payload, wherever a corpus file appears in the request, and restore is exact.

Corpus: tests/fixtures/leak_corpus/ (synthetic only), seeds in seeds.yaml.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from redaction_fixture import make_project
from scopecraft.redaction.engine import redact_for_cloud, restore_text, restore_value

CORPUS = Path(__file__).resolve().parents[1] / "fixtures" / "leak_corpus"
SEEDS: dict[str, dict[str, list[str]]] = json.loads((CORPUS / "seeds.yaml").read_text())["files"]
TERM_WORDS = ["acme", "globex", "initech", "bluebird"]


def _request(text: str) -> dict[str, Any]:
    """The file's text in every place a request can carry it."""
    return {
        "model": "scopecraft",
        "messages": [
            {"role": "system", "content": f"Project notes:\n{text}"},
            {"role": "user", "content": text},
            {
                "role": "assistant",
                "content": text,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "write", "arguments": json.dumps({"content": text})},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": text},
            {"role": "user", "content": [{"type": "text", "text": f"Attached file:\n{text}"}]},
        ],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "write",
                    "description": text,
                    "parameters": {"type": "object", "properties": {}},
                },
            }
        ],
    }


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in (k, *_strings(v))]
    if isinstance(value, list):
        return [s for item in value for s in _strings(item)]
    return []


def test_corpus_and_seeds_match() -> None:
    files = {p.name for p in CORPUS.iterdir() if p.name != "seeds.yaml"}
    assert files == set(SEEDS)
    for name, seeds in SEEDS.items():
        text = (CORPUS / name).read_text()
        for seed in seeds["identifiers"] + seeds["terms"] + seeds["secrets"] + seeds["must_keep"]:
            assert seed in text, (name, seed)


@pytest.mark.parametrize("name", sorted(SEEDS))
def test_zero_leaks_and_exact_round_trip(tmp_path: Path, name: str) -> None:
    original = (CORPUS / name).read_text()
    seeds = SEEDS[name]
    body = _request(original)
    result = redact_for_cloud(body, make_project(tmp_path))

    # Zero leaks: in the wire form and in every decoded string.
    outbound = [json.dumps(result.payload, ensure_ascii=False), *_strings(result.payload)]
    leaked = sorted(
        {
            seed
            for seed in seeds["identifiers"] + seeds["terms"] + seeds["secrets"] + TERM_WORDS
            for text in outbound
            if seed.lower() in text.lower()
        }
    )
    assert leaked == []

    # Out-of-the-box names survive in the user message.
    redacted_user = result.payload["messages"][1]["content"]
    lost = [k for k in seeds["must_keep"] if original.count(k) != redacted_user.count(k)]
    assert lost == []

    # Exact round trip for every string, and for the tool-call arguments as JSON.
    unknown: list[str] = []
    restored = restore_value(result.payload, result.mapping, unknown)
    assert unknown == []
    # Everything comes back except `model`, which the proxy sets for the cloud (M6).
    assert restored == {k: v for k, v in body.items() if k != "model"}
    assert restore_text(redacted_user, result.mapping) == original

    # Secrets never reach the map file.
    assert result.mapping is not None
    map_file = make_project(tmp_path).redaction_map
    assert map_file is not None
    saved = map_file.read_text()
    assert not [s for s in seeds["secrets"] if s in saved]


def test_whole_corpus_in_one_request_shares_placeholders(tmp_path: Path) -> None:
    effective = make_project(tmp_path)
    texts = [(CORPUS / name).read_text() for name in sorted(SEEDS)]
    body = {"messages": [{"role": "user", "content": t} for t in texts]}
    first = redact_for_cloud(body, effective)
    second = redact_for_cloud(body, effective)
    assert first.payload == second.payload  # deterministic per project
    joined = json.dumps(first.payload).lower()
    every_seed = {
        s
        for seeds in SEEDS.values()
        for s in seeds["identifiers"] + seeds["terms"] + seeds["secrets"]
    }
    assert [s for s in every_seed if s.lower() in joined] == []
    assert first.counts["SECRET"] >= 10
