"""同一路径在主机、分身和同一事件循环中只授予一次。"""

import asyncio
import os
import subprocess
import sys

import pytest
from maafw_project_update.core.project_update import state
from maafw_project_update.host import project_path as views


@pytest.mark.asyncio
async def test_stale_release_does_not_unlock_new_owner(monkeypatch, tmp_path):
    monkeypatch.setattr(state, "default_project_lock_root", lambda: tmp_path / "locks")
    path = tmp_path / "project"
    one, two = await asyncio.gather(
        views.try_reserve_project_path(path), views.try_reserve_project_path(path / ".")
    )
    assert one and two is None
    await views.release_project_path(one)
    current = views.try_reserve_project_path_sync(path)
    assert current and current != one
    try:
        await views.release_project_path(one)
        assert views.try_reserve_project_path_sync(path) is None
    finally:
        views.release_project_path_sync(current)


def test_child_process_cannot_enter_reserved_view(monkeypatch, tmp_path):
    path = tmp_path / "project"
    locks = tmp_path / "locks"
    monkeypatch.setattr(state, "default_project_lock_root", lambda: locks)
    code = """
from pathlib import Path
import sys
from maafw_project_update.core.project_update import state
state.default_project_lock_root = lambda: Path(sys.argv[1])
try:
    with state.project_lock(Path(sys.argv[2]), timeout=0):
        print("free")
except TimeoutError:
    print("occupied")
"""

    def probe():
        return subprocess.check_output(
            [sys.executable, "-B", "-c", code, str(locks), str(path)],
            env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
            timeout=20,
            text=True,
        ).strip()

    token = views.try_reserve_project_path_sync(path)
    assert token
    try:
        assert probe() == "occupied"
    finally:
        views.release_project_path_sync(token)
    assert probe() == "free"


@pytest.mark.asyncio
@pytest.mark.parametrize("delivered", [False, True])
async def test_open_reservation_transfer(monkeypatch, tmp_path, delivered):
    from maafw_project_update.host.operations import Operations, Reservation
    from maafw_project_update.host.project_services import ProjectServices

    class Project(Operations, ProjectServices):
        pass

    server = Project()
    monkeypatch.setattr(state, "default_project_lock_root", lambda: tmp_path / "locks")
    path = tmp_path / "view"
    token = views.try_reserve_project_path_sync(path)

    async def prepare(job):
        return {"ok": True}

    key = server._handles.start("open", prepare)["handle"]
    server._open_keys[key] = token
    server.reservations[token] = Reservation("owner", "open")
    await server._handles.lookup(key).task
    if delivered:
        assert (await server.poll_job({"job_id": key}))["done"]
    await server.close_job({"job_id": key})
    if delivered:
        assert views.try_reserve_project_path_sync(path) is None
        await server.release_project({"reservation_id": token})
    assert token not in server.reservations
    again = views.try_reserve_project_path_sync(path)
    assert again
    views.release_project_path_sync(again)
