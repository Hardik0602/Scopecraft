"""Shared synthetic redaction profile and project setup for redaction tests.

Every name here comes from the synthetic-test-data skill. Projects and profiles are
built under `tmp_path` at test time.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from scopecraft.config.loader import EffectiveConfig, effective_config, load_project
from scopecraft.config.models import GlobalConfig
from scopecraft.redaction.profile import RedactionProfile, parse_profile

PROJECT_ID = "acme-widget-1a2b"

#: A profile covering the whole seeded-leak corpus.
LEAK_PROFILE_YAML = """\
version: 1
terms: [Acme Widgets, Globex Corp, Project Bluebird, AcmeLink]
termWords: [acme, globex, initech, bluebird]
tablePrefixes: [x_]
fieldPrefixes: [u_]
hostSuffixes: [service-now.example, example.internal, acme.example]
allowlist: [incident, task, sys_user, sys_id, GlideRecord, GlideAjax, gs, current,
            previous, g_form, AbstractAjaxProcessor, RESTMessageV2]
"""


def leak_profile() -> RedactionProfile:
    return parse_profile(LEAK_PROFILE_YAML, Path("leak-profile.yaml"))


def make_project(
    tmp_path: Path,
    *,
    profile_text: str | None = LEAK_PROFILE_YAML,
    confidential: bool = True,
    **project_overrides: Any,
) -> EffectiveConfig:
    """An identified project under tmp_path, with its profile written (unless None)."""
    root = tmp_path / "acme-project"
    (root / ".scopecraft").mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {
        "projectId": PROJECT_ID,
        "projectName": "Acme Widgets",
        "isConfidential": confidential,
        "allowCloud": True,
    }
    data.update(project_overrides)
    (root / ".scopecraft" / "project.json").write_text(json.dumps(data))
    profile_path = tmp_path / "profiles" / "default.yaml"
    if profile_text is not None:
        profile_path.parent.mkdir(parents=True, exist_ok=True)
        profile_path.write_text(profile_text)
    config = GlobalConfig.model_validate({"redaction": {"defaultProfile": str(profile_path)}})
    return effective_config(config, load_project(root))
