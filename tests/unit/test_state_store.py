"""Tests for the append-only project state store (guide 7.7)."""

from __future__ import annotations

import inspect
import json
import random
import stat
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scopecraft.state import store as st
from scopecraft.state.store import NewEntry, StateError, StateStore, validate_new

FAKE_GSK_KEY = "gsk_FAKE00000000000000000000000000000000000000000000000000"


def _clock() -> Callable[[], datetime]:
    moments = iter(
        datetime(2026, 11, 28, 10, 0, tzinfo=UTC) + timedelta(minutes=i) for i in range(10_000)
    )
    return lambda: next(moments)


def _store(tmp_path: Path) -> StateStore:
    return StateStore(tmp_path / ".scopecraft" / "state.json", clock=_clock())


def _raw(**over: object) -> str:
    entry: dict[str, object] = {
        "id": "e-0001",
        "timestamp": "2026-11-28T10:00:00Z",
        "type": "decision",
        "summary": "x",
    }
    entry.update(over)
    return json.dumps([entry])


def _new(summary: str = "Use x_acme_widget_order for orders", **extra: object) -> NewEntry:
    return validate_new({"type": "decision", "summary": summary, **extra})


def test_public_api_is_read_and_append_only() -> None:
    public = {name for name, _ in inspect.getmembers(StateStore) if not name.startswith("_")}
    assert public == {"append", "create", "read", "path"}
    # No module-level helper that writes an arbitrary list of entries either.
    writers = {
        n
        for n in dir(st)
        if any(w in n.lower() for w in ("edit", "delete", "remove", "update", "replace"))
    }
    assert writers == set()


def test_entries_are_immutable(tmp_path: Path) -> None:
    store = _store(tmp_path)
    entry = store.append(_new())
    with pytest.raises(Exception):  # noqa: B017 - pydantic frozen model
        entry.summary = "changed"  # type: ignore[misc]


def test_create_then_append_assigns_ids_and_timestamps(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert store.create() is True
    assert store.create() is False
    assert store.read() == ()
    first = store.append(
        _new(details="Orders need their own table.", artifacts=["x_acme_widget_order"])
    )
    second = store.append(_new("Revisit order table", supersedes="e-0001", status="done"))
    assert (first.id, first.timestamp) == ("e-0001", "2026-11-28T10:00:00Z")
    assert (second.id, second.supersedes, second.status) == ("e-0002", "e-0001", "done")
    assert store.read() == (first, second)
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600


def test_missing_file_reads_empty_and_append_creates_it(tmp_path: Path) -> None:
    store = _store(tmp_path)
    assert store.read() == ()
    store.append(_new())
    assert len(store.read()) == 1


def test_earlier_entries_stay_byte_identical(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.append(_new('quotes " and [brackets] {braces}'))
    store.append(_new("second", details="line one\nline two"))
    before = json.loads(store.path.read_text())
    store.append(_new("third"))
    after = json.loads(store.path.read_text())
    assert after[:2] == before
    assert store.path.read_bytes() == st.serialize(store.read())


@pytest.mark.parametrize(
    ("content", "fragment"),
    [
        ("{not json", "not valid JSON"),
        ('{"entries": []}', "JSON list"),
        ("[1]", "not an object"),
        (
            _raw(id="e-0002"),
            "expected e-0001",
        ),
        (
            _raw(timestamp="yesterday"),
            "timestamp",
        ),
        (
            _raw(type="idea"),
            "type",
        ),
        (
            _raw(artifacts="abc"),
            "artifacts",
        ),
        (
            _raw(supersedes="e-0001"),
            "not earlier",
        ),
        (
            _raw(extra=1),
            "extra",
        ),
    ],
)
def test_broken_file_is_an_error_and_never_overwritten(
    tmp_path: Path, content: str, fragment: str
) -> None:
    store = _store(tmp_path)
    store.path.parent.mkdir(parents=True)
    store.path.write_text(content)
    with pytest.raises(StateError, match=fragment):
        store.append(_new())
    with pytest.raises(StateError):
        store.read()
    assert store.path.read_text() == content


def test_supersedes_must_name_an_existing_entry(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.append(_new())
    with pytest.raises(StateError, match="no such entry"):
        store.append(_new(supersedes="e-0005"))
    with pytest.raises(StateError, match="entry id"):
        validate_new({"type": "decision", "summary": "x", "supersedes": "first"})
    assert len(store.read()) == 1


@pytest.mark.parametrize(
    "data",
    [
        {"type": "idea", "summary": "x"},
        {"type": "decision", "summary": "   "},
        {"type": "decision", "summary": "x" * (st.MAX_SUMMARY_CHARS + 1)},
        {"type": "decision", "summary": "x", "details": "d" * (st.MAX_DETAILS_CHARS + 1)},
        {"type": "decision", "summary": "x", "status": "closed"},
        {"type": "decision", "summary": "x", "artifacts": ["a", "a"]},
        {"type": "decision", "summary": "x", "artifacts": [" "]},
        {
            "type": "decision",
            "summary": "x",
            "artifacts": [f"a{i}" for i in range(st.MAX_ARTIFACTS + 1)],
        },
        {"type": "decision", "summary": "x", "unknown": 1},
        {"type": "decision", "summary": "x", "id": "e-0009"},
    ],
)
def test_invalid_new_entries_are_rejected(data: dict[str, object]) -> None:
    with pytest.raises(StateError, match="invalid state entry"):
        validate_new(data)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("summary", f"Key is {FAKE_GSK_KEY}"),
        ("details", 'password = "FAKE-p@ss-001"'),
        ("details", "-----BEGIN RSA PRIVATE KEY-----\nFAKEKEY0000\n"),
        ("artifacts", ["Bearer FAKE.TOKEN.VALUE0000000000"]),
    ],
)
def test_secrets_are_rejected_without_echoing_them(
    tmp_path: Path, field: str, value: object
) -> None:
    data: dict[str, object] = {
        "type": "issue",
        "summary": "Credential found in widget script",
        field: value,
    }
    with pytest.raises(StateError) as info:
        validate_new(data)
    message = str(info.value)
    assert "secret" in message
    for fragment in ("FAKE0000", "FAKE-p@ss", "FAKEKEY", "FAKE.TOKEN"):
        assert fragment not in message
    assert not _store(tmp_path).path.exists()


def test_secret_in_a_hand_edited_file_blocks_append(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.append(_new())
    data = json.loads(store.path.read_text())
    data[0]["details"] = f"key {FAKE_GSK_KEY}"
    store.path.write_text(json.dumps(data))
    with pytest.raises(StateError) as info:
        store.append(_new("next"))
    assert FAKE_GSK_KEY not in str(info.value)


def test_concurrent_appends_lose_nothing(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    errors: list[Exception] = []

    def worker(n: int) -> None:
        store = StateStore(path)
        try:
            for i in range(10):
                store.append(_new(f"worker {n} entry {i}"))
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    entries = StateStore(path).read()
    assert [e.id for e in entries] == [st.entry_id(i) for i in range(1, 41)]
    assert len({e.summary for e in entries}) == 40


def test_lock_timeout_is_a_clear_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(st, "LOCK_TIMEOUT_SECONDS", 0.1)
    store = _store(tmp_path)
    holder = StateStore(store.path)
    # Simulate another command holding the lock.
    with holder._locked(), pytest.raises(StateError, match="locked by another command"):
        store.append(_new())


def test_seeded_random_text_round_trips(tmp_path: Path) -> None:
    rng = random.Random(7)
    alphabet = "ab xyz\"'[]{}()<>\\/\n\t#|*_`~$%&!?:;,.éü漢🙂‮\u0000\u0007"
    store = _store(tmp_path)
    written = []
    for _ in range(60):
        summary = "s" + "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 80)))
        details = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 300)))
        try:
            new = validate_new({"type": "change", "summary": summary, "details": details})
        except StateError:
            continue  # a random string may look like a secret; that is fine
        written.append(store.append(new))
    assert len(written) > 40
    assert StateStore(store.path).read() == tuple(written)
