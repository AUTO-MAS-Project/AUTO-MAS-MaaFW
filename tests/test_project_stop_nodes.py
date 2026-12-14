"""测试 MaaFWRunner 通过 projectStopNodes 透传 StopTask 触发节点（#2564）。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from maafw_interface.runner.models import (
    MaaFWResourceBundlePlan,
    MaaFWRunPlan,
    MaaFWRunResult,
    MaaFWTaskRunPlan,
)
from maafw_runner.core.runner import runner as runner_module
from maafw_runner.core.runner.runner import MaaFWRunner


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


def test_runner_records_project_stop_nodes_for_design_and_guard_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner_module.time, "sleep", lambda _seconds: None)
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
        ],
    )
    runner = MaaFWRunner(plan, send_log=lambda _msg: None)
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
            "Combat": _action_notifications(
                task_id=3, node="", action="StopTask", action_id=103
            ),
        },
    )  # type: ignore[assignment]
    result = runner.run(SimpleNamespace())  # type: ignore[arg-type]

    assert result.success is True
    assert result.completedTasks == ["收取荒原", "黄昏的音序", "常规作战"]
    assert result.projectStoppedTasks == ["黄昏的音序", "常规作战"]
    assert result.projectStopNodes == {1: "ODR_CombatUnsupported", 2: ""}

    roundtrip = MaaFWRunResult.model_validate(result.model_dump(mode="json"))
    assert roundtrip.projectStopNodes == {1: "ODR_CombatUnsupported", 2: ""}
