"""Repository management CLI subcommands (`dockit repo ...`)."""

from __future__ import annotations

import os
from pathlib import Path

import rich_click as click

from dockit.commands import print_table
from dockit.errors import DockitError
from dockit.paths import get_data_dir
from dockit.repositories import (
    RepoLocalStatus,
    UpdateRepoResult,
    add_repo,
    check_repo,
    list_repos,
    load_registry,
    preview_repo,
    remove_repo,
    update_repo,
)
from dockit.selector import complete_repo_name, format_profile_summary

_CHECK_STATUS_LABELS = {
    "up_to_date": "Up to date",
    "update_available": "Update available",
    "local_ahead": "Local ahead",
    "diverged": "Diverged",
    "dirty": "Dirty",
    "wrong_branch": "Wrong branch",
    "failed": "Check failed",
}


@click.group("repo")
def repo_group() -> None:
    """Manage installed Profile repositories."""


@repo_group.command("add")
@click.argument("source")
@click.option(
    "--branch",
    default=None,
    help="Git branch to install or preview (defaults to remote default branch).",
)
@click.option("--name", default=None, help="Alias for the installed repository.")
@click.option(
    "--list",
    "list_only",
    is_flag=True,
    help="Preview profiles from the repository without installing it.",
)
def repo_add_cmd(
    source: str,
    branch: str | None,
    name: str | None,
    list_only: bool,
) -> None:
    """Install or preview a Profile repository from a Git source."""
    caller_cwd = Path.cwd()
    if list_only:
        preview = preview_repo(source, caller_cwd=caller_cwd, branch=branch)
        click.echo(f"{preview.display_source} ({preview.branch}, {preview.commit})")
        for profile in preview.profiles:
            click.echo(f"  {profile.id}   {format_profile_summary(profile)}")
        click.echo(f"{len(preview.profiles)} profiles available. Not installed.")
        return

    data_dir = get_data_dir(os.environ, caller_cwd)
    result = add_repo(
        source,
        data_dir=data_dir,
        caller_cwd=caller_cwd,
        branch=branch,
        name=name,
    )
    click.echo(
        f"Installed repository '{result.record.name}' "
        f"({result.record.branch}, {result.commit}) with {len(result.profiles)} profile(s)."
    )
    if not result.profiles:
        click.echo("Note: This repository is a valid empty template with 0 profiles.")


def _format_local_status(status: RepoLocalStatus) -> str:
    if status.error:
        return status.error
    issues: list[str] = []
    if status.branch_mismatch:
        issues.append(f"wrong branch ({status.current_branch or 'detached'})")
    if status.is_dirty:
        issues.append("dirty")
    return ", ".join(issues) if issues else "OK"


def _run_repo_list(paths_only: bool) -> None:
    statuses = list_repos(get_data_dir(os.environ, Path.cwd()))
    if paths_only:
        for item in statuses:
            if item.exists and item.error is None:
                click.echo(str(item.checkout_path))
            else:
                click.echo(
                    f"Warning: {item.record.name}: {item.error or 'checkout unavailable'}",
                    err=True,
                )
        return

    if not statuses:
        click.echo("No repositories installed. Add one with `dockit repo add <source>`.")
        return

    print_table(
        ("Name", "Branch", "Commit", "Status", "Source"),
        [
            (
                item.record.name,
                item.record.branch,
                item.head_commit or "-",
                _format_local_status(item),
                item.record.source,
            )
            for item in statuses
        ],
    )


for _list_name, _list_help in (
    ("list", "List installed repositories and their local Git status."),
    ("ls", "Alias for `dockit repo list`."),
):
    repo_group.add_command(
        click.RichCommand(
            _list_name,
            callback=_run_repo_list,
            params=[
                click.Option(
                    ["--path", "paths_only"],
                    is_flag=True,
                    help="Print only valid checkout absolute paths, one per line.",
                )
            ],
            help=_list_help,
        )
    )


@repo_group.command("check")
@click.argument("name", required=False, shell_complete=complete_repo_name)
@click.pass_context
def repo_check_cmd(ctx: click.Context, name: str | None) -> None:
    """Fetch remote branch state and report update status without modifying checkouts."""
    data_dir = get_data_dir(os.environ, Path.cwd())
    if name is not None:
        results = [check_repo(data_dir, name)]
    else:
        repos = load_registry(data_dir)
        if not repos:
            click.echo("No repositories installed.")
            return
        results = [check_repo(data_dir, repo_name) for repo_name in sorted(repos)]

    print_table(
        ("Name", "Branch", "Local", "Remote", "Status", "Detail"),
        [
            (
                res.name,
                res.branch,
                res.local_commit or "-",
                res.remote_commit or "-",
                _CHECK_STATUS_LABELS.get(res.status, res.status),
                res.message,
            )
            for res in results
        ],
    )

    if any(res.status == "failed" for res in results):
        ctx.exit(1)


def _print_update_result(res: UpdateRepoResult) -> None:
    if res.already_up_to_date:
        click.echo(f"{res.name} ({res.branch}): already up to date ({res.new_commit}).")
        return

    click.echo(f"{res.name} ({res.branch}): {res.old_commit} -> {res.new_commit}")
    for line in res.commit_log:
        click.echo(f"  {line}")
    if res.added_profiles or res.modified_profiles or res.removed_profiles:
        click.echo("Profiles:")
    for pid in res.added_profiles:
        click.echo(f"  + {pid}")
    for pid in res.modified_profiles:
        click.echo(f"  ~ {pid}")
    for pid in res.removed_profiles:
        click.echo(f"  - {pid}")
    if res.shared_files_changed:
        click.echo("Shared files changed:")
        for relpath in res.shared_files_changed:
            click.echo(f"  {relpath}")
    click.echo(
        "Updated. Running environments have not been recreated. "
        "Use `dockit shell --rebuild` when you want to apply the new build/configuration."
    )


@repo_group.command("update")
@click.argument("name", required=False, shell_complete=complete_repo_name)
@click.option("--all", "update_all", is_flag=True, help="Update all installed repositories.")
@click.option(
    "--force",
    is_flag=True,
    help="Reset diverged or ahead branch to origin/<branch> after protocol validation.",
)
@click.pass_context
def repo_update_cmd(
    ctx: click.Context,
    name: str | None,
    update_all: bool,
    force: bool,
) -> None:
    """Fast-forward (or --force align) one or all installed repositories after validation."""
    if (name is not None) == update_all:
        raise DockitError("Specify either a repository NAME or --all.")

    data_dir = get_data_dir(os.environ, Path.cwd())
    if not update_all:
        assert name is not None
        _print_update_result(update_repo(data_dir, name, force=force))
        return

    repos = load_registry(data_dir)
    if not repos:
        click.echo("No repositories installed.")
        return

    had_failure = False
    for repo_name in sorted(repos):
        try:
            res = update_repo(data_dir, repo_name, force=force)
        except DockitError as exc:
            click.echo(f"Error ({repo_name}): {exc}", err=True)
            had_failure = True
        else:
            _print_update_result(res)

    if had_failure:
        ctx.exit(1)


def _run_repo_remove(name: str, force: bool) -> None:
    record = remove_repo(get_data_dir(os.environ, Path.cwd()), name, force=force)
    click.echo(f"Removed repository '{record.name}' ({record.branch}).")
    click.echo(
        "Running/stopped containers, images, project bindings, and host persistent data "
        "were left untouched. Use `dockit ps` or `dockit down --orphans` to clean up containers."
    )


for _rm_name, _rm_help in (
    ("remove", "Safely remove a managed repository checkout and its registration."),
    ("rm", "Alias for `dockit repo remove`."),
):
    repo_group.add_command(
        click.RichCommand(
            _rm_name,
            callback=_run_repo_remove,
            params=[
                click.Argument(["name"], shell_complete=complete_repo_name),
                click.Option(
                    ["--force"],
                    is_flag=True,
                    help="Force removal even when checkout is dirty, diverged, or detached.",
                ),
            ],
            help=_rm_help,
        )
    )
