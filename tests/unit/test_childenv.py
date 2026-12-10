"""Programs Scopecraft starts never inherit the cloud key (M9 threat review, F1).

The proxy runs git in project folders on every cloud request (is the redaction map
inside a git tree, and is it ignored?). Git honours the project's own
`.git/config`, where `core.fsmonitor` names a program git starts; the agent can
write that file. Before the fix, that program ran with the proxy's environment,
cloud key included.
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

from redaction_fixture import make_project
from scopecraft.config.loader import parse_global
from scopecraft.proxy.cloud import check_map_ignored
from scopecraft.redaction.engine import RedactionBlocked
from scopecraft.util import childenv, paths
from scopecraft.vault import gitops

FAKE_KEY = "gsk_FAKE0000000000000000000000000000000000000000000000000"


@pytest.fixture(autouse=True)
def fresh_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test starts with no hidden variables and a fake key in the environment."""
    monkeypatch.setattr(childenv, "_hidden", set())
    monkeypatch.setenv("SCOPECRAFT_CLOUD_API_KEY", FAKE_KEY)


def _script(path: Path, body: str) -> Path:
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


# --- child_env -----------------------------------------------------------------------


def test_child_env_leaves_out_hidden_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ACME_OTHER", "kept")
    childenv.hide_variable("SCOPECRAFT_CLOUD_API_KEY")
    env = childenv.child_env({"LC_ALL": "C"})
    assert "SCOPECRAFT_CLOUD_API_KEY" not in env
    assert env["ACME_OTHER"] == "kept"
    assert env["LC_ALL"] == "C"
    assert (
        os.environ["SCOPECRAFT_CLOUD_API_KEY"] == FAKE_KEY
    )  # the caller's environment is unchanged


def test_loading_the_config_hides_the_key_variable(tmp_path: Path) -> None:
    parse_global("cloud:\n  apiKeyEnv: ACME_CLOUD_KEY\n", tmp_path / "config.yaml")
    assert childenv.hidden_variables() == {"ACME_CLOUD_KEY"}


# --- every git call in a project folder ------------------------------------------------


@pytest.fixture
def fake_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A `git` first on PATH that logs its arguments and whether it saw the key."""
    log = tmp_path / "fake-git.log"
    folder = tmp_path / "fake-bin"
    folder.mkdir()
    _script(
        folder / "git",
        f'echo "args: $*" >> {log}\n'
        f'echo "key: ${{SCOPECRAFT_CLOUD_API_KEY:-absent}}" >> {log}\n'
        f'case "$*" in *rev-parse*) echo {tmp_path} ;; *check-ignore*) exit 0 ;; esac\n',
    )
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    return log


def test_project_git_calls_get_no_key_and_no_fsmonitor(tmp_path: Path, fake_git: Path) -> None:
    childenv.hide_variable("SCOPECRAFT_CLOUD_API_KEY")  # as loading the config does (default name)
    eff = make_project(tmp_path)  # resolving the profile runs git too
    assert eff.redaction_map is not None
    assert paths.git_work_tree(eff.redaction_map) == tmp_path
    check_map_ignored(eff)  # rev-parse, then check-ignore (exit 0 = ignored)
    lines = fake_git.read_text().splitlines()
    calls = [line for line in lines if line.startswith("args:")]
    assert len(calls) >= 3
    assert all("-c core.fsmonitor=false" in line for line in calls)
    assert [line for line in lines if line.startswith("key:")] == ["key: absent"] * len(calls)


def test_docs_git_gets_no_key(tmp_path: Path, fake_git: Path) -> None:
    childenv.hide_variable("SCOPECRAFT_CLOUD_API_KEY")
    gitops.run_git(["--version"])
    assert "key: absent" in fake_git.read_text()


# --- the real attack, with real git ---------------------------------------------------


def _repo_with_hook(root: Path, log: Path) -> None:
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    hook = _script(
        root.parent / "fsmonitor-hook.sh",
        f'echo "ran key=$SCOPECRAFT_CLOUD_API_KEY" >> {log}\nexit 1\n',
    )
    subprocess.run(
        ["git", "-C", str(root), "config", "core.fsmonitor", str(hook)],
        check=True,
        capture_output=True,
    )


def test_a_project_fsmonitor_hook_never_runs_during_the_cloud_checks(tmp_path: Path) -> None:
    childenv.hide_variable("SCOPECRAFT_CLOUD_API_KEY")
    eff = make_project(tmp_path)
    root = tmp_path / "acme-project"
    log = tmp_path / "hook.log"
    _repo_with_hook(root, log)
    assert eff.redaction_map is not None

    with pytest.raises(RedactionBlocked):
        check_map_ignored(eff)  # the map is not ignored: blocked, as before
    (root / ".gitignore").write_text(".scopecraft/\n")
    check_map_ignored(eff)
    assert paths.git_work_tree(eff.redaction_map) is not None
    assert not log.exists()


def test_the_hook_test_would_catch_the_old_behaviour(tmp_path: Path) -> None:
    """Check of the checker: without the fix's options and environment, the hook runs
    and sees the key (what the proxy did before M9)."""
    root = tmp_path / "acme-project"
    (root / ".scopecraft").mkdir(parents=True)
    log = tmp_path / "hook.log"
    _repo_with_hook(root, log)
    subprocess.run(
        ["git", "-C", str(root), "check-ignore", "-q", "--", str(root / ".scopecraft" / "x")],
        capture_output=True,
        check=False,
    )
    assert f"ran key={FAKE_KEY}" in log.read_text()


def test_the_default_key_variable_is_hidden_before_any_config_loads() -> None:
    """M9 security review, finding 4: a fresh process hides `SCOPECRAFT_CLOUD_API_KEY` from its
    children even before (or without) a valid config. Git is required by Scopecraft,
    so the git tests above fail rather than skip when it is missing (finding 6)."""
    import subprocess
    import sys

    from scopecraft.config.models import CloudConfig

    assert CloudConfig().api_key_env == childenv.DEFAULT_KEY_VARIABLE
    code = (
        "import os\nos.environ['SCOPECRAFT_CLOUD_API_KEY'] = 'gsk_FAKE'\n"
        "from scopecraft.util import childenv\n"
        "print('SCOPECRAFT_CLOUD_API_KEY' in childenv.child_env())"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"
