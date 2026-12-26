"""核对当前配套包的请求与服务清单。仅检查本次锁定的版本组合。

运行 python scripts/contract_compat.py --self。校验提供方模型时只输出字段路径。
预约和作业的实际状态流转由 tests 下的服务测试覆盖。
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(
    0,
    str(Path(__file__).resolve().parents[1] / "packages/auto-mas-maafw-interface/src"),
)
sys.path.insert(
    0,
    str(
        Path(__file__).resolve().parents[1]
        / "packages/auto-mas-maafw-project-update/src"
    ),
)

from maafw_interface.host import owner_entry
from maafw_interface.host import services as s
from maafw_project_update import contract as project
from maafw_project_update.environment import contract as environment
from maafw_project_update.execution import contract as execution


class _Section:
    def __init__(self, **fields: Any) -> None:
        self.__dict__.update(fields)


class MaaFWConfig:
    """``record_payload`` 读的那几项；类名决定 ``kind``。"""

    def __init__(self, *, full: bool) -> None:
        when = datetime(2026, 11, 24, 8, 0, tzinfo=timezone.utc) if full else None
        self.Info = _Section(
            Name="取样托管" if full else None, Path=Path("C:/p") if full else None
        )
        self.Embedded = _Section(
            Report={"ok": True} if full else None,
            SourceVersion="v1.0.0" if full else None,
            ImportedAt=when,
            FollowSource=full,
        )
        self.Update = _Section(
            Channel="stable" if full else None,
            Source="GitHub" if full else None,
            AutoUpdateMode="BeforeRun" if full else None,
            PackageMode="Full" if full else None,
            ProxyAddress="http://u:p@127.0.0.1:1" if full else None,
            MirrorChyanCDK="cdk" if full else None,
        )
        self.is_locked = full


class _Dumpable:
    def __init__(self, data: dict[str, Any]) -> None:
        self._data = data

    def model_dump(
        self, mode: str = "python", by_alias: bool = False
    ) -> dict[str, Any]:
        return copy.deepcopy(self._data)


class _Plan(_Dumpable):
    def __init__(self, agents: list[_Dumpable]) -> None:
        super().__init__({"tasks": [], "globalOptions": {}})
        self.declaredAgents = agents


def requests():
    record_min = owner_entry.record_payload(
        "00000000-0000-0000-0000-000000000001", MaaFWConfig(full=False)
    )
    record_full = owner_entry.record_payload(
        "00000000-0000-0000-0000-000000000001", MaaFWConfig(full=True), order=3
    )
    yield s.PROJECT_MANAGED_FIND, s.script_request("x")
    yield s.PROJECT_PEEK, s.script_request("x")
    yield s.PROJECT_RUN_RESERVE, s.script_request("x")
    yield "maafw.project.v1.list_embedded_sources", {}
    yield "maafw.project.v1.list_embedded_sources", {"script_id": "x"}
    yield "maafw.project.v1.clone_embedded", {"script_id": "x", "source_script_id": "y"}
    yield "maafw.project.v1.reimport", {"script_id": "x", "source_path": "C:/project"}
    yield "maafw.project.v1.get_icon", {"script_id": "x"}
    yield project.EDITOR_STATUS, {"script_id": "x"}
    yield project.EDITOR_IMPORT, {"script_id": "x", "source_path": "C:/project"}
    yield project.EDITOR_IMPORT, {"script_id": "x", "source_path": None}
    yield project.EDITOR_PREPARE, {"script_id": "x", "force": True}
    yield project.EDITOR_UPDATE, {"script_id": "x", "action": "check"}
    yield project.EDITOR_UPDATE, {"script_id": "x", "action": "apply"}
    yield project.EDITOR_UPDATE_JOB, {"script_id": "x"}
    yield project.EDITOR_UPDATE_STOP, {"script_id": "x", "job_id": "job"}
    yield project.EDITOR_MIRROR_CDK, {"script_id": "x", "cdk": "cdk"}
    yield (
        s.RUNNER_PRETASK,
        s.pretask_request(
            account="acc",
            project_path=Path("C:/p"),
            pretasks=[{"name": "pre", "exec": "a.exe"}],
            run_time_limit_minutes=None,
            plan_env={"A": "1"},
            extra_env={"B": "2"},
            secrets=["s"],
        ),
    )
    yield (
        s.RUNNER_PLAN,
        s.plan_request(
            account="acc",
            project_path=Path("C:/p"),
            plan=_Plan([]),
            device_config={"type": "Adb"},
            runtime_pool_root=Path("C:/pool"),
            runtime_pool_id="pool",
            lease_owner="automas-maafw-runner",
            run_time_limit_minutes=0,
            attachment_root=Path("C:/att"),
        ),
    )
    yield (
        s.RUNNER_PLAN,
        s.plan_request(
            account="acc",
            project_path=Path("C:/p"),
            plan=_Plan([_Dumpable({"name": "agent", "childExec": "python"})]),
            device_config={"type": "Win32"},
            runtime_pool_root=Path("C:/pool"),
            runtime_pool_id="pool",
            lease_owner="automas-maafw-runner",
            run_time_limit_minutes=30,
            attachment_root=Path("C:/att"),
            task_time_limit_seconds=60,
            task_time_limit_overrides={"任务": 10},
            task_deadlines={"任务": 123.0},
            loop_guard=True,
            run_secrets=["pw"],
            project_log_secrets=["pw"],
            redaction_notice="已打码",
            game_started_at=1.5,
            game_start_disk_quiet=True,
            game_wait_seconds=5,
            proxy_url="http://127.0.0.1:1",
            agent_plans=[{"name": "agent"}],
            extra_env={"A": "1"},
            avd_emulator_id="avd",
        ),
    )
    yield s.AGENT_ENV_RUNTIME_CHECK, s.runtime_check_request(Path("C:/p"))
    yield s.PROJECT_CONTEXT, s.project_context_request(record_min)
    yield (
        s.PROJECT_CONTEXT,
        s.project_context_request(record_full, with_view_import_check=True),
    )
    yield (
        s.PROJECT_OPEN,
        s.open_request(script_id="x", owner="maafw_adapter", record=record_min),
    )
    yield (
        s.PROJECT_OPEN,
        s.open_request(
            script_id="x",
            owner="maafw_adapter",
            record=record_full,
            script_name="托管",
            round_started_at=1700000000.0,
        ),
    )
    yield (
        s.PROJECT_OPEN,
        s.open_request(
            script_id="x",
            owner="maafw_adapter",
            record=record_full,
            script_name="托管",
            round_started_at=datetime(2026, 11, 24, tzinfo=timezone.utc),
        ),
    )
    yield (
        s.PROJECT_CONFIRM,
        s.confirm_request(
            script_id="x", owner="o", record=record_full, phase="AfterRun"
        ),
    )
    yield (
        s.PROJECT_CONFIRM,
        s.confirm_request(
            script_id="x", owner="o", record=record_full, phase="BeforeRun"
        ),
    )
    yield (
        s.PROJECT_FINISH,
        s.finish_request(
            script_id="x",
            owner="o",
            script_name="托管",
            record=record_full,
            sync_group=True,
            round_started_at=1700000000.0,
        ),
    )
    yield (
        s.PROJECT_REPAIR,
        s.repair_request(
            script_id="x",
            script_name="托管",
            record=record_full,
            kind="resource",
            already_checked=False,
            reservation_id="acc",
        ),
    )
    yield s.PROJECT_VIEW_ENSURE, s.view_ensure_request(None, "")
    yield s.PROJECT_VIEW_ENSURE, s.view_ensure_request("x", Path("C:/p"))
    yield (
        s.PROJECT_SCRIPT_CLONED,
        s.script_cloned_request(
            source_id="a", target_id="b", owner="o", source_record=record_full
        ),
    )
    yield s.PROJECT_SCRIPT_REMOVED, s.script_removed_request(script_id="x", owner="o")
    yield (
        s.PROJECT_UPDATE_UPDATE,
        s.update_request(
            script_id="x",
            owner="o",
            script_name="托管",
            record=record_min,
            phase="BeforeRun",
        ),
    )
    yield (
        s.PROJECT_UPDATE_UPDATE,
        s.update_request(
            script_id="x",
            owner="o",
            script_name="托管",
            record=record_full,
            phase="AfterRun",
            prefetch_paths={"payload": Path("C:/dl/p.zip")},
            round_started_at=1700000000.0,
        ),
    )
    yield (
        s.PROJECT_UPDATE_DISCOVER,
        s.project_job_request(script_id="x", owner="o", record=record_full),
    )


def check():
    models = {
        s.RUNNER_PRETASK: execution.PretaskStartRequest,
        s.RUNNER_PLAN: execution.PlanStartRequest,
        s.AGENT_ENV_RUNTIME_CHECK: environment.ProjectPathRequest,
        s.PROJECT_CONTEXT: project.ProjectContextRequest,
        s.PROJECT_OPEN: project.OpenStartRequest,
        s.PROJECT_CONFIRM: project.ConfirmStartRequest,
        s.PROJECT_FINISH: project.FinishStartRequest,
        s.PROJECT_REPAIR: project.RepairStartRequest,
        s.PROJECT_VIEW_ENSURE: project.ViewEnsureStartRequest,
        s.PROJECT_SCRIPT_CLONED: project.ScriptClonedStartRequest,
        s.PROJECT_SCRIPT_REMOVED: project.ScriptRemovedStartRequest,
        s.PROJECT_UPDATE_UPDATE: project.UpdateStartRequest,
        s.PROJECT_UPDATE_DISCOVER: project.ProjectJobRequest,
        s.PROJECT_MANAGED_FIND: project.ScriptRequest,
        s.PROJECT_PEEK: project.ScriptRequest,
        s.PROJECT_RUN_RESERVE: project.ScriptRequest,
    }
    errors = []
    seen = set()
    for name, request in requests():
        seen.add(name)
        model = models[name] if name in models else project.REQUEST_MODELS[name]
        if name == s.PROJECT_REPAIR:
            # 外层消费预约号，再把业务载荷交给项目服务。
            if not request.pop("reservation_id", None):
                errors.append(f"{name} 缺少预约号")
        for key in project.unknown_keys(model, request):
            errors.append(f"{name} 未识别字段 {key}")
        try:
            model.model_validate_json(json.dumps(request))
        except project.ValidationError as exc:
            errors.append(f"{name} {project.error_entries(exc)}")
    lifecycle = {
        s.RUNNER_FINISH,
        s.PROJECT_RUN_RELEASE,
        "maafw.job.v2.poll",
        "maafw.job.v2.stop",
        "maafw.job.v2.close",
    }
    manifest = Path(project.__file__).with_name("services.json")
    declared = {
        item["service"] for item in json.loads(manifest.read_text("utf8"))["services"]
    }
    if delta := declared.symmetric_difference(seen | lifecycle):
        errors.append(f"生成服务与取样不一致 {sorted(delta)}")
    if errors:
        raise SystemExit("\n".join(errors))
    print(f"已核对 {len(declared)} 个服务名，其中 {len(seen)} 项检查请求字段。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self", action="store_true", help="核对工作树内的配套版本")
    parser.parse_args()
    check()
