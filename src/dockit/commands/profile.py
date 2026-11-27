"""Profile discovery, inspection, scaffolding, and validation CLI subcommands."""

from __future__ import annotations

import os
import shlex
from pathlib import Path

import rich_click as click

from dockit.commands import print_table
from dockit.commands.environment import AppOptions
from dockit.errors import DockitError
from dockit.paths import canonical_path, get_data_dir, looks_like_local_path
from dockit.profiles import (
    Profile,
    load_local_profile_dir,
    scaffold_profile,
    scan_repo_profiles,
    validate_profile,
)
from dockit.repositories import discover_all_profiles, get_repo_head_info
from dockit.selector import (
    complete_profile_id,
    complete_repo_name,
    is_interactive,
    resolve_target_profile,
)


@click.group("profile")
def profile_group() -> None:
    """Inspect, scaffold, and validate Profiles."""


def _run_profile_list(repo_name: str | None) -> None:
    data_dir = get_data_dir(os.environ, Path.cwd())
    profiles, warnings = discover_all_profiles(data_dir, repo_filter=repo_name, strict=False)
    for warning in warnings:
        click.echo(f"Warning: {warning}", err=True)

    if not profiles:
        click.echo("No profiles available.")
        return

    print_table(
        ("Full ID", "Service", "Version", "Workdir", "Description"),
        [
            (
                profile.full_id,
                profile.service,
                profile.version or "-",
                profile.workdir,
                profile.description,
            )
            for profile in profiles
        ],
    )


for _ls_name, _ls_help in (
    ("list", "List available Profiles across installed repositories."),
    ("ls", "Alias for `dockit profile list`."),
):
    profile_group.add_command(
        click.RichCommand(
            _ls_name,
            callback=_run_profile_list,
            params=[
                click.Option(
                    ["--repo", "repo_name"],
                    default=None,
                    shell_complete=complete_repo_name,
                    help="Filter by installed repository alias.",
                )
            ],
            help=_ls_help,
        )
    )


@profile_group.command("show")
@click.argument("profile_id", shell_complete=complete_profile_id)
def profile_show_cmd(profile_id: str) -> None:
    """Display detailed metadata and repository checkout info for a Profile."""
    data_dir = get_data_dir(os.environ, Path.cwd())
    profiles, warnings = discover_all_profiles(data_dir, strict=False)
    for warning in warnings:
        click.echo(f"Warning: {warning}", err=True)

    profile = resolve_target_profile(
        profiles,
        cli_profile=profile_id,
        env_profile=None,
        bound_profile=None,
        allow_untargeted_interactive=False,
        interactive=is_interactive(),
    )
    commit, current_branch = get_repo_head_info(data_dir, profile.repo_name)
    branch = current_branch or profile.repo_branch
    readme_path = profile.path / "README.md"
    readme_value = str(readme_path) if readme_path.is_file() else "-"

    click.echo(f"Full ID: {profile.full_id}")
    click.echo(f"Repo: {profile.repo_name}")
    click.echo(f"Source: {profile.repo_source}")
    click.echo(f"Branch: {branch}")
    click.echo(f"Commit: {commit or '-'}")
    click.echo(f"Description: {profile.description}")
    click.echo(f"Version: {profile.version or '-'}")
    click.echo(f"Path: {profile.path}")
    click.echo(f"Compose File: {profile.compose_file}")
    click.echo(f"Service: {profile.service}")
    click.echo(f"Shell: {shlex.join(profile.shell)}")
    click.echo(f"Workdir: {profile.workdir}")
    click.echo(f"Hosts: {', '.join(profile.hosts) if profile.hosts else 'any'}")
    click.echo(f"Platforms: {', '.join(profile.platforms) if profile.platforms else '-'}")
    click.echo(f"README: {readme_value}")


@profile_group.command("new")
@click.argument("profile_id")
@click.option(
    "--repo-dir",
    default=None,
    type=click.Path(file_okay=False, path_type=str),
    help="Target Profile repository root directory (defaults to current directory).",
)
def profile_new_cmd(profile_id: str, repo_dir: str | None) -> None:
    """Scaffold a compliant 4-file Profile directory under profiles/<PROFILE_ID>."""
    caller_cwd = Path.cwd()
    target_repo = canonical_path(repo_dir, cwd=caller_cwd) if repo_dir else caller_cwd
    created_dir = scaffold_profile(profile_id, repo_root=target_repo)
    click.echo(f"Created profile '{profile_id.strip()}' at '{created_dir}'.")


def _find_repo_root_for_profiles_subtree(resolved_dir: Path) -> Path | None:
    if resolved_dir.name == "profiles" and resolved_dir.is_dir():
        return resolved_dir.parent
    candidates = [p for p in resolved_dir.parents if p.name == "profiles"]
    if not candidates:
        return None
    for cand in candidates:
        if (cand.parent / ".git").exists():
            return cand.parent
    return candidates[0].parent


def _resolve_local_dir_targets(target_dir: Path, caller_cwd: Path) -> list[Profile] | None:
    resolved = target_dir.resolve()
    if (resolved / "profile.toml").is_file():
        return [load_local_profile_dir(resolved, caller_cwd=caller_cwd)]
    if (resolved / "profiles").is_dir():
        profs, _ = scan_repo_profiles(
            resolved,
            repo_name="local-repo",
            repo_key="local-repo",
            repo_source=str(resolved),
            repo_branch="-",
            strict=True,
        )
        return profs
    repo_root = _find_repo_root_for_profiles_subtree(resolved)
    if repo_root is not None and (repo_root / "profiles").is_dir():
        profs, _ = scan_repo_profiles(
            repo_root,
            repo_name="local-repo",
            repo_key="local-repo",
            repo_source=str(repo_root),
            repo_branch="-",
            strict=True,
        )
        return [p for p in profs if p.path == resolved or p.path.is_relative_to(resolved)]
    return None


def _find_enclosing_source_repo_root(caller_cwd: Path) -> Path | None:
    resolved_cwd = caller_cwd.resolve()
    if (resolved_cwd / "profiles").is_dir():
        return resolved_cwd
    return _find_repo_root_for_profiles_subtree(resolved_cwd)


def _resolve_validation_targets(target: str | None, caller_cwd: Path) -> list[Profile]:
    if target is None:
        local_targets = _resolve_local_dir_targets(caller_cwd, caller_cwd)
        if local_targets is not None:
            return local_targets
        raise DockitError(
            "Current directory has neither 'profile.toml' nor 'profiles/'. "
            "Pass a directory path or installed profile ID."
        )

    candidate = Path(os.path.expanduser(target))
    if not candidate.is_absolute():
        candidate = caller_cwd / candidate

    if candidate.exists():
        if not candidate.is_dir():
            raise DockitError(f"Validation target path is not a directory: {candidate}")
        local_targets = _resolve_local_dir_targets(candidate, caller_cwd)
        if local_targets is not None:
            return local_targets
        raise DockitError(
            f"Directory '{candidate}' contains neither 'profile.toml' nor 'profiles/'."
        )

    if looks_like_local_path(target):
        raise DockitError(f"Validation target path does not exist: {target}")

    if ":" not in target:
        local_repo_root = _find_enclosing_source_repo_root(caller_cwd)
        if local_repo_root is not None:
            repo_rel = local_repo_root / "profiles" / target
            if repo_rel.is_dir():
                local_targets = _resolve_local_dir_targets(repo_rel, caller_cwd)
                if local_targets is not None:
                    return local_targets

    data_dir = get_data_dir(os.environ, caller_cwd)
    installed, warnings = discover_all_profiles(data_dir, strict=False)
    for warning in warnings:
        click.echo(f"Warning: {warning}", err=True)
    chosen = resolve_target_profile(
        installed,
        cli_profile=target,
        env_profile=None,
        bound_profile=None,
        allow_untargeted_interactive=False,
        interactive=is_interactive(),
    )
    return [chosen]


@profile_group.command("validate")
@click.argument("target", required=False, shell_complete=complete_profile_id)
@click.option(
    "--offline",
    is_flag=True,
    help="Validate manifest and file constraints only without invoking `docker compose config`.",
)
@click.pass_obj
def profile_validate_cmd(
    app_opts: AppOptions | None,
    target: str | None,
    offline: bool,
) -> None:
    """Validate a local profile directory, repository root, or installed profile."""
    caller_cwd = Path.cwd()
    env_files = app_opts.env_files if app_opts is not None else ()
    profiles = _resolve_validation_targets(target, caller_cwd)
    if not profiles:
        click.echo("Valid empty profile target (0 profiles).")
        return

    for prof in profiles:
        validate_profile(prof, offline=offline, env=os.environ, env_files=env_files)
        click.echo(f"OK: {prof.id} ({prof.path})")

    mode_label = "manifest/static" if offline else "manifest + docker compose config"
    click.echo(f"Validated {len(profiles)} profile(s) ({mode_label}).")
