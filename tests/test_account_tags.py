"""三个 MFW 专项共用账号标签的格式、游戏日和颜色边界。"""

import json
from datetime import UTC, datetime, timedelta

import pytest
from maafw_interface.host.account_tags import account_tags

DAY_START = datetime(2026, 12, 11, 20, tzinfo=UTC)


def _tags(**overrides):
    fields = {
        "last_status": "未知",
        "last_proxy_date": DAY_START,
        "proxy_times": 2,
        "remained_day": -1,
        "notes": "无",
        "now": DAY_START + timedelta(hours=5),
    }
    return json.loads(account_tags(**(fields | overrides)))


def test_default_labels_and_proxy_day_boundary():
    assert _tags() == [
        {"text": "上次：未运行", "color": "green"},
        {"text": "任务：已代理2次", "color": "green"},
        {"text": "剩余天数：无期限", "color": "default"},
        {"text": "备注：无", "color": "default"},
    ]
    inactive = {"text": "任务：未代理", "color": "orange"}
    assert _tags(last_proxy_date=DAY_START - timedelta(seconds=1))[1] == inactive
    assert _tags(proxy_times=0)[1] == inactive


def test_status_and_notes_are_json_strings():
    notes = '注"意\\' * 5
    assert len(notes) == 20
    assert _tags(last_status="失败")[0] == {"text": "上次：失败", "color": "red"}
    assert _tags(last_status="  ")[0]["text"] == "上次：未运行"
    assert _tags(notes=notes)[3]["text"] == f"备注：{notes}"
    assert _tags(notes=notes + "末")[3]["text"] == f"备注：{notes}..."


@pytest.mark.parametrize(
    ("days", "color"),
    [
        (0, "red"),
        (1, "orange"),
        (3, "orange"),
        (4, "yellow"),
        (7, "yellow"),
        (8, "blue"),
        (30, "blue"),
        (31, "green"),
    ],
)
def test_remaining_day_colors(days, color):
    assert _tags(remained_day=days)[2] == {
        "text": f"剩余天数：{days}天",
        "color": color,
    }
