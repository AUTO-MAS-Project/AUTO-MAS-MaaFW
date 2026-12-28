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
    assert _recorded_update_manifest(view, tmp_path) == {"file": "aabb"}
    assert _recorded_update_manifest(view.with_name("0123456789ab"), tmp_path) is None
