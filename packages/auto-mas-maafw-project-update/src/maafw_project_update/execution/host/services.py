"""运行的 29 个服务操作（``maafw.runner.v1.<操作>``），混进插件类。

契约见 MFW 服务化实施方案 §3.2（细节照同目录 ``契约-maafw_project_update.execution.md``）。这里只是包装：
跑计划、运行前设置、桌面游戏、设备配置都转调本包原有的 ``MaaFWPlanRun``、``MaaFWPretaskRunner``、
``MaaFWDesktopGame``、``device_config``，那些类与函数原样保留，专项照旧能直接用。

- 请求先经 ``contract.py`` 校验；多出来的键只按键名记 debug，请求本身一律不进日志（里面有解密后的
  密码与打码值）。
- 账号句柄（``account_open``）：一个账号这一轮的桌面游戏与运行前设置两个对象跨尝试保留在这里，
  它们的事件交给本账号当前在跑的那个作业；``account_close`` 总是成功，账号下还有作业时延后到最后一个
  作业结束再丢（§2.3、§11 R4）。同一账号同一族作业同时只能有一个（``account_busy``）。
- 长操作用解析库 ``service_calls.HandleTable``：作业任务在 ``*_start`` 这次调用里
  ``asyncio.create_task`` 建，读得到调用方的 ``current_process_scope``。
  设备由调用方以显式参数借用；不能用 ``background_tasks.spawn``（它换成脱离作用域的上下文）。
- ``_stop``（``desktop_launch``、``pretask``、``plan`` 三族）取消作业任务，走原来调用方被取消时的
  同一条 ``CancelledError`` 路径；另外三族的清理不许中途放弃，不登记 ``_stop``，退出时的「置停止」也不取消它们。

本模块顶层不导入 SDK 与运行流程模块：插件类在宿主里才建，测试也能不带宿主导入它。流程模块在
服务方法体里（事件循环上）导入。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from maafw_interface.host.service_calls import (
    HandleTable,
    ServiceJob,
)

from maafw_project_update._messages import tr

from .. import contract
from ._sdk import get_logger

logger = get_logger("MaaFW 插件自动代理")

#: 提供方被重载 / 停用后旧句柄的固定话（实施方案 §1 第 12 条）。
UNKNOWN_HANDLE_MESSAGE = "MFW 运行插件已重新加载或停用，本次运行的结果拿不到了"
UNKNOWN_ACCOUNT_MESSAGE = "MFW 运行插件里找不到这个账号的运行状态（可能已重新加载）"
ACCOUNT_BUSY_MESSAGE = "这个账号还有运行插件的同类作业没结束"
CANCELLED_MESSAGE = "已停止"
#: 拒绝停用、重载、卸载（沿用原来那一句，N 数有在途作业的账号，§2.7）。
BLOCKER_RUNS = "MFW 运行积木还有 {count} 个运行没有结束，请先停止任务再操作"
#: 退出时（``on_teardown``）最多等多久：Runtime 关机只给后端约 5 秒。
TEARDOWN_WAIT_SECONDS = 2.0

#: 设备配置失败时把 ``RuntimeError`` 原文认成 code（文案照旧，调用方照抛 ``RuntimeError(message)``）。
_HWND_NOT_IN_SESSION = "配置的窗口句柄不在桌面分身内"
_WINDOW_NOT_FOUND = "未找到匹配 MaaFW Win32 controller 的窗口"


def _ignore_stop(_reason: str | None) -> None:
    """没有取消点的族：``_stop`` 不登记，退出时的「置停止」也不取消作业任务。"""


def _forward_event(emit: Callable[..., None], event: Any) -> None:
    """``plan_run`` 的四种事件对象换成服务事件（``log`` / ``point`` / ``record`` / ``stage``）。"""

    from .plan_run import (
        MaaFWPlanRunLog,
        MaaFWPlanRunPoint,
        MaaFWPlanRunRecord,
        MaaFWPlanRunStage,
    )

    if isinstance(event, MaaFWPlanRunLog):
        emit("log", message=event.message, warning=bool(event.warning))
    elif isinstance(event, MaaFWPlanRunPoint):
        emit("point", stage=event.stage, state=event.state, key=event.key)
    elif isinstance(event, MaaFWPlanRunRecord):
        emit("record", data=event.data)
    elif isinstance(event, MaaFWPlanRunStage):
        emit("stage", stage=event.stage, ok=event.ok)
    else:  # pragma: no cover - 事件出口只发这四种
        logger.debug(f"MFW 运行插件收到不认识的事件: {type(event).__name__}")


@dataclass
class _Account:
    """一个账号这一轮的运行状态（跨尝试保留）。"""

    account_id: str
    owner: str
    label: str
    pretasks: Any = None
    #: 族 → 没结束的作业句柄（同族同时只能有一个）。
    active: dict[str, str] = field(default_factory=dict)
    #: 没结束的作业（含已脱手的），按句柄。
    jobs: dict[str, ServiceJob] = field(default_factory=dict)
    #: 两个对象的事件此刻交给哪个作业。
    pretask_job: ServiceJob | None = None
    #: ``account_close`` 时还有作业：作业都结束后丢掉。
    close_deferred: bool = False

    def forward(self, which: str, event: Any) -> None:
        job = self.pretask_job
        if job is not None and not job.finished:
            _forward_event(job.emit, event)
            return
        # 没有作业在收：只记后端日志（例如脱手后收尾里的话）
        message = getattr(event, "message", None)
        if isinstance(message, str):
            logger.info(message)


class RunnerServices:
    """运行服务操作；插件类混进它（``plugin.py``），也可以单独构造做测试。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._handles = HandleTable(unknown_handle_message=UNKNOWN_HANDLE_MESSAGE)
        self.environment = None
        self._accounts: dict[str, _Account] = {}

    # ------------------------------------------------------------------
    # 公共小件
    # ------------------------------------------------------------------

    def _parse(self, op: str, request: Any) -> tuple[Any, dict[str, Any] | None]:
        parsed, failure, extra = contract.parse_request(op, request)
        if extra:
            logger.debug(
                f"MFW 运行插件 {op} 请求里有不认识的键，已忽略：{', '.join(extra)}"
            )
        return parsed, failure

    @staticmethod
    def _failure(code: str, message: str, **detail: Any) -> dict[str, Any]:
        return {"ok": False, "code": code, "message": message, "detail": detail}

    def attach(self, reservation_id: str, script_id: str) -> None:
        from .pretask_run import MaaFWPretaskRunner

        account = _Account(reservation_id, script_id, "")
        account.pretasks = MaaFWPretaskRunner(
            lambda event: account.forward("pretask", event)
        )
        self._accounts[reservation_id] = account

    def _account(
        self, account_id: Any, *, allow_closing: bool = False
    ) -> _Account | None:
        account = (
            self._accounts.get(account_id) if isinstance(account_id, str) else None
        )
        if account is None or (account.close_deferred and not allow_closing):
            return None
        return account

    def _unknown_account(self) -> dict[str, Any]:
        return self._failure("unknown_account", UNKNOWN_ACCOUNT_MESSAGE)

    def _start_account_job(
        self,
        account: _Account,
        family: str,
        body: Callable[[ServiceJob], Any],
        *,
        stoppable: bool,
    ) -> dict[str, Any]:
        """在账号下建一个作业；同族已有一个没结束时 ``account_busy``。"""

        if account.active:
            return self._failure("account_busy", ACCOUNT_BUSY_MESSAGE, family=family)

        async def run(job: ServiceJob) -> Any:
            if not stoppable:
                job.on_stop(_ignore_stop)
            try:
                return await body(job)
            finally:
                self._job_finished(account, family, job)

        started = self._handles.start(
            family,
            run,
            stop_grace=None,
            failure_code="run_failed",
            cancelled_result=self._failure("cancelled", CANCELLED_MESSAGE),
        )
        handle = started["handle"]
        job = self._handles.get(family, {"handle": handle})
        account.active[family] = handle
        if job is not None:
            account.jobs[handle] = job
        if job and job.task:
            job.task.add_done_callback(
                lambda _: self._job_finished(account, family, job)
            )
        return {"ok": True, "job_id": handle, "can_stop": stoppable, "stop_grace": None}

    def _job_finished(self, account: _Account, family: str, job: ServiceJob) -> None:
        if account.active.get(family) == job.handle:
            del account.active[family]
        account.jobs.pop(job.handle, None)
        if account.pretask_job is job:
            account.pretask_job = None
        if account.close_deferred and not account.jobs:
            self._drop_account(account)

    def _drop_account(self, account: _Account) -> None:
        if self._accounts.get(account.account_id) is account:
            del self._accounts[account.account_id]

    @staticmethod
    def _process_scope() -> Any:
        from auto_mas_core.host.utils_common_process_scope import current_process_scope

        return current_process_scope.get()

    # ------------------------------------------------------------------
    # 普通操作
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # 桌面游戏
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # 运行前设置
    # ------------------------------------------------------------------

    async def pretask_start(self, request: Any = None) -> dict[str, Any]:
        parsed, failure = self._parse("pretask_start", request)
        if failure is not None:
            return failure
        account = self._account(parsed.reservation_id)
        if account is None:
            return self._unknown_account()
        from maafw_interface.runner.models import MaaFWPretaskRunPlan
        from pydantic import ValidationError

        from .pretask_run import MaaFWPretaskError, MaaFWPretaskRunRequest

        pretasks = []
        for index, item in enumerate(parsed.pretasks):
            try:
                pretasks.append(MaaFWPretaskRunPlan.model_validate(item))
            except ValidationError as exc:
                return contract.invalid_request(
                    contract.error_entries(exc), prefix=("pretasks", index)
                )
        run_request = MaaFWPretaskRunRequest(
            project_path=parsed.project_path,
            pretasks=pretasks,
            run_time_limit_minutes=parsed.run_time_limit_minutes,
            plan_env=dict(parsed.plan_env),
            extra_env=dict(parsed.extra_env),
            secrets=list(parsed.secrets),
        )

        async def body(job: ServiceJob) -> dict[str, Any]:
            account.pretask_job = job
            try:
                await account.pretasks.run(run_request)
            except asyncio.CancelledError:
                return self._failure("cancelled", CANCELLED_MESSAGE)
            except MaaFWPretaskError as exc:
                return self._failure(
                    "pretask_failed", str(exc), exception_type=type(exc).__name__
                )
            except Exception as exc:  # noqa: BLE001 - 起进程失败等
                return self._failure(
                    "run_failed", str(exc), exception_type=type(exc).__name__
                )
            return {"ok": True}

        return self._start_account_job(account, "pretask", body, stoppable=True)

    # ------------------------------------------------------------------
    # 跑一份计划
    # ------------------------------------------------------------------

    async def plan_start(self, request: Any = None) -> dict[str, Any]:
        parsed, failure = self._parse("plan_start", request)
        if failure is not None:
            return failure
        account = self._account(parsed.reservation_id)
        if account is None:
            return self._unknown_account()
        from pathlib import Path

        from maafw_interface.interface.agent_command import MaaFWAgentCommandPlan
        from maafw_interface.interface.models import MaaFWAgent
        from maafw_interface.runner.models import MaaFWDeviceConfig, MaaFWRunPlan
        from pydantic import ValidationError

        from .plan_run import MaaFWPlanRun, MaaFWPlanRunRequest

        try:
            plan = MaaFWRunPlan.model_validate(parsed.plan)
        except ValidationError as exc:
            return contract.invalid_request(
                contract.error_entries(exc), prefix=("plan",)
            )
        declared = []
        for index, item in enumerate(parsed.declared_agents):
            try:
                declared.append(MaaFWAgent.model_validate(item))
            except ValidationError as exc:
                return contract.invalid_request(
                    contract.error_entries(exc), prefix=("declared_agents", index)
                )
        # 整份 dump 时 declaredAgents 被 exclude 丢掉，另带过来再装回去（§11 D1）
        plan.declaredAgents = declared
        try:
            device_config = MaaFWDeviceConfig.model_validate(parsed.device_config)
        except ValidationError as exc:
            return contract.invalid_request(
                contract.error_entries(exc), prefix=("device_config",)
            )
        agent_plans = None
        if parsed.agent_plans is not None:
            try:
                agent_plans = tuple(
                    MaaFWAgentCommandPlan.model_validate(item)
                    for item in parsed.agent_plans
                )
            except ValidationError as exc:
                return contract.invalid_request(
                    contract.error_entries(exc), prefix=("agent_plans",)
                )
        # 这次调用里读：桌面游戏刚启动的时刻、桌面分身目标、ModAVD 的模拟器入口
        run_request = MaaFWPlanRunRequest(
            project_path=Path(parsed.project_path),
            plan=plan,
            device_config=device_config,
            runtime_pool_root=Path(parsed.runtime_pool_root),
            runtime_pool_id=parsed.runtime_pool_id,
            lease_owner=parsed.lease_owner,
            run_time_limit_minutes=parsed.run_time_limit_minutes,
            attachment_root=Path(parsed.attachment_root),
            task_time_limit_seconds=parsed.task_time_limit_seconds,
            task_time_limit_overrides=dict(parsed.task_time_limit_overrides),
            task_deadlines=dict(parsed.task_deadlines),
            loop_guard=parsed.loop_guard,
            run_secrets=list(parsed.run_secrets),
            project_log_secrets=list(parsed.project_log_secrets),
            redaction_notice=parsed.redaction_notice,
            game_started_at=parsed.game_started_at,
            game_start_disk_quiet=parsed.game_start_disk_quiet,
            game_wait_seconds=parsed.game_wait_seconds,
            proxy_url=parsed.proxy_url,
            agent_plans=agent_plans,
            extra_env=dict(parsed.extra_env),
            avd_extras=parsed.avd is not None,
        )
        services = self.environment

        async def body(job: ServiceJob) -> dict[str, Any]:
            from .plan_run import MaaFWRunTimeoutError, MaaFWTaskDeadlineExpired

            run = MaaFWPlanRun(
                run_request,
                lambda event: _forward_event(job.emit, event),
                services=services,
            )

            def detail(**extra: Any) -> dict[str, Any]:
                return {**_plan_extras(run), **extra}

            try:
                outcome = await run.run()
            except asyncio.CancelledError:
                return self._failure("cancelled", CANCELLED_MESSAGE, **detail())
            except MaaFWRunTimeoutError as exc:
                return self._failure(
                    "run_timeout",
                    str(exc),
                    **detail(exception_type=type(exc).__name__),
                )
            except MaaFWTaskDeadlineExpired as exc:
                return self._failure(
                    "task_deadline_expired",
                    str(exc),
                    **detail(
                        task_name=exc.task_name, exception_type=type(exc).__name__
                    ),
                )
            except Exception as exc:  # noqa: BLE001 - 借环境失败、ModAVD 门槛、worker 没回结果……
                return self._failure(
                    "run_failed", str(exc), **detail(exception_type=type(exc).__name__)
                )
            return {
                "ok": True,
                "result": outcome.result.model_dump(mode="json"),
                **_plan_extras(run),
            }

        return self._start_account_job(account, "plan", body, stoppable=True)

    # ------------------------------------------------------------------
    # 停用、退出
    # ------------------------------------------------------------------

    def service_blockers(self) -> list[str]:
        """``teardown_blockers`` 的内容：只读内存表，不等。

        N 数有在途作业（含已脱手、还在跑的 ``desktop_quit``、``pretask_kill``）的账号；专项还走旧路径、
        直接跑 ``MaaFWPlanRun`` 的那些运行照旧也算（``active_plan_runs`` 减去作业里跑着的计划）。
        """

        from .plan_run import active_plan_runs

        active_accounts = [
            account for account in self._accounts.values() if account.jobs
        ]
        service_plans = len(self._handles.active(("plan",)))
        legacy_runs = max(0, active_plan_runs() - service_plans)
        count = len(active_accounts) + legacy_runs
        if count:
            return [tr("blocker.runs", count=count, fallback=BLOCKER_RUNS)]
        return []


def _plan_extras(run: Any) -> dict[str, Any]:
    """计划作业结束时运行对象上的附件、原生报错行、agent 计划（失败时也有）。"""

    plans = run.agent_plans
    return {
        "attachments": [
            {
                "path": str(item.path),
                "kind": item.kind,
                "role": item.role,
                "display_name": item.display_name,
            }
            for item in run.attachments
        ],
        "native_errors": [str(line) for line in run.native_errors],
        "agent_plans": None
        if plans is None
        else [plan.model_dump(mode="json") for plan in plans],
    }


def _done(failure: dict[str, Any]) -> Any:
    async def value() -> dict[str, Any]:
        return failure

    return value()


__all__ = [
    "ACCOUNT_BUSY_MESSAGE",
    "BLOCKER_RUNS",
    "TEARDOWN_WAIT_SECONDS",
    "UNKNOWN_ACCOUNT_MESSAGE",
    "UNKNOWN_HANDLE_MESSAGE",
    "RunnerServices",
]
