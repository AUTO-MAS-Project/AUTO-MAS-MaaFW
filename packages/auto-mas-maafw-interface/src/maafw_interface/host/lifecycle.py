"""MaaFW 账号执行与宿主的交接。项目差异由各专项的方法实现。"""

from __future__ import annotations

import asyncio
import time
from contextlib import suppress
from datetime import datetime

from auto_mas_core import AutoProxyWorker, UserExpander
from auto_mas_core.adapters.script import ScriptSkip
from auto_mas_core.execution_session import is_worker
from auto_mas_core.host.core import Publisher
from auto_mas_core.host.models_schema import WSTaskNoticeData
from auto_mas_core.host.utils import get_logger

from ..controller_win32.service import find_controller
from . import desktop
from .device_state import bound_game
from .history import FailureReplay
from .project_texts import BENIGN_SKIPS
from .signal_notice import push_signal_notices, push_user_signal_notices


class Notifications:
    @property
    def stopped_manually(self):
        return self.cancelled or self.task_info.info.status == "cancelled"

    async def send_notice(self, *, level, message):
        await Publisher.send(
            id=self.task_info.task_id,
            type="task.notice",
            data=WSTaskNoticeData(level=level, message=message),
        )

    def publish(self, coro):
        # 进度回调由同步代码触发。任务结束前排空，异常由所属任务处理。
        self._writes.append(asyncio.create_task(coro))

    async def drain(self):
        failure = None
        while self._writes:
            batch, self._writes = self._writes, []
            results = await asyncio.gather(*batch, return_exceptions=True)
            for result in results:
                if isinstance(result, BaseException) and failure is None:
                    failure = result
        if failure is not None:
            raise failure


class ProjectExpander(Notifications, UserExpander):
    _pending_close = None
    _pending_restore = None

    async def retry_pending_close(self):
        pending = self._pending_close or self._pending_restore
        if pending is None:
            return
        device, display = pending
        if device is not self.device:
            raise RuntimeError("托管设备已改变，无法继续清理上个账号的设备")
        if self._pending_close is not None:
            await device.close()
            # 关闭已完成。恢复延迟、出错或被取消时只补恢复，不能再次关闭设备。
            self._pending_close = None
            self._pending_restore = pending
        if not await desktop.restore_display(display, get_logger("MaaFW").info):
            raise RuntimeError("上个账号的游戏分辨率尚未恢复")
        self._pending_restore = None

    async def check(self):
        self.begin_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self._round_started_at = time.time()
        self.check_result = await self._check()
        if self.check_result in BENIGN_SKIPS:
            return ScriptSkip(self.check_result)
        if self.check_result != "Pass":
            return self.check_result
        return None

    async def prepare(self):
        self._prepared = False
        if is_worker():
            return
        eligible = [
            entry
            for user in self.script_info.users.values()
            if (entry := self.resolve_user(user)) is not None
            and self.can_run_user(entry)
        ]
        if any(not self.limit_reached(user) for user in eligible):
            await self.prepare_project()

    async def prepare_project(self):
        if self._prepared:
            return
        await self.before_run()
        self._prepared = True

    async def dispatch_users(self, users):
        await super().dispatch_users(users)
        self._users_completed = True
        # 全部账号被过滤或已达次数上限时不会准备项目，也就不会进入项目结算。
        if not self._prepared:
            self._skipped = "跳过"
        await self._settle()
        if self._post_run_env_confirm and not self.stopped_manually:
            await self._ensure_project_environment("AfterRun")

    async def _push_signal_notices(self) -> None:
        if not self.signal_tracker.records():
            return
        try:
            await push_signal_notices(
                self.signal_tracker, script_name=self.script_info.name or "空白"
            )
        except Exception:
            get_logger("MaaFW").opt(exception=True).warning("推送全局信号通知失败")

    async def finish(self):
        try:
            try:
                await self.retry_pending_close()
            finally:
                if self.check_result == "Pass":
                    await self._settle()
        finally:
            await self.drain()


class AccountWorker(Notifications, AutoProxyWorker):
    config_view = desktop

    async def check(self):
        self._account_started = False
        self._replay = FailureReplay()
        self._writes = []
        if not self.expander.limit_reached(self.user_config):
            try:
                bound_game(self.script_config, self.user_config, self.device)
            except ValueError as exc:
                self.check_result = str(exc)
                await self.expander.record_user_state(
                    self.user_info, status="异常", reason=self.check_result
                )
                return self.check_result
            if self.device is not None and self.device is self.expander.device:
                await self.expander.retry_pending_close()
            await self.expander.prepare_project()
            self.maafw_runtime_pool_root = self.expander._runtime.root
            self.maafw_runtime_pool_id = self.expander._runtime.pool_id
            self.project_update_logs = self.expander._take_project_update_logs()
            self.expander.archive_user(self.user_config, self.cur_user_uid)
        self.check_result = await self.check_account()
        if self.check_result != "Pass":
            await self.script_info.set_log(self.check_result)
            if self.cur_user_item.status == "异常":
                return self.check_result
            await self.cur_user_item.set_state(status="跳过")
        return None

    async def prepare(self):
        if self.check_result == "Pass":
            await self._mark_run_started()
            await self.prepare_account()
        elif self.maintenance_skipped or self.project_busy_skipped:
            await self.prepare_account()
            self._append_log(self.check_result)

    async def main_logic(self):
        if self.check_result == "Pass":
            self._account_started = True
            await self.run_account()

    async def _prepare_device(self):
        plan = self.run_plan
        if plan.controllerType != "Win32":
            return await self._build_device_config(plan, self.interface_model)

        mode = self.config_view.game_launch_mode(self.script_config)
        if error := desktop.check_launch(mode, self.device):
            raise RuntimeError(error)
        if mode == "AttachOnly":
            config = await self._build_device_config(plan, self.interface_model)
            # 只有成功解析窗口后，关闭策略才可作用于绑定的客户端。
            self._desktop_attached = self.device is not None
            return config

        controller = find_controller(self.interface_model, plan.controllerName)
        configured_hwnd = self.config_view.configured_hwnd(self.script_config)
        wait = self.config_view.game_wait_time(self.script_config)
        # _desktop_opened 表示仍有清理责任，关闭失败后窗口可能已消失。
        if self._desktop_opened:
            if not await desktop.needs_relaunch(
                self.device, controller, configured_hwnd, wait
            ):
                return await self._build_device_config(plan, self.interface_model)
            self._append_log("未找到游戏窗口，重新启动游戏")

        if self._display_backup is None:
            self._display_backup = await desktop.prepare_display(
                self.device,
                self.config_view.game_resolution(self.script_config),
                self._append_log,
            )
        self._desktop_opened = True
        self._client_started = await desktop.start_client(
            self.device, controller, configured_hwnd, wait
        )
        return await self._build_device_config(plan, self.interface_model)

    async def _close_game(self) -> bool:
        if not self._desktop_opened and self._display_backup is None:
            return True
        try:
            if self._desktop_opened:
                await self.device.close()
                self._desktop_opened = False
                self._client_started = None
            return True
        except Exception as exc:
            self._append_log(f"关闭游戏失败（{exc}）")
            return False
        finally:
            try:
                if await desktop.restore_display(
                    self._display_backup, self._append_log
                ):
                    self._display_backup = None
            except (OSError, RuntimeError) as exc:
                # 备份留给收尾重试，不能让恢复异常覆盖关闭结果或任务取消。
                self._append_log(f"恢复游戏分辨率失败（{exc}）", warning=True)

    async def _terminate_runner_process(self) -> None:
        """停止时结束正在跑的 worker（运行服务 ``plan_stop``；没有在跑的就什么都不做）。"""

        operation = self._plan_op
        if operation is not None:
            operation.stop()

    async def _finish_device(self, *, failed: bool) -> None:
        if self._desktop_attached:
            mode = self.config_view.game_close_mode(self.script_config)
            if mode != "Always" and not (failed and mode == "OnFailure"):
                self._desktop_attached = False
                return
        try:
            if self.opened_emulator:
                await self._close_emulator()
            elif self._desktop_opened or self._display_backup is not None:
                if not await self._close_game():
                    raise RuntimeError("账号收尾未能关闭游戏")
                if self._display_backup is not None:
                    raise RuntimeError("账号收尾未能恢复游戏分辨率")
            elif self._desktop_attached:
                await self.device.close()
                self._desktop_attached = False
        except (Exception, asyncio.CancelledError):
            # 独立订阅由本账号收尾，L3 仅补关自己仍持有的继承设备。
            if self.device is not None and self.device is self.expander.device:
                if (
                    self.opened_emulator
                    or self._desktop_opened
                    or self._desktop_attached
                ):
                    self.expander._pending_close = (self.device, self._display_backup)
                elif self._display_backup is not None:
                    self.expander._pending_restore = (self.device, self._display_backup)
            raise

    async def _finalize_user(self) -> None:
        failed = True
        try:
            capture = (
                self._account_started
                and not self.run_complete
                and not self.stopped_manually
                and not self._is_maintenance_skip()
                and self.script_config.Run.failure_replay_enabled
            )
            async with self._replay.before_stop(failed=capture):
                await self._shutdown_runner()
            if self._user_teardown_pending:
                self._user_teardown_pending = False
                # 账号后脚本仍可能需要游戏窗口或模拟器。
                await self._run_after_task()
            failed = (
                not self.run_complete or self.stopped_manually or self.error is not None
            )
        finally:
            try:
                self._release_display_hold()
            finally:
                try:
                    await self._finish_device(failed=failed)
                except Exception as exc:
                    # 设备故障不改变已完成的账号结果。继承设备交给 L3 补关。
                    get_logger("MaaFW").opt(exception=True).warning("账号设备收尾失败")
                    self._append_log(f"账号设备收尾失败：{exc}", warning=True)

    async def _push_user_signal_notices(self) -> None:
        if self.user_config is None or not self.signal_tracker.records():
            return
        try:
            await push_user_signal_notices(
                self.signal_tracker,
                script_name=self.script_info.name or "空白",
                user_config=self.user_config,
            )
        except Exception:
            get_logger("MaaFW").opt(exception=True).warning("推送账号信号通知失败")

    async def finish_account(self) -> None:
        if self._user_finalized:
            return
        self._user_finalized = True
        self._held_publishes = []
        if self.stopped_manually:
            self._append_log("已手动停止", warning=True)
        # 收尾异常先写入本次历史，再交给宿主统一上报。
        try:
            try:
                await self._finalize_user()
            finally:
                # 宿主 final_task 仍持有账号锁，清理失败也必须结算本次业务。
                await self._settle_user()
        except Exception as error:
            with suppress(Exception):
                await self._mark_user_crashed(error)
            raise
        finally:
            try:
                if not self._history_saved:
                    await self._save_user_history()
            finally:
                # 历史保存失败也要尝试投递。退出 L4 后宿主立即撤销账号权限。
                try:
                    await self._push_user_signal_notices()
                finally:
                    self._release_held_publishes()
                    await asyncio.to_thread(self._history_temp.cleanup)

    async def finish(self):
        try:
            await self.finish_account()
        finally:
            try:
                await self._release_project_path()
            finally:
                self.expander.collect_account(self)
                await self.drain()
