#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team
#   SPDX-License-Identifier: AGPL-3.0-or-later

"""编辑页（托管页、引导页）用的六个服务，混进插件类。

专项的面板只能请求自己插件的接口，调不到 ``api/`` 下的 HTTP 端点；这里把端点背后的同一批函数包成
服务，业务都在 ``api/``。请求、返回与进度的结构见 ``contract.py``。

- 导入、同步和准备运行环境是作业：过程放进作业事件，经 ``maafw.job.v2.poll`` 边做边取。
- 手动更新沿用 ``api/update_job`` 的登记：同一托管重复发起接上同一份，离开页面再回来能接回。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .. import contract
from .._messages import render
from .project_services import _failure

if TYPE_CHECKING:
    from maafw_interface.host.service_calls import ServiceJob

    from ..api.common import MaaFWApiReply


def _result(reply: MaaFWApiReply) -> dict[str, Any]:
    """端点结果 → 服务结果；失败时数据（如准备环境的日志）放进 ``detail``。"""

    message = render(reply.message or "")
    data = (
        None
        if reply.data is None
        else reply.data.model_dump(mode="json", by_alias=True)
    )
    if reply.code != 200:
        return _failure("request_failed", message, http_code=reply.code, data=data)
    return {"ok": True, "message": message, "data": data}


class EditorServices:
    """编辑页服务操作；``_parse`` 与 ``_start`` 来自 ``ProjectServices``。"""

    async def editor_status(self, request: Any = None) -> dict[str, Any]:
        """托管的项目副本状态：副本与来源目录、版本、导入时间、上次同步时间。"""

        parsed, failure = self._parse(contract.EDITOR_STATUS, request)
        if failure is not None:
            return failure
        from ..api.embedded import get_embedded_status

        return _result(await get_embedded_status(parsed.script_id))

    async def editor_import_start(self, request: Any = None) -> dict[str, Any]:
        """作业：从 ``source_path`` 导入项目；不带它时按当前来源目录立即同步。"""

        parsed, failure = self._parse(contract.EDITOR_IMPORT, request)
        if failure is not None:
            return failure
        from ..api.embedded import reimport_embedded, sync_embedded

        async def run(job: ServiceJob) -> dict[str, Any]:
            # 副本换到一半不能停
            job.on_stop(lambda _reason: None)

            def progress(stage: str, percent: float | None) -> None:
                # 复制进度从工作线程里来
                job.emit_threadsafe(
                    "progress", data={"stage": stage, "percent": percent}
                )

            if parsed.catalog_id is not None:
                import asyncio
                from pathlib import Path

                from ..api.common import maafw_managed
                from ..api.embedded import _embedded_busy_reason, _source_path_error
                from ..core.project_update.catalog import download_project
                from .update_credentials import resolve_update_proxy_url

                if not parsed.source_path:
                    return _failure(
                        "request_failed", "Choose an installation directory"
                    )
                config = maafw_managed(parsed.script_id)
                path_error = await asyncio.to_thread(
                    _source_path_error, parsed.script_id, parsed.source_path
                )
                busy = _embedded_busy_reason(config)
                if busy or path_error:
                    return _failure("request_failed", busy or path_error)
                source = await download_project(
                    parsed.catalog_id,
                    Path(parsed.source_path),
                    proxy_url=resolve_update_proxy_url(config),
                    progress=progress,
                )
                reply = await reimport_embedded(
                    parsed.script_id, str(source), progress=progress
                )
            elif parsed.source_path is None:
                reply = await sync_embedded(parsed.script_id, progress=progress)
            else:
                reply = await reimport_embedded(
                    parsed.script_id, parsed.source_path, progress=progress
                )
            return _result(reply)

        return await self._start("editor_import", run)

    async def editor_prepare_start(self, request: Any = None) -> dict[str, Any]:
        """作业：准备运行环境；项目没变过时直接沿用上次结果，``force`` 时重新准备。"""

        parsed, failure = self._parse(contract.EDITOR_PREPARE, request)
        if failure is not None:
            return failure
        from ..api.agent_env import prepare_agent_env

        async def run(job: ServiceJob) -> dict[str, Any]:
            job.on_stop(lambda _reason: None)
            reply = await prepare_agent_env(
                parsed.script_id,
                "",
                parsed.force,
                on_progress=lambda data: job.emit("progress", data=data),
            )
            return _result(reply)

        return await self._start("editor_prepare", run)

    async def editor_update(self, request: Any = None) -> dict[str, Any]:
        """手动检查（``check``）或应用（``apply``）项目更新，做完才返回。"""

        parsed, failure = self._parse(contract.EDITOR_UPDATE, request)
        if failure is not None:
            return {**failure, "job_id": None, "data": None, "events": []}
        from ..api.update_job import check_project_update, run_project_update

        if parsed.action == "check":
            reply, events = await check_project_update(parsed.script_id)
        else:
            reply, events = await run_project_update(parsed.script_id, "apply"), []
        result = _result(reply)
        return {
            **result,
            "job_id": reply.job_id,
            "data": result["data"] if result["ok"] else result["detail"]["data"],
            "events": [event.model_dump(mode="json") for event in events],
        }

    async def editor_update_job(self, request: Any = None) -> dict[str, Any]:
        """当前或最近一次手动更新的过程与结果，不等它结束。"""

        parsed, failure = self._parse(contract.EDITOR_UPDATE_JOB, request)
        if failure is not None:
            return failure
        from ..api.update_job import project_update_job

        return _result(await project_update_job(parsed.script_id))

    async def editor_mirror_cdk(self, request: Any = None) -> dict[str, Any]:
        """查 Mirror 酱 CDK 的状态与到期时间，不占当日下载额度。"""

        parsed, failure = self._parse(contract.EDITOR_MIRROR_CDK, request)
        if failure is not None:
            return failure
        from ..api.update import query_mirror_cdk

        return _result(await query_mirror_cdk(parsed.script_id, parsed.cdk))


__all__ = ["EditorServices"]
