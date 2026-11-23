"""The `scopecraft` command line."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from scopecraft import __version__
from scopecraft.doctor import Status, run_doctor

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


def main() -> None:
    """Console entry point."""
    app()
