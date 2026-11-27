"""Tests for dockit.profiles."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from conftest import write_profile_files
from dockit.errors import DockitError
from dockit.profiles import (
    load_local_profile_dir,
    match_profiles,
    scaffold_profile,
    scan_repo_profiles,
    validate_profile,
    validate_query_syntax,
)


def _scan(repo: Path, *, strict: bool = True, repo_name: str = "personal"):
    return scan_repo_profiles(
        repo,
        repo_name=repo_name,
        repo_key=f"repos/local/{repo_name}/main",
        repo_source=str(repo),
        repo_branch="main",
        strict=strict,
    )


def test_scan_valid_nested_and_empty_repos(tmp_path: Path) -> None:
    empty_repo = tmp_path / "empty-profiles-repo"
    (empty_repo / "profiles").mkdir(parents=True)
    profs, warns = _scan(empty_repo)
    assert profs == []
    assert warns == []

    repo = tmp_path / "repo"
    write_profile_files(repo, "general/ubuntu", description="Ubuntu")
    write_profile_files(
        repo,
        "android/qualcomm/sm8250",
        description="SM8250",
        hosts=["linux", "darwin"],
        platforms=["linux/amd64"],
        version="2.0",
    )
    profs, warns = _scan(repo)
    assert warns == []
    assert [p.full_id for p in profs] == [
        "personal:android/qualcomm/sm8250",
        "personal:general/ubuntu",
    ]
    assert profs[0].hosts == ("linux", "darwin")
    assert profs[0].platforms == ("linux/amd64",)
    assert profs[0].version == "2.0"


def test_scan_missing_profiles_dir_raises(tmp_path: Path) -> None:
    repo = tmp_path / "no-profiles"
    repo.mkdir()
    with pytest.raises(DockitError, match="profiles/"):
        _scan(repo, strict=False)


def test_profile_validation_rejects_invalid_fields_and_escapes(tmp_path: Path) -> None:
    # 1. id mismatch
    r1 = tmp_path / "r1"
    write_profile_files(r1, "general/ubuntu", toml_id="general/other")
    with pytest.raises(DockitError, match="id mismatch"):
        _scan(r1)

    # 2. Windows reserved directory segment
    r2 = tmp_path / "r2"
    write_profile_files(r2, "general/con")
    with pytest.raises(DockitError, match="Invalid profile path segment"):
        _scan(r2)

    # 3. schema_version != 1 or bool
    r3 = tmp_path / "r3"
    write_profile_files(r3, "general/ubuntu", schema_version=2)
    with pytest.raises(DockitError, match="Incompatible profile protocol version"):
        _scan(r3)
    r3b = tmp_path / "r3b"
    write_profile_files(r3b, "general/ubuntu", schema_version=True)
    with pytest.raises(DockitError, match="schema_version"):
        _scan(r3b)

    # 4. shell validation
    r4 = tmp_path / "r4"
    write_profile_files(r4, "general/ubuntu", shell=["   "])
    with pytest.raises(DockitError, match="shell"):
        _scan(r4)

    # 5. workdir validation
    for bad_workdir in ("relative/path", "~/workspace", "/a/../b", "/a/./b"):
        rw = tmp_path / f"rw-{abs(hash(bad_workdir))}"
        write_profile_files(rw, "general/ubuntu", workdir=bad_workdir)
        with pytest.raises(DockitError, match="workdir"):
            _scan(rw)

    # 6. compose_file escape / missing
    r6 = tmp_path / "r6"
    write_profile_files(r6, "general/ubuntu", compose_file="../outside.yaml", create_compose=False)
    (r6 / "profiles" / "general" / "outside.yaml").write_text("services: {}\n", encoding="utf-8")
    with pytest.raises(DockitError, match="escapes profile directory"):
        _scan(r6)

    r6b = tmp_path / "r6b"
    write_profile_files(r6b, "general/ubuntu", compose_file="missing.yaml", create_compose=False)
    with pytest.raises(DockitError, match="does not exist"):
        _scan(r6b)

    # 7. hosts validation
    r7 = tmp_path / "r7"
    write_profile_files(r7, "general/ubuntu", hosts=["solaris"])
    with pytest.raises(DockitError, match="hosts"):
        _scan(r7)

    # 8. symlink escaping repo_root
    r8 = tmp_path / "r8"
    outside_dir = tmp_path / "outside-secret"
    outside_dir.mkdir()
    (outside_dir / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    p8 = write_profile_files(r8, "general/ubuntu", compose_file="link.yaml", create_compose=False)
    os.symlink(outside_dir / "compose.yaml", p8 / "link.yaml")
    with pytest.raises(DockitError, match="escapes"):
        _scan(r8)

    r8b = tmp_path / "r8b"
    (r8b / "profiles").mkdir(parents=True)
    os.symlink(outside_dir, r8b / "profiles" / "escaped")
    with pytest.raises(DockitError, match="outside allowed directory"):
        _scan(r8b)

    # 9. Nested profile.toml inside another profile directory is rejected.
    r9 = tmp_path / "r9"
    write_profile_files(r9, "android")
    write_profile_files(r9, "android/aosp15")
    with pytest.raises(DockitError, match="Nested profile manifest"):
        _scan(r9)

    # 10. Symlinked profile.toml pointing outside its own profile directory (even inside repo).
    r10 = tmp_path / "r10"
    p_other = write_profile_files(r10, "general/other")
    p_sym = r10 / "profiles" / "general" / "sym"
    p_sym.mkdir(parents=True)
    os.symlink(p_other / "profile.toml", p_sym / "profile.toml")
    with pytest.raises(DockitError, match="outside allowed directory"):
        _scan(r10)


def test_scan_non_strict_collects_warnings(tmp_path: Path) -> None:
    repo = tmp_path / "mixed"
    write_profile_files(repo, "general/good")
    write_profile_files(repo, "general/bad", workdir="~/bad")

    profs, warns = _scan(repo, strict=False)
    assert [p.id for p in profs] == ["general/good"]
    assert len(warns) == 1
    assert "workdir" in warns[0]


def test_query_validation_and_suffix_matching(tmp_path: Path) -> None:
    r_personal = tmp_path / "p"
    r_team = tmp_path / "t"
    write_profile_files(r_personal, "android/qualcomm/sm8250")
    write_profile_files(r_personal, "general/ubuntu")
    write_profile_files(r_team, "android/qualcomm/sm8250")

    cands = _scan(r_personal, repo_name="personal")[0] + _scan(r_team, repo_name="team")[0]

    assert [p.full_id for p in match_profiles("ubuntu", cands)] == ["personal:general/ubuntu"]
    assert [p.full_id for p in match_profiles("sm8250", cands)] == [
        "personal:android/qualcomm/sm8250",
        "team:android/qualcomm/sm8250",
    ]
    assert [p.full_id for p in match_profiles("qualcomm/sm8250", cands)] == [
        "personal:android/qualcomm/sm8250",
        "team:android/qualcomm/sm8250",
    ]
    assert [p.full_id for p in match_profiles("team:android/qualcomm/sm8250", cands)] == [
        "team:android/qualcomm/sm8250"
    ]
    # Substring without segment boundary must not match.
    assert match_profiles("ubunt", cands) == []

    for bad_query in ("", "a:b:c", "Repo:ubuntu", "general/con", "general//ubuntu"):
        with pytest.raises(DockitError):
            validate_query_syntax(bad_query)


def test_workdir_and_multiline_description_normalization(tmp_path: Path) -> None:
    repo = tmp_path / "norm-repo"
    pdir = write_profile_files(repo, "general/ubuntu", workdir="/workspace/")
    (pdir / "profile.toml").write_text(
        'schema_version = 1\n'
        'id = "general/ubuntu"\n'
        'description = """Ubuntu\n\tdev env"""\n'
        'compose_file = "compose.yaml"\n'
        'service = "dev"\n'
        'shell = ["/bin/bash"]\n'
        'workdir = "/workspace/"\n',
        encoding="utf-8",
    )
    profs, _ = _scan(repo)
    assert profs[0].workdir == "/workspace"
    assert profs[0].description == "Ubuntu dev env"


def test_scaffold_load_local_and_validate_profile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json
    import subprocess

    repo = tmp_path / "my-profiles"
    created = scaffold_profile("ai/claude", repo_root=repo)
    assert created == (repo / "profiles" / "ai" / "claude").resolve()
    for fname in ("profile.toml", "Dockerfile", "compose.yaml", "README.md"):
        text = (created / fname).read_text(encoding="utf-8")
        assert "{{" not in text and "}}" not in text
        assert "\r\n" not in text

    # Reject duplicate or nested scaffold, or repo:id syntax.
    with pytest.raises(DockitError, match="already exists"):
        scaffold_profile("ai/claude", repo_root=repo)
    with pytest.raises(DockitError, match="nested"):
        scaffold_profile("ai/claude/sub", repo_root=repo)
    with pytest.raises(DockitError, match="Invalid profile ID"):
        scaffold_profile("personal:ai/claude", repo_root=repo)

    # load_local_profile_dir works inside profiles/ and standalone.
    loaded_in_repo = load_local_profile_dir(created)
    assert loaded_in_repo.full_id == "local-dir:ai/claude"
    assert loaded_in_repo.workdir == "/data/workspace"

    standalone = tmp_path / "standalone-prof"
    standalone.mkdir()
    for fname in ("profile.toml", "Dockerfile", "compose.yaml"):
        (standalone / fname).write_bytes((created / fname).read_bytes())
    loaded_standalone = load_local_profile_dir(standalone)
    assert loaded_standalone.id == "ai/claude"

    # Nested outer `profiles` folder in user workspace must not confuse `load_local_profile_dir`.
    nested_outer = tmp_path / "profiles" / "my-repo"
    created_nested = scaffold_profile("ai/claude", repo_root=nested_outer)
    assert load_local_profile_dir(created_nested).id == "ai/claude"

    # Offline validation succeeds on scaffolded profile.
    validate_profile(loaded_in_repo, offline=True)

    # Full Compose validation with mocked `docker compose config --format json`:
    # Named volumes, bind mounts, and tmpfs are allowed; workspace must bind DOCKIT_PROJECT_DIR.
    sentinel_ws = str(created / ".dockit-validate-workspace")
    valid_cfg = {
        "volumes": {"cargo_cache": {"name": "dockit-validate_cargo_cache"}},
        "services": {
            "dev": {
                "volumes": [
                    {
                        "type": "bind",
                        "source": sentinel_ws,
                        "target": "/data/workspace",
                    },
                    {
                        "type": "volume",
                        "source": "cargo_cache",
                        "target": "/home/orz/.cargo",
                    },
                    {
                        "type": "tmpfs",
                        "target": "/tmp",
                    },
                ]
            }
        },
    }
    monkeypatch.setattr(
        "dockit.profiles.run_capture",
        lambda args, *, cwd=None, env=None: subprocess.CompletedProcess(
            args, 0, stdout=json.dumps(valid_cfg), stderr=""
        ),
    )
    validate_profile(loaded_in_repo, offline=False)

    # Reject anonymous volumes, fixed container_name, wrong workdir source (`.`), or missing mount.
    for bad_cfg, err_match in (
        (
            {
                "services": {
                    "dev": {
                        "volumes": [
                            {
                                "type": "bind",
                                "source": sentinel_ws,
                                "target": "/data/workspace",
                            },
                            {"type": "volume", "target": "/cache"},
                        ]
                    }
                }
            },
            "Anonymous volume",
        ),
        (
            {
                "services": {
                    "dev": {
                        "container_name": "hardcoded-dev",
                        "volumes": valid_cfg["services"]["dev"]["volumes"],
                    }
                }
            },
            "container_name",
        ),
        (
            {
                "services": {
                    "dev": {
                        "volumes": [
                            {
                                "type": "bind",
                                "source": str(created),
                                "target": "/data/workspace",
                            }
                        ]
                    }
                }
            },
            "DOCKIT_PROJECT_DIR",
        ),
        ({"services": {"other": {}}}, "was not found"),
        ({"services": {"dev": {"volumes": []}}}, "does not bind-mount"),
    ):
        monkeypatch.setattr(
            "dockit.profiles.run_capture",
            lambda args, _c=bad_cfg, *, cwd=None, env=None: subprocess.CompletedProcess(
                args, 0, stdout=json.dumps(_c), stderr=""
            ),
        )
        with pytest.raises(DockitError, match=err_match):
            validate_profile(loaded_in_repo, offline=False)

    # Reject Dockerfile VOLUME instruction and CRLF line endings.
    (standalone / "Dockerfile").write_text(
        "FROM ubuntu:22.04\nVOLUME /data\n", encoding="utf-8"
    )
    with pytest.raises(DockitError, match="VOLUME"):
        validate_profile(loaded_standalone, offline=True)

    (standalone / "Dockerfile").write_bytes(b"FROM ubuntu:22.04\r\n")
    with pytest.raises(DockitError, match="CRLF"):
        validate_profile(loaded_standalone, offline=True)
