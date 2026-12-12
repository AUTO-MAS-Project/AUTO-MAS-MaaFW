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
    result = await agent_env.prepare_agent_env(None, str(tmp_path), True)
    assert result.code == 200
    assert result.data.logs == ["fetch", "install"]
