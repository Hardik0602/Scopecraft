"""The proxy's own answer to `/sc-models` in a chat.

The reply lists the models this proxy was started with and says how to change them. It
is built here from settings only: no model is asked, nothing is sent anywhere, and the
user's text is never echoed. It is read-only on purpose: chat text (which a tool result
or a document could imitate) never changes where requests go. Settings change only with
`scopecraft models set` (or an edit of config.yaml) and a proxy restart.
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

from fastapi.responses import JSONResponse, Response, StreamingResponse

from scopecraft.config.models import GlobalConfig
from scopecraft.opencode_config import MODEL_KEY, SECOND_MODEL_KEY

#: The `model` field of the reply (OpenCode shows the model it asked for anyway).
REPLY_MODEL = "scopecraft-proxy"


def models_info_text(
    config: GlobalConfig, *, cloud_allowed: bool, block_code: str, key_present: bool
) -> str:
    """The markdown answer: the three models, cloud state for this project, how to change."""
    local = config.local
    cloud = config.cloud
    second = f"`{local.second_model}`" if local.second_model else "not set"
    fallbacks = (
        f" (then {', '.join(f'`{m}`' for m in cloud.fallback_models)})"
        if cloud.fallback_models
        else ""
    )
    if not cloud.enabled:
        cloud_state = "off for every project (`cloud.enabled: false`)"
    elif not cloud.configured:
        cloud_state = "not set up, so everything stays local"
    elif not cloud_allowed:
        cloud_state = f"blocked for this project (reason: `{block_code}`)"
    elif not key_present:
        cloud_state = "allowed for this project, but the proxy has no key, so it is not used"
    elif cloud.require_approval:
        cloud_state = "allowed for this project, after your approval of each request"
    else:
        # Never claim an approval step that is turned off.
        cloud_state = "allowed for this project, WITHOUT approval (`cloud.requireApproval: false`)"
    return (
        "**Scopecraft models** (as this proxy was started)\n\n"
        f"- Main local model: `{local.model}` (`{MODEL_KEY}` in the model list)\n"
        f"- Second local model: {second}"
        + (f" (`{SECOND_MODEL_KEY}` in the model list)" if local.second_model else "")
        + "\n"
        + (
            f"- Cloud model: `{cloud.model}`{fallbacks} ({cloud.provider_label}); "
            f"cloud {cloud_state}\n\n"
            if cloud.configured
            else f"- Cloud model: none; cloud {cloud_state}\n\n"
        )
        + "To change them, run `scopecraft models set` in Terminal (not in this chat), then "
        "stop the proxy (Ctrl-C) and start it again with `scopecraft proxy start`, and "
        "start a new chat. This chat command changes nothing.\n"
    )


def proxy_reply(text: str, *, stream: bool, headers: dict[str, str]) -> Response:
    """`text` as an OpenAI-style chat completion, streamed (SSE) or as one JSON body."""
    reply_id = f"chatcmpl-scopecraft-{uuid.uuid4().hex[:12]}"
    created = int(time.time())
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    if not stream:
        body: dict[str, Any] = {
            "id": reply_id,
            "object": "chat.completion",
            "created": created,
            "model": REPLY_MODEL,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": text},
                    "finish_reason": "stop",
                }
            ],
            "usage": usage,
        }
        return JSONResponse(body, headers=headers)

    def chunk(delta: dict[str, Any], finish: str | None, **extra: Any) -> str:
        data = {
            "id": reply_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": REPLY_MODEL,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            **extra,
        }
        return f"data: {json.dumps(data)}\n\n"

    events = [
        chunk({"role": "assistant", "content": text}, None),
        chunk({}, "stop", usage=usage),
        "data: [DONE]\n\n",
    ]
    return StreamingResponse(iter(events), media_type="text/event-stream", headers=headers)
