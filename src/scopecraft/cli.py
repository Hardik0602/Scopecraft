"""The `scopecraft` command line."""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

import typer
from pydantic import ValidationError

from scopecraft import __version__
from scopecraft.config.loader import (
    ConfigError,
    EffectiveConfig,
    effective_config,
    load_global,
    load_project,
)
from scopecraft.config.models import CloudConfig, GlobalConfig, split_listen
from scopecraft.config.registry import RegistryError
from scopecraft.doctor import Status, check_local_server, check_second_model, run_doctor
from scopecraft.mcp.server import run_stdio
from scopecraft.models_setup import (
    ModelChoice,
    SetupError,
    create_global_config,
    refresh_registered_projects,
    running_models,
    save_models,
    served_models,
)
from scopecraft.opencode_config import OPENCODE_FILE_NAME, provider_models
from scopecraft.project_init import (
    AGENTS_FILE_NAME,
    Answers,
    InitError,
    InitResult,
    existing_project,
    initialize,
)
from scopecraft.proxy.app import TOKEN_HEADER, ProxyStartError, bind_socket, create_app, serve
from scopecraft.proxy.approval_terminal import TerminalApprover
from scopecraft.proxy.cloud_client import LoadedKey, forget_key, key_label, load_key
from scopecraft.proxy.cloud_route import CloudRuntime
from scopecraft.redaction.engine import RedactionBlocked, preview_text
from scopecraft.state.mindmap.writer import MindmapError, update_mindmap
from scopecraft.state.store import ENTRY_STATUSES, ENTRY_TYPES, StateError, StateStore, validate_new
from scopecraft.util import logging as sclog
from scopecraft.util import paths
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
    except FileNotFoundError:
        typer.echo(f"Cannot read {file}: no such file; check the path.", err=True)
        raise typer.Exit(code=1) from None
    except IsADirectoryError:
        typer.echo(f"Cannot read {file}: it is a folder; give one file.", err=True)
        raise typer.Exit(code=1) from None
    except UnicodeDecodeError:
        typer.echo(f"Cannot read {file}: it is not UTF-8 text.", err=True)
        raise typer.Exit(code=1) from None
    except OSError as exc:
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


def _stdin_is_terminal() -> bool:
    """True when `init` can ask questions (a separate function so tests can patch it)."""
    return sys.stdin.isatty()


def _ask_text(label: str, default: str) -> str:
    return str(typer.prompt(label, default=default, show_default=bool(default))).strip()


def _project_dir_option(help_text: str) -> Any:
    return typer.Option("--project-dir", help=help_text, file_okay=False)


@app.command()
def init(
    project_dir: Annotated[
        Path, _project_dir_option("Project folder to set up (default: the current folder).")
    ] = Path(),
    name: Annotated[
        str | None, typer.Option("--name", help="Project name (also the mind map folder).")
    ] = None,
    confidential: Annotated[
        bool | None,
        typer.Option(
            "--confidential/--not-confidential", help="Whether the project holds client data."
        ),
    ] = None,
    allow_cloud: Annotated[
        bool | None,
        typer.Option("--allow-cloud/--no-cloud", help="Whether the proxy may use the cloud."),
    ] = None,
    app_scope: Annotated[
        str | None, typer.Option("--app-scope", help="Application scope, e.g. x_acme_widget.")
    ] = None,
    release: Annotated[
        str | None,
        typer.Option("--release", help="ServiceNow release; '' = instance.release."),
    ] = None,
    module: Annotated[
        str | None, typer.Option("--module", help="Target module or area (free text).")
    ] = None,
    yes: Annotated[
        bool,
        typer.Option(
            "--yes",
            "-y",
            help="Do not ask: use the current or default values and write the OpenCode "
            "config and AGENTS.md when they are missing.",
        ),
    ] = False,
) -> None:
    """Set up this folder as a scopecraft project, or change its settings.

    Writes .scopecraft/project.json, registers the project, creates its state file and
    mind map, and writes opencode.json and AGENTS.md if they are missing (never
    overwritten). Rerun it to change settings; the project id is kept.
    """
    config = _load_config()
    _require_main_model(config)
    root = paths.expand(project_dir)
    try:
        previous = existing_project(root) if root.is_dir() else None
    except InitError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from None
    interactive = not yes and _stdin_is_terminal()
    if previous is not None:
        typer.echo(f"Current settings of {previous.project_name} ({previous.project_id}):")
        typer.echo(
            f"  confidential: {previous.is_confidential}, cloud allowed: {previous.allow_cloud}, "
            f"app scope: {previous.app_scope or '-'}, release: {previous.sn_release or 'default'}, "
            f"module: {previous.target_module or '-'}"
        )
    defaults = Answers(
        project_name=previous.project_name if previous else root.name,
        is_confidential=previous.is_confidential if previous else True,
        allow_cloud=previous.allow_cloud if previous else False,
        app_scope=previous.app_scope if previous else "",
        sn_release=previous.sn_release if previous else None,
        target_module=previous.target_module if previous else "",
    )
    missing = [
        flag
        for flag, value in (
            ("--name", name),
            ("--confidential/--not-confidential", confidential),
            ("--allow-cloud/--no-cloud", allow_cloud),
        )
        if value is None
    ]
    if missing and not yes and not interactive:
        typer.echo(
            f"Error: no terminal to ask in; pass {', '.join(missing)} (or --yes for the "
            "current or default values).",
            err=True,
        )
        raise typer.Exit(code=1)
    if interactive:
        name = name if name is not None else _ask_text("Project name", defaults.project_name)
        if confidential is None:
            confidential = typer.confirm(
                "Is the project confidential (client code or data)?",
                default=defaults.is_confidential,
            )
        if allow_cloud is None:
            allow_cloud = typer.confirm(
                "May the proxy send redacted requests to the cloud model?",
                default=defaults.allow_cloud,
            )
        if app_scope is None:
            app_scope = _ask_text("Application scope (blank for none)", defaults.app_scope)
        if release is None:
            release = _ask_text(
                f"ServiceNow release (blank = instance.release, {config.instance.release})",
                defaults.sn_release or "",
            )
        if module is None:
            module = _ask_text("Target module or area (blank for none)", defaults.target_module)
    answers = Answers(
        project_name=name if name is not None else defaults.project_name,
        is_confidential=confidential if confidential is not None else defaults.is_confidential,
        allow_cloud=allow_cloud if allow_cloud is not None else defaults.allow_cloud,
        app_scope=app_scope if app_scope is not None else defaults.app_scope,
        sn_release=(release or None) if release is not None else defaults.sn_release,
        target_module=module if module is not None else defaults.target_module,
    )

    def wanted(file_name: str, question: str) -> bool:
        if (root / file_name).exists():
            return False
        return yes or (interactive and typer.confirm(question, default=True))

    write_opencode = wanted(OPENCODE_FILE_NAME, f"Write {OPENCODE_FILE_NAME} for OpenCode?")
    copy_agents = wanted(AGENTS_FILE_NAME, f"Copy the {AGENTS_FILE_NAME} instruction file?")
    try:
        result = initialize(
            config, root, answers, write_opencode=write_opencode, copy_agents=copy_agents
        )
    except InitError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from None
    _print_init(result)


def _print_init(result: InitResult) -> None:
    project = result.project
    verb = "set up" if result.created else "updated"
    typer.echo(f"Project {project.project_name} {verb} (id {project.project_id}) in {result.root}")
    cloud = "cloud allowed" if project.allow_cloud else "cloud not allowed"
    kind = "confidential" if project.is_confidential else "not confidential"
    typer.echo(f"  settings:  .scopecraft/project.json ({kind}, {cloud})")
    typer.echo(f"  registry:  {paths.registry_path()}")
    typer.echo(f"  state:     {project.project_state_path}")
    typer.echo(f"  mind map:  {result.map.path} ({result.map.entries} entries)")
    typer.echo(f"  AGENTS.md: {_ACTION_TEXT[result.agents]}")
    typer.echo(f"  {OPENCODE_FILE_NAME}: {_ACTION_TEXT[result.opencode]}")
    if result.gitignore_written:
        typer.echo(
            "  .scopecraft/ is git-ignored (.scopecraft/.gitignore); commit it only to a "
            "private repo, and only if the client allows it"
        )
    if result.opencode != "written":
        typer.echo(
            f"\nThe project's OpenCode config (add the provider, agents, policies, "
            f"permissions and mcp entries to {OPENCODE_FILE_NAME} by hand):"
        )
        typer.echo(result.opencode_text, nl=False)
    for warning in result.warnings:
        typer.echo(f"Warning: {warning}")
    for notice in result.notices:
        typer.echo(f"Note: {notice}")
    typer.echo(
        "Next: run `scopecraft doctor` in this folder (it also checks the OpenCode setup), "
        "then open the folder in OpenChamber or OpenCode."
    )


_ACTION_TEXT = {
    "written": "written",
    "exists": "already there, not changed",
    "skipped": "not written",
}


def _project_or_exit(config: GlobalConfig, project_dir: Path) -> EffectiveConfig:
    context = load_project(project_dir)
    if not context.identified:
        typer.echo(
            f"Error: not a scopecraft project ({context.reason}); run `scopecraft init` there.",
            err=True,
        )
        raise typer.Exit(code=1)
    return effective_config(config, context)


# --- setup and the three model names ------------------------------------------

_SecondOption = Annotated[
    str | None, typer.Option("--second", help="Second local model id (picked per chat).")
]
_NoSecondOption = Annotated[bool, typer.Option("--no-second", help="Use no second local model.")]
_MainOption = Annotated[
    str | None, typer.Option("--main", help="Main local model id, as LM Studio's server lists it.")
]
_CloudOption = Annotated[
    str | None, typer.Option("--cloud", help="Cloud model id, as your cloud provider names it.")
]
_CloudUrlOption = Annotated[
    str | None,
    typer.Option(
        "--cloud-url",
        help="Your cloud provider's OpenAI-compatible API address (https://...).",
    ),
]
_NoCloudOption = Annotated[
    bool, typer.Option("--no-cloud", help="Use no cloud model: everything stays local.")
]


def _show_served(endpoint: str, served: list[str] | None) -> None:
    if served is None:
        typer.echo(
            f"LM Studio is not answering at {endpoint}, so its models cannot be listed. Type "
            "the ids (docs/setup.md step 4 shows how to find them), or start its server "
            "and run this again."
        )
    elif not served:
        typer.echo("LM Studio is running but serves no chat model yet (load one first).")
    else:
        typer.echo("LM Studio serves these models:")
        for number, model in enumerate(served, start=1):
            typer.echo(f"  {number}. {model}")


def _ask_model(
    label: str, served: list[str] | None, default: str | None, *, optional: bool = False
) -> str | None:
    """Ask for one model id: a number from `served`, an id, or (optional) '-' for none."""
    hint = "number, id, or - for none" if optional else ("number or id" if served else "id")
    shown_default = default if default is not None else ("-" if optional else "")
    while True:
        answer = _ask_text(f"{label} ({hint})", shown_default)
        if optional and answer in {"-", ""}:
            return None
        if answer.isdigit() and served:
            number = int(answer)
            if 1 <= number <= len(served):
                return served[number - 1]
            typer.echo(f"Pick a number from 1 to {len(served)}, or type an id.")
            continue
        if not answer:
            typer.echo("Pick a model: type its number from the list, or its id.")
            continue
        if any(char.isspace() for char in answer):
            typer.echo("A model id has no spaces; copy it as LM Studio lists it.")
            continue
        return answer


def _check_flags(
    second: str | None,
    no_second: bool,
    cloud: str | None = None,
    cloud_url: str | None = None,
    no_cloud: bool = False,
) -> None:
    if second is not None and no_second:
        typer.echo("Error: use --second or --no-second, not both.", err=True)
        raise typer.Exit(code=1)
    if no_cloud and (cloud is not None or cloud_url is not None):
        typer.echo("Error: use --cloud/--cloud-url or --no-cloud, not both.", err=True)
        raise typer.Exit(code=1)
    if cloud_url is not None and (problem := _cloud_url_problem(cloud_url)):
        typer.echo(f"Error: --cloud-url {problem}", err=True)
        raise typer.Exit(code=1)


def _cloud_url_problem(url: str) -> str:
    """Why `url` cannot be a cloud API address, or "" when it can."""
    try:
        CloudConfig(base_url=url)
    except ValidationError as exc:
        return str(exc.errors()[0].get("msg", "is not a valid https address"))
    return "" if url else "must not be empty"


_KEEP = "keep"


def _ask_cloud_url(configured: bool) -> str | None:
    """Ask for the cloud provider's API address: the address, "" for no cloud, or None
    to keep the current one (offered only when a cloud model is set up)."""
    hint = "Enter keeps the current one, - for none" if configured else "- for none"
    while True:
        answer = _ask_text(
            f"Cloud provider's API address (OpenAI-compatible, https://...; {hint})",
            _KEEP if configured else "-",
        )
        if configured and answer == _KEEP:
            return None
        if answer in {"-", ""}:
            return ""
        problem = _cloud_url_problem(answer)
        if not problem:
            return answer
        typer.echo(f"That address {problem}.")


def _note_unserved(choice: ModelChoice, served: list[str] | None) -> None:
    if not served:
        return
    for label, model in (("main", choice.main), ("second", choice.second)):
        if model is not None and model not in served:
            typer.echo(
                f"Note: the {label} local model {model} is not served by LM Studio right now; "
                "load it in LM Studio's Developer view before using it."
            )


def _pick_models(
    defaults: ModelChoice,
    served: list[str] | None,
    *,
    main: str | None,
    second: str | None,
    no_second: bool,
    cloud: str | None,
    ask: bool,
    cloud_url: str | None = None,
    no_cloud: bool = False,
) -> ModelChoice:
    """Flags win; questions only for what the flags leave open, and only when `ask`.

    The cloud is optional and the user's own choice of provider: an API address and a
    model id at it. `defaults.cloud` set means one is set up now; its address is kept
    unless a new one is given.
    """
    if ask and main is None:
        main = _ask_model("Main local model", served, defaults.main or None)
    if ask and second is None and not no_second:
        second = _ask_model("Second local model", served, defaults.second, optional=True)
        no_second = second is None
    set_up_now = defaults.cloud is not None
    if ask and cloud_url is None and not no_cloud:
        cloud_url = _ask_cloud_url(set_up_now)
        no_cloud = cloud_url == ""
    model: str | None
    if no_cloud:
        url: str | None = "" if set_up_now else None  # nothing to remove otherwise
        model = None
    else:
        url = cloud_url
        has_address = bool(url) or (url is None and set_up_now)
        if has_address and ask and cloud is None:
            cloud = _ask_model("Cloud model id at that provider", None, defaults.cloud)
        model = cloud if cloud is not None else (defaults.cloud if has_address else None)
        if model is not None and not has_address:
            _cloud_flag_error("--cloud-url (your provider's API address)")
        if has_address and model is None:
            _cloud_flag_error("--cloud (the model id at your provider)")
    return ModelChoice(
        main=main if main is not None else defaults.main,
        second=None if no_second else (second if second is not None else defaults.second),
        cloud=model,
        cloud_url=url,
    )


def _cloud_flag_error(missing: str) -> None:
    typer.echo(
        f"Error: a cloud model needs an API address and a model id; add {missing}, "
        "or use --no-cloud.",
        err=True,
    )
    raise typer.Exit(code=1)


@app.command()
def setup(
    release: Annotated[
        str | None, typer.Option("--release", help="ServiceNow release family, e.g. brazil.")
    ] = None,
    main: _MainOption = None,
    second: _SecondOption = None,
    no_second: _NoSecondOption = False,
    cloud: _CloudOption = None,
    cloud_url: _CloudUrlOption = None,
    no_cloud: _NoCloudOption = False,
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Do not ask: use the flags and the defaults.")
    ] = False,
) -> None:
    """Create ~/.scopecraft/config.yaml: release, local models and optional cloud model.

    Lists the models LM Studio serves so you can pick by number. The cloud model is
    optional and from any OpenAI-compatible provider you choose. Also copies the
    redaction profile template if there is none. Never overwrites an existing config:
    change the models later with `scopecraft models set`.
    """
    _check_flags(second, no_second, cloud, cloud_url, no_cloud)
    target = paths.global_config_path()
    if target.exists():
        typer.echo(
            f"Error: {target} already exists. Change the models with `scopecraft models set`.",
            err=True,
        )
        raise typer.Exit(code=1)
    interactive = not yes and _stdin_is_terminal()
    if not interactive and not yes:
        typer.echo("Error: no terminal to ask in; pass the values as flags with --yes.", err=True)
        raise typer.Exit(code=1)
    template = GlobalConfig()
    served = served_models(template.local.endpoint)
    if main is None and not interactive:
        # No model is built in, so --yes cannot take a default for it.
        offer = f": one LM Studio serves, e.g. {', '.join(served)}" if served else ""
        typer.echo(
            f"Error: no main local model given. Pass --main with its id{offer} "
            "(docs/setup.md step 4).",
            err=True,
        )
        raise typer.Exit(code=1)
    # Suggest the first model LM Studio serves, so Return picks one that works.
    defaults = ModelChoice(served[0] if served else "", None, None, None)
    if interactive:
        _show_served(template.local.endpoint, served)
        if release is None:
            release = _ask_text(
                "ServiceNow release family (lower case; keep brazil if unsure)",
                template.instance.release,
            )
    choice = _pick_models(
        defaults,
        served,
        main=main,
        second=second,
        no_second=no_second,
        cloud=cloud,
        ask=interactive,
        cloud_url=cloud_url,
        no_cloud=no_cloud,
    )
    try:
        written = create_global_config(release or template.instance.release, choice)
    except SetupError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(f"Settings written to {written.config_path}")
    _print_choice(choice)
    _note_unserved(choice, served)
    state = "created from the template" if written.profile_created else "already there, kept"
    typer.echo(f"Redaction profile: {written.profile_path} ({state})")
    typer.echo(
        f"Next: add your company terms to {written.profile_path} (docs/setup.md step 6). "
        "Change the models any time with `scopecraft models set`."
    )
    _note_cloud_key(choice, template.cloud)


def _print_choice(choice: ModelChoice) -> None:
    typer.echo(f"  main local model:   {choice.main}")
    typer.echo(f"  second local model: {choice.second or 'none'}")
    typer.echo(f"  cloud model:        {_cloud_text(choice)}")


def _cloud_text(choice: ModelChoice) -> str:
    if choice.cloud is None:
        return "none (everything stays local)"
    return f"{choice.cloud} at {choice.cloud_url}" if choice.cloud_url else choice.cloud


def _note_cloud_key(choice: ModelChoice, cloud: CloudConfig) -> None:
    """After a cloud model is chosen: where the proxy will look for the user's own key."""
    if choice.cloud is None:
        return
    if cloud.api_key_keychain_service:
        typer.echo(
            f"Cloud key: the proxy reads your provider's API key from {key_label(cloud)}. "
            "Store it there as docs/setup.md step 6 shows, then test the cloud model "
            "before relying on it."
        )
    else:
        typer.echo(
            f"Cloud key: the proxy reads your provider's API key from ${cloud.api_key_env}. "
            "Test the cloud model before relying on it."
        )


models_app = typer.Typer(
    help="Show or change the three model names (main local, second local, cloud).",
    invoke_without_command=True,
)
app.add_typer(models_app, name="models")


def _current_choice(config: GlobalConfig) -> ModelChoice:
    # The cloud address is not read here (only the cloud client reads it); None keeps it.
    return ModelChoice(config.local.model, config.local.second_model, config.cloud.model or None)


@models_app.callback()
def models_root(ctx: typer.Context) -> None:
    """Show the models (same as `scopecraft models show`) when no subcommand is given."""
    if ctx.invoked_subcommand is None:
        models_show()


@models_app.command("show")
def models_show() -> None:
    """Show the three models, whether LM Studio serves them and what the proxy uses."""
    config = _load_config()
    choice = _current_choice(config)
    served = served_models(config.local.endpoint)

    def local_state(model: str | None) -> str:
        if model is None:
            return ""
        if served is None:
            return "  (LM Studio not reachable)"
        return "  (served by LM Studio)" if model in served else "  (NOT served by LM Studio)"

    typer.echo(f"main local model:   {choice.main}{local_state(choice.main)}")
    typer.echo(f"second local model: {choice.second or 'none'}{local_state(choice.second)}")
    typer.echo(f"cloud model:        {_cloud_text(choice)}")
    running = running_models(config)
    if running is None:
        typer.echo("proxy: not running (or too old to report its models)")
    elif running.same_models(choice):
        typer.echo("proxy: running with these models")
    else:
        typer.echo(
            "proxy: running with other models; restart it to use these "
            "(Ctrl-C in its window, then `scopecraft proxy start`)"
        )
    typer.echo("Change them with `scopecraft models set`; in a chat, /sc-models shows them.")


@models_app.command("set")
def models_set(
    main: _MainOption = None,
    second: _SecondOption = None,
    no_second: _NoSecondOption = False,
    cloud: _CloudOption = None,
    cloud_url: _CloudUrlOption = None,
    no_cloud: _NoCloudOption = False,
) -> None:
    """Change the models. With no flags it asks, listing what LM Studio serves.

    The cloud model is optional and from any OpenAI-compatible provider you choose:
    give its API address (`--cloud-url`) and model id (`--cloud`), or `--no-cloud`.

    Keeps every comment in config.yaml (a copy of the old file is kept as
    config.yaml.bak), then updates the model list in each registered project's
    opencode.json. Restart the proxy afterwards.
    """
    _check_flags(second, no_second, cloud, cloud_url, no_cloud)
    config = _load_config()
    any_flag = (
        main is not None
        or second is not None
        or no_second
        or cloud is not None
        or cloud_url is not None
        or no_cloud
    )
    if not any_flag and not _stdin_is_terminal():
        typer.echo(
            "Error: no terminal to ask in; pass --main, --second/--no-second, "
            "--cloud-url and --cloud, or --no-cloud.",
            err=True,
        )
        raise typer.Exit(code=1)
    served = served_models(config.local.endpoint)
    if not any_flag:
        _show_served(config.local.endpoint, served)
    current = _current_choice(config)
    choice = _pick_models(
        current,
        served,
        main=main,
        second=second,
        no_second=no_second,
        cloud=cloud,
        ask=not any_flag,
        cloud_url=cloud_url,
        no_cloud=no_cloud,
    )
    if choice == current:
        typer.echo("No change to the models.")
        # Still bring the projects' opencode.json up to date (e.g. the `loaded` entry
        # and its pinned agents after an upgrade); unchanged files are left alone.
        _report_refresh(config)
        return
    try:
        new_config = save_models(choice)
    except SetupError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(f"Saved in {paths.global_config_path()} (old copy: config.yaml.bak):")
    _print_choice(choice)
    _note_unserved(choice, served)
    if choice.cloud is not None and (choice.cloud != current.cloud or choice.cloud_url):
        _note_cloud_key(choice, new_config.cloud)
    _report_refresh(new_config)
    typer.echo(
        "Next: restart the proxy (Ctrl-C in its window, then `scopecraft proxy start`) and "
        "start a new chat. OpenChamber may need a restart to show a changed model list."
    )


def _report_refresh(config: GlobalConfig) -> None:
    try:
        results = refresh_registered_projects(config)
    except RegistryError as exc:
        typer.echo(f"Warning: the projects' {OPENCODE_FILE_NAME} files were not updated: {exc}")
        return
    skipped = False
    for result in results:
        text = result.outcome + (f" ({result.detail})" if result.detail else "")
        typer.echo(f"  {result.path}: {text}")
        skipped = skipped or result.outcome == "skipped"
    if skipped:
        typer.echo(
            f"For a skipped {OPENCODE_FILE_NAME}, put this under the scopecraft provider's "
            '"models" by hand:'
        )
        typer.echo(json.dumps(provider_models(config), indent=2))


state_app = typer.Typer(help="Record project decisions in the append-only state log.")
app.add_typer(state_app, name="state")


@state_app.command("add")
def state_add(
    entry_type: Annotated[str, typer.Option("--type", help=f"One of: {', '.join(ENTRY_TYPES)}.")],
    summary: Annotated[str, typer.Option("--summary", help="One or two sentences.")],
    details: Annotated[str, typer.Option("--details", help="Reasons and context.")] = "",
    artifact: Annotated[
        list[str] | None,
        typer.Option(
            "--artifact",
            help="A table, record, file or vault note (e.g. brazil/api-reference/x.md); "
            "repeat for several.",
        ),
    ] = None,
    status: Annotated[
        str, typer.Option("--status", help=f"One of: {', '.join(ENTRY_STATUSES)}.")
    ] = "open",
    supersedes: Annotated[
        str | None, typer.Option("--supersedes", help="Id of an earlier entry this replaces.")
    ] = None,
    project_dir: Annotated[
        Path, _project_dir_option("Project folder (default: the current folder).")
    ] = Path(),
) -> None:
    """Append an entry to the project's state and regenerate its mind map.

    Entries cannot be edited or deleted; record a new one with --supersedes instead.
    Text that looks like a secret is refused.
    """
    config = _load_config()
    effective = _project_or_exit(config, project_dir)
    if effective.state_path is None:  # pragma: no cover - identified projects have one
        raise typer.Exit(code=1)
    try:
        new = validate_new(
            {
                "type": entry_type,
                "summary": summary,
                "details": details,
                "artifacts": list(artifact or []),
                "status": status,
                "supersedes": supersedes,
            }
        )
        entry = StateStore(effective.state_path).append(new)
    except StateError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(f"Recorded {entry.id} ({entry.type}, {entry.status}).")
    try:
        result = update_mindmap(effective)
    except MindmapError as exc:
        typer.echo(
            f"Error: the entry is saved, but the mind map was not updated: {exc}. "
            "Fix that, then run `scopecraft mindmap update`.",
            err=True,
        )
        raise typer.Exit(code=1) from None
    typer.echo(f"Mind map updated: {result.path}")


mindmap_app = typer.Typer(help="The project's Obsidian Canvas mind map.")
app.add_typer(mindmap_app, name="mindmap")


@mindmap_app.command("update")
def mindmap_update(
    project_dir: Annotated[
        Path, _project_dir_option("Project folder (default: the current folder).")
    ] = Path(),
) -> None:
    """Regenerate the mind map from the project's state file."""
    config = _load_config()
    effective = _project_or_exit(config, project_dir)
    try:
        result = update_mindmap(effective)
    except MindmapError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(
        f"Mind map updated: {result.path} ({result.entries} entries, {result.doc_links} docs links)"
    )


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


def _require_main_model(config: GlobalConfig) -> None:
    """Stop with a clear message when no main local model is set (none is built in)."""
    if config.local.model:
        return
    typer.echo(
        "Error: no main local model is set. Run `scopecraft setup`, or "
        "`scopecraft models set --main <id>` with an id LM Studio serves "
        "(docs/setup.md steps 4 and 5).",
        err=True,
    )
    raise typer.Exit(code=1)


def _url_host(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def _cloud_summary(config: GlobalConfig, loaded: LoadedKey) -> str:
    """One line on what the cloud route will do (never the key, only where it came from)."""
    cloud = config.cloud
    if not cloud.enabled:
        return "disabled (cloud.enabled: false); every request is served by the local model"
    if not cloud.configured:
        return (
            "not set up (no cloud.baseUrl / cloud.model); every request is served by the "
            "local model. Add your own provider with `scopecraft models set`"
        )
    key = {
        "keychain": f"key from {key_label(cloud)}",
        "environment": f"key from {key_label(cloud)} (readable by other programs)",
    }.get(loaded.source, f"NO key in {key_label(cloud)}: cloud requests will be refused")
    approval = (
        f"approval in the terminal ({cloud.approval_timeout_seconds} s, no answer = deny)"
        if cloud.require_approval
        else "approval OFF (cloud.requireApproval: false)"
    )
    return f"{cloud.provider_label} {', '.join(cloud.models)}; {key}; {approval}"


def _approval_front_end() -> Callable[[CloudRuntime], None]:
    """Register the terminal approval front end when the proxy starts (the only
    one)."""

    def start(runtime: CloudRuntime) -> None:
        TerminalApprover(runtime.approvals).start(asyncio.get_running_loop())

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
    _require_main_model(config)
    host, port = split_listen(config.proxy.listen)
    base = f"http://{_url_host(host)}:{port}"
    cloud = config.cloud

    local_checks = [check_local_server(config)]
    if config.local.second_model is not None:
        local_checks.append(check_second_model(config))
    for local in local_checks:
        if local.status is Status.WARN:
            # LM Studio may be started after the proxy, so this is a warning only.
            typer.echo(f"warning: {local.detail}", err=True)
            if local.fix:
                typer.echo(f"  fix: {local.fix}", err=True)

    try:
        sock = bind_socket(host, port)
    except ProxyStartError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1) from None

    loaded = LoadedKey(None, "none")
    if cloud.enabled and cloud.configured:
        if cloud.api_key_keychain_service:
            typer.echo(
                f"Reading the cloud key from {key_label(cloud)} "
                "(if you stored a key, macOS should now ask you to allow it; if no window "
                "appears, either there is no such item, which the next line then says, or "
                "the item does not ask before every read: see docs/setup.md step 6) ...",
                err=True,
            )
        loaded = load_key(cloud)
    for note in loaded.notes:
        typer.echo(f"warning: {note}", err=True)

    typer.echo(f"scopecraft proxy {__version__} listening on {base}")
    typer.echo(f"  project URL for OpenCode: {base}/p/<projectId>/v1")
    typer.echo(f"  local model: {config.local.model} at {config.local.endpoint}")
    if config.local.second_model is not None:
        typer.echo(f"  second local model: {config.local.second_model} (local2 in OpenCode)")
    if config.local.manage_loading:
        typer.echo(
            f"  model loading: the proxy loads the model a chat needs "
            f"({config.local.max_context_tokens} context) and swaps models when LM Studio "
            "has no room; the first message after a switch waits for the load"
        )
    else:
        typer.echo(
            "  model loading: off (local.manageLoading: false); LM Studio loads models itself"
        )
    background = config.local.background_request
    if background:
        fields = ", ".join(f"{key}={json.dumps(value)}" for key, value in background.items())
        typer.echo(
            f"  background requests (chat titles, summaries): {fields} "
            "(local.backgroundRequest; sent again without it if a model refuses)"
        )
    else:
        typer.echo("  background requests: sent as the agent asks (local.backgroundRequest: {})")
    typer.echo(f"  cloud: {_cloud_summary(config, loaded)}")
    if config.proxy.local_token:
        typer.echo(f"  callers must send the {TOKEN_HEADER} header (proxy.localToken)")
    if allow_non_loopback and host not in ("127.0.0.1", "::1"):
        typer.echo(f"  WARNING: listening on non-loopback address {host}", err=True)
    typer.echo("Press Ctrl-C to stop. One metadata-only log line per request follows.")

    sclog.configure()
    sclog.log_event("proxy_start", port=port)
    try:
        # The key goes from the Keychain straight to the cloud client: never into an
        # environment, which other programs of this user can read.
        runtime = CloudRuntime.build(config, key=loaded.key, read_env_key=False)
        proxy = create_app(config, cloud=runtime, front_ends=_approval_front_end())
        # The cloud client now holds the key; take it out of the environment so no
        # program the proxy starts can inherit it.
        forget_key(cloud)
        serve(proxy, sock)
    finally:
        sock.close()
        sclog.log_event("proxy_stop")


def main() -> None:
    """Console entry point."""
    app()
