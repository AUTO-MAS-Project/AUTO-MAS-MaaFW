"""扫描选项的链接越界降级与缓存恢复。"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from maafw_interface.interface import (
    MaaFWInterfaceLoadError,
    load_interface_model_cached,
)


@pytest.mark.parametrize("resolve_denied", [False, True])
def test_rejected_scan_link_is_not_enumerated_and_recovers(
    tmp_path, monkeypatch, resolve_denied
):
    monkeypatch.chdir(tmp_path)
    project = tmp_path / "project"
    external = tmp_path / "external"
    project.mkdir()
    external.mkdir()
    (external / "private.json").write_text("{}", encoding="utf-8")
    link = project / "teams"
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(external)],
            capture_output=True,
            check=True,
        )
    else:
        link.symlink_to(external, target_is_directory=True)
    interface = {
        "interface_version": 2,
        "name": "scan test",
        "task": [{"name": "Run", "entry": "Run", "option": ["team"]}],
        "option": {
            "team": {
                "type": "scan_select",
                "scan_dir": "teams",
                "scan_filter": "*.json",
            }
        },
    }
    (project / "interface.json").write_text(json.dumps(interface), encoding="utf-8")
    original_glob = Path.glob
    original_resolve = Path.resolve
    original_stat = Path.stat
    external_scans = []

    def guarded_resolve(path, *args, **kwargs):
        if path == link and resolve_denied:
            error = OSError("系统拒绝解析装入点")
            error.winerror = 448
            raise error
        return original_resolve(path, *args, **kwargs)

    def guarded_stat(path, *args, **kwargs):
        if path == link and kwargs.get("follow_symlinks", True):
            raise AssertionError("被拒绝的路径只能读取链接自身属性")
        return original_stat(path, *args, **kwargs)

    def guarded_glob(path, pattern, *args, **kwargs):
        if path.resolve().is_relative_to(external.resolve()):
            external_scans.append(path)
            raise AssertionError("不能枚举被拒绝的外部目录")
        return original_glob(path, pattern, *args, **kwargs)

    monkeypatch.setattr(Path, "glob", guarded_glob)
    monkeypatch.setattr(Path, "resolve", guarded_resolve)
    monkeypatch.setattr(Path, "stat", guarded_stat)
    try:
        first = load_interface_model_cached(project)
        assert first.task[0].name == "Run"
        assert first.option["team"].cases == []
        second = load_interface_model_cached(project)
        assert second.option["team"].cases == []
        assert not external_scans
    finally:
        if os.name == "nt":
            os.rmdir(link)
        else:
            link.unlink()
    resolve_denied = False
    monkeypatch.setattr(Path, "stat", original_stat)
    link.mkdir()
    (link / "available.json").write_text("{}", encoding="utf-8")
    restored = load_interface_model_cached(project)
    assert len(restored.option["team"].cases) == 1
    assert restored.option["team"].cases[0].name == "available.json"


@pytest.mark.parametrize("disk_cache", [False, True])
@pytest.mark.parametrize("resolve_denied", [False, True])
def test_cached_scan_directory_rechecks_scope(
    tmp_path, monkeypatch, disk_cache, resolve_denied
):
    from maafw_interface.interface import loader

    monkeypatch.chdir(tmp_path)
    project = tmp_path / "project"
    external = tmp_path / "external"
    project.mkdir()
    external.mkdir()
    (external / "private.json").write_text("{}", encoding="utf-8")
    scan = project / "teams"
    scan.mkdir()
    native = scan / "available.json"
    native.write_text("{}", encoding="utf-8")
    (project / "interface.json").write_text(
        json.dumps(
            {
                "interface_version": 2,
                "name": "scan test",
                "task": [{"name": "Run", "entry": "Run", "option": ["team"]}],
                "option": {
                    "team": {
                        "type": "scan_select",
                        "scan_dir": "teams",
                        "scan_filter": "*.json",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    first = load_interface_model_cached(project)
    assert first.option["team"].cases[0].name == "available.json"
    native.unlink()
    scan.rmdir()
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(scan), str(external)],
            capture_output=True,
            check=True,
        )
    else:
        scan.symlink_to(external, target_is_directory=True)
    original_resolve = Path.resolve
    original_glob = Path.glob
    external_scans = []

    def guarded_resolve(path, *args, **kwargs):
        if path == scan and resolve_denied:
            error = OSError("系统拒绝解析装入点")
            error.winerror = 448
            raise error
        return original_resolve(path, *args, **kwargs)

    def guarded_glob(path, pattern, *args, **kwargs):
        if original_resolve(path).is_relative_to(external):
            external_scans.append(path)
            raise AssertionError("不能经旧缓存枚举项目外的目录")
        return original_glob(path, pattern, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", guarded_resolve)
    monkeypatch.setattr(Path, "glob", guarded_glob)
    if disk_cache:
        loader._interface_cache.clear()
    try:
        second = load_interface_model_cached(project)
        assert second.task[0].name == "Run"
        assert second.option["team"].cases == []
        assert not external_scans
    finally:
        if os.name == "nt":
            os.rmdir(scan)
        else:
            scan.unlink()
    resolve_denied = False
    scan.mkdir()
    native.write_text("{}", encoding="utf-8")
    restored = load_interface_model_cached(project)
    assert restored.option["team"].cases[0].name == "available.json"


def test_scan_link_to_project_root_loads_and_caches(tmp_path, monkeypatch):
    from maafw_interface.interface import loader

    monkeypatch.chdir(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    link = project / "teams"
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(project)],
            capture_output=True,
            check=True,
        )
    else:
        link.symlink_to(project, target_is_directory=True)
    (project / "available.json").write_text("{}", encoding="utf-8")
    (project / "interface.json").write_text(
        json.dumps(
            {
                "interface_version": 2,
                "name": "scan root test",
                "task": [{"name": "Run", "entry": "Run", "option": ["team"]}],
                "option": {
                    "team": {
                        "type": "scan_select",
                        "scan_dir": "teams",
                        "scan_filter": "available*.json",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    try:
        for disk_cache in (False, False, True):
            if disk_cache:
                loader._interface_cache.clear()
            loaded = load_interface_model_cached(project)
            assert loaded.task[0].name == "Run"
            assert [case.name for case in loaded.option["team"].cases] == [
                "available.json"
            ]
    finally:
        if os.name == "nt":
            os.rmdir(link)
        else:
            link.unlink()


def test_import_link_outside_project_is_still_rejected(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    project = tmp_path / "project"
    external = tmp_path / "external"
    project.mkdir()
    external.mkdir()
    (external / "fragment.json").write_text('{"task": []}', encoding="utf-8")
    link = project / "outside"
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(external)],
            capture_output=True,
            check=True,
        )
    else:
        link.symlink_to(external, target_is_directory=True)
    (project / "interface.json").write_text(
        '{"interface_version": 2, "import": ["outside/fragment.json"]}',
        encoding="utf-8",
    )
    try:
        with pytest.raises(MaaFWInterfaceLoadError):
            load_interface_model_cached(project)
    finally:
        if os.name == "nt":
            os.rmdir(link)
        else:
            link.unlink()
