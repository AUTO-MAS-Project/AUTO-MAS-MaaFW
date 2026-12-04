"""集合信号维护 MaaFW 族的项目视图和默认任务快照。"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING, Any

from ._logging import get_logger
from .default_snapshot import fill_default_task_snapshots
from .owner_entry import record_payload
from .services import (
    PROJECT_SCRIPT_CLONED,
    PROJECT_SCRIPT_REMOVED,
    script_cloned_request,
    script_removed_request,
)

if TYPE_CHECKING:
    from auto_mas_core import (
        CollectionChangeEvent,
        ConfigCollection,
        FieldChangeEvent,
        ScriptEntry,
        UserEntry,
    )

logger = get_logger("MFW 托管配置")


def require_config_signals() -> None:
    """只有宿主提供复制来源及显式补丁时才接入配置生命周期。"""
    import auto_mas_core

    if not (
        hasattr(getattr(auto_mas_core, "CollectionChangeEvent", None), "add_arguments")
        and hasattr(auto_mas_core.UserEntry, "explicit_group_patch")
    ):
        raise ImportError(
            "当前 AUTO-MAS 缺少托管配置集合信号或显式补丁能力，请升级 AUTO-MAS"
        )


def account_patch(user: UserEntry) -> dict[str, Any]:
    """提取保存补丁的显式字段，保留省略字段、空值和原有类型。"""
    return user.explicit_group_patch()


async def fill_defaults(
    script: ScriptEntry, *, user_ids: list[str] | None = None, holds_lock: bool = False
) -> None:
    if not script.deleted:
        await fill_default_task_snapshots(
            str(script.uid), script, user_ids, holds_lock=holds_lock
        )


def bind_config_signals(
    scripts: ConfigCollection,
    script_type: type[ScriptEntry],
    user_type: type[UserEntry],
    *,
    owner: str,
    client: Callable,
) -> Callable[[], None]:
    """启用时绑定，卸下类型后撤销；项目服务只接收独立的 UUID 与来源记录。"""
    from auto_mas_core import config_manager

    async def on_script_add(
        sender: ConfigCollection, event: CollectionChangeEvent
    ) -> None:
        target = event.entry
        if type(target) is not script_type:
            return
        args = event.add_arguments
        if event.kind == "add" and args and args.source_uid and args.regenerate_uuids:
            source = sender.get(args.source_uid)
            if type(source) is not script_type:
                raise ValueError("找不到复制项目的来源托管")
            request = script_cloned_request(
                source_id=str(args.source_uid),
                target_id=str(target.uid),
                owner=owner,
                source_record=record_payload(str(args.source_uid), source),
            )
            await target.update(
                script_type.model_validate({"Embedded": {"FollowSource": False}}),
                check_visibility=False,
            )

            async def materialize() -> None:
                # 配置已提交后才建项目；期间持锁，删除不会与视图写入交叉。
                if target.deleted:
                    return
                ticket = await target.try_lock_x()
                if ticket is None:
                    return
                try:
                    reply = await client("复制托管").run(PROJECT_SCRIPT_CLONED, request)
                    if reply.reason == "follow_source_clone_unavailable":
                        logger.info(
                            f"复制暂未建立视图，将按来源目录导入：{reply.message}"
                        )
                    elif reply.failed:
                        logger.warning(f"复制暂未建立视图，将按需重建：{reply.message}")
                    await fill_defaults(target, holds_lock=True)
                finally:
                    await target.unlock(ticket)

            config_manager.on_commit(materialize)
            return
        config_manager.on_commit(partial(fill_defaults, target))

    def on_script_remove(
        _sender: ConfigCollection, event: CollectionChangeEvent
    ) -> None:
        if type(event.entry) is not script_type:
            return
        uid = str(event.uid)

        async def remove_project() -> None:
            reply = await client("删除托管").run(
                PROJECT_SCRIPT_REMOVED,
                script_removed_request(script_id=uid, owner=owner),
            )
            if reply.failed:
                raise RuntimeError(reply.message)
            if reply.get("outcome") == "kept_other_owner":
                logger.warning(f"托管 {uid} 的视图归属其他插件，保留视图")

        config_manager.on_commit(remove_project)

    def on_user_add(sender: ConfigCollection, event: CollectionChangeEvent) -> None:
        script = sender.parent
        if type(script) is script_type and type(event.entry) is user_type:
            config_manager.on_commit(
                partial(fill_defaults, script, user_ids=[str(event.uid)])
            )

    def on_script_change(sender: ScriptEntry, event: FieldChangeEvent) -> None:
        if (event.group, event.field) in {
            ("Info", "Path"),
            ("Info", "Controller"),
            ("Info", "Resource"),
            ("Run", "LoginMode"),
        }:
            config_manager.on_commit(partial(fill_defaults, sender))

    def on_preset_change(sender: UserEntry, _event: FieldChangeEvent) -> None:
        users = sender.parent
        script = users.parent if users is not None else None
        if type(script) is script_type:
            config_manager.on_commit(
                partial(fill_defaults, script, user_ids=[str(sender.uid)])
            )

    user_collection_type = type(script_type.model_fields["users"].default_factory())
    scripts.connect(on_script_add, phase="both", kind="add")
    scripts.connect(on_script_remove, kind="remove")
    user_collection_type.connect(on_user_add, kind="add")
    script_type.connect(on_script_change, kind="set")
    user_type.connect(
        on_preset_change, kind="set", group="Task", field="SelectedPreset"
    )

    def disconnect() -> None:
        scripts.disconnect(on_script_add, phase="both", kind="add")
        scripts.disconnect(on_script_remove, kind="remove")
        user_collection_type.disconnect(on_user_add, kind="add")
        script_type.disconnect(on_script_change, kind="set")
        user_type.disconnect(
            on_preset_change, kind="set", group="Task", field="SelectedPreset"
        )

    return disconnect
