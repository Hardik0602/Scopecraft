"""Web approval: page content and headers, Origin and CSRF checks, notification text."""

from __future__ import annotations

import asyncio
import io
import re
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from scopecraft.config.models import GlobalConfig
from scopecraft.proxy.app import create_app
from scopecraft.proxy.approval import ApprovalInfo, ApprovalQueue, PendingApproval
from scopecraft.proxy.approval_web import (
    MAX_FORM_BYTES,
    SECURITY_HEADERS,
    WebApprover,
    allowed_origins,
)
from scopecraft.proxy.cloud_route import CloudRuntime

pytestmark = pytest.mark.anyio

BASE = "http://127.0.0.1:8787"
ORIGIN = {"Origin": BASE}
FORM = {"Content-Type": "application/x-www-form-urlencoded"}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _info(**overrides: Any) -> ApprovalInfo:
    data: dict[str, Any] = {
        "project_id": "acme-widget-1a2b",
        "project_name": "Acme <Widgets>",
        "models": ("openai/gpt-oss-120b",),
        "trigger": "complex_architecture",
        "est_tokens": 2048,
        "counts": {"TABLE": 1},
        "payload": {
            "messages": [
                {"role": "user", "content": "Review <TABLE_1> </pre><script>alert(1)</script>"},
                {"role": "tool", "content": "x‮evil\x1b[2J"},
            ]
        },
    }
    data.update(overrides)
    return ApprovalInfo(**data)


class Setup:
    def __init__(self, mode: str = "web", token: str = "") -> None:
        cfg = GlobalConfig.model_validate(
            {"cloud": {"approvalMode": mode}, "proxy": {"localToken": token}}
        )
        runtime = CloudRuntime.build(cfg, key=None, read_env_key=False)
        self.queue = runtime.approvals
        self.notes: list[str] = []
        self.out = io.StringIO()
        self.web = WebApprover(self.queue, base_url=BASE, notify=self.notes.append, out=self.out)
        self.web.start()
        self.app = create_app(cfg, cloud=runtime)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url=BASE)


@pytest.fixture
async def setup() -> AsyncIterator[Setup]:
    yield Setup()


async def _pending(s: Setup, **info: Any) -> tuple[asyncio.Task[str], PendingApproval]:
    task = asyncio.create_task(s.queue.ask(_info(**info)))
    while not s.queue.pending():
        await asyncio.sleep(0)
    return task, s.queue.pending()[0]


def _form(
    p: PendingApproval, decision: str, csrf: str | None = None, code: str | None = None
) -> str:
    body = f"csrf={csrf if csrf is not None else p.csrf}&decision={decision}"
    if decision == "approve":
        body += f"&code={code if code is not None else p.code}"
    return body


async def test_notification_and_terminal_line_name_only_id_and_url(setup: Setup) -> None:
    task, p = await _pending(setup)
    url = f"{BASE}/approve/{p.id}"
    assert setup.notes == [f"Cloud request from acme-widget-1a2b waits for you: {url}"]
    assert url in setup.out.getvalue()
    # The code is in the terminal only, never in the notification.
    assert p.code in setup.out.getvalue() and p.code not in setup.notes[0]
    for text in (setup.notes[0], setup.out.getvalue()):
        assert "TABLE" not in text and "Widgets" not in text
    setup.queue.decide(p.id, False)
    await task


async def test_page_shows_everything_escaped_with_strict_headers(setup: Setup) -> None:
    task, p = await _pending(setup)
    async with setup.client() as c:
        r = await c.get(f"/approve/{p.id}")
    assert r.status_code == 200
    for name, value in SECURITY_HEADERS.items():
        assert r.headers[name] == value
    assert "default-src 'none'" in r.headers["content-security-policy"]
    page = r.text
    assert "Acme &lt;Widgets&gt; (acme-widget-1a2b)" in page
    assert "openai/gpt-oss-120b" in page and "about 2048 tokens" in page
    assert "&lt;TABLE_1&gt;" in page
    assert "<script>" not in page and "&lt;/pre&gt;&lt;script&gt;" in page
    assert "‮" not in page and "\x1b" not in page and "\\u202e" in page
    assert page.count(f'value="{p.csrf}"') == 4
    # No external resource of any kind: no URLs other than the proxy's own paths.
    assert not re.search(r"(src|href)=\"?https?://", page)
    assert "<script" not in page and "<link" not in page and "<img" not in page
    setup.queue.decide(p.id, False)
    await task


async def test_approve_through_the_page(setup: Setup) -> None:
    task, p = await _pending(setup)
    async with setup.client() as c:
        r = await c.post(
            f"/approve/{p.id}", content=_form(p, "approve"), headers={**FORM, **ORIGIN}
        )
    assert r.status_code == 200 and "Approved: sending" in r.text
    assert await task == "approved"


async def test_deny_through_the_page(setup: Setup) -> None:
    task, p = await _pending(setup)
    async with setup.client() as c:
        r = await c.post(f"/approve/{p.id}", content=_form(p, "deny"), headers={**FORM, **ORIGIN})
    assert "Denied: nothing was sent" in r.text
    assert await task == "denied"


@pytest.mark.parametrize(
    "origin",
    [
        None,
        "null",
        "http://evil.example",
        "http://127.0.0.1:9999",
        "https://127.0.0.1:8787",
        "http://127.0.0.1.evil.example:8787",
        "http://127.0.0.1:8787/path",
    ],
)
async def test_cross_site_or_missing_origin_is_refused(setup: Setup, origin: str | None) -> None:
    task, p = await _pending(setup)
    headers = dict(FORM)
    if origin is not None:
        headers["Origin"] = origin
    async with setup.client() as c:
        r = await c.post(f"/approve/{p.id}", content=_form(p, "approve"), headers=headers)
    assert r.status_code == 403 and "Origin check" in r.text
    assert not task.done() and setup.queue.get(p.id) is p
    setup.queue.decide(p.id, False)
    assert await task == "denied"


@pytest.mark.parametrize("origin", ["http://localhost:8787", "http://[::1]:8787"])
async def test_other_loopback_names_are_the_same_origin(setup: Setup, origin: str) -> None:
    task, p = await _pending(setup)
    async with setup.client() as c:
        r = await c.post(
            f"/approve/{p.id}", content=_form(p, "approve"), headers={**FORM, "Origin": origin}
        )
    assert r.status_code == 200
    assert await task == "approved"


@pytest.mark.parametrize("csrf", ["", "wrong", "x" * 32])
async def test_wrong_csrf_token_is_refused(setup: Setup, csrf: str) -> None:
    task, p = await _pending(setup)
    async with setup.client() as c:
        r = await c.post(
            f"/approve/{p.id}", content=_form(p, "approve", csrf), headers={**FORM, **ORIGIN}
        )
    assert r.status_code == 403 and "CSRF" in r.text
    assert not task.done()
    setup.queue.decide(p.id, False)
    await task


async def test_another_records_token_does_not_work(setup: Setup) -> None:
    task1, p1 = await _pending(setup)
    task2 = asyncio.create_task(setup.queue.ask(_info()))
    while len(setup.queue.pending()) < 2:
        await asyncio.sleep(0)
    p2 = setup.queue.pending()[1]
    async with setup.client() as c:
        r = await c.post(
            f"/approve/{p2.id}", content=_form(p1, "approve"), headers={**FORM, **ORIGIN}
        )
    assert r.status_code == 403
    for p in (p1, p2):
        setup.queue.decide(p.id, False)
    assert list(await asyncio.gather(task1, task2)) == ["denied", "denied"]


@pytest.mark.parametrize(
    ("body", "content_type"),
    [
        ("decision=approve", FORM["Content-Type"]),
        ("csrf=X&decision=maybe", FORM["Content-Type"]),
        ('{"decision": "approve"}', "application/json"),
        ("csrf=X&decision=approve&decision=deny", FORM["Content-Type"]),
        ("csrf=" + "a" * (MAX_FORM_BYTES + 10) + "&decision=approve", FORM["Content-Type"]),
    ],
)
async def test_bad_forms_are_refused(setup: Setup, body: str, content_type: str) -> None:
    task, p = await _pending(setup)
    body = body.replace("csrf=X", f"csrf={p.csrf}")
    async with setup.client() as c:
        r = await c.post(
            f"/approve/{p.id}", content=body, headers={"Content-Type": content_type, **ORIGIN}
        )
    assert r.status_code == 403
    assert not task.done()
    setup.queue.decide(p.id, False)
    await task


async def test_answered_or_expired_page_is_gone(setup: Setup) -> None:
    task, p = await _pending(setup)
    setup.queue.decide(p.id, False)
    await task
    async with setup.client() as c:
        get = await c.get(f"/approve/{p.id}")
        post = await c.post(
            f"/approve/{p.id}", content=_form(p, "approve"), headers={**FORM, **ORIGIN}
        )
        unknown = await c.get("/approve/not-a-real-id")
    assert get.status_code == post.status_code == unknown.status_code == 404
    assert "already answered or timed out" in get.text


async def test_list_page(setup: Setup) -> None:
    async with setup.client() as c:
        empty = await c.get("/approve")
        task, p = await _pending(setup)
        listed = await c.get("/approve")
    assert "No cloud request is waiting" in empty.text
    assert f'href="/approve/{p.id}"' in listed.text
    assert listed.headers["content-security-policy"] == SECURITY_HEADERS["Content-Security-Policy"]
    setup.queue.decide(p.id, False)
    await task


async def test_host_check_applies_to_the_page(setup: Setup) -> None:
    task, p = await _pending(setup)
    async with setup.client() as c:
        r = await c.get(f"/approve/{p.id}", headers={"Host": "evil.example:8787"})
    assert r.status_code == 403
    setup.queue.decide(p.id, False)
    await task


async def test_page_works_without_the_local_token() -> None:
    s = Setup(token="local-FAKE-token-001")
    task, p = await _pending(s)
    async with s.client() as c:
        assert (await c.get(f"/approve/{p.id}")).status_code == 200
        assert (await c.post("/v1/chat/completions", json={})).status_code == 401
    s.queue.decide(p.id, False)
    await task


async def test_no_pages_in_terminal_mode() -> None:
    s = Setup(mode="terminal")
    async with s.client() as c:
        assert (await c.get("/approve")).status_code == 404


async def test_failing_notifier_still_prints_the_url() -> None:
    queue = ApprovalQueue(required=True, timeout_seconds=0.05)
    out = io.StringIO()

    def broken(_message: str) -> None:
        raise OSError("no notification center")

    WebApprover(queue, base_url=BASE, notify=broken, out=out).start()
    assert await queue.ask(_info()) == "timeout"
    assert "/approve/" in out.getvalue()


def test_allowed_origins() -> None:
    origins = allowed_origins(8787, frozenset({"127.0.0.1", "localhost", "::1"}))
    assert origins == {"http://127.0.0.1:8787", "http://localhost:8787", "http://[::1]:8787"}


def test_macos_notify_passes_the_text_as_an_argument(monkeypatch: pytest.MonkeyPatch) -> None:
    from scopecraft.proxy import approval_web

    calls: list[list[str]] = []
    monkeypatch.setattr("scopecraft.proxy.approval_web.sys.platform", "darwin")
    monkeypatch.setattr(
        "scopecraft.proxy.approval_web.shutil.which", lambda _n: "/usr/bin/osascript"
    )
    monkeypatch.setattr(
        "scopecraft.proxy.approval_web.subprocess.Popen", lambda args, **_k: calls.append(args)
    )
    approval_web.macos_notify('x" & do shell script "touch /tmp/pwned" & "')
    script = " ".join(calls[0][1:-1])
    assert "touch" not in script and "item 1 of argv" in script
    assert calls[0][-1].startswith('x" & do shell script')


# --- approval code (security review M6, finding 1) -------------------------------------


def test_codes_are_random_and_unambiguous() -> None:
    from scopecraft.proxy.approval import APPROVAL_CODE_ALPHABET, new_approval_code

    codes = {new_approval_code() for _ in range(200)}
    assert len(codes) == 200
    assert all(len(c) == 6 and set(c) <= set(APPROVAL_CODE_ALPHABET) for c in codes)
    assert not set("01OIL") & set(APPROVAL_CODE_ALPHABET)


async def test_the_code_is_never_on_a_page(setup: Setup) -> None:
    task, p = await _pending(setup)
    async with setup.client() as c:
        page = await c.get(f"/approve/{p.id}")
        listing = await c.get("/approve")
    assert p.code not in page.text and p.code not in listing.text
    assert "name=code required" in page.text
    setup.queue.decide(p.id, False)
    await task


@pytest.mark.parametrize("code", ["", "ZZZZZZ", "wrong"])
async def test_a_local_program_without_the_code_cannot_approve(setup: Setup, code: str) -> None:
    # Everything a local program can get: the list, the page (CSRF token) and any Origin.
    task, p = await _pending(setup)
    async with setup.client() as c:
        listing = await c.get("/approve")
        assert p.id in listing.text
        page = await c.get(f"/approve/{p.id}")
        assert p.csrf in page.text
        r = await c.post(
            f"/approve/{p.id}", content=_form(p, "approve", code=code), headers={**FORM, **ORIGIN}
        )
    assert r.status_code == 403 and "terminal (4 attempts left)" in r.text
    assert not task.done() and setup.queue.get(p.id) is p
    setup.queue.decide(p.id, False)
    assert await task == "denied"


async def test_a_missing_code_field_cannot_approve(setup: Setup) -> None:
    task, p = await _pending(setup)
    async with setup.client() as c:
        r = await c.post(
            f"/approve/{p.id}",
            content=f"csrf={p.csrf}&decision=approve",
            headers={**FORM, **ORIGIN},
        )
    assert r.status_code == 403 and not task.done()
    setup.queue.decide(p.id, False)
    await task


async def test_five_wrong_codes_deny_the_request(setup: Setup) -> None:
    task, p = await _pending(setup)
    async with setup.client() as c:
        for _ in range(4):
            r = await c.post(
                f"/approve/{p.id}",
                content=_form(p, "approve", code="ZZZZZZ"),
                headers={**FORM, **ORIGIN},
            )
            assert r.status_code == 403
        last = await c.post(
            f"/approve/{p.id}",
            content=_form(p, "approve", code="ZZZZZZ"),
            headers={**FORM, **ORIGIN},
        )
        # Even the right code is too late now.
        after = await c.post(
            f"/approve/{p.id}", content=_form(p, "approve"), headers={**FORM, **ORIGIN}
        )
    assert "denied and nothing was sent" in last.text
    assert after.status_code == 404
    assert await task == "denied"


@pytest.mark.parametrize("variant", ["lower", "dashed"])
async def test_the_code_ignores_case_spaces_and_dashes(setup: Setup, variant: str) -> None:
    task, p = await _pending(setup)
    typed = p.code.lower() if variant == "lower" else f"{p.code[:3]}-{p.code[3:]}"
    async with setup.client() as c:
        r = await c.post(
            f"/approve/{p.id}", content=_form(p, "approve", code=typed), headers={**FORM, **ORIGIN}
        )
    assert r.status_code == 200
    assert await task == "approved"


async def test_deny_needs_no_code(setup: Setup) -> None:
    task, p = await _pending(setup)
    async with setup.client() as c:
        r = await c.post(
            f"/approve/{p.id}", content=f"csrf={p.csrf}&decision=deny", headers={**FORM, **ORIGIN}
        )
    assert r.status_code == 200
    assert await task == "denied"


def test_web_front_end_writes_to_stdout_by_default(capsys: pytest.CaptureFixture[str]) -> None:
    # stderr may be redirected to a log file other programs can read; the code is not.
    loop = asyncio.new_event_loop()
    try:
        queue = ApprovalQueue(required=True, timeout_seconds=1)
        web = WebApprover(queue, base_url=BASE, notify=lambda _m: None)
        pending = PendingApproval("id1", "csrf", _info(), 0.0, 1.0, loop.create_future())
        web.on_new(pending)
    finally:
        loop.close()
    out, err = capsys.readouterr()
    assert pending.code in out and pending.code not in err


async def test_a_terminal_that_cannot_show_the_code_is_an_approval_error() -> None:
    # Security re-review (M6): nobody could approve, so answer at once instead of a timeout.
    class Broken(io.StringIO):
        def write(self, _s: str) -> int:
            raise OSError("terminal gone")

    queue = ApprovalQueue(required=True, timeout_seconds=5)
    notes: list[str] = []
    WebApprover(queue, base_url=BASE, notify=notes.append, out=Broken()).start()
    assert await queue.ask(_info()) == "error"
    assert queue.pending() == []


async def test_page_shows_the_redaction_settings_escaped(setup: Setup) -> None:
    """M9 threat review F2 (a)."""
    task, p = await _pending(
        setup, settings=("redaction: confidential project; profile /tmp/<odd>.yaml: 4 terms",)
    )
    async with setup.client() as c:
        page = (await c.get(f"/approve/{p.id}")).text
    assert "<dt>Settings</dt><dd>redaction: confidential project; profile /tmp/&lt;odd&gt;" in page
    setup.queue.decide(p.id, False)
    await task
