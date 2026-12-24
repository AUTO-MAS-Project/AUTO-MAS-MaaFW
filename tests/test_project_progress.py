"""项目更新使用插件任务组，HTTP 客户端离开后仍可回放进度。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("auto_mas_core", reason="作业生命周期测试需要 AUTO-MAS 宿主和 SDK")

from app.core.background_tasks import BackgroundTaskRegistry
from app.plugin.services import ServiceRegistry
from maafw_project_update.api import agent_env, routes, update, update_job
from maafw_project_update.api.common import MaaFWApiReply
from maafw_project_update.core.project_update import ALERT_LOG_PREFIX
from maafw_project_update.host import agent_env_client
from maafw_project_update.plugin import NO_CLEANUP_ENV, Plugin


def _setup(monkeypatch):
    monkeypatch.setenv(NO_CLEANUP_ENV, "1")
    registry = BackgroundTaskRegistry()
    group = registry.register_group("project-updates", max_running=1, max_retained=1)
    plugin = Plugin()
    plugin.bind_services(ServiceRegistry())
    plugin.bind_background_tasks(group)
    script = SimpleNamespace(owner_name="owner")
    monkeypatch.setattr(update_job, "maafw_managed", lambda script_id: script)
    return plugin, registry, script


async def _apply(script_id="demo"):
    return await routes.update_maafw_project(
        routes.MaaFWProjectUpdateIn(scriptId=script_id, action="apply")
    )


async def _snapshot(wait=False):
    result = await routes.get_maafw_project_update_job(
        routes.MaaFWProjectUpdateJobIn(scriptId="demo", wait=wait)
    )
    return result.data


@pytest.mark.asyncio
async def test_job_progress_survives_disconnect_and_resets_on_disable(monkeypatch):
    plugin, registry, script = _setup(monkeypatch)
    started, resume = asyncio.Event(), asyncio.Event()
    panels = []

    async def work(script_id, action):
        panel = update._UpdatePanel(script_id)
        panels.append(panel)
        await asyncio.to_thread(panel.publish, panel.tracker.checking("started"))
        started.set()
        await resume.wait()
        panel.finished(success=True, message="done")
        return MaaFWApiReply(message="done")

    monkeypatch.setattr(update, "update_project", work)
    await plugin.on_enable()
    request = asyncio.create_task(_apply())
    try:
        await asyncio.wait_for(started.wait(), 3)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        assert await plugin.teardown_blockers()
        # 同一脚本的独立检查没有当前作业，不能把它的终态记进正在应用的更新。
        update._UpdatePanel("demo").finished(success=False, message="unrelated")
        snapshot = await _snapshot()
        assert snapshot.state == "running"
        assert [event.message for event in snapshot.events] == ["started"]
        script.owner_name = "new_owner"
        assert (await _snapshot()).state == "idle"
        assert (await _apply()).code == 409
        script.owner_name = "owner"
        assert (await _apply("other")).code == 503
        assert (await update_job.project_update_job("other")).data.state == "idle"

        second = asyncio.create_task(_apply())
        await asyncio.sleep(0)
        resume.set()
        finished = await asyncio.wait_for(_snapshot(wait=True), 3)
        reply = await asyncio.wait_for(second, 3)
        assert len(panels) == 1
        assert reply.jobId == snapshot.jobId == finished.jobId
        assert finished.state == "finished"
        assert finished.result.code == 200 and finished.result.message == "done"
        assert [event.message for event in finished.events] == ["started", "done"]
        await asyncio.to_thread(panels[0].send_update_log, "late")
        assert (await _snapshot()).events == finished.events
        assert not await plugin.teardown_blockers()
    finally:
        resume.set()
        await registry.shutdown(timeout=3)
        await plugin.on_disable()
        await asyncio.gather(request, return_exceptions=True)
    assert (await _snapshot()).state == "idle"


@pytest.mark.asyncio
async def test_editor_check_returns_events_without_touching_the_running_apply(
    monkeypatch,
):
    plugin, registry, _ = _setup(monkeypatch)
    started, resume = asyncio.Event(), asyncio.Event()

    async def work(script_id, action):
        panel = update._UpdatePanel(script_id)
        panel.publish(panel.tracker.checking(action))
        if action == "apply":
            started.set()
            await resume.wait()
        else:
            # 日志从工作线程里来
            await asyncio.to_thread(
                panel.send_update_log, f"{ALERT_LOG_PREFIX}版本号发错"
            )
        panel.finished(success=True, message=f"{action} done")
        return MaaFWApiReply(message=f"{action} done")

    monkeypatch.setattr(update, "update_project", work)
    await plugin.on_enable()
    apply = asyncio.create_task(
        plugin.editor_update({"script_id": "demo", "action": "apply"})
    )
    try:
        await asyncio.wait_for(started.wait(), 3)
        apply.cancel()
        with pytest.raises(asyncio.CancelledError):
            await apply

        check = await plugin.editor_update({"script_id": "demo", "action": "check"})
        assert check["ok"] and check["message"] == "check done"
        assert check["job_id"] is None
        assert [(item["stage"], item["logLevel"]) for item in check["events"]] == [
            ("checking", None),
            ("log", "alert"),
            ("completed", None),
        ]
        assert check["events"][1]["log"] == "版本号发错"

        # 页面断开后从 manual_job 接回，检查的过程没有混进来
        job = (await plugin.editor_update_job({"script_id": "demo"}))["data"]
        assert job["state"] == "running" and job["jobId"]
        assert [item["message"] for item in job["events"]] == ["apply"]
        resume.set()
        await _snapshot(wait=True)
        job = (await plugin.editor_update_job({"script_id": "demo"}))["data"]
        assert job["state"] == "finished"
        assert job["result"]["message"] == "apply done"
    finally:
        resume.set()
        await registry.shutdown(timeout=3)
        await plugin.on_disable()
        await asyncio.gather(apply, return_exceptions=True)


@pytest.mark.asyncio
async def test_teardown_signals_the_running_update(monkeypatch):
    plugin, registry, _ = _setup(monkeypatch)
    started, resume = asyncio.Event(), asyncio.Event()
    panels = []

    async def work(script_id, action):
        panels.append(update._UpdatePanel(script_id))
        started.set()
        await resume.wait()
        return MaaFWApiReply.error(400, "stopped")

    monkeypatch.setattr(update, "update_project", work)
    await plugin.on_enable()
    request = asyncio.create_task(_apply())
    try:
        await asyncio.wait_for(started.wait(), 3)
        assert not panels[0].cancel_event.is_set()
        await plugin.on_teardown()
        assert panels[0].cancel_event.is_set()
        assert (await _snapshot()).state == "idle"
        resume.set()
        assert (await request).code == 400
        assert (await _snapshot()).state == "idle"
    finally:
        resume.set()
        await registry.shutdown(timeout=3)
        await asyncio.gather(request, return_exceptions=True)


@pytest.mark.asyncio
async def test_background_shutdown_drains_writes_before_teardown(monkeypatch):
    plugin, registry, _ = _setup(monkeypatch)
    started, stop_seen, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def work(script_id, action):
        panel = update._UpdatePanel(script_id)
        started.set()
        if await asyncio.to_thread(panel.cancel_event.wait, 3):
            stop_seen.set()
        await release.wait()
        return MaaFWApiReply.error(400, "stopped")

    monkeypatch.setattr(update, "update_project", work)
    await plugin.on_enable()
    request = asyncio.create_task(_apply())
    try:
        await asyncio.wait_for(started.wait(), 3)
        # 真实宿主先关闭后台组，再调用 on_teardown。
        drain = asyncio.create_task(registry.shutdown(timeout=5))
        await asyncio.wait_for(stop_seen.wait(), 3)
        assert not request.done() and not drain.done()
        assert await plugin.teardown_blockers()
        release.set()
        assert await drain
        assert (await request).message == update_job.UPDATE_INTERRUPTED
        assert (await _snapshot()).state == "finished"
    finally:
        release.set()
        await registry.shutdown(timeout=3)
        await plugin.on_teardown()
        await asyncio.gather(request, return_exceptions=True)


@pytest.mark.asyncio
async def test_environment_response_keeps_stage_messages_without_repeating_ticks(
    monkeypatch, tmp_path
):
    async def prepare(family, request, *, on_event):
        for percent in (10, 20, 30):
            on_event(
                {
                    "type": "progress",
                    "data": {
                        "stage": "download",
                        "message": "fetch",
                        "percent": percent,
                    },
                }
            )
        on_event({"type": "log", "message": "install"})
        return {"ok": True, "environment": {}}

    monkeypatch.setattr(
        agent_env, "maafw_effective_root", AsyncMock(return_value=(tmp_path, ""))
    )
    monkeypatch.setattr(agent_env, "load_interface_model_cached", lambda path: object())
    monkeypatch.setattr(agent_env_client, "call", AsyncMock(return_value={"ok": True}))
    monkeypatch.setattr(agent_env_client, "run_job", prepare)
    progress = []
    result = await agent_env.prepare_agent_env(
        None, str(tmp_path), True, on_progress=progress.append
    )
    assert result.code == 200
    assert result.data.logs == ["fetch", "install"]
    # 编辑页要逐条百分比，日志行与回包里的一致
    assert [item["percent"] for item in progress if item["stage"] == "download"] == [
        10,
        20,
        30,
    ]
    assert [item["log"] for item in progress if item["stage"] == "log"] == [
        "fetch",
        "install",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("closing", ["on_disable", "on_teardown"])
async def test_idle_maintenance_releases_background_group(monkeypatch, closing):
    """等属主、等次日清理时可拆卸，实际写入中必须等待，退出后不得再次启动。"""
    from maafw_project_update import plugin as provider
    from maafw_project_update.host import maintenance

    plugin, registry, _ = _setup(monkeypatch)
    monkeypatch.delenv(NO_CLEANUP_ENV)
    ready, started, resume = asyncio.Event(), asyncio.Event(), asyncio.Event()
    service = AsyncMock()
    service.migration_deferred = True

    async def migrate():
        if started.is_set():
            service.migration_deferred = False
            return
        started.set()
        await resume.wait()

    service.migrate_embedded_copies_to_payloads.side_effect = migrate
    monkeypatch.setattr(maintenance, "MaaFWMaintenanceService", lambda **kw: service)
    monkeypatch.setattr(provider, "managed_configs_loaded", ready.is_set)
    monkeypatch.setattr(provider.owners, "registered_owners", lambda: ("demo",))
    monkeypatch.setattr(provider, "_LOADED_POLL_SECONDS", 0.01)
    monkeypatch.setattr(provider, "_OWNER_SETTLE_SECONDS", 0.02)
    monkeypatch.setattr(provider, "_NATIVE_LOG_INTERVAL_SECONDS", 0.05)
    group = plugin.background_tasks
    await plugin.on_enable()
    try:
        await asyncio.sleep(0)
        assert await group.drain(timeout=0)
        ready.set()
        await asyncio.wait_for(started.wait(), 2)
        assert not await group.drain(timeout=0)
        resume.set()
        assert await group.drain(timeout=1)
        async with asyncio.timeout(2):
            while service.clean_native_debug_logs.await_count < 2:
                await asyncio.sleep(0.01)
        assert await group.drain(timeout=0)
        assert service.migrate_embedded_copies_to_payloads.await_count == 2
    finally:
        resume.set()
        await getattr(plugin, closing)()
        calls = service.clean_native_debug_logs.await_count
        await asyncio.sleep(0.1)
        await registry.shutdown(timeout=3)
    assert service.clean_native_debug_logs.await_count == calls


@pytest.mark.asyncio
async def test_teardown_waits_for_maintenance_and_does_not_reschedule(monkeypatch):
    from maafw_project_update import plugin as provider
    from maafw_project_update.host import maintenance, service_slot

    plugin, registry, _ = _setup(monkeypatch)
    monkeypatch.delenv(NO_CLEANUP_ENV)
    started, resume = asyncio.Event(), asyncio.Event()
    service = AsyncMock()
    service.migration_deferred = False

    async def clean():
        started.set()
        await resume.wait()

    service.clean_native_debug_logs.side_effect = clean
    monkeypatch.setattr(maintenance, "MaaFWMaintenanceService", lambda **kw: service)
    monkeypatch.setattr(provider, "managed_configs_loaded", lambda: True)
    monkeypatch.setattr(provider.owners, "registered_owners", lambda: ("demo",))
    monkeypatch.setattr(provider, "_NATIVE_LOG_INTERVAL_SECONDS", 0.01)
    await plugin.on_enable()
    try:
        await asyncio.wait_for(started.wait(), 2)
        closing = asyncio.create_task(plugin.on_teardown())
        await asyncio.sleep(0)
        assert not closing.done()
        assert service_slot.resolver() is plugin.services
        resume.set()
        await asyncio.wait_for(closing, 2)
        assert service_slot.resolver() is None
        await asyncio.sleep(0.05)
        service.clean_native_debug_logs.assert_awaited_once()
    finally:
        resume.set()
        await registry.shutdown(timeout=3)
