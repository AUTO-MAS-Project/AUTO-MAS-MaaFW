"""项目作业收到反复取消时仍要等提供方结束。"""

import asyncio

import pytest
from maafw_interface.host.services import (
    PROJECT_CONFIRM,
    PROJECT_UPDATE_UPDATE,
    ServiceClient,
)


@pytest.mark.parametrize("family", [PROJECT_CONFIRM, PROJECT_UPDATE_UPDATE])
def test_cancel_waits_for_project_operation_to_exit(family):
    async def exercise():
        running = asyncio.Event()
        stopping = asyncio.Event()
        repeated = asyncio.Event()
        finished = asyncio.Event()
        sequence = []

        async def start(_request):
            return {"ok": True, "job_id": "operation", "can_stop": True}

        async def stop(request):
            assert request["job_id"] == "operation"
            sequence.append("stop")
            stopping.set()
            return {"ok": True}

        async def poll(request):
            assert request["job_id"] == "operation"
            if stopping.is_set():
                repeated.set()
            running.set()
            await finished.wait()
            sequence.append("done")
            return {"ok": True, "done": True, "result": {"ok": True}}

        async def close(request):
            assert request["job_id"] == "operation"
            sequence.append("close")
            return {"ok": True}

        class Provider:
            def require(self, name):
                if name == family:
                    return start
                prefix, operation = name.rsplit(".", 1)
                assert prefix == "maafw.job.v2"
                return {"start": start, "stop": stop, "poll": poll, "close": close}[
                    operation
                ]

        task = asyncio.create_task(ServiceClient(Provider()).run(family))
        try:
            await asyncio.wait_for(running.wait(), timeout=2)
            task.cancel()
            await asyncio.wait_for(repeated.wait(), timeout=2)
            repeated.clear()
            task.cancel()
            await asyncio.wait_for(repeated.wait(), timeout=2)
            assert not task.done()
            assert sequence == ["stop"]
            finished.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=2)
            assert sequence == ["stop", "done", "close"]
        finally:
            finished.set()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(exercise())
