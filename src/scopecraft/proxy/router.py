"""Project identification and routing for proxy requests (guide 6a, 7.4).

Every request is matched to a project before any routing decision. The project
id comes from the URL (`/p/<projectId>/v1/...`); requests without it are served
locally only. `project.json` is read again on every request, so a settings
change takes effect on the next request without a proxy restart.

The request context records whether cloud is allowed and, if not, why, as a
short code that is safe to log and to return in a response header.
`decide_route` then applies the routing rules (guide 7.4) to the request body:

* `user_request`: the latest user message starts with the `/cloud` marker;
* `context_overflow`: the estimated prompt is larger than `local.maxContextTokens`;
* `complex_architecture`: the latest user message matches one of
  `cloud.complexArchitecturePatterns` (case-insensitive regexes);
* `local_error`: decided later, after the local call fails before any output;
  the decision only says whether that fallback is possible.

Content triggers read the latest user message only, never the system prompt,
tool output or earlier history (Q3). The marker is removed from every user
message before the body goes anywhere.

When the cloud is chosen but blocked, an explicit or unavoidable trigger
(`user_request`, `context_overflow`) refuses the request with a clear error; a
keyword match (`complex_architecture`) stays local, and `local_error` returns
the local error. The block code is always reported, so nothing falls back
silently.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from scopecraft.config.loader import ProjectContext, cloud_models
from scopecraft.config.models import GlobalConfig, Trigger
from scopecraft.config.registry import resolve_project
from scopecraft.proxy.upstream import estimate_prompt_tokens

Route = Literal["local", "cloud"]


@dataclass(frozen=True)
class RequestContext:
    """What the proxy knows about one request's project, and where it goes."""

    project: ProjectContext
    cloud_allowed: bool
    # Short code why cloud is blocked ("" when allowed); one of util/logging VOCABULARY.
    cloud_block_code: str
    route: Route = "local"
    # A longer explanation for the agent when the block code alone does not say what
    # to do (settings_weakened: what got weaker and how to accept it). No content.
    block_detail: str = ""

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
    and the project's `allowCloud` is true (guide §6 merge rules), and one of the
    configured cloud models is in the project's `allowedCloudModels`. When several
    fail, the project problem is reported first, because it is the one the user
    most likely needs to fix.
    """
    if not project.identified:
        return project.code or "project_invalid"
    if not global_config.cloud.enabled:
        return "cloud_disabled"
    if not project.allow_cloud:
        return "allow_cloud_false"
    if not cloud_models(global_config, project):
        return "no_allowed_model"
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
    # The route is decided per request body by `decide_route`.
    return RequestContext(project=project, cloud_allowed=not code, cloud_block_code=code)


# --- routing rules (guide 7.4) -------------------------------------------------------

#: A latest user message starting with this word asks for the cloud (`user_request`).
CLOUD_MARKER = "/cloud"
_MARKER_RE = re.compile(r"^(\s*)" + re.escape(CLOUD_MARKER) + r"(?:\s+|$)")

#: A chat message starting with this gets the model settings from the proxy itself, with
#: no model call (D23). Not `/models`: OpenCode may use that name for its own command.
MODELS_MARKER = "/sc-models"
_MODELS_RE = re.compile(r"^\s*" + re.escape(MODELS_MARKER) + r"(?:\s|$)")

#: Triggers that refuse the request when the cloud is chosen but blocked.
REFUSING_TRIGGERS: frozenset[Trigger] = frozenset({"user_request", "context_overflow"})


@dataclass(frozen=True)
class RouteDecision:
    """Where one chat request goes first, and why.

    `body` is the request with the `/cloud` marker removed (a copy when it
    changed; the caller's dict is never modified). When `refuse` is true the
    request must be answered with an error and sent nowhere; `message` says why.
    """

    route: Route
    trigger: Trigger | None
    body: dict[str, Any]
    block_code: str
    refuse: bool
    # True when a local failure before any output may be retried in the cloud.
    cloud_on_local_error: bool
    est_prompt_tokens: int
    message: str = ""


def latest_user_index(messages: object) -> int | None:
    """Index of the last message with role `user`, or None."""
    if not isinstance(messages, list):
        return None
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if isinstance(message, dict) and message.get("role") == "user":
            return index
    return None


def message_text(message: object) -> str:
    """The text of a message: its string content, or its `text` parts joined by newlines."""
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        texts = [
            part["text"]
            for part in content
            if isinstance(part, dict)
            and part.get("type") == "text"
            and isinstance(part.get("text"), str)
        ]
        return "\n".join(texts)
    return ""


def _has_marker(message: object, pattern: re.Pattern[str] = _MARKER_RE) -> bool:
    if not isinstance(message, dict):
        return False
    content = message.get("content")
    if isinstance(content, str):
        return pattern.match(content) is not None
    if isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                text = part.get("text")
                # Only the first text part can carry the marker.
                return isinstance(text, str) and pattern.match(text) is not None
    return False


def asks_models_info(body: dict[str, Any]) -> bool:
    """True when the user's message that ends the request starts with `/sc-models`.

    Only the last message counts, and only when the user wrote it: a `/sc-models` in an
    older message, a tool result or a file the assistant read never triggers it.
    """
    messages = body.get("messages")
    index = latest_user_index(messages)
    if not isinstance(messages, list) or index is None or index != len(messages) - 1:
        return False
    return _has_marker(messages[index], _MODELS_RE)


def _strip_marker_text(text: str) -> str:
    return _MARKER_RE.sub(r"\1", text, count=1)


def _strip_marker(message: dict[str, Any]) -> dict[str, Any]:
    content = message.get("content")
    if isinstance(content, str):
        return {**message, "content": _strip_marker_text(content)}
    parts = copy.deepcopy(content) if isinstance(content, list) else content
    if isinstance(parts, list):
        for part in parts:
            if isinstance(part, dict) and part.get("type") == "text":
                if isinstance(part.get("text"), str):
                    part["text"] = _strip_marker_text(part["text"])
                break
    return {**message, "content": parts}


def strip_cloud_markers(body: dict[str, Any]) -> dict[str, Any]:
    """Return `body` with the leading `/cloud` marker removed from every user message.

    Earlier user messages keep their marker in the agent's history, so it is
    removed everywhere, not only from the latest one. Returns `body` itself
    when nothing changes.
    """
    messages = body.get("messages")
    if not isinstance(messages, list):
        return body
    changed = False
    out: list[Any] = []
    for message in messages:
        if isinstance(message, dict) and message.get("role") == "user" and _has_marker(message):
            out.append(_strip_marker(message))
            changed = True
        else:
            out.append(message)
    return {**body, "messages": out} if changed else body


def matches_architecture(text: str, patterns: list[str]) -> bool:
    """True if any pattern (a case-insensitive regex) is found in `text`."""
    return any(re.search(pattern, text, re.IGNORECASE) for pattern in patterns)


def _refusal(trigger: Trigger, code: str, est: int, max_context: int, detail: str = "") -> str:
    why = f"the cloud is blocked for this request (reason: {code})"
    if detail:
        why = f"{why}: {detail}"
    if trigger == "user_request":
        return f"scopecraft proxy: the message asks for the cloud with {CLOUD_MARKER}, but {why}."
    return (
        f"scopecraft proxy: the request is about {est} tokens, more than "
        f"local.maxContextTokens ({max_context}), and {why}. Start a new session or "
        "compact this one."
    )


def decide_route(
    global_config: GlobalConfig,
    ctx: RequestContext,
    body: dict[str, Any],
    *,
    key_present: bool = True,
    background: bool = False,
) -> RouteDecision:
    """Apply the routing rules to one chat request. Never raises.

    `key_present` is False when the cloud key variable is not set; the cloud is
    then blocked with `cloud_no_key`, like any other block.

    `background` marks a hidden agent's request (title, summary, compaction: the
    `loaded` model, M10b). It carries the user's latest message, but `/cloud` and the
    complex-architecture keywords are the user's wish for *their* request, so here they
    are ignored (the marker is still removed); only the size rule can choose the cloud,
    with the usual redaction and approval (D23, user decision 2026-12-06).
    """
    cloud = global_config.cloud
    enabled = set(cloud.triggers)
    block = ctx.cloud_block_code if not ctx.cloud_allowed else ""
    if not block and not key_present:
        block = "cloud_no_key"

    messages = body.get("messages")
    index = latest_user_index(messages)
    latest = messages[index] if isinstance(messages, list) and index is not None else None
    asked = _has_marker(latest) and not background

    clean = strip_cloud_markers(body)
    est = estimate_prompt_tokens(clean)
    max_context = global_config.local.max_context_tokens
    detail = ctx.block_detail if block == ctx.cloud_block_code else ""

    trigger: Trigger | None = None
    if asked and "user_request" in enabled:
        trigger = "user_request"
    elif est > max_context and "context_overflow" in enabled:
        trigger = "context_overflow"
    elif (
        not background
        and "complex_architecture" in enabled
        and matches_architecture(message_text(latest), cloud.complex_architecture_patterns)
    ):
        trigger = "complex_architecture"

    # A background request (title, summary, ...) never falls back to the cloud: decided
    # here, not only by the caller (security review of a44c35e..d29465d, finding 3).
    on_local_error = "local_error" in enabled and not block and not background

    def decision(route: Route, *, refuse: bool = False, message: str = "") -> RouteDecision:
        return RouteDecision(
            route=route,
            trigger=trigger,
            body=clean,
            block_code=block,
            refuse=refuse,
            cloud_on_local_error=on_local_error and route == "local" and not refuse,
            est_prompt_tokens=est,
            message=message,
        )

    if asked and trigger is None:
        # The user asked for the cloud, but the trigger is turned off: say so.
        trigger = "user_request"
        block = block or "trigger_disabled"
        return decision(
            "local",
            refuse=True,
            message=_refusal("user_request", block, est, max_context, detail),
        )
    if trigger is None:
        return decision("local")
    if not block:
        return decision("cloud")
    if trigger in REFUSING_TRIGGERS:
        return decision(
            "local", refuse=True, message=_refusal(trigger, block, est, max_context, detail)
        )
    return decision("local")
