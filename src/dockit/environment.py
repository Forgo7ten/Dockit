"""Runtime context construction, host identity, and unified Compose instance naming."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal

from dockit.errors import DockitError
from dockit.paths import (
    canonical_path,
    get_host_os,
    is_valid_identifier_segment,
    path_identity_key,
    resolve_home,
)
from dockit.profiles import Profile

_PROJECT_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_DIGITS_RE = re.compile(r"^[0-9]+$")
_HEX12_RE = re.compile(r"^[0-9a-f]{12}$")
_TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSY_VALUES = frozenset({"0", "false", "no", "off"})

DEFAULT_INSTANCE_NAME = "default"
RuntimeScope = Literal["workspace", "global"]


@dataclass(frozen=True)
class RuntimeContext:
    """Resolved runtime context and environment variables for Docker Compose."""

    project_root: Path
    caller_cwd: Path
    profile: Profile
    data_dir: Path
    config_dir: Path
    host_os: str
    host_arch: str
    uid: str
    gid: str
    scope: RuntimeScope
    instance_name: str
    instance_key: str
    project_name: str
    profile_data_dir: Path
    container_workdir: str
    environment: dict[str, str]
    env_files: tuple[Path, ...] = ()


@dataclass(frozen=True)
class ManagedWorkspaceInfo:
    """Metadata for an existing managed global workspace directory on disk."""

    key: str
    path: Path
    profile_id: str | None
    instance_name: str | None
    exact_instance: bool


def get_host_arch(machine: str | None = None) -> str:
    """Normalize host architecture identifier."""
    raw = (platform.machine() if machine is None else machine).strip().lower()
    if raw in {"x86_64", "amd64"}:
        return "amd64"
    if raw in {"aarch64", "arm64"}:
        return "arm64"
    return raw


def platform_mismatch_note(profile: Profile, host_os: str, host_arch: str) -> str | None:
    """Return a non-blocking warning note if profile.platforms excludes current host arch."""
    if not profile.platforms:
        return None
    declared = {item.strip().lower() for item in profile.platforms}
    candidates = {
        f"linux/{host_arch.lower()}",
        f"{host_os.lower()}/{host_arch.lower()}",
    }
    if declared & candidates:
        return None
    targets = ", ".join(profile.platforms)
    return (
        f"Note: Profile '{profile.full_id}' declares platforms [{targets}], "
        f"current host is {host_os}/{host_arch} (emulation may be required)."
    )


def _parse_uid_gid_override(env: Mapping[str, str], var_name: str) -> str | None:
    raw = env.get(var_name)
    if raw is None or raw == "":
        return None
    stripped = raw.strip()
    if not _DIGITS_RE.fullmatch(stripped):
        raise DockitError(
            f"Invalid {var_name} value {raw!r}: must be a non-negative decimal integer."
        )
    return stripped


def resolve_uid_gid(
    env: Mapping[str, str] | None = None,
    *,
    host_os: str | None = None,
) -> tuple[str, str]:
    """Resolve effective container UID/GID strings from overrides or host defaults."""
    env_map = os.environ if env is None else env
    effective_os = get_host_os() if host_os is None else host_os

    uid_override = _parse_uid_gid_override(env_map, "DOCKIT_UID")
    gid_override = _parse_uid_gid_override(env_map, "DOCKIT_GID")

    if effective_os == "windows":
        default_uid, default_gid = "1000", "1000"
    else:
        default_uid, default_gid = str(os.getuid()), str(os.getgid())

    return (
        uid_override if uid_override is not None else default_uid,
        gid_override if gid_override is not None else default_gid,
    )


def validate_instance_name(name: str, *, source_label: str = "--name") -> str:
    """Validate instance name syntax."""
    if not name or not is_valid_identifier_segment(name):
        raise DockitError(
            f"Invalid instance name {name!r} (from {source_label}): "
            "must match [a-z0-9][a-z0-9_-]* and not be a Windows reserved name."
        )
    return name


def resolve_scope_and_instance(
    *,
    cli_global: bool = False,
    cli_name: str | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[RuntimeScope, str]:
    """Resolve orthogonal (scope, instance_name) from CLI flags and environment variables."""
    env_map = os.environ if env is None else env

    env_global = False
    raw_env_global = env_map.get("DOCKIT_GLOBAL")
    if raw_env_global is not None and raw_env_global != "":
        lowered = raw_env_global.strip().lower()
        if lowered in _TRUTHY_VALUES:
            env_global = True
        elif lowered in _FALSY_VALUES:
            env_global = False
        else:
            raise DockitError(
                f"Invalid DOCKIT_GLOBAL value {raw_env_global!r}: "
                "expected 1/true/yes/on or 0/false/no/off."
            )

    scope: RuntimeScope = "global" if (cli_global or env_global) else "workspace"

    if cli_name is not None:
        return scope, validate_instance_name(cli_name, source_label="--name")

    raw_env_name = env_map.get("DOCKIT_INSTANCE_NAME")
    if raw_env_name is not None and raw_env_name != "":
        return scope, validate_instance_name(raw_env_name, source_label="DOCKIT_INSTANCE_NAME")

    return scope, DEFAULT_INSTANCE_NAME


def sanitize_slug(raw: str, *, fallback: str, max_len: int = 32) -> str:
    """Normalize a string into a safe lowercase Compose/path slug."""
    cleaned = re.sub(r"[^a-z0-9_-]", "-", raw.lower()).strip("_-")
    slug = cleaned[:max_len].rstrip("_-")
    if not slug or not slug[0].isascii() or not slug[0].isalnum():
        return fallback
    return slug


def is_inside_managed_workspaces(
    candidate: Path | str,
    data_dir: Path,
    *,
    strict_subdir: bool = False,
    host_os: str | None = None,
) -> bool:
    """Return True if candidate is (or is inside) <data-dir>/workspaces."""
    workspaces_root = data_dir / "workspaces"
    cand_keys = {
        path_identity_key(candidate, host_os=host_os).rstrip("/\\"),
        path_identity_key(Path(candidate).resolve(), host_os=host_os).rstrip("/\\"),
    }
    root_keys = {
        path_identity_key(workspaces_root, host_os=host_os).rstrip("/\\"),
        path_identity_key(workspaces_root.resolve(), host_os=host_os).rstrip("/\\"),
    }
    for c_key in cand_keys:
        for r_key in root_keys:
            if not r_key:
                continue
            if not strict_subdir and c_key == r_key:
                return True
            if c_key.startswith((r_key + "/", r_key + "\\")):
                return True
    return False


def make_instance_key(
    *,
    scope: RuntimeScope,
    repo_key: str,
    profile_id: str,
    instance_name: str = DEFAULT_INSTANCE_NAME,
    project_root: Path | None = None,
    host_os: str | None = None,
) -> str:
    """Build unified deterministic <profile>-<target>-<instance>-<hash12> identifier."""
    validated_name = validate_instance_name(instance_name, source_label="instance_name")
    if scope == "global":
        location_key = ""
        target_slug = "global"
    else:
        if project_root is None:
            raise DockitError("Workspace mode requires a resolved host project_root.")
        location_key = path_identity_key(project_root, host_os=host_os)
        target_slug = sanitize_slug(project_root.name, fallback="project", max_len=12)

    payload = json.dumps(
        [scope, location_key, repo_key, profile_id, validated_name],
        separators=(",", ":"),
        ensure_ascii=False,
    )
    hash12 = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]
    leaf = profile_id.rsplit("/", 1)[-1]
    profile_slug = sanitize_slug(leaf, fallback="profile", max_len=10)
    inst_slug = sanitize_slug(validated_name, fallback="inst", max_len=16)
    return f"{profile_slug}-{target_slug}-{inst_slug}-{hash12}"


def parse_instance_key(
    key: str,
    *,
    scope: RuntimeScope,
    matched_profile: Profile | None,
    workspace_path: Path | None = None,
) -> tuple[str | None, bool]:
    """Extract instance name (and whether it exactly matches hash) from an instance key."""
    if matched_profile is None:
        return None, False

    leaf = matched_profile.id.rsplit("/", 1)[-1]
    profile_slug = sanitize_slug(leaf, fallback="profile", max_len=10)
    if scope == "global":
        target_slug = "global"
    else:
        if workspace_path is None:
            return None, False
        target_slug = sanitize_slug(workspace_path.name, fallback="project", max_len=12)

    prefix = f"{profile_slug}-{target_slug}-"
    if not key.startswith(prefix):
        return None, False

    rest = key[len(prefix) :]
    if "-" not in rest:
        return None, False
    inst_part, hash_part = rest.rsplit("-", 1)
    if not _HEX12_RE.fullmatch(hash_part) or not inst_part:
        return None, False

    if is_valid_identifier_segment(inst_part):
        expected = make_instance_key(
            scope=scope,
            repo_key=matched_profile.repo_key,
            profile_id=matched_profile.id,
            instance_name=inst_part,
            project_root=None if scope == "global" else workspace_path,
        )
        if expected == key:
            return inst_part, True
    return inst_part, False


def _fallback_global_instance_slug(key: str) -> str | None:
    if "-global-" not in key:
        return None
    _, rest = key.split("-global-", 1)
    if "-" not in rest:
        return None
    inst_part, hash_part = rest.rsplit("-", 1)
    if _HEX12_RE.fullmatch(hash_part) and inst_part:
        return inst_part
    return None


def list_managed_workspaces(
    data_dir: Path,
    profiles: Sequence[Profile] = (),
) -> list[ManagedWorkspaceInfo]:
    """List existing managed global workspace directories under <data-dir>/workspaces."""
    workspaces_root = data_dir / "workspaces"
    if not workspaces_root.is_dir():
        return []

    entries: list[ManagedWorkspaceInfo] = []
    for child in sorted(workspaces_root.iterdir(), key=lambda p: p.name):
        if not child.is_dir():
            continue
        matched_prof: Profile | None = None
        matched_inst: str | None = None
        is_exact = False
        for prof in profiles:
            inst, exact = parse_instance_key(child.name, scope="global", matched_profile=prof)
            if exact:
                matched_prof, matched_inst, is_exact = prof, inst, True
                break
            if inst is not None and matched_inst is None:
                matched_inst = inst

        if matched_inst is None:
            matched_inst = _fallback_global_instance_slug(child.name)

        entries.append(
            ManagedWorkspaceInfo(
                key=child.name,
                path=child,
                profile_id=matched_prof.full_id if matched_prof is not None else None,
                instance_name=matched_inst,
                exact_instance=is_exact,
            )
        )
    return entries


def remove_managed_workspace(workspace_path: Path, data_dir: Path) -> bool:
    """Safely remove a single managed global workspace directory under <data-dir>/workspaces."""
    workspaces_root = (data_dir / "workspaces").resolve()
    if not is_inside_managed_workspaces(workspace_path, data_dir, strict_subdir=True):
        raise DockitError(
            f"Refusing to remove '{workspace_path}': "
            "path is outside managed global workspaces root."
        )
    if workspace_path.is_symlink():
        raise DockitError(f"Refusing to remove symlink '{workspace_path}'.")
    if workspace_path.parent.resolve() != workspaces_root:
        raise DockitError(
            f"Refusing to remove '{workspace_path}': "
            "only direct managed workspace directories can be deleted."
        )
    if not workspace_path.exists():
        return False
    if not workspace_path.is_dir():
        raise DockitError(f"Refusing to remove non-directory '{workspace_path}'.")
    shutil.rmtree(workspace_path)
    return True


def resolve_project_name(
    instance_key: str,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve Compose project name from DOCKIT_PROJECT_NAME or dockit-<instance_key>."""
    env_map = os.environ if env is None else env
    override = env_map.get("DOCKIT_PROJECT_NAME")
    if override is not None and override != "":
        if not _PROJECT_NAME_RE.fullmatch(override):
            raise DockitError(
                f"Invalid DOCKIT_PROJECT_NAME {override!r}: must match ^[a-z0-9][a-z0-9_-]*$."
            )
        return override
    return f"dockit-{instance_key}"


def resolve_container_workdir(
    project_root: Path,
    caller_cwd: Path,
    profile_workdir: str,
    *,
    host_os: str | None = None,
) -> str:
    """Resolve container exec -w path, preserving relative subdirectory inside project_root."""
    effective_os = get_host_os() if host_os is None else host_os
    base_workdir = PurePosixPath(profile_workdir)

    if effective_os == "windows":
        root_parts = PureWindowsPath(str(project_root)).parts
        cwd_parts = PureWindowsPath(str(caller_cwd)).parts
        root_norm = tuple(part.lower() for part in root_parts)
        cwd_norm = tuple(part.lower() for part in cwd_parts)
        if len(cwd_norm) >= len(root_norm) and cwd_norm[: len(root_norm)] == root_norm:
            return str(base_workdir.joinpath(*cwd_parts[len(root_parts) :]))
        return str(base_workdir)

    try:
        rel = caller_cwd.relative_to(project_root)
    except ValueError:
        return str(base_workdir)
    return str(base_workdir.joinpath(*rel.parts))


def _resolve_env_files(
    env_files: Sequence[str | Path],
    caller_cwd: Path,
) -> tuple[Path, ...]:
    resolved_list: list[Path] = []
    for raw in env_files:
        if str(raw).strip() == "":
            raise DockitError("Environment file path cannot be empty.")
        resolved = canonical_path(raw, cwd=caller_cwd)
        if not resolved.is_file():
            raise DockitError(f"Environment file does not exist or is not a file: {resolved}")
        resolved_list.append(resolved)
    return tuple(resolved_list)


def build_runtime_context(
    profile: Profile,
    *,
    project_root: Path | None,
    caller_cwd: Path,
    data_dir: Path,
    config_dir: Path,
    scope: RuntimeScope = "workspace",
    instance_name: str = DEFAULT_INSTANCE_NAME,
    base_env: Mapping[str, str] | None = None,
    host_os: str | None = None,
    host_arch: str | None = None,
    env_files: Sequence[str | Path] = (),
) -> RuntimeContext:
    """Validate host compatibility and construct RuntimeContext with DOCKIT_* vars."""
    resolved_host_os = get_host_os() if host_os is None else host_os
    resolved_host_arch = get_host_arch(host_arch)

    if profile.hosts is not None and resolved_host_os not in profile.hosts:
        allowed = ", ".join(profile.hosts)
        raise DockitError(
            f"Profile '{profile.full_id}' does not support host OS '{resolved_host_os}' "
            f"(supported hosts: {allowed})."
        )

    resolved_env_files = _resolve_env_files(env_files, caller_cwd)
    effective_instance = validate_instance_name(instance_name, source_label="instance_name")
    if scope == "global":
        instance_key = make_instance_key(
            scope="global",
            repo_key=profile.repo_key,
            profile_id=profile.id,
            instance_name=effective_instance,
            host_os=resolved_host_os,
        )
        effective_project_root = data_dir / "workspaces" / instance_key
        container_workdir = profile.workdir
    else:
        if project_root is None:
            raise DockitError("Workspace mode requires a resolved host project_root.")
        if is_inside_managed_workspaces(project_root, data_dir, host_os=resolved_host_os):
            raise DockitError(
                f"Directory '{project_root}' is inside Dockit's managed global workspaces root; "
                "use global mode (-g/--global) instead."
            )
        effective_project_root = project_root
        instance_key = make_instance_key(
            scope="workspace",
            repo_key=profile.repo_key,
            profile_id=profile.id,
            instance_name=effective_instance,
            project_root=effective_project_root,
            host_os=resolved_host_os,
        )
        container_workdir = resolve_container_workdir(
            effective_project_root,
            caller_cwd,
            profile.workdir,
            host_os=resolved_host_os,
        )

    env_dict = dict(os.environ if base_env is None else base_env)
    uid, gid = resolve_uid_gid(env_dict, host_os=resolved_host_os)
    project_name = resolve_project_name(instance_key, env_dict)
    profile_data_dir = data_dir / "data" / instance_key
    host_home = str(resolve_home(env_dict, resolved_host_os))

    env_dict.update(
        {
            "DOCKIT_DATA_DIR": str(data_dir),
            "DOCKIT_CONFIG_DIR": str(config_dir),
            "DOCKIT_PROJECT_DIR": str(effective_project_root),
            "DOCKIT_PROFILE": profile.full_id,
            "DOCKIT_PROJECT_NAME": project_name,
            "DOCKIT_SCOPE": scope,
            "DOCKIT_INSTANCE_NAME": effective_instance,
            "DOCKIT_HOST_HOME": host_home,
            "DOCKIT_HOST_OS": resolved_host_os,
            "DOCKIT_HOST_ARCH": resolved_host_arch,
            "DOCKIT_UID": uid,
            "DOCKIT_GID": gid,
            "DOCKIT_PROFILE_DATA_DIR": str(profile_data_dir),
        }
    )

    return RuntimeContext(
        project_root=effective_project_root,
        caller_cwd=caller_cwd,
        profile=profile,
        data_dir=data_dir,
        config_dir=config_dir,
        host_os=resolved_host_os,
        host_arch=resolved_host_arch,
        uid=uid,
        gid=gid,
        scope=scope,
        instance_name=effective_instance,
        instance_key=instance_key,
        project_name=project_name,
        profile_data_dir=profile_data_dir,
        container_workdir=container_workdir,
        environment=env_dict,
        env_files=resolved_env_files,
    )
