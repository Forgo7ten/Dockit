"""External process execution helpers and URL credential redaction."""

from __future__ import annotations

import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from dockit.errors import DockitError

_HTTP_USERINFO_RE = re.compile(r"\b(https?://)([^\s/]+)@", flags=re.IGNORECASE)
_SCHEME_PASSWORD_RE = re.compile(
    r"\b([a-z][a-z0-9+.-]*://)([^\s/:@]*:[^\s/]+)@",
    flags=re.IGNORECASE,
)


def redact_sensitive_text(text: str) -> str:
    """Redact credentials/userinfo from URLs while preserving plain SSH git@host: paths."""
    redacted = _HTTP_USERINFO_RE.sub(r"\1***@", text)
    return _SCHEME_PASSWORD_RE.sub(r"\1***@", redacted)


def _run_subprocess(
    args: Sequence[str],
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    **kwargs: Any,
) -> subprocess.CompletedProcess[Any]:
    argv = list(args)
    if not argv:
        raise DockitError("External command argument list cannot be empty.")
    env_dict = dict(env) if env is not None else None
    try:
        return subprocess.run(argv, cwd=cwd, env=env_dict, check=False, **kwargs)
    except FileNotFoundError as exc:
        raise DockitError(f"Required command not found: {argv[0]}") from exc
    except OSError as exc:
        raise DockitError(f"Failed to execute command '{argv[0]}': {exc}") from exc


def run_process(
    args: Sequence[str],
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    stdout_to_stderr: bool = False,
) -> int:
    """Execute a command inheriting stdio without a shell."""
    extra_kwargs: dict[str, Any] = {}
    if stdout_to_stderr:
        sys.stderr.flush()
        extra_kwargs["stdout"] = sys.stderr
    try:
        rc = _run_subprocess(args, cwd=cwd, env=env, **extra_kwargs).returncode
    except KeyboardInterrupt:
        return 130
    return (128 + (-rc)) if rc < 0 else rc


def run_capture(
    args: Sequence[str],
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Execute a command and capture UTF-8 decoded stdout/stderr."""
    return _run_subprocess(
        args,
        cwd=cwd,
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
    )


def run_capture_bytes(
    args: Sequence[str],
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Execute a command and capture raw byte stdout/stderr."""
    return _run_subprocess(args, cwd=cwd, env=env, capture_output=True)
