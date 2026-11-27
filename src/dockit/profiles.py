"""Profile discovery, local loading, scaffolding, and protocol v1 validation."""

from __future__ import annotations

import hashlib
import importlib.resources as resources
import json
import os
import platform
import re
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath

from dockit.errors import DockitError
from dockit.paths import (
    canonical_path,
    ensure_within_directory,
    get_host_os,
    is_valid_identifier_segment,
    path_identity_key,
    resolve_home,
)
from dockit.process import run_capture

ALLOWED_HOSTS = frozenset({"linux", "darwin", "windows"})
_DOCKERFILE_VOLUME_RE = re.compile(r"^\s*VOLUME\b", flags=re.IGNORECASE)


@dataclass(frozen=True)
class Profile:
    """Validated Dockit profile metadata."""

    repo_name: str
    repo_key: str
    repo_source: str
    repo_branch: str
    id: str
    description: str
    compose_file: Path
    compose_relpath: str
    service: str
    shell: tuple[str, ...]
    workdir: str
    path: Path
    version: str | None = None
    hosts: tuple[str, ...] | None = None
    platforms: tuple[str, ...] | None = None

    @property
    def full_id(self) -> str:
        """Return qualified repo:profile-id identifier."""
        return f"{self.repo_name}:{self.id}"


def _require_non_empty_str(
    data: dict[str, object],
    field_name: str,
    toml_path: Path,
    *,
    forbid_surrounding_space: bool = False,
) -> str:
    value = data.get(field_name)
    if not isinstance(value, str) or not value.strip():
        raise DockitError(
            f"Invalid '{field_name}' in '{toml_path}': expected non-empty string."
        )
    if forbid_surrounding_space and value != value.strip():
        raise DockitError(
            f"Invalid '{field_name}' in '{toml_path}': unexpected leading or trailing whitespace."
        )
    return value


def _validate_workdir(workdir: str, toml_path: Path) -> str:
    if (
        not workdir
        or workdir != workdir.strip()
        or "\x00" in workdir
        or workdir.startswith("~")
        or not workdir.startswith("/")
    ):
        raise DockitError(
            f"Invalid 'workdir' in '{toml_path}': must be a clean POSIX absolute path."
        )
    parts = workdir.split("/")
    if "." in parts or ".." in parts:
        raise DockitError(
            f"Invalid 'workdir' in '{toml_path}': cannot contain '.' or '..' segments."
        )
    return str(PurePosixPath(workdir))


def _validate_compose_file(
    compose_rel: str,
    profile_dir: Path,
    resolved_profile_dir: Path,
    resolved_repo: Path,
    toml_path: Path,
) -> Path:
    if (
        not compose_rel.strip()
        or compose_rel != compose_rel.strip()
        or compose_rel.startswith("~")
        or "\\" in compose_rel
        or PurePosixPath(compose_rel).is_absolute()
        or PureWindowsPath(compose_rel).is_absolute()
    ):
        raise DockitError(
            f"Invalid 'compose_file' in '{toml_path}': must be a relative path inside profile."
        )

    candidate = profile_dir / compose_rel
    try:
        resolved_compose = ensure_within_directory(candidate, resolved_profile_dir)
        ensure_within_directory(candidate, resolved_repo)
    except DockitError as exc:
        raise DockitError(
            f"Invalid 'compose_file' in '{toml_path}': '{compose_rel}' escapes profile directory."
        ) from exc

    if not resolved_compose.is_file():
        raise DockitError(
            f"Missing 'compose_file' in '{toml_path}': '{compose_rel}' does not exist."
        )
    return resolved_compose


def _parse_manifest_fields(
    toml_path: Path,
    resolved_toml: Path,
    profile_dir: Path,
    resolved_profile_dir: Path,
    resolved_repo: Path,
    *,
    expected_id: str | None,
    repo_name: str,
    repo_key: str,
    repo_source: str,
    repo_branch: str,
) -> Profile:
    try:
        data = tomllib.loads(resolved_toml.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise DockitError(f"Failed to parse '{toml_path}': {exc}") from exc

    schema_version = data.get("schema_version")
    if isinstance(schema_version, bool) or not isinstance(schema_version, int):
        raise DockitError(
            f"Invalid 'schema_version' in '{toml_path}': expected integer 1."
        )
    if schema_version != 1:
        raise DockitError(
            f"Incompatible profile protocol version {schema_version} in '{toml_path}' "
            "(supported: 1)."
        )

    profile_id = _require_non_empty_str(
        data, "id", toml_path, forbid_surrounding_space=True
    )
    id_segments = profile_id.split("/")
    if not id_segments or any(not is_valid_identifier_segment(seg) for seg in id_segments):
        raise DockitError(
            f"Invalid 'id' in '{toml_path}': each path segment must match "
            "[a-z0-9][a-z0-9_-]* and not be a Windows reserved name."
        )
    if expected_id is not None and profile_id != expected_id:
        raise DockitError(
            f"Profile id mismatch in '{toml_path}': expected '{expected_id}', got '{profile_id}'."
        )

    description = " ".join(_require_non_empty_str(data, "description", toml_path).split())
    service = _require_non_empty_str(
        data, "service", toml_path, forbid_surrounding_space=True
    )

    shell_raw = data.get("shell")
    if (
        not isinstance(shell_raw, list)
        or not shell_raw
        or not all(isinstance(item, str) for item in shell_raw)
        or not shell_raw[0].strip()
        or shell_raw[0] != shell_raw[0].strip()
    ):
        raise DockitError(
            f"Invalid 'shell' in '{toml_path}': expected non-empty list of strings "
            "with non-empty executable."
        )
    shell = tuple(shell_raw)

    workdir_raw = _require_non_empty_str(data, "workdir", toml_path)
    workdir = _validate_workdir(workdir_raw, toml_path)

    compose_rel = _require_non_empty_str(
        data, "compose_file", toml_path, forbid_surrounding_space=True
    )
    resolved_compose = _validate_compose_file(
        compose_rel,
        profile_dir,
        resolved_profile_dir,
        resolved_repo,
        toml_path,
    )

    version: str | None = None
    if "version" in data:
        version = " ".join(_require_non_empty_str(data, "version", toml_path).split())

    hosts: tuple[str, ...] | None = None
    if "hosts" in data:
        hosts_raw = data["hosts"]
        if (
            not isinstance(hosts_raw, list)
            or not hosts_raw
            or not all(isinstance(item, str) and item in ALLOWED_HOSTS for item in hosts_raw)
        ):
            raise DockitError(
                f"Invalid 'hosts' in '{toml_path}': expected non-empty subset of "
                f"{sorted(ALLOWED_HOSTS)}."
            )
        hosts = tuple(hosts_raw)

    platforms: tuple[str, ...] | None = None
    if "platforms" in data:
        platforms_raw = data["platforms"]
        if (
            not isinstance(platforms_raw, list)
            or not platforms_raw
            or not all(isinstance(item, str) and item.strip() for item in platforms_raw)
        ):
            raise DockitError(
                f"Invalid 'platforms' in '{toml_path}': expected non-empty list of strings."
            )
        platforms = tuple(" ".join(item.split()) for item in platforms_raw)

    return Profile(
        repo_name=repo_name,
        repo_key=repo_key,
        repo_source=repo_source,
        repo_branch=repo_branch,
        id=profile_id,
        description=description,
        compose_file=resolved_compose,
        compose_relpath=compose_rel,
        service=service,
        shell=shell,
        workdir=workdir,
        path=resolved_profile_dir,
        version=version,
        hosts=hosts,
        platforms=platforms,
    )


def load_profile(
    profile_dir: Path,
    profiles_root: Path,
    repo_root: Path,
    *,
    repo_name: str,
    repo_key: str,
    repo_source: str,
    repo_branch: str,
) -> Profile:
    """Load and validate a single profile directory against protocol v1."""
    resolved_repo = repo_root.resolve()
    resolved_profiles_root = ensure_within_directory(profiles_root, resolved_repo)
    resolved_profile_dir = ensure_within_directory(profile_dir, resolved_profiles_root)

    try:
        rel_path = profile_dir.relative_to(profiles_root)
    except ValueError as exc:
        raise DockitError(
            f"Profile directory '{profile_dir}' is not under '{profiles_root}'."
        ) from exc

    if not rel_path.parts:
        raise DockitError("Profile directory cannot be the profiles/ root itself.")
    for segment in rel_path.parts:
        if not is_valid_identifier_segment(segment):
            raise DockitError(
                f"Invalid profile path segment '{segment}' in '{profile_dir}'. "
                "Must match [a-z0-9][a-z0-9_-]* and not be a Windows reserved name."
            )
    rel_posix = "/".join(rel_path.parts)

    toml_path = profile_dir / "profile.toml"
    resolved_toml = ensure_within_directory(toml_path, resolved_profile_dir)
    if not resolved_toml.is_file():
        raise DockitError(f"Missing profile manifest: {toml_path}")

    return _parse_manifest_fields(
        toml_path,
        resolved_toml,
        profile_dir,
        resolved_profile_dir,
        resolved_repo,
        expected_id=rel_posix,
        repo_name=repo_name,
        repo_key=repo_key,
        repo_source=repo_source,
        repo_branch=repo_branch,
    )


def _has_nested_manifest(profile_dir: Path) -> Path | None:
    """Return the first nested profile.toml under profile_dir's subdirectories, if any."""
    for sub_root, sub_dirs, sub_files in os.walk(profile_dir, followlinks=False):
        sub_dirs[:] = [d for d in sorted(sub_dirs) if d != ".git"]
        sub_path = Path(sub_root)
        if sub_path != profile_dir and "profile.toml" in sub_files:
            return sub_path / "profile.toml"
    return None


def _peek_manifest_id(resolved_toml: Path) -> str | None:
    try:
        data = tomllib.loads(resolved_toml.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None
    raw_id = data.get("id")
    return raw_id.strip() if isinstance(raw_id, str) and raw_id.strip() else None


def _find_enclosing_profiles_root(
    resolved_profile_dir: Path,
    manifest_id: str | None = None,
) -> Path | None:
    """Find the repository `profiles/` root enclosing `resolved_profile_dir`, if any."""
    candidates = [p for p in resolved_profile_dir.parents if p.name == "profiles"]
    if not candidates:
        return None

    for cand in candidates:
        if (cand.parent / ".git").exists():
            return cand

    if manifest_id:
        for cand in candidates:
            if resolved_profile_dir.relative_to(cand).as_posix() == manifest_id:
                return cand
        nearest = candidates[0]
        rel_parts = resolved_profile_dir.relative_to(nearest).parts
        if len(rel_parts) == len(manifest_id.split("/")) and all(
            is_valid_identifier_segment(seg) for seg in rel_parts
        ):
            return nearest
        return None

    return candidates[0]


def load_local_profile_dir(
    profile_dir: Path | str,
    *,
    caller_cwd: Path | None = None,
) -> Profile:
    """Load and validate an uncommitted or standalone local profile directory."""
    if isinstance(profile_dir, str) and not profile_dir.strip():
        raise DockitError("Profile directory cannot be empty.")
    resolved_dir = canonical_path(profile_dir, cwd=caller_cwd)
    if not resolved_dir.is_dir():
        raise DockitError(f"Profile directory does not exist or is not a directory: {resolved_dir}")

    toml_path = resolved_dir / "profile.toml"
    if not toml_path.exists():
        raise DockitError(f"Missing profile manifest: {toml_path}")
    resolved_toml = ensure_within_directory(toml_path, resolved_dir)
    if not resolved_toml.is_file():
        raise DockitError(f"Missing profile manifest: {toml_path}")

    nested = _has_nested_manifest(resolved_dir)
    if nested is not None:
        raise DockitError(
            f"Nested profile manifest '{nested}' inside profile directory "
            f"'{resolved_dir}' is not allowed."
        )

    dir_hash = hashlib.sha256(
        path_identity_key(resolved_dir).encode("utf-8")
    ).hexdigest()[:12]
    repo_key = f"local-dir/{dir_hash}"

    profiles_root = _find_enclosing_profiles_root(resolved_dir, _peek_manifest_id(resolved_toml))
    if profiles_root is not None:
        return load_profile(
            resolved_dir,
            profiles_root,
            profiles_root.parent,
            repo_name="local-dir",
            repo_key=repo_key,
            repo_source=str(resolved_dir),
            repo_branch="-",
        )

    return _parse_manifest_fields(
        toml_path,
        resolved_toml,
        resolved_dir,
        resolved_dir,
        resolved_dir,
        expected_id=None,
        repo_name="local-dir",
        repo_key=repo_key,
        repo_source=str(resolved_dir),
        repo_branch="-",
    )


def scan_repo_profiles(
    repo_root: Path,
    *,
    repo_name: str,
    repo_key: str,
    repo_source: str,
    repo_branch: str,
    strict: bool = True,
) -> tuple[list[Profile], list[str]]:
    """Scan profiles/ recursively for profile.toml manifests."""
    resolved_repo = repo_root.resolve()
    profiles_root = repo_root / "profiles"
    if not profiles_root.exists():
        raise DockitError(f"Repository '{repo_root}' is missing required 'profiles/' directory.")
    resolved_profiles_root = ensure_within_directory(profiles_root, resolved_repo)
    if not resolved_profiles_root.is_dir():
        raise DockitError(f"'{profiles_root}' must be a directory.")

    profiles: list[Profile] = []
    warnings: list[str] = []

    for dirpath_str, dirnames, filenames in os.walk(profiles_root, followlinks=False):
        dirpath = Path(dirpath_str)
        kept_dirs: list[str] = []
        for dirname in sorted(dirnames):
            if dirname == ".git":
                continue
            candidate_dir = dirpath / dirname
            if candidate_dir.is_symlink():
                try:
                    ensure_within_directory(candidate_dir, resolved_repo)
                except DockitError as exc:
                    if strict:
                        raise
                    warnings.append(str(exc))
                    continue
            kept_dirs.append(dirname)
        dirnames[:] = kept_dirs

        if "profile.toml" in filenames:
            dirnames[:] = []
            nested = _has_nested_manifest(dirpath)
            if nested is not None:
                msg = (
                    f"Nested profile manifest '{nested}' inside profile directory "
                    f"'{dirpath}' is not allowed."
                )
                if strict:
                    raise DockitError(msg)
                warnings.append(msg)
                continue
            try:
                profile = load_profile(
                    dirpath,
                    profiles_root,
                    repo_root,
                    repo_name=repo_name,
                    repo_key=repo_key,
                    repo_source=repo_source,
                    repo_branch=repo_branch,
                )
            except DockitError as exc:
                if strict:
                    raise
                warnings.append(str(exc))
            else:
                profiles.append(profile)

    profiles.sort(key=lambda p: p.full_id)
    return profiles, warnings


def scaffold_profile(
    profile_id: str,
    *,
    repo_root: Path,
) -> Path:
    """Generate a compliant 4-file profile skeleton under <repo_root>/profiles/<profile_id>."""
    cleaned_id = profile_id.strip()
    if not cleaned_id or ":" in cleaned_id:
        raise DockitError(
            f"Invalid profile ID '{profile_id}': expected relative path like 'category/name' "
            "without repository prefix."
        )
    segments = cleaned_id.split("/")
    if not segments or any(not is_valid_identifier_segment(seg) for seg in segments):
        raise DockitError(
            f"Invalid profile ID '{profile_id}': each path segment must match "
            "[a-z0-9][a-z0-9_-]* and not be a Windows reserved name."
        )

    resolved_repo = canonical_path(repo_root)
    if resolved_repo.exists() and not resolved_repo.is_dir():
        raise DockitError(f"Repository root is not a directory: {resolved_repo}")

    profiles_root = resolved_repo / "profiles"
    target_dir = profiles_root.joinpath(*segments)
    if target_dir.exists():
        raise DockitError(f"Profile directory already exists: {target_dir}")

    probe = profiles_root
    for seg in segments[:-1]:
        probe = probe / seg
        if (probe / "profile.toml").exists():
            raise DockitError(
                f"Cannot create nested profile '{cleaned_id}' inside existing profile '{probe}'."
            )

    template_dir = resources.files("dockit").joinpath("templates", "profile")
    entries = [
        entry
        for entry in template_dir.iterdir()
        if entry.is_file() and entry.name not in {"__init__.py", ".DS_Store"}
    ]
    if not entries:
        raise DockitError("Built-in profile scaffold templates are missing.")

    target_dir.mkdir(parents=True, exist_ok=False)
    leaf_title = segments[-1].replace("-", " ").replace("_", " ").title()
    for entry in sorted(entries, key=lambda item: item.name):
        raw_text = entry.read_text(encoding="utf-8")
        rendered = (
            raw_text.replace("\r\n", "\n")
            .replace("{{profile_id}}", cleaned_id)
            .replace("{{title}}", leaf_title)
        )
        with (target_dir / entry.name).open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(rendered)
    return target_dir


def _check_dockerfile_no_volume(dockerfile_path: Path) -> None:
    try:
        raw = dockerfile_path.read_bytes()
    except OSError as exc:
        raise DockitError(f"Failed to read '{dockerfile_path}': {exc}") from exc
    if b"\r\n" in raw:
        raise DockitError(
            f"CRLF line endings found in '{dockerfile_path}'; convert to LF."
        )
    text = raw.decode("utf-8", errors="replace")
    logical_line = ""
    for line in text.splitlines():
        stripped = line.strip()
        if not logical_line and stripped.startswith("#"):
            continue
        if line.rstrip().endswith("\\"):
            logical_line += line.rstrip()[:-1] + " "
            continue
        full_stmt = logical_line + line
        logical_line = ""
        if _DOCKERFILE_VOLUME_RE.match(full_stmt):
            raise DockitError(
                f"Forbidden Dockerfile VOLUME instruction in '{dockerfile_path}': "
                "Dockerfile VOLUME only creates anonymous volumes; declare a named volume "
                "or host bind mount in compose.yaml instead."
            )
    if logical_line and _DOCKERFILE_VOLUME_RE.match(logical_line):
        raise DockitError(
            f"Forbidden Dockerfile VOLUME instruction in '{dockerfile_path}': "
            "Dockerfile VOLUME only creates anonymous volumes; declare a named volume "
            "or host bind mount in compose.yaml instead."
        )


def _check_profile_text_files(profile: Profile) -> None:
    checked: set[Path] = set()
    for fixed in (profile.path / "profile.toml", profile.compose_file):
        resolved = fixed.resolve()
        checked.add(resolved)
        if b"\r\n" in resolved.read_bytes():
            raise DockitError(f"CRLF line endings found in '{fixed}'; convert to LF.")

    for root_str, dirnames, filenames in os.walk(profile.path, followlinks=False):
        dirnames[:] = [d for d in sorted(dirnames) if d != ".git"]
        root_path = Path(root_str)
        for fname in sorted(filenames):
            fpath = root_path / fname
            if fpath.is_symlink():
                continue
            resolved = fpath.resolve()
            if fname == "Dockerfile" or fname.startswith("Dockerfile."):
                checked.add(resolved)
                _check_dockerfile_no_volume(fpath)
            elif fname.endswith((".sh", ".toml", ".yaml", ".yml")) and resolved not in checked:
                checked.add(resolved)
                if b"\r\n" in fpath.read_bytes():
                    raise DockitError(f"CRLF line endings found in '{fpath}'; convert to LF.")


def _normalize_host_arch() -> str:
    raw = platform.machine().strip().lower()
    if raw in {"x86_64", "amd64"}:
        return "amd64"
    if raw in {"aarch64", "arm64"}:
        return "arm64"
    return raw or "amd64"


def validate_profile(
    profile: Profile,
    *,
    offline: bool = False,
    env: Mapping[str, str] | None = None,
    env_files: Sequence[str | Path] = (),
) -> None:
    """Validate static files and (when not offline) `docker compose config --format json`."""
    _check_profile_text_files(profile)
    if offline:
        return

    base_env = dict(os.environ if env is None else env)
    host_os = get_host_os()
    host_home = str(resolve_home(base_env, host_os))
    sentinel_project_name = "dockit-validate"
    sentinel_project_dir = profile.path / ".dockit-validate-workspace"
    sentinel_data_dir = profile.path / ".dockit-validate-data"
    sentinel_config_dir = profile.path / ".dockit-validate-config"
    sentinel_profile_data = sentinel_data_dir / "data" / "validate-instance"

    base_env.update(
        {
            "DOCKIT_DATA_DIR": str(sentinel_data_dir),
            "DOCKIT_CONFIG_DIR": str(sentinel_config_dir),
            "DOCKIT_PROJECT_DIR": str(sentinel_project_dir),
            "DOCKIT_PROFILE": profile.full_id,
            "DOCKIT_PROJECT_NAME": sentinel_project_name,
            "DOCKIT_SCOPE": "workspace",
            "DOCKIT_INSTANCE_NAME": "default",
            "DOCKIT_HOST_HOME": host_home,
            "DOCKIT_HOST_OS": host_os,
            "DOCKIT_HOST_ARCH": _normalize_host_arch(),
            "DOCKIT_UID": "1000",
            "DOCKIT_GID": "1000",
            "DOCKIT_PROFILE_DATA_DIR": str(sentinel_profile_data),
        }
    )

    compose_args = [
        "docker",
        "compose",
        "--project-directory",
        str(profile.path),
        "-f",
        str(profile.compose_file),
    ]
    for env_file in env_files:
        resolved_ef = canonical_path(env_file)
        if not resolved_ef.is_file():
            raise DockitError(f"Environment file does not exist or is not a file: {resolved_ef}")
        compose_args.extend(["--env-file", str(resolved_ef)])
    compose_args.extend(["-p", sentinel_project_name, "config", "--format", "json"])

    res = run_capture(compose_args, cwd=profile.path, env=base_env)
    if res.returncode != 0:
        detail = res.stderr.strip() or res.stdout.strip() or f"exit code {res.returncode}"
        raise DockitError(
            f"Compose validation failed for '{profile.full_id}' "
            f"('{profile.compose_file}'): {detail}"
        )

    try:
        parsed = json.loads(res.stdout)
    except json.JSONDecodeError as exc:
        raise DockitError(
            f"Invalid JSON from `docker compose config` for '{profile.full_id}': {exc}"
        ) from exc

    if not isinstance(parsed, dict):
        raise DockitError(f"Unexpected Compose config structure for '{profile.full_id}'.")

    services = parsed.get("services")
    if not isinstance(services, dict) or profile.service not in services:
        raise DockitError(
            f"Target service '{profile.service}' declared in profile.toml was not found in "
            f"'{profile.compose_file}'."
        )

    for svc_name, svc_cfg in services.items():
        if not isinstance(svc_cfg, dict):
            continue
        cname = svc_cfg.get("container_name")
        if isinstance(cname, str) and cname.strip() and sentinel_project_name not in cname:
            raise DockitError(
                f"Fixed 'container_name' {cname!r} in service '{svc_name}' "
                f"('{profile.compose_file}') breaks multi-instance isolation; omit "
                "'container_name' or scope it with '${DOCKIT_PROJECT_NAME}'."
            )
        for vol in svc_cfg.get("volumes") or []:
            if not isinstance(vol, dict):
                continue
            vtype = vol.get("type")
            if vtype not in {"bind", "volume", "tmpfs"}:
                raise DockitError(
                    f"Unsupported mount type {vtype!r} in service '{svc_name}' "
                    f"('{profile.compose_file}'): allowed types are 'bind', 'volume', and 'tmpfs'."
                )
            if vtype == "volume" and not str(vol.get("source") or "").strip():
                raise DockitError(
                    f"Anonymous volume mount on target {vol.get('target')!r} in service "
                    f"'{svc_name}' ('{profile.compose_file}') is not allowed; declare a named "
                    "volume under top-level 'volumes:' or use a host bind mount."
                )

    target_svc = services[profile.service]
    target_mounts = (target_svc.get("volumes") or []) if isinstance(target_svc, dict) else []
    expected_src_key = path_identity_key(sentinel_project_dir, host_os=host_os).rstrip("/\\")
    workdir_mount: dict[str, object] | None = None
    for vol in target_mounts:
        if (
            isinstance(vol, dict)
            and vol.get("type") == "bind"
            and str(PurePosixPath(str(vol.get("target") or ""))) == profile.workdir
        ):
            workdir_mount = vol
            break

    if workdir_mount is None:
        raise DockitError(
            f"Service '{profile.service}' in '{profile.compose_file}' does not bind-mount "
            f"workdir '{profile.workdir}'."
        )

    raw_src = str(workdir_mount.get("source") or "")
    actual_src_key = path_identity_key(raw_src, host_os=host_os).rstrip("/\\")
    if actual_src_key != expected_src_key:
        raise DockitError(
            f"Service '{profile.service}' in '{profile.compose_file}' bind-mounts workdir "
            f"'{profile.workdir}' from {raw_src!r} instead of '${{DOCKIT_PROJECT_DIR}}'."
        )


def validate_query_syntax(query: str) -> None:
    """Validate profile query syntax (full repo:path or suffix path)."""
    if not query or not query.strip():
        raise DockitError("Profile query cannot be empty.")

    if ":" in query:
        parts = query.split(":")
        if len(parts) != 2:
            raise DockitError(f"Invalid profile query '{query}': multiple ':' characters.")
        repo_part, profile_part = parts
        if not is_valid_identifier_segment(repo_part):
            raise DockitError(
                f"Invalid repository name '{repo_part}' in profile query '{query}'."
            )
        segments = profile_part.split("/")
    else:
        segments = query.split("/")

    if not segments or any(not is_valid_identifier_segment(seg) for seg in segments):
        raise DockitError(
            f"Invalid profile query '{query}': each path segment must match "
            "[a-z0-9][a-z0-9_-]* and not be a Windows reserved name."
        )


def match_profiles(query: str, candidates: Sequence[Profile]) -> list[Profile]:
    """Match candidates by exact full ID (when ':' present) or complete path-segment suffix."""
    validate_query_syntax(query)
    if ":" in query:
        matches = [p for p in candidates if p.full_id == query]
    else:
        suffix = tuple(query.split("/"))
        suffix_len = len(suffix)
        matches = [p for p in candidates if tuple(p.id.split("/"))[-suffix_len:] == suffix]
    return sorted(matches, key=lambda p: p.full_id)
