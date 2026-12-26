#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team
#   SPDX-License-Identifier: AGPL-3.0-or-later

"""MaaFW 项目、运行环境、执行和维护服务。"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Coroutine
from typing import TYPE_CHECKING, Any

from auto_mas_core import Config, ExtensionPlugin, PluginState
from auto_mas_core.host.utils import get_logger

from maafw_project_update._messages import tr

from .api.routes import api_router as _api_router
from .host import owners, service_slot
from .host.editor_services import EditorServices
from .host.operations import Operations
from .host.project_services import (
    TEARDOWN_WAIT_SECONDS,
    ProjectServices,
)

if TYPE_CHECKING:
    from auto_mas_core import BackgroundTaskGroup, BackgroundTaskHandle

    from .host.maintenance import MaaFWMaintenanceService

_MaintenanceJob = Callable[[], Coroutine[Any, Any, None]]

PACKAGE_NAME = "auto-mas-maafw-project-update"
PACKAGE_VERSION = "1.0.3"

# 联调保护：设为 1 时插件不跑任何维护清理，也不注入「托管完整加载」信号（据此判断「不在了」的
# 清理因此一律跳过）。
NO_CLEANUP_ENV = "AUTO_MAS_MFW_NO_CLEANUP"

# 启动期维护：每 5 秒看一次托管是否完整加载，10 分钟还没加载完就放弃这一轮。
_LOADED_POLL_SECONDS = 5.0
_LOADED_WAIT_SECONDS = 600.0
# 原生日志清理的间隔（原宿主每日定时器里的一步）。
_NATIVE_LOG_INTERVAL_SECONDS = 24 * 3600.0
# 启动期维护因属主没登记跳过迁移后，第一个属主登记时等这么久再补跑（让陆续登记的属主到齐）。
_OWNER_SETTLE_SECONDS = 10.0

logger = get_logger("MFW 项目更新插件")


class Plugin(Operations, EditorServices, ProjectServices, ExtensionPlugin):
    requires = ()
    provides_services = {
        "maafw.project.v1.get_icon": "project_get_icon",
        "maafw.project.v1.list_embedded_sources": "project_list_embedded_sources",
        "maafw.project.v1.clone_embedded": "project_clone_embedded",
        "maafw.project.v1.reimport": "project_reimport",
        "maafw.project.v2.find": "project_managed_find",
        "maafw.project.v2.peek": "project_project_peek",
        "maafw.project.v2.context": "project_project_context",
        "maafw.project.v2.open": "open_project",
        "maafw.project.v2.reserve": "reserve_project",
        "maafw.project.v2.release": "release_project",
        "maafw.project.v2.ensure_view": "project_view_ensure_start",
        "maafw.project.v2.cloned": "project_script_cloned_start",
        "maafw.project.v2.removed": "project_script_removed_start",
        "maafw.project.v2.confirm": "project_confirm_start",
        "maafw.project.v2.repair": "repair_project",
        "maafw.project.v2.finish": "project_finish_start",
        "maafw.project.v2.status": "editor_status",
        "maafw.project.v2.import": "editor_import_start",
        "maafw.update.v2.discover": "project_update_discover_start",
        "maafw.update.v2.apply": "project_update_update_start",
        "maafw.update.v2.manual": "editor_update",
        "maafw.update.v2.manual_job": "editor_update_job",
        "maafw.update.v2.manual_stop": "editor_update_stop",
        "maafw.update.v2.mirror_cdk": "editor_mirror_cdk",
        "maafw.runtime.v2.check": "runtime_check",
        "maafw.runtime.v2.prepare": "editor_prepare_start",
        "maafw.run.v2.pretask": "run_pretask",
        "maafw.run.v2.plan": "run_plan",
        "maafw.run.v2.finish": "finish_run",
        "maafw.job.v2.poll": "poll_job",
        "maafw.job.v2.stop": "stop_job",
        "maafw.job.v2.close": "close_job",
    }
    api_router = _api_router

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._signal_injected = False
        self._maintenance: _Maintenance | None = None
        self._confirmation_owner: object | None = None

    async def teardown_blockers(self) -> list[str]:
        """有项目正在更新、或项目目录正被运行 / 导入 / 准备环境占用时，拒绝停用、重载、卸载。

        这些在途工作不对应宿主的托管锁（后台手动更新是自己起的任务，运行前更新与准备环境只持本积木
        的视图预约），拆到一半会留下半截视图。只读、只看内存里的登记，宿主在拆整棵依赖树之前调。
        """

        from .api.update_job import running_update_jobs
        from .host.project_path import busy_project_counts

        reasons: list[str] = []
        jobs = running_update_jobs()
        reserved, updating = busy_project_counts()
        if jobs or updating:
            reasons.append(tr("blocker.updates", count=max(len(jobs), updating)))
        if reserved:
            reasons.append(tr("blocker.directories", count=reserved))
        # 服务作业（打开、更新、确认环境、修复、复制或删除托管……）还在跑
        reasons.extend(self.service_blockers())
        reasons.extend(self.environment.service_blockers())
        reasons.extend(self.execution.service_blockers())
        return reasons

    # -- 生命周期 ---------------------------------------------------------------

    async def on_enable(self) -> None:
        from .host.view_update import enable_confirmations

        self._confirmation_owner = enable_confirmations()
        # 经服务登记的属主从空表开始：连带重载时本模块不重新导入，表里可能留着上一代专项没注销掉的登记
        # 旧函数入口（会话、维护、准备环境……）经这个槽现取解析器调 agent 环境、问属主
        service_slot.bind(
            self.services,
            self.environment,
            spawn=lambda factory: self.background_tasks.spawn(
                factory, retain_result=False
            ),
        )
        if os.environ.get(NO_CLEANUP_ENV) == "1":
            logger.warning(f"{NO_CLEANUP_ENV}=1：MFW 维护清理整个跳过")
            return
        owners.set_loaded_signal(managed_configs_loaded)
        self._signal_injected = True

        from .host.maintenance import MaaFWMaintenanceService

        service = MaaFWMaintenanceService(
            scripts_loaded_intact=managed_configs_loaded,
            retention_days=lambda: Config.setting.Function.HistoryRetentionTime,
            process_started_at=_process_started_at(),
        )
        self._maintenance = _Maintenance(self.background_tasks, service)
        self._maintenance.schedule(0, self._maintenance.startup)

    async def _stop_workers(self, *, teardown: bool) -> bool:
        from .host.view_update import stop_confirmations

        if self._maintenance is not None:
            await self._maintenance.stop()
            self._maintenance = None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + TEARDOWN_WAIT_SECONDS
        workers = stop_confirmations(self._confirmation_owner)
        await self.shutdown_services(teardown=teardown)
        await self.environment.shutdown_services(teardown=teardown)
        if workers is None:
            # 启用未完成或实例已被替换，不能清除新一轮注册的模块级资源。
            return False
        # 工作线程还会经事件循环调用服务，不能在这里同步 join。
        while any(worker.is_alive() for worker in workers):
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise TimeoutError("项目环境确认线程尚未退出，保留预约和服务绑定")
            await asyncio.sleep(min(remaining, 0.02))
        self._confirmation_owner = None
        return True

    async def on_fail_cleanup(self, during, lifecycle_context, exc) -> None:
        if during == PluginState.ENABLING:
            await self.on_disable()

    async def on_disable(self) -> None:
        # 在途服务作业置停止并取消、打开作业的预约等它做完再交回、清空句柄表
        if not await self._stop_workers(teardown=False):
            return
        self._release_http_jobs()

    async def on_teardown(self) -> None:
        """退出：在途服务作业置停止，最多等 2 秒，清空句柄表（宿主退出时调它，不调 ``on_disable``）。"""

        if not await self._stop_workers(teardown=True):
            return
        self._release_http_jobs()

    def _release_http_jobs(self) -> None:
        """重载后旧实例的退出回调不能清掉新实例的作业。"""
        if service_slot.unbind(getattr(self, "services", None)):
            if self._signal_injected:
                owners.set_loaded_signal(None)
                self._signal_injected = False
            from .api.update_job import clear_update_jobs

            clear_update_jobs()


def managed_configs_loaded() -> bool:
    """托管配置是否完整加载（按托管集合判「不在了」只有它为真时才算数）。

    宿主的 ``Config.managed_configs_loaded()`` 在有托管因所属插件不可用而旁挂时为假；它是瞬时值，
    每次现取。没有这个出口的旧宿主退回 ``script_config_loaded_intact``（不认旁挂）。
    """

    probe = getattr(Config, "managed_configs_loaded", None)
    if probe is None:
        probe = Config.script_config_loaded_intact
    return bool(probe())


def _process_started_at() -> float:
    """宿主进程的启动时刻（旧副本迁移据此判断「本次启动之前」）。"""

    import psutil

    return psutil.Process().create_time()


class _Maintenance:
    """只把实际维护交给宿主任务组。等待属主、补跑和每日清理均不占用任务槽。"""

    def __init__(
        self, group: BackgroundTaskGroup, service: MaaFWMaintenanceService
    ) -> None:
        self.group = group
        self.service = service
        self.loop = asyncio.get_running_loop()
        self.deadline = self.loop.time() + _LOADED_WAIT_SECONDS
        self.timer: asyncio.TimerHandle | None = None
        self.running: BackgroundTaskHandle[None] | None = None
        self.stopped = False

    def schedule(self, delay: float, job: _MaintenanceJob) -> None:
        if not self.stopped:
            self.timer = self.loop.call_later(delay, self._submit, job)

    def _submit(self, job: _MaintenanceJob) -> None:
        self.timer = None
        if self.stopped or self.group.closing:
            return
        self.running = self.group.spawn(job, retain_result=False)
        if self.running is None:
            # HTTP 更新也使用这个任务组。满载时等下一次空位，不丢掉后续定时清理。
            self.schedule(_LOADED_POLL_SECONDS, job)

    async def stop(self) -> None:
        self.stopped = True
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        # 维护可能正在工作线程写文件，等待其收尾后才能解绑服务。
        if self.running is not None and not await self.running.wait_done(
            timeout=TEARDOWN_WAIT_SECONDS
        ):
            raise TimeoutError("MaaFW 维护还未结束，保留服务绑定")

    async def startup(self) -> None:
        if not managed_configs_loaded() or not owners.registered_owners():
            if self.loop.time() < self.deadline:
                self.schedule(_LOADED_POLL_SECONDS, self.startup)
                return
            logger.warning(
                "托管配置或属主服务 10 分钟内未就绪，跳过这一轮 MFW 启动期维护"
            )
        else:
            await _startup_maintenance(self.service)
            if self.service.migration_deferred:
                self.schedule(_OWNER_SETTLE_SECONDS, self._retry)
                return
        await self._clean_logs()

    async def _retry(self) -> None:
        if managed_configs_loaded():
            await _startup_maintenance(self.service)
        else:
            logger.info("托管配置没有完整加载，属主登记后的 MFW 维护补跑这次不做")
        await self._clean_logs()

    async def _clean_logs(self) -> None:
        try:
            await self.service.clean_native_debug_logs()
        except Exception:  # noqa: BLE001 - 一次清理失败不该停掉以后的
            logger.exception("MaaFW 原生日志清理失败")
        self.schedule(_NATIVE_LOG_INTERVAL_SECONDS, self._clean_logs)


async def _startup_maintenance(service: MaaFWMaintenanceService) -> None:
    """照原 ``main.py`` 的 ``_maafw_startup_maintenance`` 顺序跑；失败记一行，下次启动再试。"""

    try:
        # 老副本一次性采纳成「载荷 + 视图」，再跑依赖终态布局的各项回收
        await service.migrate_embedded_copies_to_payloads()
        await service.tag_view_owners()
        await service.clean_embedded_copies()
        # 先清副本，再把应保留的视图交给 agent 环境对账：副本删掉以后它引用的隔离 venv
        # 才会变成无人引用
        await service.clean_agent_venvs()
        await service.clean_env_cache()
        await service.clean_runtime_blobs()
        await service.clean_update_cache()
        # 副本清理之后：副本没了，它的 binding / runtime 才会变成无人引用
        await service.clean_runtime_pool()
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - 与宿主原先同一口径
        logger.exception("MFW 启动期维护失败，下次启动再试")


__all__ = ["Plugin"]
