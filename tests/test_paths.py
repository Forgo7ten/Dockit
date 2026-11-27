"""Tests for dockit.paths."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from dockit.errors import DockitError
from dockit.paths import (
    WINDOWS_RESERVED_NAMES,
    atomic_write_text,
    canonical_path,
    encode_path_segment,
    ensure_within_directory,
    get_config_dir,
    get_data_dir,
    get_host_os,
    is_valid_identifier_segment,
    path_identity_key,
)


def test_get_host_os_normalization() -> None:
    assert get_host_os("linux") == "linux"
    assert get_host_os("linux2") == "linux"
    assert get_host_os("darwin") == "darwin"
    assert get_host_os("win32") == "windows"
    assert get_host_os("Windows") == "windows"
    with pytest.raises(DockitError):
        get_host_os("freebsd")


def test_get_data_and_config_dirs_unix_and_xdg(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    env = {"HOME": str(fake_home)}

    data_dir = get_data_dir(env=env, cwd=tmp_path, host_os="linux")
    config_dir = get_config_dir(env=env, cwd=tmp_path, host_os="darwin")
    assert data_dir == fake_home / ".local" / "share" / "dockit"
    assert config_dir == fake_home / ".config" / "dockit"
    assert not data_dir.exists()
    assert not config_dir.exists()

    # Relative XDG paths must be ignored and fall back to defaults.
    rel_xdg_env = {
        "HOME": str(fake_home),
        "XDG_DATA_HOME": "relative/data",
        "XDG_CONFIG_HOME": "relative/config",
    }
    assert get_data_dir(env=rel_xdg_env, host_os="linux") == (
        fake_home / ".local" / "share" / "dockit"
    )
    assert get_config_dir(env=rel_xdg_env, host_os="linux") == (
        fake_home / ".config" / "dockit"
    )

    abs_xdg_env = {
        "HOME": str(fake_home),
        "XDG_DATA_HOME": str(tmp_path / "xdg-data"),
        "XDG_CONFIG_HOME": str(tmp_path / "xdg-cfg"),
    }
    assert get_data_dir(env=abs_xdg_env, host_os="linux") == tmp_path / "xdg-data" / "dockit"
    assert get_config_dir(env=abs_xdg_env, host_os="linux") == tmp_path / "xdg-cfg" / "dockit"


def test_get_data_and_config_dirs_windows_and_overrides(tmp_path: Path) -> None:
    fake_home = tmp_path / "winhome"
    win_env = {
        "USERPROFILE": str(fake_home),
        "LOCALAPPDATA": str(tmp_path / "localappdata"),
        "APPDATA": str(tmp_path / "appdata"),
    }
    assert get_data_dir(env=win_env, host_os="windows") == tmp_path / "localappdata" / "Dockit"
    assert get_config_dir(env=win_env, host_os="windows") == tmp_path / "appdata" / "Dockit"

    fallback_env = {"USERPROFILE": str(fake_home)}
    assert get_data_dir(env=fallback_env, host_os="windows") == (
        fake_home / "AppData" / "Local" / "Dockit"
    )
    assert get_config_dir(env=fallback_env, host_os="windows") == (
        fake_home / "AppData" / "Roaming" / "Dockit"
    )

    # Relative LOCALAPPDATA/APPDATA/HOME must be ignored so returned paths stay absolute.
    rel_win_env = {
        "USERPROFILE": str(fake_home),
        "LOCALAPPDATA": "relative/local",
        "APPDATA": "relative/roaming",
    }
    assert get_data_dir(env=rel_win_env, host_os="windows") == (
        fake_home / "AppData" / "Local" / "Dockit"
    )
    assert get_config_dir(env=rel_win_env, host_os="windows") == (
        fake_home / "AppData" / "Roaming" / "Dockit"
    )
    assert get_data_dir(env={"HOME": "relative-home"}, host_os="linux").is_absolute()

    # DOCKIT_* overrides support relative paths (anchored to cwd) and ~ expansion.
    work_cwd = tmp_path / "work"
    work_cwd.mkdir()
    override_env = {
        "HOME": str(fake_home),
        "DOCKIT_DATA_DIR": "rel-data",
        "DOCKIT_CONFIG_DIR": "~/custom-cfg",
    }
    assert get_data_dir(env=override_env, cwd=work_cwd, host_os="linux") == (
        (work_cwd / "rel-data").resolve()
    )
    assert get_config_dir(env=override_env, cwd=work_cwd, host_os="linux") == (
        (fake_home / "custom-cfg").resolve()
    )


def test_canonical_path_and_identity_key(tmp_path: Path) -> None:
    sub = tmp_path / "a" / "b"
    sub.mkdir(parents=True)
    assert canonical_path("../a/b", cwd=tmp_path / "other") == sub.resolve()
    assert path_identity_key("/opt/Work/App", host_os="linux") == "/opt/Work/App"
    assert path_identity_key(r"D:\Work\App", host_os="windows") == r"d:\work\app"


def test_is_valid_identifier_segment() -> None:
    assert is_valid_identifier_segment("a")
    assert is_valid_identifier_segment("aosp15")
    assert is_valid_identifier_segment("my-repo_01")
    for invalid in ("", ".", "..", "-bad", "_bad", "Upper", "a.b", "a/b", "a b", "bad\n"):
        assert not is_valid_identifier_segment(invalid)
    for reserved in WINDOWS_RESERVED_NAMES:
        assert not is_valid_identifier_segment(reserved)


def test_encode_path_segment() -> None:
    assert encode_path_segment("main") == "main"
    assert encode_path_segment("feature/v1.0:test 100%") == "feature%2Fv1.0%3Atest%20100%25"
    assert encode_path_segment("foo.") == "foo%2E"
    assert encode_path_segment("con") == "%63on"
    assert encode_path_segment("CON.txt") == "%43ON.txt"
    assert encode_path_segment("lpt1.") == "%6Cpt1%2E"
    assert encode_path_segment("分支") == "%E5%88%86%E6%94%AF"

    for bad in ("", ".", ".."):
        with pytest.raises(DockitError):
            encode_path_segment(bad)


def test_ensure_within_directory(tmp_path: Path) -> None:
    parent = tmp_path / "parent"
    child = parent / "sub" / "file.txt"
    child.parent.mkdir(parents=True)
    child.write_text("ok", encoding="utf-8")

    assert ensure_within_directory(child, parent) == child.resolve()

    with pytest.raises(DockitError):
        ensure_within_directory(parent, parent)
    with pytest.raises(DockitError):
        ensure_within_directory(parent / ".." / "outside", parent)

    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    link = parent / "escape_link"
    os.symlink(outside, link)
    with pytest.raises(DockitError):
        ensure_within_directory(link, parent)


def test_atomic_write_text_and_cleanup_on_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "nested" / "config.toml"
    atomic_write_text(target, "schema_version = 1\n")
    assert target.read_text(encoding="utf-8") == "schema_version = 1\n"

    atomic_write_text(target, "schema_version = 1\n# updated\n")
    assert "# updated" in target.read_text(encoding="utf-8")

    def boom(_src: Path, _dst: Path) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr("dockit.paths.os.replace", boom)
    with pytest.raises(OSError, match="replace failed"):
        atomic_write_text(target, "should not replace")

    leftovers = [p for p in target.parent.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []
    assert "# updated" in target.read_text(encoding="utf-8")
