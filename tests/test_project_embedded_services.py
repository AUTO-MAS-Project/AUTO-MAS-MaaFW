"""用宿主 SDK 验证项目更新插件登记的副本服务及其 HTTP 负载。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

pytest.importorskip("auto_mas_core", reason="副本服务测试需要 AUTO-MAS 宿主和 SDK 源码")

from app.plugin.services import ServiceRegistry
from auto_mas_core.host.models_schema import (
    MaaFWAgentEnvPrepareData,
    MaaFWEmbeddedSourceItem,
    MaaFWEmbeddedStatusData,
    MaaFWMirrorCdkData,
    MaaFWProjectUpdateData,
)
from maafw_project_update.api import (
    agent_env,
    embedded,
    interface,
    routes,
    update,
    update_job,
)
from maafw_project_update.api.common import MaaFWApiReply
from maafw_project_update.contract import (
    EDITOR_IMPORT,
    EDITOR_MIRROR_CDK,
    EDITOR_PREPARE,
    EDITOR_STATUS,
    EDITOR_UPDATE,
    EDITOR_UPDATE_JOB,
    PROJECT,
    SERVICE_NAMES,
)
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
        (EDITOR_STATUS, {}, "script_id"),
        (EDITOR_IMPORT, {"source_path": "/project"}, "script_id"),
        (EDITOR_PREPARE, {"script_id": ""}, "script_id"),
        (EDITOR_UPDATE, {"script_id": "target", "action": "x"}, "action"),
        (EDITOR_UPDATE_JOB, {}, "script_id"),
        (EDITOR_MIRROR_CDK, {"script_id": "target", "cdk": ["secret"]}, "cdk"),
    ],
)
async def test_embedded_services_validate_input(services, service, request_data, field):
    result = await services.get(service)(request_data)
    assert result["ok"] is False
    assert result["code"] == "invalid_request"
    assert field in result["message"]
    assert "secret" not in str(result)


async def _finish_job(services, started):
    """照面板的样子轮询到结束，返回 ``(进度, 结果)``。"""

    assert started["ok"] and started["can_stop"] is False
    ticket = {"job_id": started["job_id"]}
    progress, cursor = [], 0
    async with asyncio.timeout(5):
        while True:
            reply = await services.get("maafw.job.v2.poll")(
                {**ticket, "cursor": cursor, "wait": 1}
            )
            progress += [
                item["data"] for item in reply["events"] if item["type"] == "progress"
            ]
            cursor = reply["cursor"]
            if reply["done"]:
                break
    assert (await services.get("maafw.job.v2.close")(ticket))["ok"]
    return progress, reply["result"]


@pytest.mark.asyncio
async def test_editor_status_and_cdk_match_http(monkeypatch, services):
    status = MaaFWEmbeddedStatusData(copyHealthy=True, copyPath="/copy")
    status_handler = AsyncMock(return_value=MaaFWApiReply(data=status))
    cdk = MaaFWMirrorCdkData(status="ok", expiredTime=1800000000)
    cdk_handler = AsyncMock(return_value=MaaFWApiReply(data=cdk))
    monkeypatch.setattr(embedded, "get_embedded_status", status_handler)
    monkeypatch.setattr(update, "query_mirror_cdk", cdk_handler)

    result = await services.get(EDITOR_STATUS)({"script_id": "target"})
    status_handler.assert_awaited_once_with("target")
    assert result == {"ok": True, "message": "", "data": status.model_dump(mode="json")}

    result = await services.get(EDITOR_MIRROR_CDK)(
        {"script_id": "target", "cdk": "secret"}
    )
    cdk_handler.assert_awaited_once_with("target", "secret")
    assert result["data"] == {"status": "ok", "expiredTime": 1800000000}


@pytest.fixture
def importable(monkeypatch, tmp_path):
    """只替掉真正碰磁盘和属主的那几步，导入、同步的先后照原函数走。"""

    script = SimpleNamespace(
        owner_name="demo",
        is_locked=False,
        Info=SimpleNamespace(Name="demo", Path=str(tmp_path)),
        Embedded=SimpleNamespace(ImportedAt=""),
    )
    copied = {"error": None}

    def copy(script_id, source, *, progress, **kwargs):
        for done in (0, 250, 1000):
            progress(done, 1000)
        if copied["error"] is not None:
            raise copied["error"]
        return {
            "report": {},
            "sourceVersion": "1",
            "importedAt": "",
            "followSource": {"changed": [], "files": 2},
        }

    for name, value in {
        "maafw_managed": lambda _: script,
        "embedded_project_dir": lambda _: tmp_path,
        "try_reserve_project_path": AsyncMock(return_value="reserved"),
        "release_project_path": AsyncMock(),
        "follow_source_switch_on": lambda _: False,
        "follow_source_enabled": lambda _: True,
        "import_channel": lambda *_: "stable",
        "effective_channel": lambda *_: "stable",
        "resolve_update_proxy_url": lambda _: "",
        "import_embedded_project": copy,
        "_source_path_error": lambda *_: None,
        "_project_flavor_mismatch": lambda *_: None,
        "_previous_maafw_version": AsyncMock(return_value=None),
        "_propagate_view_to_group": AsyncMock(),
        "_reconcile_pool_after_copy_change": Mock(),
        "embedded_status_data": AsyncMock(
            return_value=MaaFWEmbeddedStatusData(copyHealthy=True)
        ),
    }.items():
        monkeypatch.setattr(embedded, name, value)
    for name in ("lock_managed", "unlock_managed", "write_or_raise"):
        monkeypatch.setattr(embedded.owners, name, AsyncMock(return_value="ticket"))
    monkeypatch.setattr(embedded.owners, "notify_project_ready", AsyncMock())
    monkeypatch.setattr(embedded.owners, "owner_project_mismatch_hook", lambda _: None)
    return copied


COPY_PROGRESS = [
    {"stage": "scanning", "percent": None},
    {"stage": "copying", "percent": 0.0},
    {"stage": "copying", "percent": 25.0},
    {"stage": "copying", "percent": 100.0},
]


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["/project", None])
async def test_editor_import_reports_scan_and_copy(services, importable, source):
    started = await services.get(EDITOR_IMPORT)(
        {"script_id": "target", "source_path": source}
    )
    progress, result = await _finish_job(services, started)

    assert progress == COPY_PROGRESS
    assert result["ok"] and result["data"]["copyHealthy"] is True
    if source is not None:
        assert result["message"] == "项目已导入"


@pytest.mark.asyncio
async def test_editor_import_keeps_failure_reason(services, importable):
    importable["error"] = embedded.EmbeddedProjectError("导入失败：磁盘空间不足")
    started = await services.get(EDITOR_IMPORT)(
        {"script_id": "target", "source_path": "/project"}
    )
    _, result = await _finish_job(services, started)

    assert result == {
        "ok": False,
        "code": "request_failed",
        "message": "导入失败：磁盘空间不足",
        "detail": {"http_code": 400, "data": None},
    }


@pytest.mark.asyncio
async def test_editor_prepare_failure_carries_logs(monkeypatch, services):
    handler = AsyncMock(
        return_value=MaaFWApiReply.error(
            500, "准备失败", MaaFWAgentEnvPrepareData(path="/copy", logs=["pip 报错"])
        )
    )
    monkeypatch.setattr(agent_env, "prepare_agent_env", handler)

    started = await services.get(EDITOR_PREPARE)({"script_id": "target", "force": True})
    _, result = await _finish_job(services, started)

    assert handler.await_args.args == ("target", "", True)
    assert not result["ok"] and result["message"] == "准备失败"
    assert result["detail"]["data"]["logs"] == ["pip 报错"]


@pytest.mark.asyncio
async def test_editor_update_apply_returns_job_and_result(monkeypatch, services):
    data = MaaFWProjectUpdateData(checked=True, currentVersion="1.0")
    handler = AsyncMock(
        return_value=MaaFWApiReply(code=409, message="忙", data=data, job_id="job")
    )
    monkeypatch.setattr(update_job, "run_project_update", handler)

    result = await services.get(EDITOR_UPDATE)(
        {"script_id": "target", "action": "apply"}
    )

    handler.assert_awaited_once_with("target", "apply")
    assert not result["ok"] and result["message"] == "忙"
    assert result["job_id"] == "job" and result["events"] == []
    assert result["data"]["currentVersion"] == "1.0"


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
