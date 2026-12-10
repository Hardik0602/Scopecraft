"""The user-facing docs name only real commands, flags and config keys (M8).

Scans code spans and fenced code blocks in README.md, docs/setup.md, the tester's
report form docs/setup-test-report.md, the tester's AI-helper page and prompt
docs/testing-with-an-ai-helper.md, CHANGELOG.md, docs/release-checklist.md,
docs/PROJECT_OVERVIEW.md, templates/AGENTS.md
and section 7 of docs/EXECUTION_PLAN.md:

* every `scopecraft <command> [<subcommand>]` exists in the Typer app, and every
  `--flag` after it is an option of that command;
* every `<section>.<key>` of the global config (e.g. `cloud.apiKeyEnv`) is a field of
  `GlobalConfig`, by its YAML name;
* every camelCase name in AGENTS.md (the project settings it lists) is a field of
  `ProjectConfig`.

The guide and decisions.md are not scanned: they also describe ideas and history.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import typer.main
from pydantic import BaseModel

from scopecraft.cli import app
from scopecraft.config.models import GlobalConfig, ProjectConfig

REPO = Path(__file__).resolve().parents[2]

DOCS = {
    "README.md": REPO / "README.md",
    "docs/setup.md": REPO / "docs" / "setup.md",
    "docs/setup-test-report.md": REPO / "docs" / "setup-test-report.md",
    "docs/testing-with-an-ai-helper.md": REPO / "docs" / "testing-with-an-ai-helper.md",
    "CHANGELOG.md": REPO / "CHANGELOG.md",
    "docs/release-checklist.md": REPO / "docs" / "release-checklist.md",
    "docs/PROJECT_OVERVIEW.md": REPO / "docs" / "PROJECT_OVERVIEW.md",
    "templates/AGENTS.md": REPO / "templates" / "AGENTS.md",
    "docs/EXECUTION_PLAN.md §7": REPO / "docs" / "EXECUTION_PLAN.md",
}

_FENCE_RE = re.compile(r"^```[^\n]*\n(.*?)^```", re.MULTILINE | re.DOTALL)
_SPAN_RE = re.compile(r"`([^`\n]+)`")
# `scopecraft` as a word (also `.venv/bin/scopecraft`), then its arguments on that line.
_COMMAND_RE = re.compile(r"(?<![\w-])scopecraft((?:[ \t]+[^\s|;&`)]+)*)")
_KEY_RE = re.compile(
    r"(?<![\w/.-])(instance|docs|search|local|proxy|cloud|redaction|mindmap)\.([A-Za-z]+)\b(?!\.)"
)
#: `mindmap.canvas` and the like are file names, not config keys.
_FILE_SUFFIXES = frozenset({"canvas", "md", "json", "yaml", "yml", "py", "sqlite", "js", "txt"})
_CAMEL_RE = re.compile(r"^[a-z]+(?:[A-Z][a-z0-9]*)+$")


def _code(text: str) -> list[str]:
    """The code in a markdown text: fenced blocks (line by line) and inline spans."""
    pieces: list[str] = []
    for block in _FENCE_RE.findall(text):
        pieces += block.splitlines()
    outside = _FENCE_RE.sub("", text)
    pieces += _SPAN_RE.findall(outside)
    return pieces


def _doc_text(label: str) -> str:
    text = DOCS[label].read_text(encoding="utf-8")
    if label.endswith("§7"):
        start = text.index("\n## 7.")
        end = text.index("\n## 8.", start)
        text = text[start:end]
    return text


def _aliases(model: type[BaseModel]) -> set[str]:
    return {field.alias or name for name, field in model.model_fields.items()}


def _global_keys() -> dict[str, set[str]]:
    keys: dict[str, set[str]] = {}
    for name, field in GlobalConfig.model_fields.items():
        section = field.annotation
        assert isinstance(section, type) and issubclass(section, BaseModel)
        keys[field.alias or name] = _aliases(section)
    return keys


def _subcommands(command: Any) -> dict[str, Any] | None:
    """A group's subcommands (Typer's command classes; duck-typed, since newer Typer
    releases do not build on the `click` package)."""
    commands = getattr(command, "commands", None)
    return commands if isinstance(commands, dict) else None


def _options(command: Any) -> set[str]:
    names = {"--help"}
    for param in command.params:
        names.update(getattr(param, "opts", []))
        names.update(getattr(param, "secondary_opts", []))
    return names


def command_problems(code: str) -> list[str]:
    """Problems with the `scopecraft ...` commands in one piece of code."""
    root = typer.main.get_command(app)
    problems: list[str] = []
    for match in _COMMAND_RE.finditer(code):
        words = match.group(1).split()
        command: Any = root
        path = ["scopecraft"]
        rest = words
        while rest and _subcommands(command) is not None and not rest[0].startswith("-"):
            sub = _subcommands(command).get(rest[0])  # type: ignore[union-attr]
            if sub is None:
                break
            command = sub
            path.append(rest[0])
            rest = rest[1:]
        if _subcommands(command) is not None and rest and not rest[0].startswith("-"):
            if not re.fullmatch(r"[a-z][a-z-]*", rest[0]):
                continue  # output such as `scopecraft proxy 0.1.0 listening`, or `<command>`
            problems.append(f"`{' '.join([*path, rest[0]])}` is not a command")
            continue
        known = _options(command)
        for word in rest:
            if word.startswith("-") and re.fullmatch(r"--?[a-z][a-z-]*(=.*)?", word):
                flag = word.split("=", 1)[0]
                if flag not in known:
                    problems.append(f"`{' '.join(path)}` has no option {flag}")
    return problems


def key_problems(code: str) -> list[str]:
    keys = _global_keys()
    return [
        f"`{section}.{key}` is not a global config key"
        for section, key in _KEY_RE.findall(code)
        if key not in keys[section] and key not in _FILE_SUFFIXES
    ]


@pytest.mark.parametrize("label", list(DOCS))
def test_commands_and_flags_exist(label: str) -> None:
    problems = [p for piece in _code(_doc_text(label)) for p in command_problems(piece)]
    assert problems == [], f"{label}: {problems}"


@pytest.mark.parametrize("label", list(DOCS))
def test_global_config_keys_exist(label: str) -> None:
    problems = [p for piece in _code(_doc_text(label)) for p in key_problems(piece)]
    assert problems == [], f"{label}: {problems}"


def test_agents_md_names_only_real_project_settings() -> None:
    fields = _aliases(ProjectConfig)
    names = {span for span in _code(_doc_text("templates/AGENTS.md")) if _CAMEL_RE.match(span)}
    assert names, "AGENTS.md section 1 should list the project settings"
    assert names - fields == set()


def test_every_doc_mentions_some_commands() -> None:
    # Guards the extractor: if it silently found nothing, the tests above would pass.
    for label in DOCS:
        found = [m for piece in _code(_doc_text(label)) for m in _COMMAND_RE.finditer(piece)]
        assert found, label


# --- check of the checker -------------------------------------------------------------


def test_the_checker_finds_made_up_names() -> None:
    assert command_problems("scopecraft vault purge") == [
        "`scopecraft vault purge` is not a command"
    ]
    assert command_problems("scopecraft frobnicate --yes") == [
        "`scopecraft frobnicate` is not a command"
    ]
    assert command_problems("scopecraft init --name x --colour red") == [
        "`scopecraft init` has no option --colour"
    ]
    assert key_problems("cloud.apiKey") == ["`cloud.apiKey` is not a global config key"]
    text = (
        "Run `scopecraft vault purge`, then set `cloud.apiKey`.\n```\nscopecraft proxy stop\n```\n"
    )
    assert sorted(p for piece in _code(text) for p in command_problems(piece)) == [
        "`scopecraft proxy stop` is not a command",
        "`scopecraft vault purge` is not a command",
    ]
    assert [p for piece in _code(text) for p in key_problems(piece)] == [
        "`cloud.apiKey` is not a global config key"
    ]


def test_the_checker_accepts_real_names() -> None:
    good = (
        ".venv/bin/scopecraft vault search 'GlideRecord addQuery' -k 3 --release brazil",
        "scopecraft state add --type decision --summary s --artifact a --supersedes e-0001",
        "scopecraft --version",
        "scopecraft proxy start --allow-non-loopback",
        "scopecraft doctor --project-dir ~/acme-widgets",
    )
    for code in good:
        assert command_problems(code) == [], code
    for key in ("cloud.apiKeyEnv", "local.maxContextTokens", "docs.exclude", "mindmap.outputDir"):
        assert key_problems(key) == [], key
    # File names and program output are not config keys or commands.
    assert key_problems("proxy/cloud.py redaction.map.json docs/setup.md mindmap.canvas") == []
    assert command_problems("scopecraft proxy 0.1.0 listening on http://127.0.0.1:8787") == []
