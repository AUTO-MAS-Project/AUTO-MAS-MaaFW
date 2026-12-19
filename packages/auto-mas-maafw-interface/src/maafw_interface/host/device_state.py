"""配置页的设备类型判断、账号 ADB 状态和游戏包名选择。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from maafw_interface.runner.game_package import resolve_game_package
from maafw_interface.runner.models import MaaFWRunPlan

if TYPE_CHECKING:
    from auto_mas_core.devices import DeviceInfo

Log = Callable[[str], None]


def bound_game(script, account, device):
    """按已锁定的配置核验宿主派发的句柄。只有明确未选择时才允许无设备运行。"""
    binding = account.game
    if binding.unavailable_reason:
        raise ValueError(f"{binding.unavailable_reason}，请重新选择游戏设备")
    if binding.game_id == "@parent":
        binding = script.game
        if binding.unavailable_reason:
            raise ValueError(f"{binding.unavailable_reason}，请重新选择托管游戏设备")
        if binding.game_id == "-":
            raise ValueError("继承的托管游戏未选择")
    if binding.game_id == "-":
        if device is not None:
            raise ValueError("账号未选择游戏，不能使用传入的设备")
        return None
    if device is None or binding.device_id == "-":
        raise ValueError("游戏设备绑定不完整，请重新选择或明确使用原生启动")
    entry = device.control.config
    if str(entry.uid) != str(binding.game_id) or str(device.device_uid) != str(
        binding.device_id
    ):
        raise ValueError("当前游戏或设备与账号绑定不一致，请重新选择")
    return entry


def prefers_adb(script, account=None) -> bool:
    """仅用于编辑与预检。运行时直接使用本次派发的设备句柄。"""
    from auto_mas_core.host.core import Config

    binding = account.game if account is not None else script.game
    if binding.game_id == "@parent":
        binding = script.game
    if binding.game_id == "-":
        return False
    game = Config.GameConfig.get(binding.game_id)
    return game is not None and game.info.type == "emulator"


@dataclass
class MaaFWAdbDeviceState:
    """调用方持有的 ADB 设备缓存：同一次模拟器启动内不重复解析。

    ``address`` / ``device_info`` 随这次启动拿到；``profile`` 里雷电的 extras 带着这次启动的
    dnplayer pid，关掉模拟器后都要清（:meth:`forget_emulator_launch`）。``adb_path`` 与哪次
    启动无关，关模拟器不清。``profile`` 是运行服务 ``device_adb_config`` 回的控制档案字典
    （``{"emulator_type", "screencap_extra", "input_extra", "config"}``），下次原样交回。
    """

    address: str | None = None
    device_info: DeviceInfo | None = None
    adb_path: str | None = None
    profile: dict[str, Any] | None = None

    def forget_emulator_launch(self) -> None:
        # 地址是随这次启动缓存的，关掉后下一轮要重新开、重新拿。
        self.address = None
        self.device_info = None
        # 雷电截图增强的 extras 里带着这次启动的 dnplayer pid；重开后还用旧 pid，
        # MaaFW 建不出截图实例（Failed to create ld inst），这一轮当场 connect 失败。
        self.profile = None


async def choose_game_package(
    manual_package: Any, plan: MaaFWRunPlan | None, *, log: Log
) -> str:
    """这次要不要顺带把游戏拉起来，拉哪个包。返回空串表示只开模拟器。

    ``manual_package`` 是脚本配置 ``Game.PackageName`` 的原值。填了就以它为准：从项目里认
    包名是启发式的（``StartApp`` 只是约定，不是 interface 规格里的字段），用户必须有办法
    推翻它。

    认不出来不是错误——很多项目本来就自己在 pipeline 里开游戏。但要让用户看得见
    为什么没启动，否则「填了没反应」和「没填也没反应」在界面上长得一模一样。
    """
    manual = str(manual_package or "").strip()
    if manual:
        log(f"游戏包名: {manual}（脚本配置）")
        return manual

    if plan is None:
        return ""

    resolution = await asyncio.to_thread(
        resolve_game_package,
        [
            Path(item.resolved)
            for item in plan.resource.paths
            if item.exists and item.isDir
        ],
        [task.pipelineOverride for task in plan.tasks if task.pipelineOverride],
    )

    if resolution.reason == "resolved":
        log(f"游戏包名: {resolution.package}（从项目识别）")
        return resolution.package

    if resolution.reason == "ambiguous":
        log(
            f"项目里识别到多个游戏包名（{'、'.join(resolution.candidates)}），"
            "无法确定用哪个，本次不随模拟器启动游戏；"
            "需要的话在托管管理页填写游戏包名"
        )
    else:
        log(
            "未能从项目里识别出游戏包名，本次不随模拟器启动游戏；"
            "需要的话在托管管理页填写游戏包名"
        )
    return ""


def optional_int(value: Any) -> int | None:
    if value in (None, "", "-"):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


__all__ = [
    "Log",
    "MaaFWAdbDeviceState",
    "bound_game",
    "choose_game_package",
    "optional_int",
    "prefers_adb",
]
