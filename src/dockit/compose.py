"""Docker Compose v2 orchestration, shell/exec entry, and global ps enrichment."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from dockit.environment import (
    RuntimeContext,
    is_inside_managed_workspaces,
    parse_instance_key,
)
from dockit.errors import DockitError
from dockit.paths import get_data_dir, path_identity_key
from dockit.process import run_capture, run_process
from dockit.profiles import Profile, load_local_profile_dir

_COMPOSE_TOP_VALUE_FLAGS = frozenset(
    {
        "-f",
        "--file",
        "-p",
        "--project-name",
        "--profile",
        "--env-file",
        "--project-directory",
        "--ansi",
        "--progress",
        "--parallel",
    }
)
_COMPOSE_RUN_VALUE_FLAGS = frozenset(
    {
        "-e",
        "--env",
        "--env-file",
        "-l",
        "--label",
        "-u",
        "--user",
        "-p",
        "--publish",
        "-v",
        "--volume",
        "-w",
        "--workdir",
        "--name",
        "--entrypoint",
        "--cap-add",
        "--cap-drop",
    }
)
_PROFILE_DATA_SUBPATH_RE = re.compile(
    r"\$\{?DOCKIT_PROFILE_DATA_DIR(?:[:?][^}]*)?\}?(?:/([A-Za-z0-9._/-]+))?"
)


def compose_base_args(ctx: RuntimeContext) -> list[str]:
    """Return base `docker compose` argv prefix bound to the target profile and project."""
    args = [
        "docker",
        "compose",
        "--project-directory",
        str(ctx.profile.path),
        "-f",
        str(ctx.profile.compose_file),
    ]
    for env_file in ctx.env_files:
        args.extend(["--env-file", str(env_file)])
    args.extend(["-p", ctx.project_name])
    return args


def _effective_compose_cwd(ctx: RuntimeContext) -> Path | None:
    for candidate in (ctx.caller_cwd, ctx.project_root, ctx.profile.path):
        if candidate.is_dir():
            return candidate
    return None


def run_compose(
    ctx: RuntimeContext,
    argv: Sequence[str],
    *,
    protect_orphans: bool = False,
    stdout_to_stderr: bool = False,
) -> int:
    """Execute a `docker compose` subcommand for the target RuntimeContext."""
    env = dict(ctx.environment)
    if protect_orphans:
        env["COMPOSE_REMOVE_ORPHANS"] = "false"
    extra: dict[str, Any] = {"stdout_to_stderr": True} if stdout_to_stderr else {}
    return run_process(
        compose_base_args(ctx) + list(argv),
        cwd=_effective_compose_cwd(ctx),
        env=env,
        **extra,
    )


def _extract_profile_data_subdirs(compose_file: Path) -> tuple[bool, list[str]]:
    try:
        text = compose_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False, []

    used = False
    subdirs: list[str] = []
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        if "DOCKIT_PROFILE_DATA_DIR" not in line:
            continue
        used = True
        for match in _PROFILE_DATA_SUBPATH_RE.finditer(line):
            sub = match.group(1)
            if not sub:
                continue
            cleaned = sub.strip("/")
            parts = [p for p in cleaned.split("/") if p]
            if parts and all(p not in {".", ".."} for p in parts):
                rel = "/".join(parts)
                if rel not in subdirs:
                    subdirs.append(rel)
    return used, subdirs


def _prepare_host_dirs_for_launch(ctx: RuntimeContext) -> None:
    if ctx.scope == "global":
        ctx.project_root.mkdir(parents=True, exist_ok=True)
    used, subdirs = _extract_profile_data_subdirs(ctx.profile.compose_file)
    if used:
        ctx.profile_data_dir.mkdir(parents=True, exist_ok=True)
        for rel in subdirs:
            ctx.profile_data_dir.joinpath(*rel.split("/")).mkdir(parents=True, exist_ok=True)


def _ensure_service_up(ctx: RuntimeContext, *, rebuild: bool) -> int:
    _prepare_host_dirs_for_launch(ctx)
    up_args = (
        ["up", "-d", "--build", "--force-recreate"]
        if rebuild
        else ["up", "-d", "--no-recreate"]
    )
    return run_compose(
        ctx,
        [*up_args, ctx.profile.service],
        protect_orphans=True,
        stdout_to_stderr=True,
    )


def _build_exec_flags(
    *,
    allocate_tty: bool = True,
    env_vars: Sequence[str] = (),
    user: str | None = None,
) -> list[str]:
    flags: list[str] = []
    if not allocate_tty:
        flags.append("-T")
    if user is not None:
        if not user.strip():
            raise DockitError("Container user specified via -u/--user cannot be empty.")
        flags.extend(["-u", user])
    for item in env_vars:
        if not item.strip() or item.startswith("="):
            raise DockitError(f"Invalid environment variable specification {item!r}.")
        flags.extend(["-e", item])
    return flags


def enter_shell(
    ctx: RuntimeContext,
    *,
    rebuild: bool = False,
    env_vars: Sequence[str] = (),
    user: str | None = None,
) -> int:
    """Start or reuse the target service and exec into the profile's shell command."""
    exec_flags = _build_exec_flags(allocate_tty=True, env_vars=env_vars, user=user)
    rc = _ensure_service_up(ctx, rebuild=rebuild)
    if rc != 0:
        return rc
    return run_compose(
        ctx,
        ["exec", *exec_flags, "-w", ctx.container_workdir, ctx.profile.service, *ctx.profile.shell],
    )


def exec_command(
    ctx: RuntimeContext,
    command: Sequence[str],
    *,
    rebuild: bool = False,
    allocate_tty: bool = True,
    env_vars: Sequence[str] = (),
    user: str | None = None,
) -> int:
    """Start or reuse the target service and execute a one-shot command in container_workdir."""
    if not command:
        raise DockitError("Missing command to execute.")
    exec_flags = _build_exec_flags(
        allocate_tty=allocate_tty,
        env_vars=env_vars,
        user=user,
    )
    rc = _ensure_service_up(ctx, rebuild=rebuild)
    if rc != 0:
        return rc
    return run_compose(
        ctx,
        ["exec", *exec_flags, "-w", ctx.container_workdir, ctx.profile.service, *command],
    )


def status_environment(ctx: RuntimeContext) -> int:
    """Show Compose service status including stopped containers."""
    return run_compose(ctx, ["ps", "--all"])


def stop_environment(ctx: RuntimeContext) -> int:
    """Stop services for the current target environment."""
    return run_compose(ctx, ["stop"])


def down_environment(ctx: RuntimeContext) -> int:
    """Stop and remove containers/networks for the target environment without deleting data."""
    return run_compose(ctx, ["down"])


def stop_projects(
    project_names: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
) -> int:
    """Stop one or more `dockit-*` Compose projects directly by project name."""
    exit_code = 0
    for name in project_names:
        if not name.startswith("dockit-"):
            raise DockitError(f"Refusing to stop non-Dockit project '{name}'.")
        rc = run_process(["docker", "compose", "-p", name, "stop"], env=env)
        if rc != 0 and exit_code == 0:
            exit_code = rc
    return exit_code


def down_projects(
    project_names: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
) -> int:
    """Remove containers and default networks for `dockit-*` Compose projects by name."""
    exit_code = 0
    for name in project_names:
        if not name.startswith("dockit-"):
            raise DockitError(f"Refusing to remove non-Dockit project '{name}'.")
        rc = run_process(["docker", "compose", "-p", name, "down"], env=env)
        if rc != 0 and exit_code == 0:
            exit_code = rc
    return exit_code


def is_compose_help_only(raw_args: Sequence[str]) -> bool:
    """Return True if raw compose args only request top-level Compose help."""
    return not raw_args or (len(raw_args) == 1 and raw_args[0] in {"-h", "--help"})


def _validate_compose_top_args(raw_args: Sequence[str]) -> tuple[int | None, bool]:
    """Scan leading top-level flags before subcommand; return (subcmd_idx, is_help)."""
    idx = 0
    while idx < len(raw_args):
        token = raw_args[idx]
        if token == "--":
            return None, False
        if token in {"-h", "--help"}:
            return None, True
        if token in {"-p", "--project-name"} or token.startswith(("-p=", "--project-name=")):
            raise DockitError(
                f"Option '{token}' cannot be passed after `dockit compose` "
                "(place Dockit `-p/--profile` before `compose`, e.g. `dockit -p <id> compose ...`; "
                "overriding the managed Compose project name is not allowed)."
            )
        if (
            token in {"-g", "--global", "-n", "--name", "--profile-dir", "--project-dir"}
            or token.startswith(("--name=", "--profile-dir=", "--project-dir="))
        ):
            raise DockitError(
                f"Dockit target option '{token}' must be placed before `compose` "
                "(e.g. `dockit -g -p <id> compose ...`)."
            )
        if token in _COMPOSE_TOP_VALUE_FLAGS:
            idx += 2
            continue
        if token.startswith("-"):
            idx += 1
            continue
        return idx, False
    return None, False


def _will_create_or_start_containers(raw_args: Sequence[str]) -> bool:
    """Return True when `docker compose` raw_args will create/start containers (up/run/create)."""
    sub_idx, is_help = _validate_compose_top_args(raw_args)
    if is_help or sub_idx is None:
        return False

    subcmd = raw_args[sub_idx]
    rest = raw_args[sub_idx + 1 :]
    if subcmd in {"up", "create"}:
        return "-h" not in rest and "--help" not in rest
    if subcmd == "run":
        j = 0
        while j < len(rest):
            tok = rest[j]
            if tok in {"-h", "--help"}:
                return False
            if tok == "--":
                return j + 1 < len(rest)
            if tok in _COMPOSE_RUN_VALUE_FLAGS:
                j += 2
                continue
            if tok.startswith("-"):
                j += 1
                continue
            return True
        return False
    return False


def passthrough_compose(
    ctx: RuntimeContext | None,
    raw_args: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
) -> int:
    """Forward raw arguments to `docker compose` without modifying argument boundaries."""
    if is_compose_help_only(raw_args):
        return run_process(["docker", "compose", "--help"], env=env)
    if ctx is None:
        raise DockitError("A resolved runtime context is required for `dockit compose`.")
    if _will_create_or_start_containers(raw_args):
        _prepare_host_dirs_for_launch(ctx)
    return run_compose(ctx, raw_args, protect_orphans=False)


def _match_profile_from_config_files(
    config_files: str,
    by_compose_key: Mapping[str, Profile],
) -> Profile | None:
    for part in config_files.split(","):
        cleaned = part.strip()
        if not cleaned:
            continue
        resolved_compose = Path(cleaned).resolve()
        comp_key = path_identity_key(resolved_compose)
        matched = by_compose_key.get(comp_key)
        if matched is not None:
            return matched

        if resolved_compose.is_file():
            for cand_dir in (resolved_compose.parent, *list(resolved_compose.parents)[1:3]):
                if not (cand_dir / "profile.toml").is_file():
                    continue
                try:
                    local_prof = load_local_profile_dir(cand_dir)
                except DockitError:
                    continue
                if path_identity_key(local_prof.compose_file.resolve()) == comp_key:
                    return local_prof
    return None


def _inspect_project_containers(
    project_names: set[str],
    *,
    env: Mapping[str, str] | None,
) -> dict[str, list[dict[str, Any]]]:
    ps_res = run_capture(
        [
            "docker",
            "ps",
            "-a",
            "--filter",
            "label=com.docker.compose.project",
            "--format",
            '{{.ID}}\t{{.Label "com.docker.compose.project"}}',
        ],
        env=env,
    )
    if ps_res.returncode != 0 or not ps_res.stdout.strip():
        return {}

    container_ids: list[str] = []
    for line in ps_res.stdout.splitlines():
        parts = line.split("\t", 1)
        if len(parts) == 2 and parts[0].strip() and parts[1].strip() in project_names:
            container_ids.append(parts[0].strip())

    if not container_ids:
        return {}

    insp_res = run_capture(["docker", "inspect", *container_ids], env=env)
    if insp_res.returncode != 0 or not insp_res.stdout.strip():
        return {}

    try:
        inspected = json.loads(insp_res.stdout)
    except json.JSONDecodeError:
        return {}
    if not isinstance(inspected, list):
        return {}

    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in inspected:
        if not isinstance(item, dict):
            continue
        labels = item.get("Config", {}).get("Labels") or {}
        proj = labels.get("com.docker.compose.project")
        if isinstance(proj, str) and proj in project_names:
            grouped.setdefault(proj, []).append(item)
    return grouped


def _norm_posix_dest(raw: str | None) -> str | None:
    if not raw or not raw.startswith("/"):
        return None
    return str(PurePosixPath(raw))


def _extract_workspace_from_containers(
    containers: list[dict[str, Any]],
    *,
    expected_workdir: str | None,
    expected_service: str | None,
) -> str:
    if not containers:
        return "-"

    norm_expected = _norm_posix_dest(expected_workdir)
    if expected_service is not None and norm_expected is not None:
        for container in containers:
            svc = (container.get("Config", {}).get("Labels") or {}).get(
                "com.docker.compose.service"
            )
            if svc != expected_service:
                continue
            for mount in container.get("Mounts") or []:
                if (
                    isinstance(mount, dict)
                    and mount.get("Type") == "bind"
                    and mount.get("Source")
                    and _norm_posix_dest(mount.get("Destination")) == norm_expected
                ):
                    return str(mount["Source"])
        return "-"

    for container in containers:
        mounts = [
            m
            for m in (container.get("Mounts") or [])
            if isinstance(m, dict) and m.get("Type") == "bind" and m.get("Source")
        ]
        if not mounts:
            continue
        target_dir = _norm_posix_dest((container.get("Config") or {}).get("WorkingDir"))
        if target_dir:
            for mount in mounts:
                if _norm_posix_dest(mount.get("Destination")) == target_dir:
                    return str(mount["Source"])
        if len(mounts) == 1:
            return str(mounts[0]["Source"])
    return "-"


def _infer_scope_and_workspace(
    project_name: str,
    workspace: str,
    matched_profile: Profile | None,
    data_dir: Path,
) -> tuple[str, str]:
    proj_key = project_name.removeprefix("dockit-") if project_name.startswith("dockit-") else ""

    if workspace != "-":
        if is_inside_managed_workspaces(workspace, data_dir, strict_subdir=True):
            inst_name, _ = parse_instance_key(
                Path(workspace).name,
                scope="global",
                matched_profile=matched_profile,
            )
            return (f"global ({inst_name})" if inst_name else "global"), workspace

        inst_name, _ = parse_instance_key(
            proj_key,
            scope="workspace",
            matched_profile=matched_profile,
            workspace_path=Path(workspace),
        )
        return (f"workspace ({inst_name})" if inst_name else "workspace"), workspace

    if proj_key:
        candidate_ws = data_dir / "workspaces" / proj_key
        inst_name, exact_global = parse_instance_key(
            proj_key,
            scope="global",
            matched_profile=matched_profile,
        )
        if candidate_ws.is_dir() or exact_global:
            resolved_ws = str(candidate_ws) if candidate_ws.is_dir() else workspace
            return (f"global ({inst_name})" if inst_name else "global"), resolved_ws

    return "workspace", workspace


def list_global_environments(
    profiles: Sequence[Profile] = (),
    *,
    data_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Query `docker compose ls --all --format json` and enrich dockit-* environments."""
    res = run_capture(["docker", "compose", "ls", "--all", "--format", "json"], env=env)
    stderr_note = f" ({res.stderr.strip()})" if res.stderr.strip() else ""
    if res.returncode != 0:
        detail = res.stderr.strip() or res.stdout.strip() or f"exit code {res.returncode}"
        raise DockitError(
            f"Failed to list Docker Compose environments: {detail}. "
            "Run `docker compose ls --all` to inspect."
        )

    if not res.stdout.strip():
        return []

    try:
        parsed = json.loads(res.stdout)
    except json.JSONDecodeError as exc:
        raise DockitError(
            f"Invalid JSON from `docker compose ls --all --format json`: {exc}{stderr_note}. "
            "Run `docker compose ls --all` to inspect."
        ) from exc

    if not isinstance(parsed, list):
        raise DockitError(
            f"Unexpected output type from `docker compose ls --all --format json`{stderr_note}. "
            "Run `docker compose ls --all` to inspect."
        )

    filtered = [
        item
        for item in parsed
        if isinstance(item, dict) and str(item.get("Name", "")).startswith("dockit-")
    ]
    if not filtered:
        return []

    filtered.sort(key=lambda item: str(item.get("Name", "")))
    by_compose_key = {path_identity_key(p.compose_file.resolve()): p for p in profiles}
    project_names = {str(item.get("Name", "")) for item in filtered}
    containers_by_project = _inspect_project_containers(project_names, env=env)
    resolved_data_dir = (
        data_dir if data_dir is not None else get_data_dir(env if env is not None else os.environ)
    )

    enriched: list[dict[str, Any]] = []
    for item in filtered:
        name = str(item.get("Name", ""))
        config_files = str(item.get("ConfigFiles", ""))
        matched = _match_profile_from_config_files(config_files, by_compose_key)
        profile_label = matched.full_id if matched is not None else "-"
        profile_available = matched is not None
        expected_workdir = matched.workdir if matched is not None else None
        expected_service = matched.service if matched is not None else None
        raw_workspace = _extract_workspace_from_containers(
            containers_by_project.get(name, []),
            expected_workdir=expected_workdir,
            expected_service=expected_service,
        )
        scope_label, workspace = _infer_scope_and_workspace(
            name,
            raw_workspace,
            matched,
            resolved_data_dir,
        )
        workspace_exists = workspace == "-" or Path(workspace).is_dir()
        issues: list[str] = []
        if not workspace_exists:
            issues.append("workspace missing")
        if not profile_available:
            issues.append("profile unavailable")

        enriched.append(
            {
                **item,
                "Name": name,
                "Profile": profile_label,
                "Scope": scope_label,
                "Workspace": workspace,
                "Status": str(item.get("Status", "")),
                "ConfigFiles": config_files,
                "ProfileAvailable": profile_available,
                "WorkspaceExists": workspace_exists,
                "Issues": issues,
                "IsOrphan": bool(issues),
            }
        )
    return enriched
