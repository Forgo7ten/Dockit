"""Interactive terminal detection, fzf/Click selectors, and shell completion."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

import rich_click as click
from click.shell_completion import CompletionItem

from dockit.environment import (
    DEFAULT_INSTANCE_NAME,
    list_managed_workspaces,
    resolve_scope_and_instance,
)
from dockit.errors import DockitError, SelectionCancelledError
from dockit.paths import get_data_dir
from dockit.process import run_capture
from dockit.profiles import Profile, load_local_profile_dir, match_profiles
from dockit.repositories import discover_all_profiles, load_registry


def is_interactive() -> bool:
    """Return True when both stdin and stdout are attached to a TTY."""
    return bool(sys.stdin.isatty() and sys.stdout.isatty())


def format_profile_summary(profile: Profile) -> str:
    """Format single-line human-readable description with optional version and platform tags."""
    desc = " ".join(profile.description.split())
    tags: list[str] = []
    if profile.version:
        tags.append(" ".join(profile.version.split()))
    if profile.platforms:
        tags.append(", ".join(" ".join(p.split()) for p in profile.platforms))
    suffix = f" [{'; '.join(tags)}]" if tags else ""
    return f"{desc}{suffix}"


def select_with_fzf(
    candidates: Sequence[Profile],
    *,
    fzf_bin: str,
    prompt: str = "Profile> ",
) -> Profile:
    """Invoke fzf with ID and description columns to select a single profile."""
    if not candidates:
        raise DockitError("No profiles available for selection.")

    by_id = {profile.full_id: profile for profile in candidates}
    payload = (
        "\n".join(f"{p.full_id}\t{format_profile_summary(p)}" for p in candidates) + "\n"
    )
    try:
        completed = subprocess.run(
            [
                fzf_bin,
                "--no-multi",
                "--delimiter=\t",
                "--header",
                "Select profile (Enter: confirm, Esc: cancel)",
                "--prompt",
                prompt,
            ],
            input=payload,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdout=subprocess.PIPE,
            stderr=None,
            check=False,
        )
    except FileNotFoundError as exc:
        raise DockitError(f"Required selector command not found: {fzf_bin}") from exc
    except OSError as exc:
        raise DockitError(f"Failed to execute fzf selector '{fzf_bin}': {exc}") from exc
    except KeyboardInterrupt as exc:
        raise SelectionCancelledError("Selection cancelled.") from exc

    if completed.returncode in (1, 130):
        raise SelectionCancelledError("Selection cancelled.")
    if completed.returncode != 0:
        raise DockitError(f"fzf exited with unexpected status code {completed.returncode}.")

    selected_line = completed.stdout.rstrip("\r\n")
    selected_id = selected_line.split("\t", 1)[0] if selected_line else ""
    if not selected_id or selected_id not in by_id:
        raise DockitError(
            f"Unexpected fzf output format: {selected_line!r} is not an exact candidate profile ID."
        )
    return by_id[selected_id]


def select_with_click(candidates: Sequence[Profile]) -> Profile:
    """Render a numbered list to stderr and prompt for selection via Click."""
    if not candidates:
        raise DockitError("No profiles available for selection.")

    for index, profile in enumerate(candidates, start=1):
        click.echo(f"{index}. {profile.full_id}  {format_profile_summary(profile)}", err=True)

    try:
        choice = click.prompt(
            "Select profile",
            type=click.IntRange(1, len(candidates)),
            err=True,
        )
    except (click.Abort, EOFError, KeyboardInterrupt) as exc:
        raise SelectionCancelledError("Selection cancelled.") from exc

    return candidates[choice - 1]


def select_profile(
    candidates: Sequence[Profile],
    *,
    interactive: bool,
    prompt: str = "Profile> ",
) -> Profile:
    """Select one profile from candidates, requiring an interactive terminal."""
    if not candidates:
        raise DockitError(
            "No profiles available. Add a repository with `dockit repo add <source>`."
        )

    if not interactive:
        candidate_list = ", ".join(profile.full_id for profile in candidates)
        raise DockitError(
            "Cannot select profile in non-interactive mode. "
            f"Available candidates: {candidate_list}"
        )

    fzf_bin = shutil.which("fzf")
    if fzf_bin:
        return select_with_fzf(candidates, fzf_bin=fzf_bin, prompt=prompt)
    return select_with_click(candidates)


def _resolve_query(
    query: str,
    candidates: Sequence[Profile],
    *,
    source_label: str,
    interactive: bool,
) -> Profile:
    matches = match_profiles(query, candidates)
    if not matches:
        raise DockitError(
            f"Profile '{query}' (from {source_label}) was not found among installed profiles."
        )
    if len(matches) == 1:
        return matches[0]
    if interactive:
        return select_profile(matches, interactive=True)
    candidate_list = ", ".join(profile.full_id for profile in matches)
    raise DockitError(
        f"Ambiguous profile '{query}' (from {source_label}). "
        f"Matching profiles: {candidate_list}"
    )


def resolve_target_profile(
    candidates: Sequence[Profile],
    *,
    cli_profile: str | None,
    env_profile: str | None,
    bound_profile: str | None,
    allow_untargeted_interactive: bool,
    interactive: bool,
    global_mode: bool = False,
) -> Profile:
    """Resolve the target profile following strict priority without silent fallback."""
    if cli_profile is not None:
        if not cli_profile.strip():
            raise DockitError("Profile specified via --profile cannot be empty.")
        return _resolve_query(
            cli_profile,
            candidates,
            source_label="--profile",
            interactive=interactive,
        )

    if env_profile is not None and env_profile != "":
        if not env_profile.strip():
            raise DockitError("DOCKIT_PROFILE cannot be whitespace-only.")
        return _resolve_query(
            env_profile,
            candidates,
            source_label="DOCKIT_PROFILE",
            interactive=interactive,
        )

    if not global_mode and bound_profile is not None:
        exact_matches = [profile for profile in candidates if profile.full_id == bound_profile]
        if not exact_matches:
            raise DockitError(
                f"Bound profile '{bound_profile}' is unavailable. "
                "Install its repository or rebind with `dockit init --profile <id> --force` "
                "(or remove the binding with `dockit unbind`)."
            )
        return exact_matches[0]

    if allow_untargeted_interactive:
        if not candidates:
            raise DockitError(
                "No profiles available. Add a repository with `dockit repo add <source>` "
                "or pass `--profile-dir <dir>`."
            )
        if not interactive:
            if global_mode:
                raise DockitError(
                    "No profile specified for global mode in non-interactive mode. "
                    "Specify -p/--profile, --profile-dir, or set DOCKIT_PROFILE."
                )
            raise DockitError(
                "No profile specified or bound to this workspace in non-interactive mode. "
                "Specify -p/--profile, --profile-dir, set DOCKIT_PROFILE, or run "
                "`dockit init --profile <id>`."
            )
        return select_profile(candidates, interactive=True)

    if global_mode:
        raise DockitError(
            "A target profile is required for global mode. "
            "Specify -p/--profile, --profile-dir, or set DOCKIT_PROFILE."
        )
    raise DockitError(
        "A target profile is required for this command. "
        "Specify -p/--profile, --profile-dir, set DOCKIT_PROFILE, or bind the workspace with "
        "`dockit init --profile <id>`."
    )


def complete_repo_name(
    _ctx: click.Context,
    _param: click.Parameter,
    incomplete: str,
) -> list[CompletionItem]:
    """Return dynamic shell completion items for installed repository aliases."""
    try:
        repos = load_registry(get_data_dir(os.environ, Path.cwd()))
    except DockitError:
        return []
    return [
        CompletionItem(name, help=f"{rec.source} ({rec.branch})")
        for name, rec in sorted(repos.items())
        if name.startswith(incomplete)
    ]


def complete_profile_id(
    _ctx: click.Context,
    _param: click.Parameter,
    incomplete: str,
) -> list[CompletionItem]:
    """Return dynamic shell completion items for installed profiles and path suffixes."""
    try:
        profiles, _ = discover_all_profiles(get_data_dir(os.environ, Path.cwd()), strict=False)
    except DockitError:
        return []

    id_counts = Counter(p.id for p in profiles)
    items: list[CompletionItem] = []
    seen: set[str] = set()

    for prof in profiles:
        summary = format_profile_summary(prof)
        parts = prof.id.split("/")
        suffixes = tuple("/".join(parts[idx:]) for idx in range(len(parts)))
        if ":" in incomplete:
            candidates: tuple[str, ...] = (prof.full_id,)
        else:
            primary = prof.id if id_counts[prof.id] == 1 else prof.full_id
            candidates = (primary, *suffixes, prof.full_id)

        for value in candidates:
            if value not in seen and value.startswith(incomplete):
                seen.add(value)
                items.append(CompletionItem(value, help=summary))
                break
    return items


def complete_instance_name(
    ctx: click.Context,
    _param: click.Parameter,
    incomplete: str,
) -> list[CompletionItem]:
    """Return dynamic shell completion items for container instance names."""
    try:
        data_dir = get_data_dir(os.environ, Path.cwd())
        profiles, _ = discover_all_profiles(data_dir, strict=False)
    except DockitError:
        return []

    root_ctx = ctx.find_root()
    root_params = root_ctx.params if root_ctx is not None else {}
    cli_global = bool(ctx.params.get("global_mode") or root_params.get("global_mode"))
    try:
        scope, _ = resolve_scope_and_instance(cli_global=cli_global, env=os.environ)
    except DockitError:
        scope = "global" if cli_global else "workspace"

    raw_profile_dir = ctx.params.get("profile_dir") or root_params.get("profile_dir")
    raw_profile = (
        ctx.params.get("profile_id")
        or root_params.get("profile_id")
        or os.environ.get("DOCKIT_PROFILE")
    )

    all_profiles = list(profiles)
    matched_ids: set[str] | None = None
    if isinstance(raw_profile_dir, str) and raw_profile_dir.strip():
        try:
            local_prof = load_local_profile_dir(raw_profile_dir)
            all_profiles.append(local_prof)
            matched_ids = {local_prof.full_id}
        except DockitError:
            matched_ids = None
    elif isinstance(raw_profile, str) and raw_profile.strip():
        try:
            matched_ids = {p.full_id for p in match_profiles(raw_profile.strip(), profiles)}
        except DockitError:
            matched_ids = None

    try:
        managed = list_managed_workspaces(data_dir, all_profiles)
    except DockitError:
        managed = []

    by_instance: dict[str, list[str]] = {DEFAULT_INSTANCE_NAME: []}
    if scope == "global":
        for info in managed:
            if not info.exact_instance or info.instance_name is None:
                continue
            if matched_ids is not None and info.profile_id not in matched_ids:
                continue
            owners = by_instance.setdefault(info.instance_name, [])
            if info.profile_id and info.profile_id not in owners:
                owners.append(info.profile_id)

    items: list[CompletionItem] = []
    for inst_name in sorted(
        by_instance,
        key=lambda n: (0 if n == DEFAULT_INSTANCE_NAME else 1, n),
    ):
        if not inst_name.startswith(incomplete):
            continue
        owners = by_instance[inst_name]
        help_text = (
            f"Existing global workspace ({', '.join(owners)})"
            if owners
            else "Default instance"
        )
        items.append(CompletionItem(inst_name, help=help_text))
    return items


def complete_project_name(
    ctx: click.Context,
    param: click.Parameter,
    incomplete: str,
) -> list[CompletionItem]:
    """Return dynamic shell completion items for active/stopped `dockit-*` Compose projects."""
    root_ctx = ctx.find_root()
    root_params = root_ctx.params if root_ctx is not None else {}
    for params in (ctx.params, root_params):
        if (
            params.get("profile_id")
            or params.get("profile_dir")
            or params.get("project_dir")
            or params.get("global_mode")
            or params.get("instance_name")
            or params.get("env_files")
            or params.get("stop_all")
            or params.get("down_all")
            or params.get("orphans")
        ):
            return []

    already_selected: set[str] = set()
    if param.name:
        existing = ctx.params.get(param.name)
        if isinstance(existing, str):
            already_selected.add(existing)
        elif isinstance(existing, (list, tuple, set)):
            already_selected.update(str(item) for item in existing)

    try:
        res = run_capture(["docker", "compose", "ls", "--all", "--format", "json"])
    except DockitError:
        return []
    if res.returncode != 0 or not res.stdout.strip():
        return []
    try:
        parsed = json.loads(res.stdout)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []

    items: list[CompletionItem] = []
    seen: set[str] = set()
    for entry in parsed:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("Name", ""))
        if (
            name.startswith("dockit-")
            and name.startswith(incomplete)
            and name not in already_selected
            and name not in seen
        ):
            seen.add(name)
            items.append(CompletionItem(name, help=str(entry.get("Status", ""))))
    items.sort(key=lambda item: item.value)
    return items
