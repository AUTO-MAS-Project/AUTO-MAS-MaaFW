"""账号收尾必须等最后一条异步日志完成。"""

import asyncio

import pytest
from maafw_interface.host.lifecycle import Notifications


@pytest.mark.asyncio
async def test_failed_publish_still_drains_late_writes():
    owner = Notifications()
    owner._writes = []
    events = []

    async def fail():
        raise OSError("write failed")

    async def delayed():
        await asyncio.sleep(0)
        owner.publish(last())

    async def last():
        events.append("done")

    owner.publish(fail())
    owner.publish(delayed())
    with pytest.raises(OSError, match="write failed"):
        await owner.drain()
    assert events == ["done"]
