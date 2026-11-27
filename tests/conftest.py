"""Shared test helpers and fixtures for local Git repositories and profiles."""

from __future__ import annotations

import subprocess
from collections.abc import Mapping
from pathlib import Path

import pytest


def git_run(repo_dir: Path, *args: str) -> str:
    """Run a git command inside repo_dir and return stripped stdout."""
    proc = subprocess.run(
        [
            "git",
            "-C",
            str(repo_dir),
            "-c",
            "commit.gpgsign=false",
            "-c",
            "tag.gpgsign=false",
            *args,
        ],
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=True,
    )
    return proc.stdout.strip()


def init_git_repo(repo_dir: Path, *, default_branch: str = "main", bare: bool = False) -> Path:
    """Initialize a local git repository with deterministic author identity."""
    repo_dir.mkdir(parents=True, exist_ok=True)
    cmd = ["git", "init", f"--initial-branch={default_branch}"]
    if bare:
        cmd.append("--bare")
    cmd.append(str(repo_dir))
    subprocess.run(cmd, check=True, capture_output=True, text=True)
    if not bare:
        git_run(repo_dir, "config", "user.name", "Dockit Test")
        git_run(repo_dir, "config", "user.email", "test@example.com")
    return repo_dir


def commit_all(repo_dir: Path, message: str) -> str:
    """Stage all files, commit, and return short commit SHA."""
    git_run(repo_dir, "add", "-A")
    git_run(
        repo_dir,
        "-c",
        "user.name=Dockit Test",
        "-c",
        "user.email=test@example.com",
        "commit",
        "-m",
        message,
    )
    return git_run(repo_dir, "rev-parse", "--short", "HEAD")


def write_profile_files(
    repo_dir: Path,
    profile_id: str,
    *,
    description: str = "Test profile",
    compose_file: str = "compose.yaml",
    service: str = "dev",
    shell: list[str] | None = None,
    workdir: str = "/workspace",
    schema_version: int | bool = 1,
    toml_id: str | None = None,
    version: str | None = None,
    hosts: list[str] | None = None,
    platforms: list[str] | None = None,
    create_compose: bool = True,
    extra_toml_lines: Mapping[str, str] | None = None,
) -> Path:
    """Create a profile directory with profile.toml and optional compose file."""
    profile_dir = repo_dir / "profiles" / profile_id
    profile_dir.mkdir(parents=True, exist_ok=True)

    shell_list = shell if shell is not None else ["/bin/bash", "-l"]
    effective_id = profile_id if toml_id is None else toml_id
    lines = [
        f"schema_version = {'true' if schema_version is True else schema_version}",
        f'id = "{effective_id}"',
        f'description = "{description}"',
        f'compose_file = "{compose_file}"',
        f'service = "{service}"',
        "shell = [" + ", ".join(f'"{item}"' for item in shell_list) + "]",
        f'workdir = "{workdir}"',
    ]
    if version is not None:
        lines.append(f'version = "{version}"')
    if hosts is not None:
        lines.append("hosts = [" + ", ".join(f'"{h}"' for h in hosts) + "]")
    if platforms is not None:
        lines.append("platforms = [" + ", ".join(f'"{p}"' for p in platforms) + "]")
    if extra_toml_lines:
        for key, raw_val in extra_toml_lines.items():
            lines.append(f"{key} = {raw_val}")

    (profile_dir / "profile.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")

    if create_compose:
        compose_path = profile_dir / compose_file
        compose_path.parent.mkdir(parents=True, exist_ok=True)
        compose_path.write_text(
            f"services:\n  {service}:\n    image: ubuntu:24.04\n"
            '    command: ["sleep", "infinity"]\n',
            encoding="utf-8",
        )
    return profile_dir


@pytest.fixture(autouse=True)
def _disable_git_terminal_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent Git from blocking on /dev/tty credential prompts during tests."""
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")


@pytest.fixture
def sample_repo(tmp_path: Path) -> Path:
    """Create a committed local profile repo with two valid profiles."""
    repo = init_git_repo(tmp_path / "origin-profiles", default_branch="main")
    write_profile_files(repo, "general/ubuntu", description="Ubuntu dev")
    write_profile_files(repo, "android/aosp15", description="AOSP 15", version="1.0.0")
    (repo / "common").mkdir(exist_ok=True)
    (repo / "common" / "setup.sh").write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    commit_all(repo, "Initial profiles")
    return repo
