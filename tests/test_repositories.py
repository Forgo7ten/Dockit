"""Unit and local-Git integration tests for dockit.repositories and process redaction."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from conftest import commit_all, git_run, init_git_repo, write_profile_files
from dockit.errors import DockitError
from dockit.process import redact_sensitive_text
from dockit.repositories import (
    RepoRecord,
    add_repo,
    check_repo,
    compute_repo_relpath,
    discover_all_profiles,
    list_repos,
    load_registry,
    normalize_source,
    preview_repo,
    remove_repo,
    save_registry,
    update_repo,
)


def test_redact_sensitive_text() -> None:
    assert (
        redact_sensitive_text("fatal: https://user:secret@example.com/org/repo.git failed")
        == "fatal: https://***@example.com/org/repo.git failed"
    )
    assert (
        redact_sensitive_text("https://ghp_token123@github.com/alice/repo.git")
        == "https://***@github.com/alice/repo.git"
    )
    assert (
        redact_sensitive_text("ssh://deploy:pw@git.example.com/repo.git")
        == "ssh://***@git.example.com/repo.git"
    )
    assert (
        redact_sensitive_text("git@github.com:alice/profiles.git")
        == "git@github.com:alice/profiles.git"
    )
    assert (
        redact_sensitive_text("https://github.com/org/@scope/pkg")
        == "https://github.com/org/@scope/pkg"
    )
    assert (
        redact_sensitive_text("https://user:p@ss@git.example.com/org/@scope/repo.git")
        == "https://***@git.example.com/org/@scope/repo.git"
    )
    assert (
        redact_sensitive_text("ssh://git@github.com:2222/org/@scope/repo.git")
        == "ssh://git@github.com:2222/org/@scope/repo.git"
    )
    assert (
        redact_sensitive_text("ssh://:secret@git.example.com/org/repo.git")
        == "ssh://***@git.example.com/org/repo.git"
    )


def test_normalize_source_precedence_and_equivalence(tmp_path: Path) -> None:
    # Existing local dir named "alice/profiles" takes precedence over GitHub shorthand.
    caller_cwd = tmp_path / "cwd"
    local_named = init_git_repo(caller_cwd / "alice" / "profiles")
    write_profile_files(local_named, "general/ubuntu")
    commit_all(local_named, "init")

    norm_local = normalize_source("alice/profiles", caller_cwd)
    assert norm_local.kind == "local"
    assert norm_local.local_path == local_named.resolve()
    assert norm_local.default_alias == "profiles"

    # Explicit non-existent local paths fail immediately without GitHub fallback.
    missing_paths = (
        "./missing-dir",
        "../missing",
        "~/missing",
        "/nonexistent/repo",
        r"D:\work\app",
        r"\\srv\share",
    )
    for missing in missing_paths:
        with pytest.raises(DockitError, match="does not exist"):
            normalize_source(missing, tmp_path)

    # GitHub shorthand and web URL rejection.
    gh_short = normalize_source("Alice/My-Profiles", tmp_path)
    assert gh_short.kind == "remote"
    assert gh_short.host_part == "github.com"
    assert gh_short.repo_segments == ("alice", "my-profiles")
    assert gh_short.default_alias == "my-profiles"

    with pytest.raises(DockitError, match="--branch"):
        normalize_source("https://github.com/alice/profiles/tree/main", tmp_path)
    with pytest.raises(DockitError, match="--branch"):
        normalize_source("https://github.com/alice/profiles/blob/main/README.md", tmp_path)

    # HTTPS and SSH URLs for same host/path resolve to identical relpath; credentials never stored.
    https_norm = normalize_source("https://user:token@github.com:443/Alice/Profiles.git", tmp_path)
    ssh_norm = normalize_source("git@github.com:alice/profiles.git", tmp_path)
    assert "token" not in https_norm.stored_source
    assert "token" not in https_norm.display_source
    assert compute_repo_relpath(https_norm, "feature/x") == (
        "repos/github.com/alice/profiles/feature%2Fx"
    )
    assert compute_repo_relpath(https_norm, "feature/x") == compute_repo_relpath(
        ssh_norm, "feature/x"
    )

    # Non-default port stays distinct in host_part.
    custom_port = normalize_source("https://git.example.com:8443/Team/Repo.git", tmp_path)
    assert custom_port.host_part == "git.example.com:8443"
    assert compute_repo_relpath(custom_port, "main") == (
        "repos/git.example.com%3A8443/Team/Repo/main"
    )

    # SCP-style SSH with leading '/' preserves absolute path on self-hosted Git servers.
    scp_abs = normalize_source("git@git.company.com:/srv/git/profiles.git", tmp_path)
    assert scp_abs.stored_source == "git@git.company.com:/srv/git/profiles.git"

    # Malformed URL bracket raises DockitError instead of uncaught ValueError.
    with pytest.raises(DockitError, match="Invalid repository URL"):
        normalize_source("https://user:secret@[::1/repo.git", tmp_path)

    # Plain subdirectory inside a parent business Git repo must NOT be misclassified as local repo.
    business_repo = init_git_repo(tmp_path / "business-app")
    (business_repo / "readme.txt").write_text("hi\n", encoding="utf-8")
    commit_all(business_repo, "init app")
    (business_repo / "docker" / "ubuntu").mkdir(parents=True)
    gh_from_inside_git = normalize_source("docker/ubuntu", business_repo)
    assert gh_from_inside_git.kind == "remote"
    assert gh_from_inside_git.clone_url == "https://github.com/docker/ubuntu.git"

    # Explicit './docker/ubuntu' inside a parent Git repo fails as not a valid Git repo root.
    with pytest.raises(DockitError, match="not a valid Git repository"):
        normalize_source("./docker/ubuntu", business_repo)


def test_registry_validation_and_deleted_local_source_resilience(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    assert load_registry(data_dir) == {}
    assert not data_dir.exists()

    origin = init_git_repo(tmp_path / "ephemeral-origin")
    write_profile_files(origin, "general/ubuntu")
    commit_all(origin, "init")
    res = add_repo(str(origin), data_dir=data_dir, caller_cwd=tmp_path, name="local")

    # Even if original local source disappears, load_registry remains valid.
    origin_renamed = tmp_path / "moved-origin"
    origin.rename(origin_renamed)
    reg = load_registry(data_dir)
    assert reg["local"] == res.record

    # Tampered path in repos.json is rejected.
    save_registry(
        data_dir,
        {
            "local": RepoRecord(
                name="local",
                source=res.record.source,
                branch="main",
                path="repos/wrong",
            )
        },
    )
    with pytest.raises(DockitError, match="Corrupted repository path"):
        load_registry(data_dir)


def test_preview_and_add_normal_and_bare_repos(tmp_path: Path, sample_repo: Path) -> None:
    data_dir = tmp_path / "data"

    # Preview writes nothing to data_dir.
    preview = preview_repo(str(sample_repo), caller_cwd=tmp_path)
    assert preview.branch == "main"
    assert len(preview.profiles) == 2
    assert not data_dir.exists()

    # Tag checkout is rejected (detached HEAD).
    git_run(sample_repo, "tag", "v1.0.0")
    with pytest.raises(DockitError, match="Only Git branches"):
        preview_repo(str(sample_repo), caller_cwd=tmp_path, branch="v1.0.0")

    # Add normal local repo on main.
    added = add_repo(str(sample_repo), data_dir=data_dir, caller_cwd=tmp_path, name="personal")
    assert added.record.name == "personal"
    assert added.record.branch == "main"
    assert (data_dir / added.record.path).is_dir()

    # Duplicate source + branch rejected even with a different alias.
    with pytest.raises(DockitError, match="already installed"):
        add_repo(str(sample_repo), data_dir=data_dir, caller_cwd=tmp_path, name="dup")

    # Same source on a branch containing '/' allowed with distinct alias.
    git_run(sample_repo, "checkout", "-b", "feature/cuda")
    write_profile_files(sample_repo, "gpu/cuda", description="CUDA env")
    commit_all(sample_repo, "Add CUDA profile")
    git_run(sample_repo, "checkout", "main")

    added_branch = add_repo(
        str(sample_repo),
        data_dir=data_dir,
        caller_cwd=tmp_path,
        branch="feature/cuda",
        name="cuda-branch",
    )
    assert "feature%2Fcuda" in added_branch.record.path

    # Bare repo installation works too.
    bare_repo = tmp_path / "bare-profiles.git"
    subprocess.run(
        ["git", "clone", "--bare", str(sample_repo), str(bare_repo)],
        check=True,
        capture_output=True,
        text=True,
    )
    bare_added = add_repo(str(bare_repo), data_dir=data_dir, caller_cwd=tmp_path)
    assert bare_added.record.name == "bare-profiles"

    statuses = list_repos(data_dir)
    assert [s.record.name for s in statuses] == ["bare-profiles", "cuda-branch", "personal"]
    assert all(s.exists and not s.is_dirty and not s.branch_mismatch for s in statuses)

    all_profs, warns = discover_all_profiles(data_dir)
    assert warns == []
    assert any(p.full_id == "cuda-branch:gpu/cuda" for p in all_profs)
    filtered, _ = discover_all_profiles(data_dir, repo_filter="personal")
    assert {p.repo_name for p in filtered} == {"personal"}


def test_add_repo_rejects_https_ssh_duplicate(tmp_path: Path, sample_repo: Path) -> None:
    data_dir = tmp_path / "data"
    norm_ssh = normalize_source("git@github.com:Alice/Profiles.git", tmp_path)
    rel = compute_repo_relpath(norm_ssh, "main")
    checkout = data_dir / rel
    checkout.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "clone", "--single-branch", "--branch", "main", str(sample_repo), str(checkout)],
        check=True,
        capture_output=True,
        text=True,
    )
    save_registry(
        data_dir,
        {
            "ssh-repo": RepoRecord(
                name="ssh-repo",
                source=norm_ssh.stored_source,
                branch="main",
                path=rel,
            )
        },
    )

    with pytest.raises(DockitError, match="already installed as 'ssh-repo'"):
        add_repo(
            "https://github.com/alice/profiles.git",
            data_dir=data_dir,
            caller_cwd=tmp_path,
            branch="main",
            name="https-repo",
        )


def test_check_update_and_remove_lifecycle(tmp_path: Path, sample_repo: Path) -> None:
    data_dir = tmp_path / "data"
    added = add_repo(str(sample_repo), data_dir=data_dir, caller_cwd=tmp_path, name="personal")
    checkout = data_dir / added.record.path

    # 1. Up to date
    res_up = check_repo(data_dir, "personal")
    assert res_up.status == "up_to_date"
    upd_noop = update_repo(data_dir, "personal")
    assert upd_noop.already_up_to_date is True
    assert upd_noop.updated is False

    # 2. Remote advances with an INVALID profile -> update rejects & keeps old HEAD.
    old_head = git_run(checkout, "rev-parse", "HEAD")
    write_profile_files(sample_repo, "broken/bad", workdir="~/not-absolute")
    commit_all(sample_repo, "Break profile")
    assert check_repo(data_dir, "personal").status == "update_available"
    with pytest.raises(DockitError, match="workdir"):
        update_repo(data_dir, "personal")
    assert git_run(checkout, "rev-parse", "HEAD") == old_head
    assert git_run(checkout, "worktree", "list", "--porcelain").count("worktree ") == 1

    # 3. Remote fixes invalid profile, adds/modifies/removes profiles, updates shared file.
    (sample_repo / "profiles" / "broken" / "bad" / "profile.toml").unlink()
    (sample_repo / "profiles" / "broken" / "bad" / "compose.yaml").unlink()
    write_profile_files(sample_repo, "general/new-tool", description="New tool")
    write_profile_files(sample_repo, "general/ubuntu", description="Ubuntu updated")
    for f in (sample_repo / "profiles" / "android" / "aosp15").iterdir():
        f.unlink()
    (sample_repo / "common" / "setup.sh").write_text("#!/bin/sh\necho v2\n", encoding="utf-8")
    commit_all(sample_repo, "Fix and update profiles")

    upd = update_repo(data_dir, "personal")
    assert upd.updated is True
    assert upd.already_up_to_date is False
    assert upd.added_profiles == ["general/new-tool"]
    assert upd.modified_profiles == ["general/ubuntu"]
    assert upd.removed_profiles == ["android/aosp15"]
    assert "common/setup.sh" in upd.shared_files_changed
    assert len(upd.commit_log) >= 1

    # 4. Dirty checkout protection on check, update, and remove
    (checkout / "untracked.txt").write_text("dirty", encoding="utf-8")
    assert check_repo(data_dir, "personal").status == "dirty"
    with pytest.raises(DockitError, match="local modifications"):
        update_repo(data_dir, "personal")
    with pytest.raises(DockitError, match="uncommitted changes"):
        remove_repo(data_dir, "personal")
    (checkout / "untracked.txt").unlink()

    # 5. Local ahead protection on check and remove
    write_profile_files(checkout, "general/local-only", description="Local only")
    commit_all(checkout, "Local ahead commit")
    assert check_repo(data_dir, "personal").status == "local_ahead"
    with pytest.raises(DockitError, match="unpushed commit"):
        remove_repo(data_dir, "personal")

    # 6. Diverged detection
    write_profile_files(sample_repo, "general/remote-only", description="Remote")
    commit_all(sample_repo, "Remote commit")
    assert check_repo(data_dir, "personal").status == "diverged"
    with pytest.raises(DockitError, match="diverged"):
        update_repo(data_dir, "personal")

    # Reset checkout back to origin/main to test clean remove_repo + empty intermediate dir cleanup.
    git_run(checkout, "reset", "--hard", "refs/remotes/origin/main")
    removed = remove_repo(data_dir, "personal")
    assert removed.name == "personal"
    assert not checkout.exists()
    assert not checkout.parent.exists()
    assert (data_dir / "repos").exists()
    assert load_registry(data_dir) == {}
    # Source repo must remain untouched.
    assert (sample_repo / "common" / "setup.sh").exists()


def test_remove_repo_rejects_symlink_escape(tmp_path: Path, sample_repo: Path) -> None:
    data_dir = tmp_path / "data"
    added = add_repo(str(sample_repo), data_dir=data_dir, caller_cwd=tmp_path, name="personal")
    checkout = data_dir / added.record.path
    outside = tmp_path / "outside"
    outside.mkdir()

    # Replace checkout dir with symlink to outside dir.
    import shutil

    shutil.rmtree(checkout)
    os.symlink(outside, checkout)
    with pytest.raises(DockitError, match="outside allowed directory|symlink"):
        remove_repo(data_dir, "personal")
    assert outside.exists()

    # Intermediate symlink pointing back to repos/ itself must also be caught.
    shutil.rmtree(data_dir / "repos")
    (data_dir / "repos").mkdir(parents=True)
    os.symlink(data_dir / "repos", data_dir / "repos" / "local")
    real_sub = data_dir / "repos" / Path(added.record.path).parts[2] / "main"
    real_sub.mkdir(parents=True)
    with pytest.raises(DockitError, match="symlink"):
        remove_repo(data_dir, "personal")

    # Invalid branch syntax (refspec/option injection) rejected before Git call.
    for bad_branch in ("-bad", "main:other", "a..b", "feat space", "refs.lock"):
        with pytest.raises(DockitError, match="Invalid Git branch"):
            preview_repo(str(sample_repo), caller_cwd=tmp_path, branch=bad_branch)


def test_remove_repo_missing_tracking_ref_and_is_ancestor_error(
    tmp_path: Path,
    sample_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_dir = tmp_path / "data"
    added = add_repo(str(sample_repo), data_dir=data_dir, caller_cwd=tmp_path, name="personal")
    checkout = data_dir / added.record.path

    # Delete remote tracking ref -> remove_repo refuses deletion since ahead status is unverified.
    git_run(checkout, "update-ref", "-d", "refs/remotes/origin/main")
    with pytest.raises(DockitError, match="missing tracking branch"):
        remove_repo(data_dir, "personal")

    # Simulate git merge-base exit code 128 -> status="failed" (not "diverged").
    write_profile_files(sample_repo, "general/extra", description="Extra")
    commit_all(sample_repo, "Advance remote")

    real_run_capture = __import__("dockit.repositories", fromlist=["run_capture"]).run_capture

    def fake_run_capture(args, *, cwd=None, env=None):
        if "merge-base" in args:
            return subprocess.CompletedProcess(args, 128, stdout="", stderr="corrupt git object")
        return real_run_capture(args, cwd=cwd, env=env)

    monkeypatch.setattr("dockit.repositories.run_capture", fake_run_capture)
    chk = check_repo(data_dir, "personal")
    assert chk.status == "failed"
    assert "corrupt git object" in chk.message


def test_add_repo_cleans_up_moved_checkout_when_save_registry_fails(
    tmp_path: Path,
    sample_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_dir = tmp_path / "data"

    def boom_save_registry(_data_dir: Path, _repos: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("dockit.repositories.save_registry", boom_save_registry)

    with pytest.raises(OSError, match="disk full"):
        add_repo(str(sample_repo), data_dir=data_dir, caller_cwd=tmp_path, name="personal")

    repos_root = data_dir / "repos"
    assert not (data_dir / "repos.json").exists()
    if repos_root.exists():
        assert list(repos_root.rglob("*")) == []


def test_force_update_and_force_remove_after_remote_amend(
    tmp_path: Path,
    sample_repo: Path,
) -> None:
    data_dir = tmp_path / "data"
    added = add_repo(str(sample_repo), data_dir=data_dir, caller_cwd=tmp_path, name="personal")
    checkout = data_dir / added.record.path

    # Advance remote, update once, then amend remote commit (simulating rebase/force-push).
    write_profile_files(sample_repo, "ai/claude", description="Claude v1")
    commit_all(sample_repo, "Add claude v1")
    assert update_repo(data_dir, "personal").updated is True

    write_profile_files(sample_repo, "ai/claude", description="Claude amended")
    git_run(sample_repo, "add", "-A")
    git_run(
        sample_repo,
        "-c",
        "user.name=Dockit Test",
        "-c",
        "user.email=test@example.com",
        "commit",
        "--amend",
        "-m",
        "Add claude v1 amended",
    )

    assert check_repo(data_dir, "personal").status == "diverged"
    with pytest.raises(DockitError, match="--force"):
        update_repo(data_dir, "personal")
    with pytest.raises(DockitError, match="--force"):
        remove_repo(data_dir, "personal")

    # Forced update validates protocol and aligns checkout to amended commit.
    forced_upd = update_repo(data_dir, "personal", force=True)
    assert forced_upd.updated is True
    assert check_repo(data_dir, "personal").status == "up_to_date"

    # Checkout accidentally switched to an empty branch missing `profiles/` recovers via force=True.
    git_run(checkout, "checkout", "--orphan", "broken-empty")
    git_run(checkout, "rm", "-rf", ".")
    (checkout / "README.txt").write_text("no profiles here\n", encoding="utf-8")
    commit_all(checkout, "broken branch")
    recovered = update_repo(data_dir, "personal", force=True)
    assert recovered.updated is True
    assert check_repo(data_dir, "personal").status == "up_to_date"

    # Uninitialized local directory gives clear Git repo error instead of unrecognized format.
    plain_dir = tmp_path / "uninitialized-profiles"
    plain_dir.mkdir()
    with pytest.raises(DockitError, match="not a valid Git repository"):
        add_repo("uninitialized-profiles", data_dir=data_dir, caller_cwd=tmp_path)

    # Dirty checkout can be removed only with force=True.
    (checkout / "dirty.tmp").write_text("x", encoding="utf-8")
    with pytest.raises(DockitError, match="--force"):
        remove_repo(data_dir, "personal")
    remove_repo(data_dir, "personal", force=True)
    assert not checkout.exists()
    assert load_registry(data_dir) == {}
