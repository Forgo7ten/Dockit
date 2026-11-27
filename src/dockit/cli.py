"""Root CLI entry point, Bash colon-completion adapter, and unified error handling."""

from __future__ import annotations

import os
from collections.abc import Sequence
from typing import Any

import rich_click as click
from click.shell_completion import (
    BashComplete,
    CompletionItem,
    add_completion_class,
    split_arg_string,
)

from dockit import __version__
from dockit.commands.environment import (
    AppOptions,
    _target_options,
    bindings_cmd,
    command_shell,
    compose_cmd,
    doctor_cmd,
    down_cmd,
    exec_cmd,
    init_cmd,
    ps_cmd,
    shell_cmd,
    status_cmd,
    stop_cmd,
    unbind_cmd,
    workspace_cmd,
)
from dockit.commands.profile import profile_group
from dockit.commands.repo import repo_group
from dockit.errors import DockitError, SelectionCancelledError


class DockitBashComplete(BashComplete):
    """Bash completion handler that re-joins words split on ':' by COMP_WORDBREAKS."""

    name = "bash"

    def get_completion_args(self) -> tuple[list[str], str]:
        cwords = split_arg_string(os.environ.get("COMP_WORDS", ""))
        cword = int(os.environ.get("COMP_CWORD", "0"))

        merged: list[str] = []
        target_idx = min(cword, len(cwords))
        rebuilt_cword = 0
        idx = 0
        while idx < len(cwords):
            tok = cwords[idx]
            if tok == ":" and merged:
                if idx + 1 < len(cwords) and idx + 1 <= cword:
                    merged[-1] = f"{merged[-1]}:{cwords[idx + 1]}"
                    if idx <= target_idx <= idx + 1:
                        rebuilt_cword = len(merged) - 1
                    idx += 2
                    continue
                merged[-1] = f"{merged[-1]}:"
                if idx == target_idx:
                    rebuilt_cword = len(merged) - 1
                idx += 1
                continue
            merged.append(tok)
            if idx == target_idx:
                rebuilt_cword = len(merged) - 1
            idx += 1

        if cword >= len(cwords):
            args = merged[1:]
            incomplete = ""
        else:
            args = merged[1:rebuilt_cword]
            incomplete = merged[rebuilt_cword] if rebuilt_cword < len(merged) else ""

        self._colon_trim_prefix = ""
        if ":" in incomplete:
            raw_cur = cwords[cword] if cword < len(cwords) else ""
            if raw_cur != incomplete and incomplete.endswith(raw_cur):
                self._colon_trim_prefix = incomplete[: len(incomplete) - len(raw_cur)]
        return args, incomplete

    def format_completion(self, item: CompletionItem) -> str:
        val = item.value
        prefix = getattr(self, "_colon_trim_prefix", "")
        if prefix and val.startswith(prefix):
            val = val[len(prefix) :]
        return f"{item.type},{val}"


add_completion_class(DockitBashComplete)


class DockitGroup(click.RichGroup):
    """Root RichGroup that translates DockitError into clean stderr output and exit codes."""

    def invoke(self, ctx: click.Context) -> Any:
        try:
            return super().invoke(ctx)
        except SelectionCancelledError as exc:
            if str(exc):
                click.echo(str(exc), err=True)
            ctx.exit(130)
        except DockitError as exc:
            click.echo(f"Error: {exc}", err=True)
            ctx.exit(exc.exit_code)


@click.group(name="dockit", cls=DockitGroup, invoke_without_command=True)
@_target_options
@click.version_option(version=__version__, prog_name="dockit")
@click.pass_context
def cli(
    ctx: click.Context,
    profile_id: str | None,
    profile_dir: str | None,
    project_dir: str | None,
    global_mode: bool,
    instance_name: str | None,
    env_files: tuple[str, ...],
) -> None:
    """Cross-platform Docker Compose project environment launcher."""
    app_opts = AppOptions(
        profile_id=profile_id,
        profile_dir=profile_dir,
        project_dir=project_dir,
        global_mode=global_mode,
        instance_name=instance_name,
        env_files=env_files,
    )
    ctx.obj = app_opts
    if ctx.invoked_subcommand is None:
        rc = command_shell(app_opts, rebuild=False)
        if rc != 0:
            ctx.exit(rc)


for _cmd in (
    shell_cmd,
    exec_cmd,
    workspace_cmd,
    init_cmd,
    unbind_cmd,
    bindings_cmd,
    status_cmd,
    stop_cmd,
    down_cmd,
    ps_cmd,
    compose_cmd,
    doctor_cmd,
):
    cli.add_command(_cmd)

cli.add_command(repo_group)
cli.add_command(profile_group)


def main(argv: Sequence[str] | None = None) -> int:
    """Console script entry point for `dockit`."""
    try:
        rv = cli.main(
            args=list(argv) if argv is not None else None,
            prog_name="dockit",
            standalone_mode=False,
        )
        return rv if type(rv) is int else 0
    except click.exceptions.Exit as exc:
        return exc.exit_code
    except click.ClickException as exc:
        exc.show()
        return exc.exit_code
    except (click.Abort, KeyboardInterrupt):
        click.echo("Aborted.", err=True)
        return 130
