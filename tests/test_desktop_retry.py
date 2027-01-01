"""Win32 客户端关闭失败后，重试阶段若窗口已消失必须重新拉起，且保留收尾清理责任。"""

from pathlib import Path
from types import SimpleNamespace

import pytest
from maafw_interface.host import desktop, lifecycle


class _FakeDevice:
    def __init__(self, *, fail_close: bool = False):
        self.control = SimpleNamespace(
            config=SimpleNamespace(info=SimpleNamespace(type="client", path="game.exe"))
        )
        self.fail_close = fail_close
        self.close_calls = 0

    async def close(self):
        self.close_calls += 1
        if self.fail_close:
            raise RuntimeError("无法确认游戏进程已经关闭")


class _FakeWorker(lifecycle.AccountWorker):
    def __init__(self, *, device, controller, configured_hwnd=0):
        self.device = device
        self.expander = SimpleNamespace(device=device, _pending_close=None)
        self.run_plan = SimpleNamespace(
            controllerType="Win32",
            controllerName=controller.name,
        )
        self.interface_model = SimpleNamespace(controller=[controller])
        self.script_config = SimpleNamespace(
            Game=SimpleNamespace(
                LaunchMode="Client",
                CloseMode="Always",
                UnityResolution="Default",
                WaitTime=30,
            ),
            Device=SimpleNamespace(HWnd=configured_hwnd),
        )
        self._desktop_opened = False
        self._desktop_attached = False
        self.opened_emulator = False
        self._display_backup = None
        self._client_started = None
        self.logs: list[str] = []
        self.build_calls = 0

    def _append_log(self, message, warning=False):
        self.logs.append(message)

    async def _build_device_config(self, plan, interface_model):
        self.build_calls += 1
        return {"controller": plan.controllerName, "attempt": self.build_calls}


def _win32_controller(*, with_rules: bool = True):
    win32 = (
        SimpleNamespace(class_regex="UnityWndClass", window_regex="Game")
        if with_rules
        else None
    )
    return SimpleNamespace(name="Win32Controller", type="Win32", win32=win32)


@pytest.mark.asyncio
async def test_retry_relaunches_win32_client_when_close_failed_and_window_gone(
    monkeypatch,
):
    device = _FakeDevice(fail_close=True)
    controller = _win32_controller()
    worker = _FakeWorker(device=device, controller=controller)

    prepare_calls = 0
    start_calls = 0
    window_matches: list[object] = []

    async def fake_prepare_display(dev, resolution, log):
        nonlocal prepare_calls
        prepare_calls += 1
        return (Path("game.exe"), f"override-{prepare_calls}")

    async def fake_restore_display(saved, log):
        return True

    async def fake_start_client(dev, ctrl, hwnd, wait):
        nonlocal start_calls
        start_calls += 1
        return float(start_calls)

    async def fake_match_windows(ctrl):
        return list(window_matches)

    monkeypatch.setattr(desktop, "prepare_display", fake_prepare_display)
    monkeypatch.setattr(desktop, "restore_display", fake_restore_display)
    monkeypatch.setattr(desktop, "start_client", fake_start_client)
    monkeypatch.setattr(desktop, "match_windows_in_session", fake_match_windows)

    # 第一轮：正常启动客户端
    await worker._prepare_device()
    assert worker._desktop_opened is True
    assert prepare_calls == 1
    assert start_calls == 1
    assert worker._display_backup == (Path("game.exe"), "override-1")

    # 失败后重试前关闭游戏报错，但显示设置已恢复
    assert await worker._close_game() is False
    assert worker._desktop_opened is True
    assert worker._display_backup is None

    # 第二轮：窗口已经消失，虽然 _desktop_opened 仍为 True，必须重新拉起客户端
    window_matches.clear()
    await worker._prepare_device()
    assert prepare_calls == 2
    assert start_calls == 2
    assert worker._display_backup == (Path("game.exe"), "override-2")
    assert any("未找到游戏窗口，重新启动游戏" in line for line in worker.logs)


@pytest.mark.asyncio
async def test_retry_reuses_window_when_close_failed_and_window_still_present(
    monkeypatch,
):
    device = _FakeDevice(fail_close=True)
    controller = _win32_controller()
    worker = _FakeWorker(device=device, controller=controller)

    original_backup = (Path("game.exe"), "override-original")
    prepare_calls = 0
    start_calls = 0

    async def fake_prepare_display(dev, resolution, log):
        nonlocal prepare_calls
        prepare_calls += 1
        return original_backup

    async def fake_restore_display(saved, log):
        return False

    async def fake_start_client(dev, ctrl, hwnd, wait):
        nonlocal start_calls
        start_calls += 1
        return 1.0

    async def fake_match_windows(ctrl):
        return [SimpleNamespace(hWnd=1001)]

    monkeypatch.setattr(desktop, "prepare_display", fake_prepare_display)
    monkeypatch.setattr(desktop, "restore_display", fake_restore_display)
    monkeypatch.setattr(desktop, "start_client", fake_start_client)
    monkeypatch.setattr(desktop, "match_windows_in_session", fake_match_windows)

    await worker._prepare_device()
    assert await worker._close_game() is False
    assert worker._display_backup is original_backup

    # 窗口仍在时复用现有窗口，不重复拉起也不覆盖原始分辨率备份
    await worker._prepare_device()
    assert prepare_calls == 1
    assert start_calls == 1
    assert worker._display_backup is original_backup


@pytest.mark.asyncio
async def test_retry_relaunch_preserves_display_backup_and_pending_close(monkeypatch):
    device = _FakeDevice(fail_close=True)
    controller = _win32_controller()
    worker = _FakeWorker(device=device, controller=controller)

    original_backup = (Path("game.exe"), "override-original")
    prepare_calls = 0
    start_calls = 0

    async def fake_prepare_display(dev, resolution, log):
        nonlocal prepare_calls
        prepare_calls += 1
        return original_backup

    async def fake_restore_display(saved, log):
        return False

    async def fake_start_client(dev, ctrl, hwnd, wait):
        nonlocal start_calls
        start_calls += 1
        return float(start_calls)

    async def fake_match_windows(ctrl):
        return []

    monkeypatch.setattr(desktop, "prepare_display", fake_prepare_display)
    monkeypatch.setattr(desktop, "restore_display", fake_restore_display)
    monkeypatch.setattr(desktop, "start_client", fake_start_client)
    monkeypatch.setattr(desktop, "match_windows_in_session", fake_match_windows)

    await worker._prepare_device()
    assert await worker._close_game() is False
    assert worker._display_backup is original_backup

    # 窗口已消失，需要重拉，但保留尚未恢复的原始显示备份，避免被覆盖
    await worker._prepare_device()
    assert prepare_calls == 1
    assert start_calls == 2
    assert worker._display_backup is original_backup

    # 账号收尾再次关闭失败时，继承设备仍通过 _pending_close 交由上层补关并带走原始备份
    with pytest.raises(RuntimeError, match="账号收尾未能关闭游戏"):
        await worker._finish_device(failed=True)
    assert worker.expander._pending_close == (device, original_backup)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("configured_hwnd", "with_rules"),
    [(12345, True), (0, False)],
)
async def test_retry_skips_window_probe_when_hwnd_fixed_or_rules_missing(
    monkeypatch, configured_hwnd, with_rules
):
    device = _FakeDevice()
    controller = _win32_controller(with_rules=with_rules)
    worker = _FakeWorker(
        device=device, controller=controller, configured_hwnd=configured_hwnd
    )
    worker._desktop_opened = True

    probed = False
    started = False

    async def fake_match_windows(ctrl):
        nonlocal probed
        probed = True
        return []

    async def fake_start_client(dev, ctrl, hwnd, wait):
        nonlocal started
        started = True
        return 1.0

    monkeypatch.setattr(desktop, "match_windows_in_session", fake_match_windows)
    monkeypatch.setattr(desktop, "start_client", fake_start_client)

    await worker._prepare_device()
    assert probed is False
    assert started is False


@pytest.mark.asyncio
async def test_restore_display_reports_whether_backup_was_cleared(monkeypatch):
    logs: list[str] = []
    restored = 0

    class _Override:
        def restore(self):
            nonlocal restored
            restored += 1
            return True

    assert await desktop.restore_display(None, logs.append) is True

    monkeypatch.setattr(desktop, "_running", lambda path: True)
    assert (
        await desktop.restore_display((Path("game.exe"), _Override()), logs.append)
        is False
    )
    assert restored == 0
    assert "游戏仍在运行，暂不恢复显示设置" in logs

    monkeypatch.setattr(desktop, "_running", lambda path: False)
    assert (
        await desktop.restore_display((Path("game.exe"), _Override()), logs.append)
        is True
    )
    assert restored == 1
    assert "已恢复游戏分辨率" in logs
