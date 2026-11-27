"""Cross-platform path helpers, identifier validation, and atomic file writes."""

from __future__ import annotations

import ntpath
import os
import re
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path, PureWindowsPath

from dockit.errors import DockitError

WINDOWS_RESERVED_NAMES = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)

_IDENTIFIER_SEGMENT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_SAFE_SEGMENT_BYTES = frozenset(
    b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-"
)


def get_host_os(platform_str: str | None = None) -> str:
    """Return normalized host OS identifier ('linux', 'darwin', or 'windows')."""
    plat = (sys.platform if platform_str is None else platform_str).lower()
    if plat.startswith("linux"):
        return "linux"
    if plat.startswith("darwin"):
        return "darwin"
    if plat.startswith("win"):
        return "windows"
    raise DockitError(f"Unsupported host OS platform: {plat}")


def _is_abs_env_path(raw: str, host_os: str) -> bool:
    return Path(raw).is_absolute() or (
        host_os == "windows" and PureWindowsPath(raw).is_absolute()
    )


def resolve_home(env: Mapping[str, str], host_os: str) -> Path:
    """Resolve current user home directory as an absolute Path."""
    keys = ("USERPROFILE", "HOME") if host_os == "windows" else ("HOME",)
    for key in keys:
        val = env.get(key, "").strip()
        if val and _is_abs_env_path(val, host_os):
            return Path(val)
    return Path.home().resolve()


def _expand_user(raw: str, env: Mapping[str, str], host_os: str) -> Path:
    if raw == "~":
        return resolve_home(env, host_os)
    if raw.startswith("~/") or (host_os == "windows" and raw.startswith("~\\")):
        return resolve_home(env, host_os) / raw[2:]
    return Path(raw).expanduser()


def _resolve_standard_dir(
    *,
    override_var: str,
    xdg_var: str,
    unix_rel: tuple[str, ...],
    win_var: str,
    win_rel: tuple[str, ...],
    env: Mapping[str, str] | None,
    cwd: Path | None,
    host_os: str | None,
) -> Path:
    env_map = os.environ if env is None else env
    effective_os = get_host_os() if host_os is None else host_os
    base_cwd = Path.cwd() if cwd is None else cwd

    override = env_map.get(override_var, "").strip()
    if override:
        path = _expand_user(override, env_map, effective_os)
        return (path if path.is_absolute() else base_cwd / path).resolve()

    if effective_os == "windows":
        win_base = env_map.get(win_var, "").strip()
        if win_base and _is_abs_env_path(win_base, effective_os):
            return Path(win_base) / "Dockit"
        return resolve_home(env_map, effective_os).joinpath(*win_rel, "Dockit")

    xdg_base = env_map.get(xdg_var, "").strip()
    if xdg_base and Path(xdg_base).is_absolute():
        return Path(xdg_base) / "dockit"
    return resolve_home(env_map, effective_os).joinpath(*unix_rel, "dockit")


def get_data_dir(
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    *,
    host_os: str | None = None,
) -> Path:
    """Compute the Dockit data directory without creating it."""
    return _resolve_standard_dir(
        override_var="DOCKIT_DATA_DIR",
        xdg_var="XDG_DATA_HOME",
        unix_rel=(".local", "share"),
        win_var="LOCALAPPDATA",
        win_rel=("AppData", "Local"),
        env=env,
        cwd=cwd,
        host_os=host_os,
    )


def get_config_dir(
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    *,
    host_os: str | None = None,
) -> Path:
    """Compute the Dockit config directory without creating it."""
    return _resolve_standard_dir(
        override_var="DOCKIT_CONFIG_DIR",
        xdg_var="XDG_CONFIG_HOME",
        unix_rel=(".config",),
        win_var="APPDATA",
        win_rel=("AppData", "Roaming"),
        env=env,
        cwd=cwd,
        host_os=host_os,
    )


def canonical_path(path: Path | str, *, cwd: Path | None = None) -> Path:
    """Expand user home, anchor relative paths to cwd, and resolve symlinks."""
    resolved = Path(path).expanduser()
    if not resolved.is_absolute():
        base = Path.cwd() if cwd is None else cwd
        resolved = base / resolved
    return resolved.resolve()


def path_identity_key(path: Path | str, *, host_os: str | None = None) -> str:
    """Return a host-appropriate identity key for comparing directory paths."""
    effective_os = get_host_os() if host_os is None else host_os
    raw = str(path)
    return ntpath.normcase(raw) if effective_os == "windows" else raw


def is_valid_identifier_segment(segment: str) -> bool:
    """Return True if segment is a valid lowercase identifier and not Windows-reserved."""
    return bool(_IDENTIFIER_SEGMENT_RE.fullmatch(segment)) and (
        segment.lower() not in WINDOWS_RESERVED_NAMES
    )


def looks_like_local_path(raw: str) -> bool:
    """Return True if raw string explicitly uses local filesystem path syntax."""
    if raw in {".", "..", "~"} or raw.startswith("~"):
        return True
    if raw.startswith(("/", "./", "../", ".\\", "..\\", "\\\\", "//")):
        return True
    return len(raw) >= 2 and raw[0].isascii() and raw[0].isalpha() and raw[1] == ":"


def encode_path_segment(segment: str) -> str:
    """Encode an arbitrary path segment safely for cross-platform filesystem storage."""
    if segment in {"", ".", ".."}:
        raise DockitError(f"Invalid path segment: {segment!r}")

    encoded = "".join(
        chr(b) if b in _SAFE_SEGMENT_BYTES else f"%{b:02X}"
        for b in segment.encode("utf-8")
    )
    if encoded.split(".", 1)[0].lower() in WINDOWS_RESERVED_NAMES:
        encoded = f"%{ord(encoded[0]):02X}" + encoded[1:]
    if encoded.endswith("."):
        encoded = encoded[:-1] + "%2E"
    return encoded


def ensure_within_directory(target: Path, parent: Path) -> Path:
    """Resolve target and parent, ensuring target is strictly inside parent."""
    resolved_parent = parent.resolve()
    resolved_target = target.resolve()
    if resolved_target == resolved_parent or not resolved_target.is_relative_to(resolved_parent):
        raise DockitError(
            f"Path '{target}' resolves outside allowed directory '{parent}'."
        )
    return resolved_target


def atomic_write_text(path: Path, content: str) -> None:
    """Atomically write UTF-8 text via a sibling temporary file and os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise
