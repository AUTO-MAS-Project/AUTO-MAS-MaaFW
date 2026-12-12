from __future__ import annotations


# 惰性导出：本包里建计划的几个模块（run_plan、models、pipeline_override、hotkey、
# task_selection、plan_transforms）归解析一侧，导入它们会先执行本文件；这里要是急着
# 导入 environment / service，建计划的导入闭包里就带上了 agent 环境与运行池。
def __getattr__(name: str):
    if name not in __all__:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    if name in {"MaaFWRunPlanError", "build_maafw_run_plan"}:
        from . import run_plan

        value = getattr(run_plan, name)
    else:
        from . import models

        value = getattr(models, name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))


__all__ = [
    "MaaFWDeviceConfig",
    "MaaFWResolvedPath",
    "MaaFWResourceBundlePlan",
    "MaaFWRunPlan",
    "MaaFWRunPlanError",
    "MaaFWRunResult",
    "MaaFWRunnerJobPayload",
    "MaaFWSkippedTaskPlan",
    "MaaFWTaskRunPlan",
    "build_maafw_run_plan",
]
