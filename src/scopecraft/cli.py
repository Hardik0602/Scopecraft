"""The `scopecraft` command line."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from scopecraft import __version__
from scopecraft.config.loader import ConfigError, load_global
from scopecraft.doctor import Status, run_doctor
from scopecraft.vault.layout import VaultError
from scopecraft.vault.sync import SyncSummary, sync_vault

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


vault_app = typer.Typer(
    help="Build and update the ServiceNow docs vault.",
    no_args_is_help=True,
)
app.add_typer(vault_app, name="vault")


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
    for notice in summary.notices:
        typer.echo(f"  note: {notice}")


@vault_app.command("sync")
def vault_sync() -> None:
    """Build or update the Obsidian docs vault for instance.release."""
    try:
        config = load_global()
    except ConfigError as exc:
        typer.echo(exc.format(), err=True)
        raise typer.Exit(code=1) from None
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


def main() -> None:
    """Console entry point."""
    app()
