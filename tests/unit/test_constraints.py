"""constraints.txt pins every dependency exactly, within pyproject.toml's ranges (M9).

`make lock` writes constraints.txt; this test fails when a dependency is added to
`pyproject.toml` without re-running it, when a pin is not exact, or when a pin falls
outside the range the project declares.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]

_REQUIREMENT_RE = re.compile(r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?(?P<spec>.*)$")
_CLAUSE_RE = re.compile(r"^(?P<op>>=|<=|==|<|>)\s*(?P<version>[0-9][0-9A-Za-z.]*)$")


def normalize(name: str) -> str:
    """A distribution name as pip compares it (PEP 503)."""
    return re.sub(r"[-_.]+", "-", name).lower()


def version_key(version: str) -> tuple[int, ...]:
    """Release numbers of a plain version such as `2.14.4` (no pre-releases are pinned)."""
    parts = version.split(".")
    if not all(part.isdigit() for part in parts):
        raise ValueError(f"not a plain release version: {version}")
    return tuple(int(part) for part in parts)


def satisfies(version: str, spec: str) -> bool:
    """True if `version` meets every clause of a `>=a,<b` style specifier."""
    have = version_key(version)
    for clause in filter(None, (c.strip() for c in spec.split(","))):
        match = _CLAUSE_RE.match(clause)
        if match is None:
            raise ValueError(f"unsupported specifier clause: {clause}")
        want = version_key(match["version"])
        width = max(len(have), len(want))
        a, b = have + (0,) * (width - len(have)), want + (0,) * (width - len(want))
        ok = {
            ">=": a >= b,
            "<=": a <= b,
            "==": a == b,
            "<": a < b,
            ">": a > b,
        }[match["op"]]
        if not ok:
            return False
    return True


def declared() -> dict[str, str]:
    """Every runtime and dev dependency in pyproject.toml: name -> specifier."""
    project = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    out: dict[str, str] = {}
    for requirement in [*project["dependencies"], *project["optional-dependencies"]["dev"]]:
        match = _REQUIREMENT_RE.match(requirement.replace(" ", ""))
        assert match is not None, requirement
        out[normalize(match["name"])] = match["spec"]
    return out


def pins(text: str) -> dict[str, str]:
    """constraints.txt lines: name -> exact version. Anything but `name==version` fails."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, version = line.partition("==")
        assert sep and version and ";" not in line, f"not an exact pin: {line}"
        out[normalize(name)] = version
    return out


def test_every_dependency_is_pinned_within_its_range() -> None:
    pinned = pins((REPO / "constraints.txt").read_text(encoding="utf-8"))
    problems = []
    for name, spec in sorted(declared().items()):
        if name not in pinned:
            problems.append(f"{name} is not in constraints.txt (run `make lock`)")
        elif not satisfies(pinned[name], spec):
            problems.append(f"{name}=={pinned[name]} is outside {spec}")
    assert problems == []
    assert "scopecraft" not in pinned and "pip" not in pinned


def test_the_checks_catch_bad_pins() -> None:
    assert satisfies("2.14.4", ">=2.7,<3") and not satisfies("3.0", ">=2.7,<3")
    assert satisfies("0.29.0", ">=0.27,<1") and not satisfies("0.26.9", ">=0.27")
    assert normalize("typing_extensions") == normalize("Typing.Extensions") == "typing-extensions"
    for bad in ("httpx>=0.27", "httpx", "httpx==0.29.0 ; python_version < '3.12'"):
        with pytest.raises(AssertionError):
            pins(bad)
    with pytest.raises(ValueError):
        satisfies("1.0rc1", ">=1")
