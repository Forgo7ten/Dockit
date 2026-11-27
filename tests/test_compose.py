"""Tests for Docker Compose orchestration, enter_shell, exec_command, passthrough, and ps."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from dockit.compose import (
    compose_base_args,
    down_environment,
    down_projects,
    enter_shell,
    exec_command,
    is_compose_help_only,
    list_global_environments,
    passthrough_compose,
    run_compose,
    status_environment,
    stop_environment,
    stop_projects,
)
from dockit.environment import RuntimeContext, RuntimeScope, build_runtime_context
from dockit.errors import DockitError
from dockit.profiles import Profile, scaffold_profile


def _make_ctx(
    tmp_path: Path,
    *,
    profile_id: str = "general/u",
    scope: RuntimeScope = "workspace",
    instance_name: str = "default",
    project_dirname: str = "proj",
) -> RuntimeContext:
    prof_dir = tmp_path / "data" / "repos" / "local" / "r" / "main" / "profiles" / profile_id
    prof_dir.mkdir(parents=True, exist_ok=True)
    compose_file = prof_dir / "compose.yaml"
    compose_file.write_text("services:\n  dev:\n    image: ubuntu\n", encoding="utf-8")
    profile = Profile(
        repo_name="r",
        repo_key="repos/local/r/main",
        repo_source="/opt/work/r",
        repo_branch="main",
        id=profile_id,
        description="Ubuntu",
        compose_file=compose_file.resolve(),
        compose_relpath="compose.yaml",
        service="dev",
        shell=("/bin/bash", "-lc", "echo hi"),
        workdir="/workspace",
        path=prof_dir.resolve(),
    )
    if scope == "global":
        caller_sub = tmp_path / "sub"
        caller_sub.mkdir(parents=True, exist_ok=True)
        return build_runtime_context(
            profile,
            project_root=None,
            caller_cwd=caller_sub,
            data_dir=tmp_path / "data",
            config_dir=tmp_path / "config",
            scope="global",
            instance_name=instance_name,
            base_env={"PATH": "/usr/bin"},
            host_os="linux",
            host_arch="amd64",
        )
    project_root = tmp_path / project_dirname
    (project_root / "sub").mkdir(parents=True, exist_ok=True)
    return build_runtime_context(
        profile,
        project_root=project_root,
        caller_cwd=project_root / "sub",
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        scope="workspace",
        instance_name=instance_name,
        base_env={"PATH": "/usr/bin"},
        host_os="linux",
        host_arch="amd64",
    )


def test_compose_base_args_and_run_compose(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _make_ctx(tmp_path)
    base = compose_base_args(ctx)
    assert base == [
        "docker",
        "compose",
        "--project-directory",
        str(ctx.profile.path),
        "-f",
        str(ctx.profile.compose_file),
        "-p",
        ctx.project_name,
    ]

    calls: list[tuple[list[str], Path | None, dict[str, str], bool]] = []

    def fake_run_process(args, *, cwd=None, env=None, stdout_to_stderr=False):
        calls.append((list(args), cwd, dict(env or {}), stdout_to_stderr))
        return 0

    monkeypatch.setattr("dockit.compose.run_process", fake_run_process)

    assert run_compose(ctx, ["ps"], protect_orphans=True) == 0
    assert calls[-1][0] == [*base, "ps"]
    assert calls[-1][1] == ctx.caller_cwd
    assert calls[-1][2]["COMPOSE_REMOVE_ORPHANS"] == "false"
    assert calls[-1][3] is False

    assert run_compose(ctx, ["logs"], protect_orphans=False) == 0
    assert "COMPOSE_REMOVE_ORPHANS" not in calls[-1][2]


def test_enter_shell_and_exec_command(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _make_ctx(tmp_path)
    base = compose_base_args(ctx)
    calls: list[tuple[list[str], dict[str, str], bool]] = []

    def fake_run_process(args, *, cwd=None, env=None, stdout_to_stderr=False):
        calls.append((list(args), dict(env or {}), stdout_to_stderr))
        return 0

    monkeypatch.setattr("dockit.compose.run_process", fake_run_process)

    # Commented-out DOCKIT_PROFILE_DATA_DIR must NOT create empty directory.
    ctx.profile.compose_file.write_text(
        "# - ${DOCKIT_PROFILE_DATA_DIR}:/state\nservices:\n  dev:\n    image: ubuntu\n",
        encoding="utf-8",
    )
    assert enter_shell(ctx, rebuild=False, env_vars=("FOO=1",), user="root") == 0
    assert calls[0][0] == [*base, "up", "-d", "--no-recreate", "dev"]
    assert calls[0][2] is True
    assert not ctx.profile_data_dir.exists()
    assert calls[1][0] == [
        *base,
        "exec",
        "-u",
        "root",
        "-e",
        "FOO=1",
        "-w",
        "/workspace/sub",
        "dev",
        "/bin/bash",
        "-lc",
        "echo hi",
    ]
    assert calls[1][2] is False

    # Pre-creates profile_data_dir (and static subpaths) when referenced in active Compose lines.
    ctx.profile.compose_file.write_text(
        "services:\n  dev:\n    image: ubuntu\n"
        "    volumes:\n      - ${DOCKIT_PROFILE_DATA_DIR}/ccache:/cache\n",
        encoding="utf-8",
    )
    calls.clear()
    assert (
        exec_command(
            ctx,
            ["pytest", "-q"],
            rebuild=False,
            allocate_tty=False,
            env_vars=("BAR=2",),
            user="1000:1000",
        )
        == 0
    )
    assert (ctx.profile_data_dir / "ccache").is_dir()
    assert calls[0][0] == [*base, "up", "-d", "--no-recreate", "dev"]
    assert calls[0][2] is True
    assert calls[1][0] == [
        *base,
        "exec",
        "-T",
        "-u",
        "1000:1000",
        "-e",
        "BAR=2",
        "-w",
        "/workspace/sub",
        "dev",
        "pytest",
        "-q",
    ]

    with pytest.raises(DockitError):
        exec_command(ctx, [])

    # up failure aborts exec
    calls.clear()
    monkeypatch.setattr(
        "dockit.compose.run_process",
        lambda args, *, cwd=None, env=None, stdout_to_stderr=False: (
            calls.append((list(args), dict(env or {}), stdout_to_stderr)) or 7
        ),
    )
    assert exec_command(ctx, ["make"]) == 7
    assert len(calls) == 1


def test_status_stop_down_and_passthrough(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _make_ctx(tmp_path)
    g_ctx = _make_ctx(tmp_path, scope="global", instance_name="lab")
    base = compose_base_args(ctx)
    seen: list[list[str]] = []

    monkeypatch.setattr(
        "dockit.compose.run_process",
        lambda args, *, cwd=None, env=None, stdout_to_stderr=False: seen.append(list(args)) or 0,
    )

    assert status_environment(g_ctx) == 0
    assert stop_environment(g_ctx) == 0
    assert down_environment(g_ctx) == 0
    assert passthrough_compose(g_ctx, ["up", "--help"]) == 0
    assert passthrough_compose(g_ctx, ["run", "--help"]) == 0
    assert passthrough_compose(g_ctx, ["run", "--rm"]) == 0
    assert not g_ctx.project_root.exists()

    assert passthrough_compose(g_ctx, ["--env-file", "custom.env", "up", "-d"]) == 0
    assert g_ctx.project_root.is_dir()
    shutil.rmtree(g_ctx.project_root)

    assert passthrough_compose(g_ctx, ["run", "--rm", "-e", "A=1", "dev", "df", "-h"]) == 0
    assert g_ctx.project_root.is_dir()

    # Guard against accidental Dockit target flags or -p/--project-name after `compose`
    for bad_compose_args in (
        ["-p", "ubuntu", "down"],
        ["--project-name=ubuntu", "ps"],
        ["-g", "ps"],
        ["--profile-dir", "./p", "up"],
    ):
        with pytest.raises(DockitError, match="before `compose`"):
            passthrough_compose(ctx, bad_compose_args)

    seen.clear()
    assert status_environment(ctx) == 0
    assert stop_environment(ctx) == 0
    assert down_environment(ctx) == 0
    assert seen == [[*base, "ps", "--all"], [*base, "stop"], [*base, "down"]]

    assert is_compose_help_only([]) is True
    assert is_compose_help_only(["-h"]) is True
    assert is_compose_help_only(["--help"]) is True
    assert is_compose_help_only(["--help", "up"]) is False

    seen.clear()
    assert passthrough_compose(None, []) == 0
    assert passthrough_compose(None, ["--help"]) == 0
    assert seen == [["docker", "compose", "--help"], ["docker", "compose", "--help"]]

    with pytest.raises(DockitError):
        passthrough_compose(None, ["ps"])


def test_list_global_environments_four_quadrants_local_profile_and_orphans(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws_def = _make_ctx(tmp_path, scope="workspace", instance_name="default", project_dirname="app")
    ws_py = _make_ctx(tmp_path, scope="workspace", instance_name="py311", project_dirname="app")
    ws_glob_dir = _make_ctx(
        tmp_path,
        scope="workspace",
        instance_name="default",
        project_dirname="global",
    )
    g_def = _make_ctx(tmp_path, scope="global", instance_name="default")
    g_def.project_root.mkdir(parents=True, exist_ok=True)
    g_exp = _make_ctx(
        tmp_path,
        profile_id="tools/very-long-profile-leaf-name",
        scope="global",
        instance_name="exp-one",
    )
    g_exp.project_root.mkdir(parents=True, exist_ok=True)

    # Uncommitted --profile-dir environment must NOT be marked orphan when directory exists!
    local_prof_dir = scaffold_profile("ai/claude", repo_root=tmp_path / "uncommitted-repo")
    from dockit.profiles import load_local_profile_dir

    local_prof = load_local_profile_dir(local_prof_dir)
    local_ctx = build_runtime_context(
        local_prof,
        project_root=ws_def.project_root,
        caller_cwd=ws_def.project_root,
        data_dir=tmp_path / "data",
        config_dir=tmp_path / "config",
        scope="workspace",
        instance_name="trial",
        base_env={"PATH": "/usr/bin"},
        host_os="linux",
        host_arch="amd64",
    )

    quadrants = [ws_def, ws_py, ws_glob_dir, g_def, g_exp, local_ctx]
    ls_payload = json.dumps(
        [
            {"Name": "other-proj", "Status": "running(1)", "ConfigFiles": "/tmp/x.yaml"},
            {
                "Name": "dockit-orphan-999999999999",
                "Status": "exited(1)",
                "ConfigFiles": "/nonexistent/profiles/old/compose.yaml",
            },
            *[
                {
                    "Name": item.project_name,
                    "Status": "running(1)",
                    "ConfigFiles": str(item.profile.compose_file),
                }
                for item in quadrants
            ],
        ]
    )
    ps_lines = [f"cid_{idx}\t{item.project_name}" for idx, item in enumerate(quadrants, 1)]
    ps_lines.append("cid_orph\tdockit-orphan-999999999999")
    inspect_payload = json.dumps(
        [
            *[
                {
                    "Config": {
                        "WorkingDir": item.profile.workdir + "/",
                        "Labels": {
                            "com.docker.compose.project": item.project_name,
                            "com.docker.compose.service": item.profile.service,
                        },
                    },
                    "Mounts": [
                        {
                            "Type": "bind",
                            "Source": str(item.project_root),
                            "Destination": item.profile.workdir,
                        },
                        {
                            "Type": "bind",
                            "Source": "/opt/work/.ssh",
                            "Destination": "/home/dev/.ssh",
                        },
                    ],
                }
                for item in quadrants
            ],
            {
                "Config": {
                    "WorkingDir": "/workspace",
                    "Labels": {"com.docker.compose.project": "dockit-orphan-999999999999"},
                },
                "Mounts": [
                    {
                        "Type": "bind",
                        "Source": str(tmp_path / "deleted-ws"),
                        "Destination": "/workspace",
                    }
                ],
            },
        ]
    )

    def fake_run_capture(args, env=None):
        if args[:3] == ["docker", "compose", "ls"]:
            return subprocess.CompletedProcess(args, 0, stdout=ls_payload, stderr="")
        if args[:2] == ["docker", "ps"]:
            return subprocess.CompletedProcess(args, 0, stdout="\n".join(ps_lines), stderr="")
        return subprocess.CompletedProcess(args, 0, stdout=inspect_payload, stderr="")

    monkeypatch.setattr("dockit.compose.run_capture", fake_run_capture)
    symlink_data_dir = tmp_path / "data-link"
    symlink_data_dir.symlink_to(tmp_path / "data")
    items = list_global_environments(
        [ws_def.profile, g_exp.profile],
        data_dir=symlink_data_dir,
    )
    by_name = {item["Name"]: item for item in items}

    assert by_name[ws_def.project_name]["Scope"] == "workspace (default)"
    assert by_name[ws_py.project_name]["Scope"] == "workspace (py311)"
    assert by_name[ws_glob_dir.project_name]["Scope"] == "workspace (default)"
    assert by_name[g_def.project_name]["Scope"] == "global (default)"
    assert by_name[g_exp.project_name]["Scope"] == "global (exp-one)"

    # `--profile-dir` trial container is resolved accurately and NOT marked as orphan!
    assert by_name[local_ctx.project_name]["Profile"] == "local-dir:ai/claude"
    assert by_name[local_ctx.project_name]["Scope"] == "workspace (trial)"
    assert by_name[local_ctx.project_name]["IsOrphan"] is False

    # Missing profile + missing workspace is marked as orphan
    assert by_name["dockit-orphan-999999999999"]["IsOrphan"] is True
    assert set(by_name["dockit-orphan-999999999999"]["Issues"]) == {
        "workspace missing",
        "profile unavailable",
    }


def test_auxiliary_service_not_misreported_and_global_stop_down(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _make_ctx(tmp_path)
    ls_payload = json.dumps(
        [
            {
                "Name": "dockit-aux-111111111111",
                "Status": "running(1)",
                "ConfigFiles": str(ctx.profile.compose_file),
            }
        ]
    )
    inspect_payload = json.dumps(
        [
            {
                "Config": {
                    "WorkingDir": "/var/lib/db",
                    "Labels": {
                        "com.docker.compose.project": "dockit-aux-111111111111",
                        "com.docker.compose.service": "db",
                    },
                },
                "Mounts": [
                    {
                        "Type": "bind",
                        "Source": "/opt/work/db-data",
                        "Destination": "/var/lib/db",
                    }
                ],
            }
        ]
    )

    def fake_capture(args, env=None):
        if args[:3] == ["docker", "compose", "ls"]:
            return subprocess.CompletedProcess(args, 0, stdout=ls_payload, stderr="")
        if args[:2] == ["docker", "ps"]:
            return subprocess.CompletedProcess(
                args, 0, stdout="c1\tdockit-aux-111111111111\n", stderr=""
            )
        return subprocess.CompletedProcess(args, 0, stdout=inspect_payload, stderr="")

    monkeypatch.setattr("dockit.compose.run_capture", fake_capture)
    items = list_global_environments([ctx.profile], data_dir=tmp_path / "data")
    assert items[0]["Workspace"] == "-"
    assert items[0]["IsOrphan"] is False

    seen: list[list[str]] = []
    monkeypatch.setattr(
        "dockit.compose.run_process",
        lambda args, *, cwd=None, env=None, stdout_to_stderr=False: seen.append(list(args)) or 0,
    )
    assert stop_projects(["dockit-aux-111111111111"]) == 0
    assert down_projects(["dockit-aux-111111111111"]) == 0
    assert seen == [
        ["docker", "compose", "-p", "dockit-aux-111111111111", "stop"],
        ["docker", "compose", "-p", "dockit-aux-111111111111", "down"],
    ]
    with pytest.raises(DockitError):
        stop_projects(["other-proj"])
