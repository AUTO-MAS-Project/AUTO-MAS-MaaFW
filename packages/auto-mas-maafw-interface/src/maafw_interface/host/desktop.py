"""专项借用宿主已经订阅的客户端，不持有进程或设备票据。"""

import asyncio
import time
from pathlib import Path

from .device_config import match_windows_in_session, optional_int


def game_launch_mode(script):
    return script.Game.LaunchMode


def game_close_mode(script):
    return script.Game.CloseMode


def game_resolution(script):
    return script.Game.UnityResolution


def configured_hwnd(script):
    return script.Device.HWnd


def game_wait_time(script):
    return script.Game.WaitTime


def check_launch(mode, device) -> str | None:
    if mode == "URL":
        return "请改用支持协议启动的游戏插件或在上游前置计划中启动游戏并选择仅连接"
    if device is None:
        if mode != "AttachOnly":
            return "请绑定 Windows 游戏设备，或选择仅连接现有窗口"
    elif device.control.config.info.type != "client":
        return "当前 Win32 控制器需要 Windows 游戏设备"
    return None


def _running(path: Path) -> bool:
    from auto_mas_core.host.utils_common_process_operations import (
        iter_scoped_process_info,
    )

    return any(
        info.get("exe") and Path(info["exe"]).resolve() == path
        for _, info in iter_scoped_process_info(["exe"], current_session_only=True)
    )


async def prepare_display(device, resolution, log):
    from auto_mas_core.host.core import Config
    from auto_mas_core.host.utils_common_game_resolution import (
        UnityGameResolutionOverride,
        parse_resolution_option,
    )

    from maafw_interface.native.layout import state_root

    info = device.control.config.info
    target = parse_resolution_option(resolution)
    if not target or not info.path:
        return None

    executable = info.path

    def apply():
        path = Path(executable).resolve()
        if not path.is_file() or _running(path):
            return None
        override = UnityGameResolutionOverride.for_executable(
            path,
            *target,
            journal_dir=state_root(Config.work_path) / "maafw_resolution_journal",
        )
        if override is None:
            return None
        override.apply()
        return path, override

    pending = asyncio.create_task(asyncio.to_thread(apply))
    try:
        return await asyncio.shield(pending)
    except asyncio.CancelledError:
        # 线程无法随协程取消，不能让刚写入的分辨率丢失恢复句柄。
        try:
            saved = await pending
        except OSError as exc:
            log(f"无法设置临时分辨率，沿用原值（{exc}）")
        else:
            await restore_display(saved, log)
        raise
    except OSError as exc:
        log(f"无法设置临时分辨率，沿用原值（{exc}）")
        return None


async def restore_display(saved, log):
    if saved is None:
        return
    path, override = saved
    if await asyncio.to_thread(_running, path):
        log("游戏仍在运行，暂不恢复显示设置")
        return
    if await asyncio.to_thread(override.restore):
        log("已恢复游戏分辨率")


async def start_client(device, controller, hwnd, wait):
    path = device.control.config.info.path
    running = not path or await asyncio.to_thread(_running, Path(path).resolve())
    await device.open()
    started = None if running else time.monotonic()
    if not optional_int(hwnd):
        async with asyncio.timeout(int(wait or 0) or 60):
            while not await match_windows_in_session(controller):
                await asyncio.sleep(1)
    return started
