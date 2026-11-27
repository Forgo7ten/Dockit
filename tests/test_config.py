"""Tests for dockit.config."""

from __future__ import annotations

from pathlib import Path

import pytest

from dockit.config import (
    BindingStatus,
    GlobalConfig,
    bind_project,
    find_bound_root,
    has_explicit_project_dir,
    list_bindings,
    load_config,
    prune_invalid_bindings,
    resolve_binding_target,
    resolve_workspace,
    save_config,
    unbind_project,
)
from dockit.errors import DockitError


def test_load_config_missing_has_no_side_effects(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "nonexistent-cfg"
    cfg = load_config(cfg_dir)
    assert cfg == GlobalConfig(schema_version=1, projects={})
    assert not cfg_dir.exists()


def test_load_config_validation_errors(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    cfg_file = cfg_dir / "config.toml"

    cfg_file.write_text("broken = [", encoding="utf-8")
    with pytest.raises(DockitError, match="Failed to parse"):
        load_config(cfg_dir)

    cfg_file.write_text("schema_version = 2\n", encoding="utf-8")
    with pytest.raises(DockitError, match="schema_version"):
        load_config(cfg_dir)

    cfg_file.write_text("schema_version = true\n", encoding="utf-8")
    with pytest.raises(DockitError, match="schema_version"):
        load_config(cfg_dir)

    cfg_file.write_text('schema_version = 1\nprojects = "bad"\n', encoding="utf-8")
    with pytest.raises(DockitError, match="expected a table"):
        load_config(cfg_dir)

    cfg_file.write_text(
        'schema_version = 1\n[projects]\n"/opt/app" = "missing_colon"\n',
        encoding="utf-8",
    )
    with pytest.raises(DockitError, match="full profile ID"):
        load_config(cfg_dir)

    cfg_file.write_text(
        'schema_version = 1\n[projects]\n"/opt/app" = "bad:two:colons"\n',
        encoding="utf-8",
    )
    with pytest.raises(DockitError, match="full profile ID"):
        load_config(cfg_dir)

    cfg_file.write_text(
        'schema_version = 1\n[projects]\n"/opt/app" = "repo:../escape"\n',
        encoding="utf-8",
    )
    with pytest.raises(DockitError, match="full profile ID"):
        load_config(cfg_dir)

    cfg_file.write_text(
        'schema_version = 1\n[projects]\n'
        '"D:\\\\Work\\\\App" = "r:a"\n"d:\\\\work\\\\app" = "r:b"\n',
        encoding="utf-8",
    )
    with pytest.raises(DockitError, match="Duplicate equivalent"):
        load_config(cfg_dir, host_os="windows")


def test_save_and_load_roundtrip(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    save_config(
        cfg_dir,
        GlobalConfig(projects={"/opt/work/app": "repo:ubuntu", "/opt/work/app2": "repo:aosp"}),
    )
    reloaded = load_config(cfg_dir)
    assert reloaded.projects == {
        "/opt/work/app": "repo:ubuntu",
        "/opt/work/app2": "repo:aosp",
    }


def test_find_bound_root_and_resolve_workspace(tmp_path: Path) -> None:
    root = (tmp_path / "ws").resolve()
    child = root / "packages" / "app"
    unrelated = (tmp_path / "other").resolve()
    explicit_dir = (tmp_path / "explicit").resolve()
    child.mkdir(parents=True)
    unrelated.mkdir(parents=True)
    explicit_dir.mkdir(parents=True)

    assert has_explicit_project_dir(None, {}) is False
    assert has_explicit_project_dir("/tmp", {}) is True
    assert has_explicit_project_dir(None, {"DOCKIT_PROJECT_DIR": "/tmp"}) is True

    projects = {
        str(root): "personal:android/aosp15",
        str(child): "personal:general/ubuntu",
    }

    assert find_bound_root(child, projects) == (child, "personal:general/ubuntu")
    assert find_bound_root(root / "frameworks", projects) == (root, "personal:android/aosp15")
    assert find_bound_root(unrelated, projects) is None

    # Priority: explicit_dir > DOCKIT_PROJECT_DIR > bound ancestor > cwd
    assert resolve_workspace(
        child,
        projects,
        explicit_dir=explicit_dir,
        env={"DOCKIT_PROJECT_DIR": str(root)},
    ) == (explicit_dir, None)

    # Explicit directory does NOT fall back to ancestor binding.
    sub_of_root = root / "frameworks"
    sub_of_root.mkdir()
    assert resolve_workspace(
        child,
        projects,
        explicit_dir=sub_of_root,
    ) == (sub_of_root, None)

    # DOCKIT_PROJECT_DIR hits exact binding when bound.
    assert resolve_workspace(
        unrelated,
        projects,
        env={"DOCKIT_PROJECT_DIR": str(root)},
    ) == (root, "personal:android/aosp15")

    # Bound ancestor fallback when no explicit dir.
    assert resolve_workspace(sub_of_root, projects, env={}) == (root, "personal:android/aosp15")

    # Unbound cwd fallback.
    assert resolve_workspace(unrelated, projects, env={}) == (unrelated, None)

    with pytest.raises(DockitError):
        resolve_workspace(child, projects, explicit_dir=tmp_path / "missing")
    with pytest.raises(DockitError, match="DOCKIT_PROJECT_DIR"):
        resolve_workspace(child, projects, env={"DOCKIT_PROJECT_DIR": "   "})


def test_list_and_prune_bindings(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "cfg"
    assert list_bindings(cfg_dir, set()) == []
    assert prune_invalid_bindings(cfg_dir, set()) == []
    assert not cfg_dir.exists()

    ws_ok = (tmp_path / "ws-ok").resolve()
    ws_unavail = (tmp_path / "ws-unavail").resolve()
    ws_missing = tmp_path / "ws-missing"
    ws_ok.mkdir()
    ws_unavail.mkdir()
    ws_missing.mkdir()

    bind_project(cfg_dir, ws_ok, "personal:general/ubuntu")
    bind_project(cfg_dir, ws_unavail, "old:android/aosp15")
    bind_project(cfg_dir, ws_missing, "personal:general/ubuntu")
    ws_missing.rmdir()

    statuses = list_bindings(cfg_dir, {"personal:general/ubuntu"})
    by_ws = {item.workspace: item for item in statuses}
    assert by_ws[str(ws_ok)] == BindingStatus(
        workspace=str(ws_ok),
        profile_id="personal:general/ubuntu",
        dir_exists=True,
        profile_available=True,
    )
    assert by_ws[str(ws_unavail)].dir_exists is True
    assert by_ws[str(ws_unavail)].profile_available is False
    assert by_ws[str(ws_missing.resolve())].dir_exists is False

    removed = prune_invalid_bindings(cfg_dir, {"personal:general/ubuntu"})
    assert removed == [
        (str(ws_missing.resolve()), "personal:general/ubuntu"),
        (str(ws_unavail), "old:android/aosp15"),
    ]
    assert load_config(cfg_dir).projects == {str(ws_ok): "personal:general/ubuntu"}


def test_resolve_binding_target_bind_and_unbind(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "cfg"
    parent_ws = (tmp_path / "parent").resolve()
    child_ws = parent_ws / "sub"
    child_ws.mkdir(parents=True)

    assert resolve_binding_target(child_ws, env={}) == child_ws
    assert (
        resolve_binding_target(child_ws, env={"DOCKIT_PROJECT_DIR": str(parent_ws)})
        == parent_ws
    )

    # Unbind on missing config creates nothing.
    assert unbind_project(cfg_dir, parent_ws) is None
    assert not cfg_dir.exists()

    assert bind_project(cfg_dir, parent_ws, "personal:ubuntu") is True
    # Idempotent same binding returns False.
    assert bind_project(cfg_dir, parent_ws, "personal:ubuntu") is False
    # Overwrite requires force=True.
    with pytest.raises(DockitError, match="--force"):
        bind_project(cfg_dir, parent_ws, "personal:aosp")
    assert bind_project(cfg_dir, parent_ws, "personal:aosp", force=True) is True

    # Unbind on child does not remove parent binding.
    assert unbind_project(cfg_dir, child_ws) is None
    assert load_config(cfg_dir).projects == {str(parent_ws): "personal:aosp"}

    assert unbind_project(cfg_dir, parent_ws) == "personal:aosp"
    assert load_config(cfg_dir).projects == {}


def test_symlink_migrated_workspace_lookup_and_unbind(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "cfg"
    orig_ws = tmp_path / "work" / "app"
    orig_ws.mkdir(parents=True)
    bind_project(cfg_dir, orig_ws, "personal:general/ubuntu")

    # Migrate physical directory to another location and leave a symlink at orig_ws.
    moved_ws = tmp_path / "ssd" / "app"
    moved_ws.parent.mkdir(parents=True)
    orig_ws.rename(moved_ws)
    orig_ws.symlink_to(moved_ws, target_is_directory=True)
    sub_dir = moved_ws / "src"
    sub_dir.mkdir()

    cfg = load_config(cfg_dir)
    ws_root, bound_prof = resolve_workspace(orig_ws / "src", cfg.projects, env={})
    assert ws_root == moved_ws.resolve()
    assert bound_prof == "personal:general/ubuntu"

    # Re-binding same profile through symlink is idempotent, and unbind removes stored entry.
    assert bind_project(cfg_dir, orig_ws, "personal:general/ubuntu") is False
    assert unbind_project(cfg_dir, orig_ws) == "personal:general/ubuntu"
    assert load_config(cfg_dir).projects == {}
