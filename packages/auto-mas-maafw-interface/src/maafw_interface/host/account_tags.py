"""MFW、M9A、MSS 账号的展示标签。"""

import json
from datetime import datetime

from .proxy_quota import proxy_today


def _day_color(days: int) -> str:
    if days < 0:
        return "default"
    if days == 0:
        return "red"
    if days <= 3:
        return "orange"
    if days <= 7:
        return "yellow"
    if days <= 30:
        return "blue"
    return "green"


def account_tags(
    *,
    last_status: str,
    last_proxy_date: datetime,
    proxy_times: int,
    remained_day: int,
    notes: str,
    now: datetime | None = None,
) -> str:
    """生成账号标签（info.tags）的 JSON，今日次数与运行判据使用同一个 UTC+4 游戏日。"""
    status = str(last_status or "").strip()
    if status in ("", "未知"):
        status = "未运行"
    ran_today = proxy_times > 0 and proxy_today(last_proxy_date) == proxy_today(now)
    days = "无期限" if remained_day < 0 else f"{remained_day}天"
    tags = [
        {
            "text": f"上次：{status}",
            "color": "red" if last_status == "失败" else "green",
        },
        {
            "text": f"任务：已代理{proxy_times}次" if ran_today else "任务：未代理",
            "color": "green" if ran_today else "orange",
        },
        {"text": f"剩余天数：{days}", "color": _day_color(remained_day)},
        {
            "text": "备注：" + (notes if len(notes) <= 20 else notes[:20] + "..."),
            "color": "default",
        },
    ]
    return json.dumps(tags, ensure_ascii=False)
