"""MaaFW 基础服务的执行预约和跨请求作业。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from ..contract import NO_STOP_FAMILIES
from ..environment.host.services import AgentEnvServices
from ..execution.host.services import RunnerServices
from .project_path import normalize_project_path, release_project_path_sync


def _error(code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "code": code, "message": message}


@dataclass
class Reservation:
    script_id: str
    purpose: str
    pending: asyncio.Task | None = None
    cleanup: asyncio.Task | None = None
    releasing: bool = False


class Operations:
    """每个插件实例独立持有预约。运行和项目操作共用同一张作业表。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.environment = AgentEnvServices()
        self.execution = RunnerServices()
        self.execution.environment = self.environment
        self.execution._handles = self._handles
        self.reservations: dict[str, Reservation] = {}

    def _on_discard(self, job):
        if job.family != "open":
            return
        token = self._open_keys.pop(job.handle, None)
        if token is None:
            return
        # 已取走结果的调用方仍可能持有视图做写入，只有未交付的预约随作业回收。
        if token in self.reservations and not job.result_taken:
            self._release(token)

    async def runtime_check(self, request: dict[str, Any]) -> dict[str, Any]:
        result = await self.environment.runtime_check(request)
        if not result.get("ok") or result.get("problem"):
            return result
        return {**result, **await self.environment.runtime_route({})}

    async def reserve_project(self, request: dict[str, Any]) -> dict[str, Any]:
        purpose = request.get("purpose", "run")
        if purpose not in ("run", "restore"):
            return _error("invalid_request", "未知的项目预约用途")
        result = await self.project_run_reserve({"script_id": request.get("script_id")})
        if not result.get("key"):
            return result
        token = result["key"]
        script_id = request["script_id"]
        try:
            if purpose == "run":
                self.execution.attach(token, script_id)
            self.reservations[token] = Reservation(script_id, purpose)
        except BaseException:
            release_project_path_sync(token)
            raise
        return {"ok": True, "reservation_id": token}

    async def open_project(self, request: dict[str, Any]) -> dict[str, Any]:
        result = await self.project_open_start(request)
        if result.get("job_id"):
            token = self._open_keys[result["job_id"]]
            self.reservations[token] = Reservation(
                request["script_id"],
                "open",
                self._handles.lookup(result["job_id"]).task,
            )
            result["reservation_id"] = token
        return result

    def _validate_run(self, request):
        from .embedded_project import embedded_project_dir

        token = request.get("reservation_id")
        lease = self.reservations.get(token) if isinstance(token, str) else None
        if not lease or lease.purpose != "run" or lease.releasing:
            return _error("unknown_reservation", "本次执行预约不存在或已归还")
        if lease.cleanup or (lease.pending and not lease.pending.done()):
            return _error("project_busy", "上次操作尚未完成收尾")
        if request.get("script_id", lease.script_id) != lease.script_id:
            return _error("invalid_request", "托管与执行预约不一致")
        if "project_path" in request and normalize_project_path(
            request["project_path"]
        ) != normalize_project_path(embedded_project_dir(lease.script_id)):
            return _error("invalid_request", "项目路径与预约不一致")
        return None

    async def repair_project(self, request: dict[str, Any]) -> dict[str, Any]:
        if error := self._validate_run(request):
            return error
        data = dict(request)
        token = data.pop("reservation_id")
        reply = await self.project_repair_start(data)
        if reply.get("job_id"):
            self.reservations[token].pending = self._handles.lookup(
                reply["job_id"]
            ).task
        return reply

    async def run_pretask(self, request: dict[str, Any]) -> dict[str, Any]:
        if error := self._validate_run(request):
            return error
        return await self.execution.pretask_start(request)

    async def run_plan(self, request: dict[str, Any]) -> dict[str, Any]:
        if error := self._validate_run(request):
            return error
        return await self.execution.plan_start(request)

    async def finish_run(self, request: dict[str, Any]) -> dict[str, Any]:
        from auto_mas_core.host.utils_common_process_scope import (
            detached_process_context,
        )

        token = request.get("reservation_id")
        lease = self.reservations.get(token) if isinstance(token, str) else None
        if not lease or lease.purpose != "run":
            return _error("unknown_reservation", "本次执行预约不存在")
        account = self.execution._accounts[token]
        if lease.cleanup is None:
            scope = self.execution._process_scope()

            async def settle():
                if lease.pending:
                    await asyncio.gather(lease.pending, return_exceptions=True)
                for job in list(account.jobs.values()):
                    if job.task:
                        await asyncio.gather(job.task, return_exceptions=True)
                if scope is not None and (scope.requested or scope.closed):
                    await scope.finished.wait()
                    if scope.cleanup_failed:
                        raise RuntimeError("宿主未确认进程清理，保留项目预约")
                await account.pretasks.stop()
                if not await account.pretasks.exit_confirmation()():
                    raise RuntimeError("前置进程退出未确认，项目仍处于占用状态")

            # 宿主停止时先取消作用域内残留的任务，再置 finished。收尾任务等的正是 finished，
            # 留在作用域里会被一并取消，预约就再也不释放。
            lease.cleanup = asyncio.create_task(
                settle(), context=detached_process_context()
            )
        if not lease.cleanup.done() and (
            account.jobs
            or lease.pending
            and not lease.pending.done()
            or self._scope_stopping()
        ):
            return {
                "ok": True,
                "pending": True,
                "message": "正在等待进程或项目操作退出",
            }
        try:
            await asyncio.shield(lease.cleanup)
        except Exception as exc:
            return _error("stop_unconfirmed", str(exc))
        return {"ok": True, "pending": False}

    def _scope_stopping(self):
        scope = self.execution._process_scope()
        return (
            scope is not None
            and (scope.requested or scope.closed)
            and not scope.finished.is_set()
        )

    async def release_project(self, request: dict[str, Any]) -> dict[str, Any]:
        token = request.get("reservation_id")
        if not isinstance(token, str) or not token:
            return _error("invalid_request", "缺少预约号")
        lease = self.reservations.get(token)
        if lease is None:
            return {"ok": True, "released": True}
        if lease.purpose == "run":
            result = await self.finish_run(request)
            if not result.get("ok"):
                return result
        work = lease.cleanup or lease.pending
        if not lease.releasing:
            lease.releasing = True
            if work and not work.done():
                work.add_done_callback(lambda _: self._release(token))
            else:
                self._release(token)
        return {"ok": True, "released": token not in self.reservations}

    def _release(self, token):
        lease = self.reservations.get(token)
        if not lease:
            return
        if lease.cleanup and (lease.cleanup.cancelled() or lease.cleanup.exception()):
            return
        self.execution._accounts.pop(token, None)
        self.reservations.pop(token)
        release_project_path_sync(token)

    async def poll_job(self, request: dict[str, Any]) -> dict[str, Any]:
        key = request.get("job_id")
        job = self._handles.lookup(key)
        if not job:
            return self._handles.unknown_handle()
        return await self._handles.poll(job.family, {**request, "handle": key})

    async def stop_job(self, request: dict[str, Any]) -> dict[str, Any]:
        key = request.get("job_id")
        job = self._handles.lookup(key)
        if not job:
            return self._handles.unknown_handle()
        if job.family in NO_STOP_FAMILIES:
            return _error("not_stoppable", "该操作必须完成收尾")
        return self._handles.stop(
            job.family, {"handle": key, "reason": request.get("reason")}
        )

    async def close_job(self, request: dict[str, Any]) -> dict[str, Any]:
        key = request.get("job_id")
        job = self._handles.lookup(key)
        if not job:
            return self._handles.unknown_handle()
        return self._handles.close(job.family, {"handle": key})
