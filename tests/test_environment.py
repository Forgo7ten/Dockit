"""Tests for runtime context construction, host identity, and unified Compose naming."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from dockit.environment import (
    DEFAULT_INSTANCE_NAME,
    build_runtime_context,
    get_host_arch,
    list_managed_workspaces,
    make_instance_key,
    platform_mismatch_note,
    resolve_container_workdir,
    resolve_project_name,
    resolve_scope_and_instance,
    resolve_uid_gid,
)
from dockit.errors import DockitError
from dockit.profiles import Profile


def _make_profile(
    *,
    repo_name: str = "personal",
    repo_key: str = "repos/github.com/alice/profiles/main",
    profile_id: str = "general/ubuntu",
    workdir: str = "/opt/container/workspace",
    hosts: tuple[str, ...] | None = None,
    platforms: tuple[str, ...] | None = None,
) -> Profile:
    path = Path("/opt/work/data") / repo_key / "profiles" / profile_id
    return Profile(
        repo_name=repo_name,
        repo_key=repo_key,
        repo_source="https://github.com/alice/profiles.git",
        repo_branch="main",
        id=profile_id,
        description="Ubuntu dev",
        compose_file=path / "compose.yaml",
        compose_relpath="compose.yaml",
        service="dev",
        shell=("/bin/bash", "-l"),
        workdir=workdir,
        path=path,
        hosts=hosts,
        platforms=platforms,
    )


def test_get_host_arch_normalization_and_platform_note() -> None:
    assert get_host_arch("x86_64") == "amd64"
    assert get_host_arch("AMD64") == "amd64"
    assert get_host_arch("aarch64") == "arm64"
    assert get_host_arch("ARM64") == "arm64"
    assert get_host_arch("riscv64") == "riscv64"

    p_any = _make_profile(platforms=None)
    p_amd64 = _make_profile(platforms=("linux/amd64",))
    assert platform_mismatch_note(p_any, "darwin", "arm64") is None
    assert platform_mismatch_note(p_amd64, "linux", "amd64") is None
    assert platform_mismatch_note(p_amd64, "darwin", "amd64") is None
    note = platform_mismatch_note(p_amd64, "darwin", "arm64")
    assert note is not None and "linux/amd64" in note and "darwin/arm64" in note


def test_resolve_uid_gid_defaults_and_overrides() -> None:
    uid_win, gid_win = resolve_uid_gid({}, host_os="windows")
    assert (uid_win, gid_win) == ("1000", "1000")

    uid_lin, gid_lin = resolve_uid_gid({}, host_os="linux")
    assert (uid_lin, gid_lin) == (str(os.getuid()), str(os.getgid()))

    uid_ovr, gid_ovr = resolve_uid_gid(
        {"DOCKIT_UID": "0", "DOCKIT_GID": "1001"},
        host_os="linux",
    )
    assert (uid_ovr, gid_ovr) == ("0", "1001")

    for bad_val in ("-1", "abc", "12a", "   "):
        with pytest.raises(DockitError, match="DOCKIT_UID"):
            resolve_uid_gid({"DOCKIT_UID": bad_val}, host_os="linux")
        with pytest.raises(DockitError, match="DOCKIT_GID"):
            resolve_uid_gid({"DOCKIT_GID": bad_val}, host_os="linux")


def test_orthogonal_scope_and_instance_resolution() -> None:
    assert resolve_scope_and_instance(env={}) == ("workspace", DEFAULT_INSTANCE_NAME)
    assert resolve_scope_and_instance(cli_name="py311", env={}) == ("workspace", "py311")
    assert resolve_scope_and_instance(cli_global=True, env={}) == ("global", "default")
    assert resolve_scope_and_instance(cli_global=True, cli_name="exp1", env={}) == (
        "global",
        "exp1",
    )

    assert resolve_scope_and_instance(env={"DOCKIT_GLOBAL": "true"}) == ("global", "default")
    assert resolve_scope_and_instance(env={"DOCKIT_INSTANCE_NAME": "lab-2"}) == (
        "workspace",
        "lab-2",
    )
    assert resolve_scope_and_instance(
        env={"DOCKIT_GLOBAL": "1", "DOCKIT_INSTANCE_NAME": "lab-2"}
    ) == ("global", "lab-2")
    assert resolve_scope_and_instance(
        env={"DOCKIT_GLOBAL": "0", "DOCKIT_INSTANCE_NAME": "lab-2"}
    ) == ("workspace", "lab-2")

    with pytest.raises(DockitError, match="DOCKIT_GLOBAL"):
        resolve_scope_and_instance(env={"DOCKIT_GLOBAL": "maybe"})
    for bad_inst in ("", "   ", "BadUpper", "con", "a/b"):
        with pytest.raises(DockitError, match="instance name"):
            resolve_scope_and_instance(cli_name=bad_inst, env={})


def test_unified_make_instance_key_isolation() -> None:
    repo_key = "repos/github.com/alice/profiles/main"
    root = Path("/opt/work/My.Cool Project")

    k_ws_def = make_instance_key(
        scope="workspace",
        repo_key=repo_key,
        profile_id="general/ubuntu",
        project_root=root,
        host_os="linux",
    )
    k_ws_named = make_instance_key(
        scope="workspace",
        repo_key=repo_key,
        profile_id="general/ubuntu",
        instance_name="py311",
        project_root=root,
        host_os="linux",
    )
    k_glob_def = make_instance_key(
        scope="global",
        repo_key=repo_key,
        profile_id="general/ubuntu",
        host_os="linux",
    )
    k_glob_named = make_instance_key(
        scope="global",
        repo_key=repo_key,
        profile_id="general/ubuntu",
        instance_name="exp1",
        host_os="linux",
    )
    k_ws_named_global = make_instance_key(
        scope="workspace",
        repo_key=repo_key,
        profile_id="general/ubuntu",
        project_root=Path("/opt/work/global"),
        host_os="linux",
    )

    assert re.fullmatch(r"ubuntu-my-cool-proj-default-[0-9a-f]{12}", k_ws_def)
    assert re.fullmatch(r"ubuntu-my-cool-proj-py311-[0-9a-f]{12}", k_ws_named)
    assert re.fullmatch(r"ubuntu-global-default-[0-9a-f]{12}", k_glob_def)
    assert re.fullmatch(r"ubuntu-global-exp1-[0-9a-f]{12}", k_glob_named)
    assert len({k_ws_def, k_ws_named, k_glob_def, k_glob_named, k_ws_named_global}) == 5
    assert len(f"dockit-{k_ws_def}") <= 60

    win_a = make_instance_key(
        scope="workspace",
        repo_key=repo_key,
        profile_id="general/ubuntu",
        project_root=Path(r"D:\Work\App"),
        host_os="windows",
    )
    win_b = make_instance_key(
        scope="workspace",
        repo_key=repo_key,
        profile_id="general/ubuntu",
        project_root=Path(r"d:\work\app"),
        host_os="windows",
    )
    assert win_a == win_b


def test_resolve_project_name_and_container_workdir() -> None:
    assert (
        resolve_project_name("ubuntu-app-default-0123456789ab", {})
        == "dockit-ubuntu-app-default-0123456789ab"
    )
    assert (
        resolve_project_name(
            "ubuntu-app-default-0123456789ab",
            {"DOCKIT_PROJECT_NAME": "custom_proj-1"},
        )
        == "custom_proj-1"
    )
    for bad_name in ("Custom", "-leading", "has space", "   "):
        with pytest.raises(DockitError, match="DOCKIT_PROJECT_NAME"):
            resolve_project_name(
                "ubuntu-app-default-0123456789ab",
                {"DOCKIT_PROJECT_NAME": bad_name},
            )

    root = Path("/opt/work/aosp")
    assert (
        resolve_container_workdir(root, root, "/opt/container/workspace", host_os="linux")
        == "/opt/container/workspace"
    )
    assert (
        resolve_container_workdir(
            root,
            root / "frameworks" / "base",
            "/opt/container/workspace",
            host_os="linux",
        )
        == "/opt/container/workspace/frameworks/base"
    )
    assert (
        resolve_container_workdir(
            Path(r"D:\Work\App"),
            Path(r"d:\work\app\src\pkg"),
            "/workspace",
            host_os="windows",
        )
        == "/workspace/src/pkg"
    )


def test_build_runtime_context_four_quadrants_env_files_and_guards(tmp_path: Path) -> None:
    data_dir = tmp_path / "data-root"
    config_dir = tmp_path / "config-root"
    project_root = tmp_path / "workspace"
    caller_cwd = project_root / "packages" / "core"
    caller_cwd.mkdir(parents=True)
    env_file = caller_cwd / "local.env"
    env_file.write_text("KEY=VAL\n", encoding="utf-8")

    prof_a = _make_profile(repo_name="alias_a", hosts=("linux", "darwin"))
    prof_b = _make_profile(repo_name="alias_b", hosts=("linux", "darwin"))
    prof_other_repo = _make_profile(
        repo_name="team",
        repo_key="repos/github.com/team/profiles/main",
        profile_id="general/ubuntu",
    )

    # Quadrant 1: Workspace default + env_files
    ctx_ws_def = build_runtime_context(
        prof_a,
        project_root=project_root,
        caller_cwd=caller_cwd,
        data_dir=data_dir,
        config_dir=config_dir,
        scope="workspace",
        instance_name="default",
        base_env={"PATH": "/usr/bin", "HOME": "/opt/work/home"},
        host_os="linux",
        host_arch="x86_64",
        env_files=["./local.env"],
    )
    ctx_ws_alias = build_runtime_context(
        prof_b,
        project_root=project_root,
        caller_cwd=caller_cwd,
        data_dir=tmp_path / "other-data-root",
        config_dir=config_dir,
        scope="workspace",
        instance_name="default",
        base_env={"PATH": "/usr/bin"},
        host_os="linux",
        host_arch="x86_64",
    )
    assert ctx_ws_def.project_name == ctx_ws_alias.project_name
    assert ctx_ws_def.env_files == (env_file.resolve(),)
    assert ctx_ws_def.container_workdir == "/opt/container/workspace/packages/core"
    assert ctx_ws_def.environment["DOCKIT_SCOPE"] == "workspace"
    assert ctx_ws_def.environment["DOCKIT_INSTANCE_NAME"] == "default"
    assert not data_dir.exists()
    assert not ctx_ws_def.profile_data_dir.exists()

    with pytest.raises(DockitError, match="Environment file"):
        build_runtime_context(
            prof_a,
            project_root=project_root,
            caller_cwd=caller_cwd,
            data_dir=data_dir,
            config_dir=config_dir,
            env_files=["./missing.env"],
            host_os="linux",
        )

    # Quadrant 2: Workspace named
    ctx_ws_named = build_runtime_context(
        prof_a,
        project_root=project_root,
        caller_cwd=caller_cwd,
        data_dir=data_dir,
        config_dir=config_dir,
        scope="workspace",
        instance_name="py311",
        base_env={"PATH": "/usr/bin", "HOME": "/opt/work/home"},
        host_os="linux",
        host_arch="amd64",
    )
    assert ctx_ws_named.project_root == project_root
    assert ctx_ws_named.project_name != ctx_ws_def.project_name
    assert ctx_ws_named.profile_data_dir != ctx_ws_def.profile_data_dir
    assert ctx_ws_named.environment["DOCKIT_SCOPE"] == "workspace"
    assert ctx_ws_named.environment["DOCKIT_INSTANCE_NAME"] == "py311"

    # Quadrant 3 & 4: Global default & Global named
    ctx_g_def = build_runtime_context(
        prof_a,
        project_root=None,
        caller_cwd=Path("/tmp/dir_a"),
        data_dir=data_dir,
        config_dir=config_dir,
        scope="global",
        instance_name="default",
        base_env={"PATH": "/usr/bin", "HOME": "/opt/work/home"},
        host_os="linux",
        host_arch="amd64",
    )
    ctx_g_exp = build_runtime_context(
        prof_a,
        project_root=None,
        caller_cwd=Path("/var/dir_b"),
        data_dir=data_dir,
        config_dir=config_dir,
        scope="global",
        instance_name="exp1",
        base_env={"PATH": "/usr/bin", "HOME": "/opt/work/home"},
        host_os="linux",
        host_arch="amd64",
    )
    other_repo_key = make_instance_key(
        scope="global",
        repo_key=prof_other_repo.repo_key,
        profile_id=prof_other_repo.id,
        instance_name="exp2",
        host_os="linux",
    )
    assert ctx_g_def.project_name != ctx_g_exp.project_name
    assert ctx_g_def.project_root != ctx_g_exp.project_root
    assert ctx_g_exp.container_workdir == "/opt/container/workspace"
    assert ctx_g_exp.environment["DOCKIT_SCOPE"] == "global"
    assert ctx_g_exp.environment["DOCKIT_INSTANCE_NAME"] == "exp1"
    assert not ctx_g_exp.project_root.exists()

    # Managed workspaces discovery: non-exact hash from another repo is NOT misattributed!
    keys = (
        ctx_g_def.instance_key,
        ctx_g_exp.instance_key,
        other_repo_key,
        "orphan-global-default-0123456789ab",
    )
    for key in keys:
        (data_dir / "workspaces" / key).mkdir(parents=True)
    entries = {e.key: e for e in list_managed_workspaces(data_dir, [prof_a])}
    assert entries[ctx_g_def.instance_key].profile_id == "alias_a:general/ubuntu"
    assert entries[ctx_g_exp.instance_key].instance_name == "exp1"
    assert entries[other_repo_key].profile_id is None
    assert entries[other_repo_key].instance_name == "exp2"
    assert entries["orphan-global-default-0123456789ab"].profile_id is None
    assert entries["orphan-global-default-0123456789ab"].instance_name == "default"

    with pytest.raises(DockitError, match="managed global workspaces"):
        build_runtime_context(
            prof_a,
            project_root=ctx_g_def.project_root,
            caller_cwd=ctx_g_def.project_root,
            data_dir=data_dir,
            config_dir=config_dir,
            scope="workspace",
            base_env={},
            host_os="linux",
            host_arch="amd64",
        )

    with pytest.raises(DockitError, match="does not support host OS 'windows'"):
        build_runtime_context(
            prof_a,
            project_root=project_root,
            caller_cwd=project_root,
            data_dir=data_dir,
            config_dir=config_dir,
            base_env={},
            host_os="windows",
            host_arch="amd64",
        )
