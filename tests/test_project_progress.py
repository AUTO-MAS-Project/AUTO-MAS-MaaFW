"""项目更新和导入经实际插件生命周期绑定宿主进度中继。"""

import asyncio

from app.core.ws import MainConnection
from app.plugin.services import ServiceRegistry
from app.plugin.ws_relay import PluginWsRelay
from maafw_project_update.api.embedded import _embedded_import_publisher
from maafw_project_update.api.update import _UpdatePanel
from maafw_project_update.plugin import NO_CLEANUP_ENV, Plugin


def test_project_progress_from_thread_stops_after_disable(monkeypatch):
    async def exercise():
        events = asyncio.Queue()

        async def send(message):
            events.put_nowait(message)
            return True

        monkeypatch.setattr(MainConnection, "send", send)
        monkeypatch.setenv(NO_CLEANUP_ENV, "1")
        plugin = Plugin()
        plugin.bind_services(ServiceRegistry())
        plugin.bind_ws_relay(PluginWsRelay("maafw_project_update", "MFW"))
        await plugin.on_enable()
        try:
            publish = _embedded_import_publisher("demo")
            await asyncio.to_thread(publish, "importing", "running", "start", 0)
            event = await asyncio.wait_for(events.get(), 2)
            assert (event["id"], event["type"]) == (
                "demo",
                "maafw.env-prepare.progress",
            )
            assert event["data"]["percent"] == 0

            _UpdatePanel("demo").finished(success=True, message="done")
            event = await asyncio.wait_for(events.get(), 2)
            assert event["type"] == "maafw.project-update.progress"
            assert event["data"]["message"] == "done"
        finally:
            await plugin.on_disable()
        await asyncio.to_thread(publish, "imported", "success", "late", 100)
        await asyncio.sleep(0)
        assert events.empty()

    asyncio.run(exercise())
