"""专项借用宿主已经订阅的客户端，不持有进程或设备票据。"""

import asyncio
import time
from pathlib import Path

from ..controller_win32.service import controller_has_window_rules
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
    from auto_mas_core.host.utils_common_game_resolution import (
        UnityGameResolutionOverride,
        parse_resolution_option,
    )

    info = device.control.config.info
    target = parse_resolution_option(resolution)
    if not target or not info.path:
        return None

    executable = info.path

    def apply():
        path = Path(executable).resolve()
        if not path.is_file() or _running(path):
            return None
        override = UnityGameResolutionOverride.for_executable(path, *target)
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


async def restore_display(saved, log) -> bool:
    """只有恢复完成或没有快照时才能丢弃备份。"""
    if saved is None:
        return True
    path, override = saved
    if await asyncio.to_thread(_running, path):
        log("游戏仍在运行，暂不恢复显示设置")
        return False
    if await asyncio.to_thread(override.restore):
        log("已恢复游戏分辨率")
    return True


async def _wait_for_window(controller, wait, *, until_exit: Path | None = None) -> bool:
    """等待窗口出现。重试时还要观察旧进程，确认退出后交给调用方重新启动。"""
    timeout = asyncio.timeout(int(wait or 0) or 60)
    try:
        async with timeout:
            while not await match_windows_in_session(controller):
                if until_exit is not None and not await asyncio.to_thread(
                    _running, until_exit
                ):
                    return False
                await asyncio.sleep(1)
    except TimeoutError as exc:
        if not timeout.expired():
            raise
        if until_exit is not None:
            raise TimeoutError("等待旧游戏进程退出或窗口重新出现超时") from exc
        raise TimeoutError("启动游戏后等待匹配的 Win32 窗口超时") from exc
    return True


async def needs_relaunch(device, controller, hwnd, wait) -> bool:
    if optional_int(hwnd) or not controller_has_window_rules(controller):
        return False
    path = device.control.config.info.path
    if not path:
        return not await match_windows_in_session(controller)
    # WinProcessControl.open 发现同路径进程尚在时会直接返回。此时若只等
    # 窗口，旧进程随后退出就再也没有人启动新客户端。
    return not await _wait_for_window(controller, wait, until_exit=Path(path).resolve())


async def start_client(device, controller, hwnd, wait):
    path = device.control.config.info.path
    running = not path or await asyncio.to_thread(_running, Path(path).resolve())
    await device.open()
    started = None if running else time.monotonic()
    if not optional_int(hwnd):
        await _wait_for_window(controller, wait)
    return started
