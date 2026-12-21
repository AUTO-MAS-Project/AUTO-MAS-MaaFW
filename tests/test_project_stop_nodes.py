"""回归测试：Context::run_action_direct(StopTask) 拦停不写入 completedTasks（#2564）。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from maafw_interface.runner.models import (
    MaaFWResourceBundlePlan,
    MaaFWRunPlan,
    MaaFWTaskRunPlan,
)
from maafw_project_update.execution.core.runner import runner as runner_module
from maafw_project_update.execution.core.runner.runner import MaaFWRunner


def _action_notifications(
    *, task_id: int, node: str, action: str, action_id: int
) -> list[tuple[str, dict[str, Any]]]:
    starting = {"task_id": task_id, "action_id": action_id, "name": node, "focus": None}
    result = {
        "action_id": action_id,
        "name": node,
        "action": action,
        "box": [0, 0, 0, 0],
        "success": True,
        "detail": {},
    }
    return [
        ("Node.Action.Starting", starting),
        ("Node.Action.Succeeded", {**starting, "action_details": result}),
    ]


class _FakeJob:
    job_id = 1
    failed = False

    def __init__(self, deliver: list[tuple[str, dict[str, Any]]], sink: Any) -> None:
        self._deliver = deliver
        self._sink = sink

    def wait(self) -> None:
        for message, details in self._deliver:
            self._sink.on_raw_notification(None, message, details)


class _FakeTasker:
    stopping = False

    def __init__(
        self, runner: MaaFWRunner, script: dict[str, list[tuple[str, dict[str, Any]]]]
    ) -> None:
        self._sink = runner_module._MaaFWContextLogSink(runner._on_node_notification)
        self._script = script

    def post_task(self, entry: str, *_: Any) -> _FakeJob:
        return _FakeJob(self._script.get(entry, []), self._sink)


def _direct_stop_notifications(
    *,
    task_id: int,
    node: str,
    action_id: int,
    end_event: str = "Node.Action.Succeeded",
) -> list[tuple[str, dict[str, Any]]]:
    """照 MaaFramework 真实通知形状：顶层 name 为空，合成名只放在 action_details.name。"""

    starting = {"task_id": task_id, "action_id": action_id, "name": "", "focus": None}
    result = {
        "action_id": action_id,
        "name": node,
        "action": "StopTask",
        "box": [0, 0, 0, 0],
        "success": True,
        "detail": {},
    }
    return [
        ("Node.Action.Starting", starting),
        (end_event, {**starting, "action_details": result}),
    ]


def test_direct_stop_task_excluded_while_named_stop_node_preserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner_module.time, "sleep", lambda _seconds: None)
    logs: list[str] = []
    records: list[dict[str, Any]] = []
    plan = MaaFWRunPlan(
        path=str(tmp_path),
        projectName="M9A",
        controllerName="安卓端",
        controllerType="Adb",
        resourceName="官服",
        resource=MaaFWResourceBundlePlan(name="官服", paths=[]),
        tasks=[
            MaaFWTaskRunPlan(name="收取荒原", label="收取荒原", entry="Wilderness"),
            MaaFWTaskRunPlan(
                name="黄昏的音序", label="黄昏的音序", entry="SeriesOfDusks"
            ),
            MaaFWTaskRunPlan(name="常规作战", label="常规作战", entry="Combat"),
            MaaFWTaskRunPlan(name="领取奖励", label="领取奖励", entry="Awards"),
            MaaFWTaskRunPlan(name="关闭游戏", label="关闭游戏", entry="Close1999"),
        ],
    )
    runner = MaaFWRunner(plan, send_log=logs.append, send_record=records.append)
    runner._initialized = True
    runner.tasker = _FakeTasker(
        runner,
        {
            "Wilderness": _action_notifications(
                task_id=1, node="ClickWilderness", action="Click", action_id=101
            ),
            "SeriesOfDusks": _action_notifications(
                task_id=2,
                node="ODR_CombatUnsupported",
                action="StopTask",
                action_id=102,
            ),
            "Combat": _direct_stop_notifications(
                task_id=3,
                node="action/StopTask/00000000-0000-0000-0000-000000000001",
                action_id=103,
                end_event="Node.Action.Succeeded",
            ),
            "Awards": _direct_stop_notifications(
                task_id=4,
                node="action/StopTask/00000000-0000-0000-0000-000000000002",
                action_id=104,
                end_event="Node.Action.Cancelled",
            ),
            "Close1999": _action_notifications(
                task_id=5, node="ClickClose", action="Click", action_id=105
            ),
        },
    )  # type: ignore[assignment]
    result = runner.run(SimpleNamespace())  # type: ignore[arg-type]

    assert result.success is True
    assert result.completedTasks == ["收取荒原", "黄昏的音序", "关闭游戏"]
    assert result.projectStoppedTasks == ["黄昏的音序"]
    assert "任务已被项目停止: 黄昏的音序" in logs
    assert "任务已被项目停止: 常规作战" in logs
    assert "任务已被项目停止: 领取奖励" in logs
    assert "任务完成: 常规作战" not in logs
    assert "任务完成: 领取奖励" not in logs

    ends = {item["name"]: item for item in records if item.get("kind") == "task_end"}
    assert (ends["黄昏的音序"]["outcome"], ends["黄昏的音序"]["category"]) == (
        "succeeded",
        "project_stopped",
    )
    assert (ends["常规作战"]["outcome"], ends["常规作战"]["category"]) == (
        "succeeded",
        "project_stopped",
    )
    assert (ends["领取奖励"]["outcome"], ends["领取奖励"]["category"]) == (
        "succeeded",
        "project_stopped",
    )
