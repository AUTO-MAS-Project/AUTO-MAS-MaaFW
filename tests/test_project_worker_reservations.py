"""工作任务创建失败或者中途取消时，项目预约只交回一次。"""

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from app.plugin.services import ServiceRegistry
from app.plugin.types import LifecycleContext, PluginState
from maafw_interface.host import services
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
        return services.Reply.from_result(
            {"ok": True, "job_id": "open", "reservation_id": "token"}, name=name
        )

    with monkeypatch.context() as patch:
        patch.setattr(asyncio, "create_task", _reject_task)
        reason = await services.open_project(
            SimpleNamespace(call=call), {"script_id": "test"}, inside=AsyncMock()
        )
    assert "未能创建工作任务" in reason
    assert calls == [
        services.PROJECT_OPEN,
        services.PROJECT_RUN_RELEASE,
        "maafw.job.v2.close",
    ]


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
async def test_release_waits_for_scope_and_keeps_unconfirmed_view(
    monkeypatch, tmp_path, project
):
    from maafw_project_update.host import embedded_project

    monkeypatch.setattr(embedded_project, "embedded_project_dir", lambda _: tmp_path)
    scope = SimpleNamespace(
        closed=True, requested=True, cleanup_failed=False, finished=asyncio.Event()
    )
    monkeypatch.setattr(project.execution, "_process_scope", lambda: scope)
    reply = await project.reserve_project({"script_id": "demo"})
    key = reply["reservation_id"]
    account = project.execution._accounts[key]
    monkeypatch.setattr(
        account.pretasks, "exit_confirmation", lambda: AsyncMock(return_value=False)
    )
    try:
        assert not (await project.release_project({"reservation_id": key}))["released"]
        assert project_path.is_project_path_reserved(tmp_path)
        scope.finished.set()
        with pytest.raises(RuntimeError, match="退出未确认"):
            await project.reservations[key].cleanup
        result = await project.release_project({"reservation_id": key})
        assert result["code"] == "stop_unconfirmed"
        assert project_path.is_project_path_reserved(tmp_path)
    finally:
        project_path.release_project_path_sync(key)


@pytest.mark.asyncio
@pytest.mark.parametrize("cleanup_failed", [False, True])
async def test_host_stop_does_not_cancel_reservation_cleanup(
    monkeypatch, tmp_path, project, cleanup_failed
):
    """宿主停止会取消作用域内残留的任务，等 finished 的预约收尾不能跟着被取消。"""
    from app.task.script_expander import ScriptExpander
    from app.utils.common.process.scope import TaskProcessScope, current_process_scope
    from maafw_project_update.host import embedded_project

    monkeypatch.setattr(embedded_project, "embedded_project_dir", lambda _: tmp_path)
    scope = TaskProcessScope()
    token = current_process_scope.set(scope)
    key = None
    try:
        key = (await project.reserve_project({"script_id": "demo"}))["reservation_id"]
        await scope.run_checks()
        reply = await project.release_project({"reservation_id": key})
        assert reply == {"ok": True, "released": False}
        await scope.force_close()
        scope.cleanup_failed = cleanup_failed
        cleanup = project.reservations[key].cleanup
        ScriptExpander._finish_plugin_scope(scope)
        await asyncio.wait({cleanup}, timeout=3)
        await asyncio.sleep(0)
        assert not cleanup.cancelled()
        # 进程清理没确认时照旧保留占用
        assert project_path.is_project_path_reserved(tmp_path) is cleanup_failed
    finally:
        current_process_scope.reset(token)
        project_path.release_project_path_sync(key)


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


@pytest.mark.asyncio
async def test_v2_cancel_release_and_reenter(monkeypatch, project, tmp_path):
    """从专项的客户端经过实际服务表。退出完成前保持占用，旧预约无法释放新任务。"""
    from maafw_project_update.host import embedded_project

    monkeypatch.setattr(embedded_project, "embedded_project_dir", lambda _: tmp_path)
    calls = []

    def require(name):
        calls.append(name)
        return getattr(project, project.provides_services[name])

    client = services.ServiceClient(SimpleNamespace(require=require))
    reserved = await client.call(services.PROJECT_RUN_RESERVE, {"script_id": "demo"})
    key = reserved["reservation_id"]
    lease = {"reservation_id": key}
    entered = asyncio.Event()

    async def hold(_request):
        entered.set()
        await asyncio.Event().wait()

    account = project.execution._accounts[key]
    monkeypatch.setattr(account.pretasks, "run", hold)
    operation = client.operation(services.RUNNER_PRETASK, wait=0.05)
    request = services.pretask_request(
        account=key,
        project_path=tmp_path,
        pretasks=[],
        run_time_limit_minutes=None,
        plan_env={},
        extra_env={},
        secrets=[],
    )
    task = asyncio.create_task(operation.run(request))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        assert (
            await client.call(services.PROJECT_RUN_RESERVE, {"script_id": "other"})
        ).skipped
        operation.stop()
        result = await asyncio.wait_for(task, 3)
        assert result.code == "cancelled"
        assert not project._handles.jobs()
        assert (await client.call(services.RUNNER_FINISH, lease)).ok
        assert project_path.is_project_path_reserved(tmp_path)
        assert (await client.call(services.PROJECT_RUN_RELEASE, lease))["released"]
        assert {"maafw.job.v2.poll", "maafw.job.v2.stop", "maafw.job.v2.close"} <= set(
            calls
        )
        next_lease = await client.call(
            services.PROJECT_RUN_RESERVE, {"script_id": "other", "purpose": "restore"}
        )
        next_key = next_lease["reservation_id"]
        assert next_key != key
        try:
            assert (await client.call(services.PROJECT_RUN_RELEASE, lease))["released"]
            assert (
                await client.call(services.RUNNER_PRETASK, request)
            ).code == "unknown_reservation"
            assert project_path.is_project_path_reserved(tmp_path)
        finally:
            await client.call(
                services.PROJECT_RUN_RELEASE, {"reservation_id": next_key}
            )
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        project_path.release_project_path_sync(key)
    assert not project_path.is_project_path_reserved(tmp_path)
