"""执行层的前置任务与计划参数。校验错误只返回字段路径与类型，不泄露账号数据。"""

from __future__ import annotations

import types
import typing
from collections.abc import Mapping
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

CODE_INVALID_REQUEST = "invalid_request"
#: ``invalid_request`` 的文案前缀；后面接出错字段的路径。
INVALID_REQUEST_PREFIX = "运行积木收到的请求格式不对："


class _Request(BaseModel):
    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True)


class PretaskStartRequest(_Request):
    reservation_id: str
    project_path: str
    #: 计划的 ``pretasks``，每项是 ``MaaFWPretaskRunPlan`` 的 dump。
    pretasks: list[dict[str, Any]] = Field(default_factory=list)
    #: ``Run.RunTimeLimit``，0 / 空按 120。
    run_time_limit_minutes: Any = 0
    plan_env: dict[str, str] = Field(default_factory=dict)
    extra_env: dict[str, str] = Field(default_factory=dict)
    secrets: list[str] = Field(default_factory=list)


class AvdRef(_Request):
    emulator_id: str


class PlanStartRequest(_Request):
    reservation_id: str
    project_path: str
    #: ``MaaFWRunPlan.model_dump(mode="json")``；``declaredAgents`` 带 ``exclude=True``、整份 dump 时丢掉，
    #: 另由 ``declared_agents`` 带（实施方案 §11 D1）。
    plan: dict[str, Any]
    #: 每项 ``MaaFWAgent.model_dump(mode="json", by_alias=True)``，提供方还原后交给借环境。
    declared_agents: list[dict[str, Any]] = Field(default_factory=list)
    device_config: dict[str, Any]
    #: 运行环境池的根目录与池 id（调用方先经 ``maafw.agent_env.v1.runtime_route`` 取得）。没有它们
    #: 借不到运行环境，所以必填且不许为空：缺了、为 null 或空串都回点名字段的 ``invalid_request``。
    runtime_pool_root: Annotated[str, StringConstraints(min_length=1)]
    runtime_pool_id: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1)
    ]
    lease_owner: str
    run_time_limit_minutes: int
    attachment_root: str
    task_time_limit_seconds: int = 0
    task_time_limit_overrides: dict[str, int] = Field(default_factory=dict)
    #: 宿主进程里的 ``time.monotonic()`` 截止时刻（两边同一进程）。
    task_deadlines: dict[str, float] = Field(default_factory=dict)
    loop_guard: bool = False
    run_secrets: list[str] = Field(default_factory=list)
    project_log_secrets: list[str] = Field(default_factory=list)
    redaction_notice: str | None = None
    game_started_at: float | None = None
    game_start_disk_quiet: bool = False
    game_wait_seconds: Any = 0
    proxy_url: str | None = None
    #: 沿用的 agent 命令计划（同一账号这一轮的重试）；null 时用这次借环境算出的。
    agent_plans: list[dict[str, Any]] | None = None
    extra_env: dict[str, str] = Field(default_factory=dict)
    #: ModAVD：提供方在这次调用里取模拟器入口过 MaaFramework 版本门槛；其余设备 null。
    avd: AvdRef | None = None


REQUEST_MODELS: dict[str, type[_Request]] = {
    "pretask_start": PretaskStartRequest,
    "plan_start": PlanStartRequest,
}


def _nested_model(annotation: Any) -> type[BaseModel] | None:
    """字段注解里的请求模型（含 ``X | None``）；别的类型返回 ``None``。"""

    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    if typing.get_origin(annotation) in (typing.Union, types.UnionType):
        for arg in typing.get_args(annotation):
            found = _nested_model(arg)
            if found is not None:
                return found
    return None


def unknown_keys(model: type[BaseModel], data: Any, prefix: str = "") -> list[str]:
    """请求里模型不认识的键（按路径，逐层），只给服务层记 debug 用，不带值。"""

    if not isinstance(data, Mapping):
        return []
    known: dict[str, Any] = {}
    for name, info in model.model_fields.items():
        known[name] = info
        if info.alias:
            known[info.alias] = info
    found: list[str] = []
    for key, value in data.items():
        path = f"{prefix}{key}"
        info = known.get(key) if isinstance(key, str) else None
        if info is None:
            found.append(path)
            continue
        nested = _nested_model(info.annotation)
        if nested is not None:
            found.extend(unknown_keys(nested, value, f"{path}."))
    return found


def error_entries(exc: ValidationError) -> list[dict[str, Any]]:
    """校验错误只留 ``loc``（转 list）与 ``type``：``msg`` / ``ctx`` 可能夹带输入原值。"""

    return [
        {"loc": list(item["loc"]), "type": item["type"]}
        for item in exc.errors(include_input=False, include_url=False)
    ]


def invalid_request(
    errors: list[dict[str, Any]], *, prefix: tuple[Any, ...] = ()
) -> dict[str, Any]:
    """``invalid_request`` 结果：文案只带字段路径，``detail`` 只带 ``loc`` / ``type``。"""

    entries = [
        {"loc": [*prefix, *item["loc"]], "type": item["type"]} for item in errors
    ]
    paths: list[str] = []
    for item in entries:
        path = ".".join(str(part) for part in item["loc"]) or "请求"
        if path not in paths:
            paths.append(path)
    return {
        "ok": False,
        "code": CODE_INVALID_REQUEST,
        "message": INVALID_REQUEST_PREFIX + "、".join(paths),
        "detail": {"errors": entries},
    }


def parse_request(
    op: str, request: Any
) -> tuple[_Request | None, dict[str, Any] | None, list[str]]:
    """校验 ``op`` 的请求：返回 ``(模型, None, 不认识的键)`` 或 ``(None, invalid_request 结果, [])``。

    ``request`` 为 ``None`` 时按空字典处理（调用方可以不传参数调无参操作）。
    """

    model = REQUEST_MODELS[op]
    data = {} if request is None else request
    try:
        parsed = model.model_validate(data)
    except ValidationError as exc:
        return None, invalid_request(error_entries(exc)), []
    return parsed, None, unknown_keys(model, data)
