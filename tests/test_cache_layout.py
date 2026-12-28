"""宿主与独立 worker 必须对同一数据根使用同一组视图、共享库和运行池。"""

import json

from maafw_interface.native.layout import view_dir
from maafw_project_update.core.project_update.blob_store import RuntimeBlobStore
from maafw_project_update.environment.core.agent_env.venv_share import (
    default_agent_venv_root,
)
from maafw_project_update.environment.core.runtime_pool import MaaFWRuntimePoolService
from maafw_project_update.host.embedded_project import embedded_project_dir


def test_worker_and_host_share_cache_without_recreating_legacy_roots(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    script = "12345678-90ab-4cde-8000-123456789abc"
    cache = tmp_path / "cache"
    assert (
        view_dir(script) == embedded_project_dir(script) == cache / "mfw/1234567890ab"
    )
    assert RuntimeBlobStore.default().root == cache / "maafw_blobs"
    assert default_agent_venv_root() == cache / "maafw_agent_venvs"
    pool = MaaFWRuntimePoolService().pool
    assert pool.root == cache / "maafw_runtime_pool"
    assert pool.storage_info()["isDefault"]
    assert not (tmp_path / "config").exists()
    assert not (tmp_path / "data").exists()


def test_moved_view_can_adopt_its_old_manifest(tmp_path):
    from maafw_project_update.host.embedded_project import _recorded_update_manifest

    view = tmp_path / "cache/mfw/1234567890ab"
    view.mkdir(parents=True)
    record = tmp_path / "data/maafw_update_operations/old"
    record.mkdir(parents=True)
    manifest = record / "manifest.json"
    manifest.write_text(json.dumps({"files": {"file": "AABB"}}))
    (record / "state.json").write_text(
        json.dumps(
            {
                "projectPath": str(tmp_path / "data/mfw" / view.name),
                "manifestPath": str(manifest),
                "status": "committed",
            }
        )
    )
    (tmp_path / "state").mkdir()
    record.parent.rename(tmp_path / "state/maafw_update_operations")
    assert _recorded_update_manifest(view, tmp_path) == {"file": "aabb"}
    assert _recorded_update_manifest(view.with_name("0123456789ab"), tmp_path) is None

    from maafw_project_update.core.project_update import project_state_dir_for
    from maafw_project_update.host.embedded_project import _discard_view_baseline

    root = tmp_path / "state/maafw_update_operations"
    old = tmp_path / "data/mfw" / view.name
    bucket = project_state_dir_for(old, operation_root=root)
    assert project_state_dir_for(view, operation_root=root) == bucket
    saved = bucket / "local-modified/original"
    saved.parent.mkdir(parents=True)
    saved.touch()
    (bucket / "manifest.json").touch()
    (root / "other").mkdir()
    other = root / "other/state.json"
    other.write_text(
        json.dumps({"status": "committed", "projectPath": str(tmp_path / "other")})
    )
    assert _discard_view_baseline(view, tmp_path)
    assert _recorded_update_manifest(view, tmp_path) is None
    assert not (root / "old").exists()
    assert saved.exists() and other.exists()
    assert not (bucket / "manifest.json").exists()


def test_roots_follow_working_directory(tmp_path, monkeypatch):
    import os
    from pathlib import Path

    from maafw_interface.native.layout import legacy_view_dir_for
    from maafw_project_update.core.project_update import state

    monkeypatch.chdir(tmp_path)
    assert state.default_operation_root() == tmp_path / "state/maafw_update_operations"
    assert state.default_project_lock_root() == tmp_path / "state/maafw_project_locks"
    assert state.default_cache_root() == tmp_path / "cache/maafw_update_cache"
    view = Path("cache/mfw/1234567890ab")
    old = tmp_path / "data/mfw" / view.name
    assert legacy_view_dir_for(view) == old
    if os.name == "nt":
        assert legacy_view_dir_for("\\\\?\\" + str(tmp_path / view)) == old
    old.mkdir(parents=True)
    assert view_dir("12345678-90ab-4cde-8000-123456789abc") == old


def test_native_backup_key_survives_view_migration(tmp_path, monkeypatch):
    import os
    import sys
    from types import SimpleNamespace

    from maafw_interface.host import backup_archive
    from maafw_interface.path_key import resolved_path_str

    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(
        sys.modules,
        "auto_mas_core.host.core",
        SimpleNamespace(Config=SimpleNamespace(work_path=tmp_path)),
    )
    old = tmp_path / "data/mfw/1234567890ab"

    def key(path):
        assert resolved_path_str(path) == str(old)
        return "key"

    monkeypatch.setattr(
        backup_archive,
        "_utils_config_archive",
        lambda: SimpleNamespace(config_root_key=key),
    )
    archive = tmp_path / "data/owner/MaaFWBackups"
    archive.mkdir(parents=True)
    assert backup_archive.native_backup_root("owner", old) == archive / "native/key"
    current = tmp_path / "backup/owner/MaaFWBackups"
    current.parent.mkdir(parents=True)
    archive.rename(current)
    view = "cache/mfw/1234567890ab"
    assert backup_archive.native_backup_root("owner", view) == current / "native/key"
    if os.name == "nt":
        extended = "\\\\?\\" + str(tmp_path / view)
        assert (
            backup_archive.native_backup_root("owner", extended)
            == current / "native/key"
        )


def test_unmigrated_host_keeps_existing_pools_and_operation_state(
    tmp_path, monkeypatch
):
    import sys
    from types import SimpleNamespace

    from maafw_interface.interface.loader import _disk_cache_dir
    from maafw_project_update.core.project_update import project_state_dir_for, state
    from maafw_project_update.environment.core.agent_env.pip_constraint import (
        default_agent_constraint_dir,
    )
    from maafw_project_update.environment.host import env_cache
    from maafw_project_update.host.embedded_project import (
        _discard_view_baseline,
        _recorded_update_manifest,
    )

    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(
        sys.modules,
        "auto_mas_core.host.core",
        SimpleNamespace(Config=SimpleNamespace(work_path=tmp_path)),
    )
    data = tmp_path / "data"
    config = tmp_path / "config"
    script = "12345678-90ab-4cde-8000-123456789abc"
    view = data / "mfw/1234567890ab"
    for directory in (
        view,
        data / "maafw_blobs",
        data / "cache/maafw_interface_loader",
        data / "maafw_agent_constraints",
        data / "maafw_update_cache",
        data / "maafw_project_locks",
        config / "maafw_runtime_pool",
        config / "maafw_agent_venvs",
        config / "maafw_env_cache",
    ):
        directory.mkdir(parents=True)
    root = data / "maafw_update_operations"
    record = root / "previous"
    record.mkdir(parents=True)
    manifest = record / "manifest.json"
    manifest.write_text(json.dumps({"files": {"file": "AAAA"}}))
    (record / "state.json").write_text(
        json.dumps(
            {
                "status": "committed",
                "manifestPath": str(manifest),
                "projectPath": str(view),
            }
        )
    )
    assert embedded_project_dir(script) == view
    assert RuntimeBlobStore.default().root == data / "maafw_blobs"
    assert MaaFWRuntimePoolService().pool.root == config / "maafw_runtime_pool"
    assert default_agent_venv_root() == config / "maafw_agent_venvs"
    assert env_cache._cache_root() == config / "maafw_env_cache"
    assert _disk_cache_dir() == data / "cache/maafw_interface_loader"
    assert default_agent_constraint_dir() == data / "maafw_agent_constraints"
    assert state.default_cache_root() == data / "maafw_update_cache"
    assert state.default_project_lock_root() == data / "maafw_project_locks"
    assert state.default_operation_root() == root
    bucket = project_state_dir_for(view)
    assert bucket.parent == data / "maafw_project_state"
    saved = bucket / "local-modified/file"
    saved.parent.mkdir(parents=True)
    saved.touch()
    assert _recorded_update_manifest(view, None) == {"file": "aaaa"}
    assert _discard_view_baseline(view, None)
    assert saved.exists() and not record.exists()
    root.rmdir()
    assert project_state_dir_for(view) == bucket
    assert not (tmp_path / "cache").exists()
    assert not (tmp_path / "state").exists()


def test_custom_operation_directory_uses_working_root_for_view_identity(
    tmp_path, monkeypatch
):
    from maafw_project_update.core.project_update import project_state_dir_for

    monkeypatch.chdir(tmp_path)
    operations = tmp_path / "operations"
    old = tmp_path / "data/mfw/1234567890ab"
    new = tmp_path / "cache/mfw/1234567890ab"
    assert project_state_dir_for(
        old, operation_root=operations
    ) == project_state_dir_for(new, operation_root=operations)


def test_old_host_sweeps_jobs_even_with_existing_temp_directory(tmp_path, monkeypatch):
    import os
    import sys
    from types import SimpleNamespace

    from maafw_project_update.execution.host.plan_run import sweep_legacy_runner_jobs

    config = SimpleNamespace(work_path=tmp_path, temp_path=tmp_path / "temp")
    monkeypatch.setitem(
        sys.modules, "auto_mas_core.host.core", SimpleNamespace(Config=config)
    )
    for name in ("data", "runtime", "temp"):
        job = tmp_path / name / "maafw_runner_jobs/maafw-runner-job-old.json"
        job.parent.mkdir(parents=True)
        job.touch()
        os.utime(job, (1, 1))
    recent = job.with_name("maafw-runner-job-recent.json")
    recent.touch()
    sweep_legacy_runner_jobs()
    assert not list(tmp_path.rglob("maafw-runner-job-old.json"))
    assert recent.is_file()


def test_clone_succeeds_when_old_baseline_is_locked(tmp_path, monkeypatch):
    from maafw_project_update.host import embedded_project

    source = "12345678-90ab-4cde-8000-123456789abc"
    target = "90123456-78ab-4cde-8000-123456789abc"
    view = embedded_project_dir(source, tmp_path)
    view.mkdir(parents=True)
    (view / "interface.json").write_text("{}")

    def locked(*args):
        raise PermissionError("locked")

    monkeypatch.setattr(embedded_project, "discard_copy_update_baseline", locked)
    assert embedded_project.clone_embedded_copy(source, target, tmp_path)
    assert (embedded_project_dir(target, tmp_path) / "interface.json").is_file()
