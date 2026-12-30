#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team

#   This file is part of AUTO-MAS.

#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of the
#   License, or (at your option) any later version.

#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty of
#   MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
#   Affero General Public License for more details.

#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.

"""手动更新（``/maafw/update`` 的 ``apply``）放到后台跑，按脚本登记过程与结果，
页面刷新、切走、关掉前端再打开都能接回来（``/maafw/update/job``）。

为什么不走 dispatch 的 ``mode: "Update"``：那条路要 MaaFW 管理器新增一种任务模式、把
``update_project`` 的应用流程搬进去；它整段锁住脚本、进调度台的任务列表；结果只有任务
日志，没有编辑页要的结构化结果（版本、下载来源、CDK 状态）；任务结束后 ``task_info``
即删，刷新后取不回结果。这里只在 ``update_project`` 外面包一层后台执行加登记：

- 同一脚本同时只有一份：进行中再发起 ``apply`` 直接接上那一份，拿到的是同一个结果。
- 登记只在进程内、不落盘：保留到这个脚本下一次手动更新开始或插件停用。
- 进度事件沿用 ``maafw.project-update.progress`` 的字段，由插件记录（只记这次应用
  自己的事件，应用期间别处发起的检查更新不记）；同阶段连续的
  进度只留最新一条，日志行只留最近 ``MAX_LOG_EVENTS`` 条，前端按顺序重放即可还原面板。
- 「检查更新」（``check``）照旧同步做完、不登记；编辑页服务要的检查过程由
  ``check_project_update`` 随结果一次交回。
- 插件退出时给作业设置停止令牌，下载、构建和预检在各自的安全停止点收尾。
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from auto_mas_core import BackgroundTaskHandle
from auto_mas_core.host.models_schema import (
    MaaFWProjectUpdateData,
    MaaFWProjectUpdateJobData,
    MaaFWProjectUpdateJobResult,
    WSMaaFWProjectUpdateProgressData,
)
from auto_mas_core.host.utils import get_logger
from auto_mas_core.services import wait_until_settled

from maafw_project_update._messages import render, tr
from maafw_project_update.api.common import MaaFWApiReply, maafw_managed
from maafw_project_update.host import service_slot

# 与前端更新面板日志框的上限一致（updateProgress.ts 的 MAX_UPDATE_LOG_LINES）。
MAX_LOG_EVENTS = 300
UPDATE_INTERRUPTED = "MFW 项目更新被中断"

_logger = get_logger("MaaFW 项目更新")


@dataclass
class _ManualUpdateJob:
    script_id: str
    owner: str
    started_at: datetime
    job_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    task: BackgroundTaskHandle[None] | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event)
    finished_at: datetime | None = None
    events: list[WSMaaFWProjectUpdateProgressData] = field(default_factory=list)
    log_events: int = 0
    result: MaaFWApiReply | None = None


# 表的写入、工作线程发布事件以及快照复制共用这把锁。请求查找只在宿主事件循环上执行。
_jobs_lock = threading.Lock()
_jobs: dict[str, _ManualUpdateJob] = {}


def _now() -> datetime:
    return datetime.now()


# 当前上下文属于哪一次后台手动更新：只在 _run_apply 里设。同一脚本应用期间别的客户端发起的
# 「检查更新」也产生同一种进度事件，不能按托管 ID 认领，否则检查的终态被存进应用的过程、重放时
# 让后面应用的进度全被忽略。
_current_job: ContextVar[_ManualUpdateJob | None] = ContextVar(
    "maafw_manual_update_job", default=None
)


def current_update_job() -> _ManualUpdateJob | None:
    """本上下文所属的后台手动更新；不在其中（检查更新等）为 ``None``。

    进度出口在事件循环上建好时取一次并自己留着：核心包可能从自己起的线程回调，那里没有
    这份上下文。
    """

    return _current_job.get()


def record_update_progress(
    job: _ManualUpdateJob | None, data: WSMaaFWProjectUpdateProgressData
) -> None:
    """把一条进度记进所属的手动更新。

    ``job`` 为 ``None``（只是检查更新）或已结束时什么都不做。可从任意线程调用。
    """

    if job is None:
        return
    with _jobs_lock:
        if job.finished_at is not None:
            return
        _append_event(job, data.model_copy())


def _append_event(
    job: _ManualUpdateJob, data: WSMaaFWProjectUpdateProgressData
) -> None:
    events = job.events
    if data.stage == "log":
        events.append(data)
        job.log_events += 1
        if job.log_events > MAX_LOG_EVENTS:
            for index, event in enumerate(events):
                if event.stage == "log":
                    del events[index]
                    job.log_events -= 1
                    break
        return
    # 下载 / 解压 / 覆盖的进度一秒好几条：与上一条非日志事件同阶段、都不带日志行时
    # 原地换成新的，重放结果不变（这几个阶段的数字只看最新一条）。
    for index in range(len(events) - 1, -1, -1):
        previous = events[index]
        if previous.stage == "log":
            continue
        if previous.stage == data.stage and not previous.log and not data.log:
            events[index] = data
            return
        break
    events.append(data)


def _owner_for(script_id: str) -> str | None:
    try:
        return maafw_managed(script_id).owner_name
    except (KeyError, ValueError, TypeError):
        return None


async def _apply_until_stopped(job: _ManualUpdateJob) -> MaaFWApiReply:
    """任务组会在 on_teardown 前取消作业。先通知事务停止，实际停写前不交还项目。"""
    # 延迟导入：update.py 在模块顶层导入本模块，避免循环导入。
    from maafw_project_update.api.update import update_project

    if job.cancel_event.is_set():
        raise asyncio.CancelledError
    if _owner_for(job.script_id) != job.owner:
        return MaaFWApiReply.error(409, tr("job.changedBefore"))
    # 这个子操作只能活在当前后台作业内。文件事务可能还在工作线程中持有预约，
    # 不能把取消直接送进它的 finally，否则换入尚未退出就会释放锁。
    operation = asyncio.ensure_future(update_project(job.script_id, "apply"))
    try:
        return await asyncio.shield(operation)
    except asyncio.CancelledError:
        job.cancel_event.set()
        try:
            await wait_until_settled(operation)
        except Exception:
            _logger.exception(tr("job.cleanupFailed"))
        raise


async def _run_apply(job: _ManualUpdateJob) -> None:
    reply: MaaFWApiReply | None = None
    # 任务有自己的上下文副本，这里设的只在这次更新里可见
    _current_job.set(job)
    try:
        reply = await _apply_until_stopped(job)
        reply = MaaFWApiReply(
            code=reply.code,
            message=reply.message,
            data=reply.data,
            job_id=job.job_id,
        )
    except asyncio.CancelledError:
        reply = MaaFWApiReply(
            code=500,
            message=tr("update.interrupted", fallback=UPDATE_INTERRUPTED),
            job_id=job.job_id,
        )
        raise
    except Exception as exc:
        _logger.opt(exception=True).warning(
            f"MFW 后台手动更新异常: script={job.script_id} {type(exc).__name__}: {exc}"
        )
        reply = MaaFWApiReply(
            code=500,
            message=tr("update.failed", reason=exc),
            job_id=job.job_id,
        )
    finally:
        with _jobs_lock:
            job.result = reply or MaaFWApiReply.error(
                500, tr("update.interrupted", fallback=UPDATE_INTERRUPTED)
            )
            job.finished_at = _now()
        result = job.result
        elapsed = (job.finished_at - job.started_at).total_seconds()
        _logger.info(
            f"MFW 后台手动更新结束: script={job.script_id} code={result.code} "
            f"用时 {elapsed:.1f} 秒 结果: {result.message or ''}"
        )


def _interrupted_before_start(job: _ManualUpdateJob) -> None:
    # 后台组可在首次调度前关闭，此时 _run_apply 的 finally 还没有建立。
    with _jobs_lock:
        if job.finished_at is None:
            job.result = MaaFWApiReply(
                code=500,
                message=tr("update.interrupted", fallback=UPDATE_INTERRUPTED),
                job_id=job.job_id,
            )
            job.finished_at = _now()


async def apply_project_update(script_id: str) -> MaaFWApiReply:
    """``/maafw/update`` 的 ``apply``：在后台开始一次手动更新并等它结束。

    同一脚本已有进行中的手动更新时不再起一份，等的就是那一份。请求断开（页面刷新、
    关掉前端）不影响后台的更新，结果留在登记里，由 ``/maafw/update/job`` 取回。
    """

    owner = _owner_for(script_id)
    if not owner:
        return MaaFWApiReply.error(400, tr("job.invalid"))
    # 查与登记之间没有 await：同一事件循环上并发的两次发起不会都起一份。
    job = _jobs.get(script_id)
    if job is not None and job.finished_at is None and job.task is not None:
        if job.owner != owner:
            return MaaFWApiReply.error(409, tr("job.previousActive"))
        _logger.info(
            f"MFW 手动更新已在进行（{job.started_at.isoformat(timespec='seconds')} 开始），"
            f"接上这一份: script={script_id}"
        )
    else:
        job = _ManualUpdateJob(script_id=script_id, owner=owner, started_at=_now())
        spawn = service_slot.spawner()
        if spawn is None or (handle := spawn(lambda: _run_apply(job))) is None:
            return MaaFWApiReply.error(503, tr("job.unavailable"))
        job.task = handle
        handle.add_done_callback(lambda _: _interrupted_before_start(job))
        with _jobs_lock:
            _jobs[script_id] = job
        _logger.info(f"MFW 手动更新在后台开始: script={script_id}")
    # 只等待完成，不提取一次性结果，取消单个请求不会取消后台组里的作业。
    assert job.task is not None
    await job.task.wait_done()
    if _owner_for(script_id) != owner:
        return MaaFWApiReply.error(409, tr("job.changedDuring"))
    assert job.result is not None
    return job.result


def clear_update_jobs() -> None:
    """停用时清理回放数据。执行中的作业仍由原任务组持有并负责等待收尾。"""
    with _jobs_lock:
        for job in _jobs.values():
            if job.finished_at is None:
                job.cancel_event.set()
        _jobs.clear()


def running_update_jobs() -> list[str]:
    """还没结束的后台手动更新（托管 ID）：插件停用前据此拒绝（``teardown_blockers``）。"""

    with _jobs_lock:
        return [
            script_id
            for script_id, job in _jobs.items()
            if job.finished_at is None and job.task is not None and not job.task.done()
        ]


async def run_project_update(script_id: str, action: str) -> MaaFWApiReply:
    """``/maafw/update``：``check`` 照旧同步做完，``apply`` 走后台登记。"""

    if action == "apply":
        return await apply_project_update(script_id)
    from maafw_project_update.api.update import update_project

    return await update_project(script_id, action)


async def check_project_update(
    script_id: str,
) -> tuple[MaaFWApiReply, list[WSMaaFWProjectUpdateProgressData]]:
    """检查更新并交回过程事件（日志行、标红的「项目发错版本号」、结论）。

    借一份不登记的作业收事件：不进 ``_jobs``，不影响正在进行或上一次的手动更新。
    """

    from maafw_project_update.api.update import update_project

    job = _ManualUpdateJob(script_id=script_id, owner="", started_at=_now())
    token = _current_job.set(job)
    try:
        reply = await update_project(script_id, "check")
    finally:
        _current_job.reset(token)
    with _jobs_lock:
        job.finished_at = _now()
        return reply, list(job.events)


def _job_data(job: _ManualUpdateJob) -> MaaFWProjectUpdateJobData:
    with _jobs_lock:
        finished_at = job.finished_at
        events = [event.model_copy() for event in job.events]
        result = job.result
    job_result = None
    if finished_at is not None and result is not None:
        data = result.data if isinstance(result.data, MaaFWProjectUpdateData) else None
        job_result = MaaFWProjectUpdateJobResult(
            code=result.code, message=render(result.message or ""), data=data
        )
    return MaaFWProjectUpdateJobData(
        state="running" if finished_at is None else "finished",
        jobId=job.job_id,
        startedAt=job.started_at.isoformat(timespec="seconds"),
        finishedAt=(finished_at.isoformat(timespec="seconds") if finished_at else None),
        events=events,
        result=job_result,
    )


def request_project_update_stop(
    script_id: str, job_id: str
) -> Literal["stop_requested", "finished"] | None:
    """仅停止当前托管对应的这一次更新，不提前结束或释放其目录预留。"""
    owner = _owner_for(script_id)
    with _jobs_lock:
        job = _jobs.get(script_id)
        if job is None or job.owner != owner or job.job_id != job_id:
            return None
        if job.finished_at is not None:
            return "finished"
        job.cancel_event.set()
        return "stop_requested"


async def project_update_job(script_id: str, *, wait: bool = False) -> MaaFWApiReply:
    """``/maafw/update/job``：该脚本当前或最近一次手动更新的过程快照与结果。

    ``wait`` 为真且正在更新时等它结束再返回（请求断开不影响更新）。页面刷新后先不等、
    取一次快照还原面板，再带 ``wait`` 等结果。
    """

    owner = _owner_for(script_id)
    if not owner:
        return MaaFWApiReply.error(400, tr("job.invalid"))

    job = _jobs.get(script_id)
    if job is None or job.owner != owner:
        return MaaFWApiReply(data=MaaFWProjectUpdateJobData())
    if wait and job.finished_at is None and job.task is not None:
        _logger.info(f"等待进行中的 MFW 手动更新结束: script={script_id}")
        await job.task.wait_done()
        if _owner_for(script_id) != owner:
            return MaaFWApiReply.error(409, tr("job.changedWhileWaiting"))
    return MaaFWApiReply(data=_job_data(job))
