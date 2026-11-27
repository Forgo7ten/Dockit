"""End-to-end CLI tests using CliRunner, temporary local Git repos, and mocked Docker."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from click.shell_completion import ShellComplete
from click.testing import CliRunner

from conftest import commit_all, init_git_repo, write_profile_files
from dockit import __version__
from dockit.cli import cli, main
from dockit.config import load_config


@pytest.fixture
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    data_dir = tmp_path / "dock-data"
    config_dir = tmp_path / "dock-config"
    workspace = tmp_path / "work" / "my-app"
    workspace.mkdir(parents=True)
    monkeypatch.setenv("DOCKIT_DATA_DIR", str(data_dir))
    monkeypatch.setenv("DOCKIT_CONFIG_DIR", str(config_dir))
    monkeypatch.delenv("DOCKIT_PROFILE", raising=False)
    monkeypatch.delenv("DOCKIT_PROJECT_DIR", raising=False)
    monkeypatch.delenv("DOCKIT_PROJECT_NAME", raising=False)
    monkeypatch.delenv("DOCKIT_GLOBAL", raising=False)
    monkeypatch.delenv("DOCKIT_INSTANCE_NAME", raising=False)
    monkeypatch.chdir(workspace)
    return {
        "data_dir": data_dir,
        "config_dir": config_dir,
        "workspace": workspace,
    }


def test_version_and_help_have_no_side_effects(isolated_env: dict[str, Path]) -> None:
    runner = CliRunner()
    res_ver = runner.invoke(cli, ["--version"])
    assert res_ver.exit_code == 0
    assert __version__ in res_ver.stdout

    res_help = runner.invoke(cli, ["--help"])
    assert res_help.exit_code == 0
    for cmd_name in ("shell", "exec", "workspace", "bindings", "ps", "repo", "profile"):
        assert cmd_name in res_help.stdout

    assert not isolated_env["data_dir"].exists()
    assert not isolated_env["config_dir"].exists()


def test_repo_lifecycle_and_profile_commands(
    isolated_env: dict[str, Path],
    sample_repo: Path,
) -> None:
    runner = CliRunner()

    res_preview = runner.invoke(cli, ["repo", "add", str(sample_repo), "--list"])
    assert res_preview.exit_code == 0
    assert "2 profiles available. Not installed." in res_preview.stdout
    assert "[1.0.0]" in res_preview.stdout
    assert not (isolated_env["data_dir"] / "repos.json").exists()

    res_add = runner.invoke(cli, ["repo", "add", str(sample_repo), "--name", "personal"])
    assert res_add.exit_code == 0
    assert "Installed repository 'personal'" in res_add.stdout

    res_list = runner.invoke(cli, ["repo", "list"], env={"COLUMNS": "80"})
    assert res_list.exit_code == 0
    assert "personal" in res_list.stdout
    assert "…" not in res_list.stdout

    res_paths = runner.invoke(cli, ["repo", "ls", "--path"])
    assert res_paths.exit_code == 0
    assert Path(res_paths.stdout.strip()).is_dir()

    assert runner.invoke(cli, ["repo", "check"]).exit_code == 0

    write_profile_files(sample_repo, "ai/claude", description="Claude env")
    write_profile_files(sample_repo, "general/ubuntu", description="Ubuntu dev v2")
    (sample_repo / "common" / "setup.sh").write_text("#!/bin/sh\necho v2\n", encoding="utf-8")
    commit_all(sample_repo, "Add claude and update ubuntu")

    res_check2 = runner.invoke(cli, ["repo", "check", "personal"])
    assert res_check2.exit_code == 0
    assert "Update available" in res_check2.stdout

    assert runner.invoke(cli, ["repo", "update"]).exit_code == 1

    res_upd = runner.invoke(cli, ["repo", "update", "personal"])
    assert res_upd.exit_code == 0
    assert "+ ai/claude" in res_upd.stdout
    assert "~ general/ubuntu" in res_upd.stdout
    assert "common/setup.sh" in res_upd.stdout

    res_prof_ls = runner.invoke(
        cli,
        ["profile", "ls", "--repo", "personal"],
        env={"COLUMNS": "80"},
    )
    assert res_prof_ls.exit_code == 0
    assert "personal:ai/claude" in res_prof_ls.stdout
    assert "…" not in res_prof_ls.stdout

    res_prof_show = runner.invoke(cli, ["profile", "show", "claude"])
    assert res_prof_show.exit_code == 0
    assert "Full ID: personal:ai/claude" in res_prof_show.stdout

    # Conflicting root -p and init -p fails explicitly; identical values succeed.
    res_init_conflict = runner.invoke(cli, ["-p", "aosp15", "init", "-p", "ubuntu"])
    assert res_init_conflict.exit_code == 1
    assert "Conflicting" in res_init_conflict.stderr
    assert runner.invoke(cli, ["-p", "ubuntu", "init", "-p", "ubuntu"]).exit_code == 0

    res_rm = runner.invoke(cli, ["repo", "rm", "personal"])
    assert res_rm.exit_code == 0

    empty_repo = init_git_repo(isolated_env["workspace"].parent / "empty-tmpl")
    (empty_repo / "profiles" / ".gitkeep").parent.mkdir(parents=True, exist_ok=True)
    (empty_repo / "profiles" / ".gitkeep").write_text("", encoding="utf-8")
    commit_all(empty_repo, "Empty template")
    res_readd = runner.invoke(cli, ["repo", "add", str(empty_repo), "--name", "personal"])
    assert res_readd.exit_code == 0
    assert "empty template with 0 profiles" in res_readd.stdout


def test_init_bindings_exec_platform_warning_and_shell_flows(
    isolated_env: dict[str, Path],
    sample_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = CliRunner()
    write_profile_files(
        sample_repo,
        "arm/cross",
        description="ARM64 only image",
        platforms=["linux/arm64"],
    )
    commit_all(sample_repo, "Add arm64 profile")
    res_add = runner.invoke(cli, ["repo", "add", str(sample_repo), "--name", "personal"])
    assert res_add.exit_code == 0

    workspace = isolated_env["workspace"]
    subdir = workspace / "services" / "api"
    subdir.mkdir(parents=True)
    temp_ws = isolated_env["workspace"].parent / "gone-ws"
    temp_ws.mkdir(parents=True)

    assert runner.invoke(cli, ["init", "--profile", "ubuntu"]).exit_code == 0
    assert (
        runner.invoke(cli, ["init", "--project-dir", str(temp_ws), "--profile", "aosp15"]).exit_code
        == 0
    )
    temp_ws.rmdir()

    res_bindings = runner.invoke(cli, ["bindings"])
    assert res_bindings.exit_code == 0
    assert "directory missing" in res_bindings.stdout
    assert "OK" in res_bindings.stdout

    res_prune = runner.invoke(cli, ["bindings", "--prune"])
    assert res_prune.exit_code == 0
    assert "Pruned 1 binding(s)." in res_prune.stdout
    assert list(load_config(isolated_env["config_dir"]).projects) == [str(workspace.resolve())]

    assert runner.invoke(cli, ["init", "--profile", "arm/cross", "--force"]).exit_code == 0

    monkeypatch.chdir(subdir)
    monkeypatch.setattr("dockit.commands.environment.get_host_arch", lambda: "amd64")
    monkeypatch.setattr("dockit.environment.get_host_arch", lambda _m=None: "amd64")
    docker_calls: list[tuple[list[str], dict[str, str]]] = []

    monkeypatch.setattr(
        "dockit.compose.run_process",
        lambda args, *, cwd=None, env=None, stdout_to_stderr=False: (
            docker_calls.append((list(args), dict(env or {}))) or 0
        ),
    )

    # Default shell entry from subdir -> workspace + default
    res_default = runner.invoke(cli, [])
    assert res_default.exit_code == 0
    assert "linux/arm64" in res_default.stderr
    w_idx = docker_calls[1][0].index("-w")
    assert docker_calls[1][0][w_idx + 1] == "/workspace/services/api"
    assert docker_calls[0][1]["DOCKIT_SCOPE"] == "workspace"
    assert docker_calls[0][1]["DOCKIT_INSTANCE_NAME"] == "default"

    # Unbind rejects -p/--profile, emits ancestor hint from subdir, and removes root binding
    assert runner.invoke(cli, ["-p", "ubuntu", "unbind"]).exit_code == 1
    res_sub_unbind = runner.invoke(cli, ["unbind"])
    assert res_sub_unbind.exit_code == 0
    assert "inherited from ancestor" in res_sub_unbind.stdout
    assert runner.invoke(cli, ["unbind", "--project-dir", str(workspace)]).exit_code == 0
    assert load_config(isolated_env["config_dir"]).projects == {}


def test_orthogonal_four_quadrants_exec_short_clusters_and_workspace_filters(
    isolated_env: dict[str, Path],
    sample_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = CliRunner()
    res_add = runner.invoke(cli, ["repo", "add", str(sample_repo), "--name", "personal"])
    assert res_add.exit_code == 0

    dir_a = isolated_env["workspace"]
    dir_b = isolated_env["workspace"].parent / "other-project"
    dir_b.mkdir(parents=True)

    assert runner.invoke(cli, ["init", "-p", "aosp15"]).exit_code == 0

    docker_calls: list[tuple[list[str], dict[str, str]]] = []
    monkeypatch.setattr(
        "dockit.compose.run_process",
        lambda args, *, cwd=None, env=None, stdout_to_stderr=False: (
            docker_calls.append((list(args), dict(env or {}))) or 0
        ),
    )

    # Quadrant 1: Workspace default
    assert runner.invoke(cli, []).exit_code == 0
    ws_def_proj = docker_calls[0][1]["DOCKIT_PROJECT_NAME"]
    assert ws_def_proj.startswith("dockit-aosp15-my-app-default-")

    # Quadrant 2: Workspace named (`dockit -n clean2`)
    docker_calls.clear()
    assert runner.invoke(cli, ["-n", "clean2"]).exit_code == 0
    ws_named_proj = docker_calls[0][1]["DOCKIT_PROJECT_NAME"]
    assert ws_named_proj != ws_def_proj
    assert ws_named_proj.startswith("dockit-aosp15-my-app-clean2-")

    # Quadrant 3: Global default (`-g`) + POSIX short option clusters in `exec` (`-gp`, `-gu`, `-e`)
    docker_calls.clear()
    assert runner.invoke(cli, ["-g", "-p", "ubuntu"]).exit_code == 0
    g_def_proj = docker_calls[0][1]["DOCKIT_PROJECT_NAME"]
    g_def_ws = docker_calls[0][1]["DOCKIT_PROJECT_DIR"]

    docker_calls.clear()
    monkeypatch.chdir(dir_b)
    assert (
        runner.invoke(cli, ["exec", "-gp", "ubuntu", "-uroot", "-eFOO=1", "--", "id"]).exit_code
        == 0
    )
    assert docker_calls[0][1]["DOCKIT_PROJECT_NAME"] == g_def_proj
    assert docker_calls[0][1]["DOCKIT_PROJECT_DIR"] == g_def_ws
    assert "-u" in docker_calls[1][0] and "root" in docker_calls[1][0]
    assert "-e" in docker_calls[1][0] and "FOO=1" in docker_calls[1][0]

    # Quadrant 4: Global named (`-gn exp1`) + `workspace` filters
    res_ws_no_ensure = runner.invoke(cli, ["workspace", "-gn", "exp1", "-p", "ubuntu"])
    assert res_ws_no_ensure.exit_code == 0
    g_exp1_ws = Path(res_ws_no_ensure.stdout.strip())
    assert not g_exp1_ws.exists()

    res_ens = runner.invoke(cli, ["workspace", "-gn", "exp1", "-p", "ubuntu", "--ensure"])
    assert res_ens.exit_code == 0
    assert g_exp1_ws.is_dir()

    # Running inside managed workspace without `-g` errors immediately before interactive picker
    monkeypatch.chdir(g_exp1_ws)
    monkeypatch.setattr("dockit.commands.environment.is_interactive", lambda: True)
    res_inside_managed = runner.invoke(cli, [])
    assert res_inside_managed.exit_code == 1
    assert "managed global workspaces" in res_inside_managed.stderr
    monkeypatch.chdir(dir_b)

    res_ws_filtered = runner.invoke(
        cli, ["workspace", "--list", "-p", "ubuntu", "-n", "exp1"], env={"COLUMNS": "80"}
    )
    assert res_ws_filtered.exit_code == 0
    assert "exp1" in res_ws_filtered.stdout
    assert "default" not in res_ws_filtered.stdout

    # Conflicts & boundary checks
    assert runner.invoke(cli, ["-g", "--project-dir", str(dir_a), "-p", "ubuntu"]).exit_code == 1
    assert runner.invoke(cli, ["exec", "-p", "ubuntu", "-p", "aosp15", "id"]).exit_code == 1
    assert runner.invoke(cli, ["-p", "ubuntu", "compose", "-p", "other", "down"]).exit_code == 1

    comp = ShellComplete(cli, {}, "dockit", "_DOCKIT_COMPLETE")
    inst_items = [i.value for i in comp.get_completions(["-g", "-p", "ubuntu", "-n"], "")]
    assert "default" in inst_items and "exp1" in inst_items


def test_new_validate_batch_stop_down_and_exit_codes(
    isolated_env: dict[str, Path],
    sample_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = CliRunner()
    assert main(["--version"]) == 0
    assert main(["init"]) == 1
    assert main(["--no-such-option"]) == 2
    assert main(["repo", "add", str(sample_repo), "--name", "personal"]) == 0

    # `profile new`, local repo `profile validate <id>` (must prefer local over installed!),
    # category dir validation, and `--profile-dir` + `--env-file`.
    local_repo = isolated_env["workspace"].parent / "dev-profiles"
    assert main(["profile", "new", "general/ubuntu", "--repo-dir", str(local_repo)]) == 0
    created_prof = local_repo / "profiles" / "general" / "ubuntu"
    (created_prof / "Dockerfile").write_text("FROM ubuntu:22.04\nVOLUME /bad\n", encoding="utf-8")
    monkeypatch.chdir(local_repo)
    # Validates local broken `profiles/general/ubuntu` (exit 1), not installed stale copy!
    assert main(["profile", "validate", "general/ubuntu", "--offline"]) == 1
    (created_prof / "Dockerfile").write_text("FROM ubuntu:22.04\n", encoding="utf-8")
    assert main(["profile", "validate", "general/ubuntu", "--offline"]) == 0
    assert main(["profile", "validate", "./profiles/general", "--offline"]) == 0
    monkeypatch.chdir(isolated_env["workspace"])

    env_file = isolated_env["workspace"] / "dev.env"
    env_file.write_text("API_KEY=test\n", encoding="utf-8")
    docker_calls: list[list[str]] = []
    monkeypatch.setattr(
        "dockit.compose.run_process",
        lambda args, *, cwd=None, env=None, stdout_to_stderr=False: (
            docker_calls.append(list(args)) or 0
        ),
    )
    assert (
        main(
            [
                "--profile-dir",
                str(created_prof),
                "--env-file",
                "./dev.env",
                "shell",
                "-g",
                "-n",
                "trial1",
                "-e",
                "X=1",
                "-u",
                "0",
            ]
        )
        == 0
    )
    assert "--env-file" in docker_calls[0]
    assert str(env_file.resolve()) in docker_calls[0]

    # Batch `stop` / `down` mutual exclusion with `-g` / `-n` / `-p`
    assert main(["stop", "-g", "--all"]) == 1
    assert main(["down", "-g", "--all", "--yes"]) == 1
    assert main(["down", "-n", "exp1", "--orphans", "--yes"]) == 1
    res_bad_name = runner.invoke(cli, ["stop", "exp1"])
    assert res_bad_name.exit_code == 1
    assert "-n/--name" in res_bad_name.stderr

    ls_json = json.dumps(
        [
            {
                "Name": "dockit-orphan-999999999999",
                "Status": "exited(1)",
                "ConfigFiles": "/nonexistent/compose.yaml",
            }
        ]
    )
    monkeypatch.setattr(
        "dockit.compose.run_capture",
        lambda args, env=None: subprocess.CompletedProcess(
            args,
            0,
            stdout=ls_json if args[:3] == ["docker", "compose", "ls"] else "",
            stderr="",
        ),
    )
    docker_calls.clear()
    assert main(["stop", "dockit-orphan-999999999999"]) == 0
    monkeypatch.setattr("dockit.commands.environment.is_interactive", lambda: False)
    assert main(["down", "--orphans"]) == 1
    assert main(["down", "--orphans", "--yes"]) == 0
    assert docker_calls == [
        ["docker", "compose", "-p", "dockit-orphan-999999999999", "stop"],
        ["docker", "compose", "-p", "dockit-orphan-999999999999", "down"],
    ]

    # Doctor & selection cancel exit code 130
    monkeypatch.setattr(
        "dockit.commands.environment.run_capture",
        lambda args, *, cwd=None, env=None: subprocess.CompletedProcess(
            args, 0, stdout=f"{args[0]} 1.0", stderr=""
        ),
    )
    monkeypatch.setattr("dockit.commands.environment.shutil.which", lambda _: None)
    res_doc = runner.invoke(cli, ["doctor"])
    assert res_doc.exit_code == 0
    assert "fzf: not found" in res_doc.stdout

    monkeypatch.setattr("dockit.commands.environment.is_interactive", lambda: True)
    monkeypatch.setattr("dockit.selector.shutil.which", lambda _: None)

    def raise_eof(*_args, **_kwargs):
        raise EOFError()

    monkeypatch.setattr("dockit.selector.click.prompt", raise_eof)
    assert main(["-g"]) == 130


def test_workspace_prune_and_down_purge(
    isolated_env: dict[str, Path],
    sample_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dockit.environment import remove_managed_workspace
    from dockit.errors import DockitError

    runner = CliRunner()
    assert (
        runner.invoke(cli, ["repo", "add", str(sample_repo), "--name", "personal"]).exit_code == 0
    )

    data_dir = isolated_env["data_dir"]
    host_proj = isolated_env["workspace"]
    monkeypatch.chdir(host_proj)
    assert runner.invoke(cli, ["init", "-p", "ubuntu"]).exit_code == 0

    # Create two managed global workspaces: default (will stay active) and exp1 (unreferenced)
    ws_def = Path(
        runner.invoke(cli, ["workspace", "-g", "-p", "ubuntu", "--ensure"]).stdout.strip()
    )
    ws_exp = Path(
        runner.invoke(
            cli, ["workspace", "-g", "-n", "exp1", "-p", "ubuntu", "--ensure"]
        ).stdout.strip()
    )
    (ws_def / "keep.txt").write_text("keep", encoding="utf-8")
    (ws_exp / "stale.txt").write_text("stale", encoding="utf-8")
    assert ws_def.is_dir() and ws_exp.is_dir()

    # Safety guards on remove_managed_workspace
    with pytest.raises(DockitError, match="outside managed global workspaces"):
        remove_managed_workspace(host_proj, data_dir)
    with pytest.raises(DockitError, match="outside managed global workspaces"):
        remove_managed_workspace(data_dir / "workspaces", data_dir)
    nested = ws_def / "sub"
    nested.mkdir()
    with pytest.raises(DockitError, match="direct managed workspace"):
        remove_managed_workspace(nested, data_dir)

    # Flag conflict checks for workspace --prune
    assert runner.invoke(cli, ["workspace", "--prune", "--list"]).exit_code == 1
    assert runner.invoke(cli, ["workspace", "--prune", "--ensure"]).exit_code == 1
    assert runner.invoke(cli, ["workspace", "--list", "--yes"]).exit_code == 1

    # Mock Docker Compose ls: only default global container is active; exp1 has no container.
    active_proj = f"dockit-{ws_def.name}"
    ls_json = json.dumps(
        [
            {
                "Name": active_proj,
                "Status": "running(1)",
                "ConfigFiles": "",
            }
        ]
    )
    monkeypatch.setattr(
        "dockit.compose.run_capture",
        lambda args, *, cwd=None, env=None: subprocess.CompletedProcess(
            args,
            0,
            stdout=ls_json if args[:3] == ["docker", "compose", "ls"] else "",
            stderr="",
        ),
    )
    monkeypatch.setattr("dockit.commands.environment.is_interactive", lambda: False)

    # Non-interactive prune without --yes is rejected
    res_no_yes = runner.invoke(cli, ["workspace", "--prune"])
    assert res_no_yes.exit_code == 1
    assert "--yes" in res_no_yes.stderr
    assert ws_exp.is_dir()

    # Prune with --yes deletes only unreferenced exp1, preserving active default
    res_prune = runner.invoke(cli, ["workspace", "--prune", "--yes"])
    assert res_prune.exit_code == 0
    assert "Pruned 1 managed global workspace(s)." in res_prune.stdout
    assert not ws_exp.exists()
    assert ws_def.is_dir()

    # Second prune finds nothing left to remove
    res_prune_empty = runner.invoke(cli, ["workspace", "--prune", "--yes"])
    assert res_prune_empty.exit_code == 0
    assert "No unreferenced managed global workspaces to prune." in res_prune_empty.stdout

    # `dockit down --purge` in workspace mode must be refused and never touch host_proj
    res_ws_purge = runner.invoke(cli, ["down", "--purge", "--yes"])
    assert res_ws_purge.exit_code == 1
    assert "cannot be used in workspace mode" in res_ws_purge.stderr
    assert host_proj.is_dir()

    # `dockit down -g -p ubuntu --purge` requires --yes in non-interactive mode
    res_g_purge_no_yes = runner.invoke(cli, ["down", "-g", "-p", "ubuntu", "--purge"])
    assert res_g_purge_no_yes.exit_code == 1
    assert "--yes" in res_g_purge_no_yes.stderr
    assert ws_def.is_dir()

    # If compose down fails (rc=1), managed global workspace must NOT be deleted
    monkeypatch.setattr("dockit.compose.run_process", lambda args, **kw: 1)
    res_g_purge_fail = runner.invoke(cli, ["down", "-g", "-p", "ubuntu", "--purge", "--yes"])
    assert res_g_purge_fail.exit_code == 1
    assert ws_def.is_dir()

    # If compose down succeeds WITHOUT --purge, managed global workspace is preserved with a note
    monkeypatch.setattr("dockit.compose.run_process", lambda args, **kw: 0)
    res_g_down_keep = runner.invoke(cli, ["down", "-g", "-p", "ubuntu"])
    assert res_g_down_keep.exit_code == 0
    assert str(ws_def) in res_g_down_keep.stderr
    assert "dockit workspace --prune" in res_g_down_keep.stderr
    assert ws_def.is_dir()

    # If compose down succeeds WITH --purge, managed global workspace IS deleted
    res_g_purge_ok = runner.invoke(cli, ["down", "-g", "-p", "ubuntu", "--purge", "--yes"])
    assert res_g_purge_ok.exit_code == 0
    assert "Removed managed global workspace" in res_g_purge_ok.stdout
    assert not ws_def.exists()

    # Named / batch `dockit down <name> --purge --yes` removes global workspace but never host_proj
    ws_batch = Path(
        runner.invoke(
            cli, ["workspace", "-g", "-n", "exp2", "-p", "ubuntu", "--ensure"]
        ).stdout.strip()
    )
    batch_proj = f"dockit-{ws_batch.name}"
    ws_mode_proj = "dockit-ubuntu-hostproj-default-123456789abc"
    monkeypatch.setattr(
        "dockit.commands.environment.list_global_environments",
        lambda *_a, **_kw: [
            {
                "Name": batch_proj,
                "Profile": "personal:general/ubuntu",
                "Scope": "global (exp2)",
                "Workspace": str(ws_batch),
                "Status": "exited(1)",
                "Issues": [],
                "IsOrphan": False,
            },
            {
                "Name": ws_mode_proj,
                "Profile": "personal:general/ubuntu",
                "Scope": "workspace (default)",
                "Workspace": str(host_proj),
                "Status": "exited(1)",
                "Issues": [],
                "IsOrphan": False,
            },
        ],
    )
    res_batch_purge = runner.invoke(cli, ["down", "--all", "--purge", "--yes"])
    assert res_batch_purge.exit_code == 0
    assert not ws_batch.exists()
    assert host_proj.is_dir()
