"""用宿主 SDK 验证项目更新插件登记的副本服务及其 HTTP 负载。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

pytest.importorskip("auto_mas_core", reason="副本服务测试需要 AUTO-MAS 宿主和 SDK 源码")

from app.plugin.services import ServiceRegistry
from auto_mas_core.host.models_schema import (
    MaaFWEmbeddedSourceItem,
    MaaFWEmbeddedStatusData,
)
from maafw_project_update.api import embedded, interface, routes
from maafw_project_update.api.common import MaaFWApiReply
from maafw_project_update.contract import PROJECT, SERVICE_NAMES
from maafw_project_update.plugin import Plugin

PROVIDER = "maafw_project_update"
LIST = f"{PROJECT}.list_embedded_sources"
CLONE = f"{PROJECT}.clone_embedded"
REIMPORT = f"{PROJECT}.reimport"
GET_ICON = f"{PROJECT}.get_icon"


def register_services(registry: ServiceRegistry) -> None:
    plugin = Plugin()
    plugin.bind_services(registry)
    assert set(plugin.provides_services) == set(SERVICE_NAMES)
    for name, method in plugin.provides_services.items():
        registry.register(name, getattr(plugin, method), owner=PROVIDER)


@pytest.fixture
def services() -> ServiceRegistry:
    registry = ServiceRegistry()
    register_services(registry)
    return registry


@pytest.mark.asyncio
@pytest.mark.parametrize("script_id", [None, "target"])
async def test_list_embedded_sources_matches_http(monkeypatch, services, script_id):
    item = MaaFWEmbeddedSourceItem(
        scriptId="source",
        name="托管",
        type="MaaFW",
        projectName="项目",
        version="1.0",
        busy=True,
    )
    handler = AsyncMock(return_value=MaaFWApiReply(data=[item]))
    monkeypatch.setattr(embedded, "list_embedded_sources", handler)
    request = {} if script_id is None else {"script_id": script_id}

    result = await services.get(LIST)(request)
    http = await routes.list_maafw_embedded_sources(
        routes.MaaFWEmbeddedSourcesIn(scriptId=script_id)
    )

    assert handler.await_args_list == [call(script_id), call(script_id)]
    assert result == {"ok": True, "data": http.model_dump(mode="json")["data"]}


@pytest.mark.asyncio
async def test_list_embedded_sources_without_owners(monkeypatch, services):
    monkeypatch.setattr(embedded.owners, "snapshot", lambda *, require_ready: None)
    assert await services.get(LIST)() == {"ok": True, "data": []}


@pytest.mark.asyncio
async def test_registered_services_disappear_on_disable(monkeypatch):
    monkeypatch.setattr(embedded.owners, "snapshot", lambda *, require_ready: None)
    registry = ServiceRegistry()

    # 宿主查询可选服务，并在缺席时用对应的 UI 回退。
    assert registry.get(LIST, []) == []
    assert registry.get(CLONE) is None
    assert registry.get(REIMPORT) is None
    assert registry.get(GET_ICON) is None

    register_services(registry)
    assert await registry.get(LIST)() == {"ok": True, "data": []}
    assert callable(registry.get(CLONE))
    assert callable(registry.get(REIMPORT))
    assert callable(registry.get(GET_ICON))

    registry.unregister_owner(PROVIDER)
    assert registry.get(LIST, []) == []
    assert registry.get(CLONE) is None
    assert registry.get(REIMPORT) is None
    assert registry.get(GET_ICON) is None


@pytest.mark.asyncio
async def test_get_icon_returns_project_icon_path(monkeypatch, services, tmp_path):
    path = tmp_path / "project" / "icon.png"
    handler = AsyncMock(return_value=path)
    monkeypatch.setattr(interface, "maafw_script_icon_file", handler)

    result = await services.get(GET_ICON)({"script_id": "target"})

    handler.assert_awaited_once_with("target")
    assert result == {"ok": True, "path": str(path)}


@pytest.mark.asyncio
async def test_get_icon_returns_not_found_without_reason(
    monkeypatch, services, tmp_path
):
    path = tmp_path / "project" / "missing.png"
    handler = AsyncMock(side_effect=FileNotFoundError(f"图标文件不存在: {path}"))
    monkeypatch.setattr(interface, "maafw_script_icon_file", handler)

    result = await services.get(GET_ICON)({"script_id": "target"})

    handler.assert_awaited_once_with("target")
    assert result == {"ok": False, "code": "not_found"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("service", "handler_name", "route", "payload", "request_data", "args", "message"),
    [
        (
            CLONE,
            "clone_embedded",
            routes.clone_maafw_embedded,
            routes.MaaFWEmbeddedCloneIn(scriptId="target", sourceScriptId="source"),
            {"script_id": "target", "source_script_id": "source"},
            ("target", "source"),
            "已复用「示例」的项目",
        ),
        (
            REIMPORT,
            "reimport_embedded",
            routes.reimport_maafw_embedded,
            routes.MaaFWEmbeddedReimportIn(scriptId="target", sourcePath="/project"),
            {"script_id": "target", "source_path": "/project"},
            ("target", "/project"),
            "项目已导入",
        ),
    ],
)
async def test_embedded_mutation_matches_http(
    monkeypatch,
    services,
    service,
    handler_name,
    route,
    payload,
    request_data,
    args,
    message,
):
    data = MaaFWEmbeddedStatusData(
        copyHealthy=True, copyPath="/copy", sourcePath="/project"
    )
    handler = AsyncMock(return_value=MaaFWApiReply(message=message, data=data))
    monkeypatch.setattr(embedded, handler_name, handler)

    result = await services.get(service)(request_data)
    http = await route(payload)

    assert handler.await_args_list == [call(*args), call(*args)]
    assert result == {
        "ok": True,
        "message": http.message,
        "data": http.model_dump(mode="json")["data"],
    }


@pytest.mark.asyncio
async def test_clone_embedded_returns_business_failure(monkeypatch, services):
    monkeypatch.setattr(embedded, "maafw_managed", lambda script_id: SimpleNamespace())
    result = await services.get(CLONE)(
        {"script_id": "same", "source_script_id": "same"}
    )

    assert result == {
        "ok": False,
        "code": "clone_failed",
        "message": "不能复用脚本自己的项目",
        "detail": {"http_code": 400},
    }


@pytest.mark.asyncio
async def test_reimport_returns_business_failure(monkeypatch, services):
    config = SimpleNamespace(Embedded=SimpleNamespace(ImportedAt="2026-12-03"))
    monkeypatch.setattr(embedded, "maafw_managed", lambda script_id: config)
    monkeypatch.setattr(
        embedded, "_source_path_error", lambda script_id, path: "来源目录不存在"
    )
    result = await services.get(REIMPORT)(
        {"script_id": "target", "source_path": "/missing"}
    )

    assert result == {
        "ok": False,
        "code": "import_failed",
        "message": "重新导入失败：来源目录不存在",
        "detail": {"http_code": 400},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("service", "request_data", "field"),
    [
        (LIST, {"script_id": []}, "script_id"),
        (CLONE, {"script_id": "target"}, "source_script_id"),
        (REIMPORT, {"script_id": "target", "source_path": ""}, "source_path"),
        (GET_ICON, {}, "script_id"),
        (GET_ICON, {"script_id": 42}, "script_id"),
    ],
)
async def test_embedded_services_validate_input(services, service, request_data, field):
    result = await services.get(service)(request_data)
    assert result["ok"] is False
    assert result["code"] == "invalid_request"
    assert field in result["message"]


@pytest.mark.asyncio
async def test_reconcile_uses_owner_loop_and_honors_full_group(monkeypatch):
    from maafw_project_update.host import live_projects as live

    loop = asyncio.get_running_loop()
    spawn = Mock(return_value=None)
    factory = AsyncMock()
    warning = Mock()
    monkeypatch.setattr(live.service_slot, "loop", lambda: loop)
    monkeypatch.setattr(live.service_slot, "spawner", lambda: spawn)
    monkeypatch.setattr(live, "logger", SimpleNamespace(warning=warning))

    await asyncio.to_thread(live._spawn_background, factory, name="test")
    await asyncio.sleep(0)
    spawn.assert_called_once_with(factory)
    assert "已满" in warning.call_args.args[0]
    factory.assert_not_called()

    live._spawn_background(factory, name="old")
    replacement = Mock()
    monkeypatch.setattr(live.service_slot, "spawner", lambda: replacement)
    await asyncio.sleep(0)
    spawn.assert_called_once()
    replacement.assert_not_called()
