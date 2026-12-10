"""Synthetic settings for tests: a made-up cloud provider and main local model.

Scopecraft has no built-in provider: until `cloud.baseUrl` and `cloud.model` are set,
the cloud is off. Tests that exercise the cloud route opt in with these invented
values (no real provider, host or model).
"""

from __future__ import annotations

from typing import Any

TEST_PROVIDER = "acme-cloud"
TEST_BASE_URL = "https://api.cloud.example/v1"
TEST_MODEL = "acme/remote-large"
TEST_FALLBACK = "acme/remote-small"
TEST_KEYCHAIN = "scopecraft-cloud"
TEST_KEY_VARIABLE = "SCOPECRAFT_CLOUD_API_KEY"

#: The `cloud:` settings of a set-up provider, as in config.yaml (camelCase).
TEST_CLOUD: dict[str, Any] = {
    "provider": TEST_PROVIDER,
    "baseUrl": TEST_BASE_URL,
    "model": TEST_MODEL,
}


def with_cloud(data: dict[str, Any] | None = None) -> dict[str, Any]:
    """`data` (global config sections) with the test provider set up; the caller's own
    `cloud` values win."""
    merged = dict(data or {})
    merged["cloud"] = {**TEST_CLOUD, **merged.get("cloud", {})}
    return merged


#: The same settings as config.yaml lines under `cloud:` (two-space indent).
TEST_CLOUD_YAML = (
    f"  provider: {TEST_PROVIDER}\n  baseUrl: {TEST_BASE_URL}\n  model: {TEST_MODEL}\n"
)


def with_cloud_yaml(text: str) -> str:
    """A config.yaml text with the test provider set up in its `cloud:` section."""
    if "\ncloud:\n" in f"\n{text}":
        return f"\n{text}".replace("\ncloud:\n", "\ncloud:\n" + TEST_CLOUD_YAML, 1)[1:]
    return text + ("" if text.endswith("\n") or not text else "\n") + "cloud:\n" + TEST_CLOUD_YAML


#: A made-up main local model: Scopecraft has no built-in one either.
TEST_LOCAL_MODEL = "acme/local-main"


def with_local(data: dict[str, Any] | None = None, model: str = TEST_LOCAL_MODEL) -> dict[str, Any]:
    """`data` with a main local model set; the caller's own `local` values win."""
    merged = dict(data or {})
    merged["local"] = {"model": model, **merged.get("local", {})}
    return merged


def with_local_yaml(text: str, model: str = TEST_LOCAL_MODEL) -> str:
    """A config.yaml text with a main local model set (unless its `local:` sets one)."""
    lines = text.splitlines()
    if "local:" not in lines:
        return (
            text + ("" if text.endswith("\n") or not text else "\n") + f"local:\n  model: {model}\n"
        )
    start = lines.index("local:") + 1
    end = start
    while end < len(lines) and lines[end].startswith("  "):
        end += 1
    if any(line.startswith("  model:") for line in lines[start:end]):
        return text
    lines.insert(start, f"  model: {model}")
    return "\n".join(lines) + "\n"
