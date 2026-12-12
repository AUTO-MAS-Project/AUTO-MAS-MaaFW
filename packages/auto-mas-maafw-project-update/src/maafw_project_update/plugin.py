#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team
#   SPDX-License-Identifier: AGPL-3.0-or-later

"""MFW 项目更新服务插件：``/maafw/*`` 端点、托管属主登记、启动期与每日维护。

规则 L（拆分契约 §2.0）：本模块和它在模块顶层的整条导入链里不出现别的插件包（三块积木、三个
专项）；agent 环境插件的模块只在函数体内导入。
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

from auto_mas_core import Config, ExtensionPlugin, PluginState
from auto_mas_core.host.utils import get_logger

from .api.routes import api_router as _api_router
from .host import owners, service_slot
from .host.agent_env_client import REQUIRES as _AGENT_ENV_REQUIRES
from .host.project_services import (
    SERVICE_METHODS,
    TEARDOWN_WAIT_SECONDS,
    ProjectServices,
)

PACKAGE_NAME = "auto-mas-maafw-project-update"
PACKAGE_VERSION = "1.0.0a1"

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


class Plugin(ProjectServices, ExtensionPlugin):
    """项目副本、视图、导入更新与维护清理。

    服务：``maafw.project.v1.<操作>``（37 个）与 ``maafw.project_update.v1.<操作>``（13 个），实现在
    ``host/project_services.py``。专项按宿主已登记的属主服务发现，旧版显式登记仍受支持。
    """

    # 用到的 agent 环境操作（15 个，``host/agent_env_client.py``）
    requires = _AGENT_ENV_REQUIRES
    provides_services = SERVICE_METHODS
    api_router = _api_router

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._signal_injected = False
        self._confirmation_owner: object | None = None
        # 启动期维护服务（on_enable 建）；属主晚于本插件登记时据此补跑一轮（见 _schedule_rerun_after_owner）
        self._maintenance: Any | None = None
        self._rerun_scheduled = False

    # -- 服务 -----------------------------------------------------------------

    def _schedule_rerun_after_owner(self) -> None:
        """启动期维护因属主还没登记而跳过了副本迁移时，属主登记后补跑一轮（只补一次）。

        首次依次启用时本插件先于三个专项启用，维护跑在属主登记之前；等 ``_OWNER_SETTLE_SECONDS``
        让陆续登记的属主都到齐再跑。
        """

        service = self._maintenance
        if service is None or self._rerun_scheduled:
            return
        if not getattr(service, "migration_deferred", False):
            return
        self._rerun_scheduled = True
        self.background_tasks.spawn(
            lambda: _rerun_after_owners(service), retain_result=False
        )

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
            reasons.append(
                f"MFW 有 {max(len(jobs), updating)} 个项目正在更新，请等更新结束后再操作"
            )
        if reserved:
            reasons.append(
                f"MFW 有 {reserved} 个项目目录正被运行、导入或准备运行环境占用，"
                "请等它们结束后再操作"
            )
        # 服务作业（打开、更新、确认环境、修复、复制或删除托管……）还在跑
        reasons.extend(self.service_blockers())
        return reasons

    # -- 生命周期 ---------------------------------------------------------------

    async def on_enable(self) -> None:
        from .host.view_update import enable_confirmations

        self._confirmation_owner = enable_confirmations()
        # 经服务登记的属主从空表开始：连带重载时本模块不重新导入，表里可能留着上一代专项没注销掉的登记
        self._forget_all_owners()
        # 旧函数入口（会话、维护、准备环境……）经这个槽现取解析器调 agent 环境、问属主
        service_slot.bind(
            self.services,
            spawn=lambda factory: self.background_tasks.spawn(
                factory, retain_result=False
            ),
        )
        if os.environ.get(NO_CLEANUP_ENV) == "1":
            logger.warning(f"{NO_CLEANUP_ENV}=1：MFW 维护清理整个跳过")
            return
        if getattr(Config, "maafw_maintenance", None) is not None:
            # 宿主还在自己建维护（没切到让位分支）：两套维护同时清 data/mfw 可能误删
            logger.warning("宿主仍内置 MFW 维护，插件不再起维护，也不注入托管加载信号")
            return
        owners.set_loaded_signal(managed_configs_loaded)
        self._signal_injected = True

        from .host.maintenance import MaaFWMaintenanceService

        service = MaaFWMaintenanceService(
            scripts_loaded_intact=managed_configs_loaded,
            retention_days=lambda: Config.setting.Function.HistoryRetentionTime,
            process_started_at=_process_started_at(),
        )
        self._maintenance = service
        self._rerun_scheduled = False
        self.background_tasks.spawn(
            lambda: _maintenance_loop(service), retain_result=False
        )

    async def _stop_workers(self, *, teardown: bool) -> bool:
        from .host.view_update import stop_confirmations

        loop = asyncio.get_running_loop()
        deadline = loop.time() + TEARDOWN_WAIT_SECONDS
        workers = stop_confirmations(self._confirmation_owner)
        await self.shutdown_services(teardown=teardown)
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
        # 撤掉经服务登记的属主：下游专项此刻注销会被调用门拒掉（本插件已在释放），登记不能留给下一代
        self._forget_all_owners()
        # 后台维护随 background_tasks 组由宿主取消；这里撤掉注入的信号与解析器
        if self._signal_injected:
            owners.set_loaded_signal(None)
            self._signal_injected = False
        self._maintenance = None
        self._release_http_jobs()

    async def on_teardown(self) -> None:
        """退出：在途服务作业置停止，最多等 2 秒，清空句柄表（宿主退出时调它，不调 ``on_disable``）。"""

        if not await self._stop_workers(teardown=True):
            return
        self._forget_all_owners()
        self._release_http_jobs()

    def _release_http_jobs(self) -> None:
        """重载后旧实例的退出回调不能清掉新实例的作业。"""
        if service_slot.unbind(getattr(self, "services", None)):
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


async def _maintenance_loop(service: Any) -> None:
    """启动期维护跑一遍（原 ``main.py`` 的七步顺序），之后每 24 小时清一次原生日志。"""

    loop = asyncio.get_running_loop()
    deadline = loop.time() + _LOADED_WAIT_SECONDS
    # 服务插件先于专项激活，须等属主真正发布后才能按托管清单迁移和清理。
    while not managed_configs_loaded() or not owners.registered_owners():
        if loop.time() >= deadline:
            logger.warning(
                "托管配置或属主服务 10 分钟内未就绪，跳过这一轮 MFW 启动期维护"
            )
            break
        await asyncio.sleep(_LOADED_POLL_SECONDS)
    else:
        await _startup_maintenance(service)
    while True:
        try:
            await service.clean_native_debug_logs()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - 一次清理失败不该停掉以后的
            logger.exception("MaaFW 原生日志清理失败")
        await asyncio.sleep(_NATIVE_LOG_INTERVAL_SECONDS)


async def _rerun_after_owners(service: Any) -> None:
    """属主登记后补跑的那一轮启动期维护（第一次依次启用时，迁移跳过了）。"""

    await asyncio.sleep(_OWNER_SETTLE_SECONDS)
    if not managed_configs_loaded():
        logger.info("托管配置没有完整加载，属主登记后的 MFW 维护补跑这次不做")
        return
    logger.info("MFW 托管属主已登记，补跑一轮启动期维护")
    await _startup_maintenance(service)


async def _startup_maintenance(service: Any) -> None:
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
