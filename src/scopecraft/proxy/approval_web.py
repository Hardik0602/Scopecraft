"""Web approval (guide 7.5, `cloud.approvalMode: web`).

Each pending cloud request gets a page at `http://<proxy.listen>/approve/<id>`
showing the same summary and exact redacted payload as the terminal mode, with
Approve and Deny buttons. `GET /approve` lists the requests waiting. A macOS
notification points to the page (project id and URL only); the proxy's
terminal shows the URL and the request's approval code.

The page is served by the proxy on loopback only and protected in layers:

* the proxy's `Host` check (no DNS rebinding) applies as for every endpoint;
* the id in the URL is unguessable and dies with the decision or the timeout;
* a decision is a POST that must carry the record's own CSRF token and an
  `Origin` header naming the proxy itself (`http://127.0.0.1:<port>`,
  `localhost` or `[::1]`); a POST without `Origin`, or from any other page,
  changes nothing, so another web page in the browser cannot approve;
* approving also needs the request's code, printed only in the proxy's
  terminal. Any program running as the user can read the page and send any
  `Origin`, but cannot read that terminal, so it cannot approve (security review
  M6). Five wrong codes deny the request. Deny needs no code;
* strict headers: a Content-Security-Policy that allows no scripts and no
  external resource of any kind (`default-src 'none'`, inline styles only,
  forms only to the proxy itself), no framing, no referrer, no caching;
* payload text is HTML-escaped and control/format characters are shown
  escaped, as in the terminal.

The form body is parsed with the standard library (no new dependency) and
capped in size.
"""

from __future__ import annotations

import contextlib
import hmac
import html
import json
import shutil
import subprocess
import sys
from collections.abc import Callable
from typing import TextIO
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, Response

from scopecraft.proxy.approval import ApprovalQueue, PendingApproval
from scopecraft.proxy.approval_terminal import safe_for_terminal
from scopecraft.util import childenv

#: Longest decision form body the proxy reads.
MAX_FORM_BYTES = 4096
#: Wrong approval codes allowed for one request; the next one denies it.
MAX_CODE_ATTEMPTS = 5

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
        "frame-ancestors 'none'; base-uri 'none'"
    ),
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}

_STYLE = """
body{font:15px/1.45 -apple-system,system-ui,sans-serif;margin:24px;max-width:1100px;
color:#1d1d1f;background:#fff}
h1{font-size:20px}dt{font-weight:600}dd{margin:0 0 8px}
pre{background:#f5f5f7;padding:12px;overflow:auto;white-space:pre-wrap;word-break:break-word;
border:1px solid #d2d2d7;max-height:60vh}
form{display:inline-block;margin:12px 12px 0 0}
button{font-size:16px;padding:8px 20px;cursor:pointer}
.approve{background:#0a7d32;color:#fff;border:0}.deny{background:#b3261e;color:#fff;border:0}
@media (prefers-color-scheme:dark){body{color:#f5f5f7;background:#1d1d1f}
pre{background:#2c2c2e;border-color:#3a3a3c}}
"""


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    text = (
        "<!doctype html><html lang=en><head><meta charset=utf-8>"
        '<meta name=viewport content="width=device-width,initial-scale=1">'
        f"<title>{html.escape(title)}</title><style>{_STYLE}</style></head>"
        f"<body>{body}</body></html>"
    )
    return HTMLResponse(text, status_code=status, headers=SECURITY_HEADERS)


def _e(text: str) -> str:
    return html.escape(safe_for_terminal(text))


def approval_page(pending: PendingApproval, seconds_left: int) -> HTMLResponse:
    """The page for one pending approval."""
    info = pending.info
    counts = ", ".join(f"{n} {kind}" for kind, n in sorted(info.counts.items())) or "none"
    payload = json.dumps(info.payload, indent=2, ensure_ascii=False)
    action = f"/approve/{html.escape(pending.id)}"
    token = html.escape(pending.csrf)
    models = ", then ".join(info.models)

    def form(decision: str, label: str) -> str:
        code = (
            "<label>Code from the proxy terminal: <input name=code required autocomplete=off "
            "autocapitalize=characters spellcheck=false maxlength=12 size=8></label> "
            if decision == "approve"
            else ""
        )
        return (
            f'<form method=post action="{action}">'
            f'<input type=hidden name=csrf value="{token}">'
            f'<input type=hidden name=decision value="{decision}">'
            f'{code}<button class="{decision}" type=submit>{label}</button></form>'
        )

    body = (
        "<h1>Cloud approval</h1><dl>"
        f"<dt>Project</dt><dd>{_e(info.project_name)} ({_e(info.project_id)})</dd>"
        f"<dt>Trigger</dt><dd>{_e(info.trigger)}</dd>"
        f"<dt>Would be sent to</dt><dd>{_e(models)}</dd>"
        + "".join(f"<dt>Settings</dt><dd>{_e(line)}</dd>" for line in info.settings)
        + f"<dt>Size</dt><dd>about {info.est_tokens} tokens; placeholders: {_e(counts)}</dd>"
        f"<dt>Time left</dt><dd>denied automatically about {seconds_left} s after this page "
        "was loaded</dd></dl>"
        f"{form('approve', 'Approve and send')}{form('deny', 'Deny')}"
        f"<h2>Exact redacted payload</h2><pre>{_e(payload)}</pre>"
        f"{form('approve', 'Approve and send')}{form('deny', 'Deny')}"
    )
    return _page("Scopecraft: cloud approval", body)


def list_page(queue: ApprovalQueue) -> HTMLResponse:
    """`GET /approve`: links to every waiting approval."""
    items = "".join(
        f'<li><a href="/approve/{html.escape(p.id)}">{_e(p.info.project_name)} '
        f"({_e(p.info.project_id)}), trigger {_e(p.info.trigger)}, "
        f"{queue.seconds_left(p)} s left</a></li>"
        for p in queue.pending()
    )
    body = "<h1>Cloud approvals waiting</h1>" + (
        f"<ul>{items}</ul>" if items else "<p>No cloud request is waiting.</p>"
    )
    return _page("Scopecraft: cloud approvals", body)


def _gone() -> HTMLResponse:
    return _page(
        "Scopecraft: not waiting",
        "<h1>Not waiting</h1><p>This request was already answered or timed out "
        "(a timeout denies it). Nothing more can be done here.</p>"
        '<p><a href="/approve">Requests still waiting</a></p>',
        status=404,
    )


def _refused(reason: str) -> HTMLResponse:
    return _page(
        "Scopecraft: refused",
        f"<h1>Refused</h1><p>{html.escape(reason)} Nothing was approved.</p>",
        status=403,
    )


def allowed_origins(listen_port: int, hosts: frozenset[str]) -> frozenset[str]:
    """The `Origin` values a decision may come from: the proxy itself, by any loopback name."""
    out = set()
    for host in hosts:
        shown = f"[{host}]" if ":" in host else host
        out.add(f"http://{shown}:{listen_port}")
    return frozenset(out)


def origin_ok(request: Request, origins: frozenset[str]) -> bool:
    origin = request.headers.get("origin", "").strip().lower()
    if not origin or origin == "null":
        return False
    parts = urlsplit(origin)
    return f"{parts.scheme}://{parts.netloc}" in origins and not parts.path.strip("/")


async def _read_form(request: Request) -> dict[str, str] | None:
    if request.headers.get("content-type", "").split(";")[0].strip() != (
        "application/x-www-form-urlencoded"
    ):
        return None
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_FORM_BYTES:
            return None
    try:
        fields = parse_qs(raw.decode("ascii"), strict_parsing=False, max_num_fields=4)
    except (UnicodeDecodeError, ValueError):
        return None
    return {key: values[0] for key, values in fields.items() if len(values) == 1}


def _code_ok(given: str, expected: str) -> bool:
    """Compare the typed code in constant time; case, spaces and dashes are ignored."""
    cleaned = given.upper().replace(" ", "").replace("-", "")
    return hmac.compare_digest(cleaned.encode(), expected.encode())


async def decide(
    request: Request, queue: ApprovalQueue, approval_id: str, origins: frozenset[str]
) -> HTMLResponse:
    """`POST /approve/<id>`: record Approve or Deny after the Origin and CSRF checks."""
    if not origin_ok(request, origins):
        return _refused("The request did not come from this approval page (Origin check).")
    pending = queue.get(approval_id)
    if pending is None:
        return _gone()
    form = await _read_form(request)
    if form is None:
        return _refused("The form could not be read.")
    if not hmac.compare_digest(form.get("csrf", "").encode(), pending.csrf.encode()):
        return _refused("The form's token does not match this request (CSRF check).")
    decision = form.get("decision")
    if decision not in {"approve", "deny"}:
        return _refused("The form named no decision.")
    approved = decision == "approve"
    if approved and not _code_ok(form.get("code", ""), pending.code):
        # The page itself is readable by any local program; the code is only in the
        # proxy's terminal, so a wrong one means someone else may be trying.
        pending.wrong_codes += 1
        left = MAX_CODE_ATTEMPTS - pending.wrong_codes
        if left <= 0:
            queue.decide(approval_id, False)
            return _refused(
                f"The code was wrong {MAX_CODE_ATTEMPTS} times, so the request was denied and "
                "nothing was sent."
            )
        return _refused(
            "The code does not match the one in the proxy's terminal "
            f"({left} attempt{'s' if left != 1 else ''} left)."
        )
    if not queue.decide(approval_id, approved):
        return _gone()
    title = "Approved: sending" if approved else "Denied: nothing was sent"
    return _page(f"Scopecraft: {title}", f"<h1>{title}</h1><p>You can close this page.</p>")


def register_routes(
    app: FastAPI,
    queue: ApprovalQueue,
    *,
    guard: Callable[[Request, str], Response | None],
    origins: frozenset[str],
) -> None:
    """Add `GET /approve`, `GET /approve/<id>` and `POST /approve/<id>` to the proxy app."""

    @app.get("/approve")
    async def approvals_list(request: Request) -> Response:
        if (problem := guard(request, "approve")) is not None:
            return problem
        return list_page(queue)

    @app.get("/approve/{approval_id}")
    async def approval_get(request: Request, approval_id: str) -> Response:
        if (problem := guard(request, "approve")) is not None:
            return problem
        pending = queue.get(approval_id)
        if pending is None:
            return _gone()
        return approval_page(pending, queue.seconds_left(pending))

    @app.post("/approve/{approval_id}")
    async def approval_post(request: Request, approval_id: str) -> Response:
        if (problem := guard(request, "approve")) is not None:
            return problem
        return await decide(request, queue, approval_id, origins)


# --- telling the user -----------------------------------------------------------------


def macos_notify(message: str) -> None:
    """Show a macOS notification; do nothing elsewhere or on any failure.

    The text goes in as an argument, never into the AppleScript source, so it
    cannot change the script.
    """
    osascript = shutil.which("osascript")
    if osascript is None or sys.platform != "darwin":
        return
    script = [
        "-e",
        "on run argv",
        "-e",
        'display notification (item 1 of argv) with title "Scopecraft"',
        "-e",
        "end run",
    ]
    # A fixed program and script; the message is only an argument.
    with contextlib.suppress(OSError):
        subprocess.Popen(
            [osascript, *script, message],
            env=childenv.child_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )


class WebApprover:
    """Front end for `approvalMode: web`: tells the user where the page is.

    The page URL and the approval code go to the proxy's terminal (stdout, not
    stderr, which may be redirected to a log file other programs can read). The
    macOS notification names only the project id and the URL, never the code:
    notifications are stored where other programs of the same user can read them.
    """

    def __init__(
        self,
        queue: ApprovalQueue,
        *,
        base_url: str,
        notify: Callable[[str], None] = macos_notify,
        out: TextIO | None = None,
    ) -> None:
        self._queue = queue
        self._base = base_url.rstrip("/")
        self._notify = notify
        self._out = out or sys.stdout

    def start(self) -> None:
        self._queue.add_front_end(self.on_new)

    def url_for(self, pending: PendingApproval) -> str:
        return f"{self._base}/approve/{pending.id}"

    def on_new(self, pending: PendingApproval) -> None:
        url = self.url_for(pending)
        # If the code cannot be shown, nobody can approve: let the error reach
        # ApprovalQueue.ask, which answers the agent at once ("could not ask for
        # approval") instead of leaving the request to time out.
        self._out.write(
            f"cloud approval waiting for project {pending.info.project_id}: open {url} "
            f"and type the code {pending.code} to approve\n"
        )
        self._out.flush()
        # A failed notification must not block the page: the URL was printed above.
        with contextlib.suppress(Exception):
            self._notify(f"Cloud request from {pending.info.project_id} waits for you: {url}")
