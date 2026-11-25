"""Project identification and routing for proxy requests (guide 6a, 7.4).

Every request is matched to a project before any routing decision. The project
id comes from the URL (`/p/<projectId>/v1/...`); requests without it are served
locally only. `project.json` is read again on every request, so a settings
change takes effect on the next request without a proxy restart.

M4 has no cloud route: every request goes to the local model. The request
context still records whether cloud *would* be allowed and, if not, why, as a
short code that is safe to log and to return in a response header. M6 adds the
routing rules on top of this.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from scopecraft.config.loader import ProjectContext
from scopecraft.config.models import GlobalConfig
from scopecraft.config.registry import resolve_project

Route = Literal["local", "cloud"]


@dataclass(frozen=True)
class RequestContext:
    """What the proxy knows about one request's project, and where it goes."""

    project: ProjectContext
    cloud_allowed: bool
    # Short code why cloud is blocked ("" when allowed); one of util/logging VOCABULARY.
    cloud_block_code: str
    route: Route = "local"

    @property
    def project_id(self) -> str | None:
        """The identified project's id, or None for unidentified requests."""
        return self.project.project_id

    @property
    def identified(self) -> bool:
        return self.project.identified

    @property
    def cloud_status(self) -> Literal["allowed", "blocked"]:
        return "allowed" if self.cloud_allowed else "blocked"

    def cloud_header(self) -> str:
        """Value of the `X-Scopecraft-Cloud` response header."""
        if self.cloud_allowed:
            return "allowed"
        return f"blocked; reason={self.cloud_block_code}"


def cloud_block_code(global_config: GlobalConfig, project: ProjectContext) -> str:
    """Return "" if cloud use is allowed for this project, else the reason code.

    Cloud needs all three: the project was identified, `cloud.enabled` is true,
    and the project's `allowCloud` is true (guide §6 merge rules). When several
    fail, the project problem is reported first, because it is the one the user
    most likely needs to fix.
    """
    if not project.identified:
        return project.code or "project_invalid"
    if not global_config.cloud.enabled:
        return "cloud_disabled"
    if not project.allow_cloud:
        return "allow_cloud_false"
    return ""


def identify_request(
    global_config: GlobalConfig,
    project_id: str | None,
    *,
    registry: Path | None = None,
) -> RequestContext:
    """Resolve the request's project and decide its route. Never raises.

    `project_id` is None for the plain `/v1/...` endpoints. Any problem leaves
    the project unidentified: confidential, cloud blocked, served locally.
    """
    project = resolve_project(project_id, registry=registry)
    code = cloud_block_code(global_config, project)
    # M4: the local model serves every request, whatever the cloud decision.
    return RequestContext(project=project, cloud_allowed=not code, cloud_block_code=code)
