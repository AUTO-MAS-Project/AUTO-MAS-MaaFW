#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team
#   SPDX-License-Identifier: AGPL-3.0-or-later

"""项目与更新操作的请求载荷。宿主入口沿用 v1，专项入口由 v2 适配后校验。"""

from __future__ import annotations

import types
import typing
from collections.abc import Mapping
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

PROJECT = "maafw.project.v1"
PROJECT_UPDATE = "maafw.project_update.v1"

CODE_INVALID_REQUEST = "invalid_request"
#: ``invalid_request`` 的文案前缀；后面接出错字段的路径。
INVALID_REQUEST_PREFIX = "项目积木收到的请求格式不对："


class _Request(BaseModel):
    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True)


class ManagedRecordPayload(_Request):
    """托管记录的字典形（字段同 ``owners.ManagedRecord``，由专项共用库 ``record_payload`` 生成）。

    ``proxy_address`` / ``mirror_cdk`` 是机密：不进 repr，不进日志。
    """

    uid: str
    kind: str = ""
    order: int = 0
    name: str | None = None
    source_path: str | None = None
    report: str | dict[str, Any] | None = None
    source_version: str | None = None
    imported_at: str | None = None
    follow_source: bool = False
    channel: str | None = None
    update_source: str | None = None
    auto_update_mode: str | None = None
    package_mode: str | None = None
    proxy_address: str | None = Field(default=None, repr=False)
    mirror_cdk: str | None = Field(default=None, repr=False)
    running: bool = False


class ScriptRequest(_Request):
    """``managed_find`` / ``get_icon`` / ``project_peek`` / ``run_reserve``：只带托管 id。"""

    script_id: str


class EmbeddedSourcesRequest(_Request):
    script_id: str | None = None


class EmbeddedCloneRequest(_Request):
    script_id: str = Field(min_length=1)
    source_script_id: str = Field(min_length=1)


class EmbeddedReimportRequest(_Request):
    script_id: str = Field(min_length=1)
    source_path: str = Field(min_length=1)


class ProjectContextRequest(_Request):
    record: ManagedRecordPayload
    with_view_import_check: bool = False


class OpenStartRequest(_Request):
    script_id: str
    owner: str
    record: ManagedRecordPayload
    script_name: str = ""
    #: 这一轮开始的时刻（ISO 8601）；提供方还原成秒数交给会话，缺省 0（同旧请求的缺省）。
    round_started_at: datetime | None = None


class ConfirmStartRequest(_Request):
    script_id: str
    owner: str = ""
    record: ManagedRecordPayload
    phase: Literal["BeforeRun", "AfterRun"]
    stop_requested: bool = False


class FinishStartRequest(_Request):
    script_id: str
    owner: str = ""
    script_name: str = ""
    record: ManagedRecordPayload
    sync_group: bool
    round_started_at: float = 0.0


class RepairStartRequest(_Request):
    script_id: str
    script_name: str = ""
    record: ManagedRecordPayload
    kind: str
    already_checked: bool = False


class ViewEnsureStartRequest(_Request):
    script_id: str | None = None
    fallback_path: str = ""


class ScriptClonedStartRequest(_Request):
    source_id: str
    target_id: str
    owner: str
    source_record: ManagedRecordPayload


class ScriptRemovedStartRequest(_Request):
    script_id: str
    owner: str


class UpdateStartRequest(_Request):
    script_id: str
    owner: str = ""
    script_name: str = ""
    record: ManagedRecordPayload
    phase: Literal["BeforeRun", "AfterRun"]
    #: 任务参数里队列预下载交来的路径映射（值是路径字符串）。
    prefetch_paths: dict[str, Any] = Field(default_factory=dict)
    prefetch_token: str | None = None
    round_started_at: datetime | None = None
    stop_requested: bool = False


class ProjectJobRequest(_Request):
    """``discover_start``。"""

    script_id: str
    owner: str = ""
    record: ManagedRecordPayload


HANDLE_FAMILIES: dict[tuple[str, str], type[_Request]] = {
    (PROJECT, "open"): OpenStartRequest,
    (PROJECT, "confirm"): ConfirmStartRequest,
    (PROJECT, "finish"): FinishStartRequest,
    (PROJECT, "repair"): RepairStartRequest,
    (PROJECT, "view_ensure"): ViewEnsureStartRequest,
    (PROJECT, "script_cloned"): ScriptClonedStartRequest,
    (PROJECT, "script_removed"): ScriptRemovedStartRequest,
    (PROJECT_UPDATE, "update"): UpdateStartRequest,
    (PROJECT_UPDATE, "discover"): ProjectJobRequest,
}
#: 没有取消点、不登记 ``_stop`` 的族（实施方案 §3.0）。
NO_STOP_FAMILIES = frozenset(
    {"finish", "view_ensure", "script_cloned", "script_removed"}
)

#: 服务名（``<前缀>.<操作>``）→ 请求模型。
REQUEST_MODELS: dict[str, type[_Request]] = {
    f"{PROJECT}.managed_find": ScriptRequest,
    f"{PROJECT}.list_embedded_sources": EmbeddedSourcesRequest,
    f"{PROJECT}.clone_embedded": EmbeddedCloneRequest,
    f"{PROJECT}.reimport": EmbeddedReimportRequest,
    f"{PROJECT}.get_icon": ScriptRequest,
    f"{PROJECT}.project_context": ProjectContextRequest,
    f"{PROJECT}.project_peek": ScriptRequest,
    f"{PROJECT}.run_reserve": ScriptRequest,
}
for (_prefix, _family), _model in HANDLE_FAMILIES.items():
    REQUEST_MODELS[f"{_prefix}.{_family}_start"] = _model
del _prefix, _family, _model

#: 本插件提供的全部按操作拆分服务名。
SERVICE_NAMES: tuple[str, ...] = (
    "maafw.project.v1.get_icon",
    "maafw.project.v1.list_embedded_sources",
    "maafw.project.v1.clone_embedded",
    "maafw.project.v1.reimport",
    "maafw.project.v2.find",
    "maafw.project.v2.peek",
    "maafw.project.v2.context",
    "maafw.project.v2.open",
    "maafw.project.v2.reserve",
    "maafw.project.v2.release",
    "maafw.project.v2.ensure_view",
    "maafw.project.v2.cloned",
    "maafw.project.v2.removed",
    "maafw.project.v2.confirm",
    "maafw.project.v2.repair",
    "maafw.project.v2.finish",
    "maafw.update.v2.discover",
    "maafw.update.v2.apply",
    "maafw.runtime.v2.check",
    "maafw.run.v2.pretask",
    "maafw.run.v2.plan",
    "maafw.run.v2.finish",
    "maafw.job.v2.poll",
    "maafw.job.v2.stop",
    "maafw.job.v2.close",
)


def _nested_model(annotation: Any) -> type[BaseModel] | None:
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


def invalid_request(errors: list[dict[str, Any]]) -> dict[str, Any]:
    """``invalid_request`` 结果：文案只带字段路径，``detail`` 只带 ``loc`` / ``type``。"""

    paths: list[str] = []
    for item in errors:
        path = ".".join(str(part) for part in item["loc"]) or "请求"
        if path not in paths:
            paths.append(path)
    return {
        "ok": False,
        "code": CODE_INVALID_REQUEST,
        "message": INVALID_REQUEST_PREFIX + "、".join(paths),
        "detail": {"errors": [dict(item) for item in errors]},
    }


def parse_request(
    service: str, request: Any
) -> tuple[_Request | None, dict[str, Any] | None, list[str]]:
    """校验 ``service`` 的请求：返回 ``(模型, None, 不认识的键)`` 或 ``(None, invalid_request 结果, [])``。

    ``request`` 为 ``None`` 时按空字典处理。
    """

    model = REQUEST_MODELS[service]
    data = {} if request is None else request
    try:
        parsed = model.model_validate(data)
    except ValidationError as exc:
        return None, invalid_request(error_entries(exc)), []
    return parsed, None, unknown_keys(model, data)


def record_dict(record: ManagedRecordPayload) -> dict[str, Any]:
    """校验过的托管记录 → 字典（交给 ``ManagedRecord.from_payload``）。"""

    return record.model_dump()


__all__ = [
    "CODE_INVALID_REQUEST",
    "HANDLE_FAMILIES",
    "INVALID_REQUEST_PREFIX",
    "NO_STOP_FAMILIES",
    "PROJECT",
    "PROJECT_UPDATE",
    "REQUEST_MODELS",
    "SERVICE_NAMES",
    "ManagedRecordPayload",
    "error_entries",
    "invalid_request",
    "parse_request",
    "record_dict",
    "unknown_keys",
]
