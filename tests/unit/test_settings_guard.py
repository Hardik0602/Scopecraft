"""The proxy notices when a project's safety settings get weaker (M9 threat review, F2).

The agent can edit `project.json` and the redaction profile; the proxy remembers
each project's settings as first seen and blocks the cloud when they get weaker.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from config_fixture import TEST_CLOUD
from redaction_fixture import LEAK_PROFILE_YAML, PROJECT_ID, make_project
from scopecraft.config.loader import ProjectContext, load_project
from scopecraft.config.models import GlobalConfig
from scopecraft.proxy.settings_guard import GuardResult, SettingsGuard

MAIN, FB1 = "acme/remote-large", "acme/remote-small"
#: Every company word in LEAK_PROFILE_YAML: none may appear in a message.
PROFILE_CONTENT = ["acme", "globex", "bluebird", "initech", "acmelink", "example.internal"]


class Project:
    """A project under tmp_path whose settings and profile a test can rewrite."""

    def __init__(self, tmp_path: Path, **settings: Any) -> None:
        eff = make_project(tmp_path, **settings)
        self.root = tmp_path / "acme-project"
        self.profile = eff.redaction_profile
        self.config = GlobalConfig.model_validate(
            {
                "cloud": {**TEST_CLOUD, "fallbackModels": [FB1]},
                "redaction": {"defaultProfile": str(self.profile)},
            }
        )
        self.settings: dict[str, Any] = json.loads(self._file().read_text())

    def _file(self) -> Path:
        return self.root / ".scopecraft" / "project.json"

    def set(self, **values: Any) -> None:
        self.settings.update(values)
        self._file().write_text(json.dumps(self.settings))

    def context(self) -> ProjectContext:
        return load_project(self.root)

    def check(self, guard: SettingsGuard) -> GuardResult:
        result = guard.check(self.config, self.context())
        assert result is not None
        return result


def _without(text: str, line_part: str, replacement: str = "") -> str:
    assert line_part in text
    return text.replace(line_part, replacement)


@pytest.fixture
def project(tmp_path: Path) -> Project:
    return Project(tmp_path)


def test_first_check_records_and_passes(project: Project) -> None:
    guard = SettingsGuard()
    first = project.check(guard)
    assert first.weakened == () and first.changed == ()
    again = project.check(guard)
    assert again.weakened == () and again.changed == ()


def test_unidentified_project_is_not_checked(tmp_path: Path, project: Project) -> None:
    assert SettingsGuard().check(project.config, load_project(tmp_path / "nowhere")) is None


WEAKENINGS: dict[str, tuple[str, Any]] = {
    "not confidential": ("project", {"isConfidential": False}),
    "a term removed": ("profile", ("Project Bluebird, ", "")),
    "a term word removed": ("profile", ("globex, ", "")),
    "a host suffix removed": ("profile", (", acme.example", "")),
    "a detector turned off": (
        "profile",
        ("version: 1\n", "version: 1\ndetect:\n  emails: false\n"),
    ),
    "an allowlist item added": ("profile", ("allowlist: [", "allowlist: [AcmeWidgetUtils, ")),
}


@pytest.mark.parametrize("case", sorted(WEAKENINGS))
def test_weaker_settings_are_found(project: Project, case: str) -> None:
    guard = SettingsGuard()
    project.check(guard)
    kind, change = WEAKENINGS[case]
    if kind == "project":
        project.set(**change)
    else:
        old, new = change
        project.profile.write_text(_without(LEAK_PROFILE_YAML, old, new))
    result = project.check(guard)
    assert len(result.weakened) == 1, result.weakened
    message = result.block_message()
    assert "restart the proxy" in message and "nothing was sent" in message
    for word in PROFILE_CONTENT:
        assert word not in message.lower(), word


def test_cloud_turned_on_is_weaker(tmp_path: Path) -> None:
    project = Project(tmp_path, allowCloud=False)
    guard = SettingsGuard()
    project.check(guard)
    project.set(allowCloud=True)
    assert project.check(guard).weakened == ("allowCloud changed to true",)


def test_more_cloud_models_is_weaker(tmp_path: Path) -> None:
    project = Project(tmp_path, allowedCloudModels=[MAIN])
    guard = SettingsGuard()
    project.check(guard)
    project.set(allowedCloudModels=[])  # empty = every configured model
    assert project.check(guard).weakened == ("more cloud models allowed",)


def test_profile_that_can_no_longer_be_read_is_weaker(tmp_path: Path) -> None:
    project = Project(tmp_path, confidential=False)
    guard = SettingsGuard()
    project.check(guard)
    project.profile.unlink()  # a non-confidential project would get the built-ins only
    assert project.check(guard).weakened == ("the redaction profile can no longer be read",)


def test_pointing_at_another_profile_is_compared_by_what_it_covers(
    tmp_path: Path, project: Project
) -> None:
    guard = SettingsGuard()
    project.check(guard)
    empty = tmp_path / "elsewhere" / "empty.yaml"
    empty.parent.mkdir()
    empty.write_text("version: 1\n")
    project.set(redactionProfilePath=str(empty))
    weakened = project.check(guard).weakened
    assert "4 terms fewer in the redaction profile" in weakened
    assert "4 term words fewer in the redaction profile" in weakened

    same = tmp_path / "elsewhere" / "copy.yaml"
    same.write_text(LEAK_PROFILE_YAML)
    project.set(redactionProfilePath=str(same))
    result = project.check(guard)
    assert result.weakened == ()
    assert result.changed == ("another redaction profile file",)


def test_stronger_settings_pass_and_are_shown(project: Project) -> None:
    guard = SettingsGuard()
    project.check(guard)
    project.profile.write_text(_without(LEAK_PROFILE_YAML, "terms: [", "terms: [Initech Payroll, "))
    project.set(isConfidential=True)
    result = project.check(guard)
    assert result.weakened == ()
    assert result.changed == ("1 more terms",)
    lines = result.approval_lines()
    assert lines[0].startswith("redaction: confidential project; profile ")
    assert "5 terms, 4 term words" in lines[0]
    assert (
        lines[1] == "changed since the proxy first served this project (not weaker): 1 more terms"
    )
    for word in PROFILE_CONTENT:
        assert word not in " ".join(lines).lower().replace(str(project.profile).lower(), "")


def test_an_edit_of_the_same_size_is_seen(project: Project) -> None:
    """The profile cache keys on content, not on modification time and size."""
    guard = SettingsGuard()
    project.check(guard)
    same_size = LEAK_PROFILE_YAML.replace("globex, ", "zzzzzz, ")
    assert len(same_size) == len(LEAK_PROFILE_YAML)
    project.profile.write_text(same_size)
    assert project.check(guard).weakened == ("1 term words fewer in the redaction profile",)


def test_a_new_guard_accepts_the_current_settings(project: Project) -> None:
    """Restarting the proxy (a new guard) is how the user accepts a change."""
    guard = SettingsGuard()
    project.check(guard)
    project.set(isConfidential=False)
    assert project.check(guard).weakened
    assert project.check(SettingsGuard()).weakened == ()


def test_projects_are_remembered_separately(tmp_path: Path) -> None:
    first = Project(tmp_path / "one")
    second = Project(tmp_path / "two", projectId="globex-hr-9z9z")
    guard = SettingsGuard()
    first.check(guard)
    second.set(isConfidential=False)  # before the guard ever saw it
    assert second.check(guard).weakened == ()
    assert first.check(guard).weakened == ()
    assert PROJECT_ID != "globex-hr-9z9z"


def test_a_line_break_in_the_profile_path_cannot_add_prompt_lines(tmp_path: Path) -> None:
    """M9 security review, finding 3: the path comes from project.json."""
    project = Project(tmp_path)
    odd = tmp_path / "odd\n------\nfake payload line"
    odd.mkdir()
    (odd / "default.yaml").write_text(LEAK_PROFILE_YAML)
    project.set(redactionProfilePath=str(odd / "default.yaml"))
    lines = project.check(SettingsGuard()).approval_lines()
    assert all("\n" not in line for line in lines)
    assert "\\n------\\nfake payload line" in lines[0]


def test_the_profile_cache_keeps_one_entry_per_path(project: Project) -> None:
    """M9 security review, finding 5: a profile rewritten in a loop must not grow memory."""
    guard = SettingsGuard()
    for n in range(30):
        project.profile.write_text(LEAK_PROFILE_YAML.replace("terms: [", f"terms: [Extra {n}, "))
        project.check(guard)
    assert len(guard._profiles) == 1


# --- M9 security review 2, finding 1: the profile path is the agent's to point anywhere --


def _check_with_deadline(project: Project, guard: SettingsGuard) -> GuardResult:
    """Run one check in a thread; fail (instead of hanging the suite) if it blocks."""
    import threading

    box: list[GuardResult] = []
    worker = threading.Thread(target=lambda: box.append(project.check(guard)), daemon=True)
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive(), "the guard blocked on the profile path"
    return box[0]


def test_a_fifo_as_profile_does_not_block_and_counts_as_unreadable(tmp_path: Path) -> None:
    import os

    project = Project(tmp_path, confidential=False)
    guard = SettingsGuard()
    project.check(guard)
    fifo = tmp_path / "profile.fifo"
    os.mkfifo(fifo)
    project.set(redactionProfilePath=str(fifo))
    result = _check_with_deadline(project, guard)
    assert result.weakened == ("the redaction profile can no longer be read",)


def test_an_oversized_profile_counts_as_unreadable(tmp_path: Path) -> None:
    from scopecraft.proxy.settings_guard import MAX_PROFILE_BYTES

    project = Project(tmp_path, confidential=False)
    guard = SettingsGuard()
    project.check(guard)
    big = tmp_path / "big.yaml"
    big.write_text(LEAK_PROFILE_YAML + "#" * (MAX_PROFILE_BYTES + 1))
    project.set(redactionProfilePath=str(big))
    assert _check_with_deadline(project, guard).weakened == (
        "the redaction profile can no longer be read",
    )


def test_the_cache_holds_a_bounded_number_of_paths(tmp_path: Path, project: Project) -> None:
    from scopecraft.proxy.settings_guard import MAX_CACHED_PROFILES

    guard = SettingsGuard()
    for n in range(MAX_CACHED_PROFILES + 10):
        path = tmp_path / f"p{n}.yaml"
        path.write_text(LEAK_PROFILE_YAML)
        project.set(redactionProfilePath=str(path))
        project.check(guard)
    assert len(guard._profiles) == MAX_CACHED_PROFILES
