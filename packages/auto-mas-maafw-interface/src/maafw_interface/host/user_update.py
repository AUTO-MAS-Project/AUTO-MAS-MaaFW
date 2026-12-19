#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team
#   This file is part of AUTO-MAS.
#   AUTO-MAS is free software: you can redistribute it and/or modify
#   it under the terms of the GNU Affero General Public License as
#   published by the Free Software Foundation, either version 3 of
#   the License, or (at your option) any later version.
#   AUTO-MAS is distributed in the hope that it will be useful,
#   but WITHOUT ANY WARRANTY; without even the implied warranty
#   of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See
#   the GNU Affero General Public License for more details.
#   You should have received a copy of the GNU Affero General Public License
#   along with AUTO-MAS. If not, see <https://www.gnu.org/licenses/>.
#   Contact: DLmaster_361@163.com

"""MFW 账号任务更新：全局选项兼容与密码准备（专项自己的整理由专项在调用前做）。"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from .option_secrets import prepare_user_task_snapshot

if TYPE_CHECKING:
    from auto_mas_core.host.config import ConfigEntry


async def prepare_user_update(script: ConfigEntry, *, snapshot: Any) -> Any:
    """整理并加密传入的任务快照，配置提交由账号 update 完成。"""
    # 双写全局选项，再加密任务和全局表里的密码。
    return await asyncio.to_thread(
        prepare_user_task_snapshot,
        script_id=str(script.uid),
        script_config=script,
        snapshot=snapshot,
    )
