"""`scopecraft redact-preview`: shows the redacted text, changes nothing (synthetic data)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from redaction_fixture import LEAK_PROFILE_YAML, PROJECT_ID
from scopecraft.cli import app

runner = CliRunner()
CORPUS = Path(__file__).resolve().parents[1] / "fixtures" / "leak_corpus"


@pytest.fixture
def setup(isolated_env: Path, tmp_path: Path) -> Path:
    """Global config with a profile outside any repo; returns the project folder."""
    profile = tmp_path / "profiles" / "default.yaml"
    profile.parent.mkdir()
    profile.write_text(LEAK_PROFILE_YAML)
    config = isolated_env / ".scopecraft" / "config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text(f"redaction:\n  defaultProfile: {profile}\n")
    project = tmp_path / "acme-project"
    (project / ".scopecraft").mkdir(parents=True)
    _write_project(project, confidential=True)
    return project


def _write_project(project: Path, *, confidential: bool) -> None:
    data = {
        "projectId": PROJECT_ID,
        "projectName": "Acme Widgets",
        "isConfidential": confidential,
        "allowCloud": True,
    }
    (project / ".scopecraft" / "project.json").write_text(json.dumps(data))


def _run(file: Path, project: Path) -> tuple[int, str, str]:
    result = runner.invoke(app, ["redact-preview", str(file), "--project-dir", str(project)])
    return result.exit_code, result.stdout, result.stderr


def test_prints_redacted_text_and_a_summary(setup: Path) -> None:
    code, out, err = _run(CORPUS / "rest_globex_hr_sync.js", setup)
    assert code == 0
    assert "<TABLE_1>" in out and "<SECRET_1>" in out
    for seed in ("x_globex_hr_case", "FAKE-p@ss-001", "globex.example.internal", "Globex"):
        assert seed not in out and seed not in err
    assert "RESTMessageV2" in out
    assert "replaced:" in err and "SECRET" in err
    assert "profile:" in err


def test_uses_the_project_map_but_never_writes_it(setup: Path) -> None:
    map_file = setup / ".scopecraft" / "redaction.map.json"
    entries = {"x_acme_widget_order": "<TABLE_7>"}
    map_file.write_text(json.dumps({"version": 1, "counters": {"TABLE": 7}, "entries": entries}))
    before = map_file.read_bytes()
    code, out, _ = _run(CORPUS / "si_acme_widget_utils.js", setup)
    assert code == 0
    assert "GlideRecord('<TABLE_7>')" in out
    assert map_file.read_bytes() == before


def test_creates_no_map_when_none_exists(setup: Path) -> None:
    code, _, _ = _run(CORPUS / "br_acme_widget_priority.js", setup)
    assert code == 0
    assert not (setup / ".scopecraft" / "redaction.map.json").exists()


def test_blocked_text_is_never_printed(setup: Path, tmp_path: Path) -> None:
    file = tmp_path / "key.txt"
    file.write_text("-----BEGIN PRIVATE KEY-----\nFAKEKEYAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA\n")
    code, out, err = _run(file, setup)
    assert code == 1
    assert out == ""
    assert "redaction_secret_survived" in err and "FAKEKEY" not in err


def test_placeholder_shaped_input_is_blocked(setup: Path, tmp_path: Path) -> None:
    file = tmp_path / "p.txt"
    file.write_text("keep <TABLE_1> please")
    code, out, err = _run(file, setup)
    assert code == 1 and out == ""
    assert "redaction_placeholder_in_input" in err


def test_confidential_project_without_profile_is_blocked(setup: Path, isolated_env: Path) -> None:
    (isolated_env / ".scopecraft" / "config.yaml").write_text(
        f"redaction:\n  defaultProfile: {isolated_env / 'missing.yaml'}\n"
    )
    code, out, err = _run(CORPUS / "br_acme_widget_priority.js", setup)
    assert code == 1 and out == ""
    assert "redaction_profile_error" in err and "file not found" in err


def test_non_confidential_project_without_profile_uses_built_ins(
    setup: Path, isolated_env: Path
) -> None:
    _write_project(setup, confidential=False)
    (isolated_env / ".scopecraft" / "config.yaml").write_text(
        f"redaction:\n  defaultProfile: {isolated_env / 'missing.yaml'}\n"
    )
    code, out, err = _run(CORPUS / "rest_globex_hr_sync.js", setup)
    assert code == 0
    assert "x_globex_hr_case" not in out and "FAKE-p@ss-001" not in out
    assert "only secrets and the built-in rules" in err


def test_outside_a_project_numbers_from_one(setup: Path, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    code, out, err = _run(CORPUS / "br_acme_widget_priority.js", elsewhere)
    assert code == 0 and "<TABLE_1>" in out
    assert "not in an identified scopecraft project" in err


def test_unreadable_file(setup: Path, tmp_path: Path) -> None:
    code, _, err = _run(tmp_path / "missing.js", setup)
    assert code != 0
    binary = tmp_path / "b.bin"
    binary.write_bytes(b"\xff\xfe\x00")
    code, _, err = _run(binary, setup)
    assert code == 1 and "Cannot read" in err
