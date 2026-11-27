"""Global project binding configuration and workspace resolution."""

from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import tomli_w

from dockit.errors import DockitError
from dockit.paths import (
    atomic_write_text,
    canonical_path,
    get_host_os,
    is_valid_identifier_segment,
    path_identity_key,
)


@dataclass
class GlobalConfig:
    """Parsed contents of <config-dir>/config.toml."""

    schema_version: int = 1
    projects: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class BindingStatus:
    """Status summary for a single entry in <config-dir>/config.toml."""

    workspace: str
    profile_id: str
    dir_exists: bool
    profile_available: bool


def _is_valid_full_profile_id(value: str) -> bool:
    parts = value.split(":")
    if len(parts) != 2:
        return False
    repo_part, profile_part = parts
    if not is_valid_identifier_segment(repo_part):
        return False
    segments = profile_part.split("/")
    return bool(segments) and all(is_valid_identifier_segment(seg) for seg in segments)


def _strip_trailing_sep(raw: str, effective_os: str) -> str:
    if effective_os == "windows":
        stripped = raw.rstrip("\\/")
        if not stripped or (len(stripped) == 2 and stripped[1] == ":"):
            return raw[:3] if len(raw) >= 3 else raw
        return stripped
    if len(raw) > 1:
        return raw.rstrip("/") or "/"
    return raw


def _candidate_identity_keys(
    path: Path | str,
    *,
    host_os: str | None = None,
) -> set[str]:
    effective_os = get_host_os() if host_os is None else host_os
    raw = str(path)
    keys = {
        path_identity_key(raw, host_os=effective_os),
        path_identity_key(_strip_trailing_sep(raw, effective_os), host_os=effective_os),
    }
    if host_os is None or effective_os == get_host_os():
        try:
            p = Path(raw).expanduser()
            if p.exists():
                keys.add(path_identity_key(p.resolve(), host_os=effective_os))
        except OSError:
            pass
    return keys


def _find_matching_key(
    target: Path,
    projects: Mapping[str, str],
    *,
    host_os: str | None = None,
) -> str | None:
    target_keys = _candidate_identity_keys(target, host_os=host_os)
    for stored_path in projects:
        if _candidate_identity_keys(stored_path, host_os=host_os) & target_keys:
            return stored_path
    return None


def load_config(config_dir: Path, *, host_os: str | None = None) -> GlobalConfig:
    """Load global config.toml without creating missing files."""
    config_path = config_dir / "config.toml"
    if not config_path.exists():
        return GlobalConfig()
    if config_path.is_dir():
        raise DockitError(f"Expected config file but found directory: {config_path}")

    try:
        data = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise DockitError(f"Failed to parse config file '{config_path}': {exc}") from exc

    schema_version = data.get("schema_version")
    if type(schema_version) is not int or schema_version != 1:
        raise DockitError(
            f"Unsupported config schema_version in '{config_path}': {schema_version!r} "
            "(expected 1)."
        )

    projects_raw = data.get("projects", {})
    if not isinstance(projects_raw, dict):
        raise DockitError(f"Invalid [projects] section in '{config_path}': expected a table.")

    effective_os = get_host_os() if host_os is None else host_os
    seen_keys: set[str] = set()
    projects: dict[str, str] = {}
    for key, value in projects_raw.items():
        if not isinstance(key, str) or not key.strip():
            raise DockitError(
                f"Invalid project path key in '{config_path}': expected non-empty string."
            )
        if not isinstance(value, str) or not _is_valid_full_profile_id(value):
            raise DockitError(
                f"Invalid profile binding for '{key}' in '{config_path}': "
                "expected full profile ID (repo:profile-id)."
            )
        id_key = path_identity_key(_strip_trailing_sep(key, effective_os), host_os=effective_os)
        if id_key in seen_keys:
            raise DockitError(f"Duplicate equivalent project path '{key}' in '{config_path}'.")
        seen_keys.add(id_key)
        projects[key] = value

    return GlobalConfig(schema_version=1, projects=projects)


def save_config(config_dir: Path, config: GlobalConfig) -> None:
    """Serialize and atomically write <config-dir>/config.toml."""
    if type(config.schema_version) is not int or config.schema_version != 1:
        raise DockitError(f"Unsupported config schema_version: {config.schema_version!r}")

    payload: dict[str, Any] = {
        "schema_version": config.schema_version,
        "projects": dict(sorted(config.projects.items())),
    }
    atomic_write_text(config_dir / "config.toml", tomli_w.dumps(payload))


def find_bound_root(
    cwd: Path,
    projects: Mapping[str, str],
    *,
    host_os: str | None = None,
) -> tuple[Path, str] | None:
    """Return the nearest bound ancestor (or cwd itself) and its bound full profile ID."""
    index: dict[str, str] = {}
    for stored_path, full_id in projects.items():
        for cand_id in _candidate_identity_keys(stored_path, host_os=host_os):
            index.setdefault(cand_id, full_id)

    for candidate in (cwd, *cwd.parents):
        for cand_key in _candidate_identity_keys(candidate, host_os=host_os):
            if cand_key in index:
                return candidate, index[cand_key]
    return None


def has_explicit_project_dir(
    explicit_dir: str | Path | None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Return True if --project-dir or DOCKIT_PROJECT_DIR is explicitly set."""
    if explicit_dir is not None:
        return True
    env_map = os.environ if env is None else env
    raw_env = env_map.get("DOCKIT_PROJECT_DIR")
    return raw_env is not None and raw_env != ""


def _resolve_explicit_dir(
    cwd: Path,
    explicit_dir: str | Path | None,
    env: Mapping[str, str] | None,
) -> Path | None:
    env_map = os.environ if env is None else env
    raw_explicit: str | Path | None = None
    if explicit_dir is not None:
        if str(explicit_dir).strip() == "":
            raise DockitError("Project directory cannot be empty.")
        raw_explicit = explicit_dir
    else:
        raw_env = env_map.get("DOCKIT_PROJECT_DIR")
        if raw_env is not None and raw_env != "":
            if not raw_env.strip():
                raise DockitError("DOCKIT_PROJECT_DIR cannot be whitespace-only.")
            raw_explicit = raw_env

    if raw_explicit is None:
        return None

    resolved = canonical_path(raw_explicit, cwd=cwd)
    if not resolved.is_dir():
        raise DockitError(f"Project directory does not exist or is not a directory: {resolved}")
    return resolved


def resolve_workspace(
    cwd: Path,
    projects: Mapping[str, str],
    *,
    explicit_dir: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    host_os: str | None = None,
) -> tuple[Path, str | None]:
    """Resolve active workspace root and its bound profile ID (if any)."""
    explicit_root = _resolve_explicit_dir(cwd, explicit_dir, env)
    if explicit_root is not None:
        matched_key = _find_matching_key(explicit_root, projects, host_os=host_os)
        return explicit_root, (projects[matched_key] if matched_key is not None else None)

    resolved_cwd = canonical_path(cwd)
    found = find_bound_root(resolved_cwd, projects, host_os=host_os)
    return found if found is not None else (resolved_cwd, None)


def resolve_binding_target(
    cwd: Path,
    *,
    explicit_dir: str | Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Resolve target directory for init/unbind without walking ancestor bindings."""
    explicit_root = _resolve_explicit_dir(cwd, explicit_dir, env)
    if explicit_root is not None:
        return explicit_root
    resolved = canonical_path(cwd)
    if not resolved.is_dir():
        raise DockitError(f"Target directory does not exist or is not a directory: {resolved}")
    return resolved


def bind_project(
    config_dir: Path,
    target_dir: Path,
    full_profile_id: str,
    *,
    force: bool = False,
    host_os: str | None = None,
) -> bool:
    """Bind target_dir to full_profile_id. Return False if already bound to the same ID."""
    canonical_target = canonical_path(target_dir)
    config = load_config(config_dir, host_os=host_os)
    existing_key = _find_matching_key(canonical_target, config.projects, host_os=host_os)

    if existing_key is not None:
        existing_value = config.projects[existing_key]
        if existing_value == full_profile_id:
            if existing_key != str(canonical_target):
                del config.projects[existing_key]
                config.projects[str(canonical_target)] = full_profile_id
                save_config(config_dir, config)
            return False
        if not force:
            raise DockitError(
                f"Directory '{canonical_target}' is already bound to '{existing_value}'. "
                "Pass --force to overwrite."
            )
        del config.projects[existing_key]

    config.projects[str(canonical_target)] = full_profile_id
    save_config(config_dir, config)
    return True


def unbind_project(
    config_dir: Path,
    target_dir: Path,
    *,
    host_os: str | None = None,
) -> str | None:
    """Remove binding for target_dir itself, returning the removed ID or None."""
    if not (config_dir / "config.toml").exists():
        return None

    canonical_target = canonical_path(target_dir)
    config = load_config(config_dir, host_os=host_os)
    matched_key = _find_matching_key(canonical_target, config.projects, host_os=host_os)
    if matched_key is None:
        return None

    removed = config.projects.pop(matched_key)
    save_config(config_dir, config)
    return removed


def list_bindings(
    config_dir: Path,
    available_profile_ids: set[str],
    *,
    host_os: str | None = None,
) -> list[BindingStatus]:
    """List all global workspace bindings with directory and profile availability flags."""
    config = load_config(config_dir, host_os=host_os)
    return [
        BindingStatus(
            workspace=workspace,
            profile_id=profile_id,
            dir_exists=Path(workspace).is_dir(),
            profile_available=profile_id in available_profile_ids,
        )
        for workspace, profile_id in sorted(config.projects.items())
    ]


def prune_invalid_bindings(
    config_dir: Path,
    available_profile_ids: set[str],
    *,
    host_os: str | None = None,
) -> list[tuple[str, str]]:
    """Remove bindings whose host workspace directory is missing or profile is unavailable."""
    if not (config_dir / "config.toml").exists():
        return []

    config = load_config(config_dir, host_os=host_os)
    removed: list[tuple[str, str]] = []
    for workspace in sorted(list(config.projects)):
        profile_id = config.projects[workspace]
        if not Path(workspace).is_dir() or profile_id not in available_profile_ids:
            removed.append((workspace, config.projects.pop(workspace)))
    if removed:
        save_config(config_dir, config)
    return removed
