"""Win32 重试按窗口与进程状态决定是否重启，恢复显示设置前不能丢掉原始备份。"""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from maafw_interface.host import desktop, lifecycle


class _Expander(lifecycle.ProjectExpander):
    def __init__(self, device):
        self.device = device

    def build_worker(self, *args, **kwargs):
        raise AssertionError("测试仅使用补关流程")


class _Worker(lifecycle.AccountWorker):
    def __init__(self):
        self.device = SimpleNamespace(
            control=SimpleNamespace(
                config=SimpleNamespace(
                    info=SimpleNamespace(type="client", path="game.exe")
                )
            ),
            open=AsyncMock(),
            close=AsyncMock(side_effect=RuntimeError("无法确认游戏进程已经关闭")),
        )
        self.expander = _Expander(self.device)
        self.run_plan = SimpleNamespace(controllerType="Win32", controllerName="Game")
        self.controller = SimpleNamespace(
            name="Game",
            type="Win32",
            win32=SimpleNamespace(class_regex="UnityWndClass", window_regex="Game"),
        )
        self.interface_model = SimpleNamespace(controller=[self.controller])
        self.script_config = SimpleNamespace(
            Game=SimpleNamespace(
                LaunchMode="Client",
                CloseMode="Always",
                UnityResolution="1280x720",
                WaitTime=30,
            ),
            Device=SimpleNamespace(HWnd=0),
        )
        self._desktop_opened = self._desktop_attached = self.opened_emulator = False
        self._display_backup = self._client_started = None
        self._append_log = Mock()
        self._build_device_config = AsyncMock(return_value={"type": "Win32"})


@pytest.fixture
def worker(monkeypatch):
    monkeypatch.setattr(desktop, "_running", Mock(return_value=False))
    monkeypatch.setattr(
        desktop, "match_windows_in_session", AsyncMock(return_value=[object()])
    )
    monkeypatch.setattr(
        desktop,
        "prepare_display",
        AsyncMock(side_effect=lambda *_: (Path("game.exe"), Mock())),
    )
    return _Worker()


@pytest.mark.asyncio
async def test_retry_after_exit_prepares_a_fresh_display_backup(worker):
    await worker._prepare_device()
    original = worker._display_backup
    assert not await worker._close_game()
    assert worker._desktop_opened
    original[1].restore.assert_called_once_with()
    assert worker._display_backup is None

    desktop.match_windows_in_session.side_effect = [[], [object()]]
    await worker._prepare_device()
    assert worker.device.open.await_count == 2
    assert desktop.prepare_display.await_count == 2
    assert worker._display_backup is not original
    worker._append_log.assert_any_call("未找到游戏窗口，重新启动游戏")


@pytest.mark.asyncio
@pytest.mark.parametrize("transition", ["visible", "reappears", "exits"])
async def test_retry_waits_for_the_old_client_before_opening(
    worker, monkeypatch, transition
):
    await worker._prepare_device()
    original = worker._display_backup
    desktop._running.return_value = True
    assert not await worker._close_game()
    if transition != "visible":
        desktop.match_windows_in_session.return_value = []

    async def advance(_):
        # 模拟退出过渡期结束，不依赖真实时间。
        assert desktop._running.return_value
        if transition == "exits":
            desktop._running.return_value = False
        else:
            desktop.match_windows_in_session.return_value = [object()]

    async def open_client():
        # 宿主看到旧进程仍在时，open 会直接返回，之后就没有新窗口可等。
        if not desktop._running.return_value:
            desktop.match_windows_in_session.return_value = [object()]

    monkeypatch.setattr(asyncio, "sleep", advance)
    worker.device.open.side_effect = open_client
    await worker._prepare_device()
    assert worker.device.open.await_count == (2 if transition == "exits" else 1)
    assert worker._client_started is not None
    desktop.prepare_display.assert_awaited_once()
    assert worker._display_backup is original
    original[1].restore.assert_not_called()
    desktop._running.return_value = True
    with pytest.raises(RuntimeError, match="账号收尾未能关闭游戏"):
        await worker._finish_device(failed=True)
    assert worker.expander._pending_close == (worker.device, original)


@pytest.mark.asyncio
async def test_timeout_does_not_reopen_a_running_client(worker, monkeypatch):
    await worker._prepare_device()
    desktop._running.return_value = True
    assert not await worker._close_game()
    desktop.match_windows_in_session.return_value = []
    # 让计时器在进入等待后立即到期，无需按真实秒数等待。
    timeout = asyncio.timeout
    monkeypatch.setattr(asyncio, "timeout", lambda _: timeout(0))
    with pytest.raises(TimeoutError, match="旧游戏进程"):
        await worker._prepare_device()
    worker.device.open.assert_awaited_once()
    assert worker._desktop_opened


@pytest.mark.asyncio
@pytest.mark.parametrize("hwnd, rules", [(12345, True), (0, False)])
async def test_retry_skips_probe_without_auto_matching(worker, hwnd, rules):
    worker._desktop_opened = True
    worker.script_config.Device.HWnd = hwnd
    if not rules:
        worker.controller.win32 = None
    await worker._prepare_device()
    desktop.match_windows_in_session.assert_not_awaited()
    worker.device.open.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("close_failed", [False, True])
async def test_inherited_device_retries_only_unfinished_cleanup(worker, close_failed):
    await worker._prepare_device()
    backup = worker._display_backup
    desktop._running.return_value = True
    device = worker.device
    if not close_failed:
        device.close.side_effect = None
    with pytest.raises(RuntimeError, match="账号收尾"):
        await worker._finish_device(failed=True)
    if close_failed:
        assert worker.expander._pending_close == (device, backup)

    device.close.side_effect = None
    with pytest.raises(RuntimeError, match="分辨率"):
        await worker.expander.retry_pending_close()
    backup[1].restore.assert_not_called()

    desktop._running.return_value = False
    worker.expander.device = SimpleNamespace(close=AsyncMock())
    with pytest.raises(RuntimeError, match="托管设备已改变"):
        await worker.expander.retry_pending_close()
    worker.expander.device.close.assert_not_awaited()
    backup[1].restore.assert_not_called()
    worker.expander.device = device

    backup[1].restore.side_effect = [RuntimeError("注册表写入失败"), True]
    with pytest.raises(RuntimeError, match="注册表写入失败"):
        await worker.expander.retry_pending_close()
    await worker.expander.retry_pending_close()
    await worker.expander.retry_pending_close()
    assert device.close.await_count == (2 if close_failed else 1)
    assert backup[1].restore.call_count == 2


@pytest.mark.asyncio
async def test_restore_failure_preserves_cancellation_and_backup(worker):
    await worker._prepare_device()
    backup = worker._display_backup
    worker.device.close.side_effect = asyncio.CancelledError
    backup[1].restore.side_effect = RuntimeError("注册表写入失败")
    with pytest.raises(asyncio.CancelledError):
        await worker._finish_device(failed=True)
    assert worker.expander._pending_close == (worker.device, backup)


@pytest.mark.asyncio
async def test_restore_display_reports_whether_backup_can_be_cleared(worker):
    log = worker._append_log
    backup = (Path("game.exe"), Mock())
    assert await desktop.restore_display(None, log)
    desktop._running.return_value = True
    assert not await desktop.restore_display(backup, log)
    backup[1].restore.assert_not_called()
    log.assert_called_once_with("游戏仍在运行，暂不恢复显示设置")

    desktop._running.return_value = False
    assert await desktop.restore_display(backup, log)
    backup[1].restore.assert_called_once_with()
    log.assert_called_with("已恢复游戏分辨率")
