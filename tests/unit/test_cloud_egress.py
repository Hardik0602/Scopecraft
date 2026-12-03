"""Only the proxy's cloud client can call a cloud model (guide §2 rule 3; M9 threat review F3).

Checked on the source with `ast`, so a later change that adds another path to the
cloud fails here instead of passing unnoticed:

* only `proxy/cloud_client.py` reads `.base_url` (the cloud's `cloud.baseUrl`);
* HTTP clients are built only in `proxy/cloud_client.py` (the cloud),
  `proxy/upstream.py` (LM Studio) and `doctor.py` (probes of LM Studio and the
  local proxy, which never call the provider; see `check_cloud`);
* no module imports another HTTP library.
"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "scopecraft"

CLOUD_CLIENT = "proxy/cloud_client.py"
HTTP_CLIENT_MODULES = frozenset({CLOUD_CLIENT, "proxy/upstream.py", "doctor.py"})
OTHER_HTTP_LIBRARIES = ("urllib.request", "http.client", "requests", "aiohttp", "urllib3")


def problems(relative: str, source: str) -> list[str]:
    """Rule breaks in one module's source, as `<module>: <what>` lines."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source, filename=relative)):
        if isinstance(node, ast.Attribute) and node.attr == "base_url" and relative != CLOUD_CLIENT:
            found.append(f"{relative}: reads .base_url (the cloud URL)")
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"Client", "AsyncClient"}
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "httpx"
            and relative not in HTTP_CLIENT_MODULES
        ):
            found.append(f"{relative}: builds an httpx client")
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
        for name in names:
            if any(name == lib or name.startswith(lib + ".") for lib in OTHER_HTTP_LIBRARIES):
                found.append(f"{relative}: imports {name}")
    return found


def test_only_the_cloud_client_can_reach_the_cloud() -> None:
    modules = sorted(SRC.rglob("*.py"))
    assert len(modules) > 30  # the walk found the package
    found = [
        line
        for path in modules
        for line in problems(path.relative_to(SRC).as_posix(), path.read_text(encoding="utf-8"))
    ]
    assert found == []


def test_the_checker_catches_another_path_to_the_cloud() -> None:
    source = (
        "import httpx\nimport urllib.request\nfrom http import client\n"
        "def leak(cloud):\n"
        "    return httpx.Client().post(cloud.base_url)\n"
    )
    assert sorted(problems("state/store.py", source)) == [
        "state/store.py: builds an httpx client",
        "state/store.py: imports http.client",
        "state/store.py: imports urllib.request",
        "state/store.py: reads .base_url (the cloud URL)",
    ]
    assert (
        problems(CLOUD_CLIENT, "def f(cloud):\n    return httpx.AsyncClient(cloud.base_url)\n")
        == []
    )
