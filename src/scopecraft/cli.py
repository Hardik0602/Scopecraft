"""The `scopecraft` command line."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Annotated

import typer

from scopecraft import __version__
from scopecraft.config.loader import ConfigError, effective_config, load_global, load_project
from scopecraft.config.models import GlobalConfig, split_listen
from scopecraft.doctor import Status, check_local_server, run_doctor
from scopecraft.mcp.server import run_stdio
from scopecraft.proxy.app import TOKEN_HEADER, ProxyStartError, bind_socket, create_app, serve
from scopecraft.proxy.approval_terminal import TerminalApprover
from scopecraft.proxy.approval_web import WebApprover
from scopecraft.proxy.cloud_client import read_key
from scopecraft.proxy.cloud_route import CloudRuntime
from scopecraft.redaction.engine import RedactionBlocked, preview_text
from scopecraft.util import logging as sclog
from scopecraft.vault.index import IndexSummary, SearchIndexError, rebuild_index
from scopecraft.vault.layout import VaultError
from scopecraft.vault.search import format_results, search
from scopecraft.vault.sync import SyncSummary, sync_vault

#: Paths listed by name in a summary line before the rest are only counted.
MAX_LISTED_PATHS = 5

#: Most results `scopecraft vault search -k` shows (the same limit as search.topK).
MAX_CLI_RESULTS = 10

app = typer.Typer(
    name="scopecraft",
    help="Local-first AI assistant for ServiceNow developers.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)


def _show_version(value: bool) -> None:
    if value:
        typer.echo(f"scopecraft {__version__}")
        raise typer.Exit()


@app.callback()
def root(
    version: Annotated[
        bool,
        typer.Option(
            "--version", callback=_show_version, is_eager=True, help="Show the version and exit."
        ),
    ] = False,
) -> None:
    """Local-first AI assistant for ServiceNow developers."""


@app.command()
def doctor(
    project_dir: Annotated[
        Path,
        typer.Option(
            "--project-dir",
            help="Project folder to check (default: the current folder).",
            file_okay=False,
        ),
    ] = Path(),
) -> None:
    """Check config, local model server, cloud key variable, project and registry."""
    checks = run_doctor(project_dir)
    for check in checks:
        typer.echo(check.format())
    failed = sum(1 for c in checks if c.status is Status.FAIL)
    warned = sum(1 for c in checks if c.status is Status.WARN)
    typer.echo(f"\n{failed} failed, {warned} warning(s).")
    if failed:
        raise typer.Exit(code=1)


@app.command("redact-preview")
def redact_preview(
    file: Annotated[
        Path,
        typer.Argument(help="File to redact (a script, a note, a pasted payload).", dir_okay=False),
    ],
    project_dir: Annotated[
        Path,
        typer.Option(
            "--project-dir",
            help="Project whose profile and map to use (default: the current folder).",
            file_okay=False,
        ),
    ] = Path(),
) -> None:
    """Show what a cloud call would send for FILE, after redaction. Changes nothing.

    The redacted text goes to stdout; the summary (profile, map, placeholder counts)
    goes to stderr. If the text would be blocked (for example a secret survived), the
    reason is printed instead of the text and the exit code is 1.
    """
    config = _load_config()
    try:
        text = file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        typer.echo(f"Cannot read {file} ({exc.__class__.__name__}).", err=True)
        raise typer.Exit(code=1) from None
    effective = effective_config(config, load_project(project_dir))
    try:
        result = preview_text(text, effective)
    except RedactionBlocked as exc:
        typer.echo(f"Blocked ({exc.reason}): {exc}", err=True)
        typer.echo("Nothing would be sent to the cloud.", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(result.text, nl=not result.text.endswith("\n"))
    counts = ", ".join(f"{n} {kind}" for kind, n in sorted(result.counts.items())) or "nothing"
    for note in result.notes:
        typer.echo(note, err=True)
    typer.echo(f"replaced: {counts}", err=True)


vault_app = typer.Typer(
    help="Build, index and search the ServiceNow docs vault.",
    no_args_is_help=True,
)
app.add_typer(vault_app, name="vault")


def _load_config() -> GlobalConfig:
    """Load the global config or exit with its error message."""
    try:
        return load_global()
    except ConfigError as exc:
        typer.echo(exc.format(), err=True)
        raise typer.Exit(code=1) from None


def _listed(paths: list[str]) -> str:
    shown = ", ".join(paths[:MAX_LISTED_PATHS])
    more = len(paths) - MAX_LISTED_PATHS
    return f"{shown} and {more} more" if more > 0 else shown


def _size(index: IndexSummary) -> str:
    return f"{index.size_bytes / 1_000_000:.1f} MB"


def _index_notes(index: IndexSummary) -> list[str]:
    """`note:` lines about files an index build or update left out, and why."""
    lines = [f"  note: {notice}" for notice in index.notices]
    if index.not_synced:
        lines.append(
            f"  note: {len(index.not_synced)} file(s) in the release folder were not written by "
            f"the sync, so they are not indexed as official docs: {_listed(index.not_synced)} "
            "(put your own notes in the custom notes folder)"
        )
    if index.unreadable:
        lines.append(
            f"  note: {len(index.unreadable)} note(s) are not UTF-8 or not readable: "
            f"{_listed(index.unreadable)}"
        )
    if index.custom_bad_release:
        lines.append(
            f"  note: {len(index.custom_bad_release)} custom note(s) have a front matter "
            "`release:` that is not a release name or a list of names, so they are not "
            f"indexed: {_listed(index.custom_bad_release)}"
        )
    if index.symlinks:
        lines.append(f"  note: {index.symlinks} symlink(s) skipped")
    return lines


def _print_summary(summary: SyncSummary) -> None:
    typer.echo(
        f"\nSynced release {summary.release} (branch {summary.branch}, "
        f"commit {summary.commit[:12]}) into {summary.release_dir}"
    )
    typer.echo(
        f"  notes:   {summary.added} added, {summary.updated} updated, "
        f"{summary.removed} removed, {summary.unchanged} unchanged ({summary.notes} in total)"
    )
    typer.echo(
        f"  skipped: {len(summary.skipped_empty)} empty, "
        f"{len(summary.skipped_unreadable)} not UTF-8, "
        f"{summary.excluded} by docs.exclude, {summary.ignored} not markdown or symlinks"
    )
    typer.echo(
        f"  links:   {summary.links_converted} converted to vault links, "
        f"{summary.links_left} left as web links"
    )
    if summary.skipped_empty or summary.skipped_unreadable:
        typer.echo("  skipped files are listed in the release folder's .sync-manifest.json")
    index = summary.index
    if index is not None:
        done = (
            "built"
            if index.rebuilt
            else (f"{index.added} added, {index.updated} updated, {index.removed} removed;")
        )
        typer.echo(
            f"  index:   {done} {index.docs_notes} docs notes, {index.custom_notes} custom "
            f"notes, {index.chunks} sections ({_size(index)}) in {index.seconds:.1f} s"
        )
    for notice in summary.notices:
        typer.echo(f"  note: {notice}")
    if index is not None:
        for line in _index_notes(index):
            typer.echo(line)


@vault_app.command("sync")
def vault_sync() -> None:
    """Build or update the Obsidian docs vault and its search index for instance.release."""
    config = _load_config()
    try:
        summary = sync_vault(config, progress=typer.echo)
    except VaultError as exc:
        typer.echo(f"Vault sync failed: {exc}", err=True)
        raise typer.Exit(code=1) from None
    except KeyboardInterrupt:
        typer.echo(
            "\nInterrupted. Run `scopecraft vault sync` again to finish; "
            "notes not yet written are picked up then.",
            err=True,
        )
        raise typer.Exit(code=130) from None
    _print_summary(summary)
    if summary.index_error:
        typer.echo(
            f"\nSearch index not updated: {summary.index_error}\n"
            "The vault is synced. Fix the cause, then run `scopecraft vault reindex`.",
            err=True,
        )
        raise typer.Exit(code=1)


@vault_app.command("reindex")
def vault_reindex(
    release: Annotated[
        str | None,
        typer.Option("--release", help="Release to index (default: instance.release)."),
    ] = None,
) -> None:
    """Rebuild the search index from the notes on disk, including your custom notes.

    Run it after adding, editing or removing notes in the custom notes folder.
    Notes are only read, never changed, so it is safe to run at any time.
    """
    config = _load_config()
    try:
        summary = rebuild_index(config, release, progress=typer.echo)
    except SearchIndexError as exc:
        typer.echo(f"Reindex failed: {exc}", err=True)
        raise typer.Exit(code=1) from None
    except KeyboardInterrupt:
        typer.echo("\nInterrupted. The previous index, if any, is still in use.", err=True)
        raise typer.Exit(code=130) from None
    typer.echo(f"\nRebuilt the search index for release {summary.release} at {summary.index_path}")
    typer.echo(
        f"  notes:   {summary.docs_notes} docs, {summary.custom_notes} custom "
        f"({summary.chunks} sections, {_size(summary)}) in {summary.seconds:.1f} s"
    )
    typer.echo(
        f"  left out: {summary.excluded} by docs.exclude, "
        f"{summary.custom_other_release} custom note(s) for another release"
    )
    for line in _index_notes(summary):
        typer.echo(line)


@vault_app.command("search")
def vault_search(
    query: Annotated[str, typer.Argument(help="Words to look for, e.g. 'GlideAjax getXMLAnswer'.")],
    k: Annotated[
        int | None,
        typer.Option(
            "-k",
            "--results",
            min=1,
            max=MAX_CLI_RESULTS,
            help="Number of results (default: search.topK).",
        ),
    ] = None,
    release: Annotated[
        str | None,
        typer.Option("--release", help="Release to search (default: instance.release)."),
    ] = None,
) -> None:
    """Search the docs index and print exactly what the search_vault tool returns."""
    config = _load_config()
    try:
        result = search(config, query, release=release, k=k)
    except SearchIndexError as exc:
        typer.echo(f"Search failed: {exc}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(format_results(result, config.search.max_result_chars))
    terms = ", ".join(result.terms) or "none"
    typer.echo(
        f"\n({len(result.hits)} result(s) in {result.seconds * 1000:.0f} ms; "
        f"words searched: {terms})"
    )


mcp_app = typer.Typer(
    help="Local tools for the coding agent (OpenCode), served over MCP.",
    no_args_is_help=True,
)
app.add_typer(mcp_app, name="mcp")


@mcp_app.command("serve")
def mcp_serve(
    project_dir: Annotated[
        Path,
        typer.Option(
            "--project-dir",
            help="Project folder whose release is searched (default: the current folder).",
            file_okay=False,
        ),
    ] = Path(),
) -> None:
    """Run the search_vault MCP server on stdin and stdout (OpenCode starts it).

    Register it in the project's opencode.json, for example:
    "mcp": {"servers": {"scopecraft": {"type": "local",
    "command": ["scopecraft", "mcp", "serve", "--project-dir", "<project folder>"]}}}
    """
    run_stdio(project_dir)


proxy_app = typer.Typer(
    help="The local model proxy that OpenCode sends its requests to.",
    no_args_is_help=True,
)
app.add_typer(proxy_app, name="proxy")


def _url_host(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def _stdout_is_terminal() -> bool:
    """True if stdout is a terminal (the web approval code is printed there)."""
    try:
        return sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


def _cloud_summary(config: GlobalConfig) -> str:
    """One line on what the cloud route will do (never the key, only its variable's name)."""
    cloud = config.cloud
    if not cloud.enabled:
        return "disabled (cloud.enabled: false); every request is served by the local model"
    key = "set" if read_key(cloud) else "NOT set: cloud requests will be refused"
    approval = (
        f"approval in the {'terminal' if cloud.approval_mode == 'terminal' else 'browser'} "
        f"({cloud.approval_timeout_seconds} s, no answer = deny)"
        if cloud.require_approval
        else "approval OFF (cloud.requireApproval: false)"
    )
    return f"{cloud.provider} {', '.join(cloud.models)}; {cloud.api_key_env} {key}; {approval}"


def _approval_front_end(config: GlobalConfig, base: str) -> Callable[[CloudRuntime], None]:
    """Register the terminal or web approval front end when the proxy starts."""

    def start(runtime: CloudRuntime) -> None:
        if config.cloud.approval_mode == "terminal":
            TerminalApprover(runtime.approvals).start(asyncio.get_running_loop())
        else:
            WebApprover(runtime.approvals, base_url=base).start()

    return start


@proxy_app.command("start")
def proxy_start(
    allow_non_loopback: Annotated[
        bool,
        typer.Option(
            "--allow-non-loopback",
            help="Allow proxy.listen on an address other than 127.0.0.1 or [::1]. "
            "Other machines could then use your local model; avoid unless you need it.",
        ),
    ] = False,
) -> None:
    """Run the proxy in this terminal until Ctrl-C (reads ~/.scopecraft/config.yaml)."""
    try:
        config = load_global(allow_non_loopback=allow_non_loopback)
    except ConfigError as exc:
        typer.echo(exc.format(), err=True)
        raise typer.Exit(code=1) from None
    host, port = split_listen(config.proxy.listen)
    base = f"http://{_url_host(host)}:{port}"

    cloud = config.cloud
    if (
        cloud.enabled
        and cloud.require_approval
        and cloud.approval_mode == "web"
        and not _stdout_is_terminal()
    ):
        # The web page needs the approval code printed here; in a file, any program
        # running as this user could read it and approve (security review M6).
        typer.echo(
            "error: cloud.approvalMode is web, but this command's output is redirected; the "
            "approval code must appear only on a terminal. Run `scopecraft proxy start` in a "
            "terminal without redirecting stdout (stderr, the log, may be redirected), or use "
            "approvalMode: terminal",
            err=True,
        )
        raise typer.Exit(code=1)

    local = check_local_server(config)
    if local.status is not Status.OK:
        # LM Studio may be started after the proxy, so this is a warning only.
        typer.echo(f"warning: {local.detail}", err=True)
        if local.fix:
            typer.echo(f"  fix: {local.fix}", err=True)

    try:
        sock = bind_socket(host, port)
    except ProxyStartError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1) from None

    typer.echo(f"scopecraft proxy {__version__} listening on {base}")
    typer.echo(f"  project URL for OpenCode: {base}/p/<projectId>/v1")
    typer.echo(f"  local model: {config.local.model} at {config.local.endpoint}")
    typer.echo(f"  cloud: {_cloud_summary(config)}")
    if config.proxy.local_token:
        typer.echo(f"  callers must send the {TOKEN_HEADER} header (proxy.localToken)")
    if allow_non_loopback and host not in ("127.0.0.1", "::1"):
        typer.echo(f"  WARNING: listening on non-loopback address {host}", err=True)
    typer.echo("Press Ctrl-C to stop. One metadata-only log line per request follows.")

    sclog.configure()
    sclog.log_event("proxy_start", port=port)
    try:
        serve(create_app(config, front_ends=_approval_front_end(config, base)), sock)
    finally:
        sock.close()
        sclog.log_event("proxy_stop")


def main() -> None:
    """Console entry point."""
    app()
