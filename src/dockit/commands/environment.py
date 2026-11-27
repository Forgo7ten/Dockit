"""Environment lifecycle, one-shot exec, workspace, binding, and diagnostic CLI commands."""

from __future__ import annotations

import os
import platform
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

import rich_click as click

from dockit.commands import print_table
from dockit.compose import (
    down_environment,
    down_projects,
    enter_shell,
    exec_command,
    is_compose_help_only,
    list_global_environments,
    passthrough_compose,
    status_environment,
    stop_environment,
    stop_projects,
)
from dockit.config import (
    BindingStatus,
    bind_project,
    find_bound_root,
    has_explicit_project_dir,
    list_bindings,
    load_config,
    prune_invalid_bindings,
    resolve_binding_target,
    resolve_workspace,
    unbind_project,
)
from dockit.environment import (
    ManagedWorkspaceInfo,
    RuntimeContext,
    build_runtime_context,
    get_host_arch,
    is_inside_managed_workspaces,
    list_managed_workspaces,
    platform_mismatch_note,
    remove_managed_workspace,
    resolve_scope_and_instance,
    resolve_uid_gid,
    validate_instance_name,
)
from dockit.errors import DockitError, SelectionCancelledError
from dockit.paths import (
    canonical_path,
    get_config_dir,
    get_data_dir,
    get_host_os,
    path_identity_key,
)
from dockit.process import run_capture
from dockit.profiles import load_local_profile_dir, match_profiles
from dockit.repositories import discover_all_profiles
from dockit.selector import (
    complete_instance_name,
    complete_profile_id,
    complete_project_name,
    is_interactive,
    resolve_target_profile,
)


@dataclass
class AppOptions:
    """Root or merged CLI target options shared across subcommands."""

    profile_id: str | None = None
    profile_dir: str | None = None
    project_dir: str | None = None
    global_mode: bool = False
    instance_name: str | None = None
    env_files: tuple[str, ...] = ()


class RawArgsCommand(click.RichCommand):
    """Click command that preserves trailing arguments untouched while supporting completion."""

    context_settings: ClassVar[dict[str, Any]] = {
        "ignore_unknown_options": True,
        "allow_extra_args": True,
        "allow_interspersed_args": False,
    }

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        if ctx.resilient_parsing:
            return super().parse_args(ctx, args)
        ctx.args = list(args)
        return []


def _target_options(func: Callable[..., Any]) -> Callable[..., Any]:
    """Allow target selection options before or after environment subcommands."""
    decorators = [
        click.option(
            "-p",
            "--profile",
            "profile_id",
            default=None,
            shell_complete=complete_profile_id,
            help="Select installed profile temporarily (full ID or path suffix).",
        ),
        click.option(
            "--profile-dir",
            default=None,
            type=click.Path(file_okay=False, path_type=str),
            help="Load a local uncommitted profile directory temporarily.",
        ),
        click.option(
            "--project-dir",
            default=None,
            type=click.Path(file_okay=False, path_type=str),
            help="Explicit host workspace directory (workspace mode only).",
        ),
        click.option(
            "-g",
            "--global",
            "global_mode",
            is_flag=True,
            help="Use directory-independent global container mode.",
        ),
        click.option(
            "-n",
            "--name",
            "instance_name",
            default=None,
            shell_complete=complete_instance_name,
            help="Container instance name (default: 'default').",
        ),
        click.option(
            "--env-file",
            "env_files",
            multiple=True,
            type=click.Path(dir_okay=False, path_type=str),
            help="Pass an environment file to `docker compose` (repeatable).",
        ),
    ]
    for dec in reversed(decorators):
        func = dec(func)
    return func


def _merge_target_options(
    root_opts: AppOptions | None,
    *,
    profile_id: str | None = None,
    profile_dir: str | None = None,
    project_dir: str | None = None,
    global_mode: bool = False,
    instance_name: str | None = None,
    env_files: Sequence[str] = (),
) -> AppOptions:
    base = root_opts or AppOptions()
    if (
        profile_id is not None
        and base.profile_id is not None
        and profile_id != base.profile_id
    ):
        raise DockitError(
            f"Conflicting --profile/-p values: '{base.profile_id}' and '{profile_id}'."
        )
    if (
        profile_dir is not None
        and base.profile_dir is not None
        and canonical_path(profile_dir) != canonical_path(base.profile_dir)
    ):
        raise DockitError(
            f"Conflicting --profile-dir values: '{base.profile_dir}' and '{profile_dir}'."
        )
    if (
        project_dir is not None
        and base.project_dir is not None
        and canonical_path(project_dir) != canonical_path(base.project_dir)
    ):
        raise DockitError(
            f"Conflicting --project-dir values: '{base.project_dir}' and '{project_dir}'."
        )
    if (
        instance_name is not None
        and base.instance_name is not None
        and instance_name != base.instance_name
    ):
        raise DockitError(
            f"Conflicting --name/-n values: '{base.instance_name}' and '{instance_name}'."
        )

    eff_profile_id = profile_id if profile_id is not None else base.profile_id
    eff_profile_dir = profile_dir if profile_dir is not None else base.profile_dir
    if eff_profile_id is not None and eff_profile_dir is not None:
        raise DockitError("Cannot specify both --profile/-p and --profile-dir.")

    return AppOptions(
        profile_id=eff_profile_id,
        profile_dir=eff_profile_dir,
        project_dir=project_dir if project_dir is not None else base.project_dir,
        global_mode=bool(base.global_mode or global_mode),
        instance_name=instance_name if instance_name is not None else base.instance_name,
        env_files=(*base.env_files, *env_files),
    )


def _reject_runtime_flags_for_binding(
    app_opts: AppOptions,
    env: Mapping[str, str],
    cmd_name: str,
) -> None:
    if app_opts.env_files:
        raise DockitError(
            f"`dockit {cmd_name}` manages directory-to-profile bindings and cannot be used "
            "with --env-file."
        )
    scope, _ = resolve_scope_and_instance(
        cli_global=app_opts.global_mode,
        cli_name=app_opts.instance_name,
        env=env,
    )
    if scope == "global" or app_opts.instance_name is not None:
        raise DockitError(
            f"`dockit {cmd_name}` manages directory-to-profile bindings and cannot be used "
            "with -g/--global, DOCKIT_GLOBAL, or -n/--name."
        )


def _resolve_runtime_context(
    app_opts: AppOptions,
    *,
    allow_untargeted_interactive: bool,
) -> RuntimeContext:
    if app_opts.profile_id is not None and app_opts.profile_dir is not None:
        raise DockitError("Cannot specify both --profile/-p and --profile-dir.")

    caller_cwd = Path.cwd()
    env = os.environ
    data_dir = get_data_dir(env, caller_cwd)
    config_dir = get_config_dir(env, caller_cwd)

    scope, instance_name = resolve_scope_and_instance(
        cli_global=app_opts.global_mode,
        cli_name=app_opts.instance_name,
        env=env,
    )
    explicit_proj = has_explicit_project_dir(app_opts.project_dir, env)
    if scope == "global" and explicit_proj:
        raise DockitError(
            "Global mode (-g/--global or DOCKIT_GLOBAL) cannot be combined with "
            "--project-dir or DOCKIT_PROJECT_DIR."
        )

    workspace_root: Path | None = None
    bound_profile: str | None = None
    if scope == "workspace":
        config = load_config(config_dir)
        workspace_root, bound_profile = resolve_workspace(
            caller_cwd,
            config.projects,
            explicit_dir=app_opts.project_dir,
            env=env,
        )
        if is_inside_managed_workspaces(workspace_root, data_dir):
            raise DockitError(
                f"Directory '{workspace_root}' is inside Dockit's managed global workspaces root; "
                "use global mode (-g/--global) instead."
            )

    if app_opts.profile_dir is not None:
        profile = load_local_profile_dir(app_opts.profile_dir, caller_cwd=caller_cwd)
    else:
        profiles, warnings = discover_all_profiles(data_dir, strict=False)
        for warning in warnings:
            click.echo(f"Warning: {warning}", err=True)
        profile = resolve_target_profile(
            profiles,
            cli_profile=app_opts.profile_id,
            env_profile=env.get("DOCKIT_PROFILE"),
            bound_profile=None if scope == "global" else bound_profile,
            allow_untargeted_interactive=allow_untargeted_interactive,
            interactive=is_interactive(),
            global_mode=(scope == "global"),
        )

    return build_runtime_context(
        profile,
        project_root=workspace_root,
        caller_cwd=canonical_path(caller_cwd),
        data_dir=data_dir,
        config_dir=config_dir,
        scope=scope,
        instance_name=instance_name,
        base_env=env,
        env_files=app_opts.env_files,
    )


def _emit_launch_notices(rt_ctx: RuntimeContext, *, rebuild: bool) -> None:
    if rt_ctx.host_os != "windows" and rt_ctx.uid == "0":
        click.echo(
            "Note: Running as root sets DOCKIT_UID=0. Override DOCKIT_UID/DOCKIT_GID "
            "if the profile requires a non-root user.",
            err=True,
        )
    arch_note = platform_mismatch_note(rt_ctx.profile, rt_ctx.host_os, rt_ctx.host_arch)
    if arch_note:
        click.echo(arch_note, err=True)
    if rebuild:
        click.echo(
            f"Warning: Rebuilding '{rt_ctx.profile.full_id}' ({rt_ctx.project_name}) may "
            "interrupt running sessions or tasks in the target environment.",
            err=True,
        )


def command_shell(
    app_opts: AppOptions,
    *,
    rebuild: bool = False,
    env_vars: Sequence[str] = (),
    user: str | None = None,
) -> int:
    """Resolve runtime context and enter the target container shell."""
    rt_ctx = _resolve_runtime_context(app_opts, allow_untargeted_interactive=True)
    _emit_launch_notices(rt_ctx, rebuild=rebuild)
    return enter_shell(rt_ctx, rebuild=rebuild, env_vars=env_vars, user=user)


def _consume_opt_value(raw_args: list[str], idx: int, flag: str) -> tuple[str, int]:
    if idx + 1 >= len(raw_args):
        raise DockitError(f"Option '{flag}' for `dockit exec` requires an argument.")
    return raw_args[idx + 1], idx + 2


def _set_unique_opt(
    current: str | None,
    new_val: str,
    label: str,
    *,
    compare_canonical: bool = False,
) -> str:
    if current is not None:
        conflict = (
            canonical_path(current) != canonical_path(new_val)
            if compare_canonical
            else current != new_val
        )
        if conflict:
            raise DockitError(f"Conflicting {label} values: '{current}' and '{new_val}'.")
    return new_val


def _parse_exec_args(
    raw_args: list[str],
    root_opts: AppOptions | None,
) -> tuple[bool, bool, list[str], str | None, AppOptions, list[str]]:
    """Parse leading exec options before optional '--' and target COMMAND."""
    rebuild = False
    profile_id: str | None = None
    profile_dir: str | None = None
    project_dir: str | None = None
    global_mode = False
    instance_name: str | None = None
    env_files: list[str] = []
    env_vars: list[str] = []
    user: str | None = None

    idx = 0
    while idx < len(raw_args):
        token = raw_args[idx]
        if token == "--":
            idx += 1
            break
        if token in {"-h", "--help"}:
            return True, False, [], None, root_opts or AppOptions(), []
        if token == "--rebuild":
            rebuild = True
            idx += 1
            continue
        if token == "--global":
            global_mode = True
            idx += 1
            continue
        if token == "--profile":
            val, idx = _consume_opt_value(raw_args, idx, token)
            profile_id = _set_unique_opt(profile_id, val, "--profile/-p")
            continue
        if token.startswith("--profile="):
            profile_id = _set_unique_opt(profile_id, token.split("=", 1)[1], "--profile/-p")
            idx += 1
            continue
        if token == "--profile-dir":
            val, idx = _consume_opt_value(raw_args, idx, token)
            profile_dir = _set_unique_opt(
                profile_dir, val, "--profile-dir", compare_canonical=True
            )
            continue
        if token.startswith("--profile-dir="):
            profile_dir = _set_unique_opt(
                profile_dir,
                token.split("=", 1)[1],
                "--profile-dir",
                compare_canonical=True,
            )
            idx += 1
            continue
        if token == "--project-dir":
            val, idx = _consume_opt_value(raw_args, idx, token)
            project_dir = _set_unique_opt(
                project_dir, val, "--project-dir", compare_canonical=True
            )
            continue
        if token.startswith("--project-dir="):
            project_dir = _set_unique_opt(
                project_dir,
                token.split("=", 1)[1],
                "--project-dir",
                compare_canonical=True,
            )
            idx += 1
            continue
        if token == "--name":
            val, idx = _consume_opt_value(raw_args, idx, token)
            instance_name = _set_unique_opt(instance_name, val, "--name/-n")
            continue
        if token.startswith("--name="):
            instance_name = _set_unique_opt(instance_name, token.split("=", 1)[1], "--name/-n")
            idx += 1
            continue
        if token == "--env-file":
            val, idx = _consume_opt_value(raw_args, idx, token)
            env_files.append(val)
            continue
        if token.startswith("--env-file="):
            env_files.append(token.split("=", 1)[1])
            idx += 1
            continue
        if token == "--env":
            val, idx = _consume_opt_value(raw_args, idx, token)
            env_vars.append(val)
            continue
        if token.startswith("--env="):
            env_vars.append(token.split("=", 1)[1])
            idx += 1
            continue
        if token == "--user":
            user, idx = _consume_opt_value(raw_args, idx, token)
            continue
        if token.startswith("--user="):
            user = token.split("=", 1)[1]
            idx += 1
            continue
        if token.startswith("--"):
            raise DockitError(
                f"Unknown option '{token}' for `dockit exec` "
                "(pass '--' before the command if it starts with '-')."
            )
        if token.startswith("-") and len(token) > 1:
            pos = 1
            next_idx = idx + 1
            while pos < len(token):
                ch = token[pos]
                if ch == "h":
                    return True, False, [], None, root_opts or AppOptions(), []
                if ch == "g":
                    global_mode = True
                    pos += 1
                    continue
                if ch in {"p", "n", "e", "u"}:
                    if pos + 1 < len(token):
                        val = token[pos + 1 :]
                    else:
                        val, next_idx = _consume_opt_value(raw_args, idx, f"-{ch}")
                    if ch == "p":
                        profile_id = _set_unique_opt(profile_id, val, "--profile/-p")
                    elif ch == "n":
                        instance_name = _set_unique_opt(instance_name, val, "--name/-n")
                    elif ch == "e":
                        env_vars.append(val)
                    else:
                        user = val
                    break
                raise DockitError(
                    f"Unknown option '-{ch}' in '{token}' for `dockit exec` "
                    "(pass '--' before the command if it starts with '-')."
                )
            idx = next_idx
            continue
        break

    merged = _merge_target_options(
        root_opts,
        profile_id=profile_id,
        profile_dir=profile_dir,
        project_dir=project_dir,
        global_mode=global_mode,
        instance_name=instance_name,
        env_files=env_files,
    )
    return False, rebuild, env_vars, user, merged, raw_args[idx:]


@click.command("shell")
@_target_options
@click.option(
    "--rebuild",
    is_flag=True,
    help="Rebuild image and force-recreate the target service before entering.",
)
@click.option(
    "-e",
    "--env",
    "env_vars",
    multiple=True,
    help="Set or pass through an environment variable for this session (KEY=VAL or KEY).",
)
@click.option(
    "-u",
    "--user",
    default=None,
    help="Override container user (or UID[:GID]) for this shell session.",
)
@click.pass_context
def shell_cmd(
    ctx: click.Context,
    profile_id: str | None,
    profile_dir: str | None,
    project_dir: str | None,
    global_mode: bool,
    instance_name: str | None,
    env_files: tuple[str, ...],
    rebuild: bool,
    env_vars: tuple[str, ...],
    user: str | None,
) -> None:
    """Start or reuse the target environment and open a shell."""
    merged = _merge_target_options(
        ctx.obj,
        profile_id=profile_id,
        profile_dir=profile_dir,
        project_dir=project_dir,
        global_mode=global_mode,
        instance_name=instance_name,
        env_files=env_files,
    )
    rc = command_shell(merged, rebuild=rebuild, env_vars=env_vars, user=user)
    if rc != 0:
        ctx.exit(rc)


@click.command("exec", cls=RawArgsCommand, add_help_option=False)
@_target_options
@click.option(
    "--rebuild",
    is_flag=True,
    help="Rebuild image and force-recreate the target service before running COMMAND.",
)
@click.option(
    "-e",
    "--env",
    "env_vars",
    multiple=True,
    help="Set or pass through an environment variable for COMMAND (KEY=VAL or KEY).",
)
@click.option(
    "-u",
    "--user",
    default=None,
    help="Override container user (or UID[:GID]) for COMMAND.",
)
@click.option("-h", "--help", is_flag=True, help="Show this message and exit.")
@click.argument("command", nargs=-1, required=False)
@click.pass_context
def exec_cmd(ctx: click.Context, **_unused: Any) -> None:
    """Start or reuse the target environment and run a single command inside it."""
    want_help, rebuild, env_vars, user, merged, cmd_args = _parse_exec_args(ctx.args, ctx.obj)
    if want_help:
        click.echo(ctx.get_help())
        return
    if not cmd_args:
        raise DockitError(
            "Missing command for `dockit exec`. "
            "Usage: dockit exec [OPTIONS] [--] COMMAND [ARGS...]"
        )

    rt_ctx = _resolve_runtime_context(merged, allow_untargeted_interactive=True)
    _emit_launch_notices(rt_ctx, rebuild=rebuild)
    rc = exec_command(
        rt_ctx,
        cmd_args,
        rebuild=rebuild,
        allocate_tty=is_interactive(),
        env_vars=env_vars,
        user=user,
    )
    if rc != 0:
        ctx.exit(rc)


def _collect_filtered_managed_workspaces(
    merged: AppOptions,
    *,
    data_dir: Path,
    caller_cwd: Path,
    flag_label: str,
) -> tuple[list[Any], list[ManagedWorkspaceInfo]]:
    if merged.project_dir is not None or merged.env_files:
        raise DockitError(
            f"`dockit workspace {flag_label}` cannot be combined with --project-dir or --env-file."
        )
    if merged.profile_id is not None and merged.profile_dir is not None:
        raise DockitError("Cannot specify both --profile/-p and --profile-dir.")
    if merged.instance_name is not None:
        validate_instance_name(merged.instance_name, source_label="--name")

    profiles, warnings = discover_all_profiles(data_dir, strict=False)
    for warning in warnings:
        click.echo(f"Warning: {warning}", err=True)

    all_profiles = list(profiles)
    filter_profile_ids: set[str] | None = None
    if merged.profile_dir is not None:
        local_prof = load_local_profile_dir(merged.profile_dir, caller_cwd=caller_cwd)
        all_profiles.append(local_prof)
        filter_profile_ids = {local_prof.full_id}
    elif merged.profile_id is not None:
        matched = match_profiles(merged.profile_id, profiles)
        if not matched:
            raise DockitError(f"Profile '{merged.profile_id}' (from --profile) was not found.")
        filter_profile_ids = {p.full_id for p in matched}

    entries = list_managed_workspaces(data_dir, all_profiles)
    if filter_profile_ids is not None:
        entries = [e for e in entries if e.profile_id in filter_profile_ids]
    if merged.instance_name is not None:
        entries = [e for e in entries if e.instance_name == merged.instance_name]
    return all_profiles, entries


@click.command("workspace")
@_target_options
@click.option(
    "--ensure",
    is_flag=True,
    help="Create the managed global workspace directory if it does not exist yet.",
)
@click.option(
    "-l",
    "--list",
    "list_only",
    is_flag=True,
    help="List existing managed global workspace directories on disk.",
)
@click.option(
    "--prune",
    is_flag=True,
    help="Remove managed global workspace directories that have no associated dockit-* container.",
)
@click.option(
    "-y",
    "--yes",
    is_flag=True,
    help="Skip interactive confirmation for --prune.",
)
@click.pass_context
def workspace_cmd(
    ctx: click.Context,
    profile_id: str | None,
    profile_dir: str | None,
    project_dir: str | None,
    global_mode: bool,
    instance_name: str | None,
    env_files: tuple[str, ...],
    ensure: bool,
    list_only: bool,
    prune: bool,
    yes: bool,
) -> None:
    """Print the target host workspace path, list, or prune managed global workspaces."""
    merged = _merge_target_options(
        ctx.obj,
        profile_id=profile_id,
        profile_dir=profile_dir,
        project_dir=project_dir,
        global_mode=global_mode,
        instance_name=instance_name,
        env_files=env_files,
    )
    if sum(int(bool(flag)) for flag in (ensure, list_only, prune)) > 1:
        raise DockitError(
            "Specify at most one of --ensure, --list, or --prune for `dockit workspace`."
        )
    if yes and not prune:
        raise DockitError("`-y/--yes` can only be used with `dockit workspace --prune`.")

    if list_only or prune:
        caller_cwd = Path.cwd()
        env = os.environ
        data_dir = get_data_dir(env, caller_cwd)
        all_profiles, entries = _collect_filtered_managed_workspaces(
            merged,
            data_dir=data_dir,
            caller_cwd=caller_cwd,
            flag_label="--prune" if prune else "--list",
        )

        if list_only:
            if not entries:
                click.echo("No managed global workspaces found.")
                return
            print_table(
                ("Key", "Profile", "Instance", "Workspace"),
                [
                    (
                        entry.key,
                        entry.profile_id or "-",
                        entry.instance_name or "-",
                        str(entry.path),
                    )
                    for entry in entries
                ],
            )
            return

        active_envs = list_global_environments(all_profiles, data_dir=data_dir, env=env)
        referenced_names = {str(item.get("Name", "")) for item in active_envs}
        referenced_ws_keys = {
            path_identity_key(Path(str(item["Workspace"])))
            for item in active_envs
            if item.get("Workspace") and str(item["Workspace"]) != "-"
        }
        unreferenced = [
            entry
            for entry in entries
            if f"dockit-{entry.key}" not in referenced_names
            and path_identity_key(entry.path) not in referenced_ws_keys
        ]
        if not unreferenced:
            click.echo("No unreferenced managed global workspaces to prune.")
            return

        if not yes:
            if not is_interactive():
                raise DockitError(
                    "Confirmation required for `dockit workspace --prune` in non-interactive mode. "
                    "Pass --yes to confirm."
                )
            for entry in unreferenced:
                click.echo(
                    f"  {entry.path} (profile: {entry.profile_id or '-'}, "
                    f"instance: {entry.instance_name or '-'})",
                    err=True,
                )
            try:
                confirmed = click.confirm(
                    f"Permanently delete {len(unreferenced)} unreferenced "
                    "managed global workspace(s)?",
                    default=False,
                    err=True,
                )
            except (click.Abort, EOFError, KeyboardInterrupt) as exc:
                raise SelectionCancelledError("Selection cancelled.") from exc
            if not confirmed:
                raise SelectionCancelledError("Cancelled.")

        removed_count = 0
        for entry in unreferenced:
            if remove_managed_workspace(entry.path, data_dir):
                removed_count += 1
                click.echo(f"Pruned '{entry.path}'.")
        click.echo(f"Pruned {removed_count} managed global workspace(s).")
        return

    rt_ctx = _resolve_runtime_context(merged, allow_untargeted_interactive=False)
    if ensure and rt_ctx.scope == "global":
        rt_ctx.project_root.mkdir(parents=True, exist_ok=True)
    click.echo(str(rt_ctx.project_root))


@click.command("init")
@click.option(
    "-p",
    "--profile",
    "profile_id",
    default=None,
    shell_complete=complete_profile_id,
    help="Profile ID (full ID or path suffix) to bind to the target directory.",
)
@click.option(
    "--project-dir",
    default=None,
    type=click.Path(file_okay=False, path_type=str),
    help="Explicit host workspace directory to bind.",
)
@click.option(
    "--force",
    is_flag=True,
    help="Overwrite an existing different profile binding on the target directory.",
)
@click.pass_obj
def init_cmd(
    app_opts: AppOptions,
    profile_id: str | None,
    project_dir: str | None,
    force: bool,
) -> None:
    """Bind a workspace directory to an installed profile in global config.toml."""
    if app_opts.profile_dir is not None:
        raise DockitError(
            "Cannot bind a temporary --profile-dir with `dockit init`. "
            "Commit it to a Profile repository and install via `dockit repo add`, "
            "or run `dockit --profile-dir <dir>` directly."
        )
    caller_cwd = Path.cwd()
    env = os.environ
    merged = _merge_target_options(app_opts, profile_id=profile_id, project_dir=project_dir)
    _reject_runtime_flags_for_binding(merged, env, "init")

    if merged.profile_id is None:
        raise DockitError("Missing option '--profile' / '-p' for `dockit init`.")

    data_dir = get_data_dir(env, caller_cwd)
    config_dir = get_config_dir(env, caller_cwd)
    target_dir = resolve_binding_target(
        caller_cwd,
        explicit_dir=merged.project_dir,
        env=env,
    )
    if is_inside_managed_workspaces(target_dir, data_dir):
        raise DockitError(
            f"Directory '{target_dir}' is inside Dockit's managed global workspaces root "
            "and cannot be bound via `dockit init`."
        )

    profiles, warnings = discover_all_profiles(data_dir, strict=False)
    for warning in warnings:
        click.echo(f"Warning: {warning}", err=True)

    chosen = resolve_target_profile(
        profiles,
        cli_profile=merged.profile_id,
        env_profile=None,
        bound_profile=None,
        allow_untargeted_interactive=False,
        interactive=is_interactive(),
    )

    if bind_project(config_dir, target_dir, chosen.full_id, force=force):
        click.echo(f"Bound '{target_dir}' to '{chosen.full_id}'.")
    else:
        click.echo(f"Directory '{target_dir}' is already bound to '{chosen.full_id}'.")


@click.command("unbind")
@click.option(
    "--project-dir",
    default=None,
    type=click.Path(file_okay=False, path_type=str),
    help="Explicit host workspace directory to unbind.",
)
@click.pass_obj
def unbind_cmd(app_opts: AppOptions, project_dir: str | None) -> None:
    """Remove the global profile binding for the target directory."""
    if app_opts.profile_id is not None or app_opts.profile_dir is not None:
        raise DockitError(
            "`dockit unbind` removes the directory binding directly and cannot be used "
            "with -p/--profile or --profile-dir."
        )
    caller_cwd = Path.cwd()
    env = os.environ
    merged = _merge_target_options(app_opts, project_dir=project_dir)
    _reject_runtime_flags_for_binding(merged, env, "unbind")

    config_dir = get_config_dir(env, caller_cwd)
    target_dir = resolve_binding_target(
        caller_cwd,
        explicit_dir=merged.project_dir,
        env=env,
    )

    removed = unbind_project(config_dir, target_dir)
    if removed is not None:
        click.echo(f"Unbound '{target_dir}' (removed '{removed}').")
        return

    ancestor = find_bound_root(target_dir, load_config(config_dir).projects)
    if ancestor is not None:
        anc_dir, anc_profile = ancestor
        click.echo(
            f"Directory '{target_dir}' has no direct binding "
            f"(inherited from ancestor '{anc_dir}' -> '{anc_profile}'; "
            f"run `dockit unbind --project-dir \"{anc_dir}\"` to remove it)."
        )
    else:
        click.echo(f"Directory '{target_dir}' has no binding.")


def _format_binding_status(item: BindingStatus) -> str:
    issues: list[str] = []
    if not item.dir_exists:
        issues.append("directory missing")
    if not item.profile_available:
        issues.append("profile unavailable")
    return ", ".join(issues) if issues else "OK"


@click.command("bindings")
@click.option(
    "--prune",
    is_flag=True,
    help="Remove bindings whose directory is missing or profile is unavailable.",
)
def bindings_cmd(prune: bool) -> None:
    """List global workspace bindings or prune invalid entries."""
    caller_cwd = Path.cwd()
    env = os.environ
    config_dir = get_config_dir(env, caller_cwd)
    data_dir = get_data_dir(env, caller_cwd)
    profiles, warnings = discover_all_profiles(data_dir, strict=False)
    for warning in warnings:
        click.echo(f"Warning: {warning}", err=True)
    available_ids = {p.full_id for p in profiles}

    if prune:
        removed = prune_invalid_bindings(config_dir, available_ids)
        if not removed:
            click.echo("No invalid workspace bindings to prune.")
            return
        for workspace, profile_id in removed:
            click.echo(f"Pruned '{workspace}' ({profile_id}).")
        click.echo(f"Pruned {len(removed)} binding(s).")
        return

    items = list_bindings(config_dir, available_ids)
    if not items:
        click.echo("No workspace bindings configured.")
        return

    print_table(
        ("Profile", "Status", "Workspace"),
        [
            (
                item.profile_id,
                _format_binding_status(item),
                item.workspace,
            )
            for item in items
        ],
    )


@click.command("status")
@_target_options
@click.pass_context
def status_cmd(
    ctx: click.Context,
    profile_id: str | None,
    profile_dir: str | None,
    project_dir: str | None,
    global_mode: bool,
    instance_name: str | None,
    env_files: tuple[str, ...],
) -> None:
    """Show Compose service status for the current target environment."""
    merged = _merge_target_options(
        ctx.obj,
        profile_id=profile_id,
        profile_dir=profile_dir,
        project_dir=project_dir,
        global_mode=global_mode,
        instance_name=instance_name,
        env_files=env_files,
    )
    rt_ctx = _resolve_runtime_context(merged, allow_untargeted_interactive=False)
    rc = status_environment(rt_ctx)
    if rc != 0:
        ctx.exit(rc)


def _ensure_no_single_target_options(app_opts: AppOptions, cmd_name: str) -> None:
    if (
        app_opts.profile_id is not None
        or app_opts.profile_dir is not None
        or app_opts.project_dir is not None
        or app_opts.global_mode
        or app_opts.instance_name is not None
        or app_opts.env_files
    ):
        raise DockitError(
            "Single-target options (-p/--profile, --profile-dir, --project-dir, "
            "-g/--global, -n/--name, --env-file) cannot be combined with explicit "
            f"`dockit-*` project names or batch flags (--all/--orphans) in `dockit {cmd_name}`."
        )


def _resolve_named_global_targets(
    requested_names: Sequence[str],
    all_items: list[dict[str, Any]],
) -> list[str]:
    by_name = {str(item.get("Name", "")): item for item in all_items}
    resolved: list[str] = []
    seen: set[str] = set()
    for name in requested_names:
        if not name.startswith("dockit-"):
            raise DockitError(
                f"Invalid environment name '{name}': expected a 'dockit-*' project name "
                f"(pass -n/--name '{name}' or -p/--profile '<id>' to target an instance/profile, "
                "or run `dockit ps` to view 'dockit-*' project names)."
            )
        if name not in by_name:
            raise DockitError(
                f"Environment '{name}' was not found among active or stopped Dockit environments."
            )
        if name not in seen:
            seen.add(name)
            resolved.append(name)
    return resolved


@click.command("stop")
@_target_options
@click.argument("names", nargs=-1, shell_complete=complete_project_name)
@click.option(
    "--all",
    "stop_all",
    is_flag=True,
    help="Stop all `dockit-*` environments on this host.",
)
@click.pass_context
def stop_cmd(
    ctx: click.Context,
    profile_id: str | None,
    profile_dir: str | None,
    project_dir: str | None,
    global_mode: bool,
    instance_name: str | None,
    env_files: tuple[str, ...],
    names: tuple[str, ...],
    stop_all: bool,
) -> None:
    """Stop the target environment, named `dockit-*` environments, or --all."""
    merged = _merge_target_options(
        ctx.obj,
        profile_id=profile_id,
        profile_dir=profile_dir,
        project_dir=project_dir,
        global_mode=global_mode,
        instance_name=instance_name,
        env_files=env_files,
    )
    if names and stop_all:
        raise DockitError("Cannot specify both environment NAMES and --all for `dockit stop`.")

    if not names and not stop_all:
        rt_ctx = _resolve_runtime_context(merged, allow_untargeted_interactive=False)
        rc = stop_environment(rt_ctx)
        if rc != 0:
            ctx.exit(rc)
        return

    _ensure_no_single_target_options(merged, "stop")
    env = os.environ
    data_dir = get_data_dir(env, Path.cwd())
    profiles, _ = discover_all_profiles(data_dir, strict=False)
    items = list_global_environments(profiles, data_dir=data_dir, env=env)

    if stop_all:
        targets = [str(item["Name"]) for item in items]
        if not targets:
            click.echo("No dockit-* environments found.")
            return
    else:
        targets = _resolve_named_global_targets(names, items)

    rc = stop_projects(targets, env=env)
    if rc != 0:
        ctx.exit(rc)


@click.command("down")
@_target_options
@click.argument("names", nargs=-1, shell_complete=complete_project_name)
@click.option(
    "--all",
    "down_all",
    is_flag=True,
    help="Stop and remove all `dockit-*` environments on this host.",
)
@click.option(
    "--orphans",
    is_flag=True,
    help="Remove `dockit-*` environments whose workspace is missing or profile is unavailable.",
)
@click.option(
    "--purge",
    is_flag=True,
    help=(
        "Also permanently delete associated managed global workspace directory "
        "(<data-dir>/workspaces/<key>)."
    ),
)
@click.option(
    "-y",
    "--yes",
    is_flag=True,
    help="Skip interactive confirmation for --all, --orphans, or --purge.",
)
@click.pass_context
def down_cmd(
    ctx: click.Context,
    profile_id: str | None,
    profile_dir: str | None,
    project_dir: str | None,
    global_mode: bool,
    instance_name: str | None,
    env_files: tuple[str, ...],
    names: tuple[str, ...],
    down_all: bool,
    orphans: bool,
    purge: bool,
    yes: bool,
) -> None:
    """Remove containers/networks for the target, named `dockit-*`, --all, or --orphans."""
    merged = _merge_target_options(
        ctx.obj,
        profile_id=profile_id,
        profile_dir=profile_dir,
        project_dir=project_dir,
        global_mode=global_mode,
        instance_name=instance_name,
        env_files=env_files,
    )
    mode_count = int(bool(names)) + int(down_all) + int(orphans)
    if mode_count > 1:
        raise DockitError(
            "Specify at most one of environment NAMES, --all, or --orphans for `dockit down`."
        )

    if mode_count == 0:
        rt_ctx = _resolve_runtime_context(merged, allow_untargeted_interactive=False)
        if purge:
            if rt_ctx.scope != "global":
                raise DockitError(
                    "`dockit down --purge` only deletes managed global workspaces "
                    "(<data-dir>/workspaces/<key>) and cannot be used in workspace mode "
                    "(to protect host project directories)."
                )
            if not yes:
                if not is_interactive():
                    raise DockitError(
                        "Confirmation required for `dockit down --purge` in non-interactive mode. "
                        "Pass --yes to confirm."
                    )
                click.echo(
                    f"  {rt_ctx.project_name} (profile: {rt_ctx.profile.full_id}, "
                    f"managed workspace: {rt_ctx.project_root})",
                    err=True,
                )
                try:
                    confirmed = click.confirm(
                        "Remove this environment and permanently delete its "
                        "managed global workspace?",
                        default=False,
                        err=True,
                    )
                except (click.Abort, EOFError, KeyboardInterrupt) as exc:
                    raise SelectionCancelledError("Selection cancelled.") from exc
                if not confirmed:
                    raise SelectionCancelledError("Cancelled.")
        rc = down_environment(rt_ctx)
        if rc != 0:
            ctx.exit(rc)
        if purge:
            if remove_managed_workspace(rt_ctx.project_root, rt_ctx.data_dir):
                click.echo(f"Removed managed global workspace '{rt_ctx.project_root}'.")
        elif rt_ctx.scope == "global" and rt_ctx.project_root.is_dir():
            click.echo(
                f"Note: Managed global workspace preserved at '{rt_ctx.project_root}'. "
                "Run `dockit workspace --prune` to clean unreferenced global workspaces.",
                err=True,
            )
        return

    _ensure_no_single_target_options(merged, "down")
    env = os.environ
    data_dir = get_data_dir(env, Path.cwd())
    profiles, _ = discover_all_profiles(data_dir, strict=False)
    items = list_global_environments(profiles, data_dir=data_dir, env=env)
    by_name = {str(item.get("Name", "")): item for item in items}

    if names:
        targets = _resolve_named_global_targets(names, items)
        matched_items = [by_name[name] for name in targets]
    else:
        matched_items = (
            [item for item in items if item.get("IsOrphan")]
            if orphans
            else list(items)
        )
        if not matched_items:
            msg = (
                "No orphan dockit-* environments to remove."
                if orphans
                else "No dockit-* environments found."
            )
            click.echo(msg)
            return
        targets = [str(item["Name"]) for item in matched_items]

    managed_ws_paths: list[Path] = []
    seen_keys: set[str] = set()
    for item in matched_items:
        ws_str = str(item.get("Workspace", "-"))
        candidate: Path | None = None
        if ws_str != "-" and is_inside_managed_workspaces(
            ws_str, data_dir, strict_subdir=True
        ):
            candidate = Path(ws_str)
        else:
            proj_name = str(item.get("Name", ""))
            if proj_name.startswith("dockit-"):
                fallback = data_dir / "workspaces" / proj_name.removeprefix("dockit-")
                if fallback.is_dir():
                    candidate = fallback
        if candidate is not None and candidate.is_dir() and not candidate.is_symlink():
            key = path_identity_key(candidate)
            if key not in seen_keys:
                seen_keys.add(key)
                managed_ws_paths.append(candidate)

    purge_paths = managed_ws_paths if purge else []

    need_confirm = (not names) or purge
    if need_confirm and not yes:
        if not is_interactive():
            action_label = "`dockit down --purge`" if purge else "batch `dockit down`"
            raise DockitError(
                f"Confirmation required for {action_label} in non-interactive mode. "
                "Pass --yes to confirm."
            )
        for item in matched_items:
            issues = item.get("Issues") or []
            note = f" [{', '.join(issues)}]" if issues else ""
            click.echo(
                f"  {item['Name']} (profile: {item['Profile']}, "
                f"scope: {item.get('Scope', 'workspace')}, "
                f"workspace: {item['Workspace']}){note}",
                err=True,
            )
        if purge and purge_paths:
            click.echo("Managed global workspace(s) to permanently delete:", err=True)
            for ws_path in purge_paths:
                click.echo(f"  {ws_path}", err=True)
        prompt_msg = (
            f"Remove {len(matched_items)} environment(s) and permanently delete "
            f"{len(purge_paths)} managed global workspace(s)?"
            if purge and purge_paths
            else f"Remove {len(matched_items)} environment(s)?"
        )
        try:
            confirmed = click.confirm(prompt_msg, default=False, err=True)
        except (click.Abort, EOFError, KeyboardInterrupt) as exc:
            raise SelectionCancelledError("Selection cancelled.") from exc
        if not confirmed:
            raise SelectionCancelledError("Cancelled.")

    rc = down_projects(targets, env=env)
    if rc != 0:
        ctx.exit(rc)

    if purge:
        for ws_path in purge_paths:
            if remove_managed_workspace(ws_path, data_dir):
                click.echo(f"Removed managed global workspace '{ws_path}'.")
    elif managed_ws_paths:
        click.echo("Note: Managed global workspace(s) preserved:", err=True)
        for ws_path in managed_ws_paths:
            click.echo(f"  {ws_path}", err=True)
        click.echo(
            "Run `dockit workspace --prune` to clean unreferenced global workspaces.",
            err=True,
        )


def _format_ps_status(item: dict[str, Any]) -> str:
    base = str(item.get("Status", ""))
    issues = item.get("Issues") or []
    if issues:
        return f"{base} [{', '.join(issues)}]" if base else ", ".join(issues)
    return base


@click.command("ps")
def ps_cmd() -> None:
    """List all dockit-* Docker Compose environments with Profile, Scope, and Workspace."""
    env = os.environ
    data_dir = get_data_dir(env, Path.cwd())
    profiles, _ = discover_all_profiles(data_dir, strict=False)
    items = list_global_environments(profiles, data_dir=data_dir, env=env)
    if not items:
        click.echo("No dockit-* environments found.")
        return

    print_table(
        ("Name", "Profile", "Scope", "Status", "Workspace"),
        [
            (
                str(item.get("Name", "")),
                str(item.get("Profile", "-")),
                str(item.get("Scope", "workspace")),
                _format_ps_status(item),
                str(item.get("Workspace", "-")),
            )
            for item in items
        ],
    )


@click.command("compose", cls=RawArgsCommand, add_help_option=False)
@click.argument("compose_args", nargs=-1, required=False)
@click.pass_context
def compose_cmd(ctx: click.Context, **_unused: Any) -> None:
    """Forward raw arguments to `docker compose` for the target environment."""
    if is_compose_help_only(ctx.args):
        rc = passthrough_compose(None, ctx.args, env=os.environ)
    else:
        rt_ctx = _resolve_runtime_context(ctx.obj, allow_untargeted_interactive=False)
        rc = passthrough_compose(rt_ctx, ctx.args)
    if rc != 0:
        ctx.exit(rc)


def _probe_tool(args: list[str]) -> tuple[bool, str]:
    try:
        res = run_capture(args)
    except DockitError as exc:
        return False, str(exc)
    if res.returncode != 0:
        detail = res.stderr.strip() or res.stdout.strip() or f"exit code {res.returncode}"
        return False, detail
    first_line = (res.stdout.strip() or res.stderr.strip()).splitlines()
    return True, first_line[0] if first_line else "ok"


@click.command("doctor")
@click.pass_context
def doctor_cmd(ctx: click.Context) -> None:
    """Check host platform, directories, and external tool availability."""
    caller_cwd = Path.cwd()
    env = os.environ
    host_os = get_host_os()
    host_arch = get_host_arch()
    data_dir = get_data_dir(env, caller_cwd)
    config_dir = get_config_dir(env, caller_cwd)

    try:
        uid, gid = resolve_uid_gid(env, host_os=host_os)
        uid_gid_note = f"{uid}:{gid}"
    except DockitError as exc:
        uid_gid_note = f"invalid ({exc})"

    wsl_distro = env.get("WSL_DISTRO_NAME", "").strip()
    git_ok, git_info = _probe_tool(["git", "--version"])
    docker_ok, docker_info = _probe_tool(
        [
            "docker",
            "version",
            "--format",
            "Client {{.Client.Version}} / Server {{.Server.Version}}",
        ]
    )
    compose_ok, compose_info = _probe_tool(["docker", "compose", "version"])
    fzf_path = shutil.which("fzf")

    click.echo(f"Python: {platform.python_version()}")
    click.echo(f"Host: {host_os}/{host_arch}")
    click.echo(f"UID:GID: {uid_gid_note}")
    if wsl_distro:
        click.echo(f"WSL Distro: {wsl_distro} (handled as Linux)")
    if host_os != "windows" and uid_gid_note.startswith("0:"):
        click.echo("Note: Running as root (UID 0); override DOCKIT_UID/DOCKIT_GID if needed.")
    click.echo(f"Config Dir: {config_dir} ({'exists' if config_dir.exists() else 'not created'})")
    click.echo(f"Data Dir: {data_dir} ({'exists' if data_dir.exists() else 'not created'})")
    for label, ok, info in (
        ("git", git_ok, git_info),
        ("docker", docker_ok, docker_info),
        ("docker compose", compose_ok, compose_info),
    ):
        click.echo(f"{label}: {'OK - ' + info if ok else 'MISSING/ERROR - ' + info}")
    if fzf_path:
        click.echo(f"fzf: OK - {fzf_path}")
    else:
        click.echo("fzf: not found (optional; Click numbered prompt fallback active)")

    if not (git_ok and docker_ok and compose_ok):
        ctx.exit(1)
