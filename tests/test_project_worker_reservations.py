"""工作任务创建失败或者中途取消时，项目预约只交回一次。"""

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from app.plugin.services import ServiceRegistry
from app.plugin.types import LifecycleContext, PluginState
from maafw_adapter_kit import services
from maafw_project_update import plugin as project_plugin
from maafw_project_update.host import (
    env_confirm,
    project_path,
    project_session,
    service_slot,
    view_update,
)


def _reject_task(_work):
    raise RuntimeError("未能创建工作任务")


@pytest.mark.asyncio
async def test_open_releases_handle_if_task_creation_fails(monkeypatch):
    calls = []

    async def call(name, payload):
        calls.append(name)
        return services.Reply.from_result({"ok": True, "handle": "open"}, name=name)

    with monkeypatch.context() as patch:
        patch.setattr(asyncio, "create_task", _reject_task)
        reason = await services.open_project(
            SimpleNamespace(call=call), {"script_id": "test"}, inside=AsyncMock()
        )
    assert "未能创建工作任务" in reason
    assert calls == [f"{services.PROJECT_OPEN}_start", services.PROJECT_OPEN_RELEASE]


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["resolver", "task_factory"])
async def test_environment_setup_failure_releases_view(monkeypatch, tmp_path, stage):
    session = project_session.MaaFWProjectSession(
        lambda event: None, members=lambda: [], display_name=str
    )
    request = project_session.MaaFWProjectRequest(script_id="demo")
    monkeypatch.setattr(
        project_session, "resolve_maafw_project_root", lambda *_: tmp_path
    )
    monkeypatch.setattr(
        project_session, "_update_proxy", lambda _: SimpleNamespace(url="")
    )

    def resolve():
        if stage == "resolver":
            raise RuntimeError("准备服务不可用")
        return lambda *args, **kwargs: False

    monkeypatch.setattr(env_confirm, "resolve_prepare_environment", resolve)
    with monkeypatch.context() as patch:
        if stage == "task_factory":
            patch.setattr(asyncio, "create_task", _reject_task)
        notice = await session.confirm_environment(request, "BeforeRun")
    assert session.outcome == "failed" and notice is not None
    assert not project_path.is_project_path_reserved(tmp_path)


@pytest.mark.asyncio
async def test_release_error_is_reported_after_scope_stops(monkeypatch):
    finished = asyncio.Event()
    errors = []
    retained = set()

    def retain(task):
        retained.add(task)
        task.add_done_callback(retained.discard)

    async def release(*args, **kwargs):
        raise RuntimeError("交回服务故障")

    monkeypatch.setattr(services, "logger", SimpleNamespace(warning=errors.append))
    scope = SimpleNamespace(
        requested=True, cleanup_failed=False, finished=finished, retain_worker=retain
    )
    await services.release_run_reservation(
        SimpleNamespace(call=release), "demo", scope=scope, account=None
    )
    assert retained
    finished.set()
    async with asyncio.timeout(2):
        while retained:
            await asyncio.sleep(0)
    assert any("交回服务故障" in error for error in errors)


@pytest.fixture
def project(monkeypatch, tmp_path):
    monkeypatch.setenv(project_plugin.NO_CLEANUP_ENV, "1")
    monkeypatch.setattr(
        view_update, "embedded_project_dir", lambda script_id, _: tmp_path / script_id
    )
    plugin = project_plugin.Plugin()
    plugin.bind_services(ServiceRegistry())
    return plugin


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["disable", "teardown", "rollback"])
async def test_confirmations_stop_before_unbind(monkeypatch, project, tmp_path, stage):
    started, exited = threading.Event(), threading.Event()
    member = SimpleNamespace(script_id="one", name="demo", proxy_url="")

    def prepare(root, cancel, *args, **kwargs):
        started.set()
        if cancel.wait(3) and service_slot.resolver() is project.services:
            exited.set()

    monkeypatch.setattr(env_confirm, "resolve_prepare_environment", lambda: prepare)
    await project.on_enable()
    try:
        view_update.confirm_environments_in_background([member])
        assert await asyncio.to_thread(started.wait, 1)
        assert await project.teardown_blockers()
        if stage == "teardown":
            await project.on_teardown()
        elif stage == "rollback":
            await project.on_fail_cleanup(
                PluginState.ENABLING, LifecycleContext.NORMAL, RuntimeError("挂载失败")
            )
        else:
            await project.on_disable()
        assert exited.is_set()
        assert service_slot.resolver() is None
        assert not await project.teardown_blockers()
        assert not project_path.is_project_path_reserved(tmp_path / "one")
    finally:
        await project.on_disable()


@pytest.mark.asyncio
async def test_timeout_keeps_reservation_and_prevents_reenable(
    monkeypatch, project, tmp_path
):
    started, release = threading.Event(), threading.Event()
    member = SimpleNamespace(script_id="one", name="demo", proxy_url="")
    view = tmp_path / member.script_id

    def stubborn_worker(*args, **kwargs):
        started.set()
        release.wait(5)

    monkeypatch.setattr(
        env_confirm, "resolve_prepare_environment", lambda: stubborn_worker
    )
    await project.on_enable()
    try:
        view_update.confirm_environments_in_background([member])
        assert await asyncio.to_thread(started.wait, 1)
        with monkeypatch.context() as patch:
            patch.setattr(project_plugin, "TEARDOWN_WAIT_SECONDS", 0.02)
            with pytest.raises(TimeoutError):
                await project.on_disable()
        assert await project.teardown_blockers()
        assert project_path.is_project_path_reserved(view)
        assert service_slot.resolver() is project.services
        replacement = project_plugin.Plugin()
        replacement.bind_services(ServiceRegistry())
        with pytest.raises(RuntimeError, match="仍在收尾"):
            await replacement.on_enable()
        assert service_slot.resolver() is project.services
    finally:
        release.set()
        await project.on_disable()
    assert not project_path.is_project_path_reserved(view)
    await replacement.on_enable()
    try:
        assert service_slot.resolver() is replacement.services
    finally:
        await replacement.on_disable()


@pytest.mark.asyncio
async def test_confirm_thread_start_failure_releases_all_handed_keys(
    monkeypatch, project, tmp_path
):
    def reject(thread):
        raise RuntimeError("无法启动确认线程")

    await project.on_enable()
    members = [SimpleNamespace(script_id=name) for name in ("one", "two")]
    held = {
        m.script_id: project_path.try_reserve_project_path_sync(tmp_path / m.script_id)
        for m in members
    }
    try:
        with monkeypatch.context() as patch:
            patch.setattr(threading.Thread, "start", reject)
            with pytest.raises(RuntimeError, match="无法启动确认线程"):
                view_update.confirm_environments_in_background(members, held=held)
        assert not await project.teardown_blockers()
        assert all(
            not project_path.is_project_path_reserved(tmp_path / m.script_id)
            for m in members
        )
    finally:
        await project.on_disable()
