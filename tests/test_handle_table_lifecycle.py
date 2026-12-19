"""服务句柄在首轮事件循环和停用边界也要有且只有一次终态。"""

import asyncio

import pytest
from maafw_interface.host.service_calls import HandleTable


@pytest.mark.asyncio
@pytest.mark.parametrize("close_early", [False, True])
async def test_stop_before_dispatch_settles_and_discards_once(close_early):
    discarded = []
    table = HandleTable(unknown_handle_message="gone", on_discard=discarded.append)
    stopped = {"ok": True, "outcome": "stopped"}

    async def work(job):
        pytest.fail("停止早于首次调度，不能再执行业务")

    request = table.start("open", work, cancelled_result=stopped)
    job = table.get("open", request)
    table.stop("open", request)
    table.stop("open", request)
    if close_early:
        table.close("open", request)
    await asyncio.gather(job.task, return_exceptions=True)
    assert not table.active()
    if not close_early:
        reply = await table.poll("open", request)
        assert reply["done"] and reply["result"] == stopped
        assert not discarded
        table.close("open", request)
    assert not table.jobs()
    assert discarded == [job]
    assert job.result == stopped


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["disable", "timeout", "cancel_shutdown"])
async def test_unclaimed_result_discarded_after_actual_completion(action):
    discarded = []
    table = HandleTable(unknown_handle_message="gone", on_discard=discarded.append)
    started, stopping, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def work(job):
        job.on_stop(lambda reason: stopping.set())
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            # 停止时已有底层任务持有资源，必须等它退出再交回。
            await release.wait()
        return {"ok": True, "lease": "acquired"}

    request = table.start("borrow", work)
    job = table.get("borrow", request)
    try:
        await asyncio.wait_for(started.wait(), 2)
        if action == "disable":
            table.abort_all()
        elif action == "timeout":
            await table.shutdown(0)
        else:
            shutdown = asyncio.create_task(table.shutdown(60))
            await asyncio.wait_for(stopping.wait(), 2)
            shutdown.cancel()
            with pytest.raises(asyncio.CancelledError):
                await shutdown
        assert stopping.is_set() and not discarded
        assert table.get("borrow", request) is None
        assert not table.jobs()
    finally:
        release.set()
        await asyncio.wait_for(job.task, 2)
    assert discarded == [job]
    assert not job.result_taken and job.result == {"ok": True, "lease": "acquired"}
    table.abort_all()
    assert discarded == [job]


def test_task_factory_failure_leaves_no_handle(monkeypatch):
    async def exercise():
        table = HandleTable(unknown_handle_message="gone")

        async def work(job):
            return {"ok": True}

        def fail(coro):
            raise RuntimeError("event loop refusing tasks")

        with monkeypatch.context() as patch:
            patch.setattr(asyncio, "create_task", fail)
            with pytest.raises(RuntimeError, match="refusing tasks"):
                table.start("open", work)
        assert not table.jobs()

    asyncio.run(exercise())
