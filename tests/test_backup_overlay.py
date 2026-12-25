"""账号备份的侧车键名固定，配置字段改名后旧备份仍能恢复。"""

from types import SimpleNamespace

from maafw_interface.host.backup_archive import group_overlay, read_overlay_values

OVERLAY = {
    "Id": "login",
    "Notes": "周末跑",
    "SelectedPreset": "日常",
    "TaskSnapshot": "{ }",
    "AdbAddress": "127.0.0.1:5555",
    "HWnd": 0,
    "PlayCoverAddress": "",
    "PlayCoverUuid": "",
}


def test_overlay_keeps_flat_keys_and_restores_to_account_fields():
    grouped = group_overlay(OVERLAY)
    assert grouped["info"] == {"id": "login", "notes": "周末跑"}
    assert grouped["Task"] == {"SelectedPreset": "日常", "TaskSnapshot": "{ }"}
    assert grouped["Device"]["AdbAddress"] == "127.0.0.1:5555"
    account = SimpleNamespace(
        **{group: SimpleNamespace(**fields) for group, fields in grouped.items()}
    )
    assert read_overlay_values(account) == OVERLAY
    # 更早的备份里没登记的键归到任务
    assert group_overlay({"Legacy": 1}) == {"Task": {"Legacy": 1}}
