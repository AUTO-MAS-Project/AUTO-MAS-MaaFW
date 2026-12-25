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

"""``/maafw/agent-env/prepare`` 背后的业务：预备 Runner 运行时与各 agent 的 Python 环境。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from auto_mas_core.host.core import Config
from auto_mas_core.host.models_schema import (
    MaaFWAgentEnvInfo,
    MaaFWAgentEnvPrepareData,
)
from auto_mas_core.host.utils import get_logger, sanitize_log_message
from maafw_interface.interface.loader import (
    MaaFWInterfaceLoadError,
    load_interface_model_cached,
)
from maafw_interface.log_redact import DETAIL_LOG_PREFIX, mask_home_path

from maafw_project_update._messages import tr
from maafw_project_update.api.common import (
    MaaFWApiReply,
    maafw_effective_root,
    maafw_managed,
)
from maafw_project_update.api.embedded import embedded_summary_lines
from maafw_project_update.core.project_update.state import redact_text
from maafw_project_update.host.update_credentials import (
    resolve_update_proxy_url,
)

_maafw_env_logger = get_logger("MFW 运行环境")


def _maafw_agent_env_prepare_data(
    root_path: Path,
    result: Mapping[str, Any],
    logs: list[str],
    *,
    cached: bool,
    previously_prepared: bool = False,
) -> MaaFWAgentEnvPrepareData:
    """把 ``prepare_project_environment()`` 的结果摊平成响应体。

    缓存命中与实际准备两条路共用，免得两边的字段各写一份、慢慢长歪。
    """

    runtime = result.get("runtime")
    runtime = runtime if isinstance(runtime, Mapping) else {}
    agent_payload = result.get("agents")
    agent_payload = agent_payload if isinstance(agent_payload, Mapping) else {}
    raw_plans = agent_payload.get("plans")
    raw_plans = raw_plans if isinstance(raw_plans, list) else []

    agents = [
        MaaFWAgentEnvInfo(
            childExec=str(plan.get("childExec") or ""),
            executable=str(plan.get("executable") or ""),
            runtimeKind=plan.get("runtimeKind"),
            isolatedVenvPath=plan.get("isolatedVenvPath"),
            fallbackReason=plan.get("fallbackReason"),
        )
        for plan in raw_plans
        if isinstance(plan, Mapping)
    ]

    return MaaFWAgentEnvPrepareData(
        path=str(root_path),
        agentCount=len(agents),
        agents=agents,
        logs=logs,
        runtimeId=runtime.get("runtimeId"),
        poolId=runtime.get("poolId"),
        pythonExecutable=runtime.get("pythonExecutable"),
        venvPath=runtime.get("venvPath"),
        maafwVersion=runtime.get("maafwVersion"),
        cached=cached,
        previouslyPrepared=previously_prepared,
        preparedAt=result.get("preparedAt"),
    )


def _panel_text(line: Any) -> str:
    """回包、进度和应用日志使用同一份脱敏文本，不保留凭据或下载参数。"""

    return mask_home_path(redact_text(sanitize_log_message(str(line))))


async def prepare_agent_env(
    script_id: str | None,
    path: str,
    force: bool,
    *,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> MaaFWApiReply:
    """按项目 interface 预备运行环境；项目输入指纹没变且环境还在时直接还回上次结果。

    ``force`` 跳过这层缓存（用户手动重试）。``on_progress`` 在事件循环上收过程：逐行日志
    （``stage`` 为 ``log``）与各阶段的百分比，字段见 ``contract.EditorPrepareProgress``。
    """

    # 指纹、缓存、路由、准备与导入检查都在 agent 环境插件（``env_lookup`` / ``runtime_route`` /
    # ``prepare_*`` 服务）；端点仍在请求里等准备做完。
    from maafw_project_update.host import agent_env_client
    from maafw_project_update.host.project_path import (
        is_project_updating,
        release_project_path,
        try_reserve_project_path,
    )

    logs: list[str] = []
    progress_id = str(script_id or "").strip()

    def append_log(line: str) -> None:
        if str(line).startswith(DETAIL_LOG_PREFIX):
            # 详情行（健康检查的完整 traceback）只进后端日志，不进面板
            _maafw_env_logger.info(sanitize_log_message(str(line)))
            return
        text = _panel_text(line)
        _maafw_env_logger.info(text)
        logs.append(text)
        if on_progress is not None:
            on_progress(
                {
                    "stage": "log",
                    "status": "running",
                    "message": text,
                    "percent": None,
                    "log": text,
                }
            )

    root_path, error = await maafw_effective_root(script_id, path)
    if root_path is None:
        return MaaFWApiReply.error(400, error)
    if not root_path.is_dir():
        return MaaFWApiReply.error(400, tr("env.invalidPath"))

    # 与运行、更新共用同一把项目锁：同一目录同时准备/运行会互相踩。
    reservation_key = await try_reserve_project_path(root_path)
    if reservation_key is None:
        # 占着预约的多半是这个脚本自己的运行（整轮持有），编辑页一打开就会撞上。上次准备
        # 的结果只读地看一眼还能不能用：运行期间项目文件不动，指纹稳定；运行期写的
        # debug / config 等不进指纹。命中就照常回「已就绪」，免得把好好的环境报成准备失败。
        # 用户点的强制重新准备照旧拒绝——那要真的重跑一遍，必须等预约放开。
        # 项目正在更新时也照旧拒绝：此刻目录可能是更新的中间态，算出来的指纹不可信
        # （下面拿到预约的那条路也是为此才在锁内算指纹）。
        busy_cached = None
        if not force and not is_project_updating(root_path):
            try:
                busy_cached = agent_env_client.raise_for_failure(
                    await agent_env_client.call(
                        "env_lookup", {"project_path": str(root_path)}
                    )
                ).get("cached")
            except Exception as exc:  # noqa: BLE001 - 读不了缓存就按「忙」回
                _maafw_env_logger.debug(f"项目忙时读取运行环境缓存失败：{exc}")
            if busy_cached is not None:
                prepared_at = str(busy_cached.get("preparedAt") or "")
                append_log(
                    tr("env.busyCached")
                    + (tr("env.lastPrepared", time=prepared_at) if prepared_at else "")
                )
                return MaaFWApiReply(
                    message=tr("env.ready"),
                    data=_maafw_agent_env_prepare_data(
                        root_path, busy_cached, logs, cached=True
                    ),
                )
        return MaaFWApiReply.error(
            409,
            tr("env.busy"),
            MaaFWAgentEnvPrepareData(path=str(root_path), logs=logs),
        )

    try:
        # 目录字段只显示副本位置，「项目跑在导入副本上」这件事只在日志里交代
        if progress_id:
            for line in await asyncio.to_thread(embedded_summary_lines, progress_id):
                append_log(line)
        # 指纹哈希的是 interface / requirements / uv.lock 这些「脚本更新了没」
        # 的输入，所以项目一更新缓存自然失效。放在拿到项目锁之后：此刻没人在
        # 更新这个目录，算出来的指纹不会是半个更新中间态。
        # 界面要分「运行环境准备完成」和「运行环境更新完成」两句话，在写入新缓存前先看一眼：
        # 上次准备时的输入与这次相同（强制重新准备一个没变过的项目）不算更新。
        lookup = agent_env_client.raise_for_failure(
            await agent_env_client.call(
                "env_lookup",
                {"project_path": str(root_path), "want_previously_prepared": True},
            )
        )
        fingerprint = lookup.get("fingerprint")
        previously_prepared = bool(lookup.get("previously_prepared"))
        if not force:
            cached_result = lookup.get("cached")
            if cached_result is not None:
                prepared_at = str(cached_result.get("preparedAt") or "")
                append_log(
                    tr("env.cached")
                    + (tr("env.lastPrepared", time=prepared_at) if prepared_at else "")
                )
                return MaaFWApiReply(
                    message=tr("env.ready"),
                    data=_maafw_agent_env_prepare_data(
                        root_path, cached_result, logs, cached=True
                    ),
                )

        try:
            interface = await asyncio.to_thread(load_interface_model_cached, root_path)
        except MaaFWInterfaceLoadError as exc:
            return MaaFWApiReply.error(
                400,
                tr("interface.readFailed", reason=exc),
                MaaFWAgentEnvPrepareData(path=str(root_path), logs=logs),
            )

        del interface  # 只为读不出时按原文回 400；准备作业里再读一次（走同一份缓存）
        # 路由失败照旧让异常从端点抛出去（原文不变）。
        route = agent_env_client.raise_for_failure(
            await agent_env_client.call("runtime_route")
        )
        # 这个端点按请求里的 path 定位项目、不经脚本配置（见 MaaFW/AGENTS.md），
        # 所以代理只在 scriptId 能解析到一份 MFW 脚本配置时才按托管级取；
        # 编辑页新建项目还没有脚本时落回全局。
        proxy_url = Config.proxy_url
        if progress_id:
            try:
                proxy_url = resolve_update_proxy_url(maafw_managed(progress_id))
            except (KeyError, ValueError, TypeError):
                pass

        last_stage = None

        def on_event(event: dict[str, Any]) -> None:
            nonlocal last_stage
            if event.get("type") == "log":
                append_log(str(event.get("message", "")))
            elif event.get("type") == "progress":
                data = event.get("data")
                if isinstance(data, Mapping):
                    # HTTP 响应回放各阶段，下载循环内的百分比变化不反复写入日志。
                    stage = (data.get("stage"), data.get("status"))
                    message = str(data.get("message") or "")
                    if on_progress is not None:
                        on_progress(
                            {
                                "stage": str(data.get("stage") or ""),
                                "status": str(data.get("status") or "running"),
                                "message": _panel_text(message),
                                "percent": data.get("percent"),
                                "log": None,
                            }
                        )
                    if stage != last_stage and message:
                        last_stage = stage
                        append_log(message)

        # 准备完顺带查一次 agent 的导入（只提示、不挡；同一个检查在更新预检里会拒绝缺模块的新
        # 版本），再写环境缓存（写在项目锁内：写完才放行下一个准备 / 更新请求）。用准备流程
        # 自己回报的指纹，本地这份只在它没回报时兜底。请求被取消时作业脱手：准备照常做完，
        # 不再查导入、不写缓存（与原先端点被取消后那段代码不再执行一致）。
        prepared = await agent_env_client.run_job(
            "prepare",
            {
                "project_path": str(root_path),
                "runtime_pool_root": route.get("root"),
                "runtime_pool_id": route.get("pool_id"),
                "proxy_url": proxy_url,
                "store_cache": True,
                "fallback_fingerprint": fingerprint,
                "import_check": "warn",
            },
            on_event=on_event,
        )
        try:
            agent_env_client.raise_for_failure(prepared)
            result = prepared.get("environment") or {}
        except Exception as exc:
            # 准备过程的逐行日志（包括 pip 的 stderr）脱敏后记入应用日志。
            _maafw_env_logger.error(f"MFW 运行环境准备失败: {exc}")
            if logs:
                detail = "\n".join(sanitize_log_message(str(line)) for line in logs)
                _maafw_env_logger.error(f"MFW 运行环境准备日志:\n{detail}")
            return MaaFWApiReply.error(
                500,
                tr("env.prepareFailed", reason=exc),
                MaaFWAgentEnvPrepareData(path=str(root_path), logs=logs),
            )
    finally:
        await release_project_path(reservation_key)
    return MaaFWApiReply(
        message=tr("env.ready"),
        data=_maafw_agent_env_prepare_data(
            root_path,
            result,
            logs,
            cached=False,
            previously_prepared=previously_prepared,
        ),
    )
