"""Tests for the mind map graph, the Canvas renderer, the location guard and the writer."""

from __future__ import annotations

import json
import random
import re
import string
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scopecraft.config.loader import effective_config, load_project
from scopecraft.config.models import GlobalConfig
from scopecraft.state.mindmap import canvas
from scopecraft.state.mindmap.base import build_graph, vault_note
from scopecraft.state.mindmap.location import (
    MindmapLocationError,
    check_map_path,
    cloud_sync_reason,
    default_map_path,
    same_vault_as_docs,
)
from scopecraft.state.mindmap.writer import MindmapError, update_mindmap
from scopecraft.state.store import StateEntry, StateStore, entry_id, validate_new

T0 = datetime(2026, 11, 28, 10, 0, tzinfo=UTC)


def _entry(n: int, **fields: Any) -> StateEntry:
    data: dict[str, Any] = {"type": "decision", "summary": f"Decision {n} on x_acme_widget"}
    data.update(fields)
    if isinstance(data.get("artifacts"), list):
        data["artifacts"] = tuple(data["artifacts"])
    return StateEntry.model_validate(
        {**data, "id": entry_id(n), "timestamp": f"2026-11-28T10:{n % 60:02d}:00Z"}
    )


def _entries() -> tuple[StateEntry, ...]:
    return (
        _entry(1, artifacts=["brazil/api-reference/c_GlideAjaxAPI.md", "x_acme_widget_order"]),
        _entry(2, type="issue", summary='Quotes " and [brackets] {x}', status="blocked"),
        _entry(
            3,
            supersedes="e-0001",
            status="done",
            artifacts=["brazil/api-reference/c_GlideAjaxAPI.md"],
        ),
        _entry(4, type="milestone", summary="M1 shipped", details="x" * 2000),
    )


def _canvas(entries: tuple[StateEntry, ...], exists: set[str] | None = None) -> dict[str, Any]:
    note_exists = None if exists is None else exists.__contains__
    data: dict[str, Any] = json.loads(
        canvas.render(build_graph("Acme Widgets", entries, note_exists=note_exists))
    )
    return data


# --- graph ---------------------------------------------------------------------------


def test_graph_shape() -> None:
    graph = build_graph(
        "Acme Widgets",
        _entries(),
        note_exists={"brazil/api-reference/c_GlideAjaxAPI.md"}.__contains__,
    )
    kinds = [n.kind for n in graph.nodes]
    assert kinds.count("project") == 1
    assert [n.key for n in graph.nodes if n.kind == "branch"] == [
        "decision", "change", "issue", "question", "milestone",
    ]  # fmt: skip
    assert kinds.count("entry") == 4
    assert [n.key for n in graph.nodes if n.kind == "file"] == [
        "brazil/api-reference/c_GlideAjaxAPI.md"
    ]
    e1 = next(n for n in graph.nodes if n.key == "e-0001")
    assert e1.superseded_by == "e-0003"
    sup = [e for e in graph.edges if e.label == "supersedes"]
    assert [(e.from_node, e.to_node) for e in sup] == [("entry-e-0003", "entry-e-0001")]
    file_edges = [e for e in graph.edges if e.to_node.startswith("file-")]
    assert [e.from_node for e in file_edges] == ["entry-e-0001", "entry-e-0003"]
    ids = [n.id for n in graph.nodes] + [e.id for e in graph.edges]
    assert len(ids) == len(set(ids))


def test_empty_state_has_project_and_branches() -> None:
    data = _canvas(())
    assert len(data["nodes"]) == 6
    assert all("(0)" in n["text"].replace("\\", "") for n in data["nodes"][1:])


@pytest.mark.parametrize(
    ("artifact", "expected"),
    [
        ("brazil/api-reference/c_GlideAjaxAPI.md", "brazil/api-reference/c_GlideAjaxAPI.md"),
        ("custom\\acme-notes.md", "custom/acme-notes.md"),
        ("x_acme_widget_order", None),
        ("/etc/passwd.md", None),
        ("../outside.md", None),
        ("brazil/../../x.md", None),
        (".obsidian/x.md", None),
        ("C:/x.md", None),
        ("https://acme-dev.service-now.example/x.md", None),
    ],
)
def test_vault_note(artifact: str, expected: str | None) -> None:
    assert vault_note(artifact) == expected


def test_no_doc_links_without_a_note_check() -> None:
    data = _canvas(_entries(), exists=None)
    assert not [n for n in data["nodes"] if n["type"] == "file"]


def test_missing_note_gets_no_file_node() -> None:
    data = _canvas(_entries(), exists=set())
    assert not [n for n in data["nodes"] if n["type"] == "file"]


# --- canvas --------------------------------------------------------------------------


def test_render_is_deterministic() -> None:
    graph = build_graph("Acme Widgets", _entries(), note_exists=lambda _n: True)
    again = build_graph("Acme Widgets", _entries(), note_exists=lambda _n: True)
    assert canvas.render(graph) == canvas.render(again)


def test_canvas_format() -> None:
    data = _canvas(_entries(), exists={"brazil/api-reference/c_GlideAjaxAPI.md"})
    assert set(data) == {"nodes", "edges"}
    ids = {n["id"] for n in data["nodes"]}
    for node in data["nodes"]:
        assert {"id", "type", "x", "y", "width", "height"} <= set(node)
        assert all(isinstance(node[k], int) for k in ("x", "y", "width", "height"))
        if node["type"] == "text":
            assert isinstance(node["text"], str)
        else:
            assert node["type"] == "file"
            assert node["file"] == "brazil/api-reference/c_GlideAjaxAPI.md"
    for edge in data["edges"]:
        assert edge["fromNode"] in ids and edge["toNode"] in ids
    by_id = {n["id"]: n for n in data["nodes"]}
    assert by_id["entry-e-0001"]["color"] == canvas.SUPERSEDED_COLOR
    assert "superseded by e\\-0003" in by_id["entry-e-0001"]["text"]
    assert by_id["entry-e-0002"]["color"] == canvas.STATUS_COLORS["blocked"]


def test_nodes_do_not_overlap() -> None:
    entries = tuple(
        _entry(i, type=("decision", "issue")[i % 2], artifacts=[f"brazil/n{i}.md"])
        for i in range(1, 30)
    )
    data = _canvas(entries, exists={f"brazil/n{i}.md" for i in range(1, 30)})
    boxes = [(n["x"], n["y"], n["x"] + n["width"], n["y"] + n["height"]) for n in data["nodes"]]
    for i, a in enumerate(boxes):
        for b in boxes[i + 1 :]:
            assert a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1], (a, b)


def test_long_text_is_cut() -> None:
    data = _canvas(_entries())
    e4 = next(n for n in data["nodes"] if n["id"] == "entry-e-0004")
    assert "x" * canvas.DETAILS_CHARS not in e4["text"]
    assert "…" in e4["text"]


_UNESCAPED = re.compile(
    r"(?<!\\)(?:\\\\)*[" + re.escape(string.punctuation.replace("\\", "")) + "]"
)


def _state_text(node: dict[str, Any]) -> str:
    """The parts of an entry node that come from state (skip the fixed bold markers)."""
    return "\n".join(
        line for line in node["text"].split("\n\n")[1:] if not line.startswith("**superseded")
    )


@pytest.mark.parametrize(
    "summary",
    [
        "[[brazil/secret note]] and ![[embed.png]]",
        "<script>alert(1)</script> <img src=x onerror=y>",
        "[link](https://globex.example.internal) https://acme-dev.service-now.example",
        "#tag $x^2$ ==mark== %%comment%% ~~strike~~ `code` *em* _em_",
        "> quote\n- list\n1. item\n    indented code\n| a | b |",
    ],
)
def test_markdown_in_state_text_is_shown_literally(summary: str) -> None:
    data = _canvas((_entry(1, summary=summary),))
    node = next(n for n in data["nodes"] if n["id"] == "entry-e-0001")
    text = _state_text(node)
    assert _UNESCAPED.search(text) is None, text
    assert "\n    " not in node["text"]


def test_seeded_fuzz_always_gives_valid_json() -> None:
    rng = random.Random(1234)
    alphabet = string.printable + "éü漢🙂\u202e\u2028\u2029\u0000\u0007\u001b\ufeff"
    for _ in range(40):
        entries = []
        for n in range(1, rng.randint(1, 12)):
            summary = "s" + "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 499)))
            details = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 3000)))
            name = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 200)))
            entries.append(
                _entry(
                    n, summary=summary, details=details, artifacts=[name] if name.strip() else []
                )
            )
        raw = canvas.render(build_graph("Globex Corp", tuple(entries), note_exists=lambda _n: True))
        data = json.loads(raw.decode("utf-8"))
        for node in data["nodes"]:
            text = node.get("text", "")
            assert not any(ch in text for ch in "\u0000\u0007\u001b\u202e\ufeff")


# --- location ------------------------------------------------------------------------


def _config(tmp_path: Path, **mindmap: str) -> GlobalConfig:
    return GlobalConfig.model_validate(
        {
            "docs": {"vaultPath": str(tmp_path / "vault"), "clonePath": str(tmp_path / "clone")},
            "search": {"indexPath": str(tmp_path / "index")},
            "mindmap": mindmap,
        }
    )


def test_default_map_path_and_same_vault(tmp_path: Path) -> None:
    config = _config(tmp_path)
    target = default_map_path(config, "Acme Widgets")
    assert target == tmp_path / "vault" / "projects" / "Acme Widgets" / "mindmap.canvas"
    assert check_map_path(config, target) == target
    assert same_vault_as_docs(config)
    other = _config(tmp_path, outputDir=str(tmp_path / "private-vault"))
    assert not same_vault_as_docs(other)
    assert (
        default_map_path(other, "A")
        == tmp_path / "private-vault" / "projects" / "A" / "mindmap.canvas"
    )


@pytest.mark.parametrize(
    "relative",
    [
        "vault/brazil/mindmap.canvas",
        "vault/custom/mindmap.canvas",
        "vault/projects/../brazil/x.canvas",
        "vault/projects/Acme/mindmap.json",
        "vault/projects.canvas",
        "elsewhere/projects/a/mindmap.canvas",
    ],
)
def test_map_path_guard(tmp_path: Path, relative: str) -> None:
    with pytest.raises(MindmapLocationError):
        check_map_path(_config(tmp_path), tmp_path / relative)


def test_symlink_out_of_projects_is_refused(tmp_path: Path) -> None:
    (tmp_path / "vault" / "projects").mkdir(parents=True)
    (tmp_path / "vault" / "brazil").mkdir()
    (tmp_path / "vault" / "projects" / "Acme").symlink_to(tmp_path / "vault" / "brazil")
    with pytest.raises(MindmapLocationError):
        check_map_path(
            _config(tmp_path), tmp_path / "vault" / "projects" / "Acme" / "mindmap.canvas"
        )


@pytest.mark.parametrize(
    "output_dir", ["vault/brazil", "vault/custom", "clone", "clone/brazil", "index"]
)
def test_output_dir_guard(tmp_path: Path, output_dir: str) -> None:
    config = _config(tmp_path, outputDir=str(tmp_path / output_dir))
    with pytest.raises(MindmapLocationError):
        check_map_path(config, default_map_path(config, "Acme"))


@pytest.mark.parametrize(
    ("relative", "synced"),
    [
        ("Library/Mobile Documents/com~apple~CloudDocs/vault/x.canvas", True),
        ("Library/CloudStorage/GoogleDrive-jane/vault/x.canvas", True),
        ("Dropbox (Personal)/vault/x.canvas", True),
        ("OneDrive - Acme/vault/x.canvas", True),
        ("Obsidian/ServiceNowVault/projects/a/mindmap.canvas", False),
        ("boxes/vault/x.canvas", False),
    ],
)
def test_cloud_sync_markers(tmp_path: Path, relative: str, synced: bool) -> None:
    home = tmp_path / "home"
    assert (cloud_sync_reason(home / relative, home) is not None) is synced


def test_icloud_desktop_and_documents(tmp_path: Path) -> None:
    home = tmp_path / "home"
    target = home / "Desktop" / "vault" / "projects" / "a" / "mindmap.canvas"
    # An (empty) iCloud Drive folder named Desktop does not mean the sync is on.
    (home / "Library" / "Mobile Documents" / "com~apple~CloudDocs" / "Desktop").mkdir(parents=True)
    assert cloud_sync_reason(target, home, synced_folders=frozenset) is None
    reason = cloud_sync_reason(target, home, synced_folders=lambda: {"Desktop"})
    assert reason is not None and "iCloud" in reason
    assert cloud_sync_reason(home / "Documents" / "x.canvas", home, lambda: {"Desktop"}) is None
    assert cloud_sync_reason(home / "Documents" / "x.canvas", home, lambda: {"Documents"})


def test_icloud_settings_are_read_from_finder(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    from scopecraft.state.mindmap import location

    calls: list[list[str]] = []

    def fake_run(args: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        out = "1\n" if args[-1] == "FXICloudDriveDocuments" else "0\n"
        return subprocess.CompletedProcess(args, 0, out, "")

    monkeypatch.setattr("shutil.which", lambda _n: "/usr/bin/defaults")
    monkeypatch.setattr("subprocess.run", fake_run)
    assert location.icloud_synced_folders() == {"Documents"}
    assert [c[1:] for c in calls] == [
        ["read", "com.apple.finder", "FXICloudDriveDesktop"],
        ["read", "com.apple.finder", "FXICloudDriveDocuments"],
    ]
    monkeypatch.setattr("shutil.which", lambda _n: None)
    assert location.icloud_synced_folders() == frozenset()

    def missing(args: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 1, "", "does not exist")

    monkeypatch.setattr("shutil.which", lambda _n: "/usr/bin/defaults")
    monkeypatch.setattr("subprocess.run", missing)
    assert location.icloud_synced_folders() == frozenset()


# --- writer --------------------------------------------------------------------------


def _project(tmp_path: Path, **extra: Any) -> Path:
    root = tmp_path / "proj"
    (root / ".scopecraft").mkdir(parents=True)
    data = {"projectId": "p-acme0001", "projectName": "Acme Widgets", **extra}
    (root / ".scopecraft" / "project.json").write_text(json.dumps(data))
    return root


def test_update_mindmap_writes_into_the_vault(tmp_path: Path) -> None:
    config = _config(tmp_path)
    note = tmp_path / "vault" / "brazil" / "api-reference" / "c_GlideAjaxAPI.md"
    note.parent.mkdir(parents=True)
    note.write_text("# GlideAjax\n")
    root = _project(tmp_path)
    clock = iter(T0 + timedelta(minutes=i) for i in range(10))
    store = StateStore(root / ".scopecraft" / "state.json", clock=lambda: next(clock))
    store.append(validate_new({"type": "decision", "summary": "Use GlideAjax", "artifacts": [
        "brazil/api-reference/c_GlideAjaxAPI.md", "brazil/missing.md"]}))  # fmt: skip
    result = update_mindmap(effective_config(config, load_project(root)))
    assert result.path == tmp_path / "vault" / "projects" / "Acme Widgets" / "mindmap.canvas"
    assert (result.entries, result.doc_links) == (1, 1)
    first = result.path.read_bytes()
    update_mindmap(effective_config(config, load_project(root)))
    assert result.path.read_bytes() == first


def test_update_mindmap_errors(tmp_path: Path) -> None:
    config = _config(tmp_path)
    root = _project(tmp_path, projectMindMapPath=str(tmp_path / "vault" / "brazil" / "m.canvas"))
    with pytest.raises(MindmapError, match="projects"):
        update_mindmap(effective_config(config, load_project(root)))
    assert not (tmp_path / "vault" / "brazil").exists()
    with pytest.raises(MindmapError, match="no usable project"):
        update_mindmap(effective_config(config, load_project(tmp_path / "nowhere")))
    good = tmp_path / "good"
    (good / ".scopecraft").mkdir(parents=True)
    (good / ".scopecraft" / "project.json").write_text(
        json.dumps({"projectId": "p-acme0002", "projectName": "G"})
    )
    (good / ".scopecraft" / "state.json").write_text("{broken")
    with pytest.raises(MindmapError, match="not valid JSON"):
        update_mindmap(effective_config(config, load_project(good)))
