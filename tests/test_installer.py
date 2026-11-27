"""Integration tests for install.sh in isolated uv tool environments."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _uv_cache_dir() -> str:
    if os.environ.get("UV_CACHE_DIR"):
        return os.environ["UV_CACHE_DIR"]
    return subprocess.check_output(["uv", "cache", "dir"], text=True).strip()


def _make_isolated_env(
    tmp_path: Path,
    *,
    extra_path_dirs: list[Path] | None = None,
    include_uv_bin_in_path: bool = False,
    include_uv: bool = True,
) -> tuple[dict[str, str], Path, Path]:
    uv_tool_dir = tmp_path / "uv tools"
    uv_bin_dir = tmp_path / "uv bin"
    fake_home = tmp_path / "home dir"
    fake_home.mkdir(parents=True, exist_ok=True)

    path_parts: list[str] = []
    if extra_path_dirs:
        path_parts.extend(str(p) for p in extra_path_dirs)
    if include_uv_bin_in_path:
        path_parts.append(str(uv_bin_dir))
    if include_uv:
        uv_exe = shutil.which("uv")
        assert uv_exe is not None
        path_parts.append(str(Path(uv_exe).parent))

    stub_sys_bin = tmp_path / "sys-bin"
    stub_sys_bin.mkdir(exist_ok=True)
    for tool in ("bash", "sh", "dirname", "printf", "cat", "mkdir"):
        resolved = shutil.which(tool)
        if resolved and not (stub_sys_bin / tool).exists():
            (stub_sys_bin / tool).symlink_to(resolved)
    path_parts.append(str(stub_sys_bin))

    env = {
        "HOME": str(fake_home),
        "PATH": os.pathsep.join(path_parts),
        "UV_TOOL_DIR": str(uv_tool_dir),
        "UV_TOOL_BIN_DIR": str(uv_bin_dir),
        "UV_CACHE_DIR": _uv_cache_dir(),
        "UV_PYTHON": sys.executable,
        "LC_ALL": os.environ.get("LC_ALL", "C.UTF-8"),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
    }
    return env, uv_tool_dir, uv_bin_dir


def _run_installer(
    args: list[str],
    *,
    env: dict[str, str],
    cwd: Path,
    script: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(script or (REPO_ROOT / "install.sh")), *args],
        cwd=cwd,
        env=env,
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
    )


def test_installer_help_and_missing_uv(tmp_path: Path) -> None:
    env, _, _ = _make_isolated_env(tmp_path, include_uv=False)
    assert _run_installer(["--help"], env=env, cwd=tmp_path).returncode == 0
    assert _run_installer(["--bad-flag"], env=env, cwd=tmp_path).returncode != 0
    assert _run_installer(["a", "b"], env=env, cwd=tmp_path).returncode != 0

    res_no_uv = _run_installer([], env=env, cwd=tmp_path)
    assert res_no_uv.returncode != 0
    assert "uv" in res_no_uv.stderr.lower()


def test_installer_installs_only_dockit_and_reinstalls(tmp_path: Path) -> None:
    repo_copy = tmp_path / "repo with spaces"
    repo_copy.mkdir()
    for fname in ("pyproject.toml", "README.md", "LICENSE", "install.sh"):
        shutil.copy2(REPO_ROOT / fname, repo_copy / fname)
    shutil.copytree(
        REPO_ROOT / "src",
        repo_copy / "src",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.egg-info"),
    )

    env, uv_tool_dir, uv_bin_dir = _make_isolated_env(tmp_path, include_uv_bin_in_path=True)
    env["SHELL"] = "/usr/bin/zsh"
    res1 = _run_installer([], env=env, cwd=tmp_path, script=repo_copy / "install.sh")
    assert res1.returncode == 0, res1.stderr
    assert (uv_tool_dir / "dockit").is_dir()
    assert (uv_bin_dir / "dockit").exists()
    assert not (uv_bin_dir / "dock").exists()
    zsh_comp = Path(env["HOME"]) / ".local" / "share" / "zsh" / "completions" / "_dockit"
    assert zsh_comp.is_file()
    assert "#compdef dockit" in zsh_comp.read_text(encoding="utf-8")

    ver = subprocess.run(
        [str(uv_bin_dir / "dockit"), "--version"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert ver.returncode == 0
    assert "0.1.0" in ver.stdout

    zsh_comp.unlink()
    env_bash = dict(env, SHELL="/bin/bash")
    res2 = _run_installer([], env=env_bash, cwd=tmp_path, script=repo_copy / "install.sh")
    assert res2.returncode == 0, res2.stderr
    assert not zsh_comp.exists()


def test_installer_external_conflict_and_force_override(tmp_path: Path) -> None:
    ext_dir = tmp_path / "ext bin"
    ext_dir.mkdir()
    ext_dockit = ext_dir / "dockit"
    ext_dockit.write_text("#!/usr/bin/env sh\necho external-keep\n", encoding="utf-8")
    ext_dockit.chmod(0o755)

    env, uv_tool_dir, uv_bin_dir = _make_isolated_env(
        tmp_path,
        extra_path_dirs=[ext_dir],
        include_uv_bin_in_path=True,
    )

    res_blocked = _run_installer([], env=env, cwd=tmp_path)
    assert res_blocked.returncode != 0
    assert str(ext_dockit) in res_blocked.stderr
    assert not (uv_tool_dir / "dockit").exists()

    res_forced = _run_installer(["--force"], env=env, cwd=tmp_path)
    assert res_forced.returncode == 0, res_forced.stderr
    assert (uv_bin_dir / "dockit").exists()
    assert "external-keep" in ext_dockit.read_text(encoding="utf-8")
