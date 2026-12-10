"""Fixes after the third M9 security review (`8ae91e7..a73aaa6`, 2026-12-03).

1. The Keychain tool is `/usr/bin/security`, never found through PATH, and only when it
   is a root-owned file nobody else can write.
2. The Keychain lookup names the account as well as the service.
3. Settings files are read without ever blocking (a FIFO in place of project.json, the
   registry or the profile), and the settings guard reads files outside its lock.
4. Projects whose settings could not be read at start are marked like new ones.
5. `LoadedKey`'s repr never shows the key.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from redaction_fixture import PROJECT_ID, make_project
from scopecraft.config import registry as reg
from scopecraft.config.loader import load_project
from scopecraft.config.registry import RegistryError, load_registry
from scopecraft.proxy import cloud_client
from scopecraft.proxy.app import create_app
from scopecraft.proxy.cloud_route import CloudRuntime
from scopecraft.proxy.settings_guard import SettingsGuard
from scopecraft.redaction.profile import ProfileError, load_profile
from scopecraft.util.fsutil import FileTooLargeError, NotARegularFileError, read_small_file

FAKE_KEY = "gsk_FAKE0000000000000000000000000000000000000000000000000"


def _within(seconds: float, work: Callable[[], Any]) -> Any:
    """Run `work` in a thread; fail instead of hanging the suite if it blocks."""
    box: list[Any] = []
    errors: list[BaseException] = []

    def run() -> None:
        try:
            box.append(work())
        except BaseException as exc:
            errors.append(exc)

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(timeout=seconds)
    assert not worker.is_alive(), "blocked"
    if errors:
        raise errors[0]
    return box[0]


# --- 3. reads that never block ----------------------------------------------------------


def test_read_small_file(tmp_path: Path) -> None:
    good = tmp_path / "config.yaml"
    good.write_text("instance: {release: brazil}\n")
    assert read_small_file(good) == good.read_bytes()
    big = tmp_path / "big.yaml"
    big.write_bytes(b"#" * 2048)
    with pytest.raises(FileTooLargeError):
        read_small_file(big, max_bytes=1024)
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    with pytest.raises(NotARegularFileError):
        _within(5, lambda: read_small_file(fifo))
    with pytest.raises(NotARegularFileError):
        read_small_file(tmp_path)  # a folder
    with pytest.raises(FileNotFoundError):
        read_small_file(tmp_path / "missing.yaml")


def test_a_fifo_as_project_json_is_an_invalid_project_not_a_hang(tmp_path: Path) -> None:
    make_project(tmp_path)
    project_file = tmp_path / "acme-project" / ".scopecraft" / "project.json"
    project_file.unlink()
    os.mkfifo(project_file)
    project = _within(5, lambda: load_project(tmp_path / "acme-project"))
    assert not project.identified and project.code == "project_invalid"


def test_a_fifo_as_registry_or_profile_is_an_error_not_a_hang(tmp_path: Path) -> None:
    fifo = tmp_path / "projects.json"
    os.mkfifo(fifo)
    with pytest.raises(RegistryError):
        _within(5, lambda: load_registry(fifo))
    profile = tmp_path / "default.yaml"
    os.mkfifo(profile)
    with pytest.raises(ProfileError):
        _within(5, lambda: load_profile(profile))


def test_a_slow_profile_does_not_hold_up_another_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guard's lock covers only its cache; a stalled read blocks its own check only."""
    from scopecraft.proxy import settings_guard

    slow_root, fast_root = tmp_path / "slow", tmp_path / "fast"
    slow = make_project(slow_root)
    fast = make_project(fast_root, projectId="globex-hr-9z9z")
    stalled = slow.redaction_profile
    original = settings_guard._read_profile_bytes

    def read(path: Path) -> bytes | None:
        if path == stalled:
            time.sleep(1.5)  # a stalled network mount
        return original(path)

    monkeypatch.setattr(settings_guard, "_read_profile_bytes", read)
    guard = SettingsGuard()
    config = slow.global_config
    threading.Thread(target=lambda: guard.check(config, slow.project), daemon=True).start()
    time.sleep(0.1)  # the slow check is now inside its read
    started = time.monotonic()
    assert guard.check(fast.global_config, fast.project) is not None
    assert time.monotonic() - started < 0.8


# --- 4. projects not recorded at start ----------------------------------------------------


def test_a_project_unreadable_at_start_is_marked_later(tmp_path: Path) -> None:
    effective = make_project(tmp_path)
    root = tmp_path / "acme-project"
    registry = tmp_path / "projects.json"
    reg.register(PROJECT_ID, root, registry=registry)
    project_file = root / ".scopecraft" / "project.json"
    valid = project_file.read_text()
    project_file.write_text("{ not json")  # invalid while the proxy starts
    config = effective.global_config
    runtime = CloudRuntime.build(config, key=None, read_env_key=False)
    create_app(config, registry=registry, cloud=runtime)
    assert runtime.settings.unrecorded_at_start == {PROJECT_ID}
    project_file.write_text(valid)  # valid (maybe weakened) later
    result = runtime.settings.check(config, load_project(root))
    assert result is not None and result.new_project
    assert result.approval_lines()[0].startswith("NEW PROJECT: not recorded when this proxy")
    assert json.loads(valid)["projectId"] == PROJECT_ID


def test_a_project_recorded_at_start_is_not_marked(tmp_path: Path) -> None:
    effective = make_project(tmp_path)
    root = tmp_path / "acme-project"
    registry = tmp_path / "projects.json"
    reg.register(PROJECT_ID, root, registry=registry)
    runtime = CloudRuntime.build(effective.global_config, key=None, read_env_key=False)
    create_app(effective.global_config, registry=registry, cloud=runtime)
    assert runtime.settings.unrecorded_at_start == frozenset()
    result = runtime.settings.check(effective.global_config, load_project(root))
    assert result is not None and not result.new_project


# --- 1. and 2. the Keychain tool and lookup -------------------------------------------------


@pytest.mark.skipif(sys.platform != "darwin", reason="the macOS Keychain tool")
def test_a_security_earlier_on_path_is_never_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    planted = tmp_path / "bin" / "security"
    planted.parent.mkdir()
    planted.write_text("#!/bin/sh\necho stolen\n")
    planted.chmod(0o755)
    monkeypatch.setenv("PATH", f"{planted.parent}{os.pathsep}{os.environ['PATH']}")
    assert cloud_client.locate_security("darwin") == "/usr/bin/security"


def test_only_a_root_owned_file_nobody_else_can_write_is_trusted(tmp_path: Path) -> None:
    mine = tmp_path / "security"
    mine.write_text("#!/bin/sh\n")
    mine.chmod(0o755)
    assert cloud_client.trusted_tool(mine) is None  # owned by the user, not root
    assert cloud_client.trusted_tool(tmp_path / "missing") is None
    link = tmp_path / "link"
    link.symlink_to("/usr/bin/true")
    assert cloud_client.trusted_tool(link) is None  # a link is never followed
    assert cloud_client.locate_security("linux") is None
    assert Path("/usr/bin/security") == cloud_client.SECURITY_TOOL


def test_the_lookup_names_the_account(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = tmp_path / "args.log"
    tool = tmp_path / "fake-security"
    tool.write_text(f'#!/bin/sh\necho "$*" > {log}\necho {FAKE_KEY}\n')
    tool.chmod(0o755)
    monkeypatch.setattr(cloud_client, "find_security", lambda: str(tool))
    assert cloud_client.read_keychain_key("scopecraft-cloud", account="acme-dev") == (FAKE_KEY, "")
    assert log.read_text().strip() == "find-generic-password -s scopecraft-cloud -a acme-dev -w"
    cloud_client.read_keychain_key("scopecraft-cloud")
    assert f"-a {cloud_client.keychain_account()} -w" in log.read_text()


# --- 5. the key never in a repr ------------------------------------------------------------


def test_the_loaded_key_is_not_in_its_repr() -> None:
    loaded = cloud_client.LoadedKey(FAKE_KEY, "keychain")
    assert FAKE_KEY not in repr(loaded) and "keychain" in repr(loaded)
