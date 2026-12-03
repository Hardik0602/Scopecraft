"""Redaction glue for the cloud route (guide 7.4a, 7.6).

Between the routing decision and the cloud client, a request goes through:

1. `check_map_ignored`: the project's redaction map holds every confidential
   original seen in the project. If it sits inside a git working tree and git
   does not ignore it, it could be committed, so the cloud route is blocked
   (`redaction_map_not_ignored`) until it is ignored. Outside a git tree there
   is nothing to check.
2. `redact_for_cloud` (M5): every message part, tool call, tool result and tool
   definition is redacted, the map is saved, and the second secrets pass runs.
   It takes a blocking file lock, so it runs in a worker thread, with the wait
   bounded by `redaction.mapLockTimeoutSeconds`.
3. The prompt is sized: characters / 4, times `cloud.tokenEstimateFactor`
   (default 1.0: chars/4 was 16% to 21% high for real agent requests and 8% to
   18% low for plain prose, M6). That is what
   the limiter checks and reserves. The requested answer length is left as the
   agent sent it: Groq does not reserve `max_tokens` against its per-minute
   limit, it counts the tokens used (M6 spike), and the reservation is
   corrected to the provider's usage afterwards.
4. A digest of the project id and the redacted payload identifies the request
   for approval and its de-duplication (Q7).

Replies come back through `restore_reply` (non-streamed) or `StreamRestorer`
(streamed). Only placeholders this request sent are restored; any other one
becomes `[unknown: KIND_n]` and is counted. In text that is only noticed, but
in tool-call arguments it would be written into the user's files by the agent
(an edit with `<FIELD_3>`), so such a reply is refused
(`cloud_reply_unknown_placeholder`).

Every failure raises `RedactionBlocked` or `CloudReplyBlocked`; the caller sends
nothing (before the call) or ends the reply with an error (after it).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scopecraft.config.loader import EffectiveConfig
from scopecraft.proxy.upstream import estimate_prompt_tokens
from scopecraft.redaction.engine import (
    REASON_MAP_NOT_IGNORED,
    REASON_MAP_OUTSIDE_PROJECT,
    RedactionBlocked,
    redact_for_cloud,
    restore_response,
)
from scopecraft.redaction.mapping import RedactionMap, allowed_map_folder, map_inside
from scopecraft.redaction.profile import RedactionProfile
from scopecraft.redaction.stream import ChunkRestorer
from scopecraft.util import childenv, paths
from scopecraft.util.paths import PROJECT_DIR_NAME as PROJECT_DIR

#: Seconds `git check-ignore` may take before the check fails closed.
GIT_CHECK_SECONDS = 10

#: How an unknown placeholder looks after restore (see `engine.unknown_marker`).
_UNKNOWN_PREFIX = "[unknown: "


class CloudReplyBlocked(Exception):
    """A cloud reply that must not reach the agent. `code` is safe to log."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class PreparedCloud:
    """A redacted request ready for the cloud client, and what restores its reply."""

    payload: dict[str, Any]
    mapping: RedactionMap
    counts: dict[str, int]
    # The prompt estimate times `cloud.tokenEstimateFactor`: what the limiter reserves.
    est_tokens: int
    digest: str
    # The profile the payload was redacted with (see RedactionResult.profile).
    profile: RedactionProfile | None = None


def check_map_inside_project(effective: EffectiveConfig) -> None:
    """Block unless the map, after resolving links, is inside the project's `.scopecraft/`.

    The map holds every confidential original seen in the project, in plain text. The
    agent can edit `redactionMapPath` in project.json; without this it could move the map
    into a cloud-synced folder or anywhere else it can read (M9 security review 4,
    finding 2). A `.scopecraft` folder that is itself a link is refused too (review 5,
    finding 1). `scopecraft init` writes `./.scopecraft/redaction.map.json`.
    `redact_for_cloud` checks again under the map lock, right before writing.
    """
    path = effective.redaction_map
    root = effective.project.root
    if path is None or root is None:
        return  # an unidentified project is blocked by redaction itself
    try:
        allowed = allowed_map_folder(root)
    except (OSError, RuntimeError):  # a link loop, an unreadable folder
        inside = False
    else:
        # `.scopecraft` itself must not be a link: the map would resolve to wherever it
        # points and still look inside (M9 security review 5, finding 1).
        inside = map_inside(path, allowed)
    if not inside:
        raise RedactionBlocked(REASON_MAP_OUTSIDE_PROJECT, map_outside_message(effective))


def scopecraft_folder_is_link(root: Path) -> bool:
    """True when the project's `.scopecraft` is a link (it must be a real folder)."""
    try:
        return (root / PROJECT_DIR).is_symlink()
    except OSError:
        return False


def map_outside_message(effective: EffectiveConfig) -> str:
    """Why the map location is refused, and the fix that applies (review 6, finding 2)."""
    path = effective.redaction_map
    root = effective.project.root
    if root is not None and scopecraft_folder_is_link(root):
        return (
            f"the project's {PROJECT_DIR} folder ({root / PROJECT_DIR}) is a link to another "
            "folder, so the redaction map (every confidential name in plain text) would be "
            f"written there; replace the link with a real {PROJECT_DIR} folder inside the "
            "project (move its files back). Nothing was sent"
        )
    return (
        f"redactionMapPath in project.json points outside the project's {PROJECT_DIR}/ "
        f"folder ({path}); the map holds every confidential name in plain text, so it "
        f"must stay inside it (the default is ./{PROJECT_DIR}/redaction.map.json). "
        "Nothing was sent"
    )


def check_map_ignored(effective: EffectiveConfig) -> None:
    """Block when the project's redaction map is inside a git tree and not ignored."""
    path = effective.redaction_map
    if path is None:
        return  # an unidentified project is blocked by redaction itself
    repo = paths.git_work_tree(path)
    if repo is None:
        return
    git = shutil.which("git")
    blocked = RedactionBlocked(
        REASON_MAP_NOT_IGNORED,
        f"the redaction map {path} is inside the git working tree {repo} and git does not "
        "ignore it, so it could be committed with every confidential name it holds; add "
        f"'{path.name}' (or the folder '.scopecraft/') to {repo}/.gitignore. Nothing was sent",
    )
    if git is None:
        raise blocked
    try:
        result = subprocess.run(
            # The repo's own config must not start a program here (threat review F1).
            [
                git,
                *childenv.PROJECT_GIT_OPTIONS,
                "-C",
                str(repo),
                "check-ignore",
                "-q",
                "--",
                str(path),
            ],
            env=childenv.child_env(),
            capture_output=True,
            timeout=GIT_CHECK_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise blocked from None
    if result.returncode != 0:  # 1 = not ignored, anything else = git could not tell
        raise blocked


def payload_digest(project_id: str, payload: dict[str, Any], restore_key: str = "") -> str:
    """A stable hash of one project's request (for approval de-duplication, Q7).

    `restore_key` is the request mapping's fingerprint: two requests that differ only
    in a secret redact to the same payload (`<SECRET_n>` is numbered per request), and
    must not share one reply, which is restored with the first request's secrets.
    """
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(f"{project_id}\n{restore_key}\n{canonical}".encode()).hexdigest()


def prepare_sync(body: dict[str, Any], effective: EffectiveConfig) -> PreparedCloud:
    """Check the map, redact `body` and size it. Raises RedactionBlocked. Blocking."""
    check_map_inside_project(effective)
    check_map_ignored(effective)
    lock_timeout = float(effective.global_config.redaction.map_lock_timeout_seconds)
    result = redact_for_cloud(body, effective, lock_timeout=lock_timeout)
    payload = result.payload
    factor = effective.global_config.cloud.token_estimate_factor
    est = math.ceil(estimate_prompt_tokens(payload) * factor)
    project_id = effective.project.project_id or ""
    return PreparedCloud(
        payload=payload,
        mapping=result.mapping,
        counts=result.counts,
        est_tokens=est,
        digest=payload_digest(project_id, payload, result.mapping.fingerprint()),
        profile=result.profile,
    )


async def prepare_cloud(body: dict[str, Any], effective: EffectiveConfig) -> PreparedCloud:
    """`prepare_sync` in a worker thread, so the map lock never blocks the event loop."""
    try:
        return await asyncio.to_thread(prepare_sync, body, effective)
    except RedactionBlocked:
        raise
    except Exception as exc:  # fail closed on anything unexpected
        raise RedactionBlocked(
            "redaction_internal_error",
            f"preparing the cloud request failed ({exc.__class__.__name__}); nothing was sent",
        ) from None


def _unknown_in_arguments(value: Any) -> bool:
    """True if any tool-call (or function-call) arguments hold an unknown placeholder."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "arguments" and isinstance(item, str) and _UNKNOWN_PREFIX in item:
                return True
            if _unknown_in_arguments(item):
                return True
    elif isinstance(value, list):
        return any(_unknown_in_arguments(item) for item in value)
    return False


def _unknown_reply(count: int) -> CloudReplyBlocked:
    return CloudReplyBlocked(
        "cloud_reply_unknown_placeholder",
        f"scopecraft proxy: the cloud model wrote {count} placeholder"
        f"{'s' if count != 1 else ''} this request did not send into a tool call, so it "
        "cannot be turned back into real names; the tool call was not passed on. Ask again, "
        "or keep this request local.",
    )


@dataclass
class RestoredReply:
    payload: dict[str, Any]
    unknown: int  # placeholders in the reply that this request did not send


def restore_reply(payload: dict[str, Any], mapping: RedactionMap) -> RestoredReply:
    """Restore a non-streamed reply. Raises CloudReplyBlocked for unknown placeholders
    in tool-call arguments."""
    restored, unknown = restore_response(payload, mapping)
    if unknown and _unknown_in_arguments(restored.get("choices")):
        raise _unknown_reply(len(unknown))
    return RestoredReply(restored, len(unknown))


@dataclass
class StreamRestorer:
    """Restores the chunks of one streamed reply; refuses unknown placeholders in tool calls."""

    mapping: RedactionMap
    _restorer: ChunkRestorer = field(init=False)

    def __post_init__(self) -> None:
        self._restorer = ChunkRestorer(self.mapping)

    @property
    def unknown(self) -> int:
        return len(self._restorer.unknown)

    def _check(self, chunk: dict[str, Any]) -> dict[str, Any]:
        if self._restorer.unknown and _unknown_in_arguments(chunk.get("choices")):
            raise _unknown_reply(self.unknown)
        return chunk

    def restore(self, chunk: dict[str, Any]) -> dict[str, Any]:
        """Restore one chunk. Raises CloudReplyBlocked (the caller ends the stream)."""
        return self._check(self._restorer.restore(chunk))

    def finish(self) -> list[dict[str, Any]]:
        """Chunks with text still held back; call once before `[DONE]`."""
        return [self._check(chunk) for chunk in self._restorer.flush()]
