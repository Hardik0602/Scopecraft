"""Every expected failure of a command is a clear message, not a crash (M9 error review).

For each command and each way its input can be wrong, the command must exit non-zero,
print no Python traceback, never echo a secret it was given, and say what to do
(the hint checked below). Config problems are run through every command that loads
the config; command-specific problems use a valid config under tmp_path.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from scopecraft.cli import app

FAKE_KEY = "gsk_FAKE0000000000000000000000000000000000000000000000000"
runner = CliRunner()

#: Commands that load the global config first. A broken config must stop each of them
#: before it does anything (no git, no network, no file written).
CONFIG_COMMANDS: dict[str, list[str]] = {
    "doctor": ["doctor"],
    "vault sync": ["vault", "sync"],
    "vault reindex": ["vault", "reindex"],
    "vault search": ["vault", "search", "GlideRecord"],
    "proxy start": ["proxy", "start"],
    "state add": ["state", "add", "--type", "decision", "--summary", "x"],
    "mindmap update": ["mindmap", "update"],
    "redact-preview": ["redact-preview", "{file}"],
    "init": ["init", "--name", "Acme Widgets", "--confidential", "--no-cloud", "--yes"],
}

#: Broken configs: file text (None = no file) and the hint the message must give.
BAD_CONFIGS: dict[str, tuple[str | None, str]] = {
    "literal key": (
        f'instance:\n  release: brazil\n  alias: "{FAKE_KEY}"\n',
        "rotate the key",
    ),
    "yaml syntax": ("instance:\n  release: brazil\n   alias: x\n", "check indentation"),
    "wrong type and typo": (
        'cloud:\n  approvalTimeoutSeconds: "120"\n  aprovalMode: web\n',
        "valid keys here",
    ),
    "missing file": (None, "copy config.example.yaml"),
}


def _invoke(args: list[str], tmp_path: Path) -> tuple[int, str]:
    file = tmp_path / "widget.js"
    file.write_text("var acme = 1;\n")
    args = [str(file) if a == "{file}" else a for a in args]
    if args[0] not in {"doctor", "vault", "proxy"}:
        args += ["--project-dir", str(tmp_path / "acme-widgets")]
    result = runner.invoke(app, args)
    return result.exit_code, result.output


def _no_crash(code: int, output: str) -> None:
    assert code != 0, output
    assert "Traceback" not in output, output
    assert FAKE_KEY not in output and "gsk_FAKE" not in output


@pytest.mark.parametrize("problem", sorted(BAD_CONFIGS))
@pytest.mark.parametrize("command", sorted(CONFIG_COMMANDS))
def test_a_broken_config_stops_every_command_with_a_fix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, problem: str
) -> None:
    text, hint = BAD_CONFIGS[problem]
    config = tmp_path / "config.yaml"
    if text is not None:
        config.write_text(text)
    monkeypatch.setenv("SCOPECRAFT_CONFIG", str(config))
    (tmp_path / "acme-widgets").mkdir()
    code, output = _invoke(CONFIG_COMMANDS[command], tmp_path)
    _no_crash(code, output)
    assert hint in output, output
    assert str(config) in output  # which file to fix
    assert not (tmp_path / "acme-widgets" / ".scopecraft").exists()  # nothing was written


@pytest.fixture
def valid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A valid config with every location under tmp_path, and an empty project folder."""
    profile = tmp_path / "profile.yaml"
    profile.write_text("version: 1\nterms: [Acme Widgets]\n")
    config = tmp_path / "config.yaml"
    config.write_text(
        "instance:\n  release: brazil\n"
        "local:\n  model: acme/local-main\n"
        f"docs:\n  vaultPath: {tmp_path / 'vault'}\n  clonePath: {tmp_path / 'clone'}\n"
        f"search:\n  indexPath: {tmp_path / 'index'}\n"
        f"redaction:\n  defaultProfile: {profile}\n"
    )
    monkeypatch.setenv("SCOPECRAFT_CONFIG", str(config))
    (tmp_path / "acme-widgets").mkdir()
    return tmp_path


def _init(tmp_path: Path) -> None:
    code, output = _invoke(CONFIG_COMMANDS["init"], tmp_path)
    assert code == 0, output


#: (case, needs an initialized project, arguments, hints the message must give).
COMMAND_CASES: list[tuple[str, bool, list[str], list[str]]] = [
    ("search without an index", False, ["vault", "search", "x"], ["scopecraft vault reindex"]),
    ("reindex a bad release", False, ["vault", "reindex", "--release", "../x"], ["release must"]),
    ("results out of range", False, ["vault", "search", "x", "-k", "99"], ["less than or equal"]),
    ("state outside a project", False, CONFIG_COMMANDS["state add"], ["run `scopecraft init`"]),
    ("map outside a project", False, ["mindmap", "update"], ["run `scopecraft init`"]),
    ("preview of a missing file", False, ["redact-preview", "nope.js"], ["no such file"]),
    ("init without a terminal", False, ["init"], ["pass --name"]),
    (
        "state of an unknown type",
        True,
        ["state", "add", "--type", "bogus", "--summary", "x"],
        ["'decision'", "'milestone'"],
    ),
    (
        "state with a secret",
        True,
        ["state", "add", "--type", "decision", "--summary", f"use {FAKE_KEY}"],
        ["describe it without the value"],
    ),
    (
        "state superseding nothing",
        True,
        ["state", "add", "--type", "decision", "--summary", "x", "--supersedes", "e-0099"],
        ["no such entry"],
    ),
]


@pytest.mark.parametrize(
    ("needs_project", "args", "hints"),
    [case[1:] for case in COMMAND_CASES],
    ids=[case[0] for case in COMMAND_CASES],
)
def test_command_failures_are_clear(
    valid: Path, needs_project: bool, args: list[str], hints: list[str]
) -> None:
    if needs_project:
        _init(valid)
    code, output = _invoke(args, valid)
    _no_crash(code, output)
    for hint in hints:
        assert hint in output, output


def test_a_blocked_preview_says_where_but_never_shows_the_text(valid: Path) -> None:
    file = valid / "ph.js"
    file.write_text('var t = "<TABLE_3>"; // Acme Widgets\n')
    code, output = _invoke(["redact-preview", str(file)], valid)
    _no_crash(code, output)
    assert "redaction_placeholder_in_input" in output
    assert "found in messages[0], role user" in output
    assert "<TABLE_3>" not in output and "Acme" not in output
