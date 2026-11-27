"""Tests for interactive detection, fzf/Click selectors, and shell completion."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import rich_click as click

from conftest import commit_all, write_profile_files
from dockit.cli import DockitBashComplete, cli
from dockit.environment import make_instance_key
from dockit.errors import DockitError, SelectionCancelledError
from dockit.profiles import Profile, scaffold_profile
from dockit.repositories import add_repo, update_repo
from dockit.selector import (
    complete_instance_name,
    complete_profile_id,
    complete_project_name,
    complete_repo_name,
    format_profile_summary,
    is_interactive,
    resolve_target_profile,
    select_profile,
    select_with_click,
    select_with_fzf,
)


def _make_profile(
    repo_name: str,
    profile_id: str,
    description: str = "Desc",
    *,
    version: str | None = None,
    platforms: tuple[str, ...] | None = None,
) -> Profile:
    base = Path("/opt/work/repos") / repo_name / "profiles" / profile_id
    return Profile(
        repo_name=repo_name,
        repo_key=f"repos/local/{repo_name}/main",
        repo_source=f"/opt/work/{repo_name}",
        repo_branch="main",
        id=profile_id,
        description=description,
        compose_file=base / "compose.yaml",
        compose_relpath="compose.yaml",
        service="dev",
        shell=("/bin/bash", "-l"),
        workdir="/workspace",
        path=base,
        version=version,
        platforms=platforms,
    )


def test_is_interactive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    assert is_interactive() is True

    monkeypatch.setattr("sys.stdout.isatty", lambda: False)
    assert is_interactive() is False

    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    assert is_interactive() is False


def test_select_with_fzf_includes_descriptions_and_parses_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p1 = _make_profile(
        "personal",
        "general/ubuntu",
        "Ubuntu env",
        version="1.0",
        platforms=("linux/amd64",),
    )
    p2 = _make_profile("team", "general/ubuntu", "Team Ubuntu")
    assert format_profile_summary(p1) == "Ubuntu env [1.0; linux/amd64]"

    recorded: dict[str, object] = {}

    def fake_run(argv, **kwargs):
        recorded["argv"] = argv
        recorded["kwargs"] = kwargs
        return subprocess.CompletedProcess(
            argv,
            0,
            stdout="team:general/ubuntu\tTeam Ubuntu\r\n",
            stderr=None,
        )

    monkeypatch.setattr("dockit.selector.subprocess.run", fake_run)
    chosen = select_with_fzf([p1, p2], fzf_bin="/usr/bin/fzf", prompt="Pick> ")

    assert chosen == p2
    argv = recorded["argv"]
    assert isinstance(argv, list)
    assert "--no-multi" in argv
    assert "--delimiter=\t" in argv
    assert "Pick> " in argv
    kwargs = recorded["kwargs"]
    assert isinstance(kwargs, dict)
    assert kwargs["input"] == (
        "personal:general/ubuntu\tUbuntu env [1.0; linux/amd64]\n"
        "team:general/ubuntu\tTeam Ubuntu\n"
    )
    assert kwargs["stdout"] == subprocess.PIPE
    assert kwargs["stderr"] is None


@pytest.mark.parametrize("exit_code", [1, 130])
def test_select_with_fzf_cancelled(monkeypatch: pytest.MonkeyPatch, exit_code: int) -> None:
    p1 = _make_profile("personal", "general/ubuntu")
    monkeypatch.setattr(
        "dockit.selector.subprocess.run",
        lambda argv, **kwargs: subprocess.CompletedProcess(argv, exit_code, stdout="", stderr=None),
    )
    with pytest.raises(SelectionCancelledError):
        select_with_fzf([p1], fzf_bin="fzf")


def test_select_with_fzf_error_and_unexpected_output(monkeypatch: pytest.MonkeyPatch) -> None:
    p1 = _make_profile("personal", "general/ubuntu")

    monkeypatch.setattr(
        "dockit.selector.subprocess.run",
        lambda argv, **kwargs: subprocess.CompletedProcess(argv, 2, stdout="", stderr=None),
    )
    with pytest.raises(DockitError, match="status code 2"):
        select_with_fzf([p1], fzf_bin="fzf")

    for bad_out in ("unknown:profile\tDesc\n", ""):
        monkeypatch.setattr(
            "dockit.selector.subprocess.run",
            lambda argv, _out=bad_out, **kwargs: subprocess.CompletedProcess(
                argv, 0, stdout=_out, stderr=None
            ),
        )
        with pytest.raises(DockitError, match="Unexpected fzf output"):
            select_with_fzf([p1], fzf_bin="fzf")


def test_select_with_click_success_and_cancel(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    p1 = _make_profile("personal", "general/ubuntu", "Ubuntu env", platforms=("linux/amd64",))
    p2 = _make_profile("personal", "android/aosp15", "AOSP env")

    monkeypatch.setattr("dockit.selector.click.prompt", lambda *args, **kwargs: 2)
    chosen = select_with_click([p1, p2])
    assert chosen == p2
    captured = capsys.readouterr()
    assert "1. personal:general/ubuntu  Ubuntu env [linux/amd64]" in captured.err
    assert "2. personal:android/aosp15  AOSP env" in captured.err

    for exc_type in (click.Abort, EOFError, KeyboardInterrupt):

        def raise_exc(*_args, _exc=exc_type, **_kwargs):
            raise _exc()

        monkeypatch.setattr("dockit.selector.click.prompt", raise_exc)
        with pytest.raises(SelectionCancelledError):
            select_with_click([p1, p2])


def test_select_profile_dispatch_and_non_interactive(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(DockitError, match="dockit repo add"):
        select_profile([], interactive=True)

    p1 = _make_profile("personal", "general/ubuntu")
    p2 = _make_profile("team", "general/ubuntu")

    with pytest.raises(DockitError, match="personal:general/ubuntu") as exc_info:
        select_profile([p1, p2], interactive=False)
    assert "team:general/ubuntu" in str(exc_info.value)

    monkeypatch.setattr("dockit.selector.shutil.which", lambda name: "/usr/bin/fzf")
    monkeypatch.setattr("dockit.selector.select_with_fzf", lambda cands, **kw: cands[1])
    assert select_profile([p1, p2], interactive=True) == p2

    monkeypatch.setattr("dockit.selector.shutil.which", lambda name: None)
    monkeypatch.setattr("dockit.selector.select_with_click", lambda cands: cands[0])
    assert select_profile([p1, p2], interactive=True) == p1


def test_resolve_target_profile_priorities_and_untargeted(monkeypatch: pytest.MonkeyPatch) -> None:
    p_personal = _make_profile("personal", "general/ubuntu")
    p_team = _make_profile("team", "general/ubuntu")
    p_aosp = _make_profile("personal", "android/aosp15")
    candidates = [p_personal, p_team, p_aosp]

    assert (
        resolve_target_profile(
            candidates,
            cli_profile="aosp15",
            env_profile="team:general/ubuntu",
            bound_profile="personal:general/ubuntu",
            allow_untargeted_interactive=False,
            interactive=False,
        )
        == p_aosp
    )

    for bad_cli in ("", "missing"):
        with pytest.raises(DockitError):
            resolve_target_profile(
                candidates,
                cli_profile=bad_cli,
                env_profile="aosp15",
                bound_profile="personal:general/ubuntu",
                allow_untargeted_interactive=True,
                interactive=True,
            )

    with pytest.raises(DockitError, match="DOCKIT_PROFILE"):
        resolve_target_profile(
            candidates,
            cli_profile=None,
            env_profile="   ",
            bound_profile="personal:general/ubuntu",
            allow_untargeted_interactive=True,
            interactive=True,
        )

    assert (
        resolve_target_profile(
            candidates,
            cli_profile=None,
            env_profile="",
            bound_profile="personal:general/ubuntu",
            allow_untargeted_interactive=False,
            interactive=False,
        )
        == p_personal
    )

    # Global mode ignores bound_profile and opens interactive picker over all profiles.
    monkeypatch.setattr("dockit.selector.select_profile", lambda cands, **kw: cands[0])
    assert (
        resolve_target_profile(
            candidates,
            cli_profile=None,
            env_profile=None,
            bound_profile="personal:android/aosp15",
            allow_untargeted_interactive=True,
            interactive=True,
            global_mode=True,
        )
        == p_personal
    )

    with pytest.raises(DockitError, match="Ambiguous") as amb_exc:
        resolve_target_profile(
            candidates,
            cli_profile="ubuntu",
            env_profile=None,
            bound_profile=None,
            allow_untargeted_interactive=False,
            interactive=False,
        )
    assert "personal:general/ubuntu" in str(amb_exc.value)
    assert "team:general/ubuntu" in str(amb_exc.value)

    monkeypatch.setattr("dockit.selector.select_profile", lambda cands, **kw: cands[1])
    assert (
        resolve_target_profile(
            candidates,
            cli_profile=None,
            env_profile="ubuntu",
            bound_profile=None,
            allow_untargeted_interactive=False,
            interactive=True,
        )
        == p_team
    )

    with pytest.raises(DockitError, match="dockit init --profile"):
        resolve_target_profile(
            candidates,
            cli_profile=None,
            env_profile=None,
            bound_profile="old:general/ubuntu",
            allow_untargeted_interactive=True,
            interactive=True,
        )

    with pytest.raises(DockitError, match="target profile is required"):
        resolve_target_profile(
            [p_personal],
            cli_profile=None,
            env_profile=None,
            bound_profile=None,
            allow_untargeted_interactive=False,
            interactive=True,
        )


def test_complete_repo_profile_instance_project_and_bash_colons(
    tmp_path: Path,
    sample_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_dir = tmp_path / "data"
    monkeypatch.setenv("DOCKIT_DATA_DIR", str(data_dir))
    ctx = click.Context(click.Command("dockit"))
    param = click.Option(["-p", "--profile"])

    assert complete_repo_name(ctx, param, "") == []
    assert complete_profile_id(ctx, param, "") == []

    res = add_repo(str(sample_repo), data_dir=data_dir, caller_cwd=tmp_path, name="personal")
    by_id = {p.id: p for p in res.profiles}
    ubuntu_prof = by_id["general/ubuntu"]
    aosp_prof = by_id["android/aosp15"]

    assert [item.value for item in complete_repo_name(ctx, param, "per")] == ["personal"]
    assert [item.value for item in complete_profile_id(ctx, param, "")] == [
        "android/aosp15",
        "general/ubuntu",
    ]
    assert [item.value for item in complete_profile_id(ctx, param, "ubu")] == ["ubuntu"]
    assert [item.value for item in complete_profile_id(ctx, param, "personal:general/")] == [
        "personal:general/ubuntu"
    ]

    write_profile_files(sample_repo, "android/qualcomm/sm8250", description=r"Line1\nLine2")
    commit_all(sample_repo, "Add sm8250")
    update_repo(data_dir, "personal")
    mid_items = complete_profile_id(ctx, param, "qual")
    assert [item.value for item in mid_items] == ["qualcomm/sm8250"]
    assert "\n" not in mid_items[0].help

    # Bash COMP_WORDBREAKS ':' split simulation
    monkeypatch.setenv("COMP_WORDS", "dockit --profile personal :")
    monkeypatch.setenv("COMP_CWORD", "3")
    bash_comp = DockitBashComplete(cli, {}, "dockit", "_DOCKIT_COMPLETE")
    args1, inc1 = bash_comp.get_completion_args()
    assert (args1, inc1) == (["--profile"], "personal:")
    assert bash_comp.complete().splitlines() == [
        "plain,:android/aosp15",
        "plain,:android/qualcomm/sm8250",
        "plain,:general/ubuntu",
    ]

    monkeypatch.setenv("COMP_WORDS", "dockit --profile personal : gen")
    monkeypatch.setenv("COMP_CWORD", "4")
    args2, inc2 = bash_comp.get_completion_args()
    assert (args2, inc2) == (["--profile"], "personal:gen")
    assert bash_comp.complete().splitlines() == ["plain,general/ubuntu"]

    # Instance name completion (`-g` / `DOCKIT_GLOBAL` / `--profile-dir`)
    k_exp1 = make_instance_key(
        scope="global",
        repo_key=ubuntu_prof.repo_key,
        profile_id=ubuntu_prof.id,
        instance_name="exp1",
    )
    k_lab = make_instance_key(
        scope="global",
        repo_key=aosp_prof.repo_key,
        profile_id=aosp_prof.id,
        instance_name="lab9",
    )
    local_prof_dir = scaffold_profile("ai/claude", repo_root=tmp_path / "local-repo")
    from dockit.profiles import load_local_profile_dir

    local_prof = load_local_profile_dir(local_prof_dir)
    k_local = make_instance_key(
        scope="global",
        repo_key=local_prof.repo_key,
        profile_id=local_prof.id,
        instance_name="local1",
    )
    for key in (k_exp1, k_lab, k_local):
        (data_dir / "workspaces" / key).mkdir(parents=True)

    root_ctx = click.Context(cli, info_name="dockit")
    inst_param = click.Option(["-n", "--name"])
    assert [i.value for i in complete_instance_name(root_ctx, inst_param, "")] == ["default"]

    root_ctx.params = {"global_mode": True}
    assert [i.value for i in complete_instance_name(root_ctx, inst_param, "")] == [
        "default",
        "exp1",
        "lab9",
    ]
    root_ctx.params = {"global_mode": True, "profile_id": "ubuntu"}
    assert [i.value for i in complete_instance_name(root_ctx, inst_param, "")] == [
        "default",
        "exp1",
    ]
    root_ctx.params = {"global_mode": True, "profile_dir": str(local_prof_dir)}
    assert [i.value for i in complete_instance_name(root_ctx, inst_param, "")] == [
        "default",
        "local1",
    ]

    # Project name completion suppresses already-selected names and mutually exclusive flags.
    monkeypatch.setattr(
        "dockit.selector.run_capture",
        lambda args, *, cwd=None, env=None: subprocess.CompletedProcess(
            args,
            0,
            stdout='[{"Name":"dockit-app-111111111111","Status":"running(1)"},'
            '{"Name":"dockit-app-222222222222","Status":"exited(1)"},'
            '{"Name":"other","Status":"running(1)"}]',
            stderr="",
        ),
    )
    names_param = click.Argument(["names"], nargs=-1)
    proj_ctx = click.Context(click.Command("stop"))
    assert [item.value for item in complete_project_name(proj_ctx, names_param, "dockit-")] == [
        "dockit-app-111111111111",
        "dockit-app-222222222222",
    ]
    proj_ctx.params = {"names": ("dockit-app-111111111111",)}
    assert [item.value for item in complete_project_name(proj_ctx, names_param, "")] == [
        "dockit-app-222222222222"
    ]
    proj_ctx.params = {"names": ("dockit-app-111111111111", "dockit-app-222222222222")}
    assert complete_project_name(proj_ctx, names_param, "") == []

    # Verify via actual Click shell completion driver (`dockit stop <already-selected> <tab>`).
    monkeypatch.setenv("COMP_WORDS", "dockit stop dockit-app-111111111111 ")
    monkeypatch.setenv("COMP_CWORD", "3")
    assert bash_comp.complete().splitlines() == ["plain,dockit-app-222222222222"]

    proj_ctx.params = {"global_mode": True}
    assert complete_project_name(proj_ctx, names_param, "dockit-") == []
