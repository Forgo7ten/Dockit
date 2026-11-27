"""Repository source normalization, registry management, and Git lifecycle operations."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

from dockit.errors import DockitError
from dockit.paths import (
    atomic_write_text,
    encode_path_segment,
    ensure_within_directory,
    is_valid_identifier_segment,
    looks_like_local_path,
    path_identity_key,
)
from dockit.process import redact_sensitive_text, run_capture, run_capture_bytes
from dockit.profiles import Profile, scan_repo_profiles

_GITHUB_SHORTHAND_RE = re.compile(r"^([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)$")
_SCP_STYLE_RE = re.compile(r"^([^\s/:@]+)@([^\s/:@]+):(.+)$")
_URL_SCHEME_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*)://")
_DEFAULT_PORTS = {"https": 443, "http": 80, "ssh": 22, "git": 9418}
_SUPPORTED_URL_SCHEMES = frozenset(_DEFAULT_PORTS)


@dataclass(frozen=True)
class NormalizedSource:
    """Normalized repository source specification."""

    kind: Literal["local", "remote"]
    clone_url: str
    stored_source: str
    display_source: str
    host_part: str
    repo_segments: tuple[str, ...]
    local_path: Path | None
    default_alias: str | None


@dataclass(frozen=True)
class RepoRecord:
    """Persisted repository registration entry in repos.json."""

    name: str
    source: str
    branch: str
    path: str


@dataclass(frozen=True)
class RepoLocalStatus:
    """Local status summary for an installed repository checkout."""

    record: RepoRecord
    checkout_path: Path
    exists: bool
    head_commit: str | None
    current_branch: str | None
    is_dirty: bool
    branch_mismatch: bool
    error: str | None


@dataclass(frozen=True)
class PreviewResult:
    """Non-persistent preview result for repo add --list."""

    display_source: str
    branch: str
    commit: str
    profiles: list[Profile]


@dataclass(frozen=True)
class AddRepoResult:
    """Result of installing a repository."""

    record: RepoRecord
    commit: str
    profiles: list[Profile]


@dataclass(frozen=True)
class CheckRepoResult:
    """Remote update check result for an installed repository."""

    name: str
    branch: str
    status: Literal[
        "up_to_date",
        "update_available",
        "local_ahead",
        "diverged",
        "dirty",
        "wrong_branch",
        "failed",
    ]
    local_commit: str | None
    remote_commit: str | None
    is_dirty: bool
    wrong_branch: bool
    message: str


@dataclass(frozen=True)
class UpdateRepoResult:
    """Fast-forward update result with commit and profile diff summary."""

    name: str
    branch: str
    updated: bool
    already_up_to_date: bool
    old_commit: str
    new_commit: str
    commit_log: list[str]
    added_profiles: list[str]
    modified_profiles: list[str]
    removed_profiles: list[str]
    shared_files_changed: list[str]


def _derive_default_alias(raw_name: str) -> str | None:
    base = raw_name[:-4] if raw_name.endswith(".git") and len(raw_name) > 4 else raw_name
    candidate = base.lower()
    return candidate if is_valid_identifier_segment(candidate) else None


def _is_git_repo_dir(path: Path) -> bool:
    bare_res = run_capture(["git", "-C", str(path), "rev-parse", "--is-bare-repository"])
    if bare_res.returncode != 0:
        return False
    is_bare = bare_res.stdout.strip().lower()
    resolved_key = path_identity_key(path.resolve())
    if is_bare == "true":
        git_dir_res = run_capture(["git", "-C", str(path), "rev-parse", "--git-dir"])
        if git_dir_res.returncode != 0 or not git_dir_res.stdout.strip():
            return False
        raw_git_dir = Path(git_dir_res.stdout.strip())
        resolved_git_dir = (
            raw_git_dir.resolve() if raw_git_dir.is_absolute() else (path / raw_git_dir).resolve()
        )
        return path_identity_key(resolved_git_dir) == resolved_key
    if is_bare == "false":
        top_res = run_capture(["git", "-C", str(path), "rev-parse", "--show-toplevel"])
        if top_res.returncode != 0 or not top_res.stdout.strip():
            return False
        return path_identity_key(Path(top_res.stdout.strip()).resolve()) == resolved_key
    return False


def _git_current_branch(repo_dir: Path) -> str | None:
    res = run_capture(["git", "-C", str(repo_dir), "symbolic-ref", "--short", "-q", "HEAD"])
    return res.stdout.strip() if res.returncode == 0 and res.stdout.strip() else None


def _git_revs(repo_dir: Path, ref: str = "HEAD") -> tuple[str | None, str | None, str]:
    res = run_capture(["git", "-C", str(repo_dir), "rev-parse", ref, "--short", ref])
    if res.returncode != 0:
        return None, None, redact_sensitive_text(res.stderr.strip() or f"Failed to read {ref}.")
    lines = [line.strip() for line in res.stdout.splitlines() if line.strip()]
    if len(lines) < 2:
        return None, None, f"Unexpected git rev-parse output for {ref}."
    return lines[0], lines[1], ""


def _git_worktree_dirty(repo_dir: Path) -> tuple[bool | None, str]:
    res = run_capture(["git", "-C", str(repo_dir), "status", "--porcelain"])
    if res.returncode != 0:
        return None, redact_sensitive_text(res.stderr.strip() or "Failed to read git status.")
    return bool(res.stdout.strip()), ""


def _prune_empty_parents(start: Path, stop: Path) -> None:
    current = start
    while current.exists() and current != stop:
        try:
            current.rmdir()
        except OSError:
            break
        current = current.parent


def _parse_remote_segments(raw_path: str, host: str, raw_source: str) -> tuple[str, ...]:
    stripped = raw_path.strip("/")
    if not stripped:
        raise DockitError(
            f"Repository URL is missing repository path: {redact_sensitive_text(raw_source)}"
        )

    raw_segments = stripped.split("/")
    if any(seg in {"", ".", ".."} for seg in raw_segments):
        raise DockitError(
            f"Repository URL contains invalid path segment: {redact_sensitive_text(raw_source)}"
        )

    if host == "github.com":
        if len(raw_segments) >= 3 and raw_segments[2] in {"tree", "blob"}:
            raise DockitError(
                "GitHub web URLs (/tree/ or /blob/) are not valid Git repository URLs. "
                "Pass the repository root URL and specify --branch instead."
            )
        if len(raw_segments) != 2:
            raise DockitError(
                f"GitHub repository URL must have '<owner>/<repo>' path: "
                f"{redact_sensitive_text(raw_source)}"
            )

    last = raw_segments[-1]
    if last == ".git":
        raise DockitError(
            f"Repository URL has invalid '.git' segment: {redact_sensitive_text(raw_source)}"
        )
    if last.endswith(".git"):
        raw_segments[-1] = last[:-4]

    return tuple(seg.lower() for seg in raw_segments) if host == "github.com" else tuple(
        raw_segments
    )


def normalize_source(raw: str, caller_cwd: Path) -> NormalizedSource:
    """Normalize local path, GitHub shorthand, or remote Git URL."""
    cleaned = raw.strip()
    if not cleaned:
        raise DockitError("Repository source cannot be empty.")

    explicit_local = looks_like_local_path(cleaned)
    local_candidate = Path(os.path.expanduser(cleaned))
    if not local_candidate.is_absolute():
        local_candidate = caller_cwd / local_candidate

    if local_candidate.exists():
        if local_candidate.is_dir() and _is_git_repo_dir(local_candidate):
            canon = local_candidate.resolve()
            canon_str = str(canon)
            return NormalizedSource(
                kind="local",
                clone_url=canon_str,
                stored_source=canon_str,
                display_source=canon_str,
                host_part="local",
                repo_segments=(),
                local_path=canon,
                default_alias=_derive_default_alias(canon.name),
            )
        if explicit_local:
            if not local_candidate.is_dir():
                raise DockitError(f"Local source path is not a directory: {local_candidate}")
            raise DockitError(f"Directory is not a valid Git repository: {local_candidate}")

    if explicit_local:
        raise DockitError(f"Local repository path does not exist: {cleaned}")

    shorthand_match = _GITHUB_SHORTHAND_RE.fullmatch(cleaned)
    if shorthand_match:
        owner, repo = shorthand_match.groups()
        repo_clean = repo[:-4] if repo.endswith(".git") and len(repo) > 4 else repo
        if owner in {".", ".."} or not repo_clean or repo_clean in {".", ".."}:
            raise DockitError(f"Invalid repository shorthand: {cleaned}")
        clone_url = f"https://github.com/{owner}/{repo_clean}.git"
        repo_segments = (owner.lower(), repo_clean.lower())
        return NormalizedSource(
            kind="remote",
            clone_url=clone_url,
            stored_source=f"https://github.com/{repo_segments[0]}/{repo_segments[1]}.git",
            display_source=clone_url,
            host_part="github.com",
            repo_segments=repo_segments,
            local_path=None,
            default_alias=_derive_default_alias(repo_clean),
        )

    scheme_match = _URL_SCHEME_RE.match(cleaned)
    if scheme_match:
        scheme = scheme_match.group(1).lower()
        if scheme not in _SUPPORTED_URL_SCHEMES:
            raise DockitError(
                f"Unsupported repository URL scheme '{scheme}': {redact_sensitive_text(cleaned)}"
            )
        try:
            parsed = urlsplit(cleaned)
        except ValueError as exc:
            raise DockitError(
                f"Invalid repository URL: {redact_sensitive_text(cleaned)}"
            ) from exc
        if parsed.query or parsed.fragment:
            raise DockitError(
                f"Repository URL cannot contain query or fragment: {redact_sensitive_text(cleaned)}"
            )
        try:
            port = parsed.port
        except ValueError as exc:
            raise DockitError(
                f"Invalid port in repository URL: {redact_sensitive_text(cleaned)}"
            ) from exc

        if not parsed.hostname:
            raise DockitError(
                f"Repository URL is missing hostname: {redact_sensitive_text(cleaned)}"
            )
        host_lower = parsed.hostname.lower()
        custom_port = port is not None and port != _DEFAULT_PORTS[scheme]
        host_part = f"{host_lower}:{port}" if custom_port else host_lower
        repo_segments = _parse_remote_segments(parsed.path, host_lower, cleaned)

        netloc_host = f"[{host_lower}]" if ":" in host_lower else host_lower
        clean_netloc = f"{netloc_host}:{port}" if custom_port else netloc_host
        if scheme == "ssh" and parsed.username:
            clean_netloc = f"{parsed.username}@{clean_netloc}"
        stored_path = "/" + "/".join(repo_segments)
        if parsed.path.rstrip("/").endswith(".git"):
            stored_path += ".git"

        return NormalizedSource(
            kind="remote",
            clone_url=cleaned,
            stored_source=urlunsplit((scheme, clean_netloc, stored_path, "", "")),
            display_source=redact_sensitive_text(cleaned),
            host_part=host_part,
            repo_segments=repo_segments,
            local_path=None,
            default_alias=_derive_default_alias(repo_segments[-1]),
        )

    scp_match = _SCP_STYLE_RE.fullmatch(cleaned)
    if scp_match:
        user, host, raw_path = scp_match.groups()
        host_lower = host.lower()
        repo_segments = _parse_remote_segments(raw_path, host_lower, cleaned)
        stored_path = "/".join(repo_segments)
        if host_lower != "github.com" and raw_path.startswith("/"):
            stored_path = "/" + stored_path
        if raw_path.rstrip("/").endswith(".git"):
            stored_path += ".git"
        return NormalizedSource(
            kind="remote",
            clone_url=cleaned,
            stored_source=f"{user}@{host_lower}:{stored_path}",
            display_source=redact_sensitive_text(cleaned),
            host_part=host_lower,
            repo_segments=repo_segments,
            local_path=None,
            default_alias=_derive_default_alias(repo_segments[-1]),
        )

    if local_candidate.exists():
        if not local_candidate.is_dir():
            raise DockitError(f"Local source path is not a directory: {local_candidate}")
        raise DockitError(f"Directory is not a valid Git repository: {local_candidate}")

    raise DockitError(f"Unrecognized repository source format: {redact_sensitive_text(cleaned)}")


def _validate_branch_name(branch: str) -> None:
    """Validate Git branch ref syntax against option/refspec injection and forbidden chars."""
    if not branch or not branch.strip() or branch != branch.strip():
        raise DockitError(f"Invalid Git branch name: {branch!r}")
    if (
        branch.startswith(("-", "/"))
        or branch == "@"
        or branch.endswith(("/", "."))
        or "//" in branch
        or ".." in branch
        or "@{" in branch
        or any(seg.startswith(".") or seg.endswith(".lock") for seg in branch.split("/"))
        or any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() or ch in "\\~^:?*[" for ch in branch)
    ):
        raise DockitError(f"Invalid Git branch name: {branch!r}")


def compute_repo_relpath(norm_source: NormalizedSource, branch: str) -> str:
    """Compute physical storage path relative to data_dir for a source and branch."""
    _validate_branch_name(branch)

    if norm_source.kind == "local":
        if norm_source.local_path is None:
            raise DockitError("Local normalized source is missing local_path.")
        key = path_identity_key(norm_source.local_path)
        sha256_12 = hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]
        base_name = norm_source.local_path.name or "repo"
        return (
            "repos/local/"
            f"{encode_path_segment(base_name)}-{sha256_12}/{encode_path_segment(branch)}"
        )

    parts = [
        "repos",
        encode_path_segment(norm_source.host_part),
        *(encode_path_segment(seg) for seg in norm_source.repo_segments),
        encode_path_segment(branch),
    ]
    return "/".join(parts)


def _source_from_stored(source: str, caller_cwd: Path) -> NormalizedSource:
    """Reconstruct NormalizedSource from stored repos.json without requiring local existence."""
    win_path = PureWindowsPath(source)
    if Path(source).is_absolute() or win_path.is_absolute():
        canon = Path(source)
        raw_name = win_path.name if win_path.is_absolute() else canon.name
        return NormalizedSource(
            kind="local",
            clone_url=source,
            stored_source=source,
            display_source=source,
            host_part="local",
            repo_segments=(),
            local_path=canon,
            default_alias=_derive_default_alias(raw_name),
        )
    return normalize_source(source, caller_cwd)


def _source_identity(norm: NormalizedSource) -> tuple[Any, ...]:
    if norm.kind == "local":
        assert norm.local_path is not None
        return ("local", path_identity_key(norm.local_path))
    return ("remote", norm.host_part, norm.repo_segments)


def load_registry(data_dir: Path) -> dict[str, RepoRecord]:
    """Load <data-dir>/repos.json without creating missing files."""
    registry_path = data_dir / "repos.json"
    if not registry_path.exists():
        return {}
    if registry_path.is_dir():
        raise DockitError(f"Expected registry file but found directory: {registry_path}")

    try:
        data = json.loads(registry_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DockitError(f"Failed to parse registry '{registry_path}': {exc}") from exc

    if not isinstance(data, dict):
        raise DockitError(f"Invalid registry format in '{registry_path}': expected JSON object.")

    schema_version = data.get("schema_version")
    if type(schema_version) is not int or schema_version != 1:
        raise DockitError(
            f"Unsupported registry schema_version in '{registry_path}': {schema_version!r} "
            "(expected 1)."
        )

    repos_raw = data.get("repos", {})
    if not isinstance(repos_raw, dict):
        raise DockitError(f"Invalid 'repos' mapping in '{registry_path}'.")

    repos_root = data_dir / "repos"
    records: dict[str, RepoRecord] = {}
    for name, entry in repos_raw.items():
        if not isinstance(name, str) or not is_valid_identifier_segment(name):
            raise DockitError(f"Invalid repository alias '{name}' in '{registry_path}'.")
        if not isinstance(entry, dict):
            raise DockitError(f"Invalid repository entry for '{name}' in '{registry_path}'.")

        source = entry.get("source")
        branch = entry.get("branch")
        relpath = entry.get("path")
        if not all(isinstance(v, str) and v.strip() for v in (source, branch, relpath)):
            raise DockitError(f"Incomplete repository entry for '{name}' in '{registry_path}'.")
        assert isinstance(source, str) and isinstance(branch, str) and isinstance(relpath, str)

        expected_relpath = compute_repo_relpath(_source_from_stored(source, data_dir), branch)
        posix_rel = PurePosixPath(relpath)
        if (
            posix_rel.is_absolute()
            or ".." in posix_rel.parts
            or not relpath.startswith("repos/")
            or relpath != expected_relpath
        ):
            raise DockitError(
                f"Corrupted repository path for '{name}' in '{registry_path}': "
                f"expected '{expected_relpath}', got '{relpath}'."
            )
        ensure_within_directory(data_dir / relpath, repos_root)
        records[name] = RepoRecord(name=name, source=source, branch=branch, path=relpath)

    return records


def save_registry(data_dir: Path, repos: Mapping[str, RepoRecord]) -> None:
    """Atomically write <data-dir>/repos.json sorted by repository alias."""
    payload = {
        "schema_version": 1,
        "repos": {
            name: {
                "source": record.source,
                "branch": record.branch,
                "path": record.path,
            }
            for name, record in sorted(repos.items())
        },
    }
    atomic_write_text(
        data_dir / "repos.json",
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
    )


def _clone_single_branch(clone_url: str, dest: Path, branch: str | None) -> tuple[str, str]:
    cmd = ["git", "clone", "--single-branch"]
    if branch is not None:
        _validate_branch_name(branch)
        cmd.extend(["--branch", branch])
    cmd.extend(["--", clone_url, str(dest)])

    clone_res = run_capture(cmd)
    if clone_res.returncode != 0:
        detail = clone_res.stderr.strip() or clone_res.stdout.strip() or "git clone failed."
        raise DockitError(redact_sensitive_text(detail))

    actual_branch = _git_current_branch(dest)
    if not actual_branch:
        raise DockitError(
            "Only Git branches are supported (tags and detached commits cannot be installed)."
        )

    _, short_commit, _ = _git_revs(dest, "HEAD")
    if not short_commit:
        raise DockitError("Cloned repository has no valid HEAD commit.")
    return actual_branch, short_commit


def preview_repo(
    raw_source: str,
    *,
    caller_cwd: Path,
    branch: str | None = None,
) -> PreviewResult:
    """Clone to a temporary directory, validate profiles, and discard without persisting."""
    norm = normalize_source(raw_source, caller_cwd)
    with tempfile.TemporaryDirectory(prefix="dockit-preview-") as tmp_dir:
        clone_dir = Path(tmp_dir) / "repo"
        actual_branch, short_commit = _clone_single_branch(norm.clone_url, clone_dir, branch)
        profiles, _ = scan_repo_profiles(
            clone_dir,
            repo_name="__preview__",
            repo_key="__preview__",
            repo_source=norm.display_source,
            repo_branch=actual_branch,
            strict=True,
        )
        return PreviewResult(
            display_source=norm.display_source,
            branch=actual_branch,
            commit=short_commit,
            profiles=profiles,
        )


def add_repo(
    raw_source: str,
    *,
    data_dir: Path,
    caller_cwd: Path,
    branch: str | None = None,
    name: str | None = None,
) -> AddRepoResult:
    """Install a profile repository into <data-dir>/repos and register it in repos.json."""
    norm = normalize_source(raw_source, caller_cwd)
    if name is not None:
        if not is_valid_identifier_segment(name):
            raise DockitError(
                f"Invalid repository alias '{name}'. Must match [a-z0-9][a-z0-9_-]* "
                "and not be a Windows reserved name."
            )
        repo_name = name
    elif norm.default_alias is not None:
        repo_name = norm.default_alias
    else:
        raise DockitError(
            f"Cannot derive a valid repository alias from '{norm.display_source}'. "
            "Specify one with --name."
        )

    repos = load_registry(data_dir)
    if repo_name in repos:
        existing = repos[repo_name]
        raise DockitError(
            f"Repository alias '{repo_name}' is already installed "
            f"(source: {existing.source}, branch: {existing.branch}). "
            "Use --name to choose a different alias."
        )

    new_identity = _source_identity(norm)
    if branch is not None:
        _validate_branch_name(branch)
        for existing in repos.values():
            existing_norm = _source_from_stored(existing.source, data_dir)
            if _source_identity(existing_norm) == new_identity and existing.branch == branch:
                raise DockitError(
                    f"Repository '{norm.display_source}' on branch '{branch}' "
                    f"is already installed as '{existing.name}'."
                )

    repos_root = data_dir / "repos"

    with tempfile.TemporaryDirectory(prefix="dockit-stage-") as tmp_dir:
        stage_dir = Path(tmp_dir) / "repo"
        actual_branch, short_commit = _clone_single_branch(norm.clone_url, stage_dir, branch)

        for existing in repos.values():
            existing_norm = _source_from_stored(existing.source, data_dir)
            if _source_identity(existing_norm) == new_identity and existing.branch == actual_branch:
                raise DockitError(
                    f"Repository '{norm.display_source}' on branch '{actual_branch}' "
                    f"is already installed as '{existing.name}'."
                )

        relpath = compute_repo_relpath(norm, actual_branch)
        staged_profiles, _ = scan_repo_profiles(
            stage_dir,
            repo_name=repo_name,
            repo_key=relpath,
            repo_source=norm.stored_source,
            repo_branch=actual_branch,
            strict=True,
        )

        target_path = data_dir / relpath
        if target_path.exists():
            raise DockitError(f"Managed repository directory already exists at '{target_path}'.")
        ensure_within_directory(target_path, repos_root)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(stage_dir), str(target_path))

    try:
        resolved_target = target_path.resolve()
        profiles = [
            replace(
                prof,
                path=(resolved_target / "profiles" / prof.id).resolve(),
                compose_file=(
                    resolved_target / "profiles" / prof.id / prof.compose_relpath
                ).resolve(),
            )
            for prof in staged_profiles
        ]
        record = RepoRecord(
            name=repo_name,
            source=norm.stored_source,
            branch=actual_branch,
            path=relpath,
        )
        repos[repo_name] = record
        save_registry(data_dir, repos)
    except Exception:
        if target_path.exists():
            _rmtree_readonly_aware(target_path)
            _prune_empty_parents(target_path.parent, repos_root)
        raise

    return AddRepoResult(
        record=record,
        commit=short_commit,
        profiles=profiles,
    )


def get_repo_head_info(data_dir: Path, repo_name: str) -> tuple[str | None, str | None]:
    """Return (short_commit, current_branch) for a single registered repository."""
    record = load_registry(data_dir).get(repo_name)
    if record is None:
        return None, None
    checkout_path = data_dir / record.path
    if not checkout_path.is_dir():
        return None, None
    _, short_head, _ = _git_revs(checkout_path, "HEAD")
    return short_head, _git_current_branch(checkout_path)


def list_repos(data_dir: Path) -> list[RepoLocalStatus]:
    """Return local status for all registered repositories without network requests."""
    repos = load_registry(data_dir)
    repos_root = data_dir / "repos"
    statuses: list[RepoLocalStatus] = []

    for name in sorted(repos):
        record = repos[name]
        checkout_path = data_dir / record.path
        try:
            ensure_within_directory(checkout_path, repos_root)
        except DockitError as exc:
            statuses.append(
                RepoLocalStatus(
                    record=record,
                    checkout_path=checkout_path,
                    exists=checkout_path.exists(),
                    head_commit=None,
                    current_branch=None,
                    is_dirty=False,
                    branch_mismatch=False,
                    error=str(exc),
                )
            )
            continue

        if not checkout_path.is_dir():
            statuses.append(
                RepoLocalStatus(
                    record=record,
                    checkout_path=checkout_path,
                    exists=False,
                    head_commit=None,
                    current_branch=None,
                    is_dirty=False,
                    branch_mismatch=False,
                    error="Checkout directory is missing.",
                )
            )
            continue

        _, head_commit, head_err = _git_revs(checkout_path, "HEAD")
        if head_commit is None:
            statuses.append(
                RepoLocalStatus(
                    record=record,
                    checkout_path=checkout_path,
                    exists=True,
                    head_commit=None,
                    current_branch=None,
                    is_dirty=False,
                    branch_mismatch=False,
                    error=head_err,
                )
            )
            continue

        current_branch = _git_current_branch(checkout_path)
        branch_mismatch = current_branch != record.branch
        is_dirty, status_err = _git_worktree_dirty(checkout_path)
        if is_dirty is None:
            statuses.append(
                RepoLocalStatus(
                    record=record,
                    checkout_path=checkout_path,
                    exists=True,
                    head_commit=head_commit,
                    current_branch=current_branch,
                    is_dirty=False,
                    branch_mismatch=branch_mismatch,
                    error=status_err,
                )
            )
            continue

        statuses.append(
            RepoLocalStatus(
                record=record,
                checkout_path=checkout_path,
                exists=True,
                head_commit=head_commit,
                current_branch=current_branch,
                is_dirty=is_dirty,
                branch_mismatch=branch_mismatch,
                error=None,
            )
        )

    return statuses


def discover_all_profiles(
    data_dir: Path,
    *,
    repo_filter: str | None = None,
    strict: bool = False,
) -> tuple[list[Profile], list[str]]:
    """Discover profiles across all installed repositories or a single filtered repository."""
    repos = load_registry(data_dir)
    if repo_filter is not None:
        if repo_filter not in repos:
            raise DockitError(f"Repository '{repo_filter}' is not installed.")
        target_records = [repos[repo_filter]]
    else:
        target_records = [repos[name] for name in sorted(repos)]

    all_profiles: list[Profile] = []
    warnings: list[str] = []

    for record in target_records:
        checkout_path = data_dir / record.path
        if not checkout_path.is_dir():
            msg = f"Repository '{record.name}' checkout is missing at '{checkout_path}'."
            if strict:
                raise DockitError(msg)
            warnings.append(msg)
            continue
        try:
            profs, warns = scan_repo_profiles(
                checkout_path,
                repo_name=record.name,
                repo_key=record.path,
                repo_source=record.source,
                repo_branch=record.branch,
                strict=strict,
            )
        except DockitError as exc:
            if strict:
                raise
            warnings.append(f"{record.name}: {exc}")
        else:
            all_profiles.extend(profs)
            warnings.extend(warns)

    all_profiles.sort(key=lambda p: p.full_id)
    return all_profiles, warnings


def _require_registered_repo(
    data_dir: Path, name: str
) -> tuple[dict[str, RepoRecord], RepoRecord, Path]:
    repos = load_registry(data_dir)
    if name not in repos:
        raise DockitError(f"Repository '{name}' is not installed.")
    record = repos[name]
    checkout_path = data_dir / record.path
    ensure_within_directory(checkout_path, data_dir / "repos")
    return repos, record, checkout_path


def _fetch_remote_branch(checkout_path: Path, branch: str) -> tuple[bool, str]:
    _validate_branch_name(branch)
    refspec = f"+refs/heads/{branch}:refs/remotes/origin/{branch}"
    res = run_capture(["git", "-C", str(checkout_path), "fetch", "--no-tags", "origin", refspec])
    if res.returncode != 0:
        msg = redact_sensitive_text(res.stderr.strip() or res.stdout.strip() or "git fetch failed.")
        return False, msg
    return True, ""


def _is_ancestor(checkout_path: Path, ancestor_rev: str, descendant_rev: str) -> bool:
    res = run_capture(
        [
            "git",
            "-C",
            str(checkout_path),
            "merge-base",
            "--is-ancestor",
            ancestor_rev,
            descendant_rev,
        ]
    )
    if res.returncode == 0:
        return True
    if res.returncode == 1:
        return False
    detail = redact_sensitive_text(
        res.stderr.strip() or f"git merge-base exited with code {res.returncode}."
    )
    raise DockitError(detail)


def check_repo(data_dir: Path, name: str) -> CheckRepoResult:
    """Fetch remote branch state and classify repository status without modifying workspace."""
    _, record, checkout_path = _require_registered_repo(data_dir, name)
    if not checkout_path.is_dir():
        return CheckRepoResult(
            name=name,
            branch=record.branch,
            status="failed",
            local_commit=None,
            remote_commit=None,
            is_dirty=False,
            wrong_branch=False,
            message=f"Checkout directory is missing at '{checkout_path}'.",
        )

    local_full, local_short, head_err = _git_revs(checkout_path, "HEAD")
    if local_full is None or local_short is None:
        return CheckRepoResult(
            name=name,
            branch=record.branch,
            status="failed",
            local_commit=None,
            remote_commit=None,
            is_dirty=False,
            wrong_branch=False,
            message=head_err,
        )

    current_branch = _git_current_branch(checkout_path)
    wrong_branch = current_branch != record.branch

    is_dirty, status_err = _git_worktree_dirty(checkout_path)
    if is_dirty is None:
        return CheckRepoResult(
            name=name,
            branch=record.branch,
            status="failed",
            local_commit=local_short,
            remote_commit=None,
            is_dirty=False,
            wrong_branch=wrong_branch,
            message=status_err,
        )

    ok, fetch_err = _fetch_remote_branch(checkout_path, record.branch)
    if not ok:
        return CheckRepoResult(
            name=name,
            branch=record.branch,
            status="failed",
            local_commit=local_short,
            remote_commit=None,
            is_dirty=is_dirty,
            wrong_branch=wrong_branch,
            message=fetch_err,
        )

    remote_ref = f"refs/remotes/origin/{record.branch}"
    remote_full, remote_short, _ = _git_revs(checkout_path, remote_ref)
    if remote_full is None or remote_short is None:
        return CheckRepoResult(
            name=name,
            branch=record.branch,
            status="failed",
            local_commit=local_short,
            remote_commit=None,
            is_dirty=is_dirty,
            wrong_branch=wrong_branch,
            message=f"Remote tracking branch '{remote_ref}' not found after fetch.",
        )

    if wrong_branch:
        return CheckRepoResult(
            name=name,
            branch=record.branch,
            status="wrong_branch",
            local_commit=local_short,
            remote_commit=remote_short,
            is_dirty=is_dirty,
            wrong_branch=True,
            message=(
                f"Expected branch '{record.branch}', currently on "
                f"{current_branch or 'detached HEAD'}."
            ),
        )
    if is_dirty:
        return CheckRepoResult(
            name=name,
            branch=record.branch,
            status="dirty",
            local_commit=local_short,
            remote_commit=remote_short,
            is_dirty=True,
            wrong_branch=False,
            message="Managed checkout has uncommitted local changes.",
        )
    if local_full == remote_full:
        return CheckRepoResult(
            name=name,
            branch=record.branch,
            status="up_to_date",
            local_commit=local_short,
            remote_commit=remote_short,
            is_dirty=False,
            wrong_branch=False,
            message="Up to date.",
        )

    try:
        local_is_anc = _is_ancestor(checkout_path, local_full, remote_full)
        remote_is_anc = (
            False if local_is_anc else _is_ancestor(checkout_path, remote_full, local_full)
        )
    except DockitError as exc:
        return CheckRepoResult(
            name=name,
            branch=record.branch,
            status="failed",
            local_commit=local_short,
            remote_commit=remote_short,
            is_dirty=False,
            wrong_branch=False,
            message=str(exc),
        )

    if local_is_anc:
        return CheckRepoResult(
            name=name,
            branch=record.branch,
            status="update_available",
            local_commit=local_short,
            remote_commit=remote_short,
            is_dirty=False,
            wrong_branch=False,
            message=f"Update available ({local_short} -> {remote_short}).",
        )
    if remote_is_anc:
        return CheckRepoResult(
            name=name,
            branch=record.branch,
            status="local_ahead",
            local_commit=local_short,
            remote_commit=remote_short,
            is_dirty=False,
            wrong_branch=False,
            message=f"Local branch is ahead of origin/{record.branch}.",
        )
    return CheckRepoResult(
        name=name,
        branch=record.branch,
        status="diverged",
        local_commit=local_short,
        remote_commit=remote_short,
        is_dirty=False,
        wrong_branch=False,
        message=f"Local branch has diverged from origin/{record.branch}.",
    )


def _classify_diff_changes(
    diff_bytes: bytes,
    old_ids: set[str],
    new_ids: set[str],
) -> tuple[list[str], list[str], list[str], list[str]]:
    added_profiles = sorted(new_ids - old_ids)
    removed_profiles = sorted(old_ids - new_ids)
    common_ids = old_ids & new_ids
    all_ids = sorted(old_ids | new_ids, key=len, reverse=True)

    modified_set: set[str] = set()
    shared_files: list[str] = []

    tokens = diff_bytes.split(b"\x00")
    idx = 0
    while idx + 1 < len(tokens):
        status_tok, path_tok = tokens[idx], tokens[idx + 1]
        idx += 2
        if not status_tok or not path_tok:
            continue
        relpath = path_tok.decode("utf-8", errors="replace")

        matched_id = next(
            (pid for pid in all_ids if relpath.startswith(f"profiles/{pid}/")),
            None,
        )
        if matched_id is not None:
            if matched_id in common_ids:
                modified_set.add(matched_id)
        else:
            shared_files.append(relpath)

    return added_profiles, sorted(modified_set), removed_profiles, sorted(set(shared_files))


def update_repo(data_dir: Path, name: str, *, force: bool = False) -> UpdateRepoResult:
    """Validate incoming commit in a temporary worktree, then fast-forward (or force reset)."""
    _, record, checkout_path = _require_registered_repo(data_dir, name)
    if not checkout_path.is_dir():
        raise DockitError(f"Repository '{name}' checkout is missing at '{checkout_path}'.")

    old_full, old_short, head_err = _git_revs(checkout_path, "HEAD")
    if old_full is None or old_short is None:
        raise DockitError(head_err)

    current_branch = _git_current_branch(checkout_path)
    if not force and current_branch != record.branch:
        raise DockitError(
            f"Refusing to update '{name}': expected branch '{record.branch}', "
            f"currently on {current_branch or 'detached HEAD'}. "
            f"Pass --force to reset to origin/{record.branch}."
        )

    is_dirty, _ = _git_worktree_dirty(checkout_path)
    if is_dirty is None or is_dirty:
        raise DockitError(
            f"Refusing to update '{name}': checkout at '{checkout_path}' has uncommitted local "
            "modifications (clean or discard changes in the checkout first)."
        )

    ok, fetch_err = _fetch_remote_branch(checkout_path, record.branch)
    if not ok:
        raise DockitError(f"Failed to fetch updates for '{name}': {fetch_err}")

    remote_ref = f"refs/remotes/origin/{record.branch}"
    new_full, new_short, _ = _git_revs(checkout_path, remote_ref)
    if new_full is None or new_short is None:
        raise DockitError(f"Remote tracking branch '{remote_ref}' not found for '{name}'.")

    if old_full == new_full and current_branch == record.branch:
        return UpdateRepoResult(
            name=name,
            branch=record.branch,
            updated=False,
            already_up_to_date=True,
            old_commit=old_short,
            new_commit=new_short,
            commit_log=[],
            added_profiles=[],
            modified_profiles=[],
            removed_profiles=[],
            shared_files_changed=[],
        )

    if not force and not _is_ancestor(checkout_path, old_full, new_full):
        if _is_ancestor(checkout_path, new_full, old_full):
            raise DockitError(
                f"Refusing to update '{name}': local branch is ahead of origin/{record.branch}. "
                f"Pass --force to reset to origin/{record.branch}."
            )
        raise DockitError(
            f"Refusing to update '{name}': local branch has diverged from origin/{record.branch}. "
            f"Pass --force to reset to origin/{record.branch}."
        )

    try:
        old_profiles, _ = scan_repo_profiles(
            checkout_path,
            repo_name=record.name,
            repo_key=record.path,
            repo_source=record.source,
            repo_branch=record.branch,
            strict=False,
        )
    except DockitError:
        old_profiles = []
    old_ids = {p.id for p in old_profiles}

    with tempfile.TemporaryDirectory(prefix="dockit-validate-") as tmp_dir:
        wt_dir = Path(tmp_dir) / "wt"
        wt_add = run_capture(
            ["git", "-C", str(checkout_path), "worktree", "add", "--detach", str(wt_dir), new_full]
        )
        if wt_add.returncode != 0:
            raise DockitError(
                redact_sensitive_text(
                    wt_add.stderr.strip() or "Failed to create temporary validation worktree."
                )
            )
        try:
            new_profiles, _ = scan_repo_profiles(
                wt_dir,
                repo_name=record.name,
                repo_key=record.path,
                repo_source=record.source,
                repo_branch=record.branch,
                strict=True,
            )
        finally:
            run_capture(
                ["git", "-C", str(checkout_path), "worktree", "remove", "--force", str(wt_dir)]
            )
            run_capture(["git", "-C", str(checkout_path), "worktree", "prune"])

    new_ids = {p.id for p in new_profiles}

    log_res = run_capture(
        ["git", "-C", str(checkout_path), "log", "--oneline", f"{old_full}..{new_full}"]
    )
    commit_log = (
        [line for line in log_res.stdout.splitlines() if line.strip()]
        if log_res.returncode == 0
        else []
    )

    diff_res = run_capture_bytes(
        [
            "git",
            "-C",
            str(checkout_path),
            "diff",
            "--name-status",
            "--no-renames",
            "-z",
            old_full,
            new_full,
        ]
    )
    if diff_res.returncode != 0:
        raise DockitError("Failed to compute file diff for repository update.")

    added_profiles, modified_profiles, removed_profiles, shared_files_changed = (
        _classify_diff_changes(diff_res.stdout, old_ids, new_ids)
    )

    if force:
        align_res = run_capture(
            ["git", "-C", str(checkout_path), "checkout", "-B", record.branch, new_full]
        )
        if align_res.returncode != 0:
            raise DockitError(
                redact_sensitive_text(
                    align_res.stderr.strip() or "git checkout -B failed during forced update."
                )
            )
    else:
        merge_res = run_capture(["git", "-C", str(checkout_path), "merge", "--ff-only", new_full])
        if merge_res.returncode != 0:
            raise DockitError(
                redact_sensitive_text(merge_res.stderr.strip() or "git merge --ff-only failed.")
            )

    return UpdateRepoResult(
        name=name,
        branch=record.branch,
        updated=True,
        already_up_to_date=False,
        old_commit=old_short,
        new_commit=new_short,
        commit_log=commit_log,
        added_profiles=added_profiles,
        modified_profiles=modified_profiles,
        removed_profiles=removed_profiles,
        shared_files_changed=shared_files_changed,
    )


def _rmtree_readonly_aware(target: Path) -> None:
    def _handle_error(func: Any, path_str: str, _exc_info: Any) -> None:
        os.chmod(path_str, stat.S_IWRITE)
        func(path_str)

    shutil.rmtree(target, onexc=_handle_error)


def remove_repo(data_dir: Path, name: str, *, force: bool = False) -> RepoRecord:
    """Safely remove a managed repository checkout and unregister it from repos.json."""
    repos, record, checkout_path = _require_registered_repo(data_dir, name)
    repos_root = data_dir / "repos"

    probe = data_dir
    for part in PurePosixPath(record.path).parts:
        probe = probe / part
        if probe.is_symlink():
            raise DockitError(f"Refusing to remove '{name}': symlink detected at '{probe}'.")

    if checkout_path.exists():
        if not checkout_path.is_dir():
            raise DockitError(
                f"Refusing to remove '{name}': '{checkout_path}' is not a directory."
            )
        if not force:
            if not _is_git_repo_dir(checkout_path):
                raise DockitError(
                    f"Refusing to remove '{name}': '{checkout_path}' is not a valid Git checkout. "
                    "Pass --force to remove anyway."
                )

            is_dirty, _ = _git_worktree_dirty(checkout_path)
            if is_dirty is None or is_dirty:
                raise DockitError(
                    f"Refusing to remove '{name}': checkout at '{checkout_path}' "
                    "has uncommitted changes. Pass --force to remove anyway."
                )

            if _git_current_branch(checkout_path) != record.branch:
                raise DockitError(
                    f"Refusing to remove '{name}': checkout at '{checkout_path}' is not on "
                    f"expected branch '{record.branch}'. Pass --force to remove anyway."
                )

            remote_ref = f"refs/remotes/origin/{record.branch}"
            rem_res = run_capture(
                ["git", "-C", str(checkout_path), "rev-parse", "--verify", remote_ref]
            )
            if rem_res.returncode != 0:
                raise DockitError(
                    f"Refusing to remove '{name}': missing tracking branch '{remote_ref}' at "
                    f"'{checkout_path}', cannot verify whether local commits are pushed. "
                    "Pass --force to remove anyway."
                )
            remote_rev = rem_res.stdout.strip()
            ahead_res = run_capture(
                ["git", "-C", str(checkout_path), "rev-list", "--count", f"{remote_rev}..HEAD"]
            )
            if ahead_res.returncode != 0:
                raise DockitError(
                    f"Refusing to remove '{name}': failed to verify ahead commits at "
                    f"'{checkout_path}'. Pass --force to remove anyway."
                )
            ahead_count = int(ahead_res.stdout.strip() or "0")
            if ahead_count > 0:
                raise DockitError(
                    f"Refusing to remove '{name}': checkout at '{checkout_path}' "
                    f"has {ahead_count} unpushed commit(s) ahead of origin/{record.branch}. "
                    "Pass --force to remove anyway."
                )

        _rmtree_readonly_aware(checkout_path)
        _prune_empty_parents(checkout_path.parent, repos_root)

    del repos[name]
    save_registry(data_dir, repos)
    return record
