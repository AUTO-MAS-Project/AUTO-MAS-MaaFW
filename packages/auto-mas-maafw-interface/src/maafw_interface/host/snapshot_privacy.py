"""MFW、M9A、MSS 外壳导入、跨账号队列与模板共用的密码清理。"""

from typing import Any

from pydantic import JsonValue

from maafw_interface.host.option_secrets import is_sealed_secret
from maafw_interface.interface.models import map_password_values


def _without_sealed_values(value: JsonValue) -> JsonValue:
    # 项目更新删掉了密码标记时，旧快照里仍可能保留该字段的密文。
    if isinstance(value, dict):
        return {key: _without_sealed_values(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_without_sealed_values(item) for item in value]
    return "" if isinstance(value, str) and is_sealed_secret(value) else value


def public_queue_snapshot(
    snapshot: dict[str, Any],
    fields: dict[str, frozenset[str]],
    *,
    include_globals: bool = False,
) -> dict[str, Any]:
    """返回不含口令及密文的快照副本。只有同步当前账号时才带全局选项。"""
    visible = snapshot.copy()
    globals_ = visible.pop("globalOptions", None)
    visible["taskOptions"] = map_password_values(
        snapshot.get("taskOptions", {}), fields, lambda *_: ""
    )
    if include_globals and isinstance(globals_, dict):
        visible["globalOptions"] = map_password_values(
            {"_": globals_}, fields, lambda *_: ""
        )["_"]
    return {key: _without_sealed_values(value) for key, value in visible.items()}


def masked_global_inputs(
    stored: dict[str, Any], visible: dict[str, Any]
) -> dict[str, list[str]]:
    """只标识被隐藏的非空输入，面板据此保留本账号原值，避免把主动清空误作隐藏。"""
    masked = {}
    for name, inputs in visible.get("globalOptions", {}).items():
        if not isinstance(inputs, dict):
            continue
        original = stored["globalOptions"][name]
        hidden = [key for key, value in inputs.items() if value == "" and original[key]]
        if hidden:
            masked[name] = hidden
    return masked
