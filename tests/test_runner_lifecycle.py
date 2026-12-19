"""计划级资源持有从借环境成功开始，到最后一项必要清理结束为止。"""

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from auto_mas_core.host import utils_common_process_runner
from maafw_interface.runner.models import MaaFWDeviceConfig, MaaFWRunPlan
from maafw_project_update.execution.host import plan_run
from maafw_project_update.execution.host.services import RunnerServices
from maafw_project_update.execution.host.worker_registry import MaaFWWorkerRegistry


@pytest.fixture
def plan(tmp_path, monkeypatch):
    request = plan_run.MaaFWPlanRunRequest(
        project_path=tmp_path,
        plan=MaaFWRunPlan(
            path=str(tmp_path),
            projectName="demo",
            controllerName="adb",
            controllerType="Adb",
            resourceName="res",
            resource={"name": "res"},
        ),
        device_config=MaaFWDeviceConfig(type="Adb"),
        runtime_pool_root=tmp_path,
        runtime_pool_id="pool",
        lease_owner="test",
        run_time_limit_minutes=1,
        attachment_root=tmp_path / "history",
    )
    lease = {
        "venv_path": str(tmp_path),
        "python_executable": "python",
        "runtime_pool_root": str(tmp_path),
        "runtime_id": "runtime",
        "lease_id": "lease",
    }
    borrow = AsyncMock(return_value=lease)
    release = AsyncMock()
    monkeypatch.setattr(plan_run.agent_env_client.EnvironmentBorrow, "run", borrow)
    monkeypatch.setattr(plan_run.agent_env_client, "return_environment", release)
    monkeypatch.setattr(plan_run, "sweep_legacy_runner_jobs", lambda: None)
    monkeypatch.setattr(plan_run, "event_channel_supported", lambda: False)
    monkeypatch.setattr(plan_run, "_snapshot_descendants", lambda pid: [])
    registry = MaaFWWorkerRegistry()
    service = plan_run.MaaFWRunnerService(worker_registry=registry)
    monkeypatch.setattr(plan_run, "MaaFWRunnerService", lambda: service)
    worker = SimpleNamespace(
        pid=123, returncode=None, stdin=None, stdout=None, stderr=None
    )

    def terminate():
        worker.returncode = 1

    async def wait():
        if worker.returncode is None:
            await asyncio.Future()
        return worker.returncode

    worker.terminate = terminate
    worker.wait = wait
    monkeypatch.setattr(
        utils_common_process_runner, "create_subprocess", AsyncMock(return_value=worker)
    )
    run = plan_run.MaaFWPlanRun(request, lambda event: None, services=object())
    return SimpleNamespace(
        run=run,
        worker=worker,
        registry=registry,
        borrow=borrow,
        release=release,
        request=request,
    )


def test_failed_history_creation_returns_lease(plan):
    plan.request.attachment_root.touch()
    with pytest.raises(OSError):
        asyncio.run(plan.run.run())
    plan.release.assert_awaited_once()
    assert plan.release.await_args.args[1]["lease_id"] == "lease"


def test_repeated_cancel_during_return_waits_for_unregister(plan, monkeypatch):
    async def exercise():
        started, releasing, resume = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def running(*args):
            started.set()
            await asyncio.Future()

        async def release(*args):
            releasing.set()
            await resume.wait()

        plan.release.side_effect = release
        monkeypatch.setattr(plan.run, "_wait_worker_exit", running)
        task = asyncio.create_task(plan.run.run())
        try:
            await asyncio.wait_for(started.wait(), 3)
            task.cancel()
            await asyncio.wait_for(releasing.wait(), 3)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            assert plan_run.active_plan_runs() > 0
            resume.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 3)
        finally:
            resume.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert plan.worker.returncode is not None
        assert not plan.registry._workers
        plan.release.assert_awaited_once()

    asyncio.run(exercise())


def test_cancel_during_log_start_closes_log_worker_and_lease(plan, monkeypatch):
    async def exercise():
        started = asyncio.Event()
        resume = threading.Event()
        loop = asyncio.get_running_loop()
        writers = []
        start = plan_run._FrameworkLogWriter.start

        def paused_start(writer):
            writers.append(writer)
            start(writer)
            loop.call_soon_threadsafe(started.set)
            resume.wait(3)

        monkeypatch.setattr(plan_run._FrameworkLogWriter, "start", paused_start)
        task = asyncio.create_task(plan.run.run())
        try:
            await asyncio.wait_for(started.wait(), 3)
            task.cancel()
            await asyncio.sleep(0)
            resume.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 3)
            assert writers[0]._thread is None
            assert plan.worker.returncode is not None
            assert not plan.registry._workers
            plan.release.assert_awaited_once()
        finally:
            resume.set()
            for writer in writers:
                writer.close()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(exercise())


def test_late_lease_blocks_disable_until_return(plan, monkeypatch):
    async def exercise():
        started, resume, released = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def borrow():
            started.set()
            await resume.wait()
            return plan.borrow.return_value

        plan.borrow.side_effect = borrow
        plan.release.side_effect = lambda *args: released.set()
        monkeypatch.setattr(plan_run, "_PREPARE_ENVIRONMENT_CANCEL_GRACE_SECONDS", 0)
        services = RunnerServices()
        task = asyncio.create_task(plan.run.run())
        try:
            await asyncio.wait_for(started.wait(), 3)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 3)
            assert services.service_blockers()
        finally:
            resume.set()
            await asyncio.wait_for(released.wait(), 3)
            await asyncio.sleep(0)
        plan.release.assert_awaited_once()
        assert not services.service_blockers()

    asyncio.run(exercise())


@pytest.mark.parametrize("fail_listing", [False, True])
def test_exited_worker_drains_streams_before_release(plan, monkeypatch, fail_listing):
    async def exercise():
        reader = asyncio.StreamReader()
        reader.feed_data(
            b'{"type":"result","data":{"success":true,"projectName":"demo",'
            b'"controllerName":"adb","resourceName":"res"}}\n'
        )
        reader.feed_eof()
        plan.worker.stdout = reader
        plan.worker.stderr = asyncio.StreamReader()
        plan.worker.stderr.feed_data(b"native output\n")
        plan.worker.stderr.feed_eof()

        async def exited():
            plan.worker.returncode = 0
            return 0

        plan.worker.wait = exited
        if fail_listing:
            original = plan_run.Path.iterdir

            def iterdir(path):
                if path.parent == plan.request.attachment_root:
                    raise PermissionError("attachment directory")
                return original(path)

            monkeypatch.setattr(plan_run.Path, "iterdir", iterdir)
            with pytest.raises(PermissionError, match="attachment directory"):
                await plan.run.run()
        else:
            outcome = await plan.run.run()
            assert outcome.result.success
            log = next(a.path for a in outcome.attachments if a.role == "worker_log")
            assert "native output" in log.read_text(encoding="utf-8")
        assert not plan.registry._workers
        plan.release.assert_awaited_once()

    asyncio.run(exercise())


def test_signal_stop_is_joinable_as_soon_as_hit_is_published(plan, monkeypatch):
    from maafw_project_update.execution.core.runner import runner

    run = runner.MaaFWRunner(plan.request.plan)
    run._task_in_flight = True
    run._in_flight_task = "A"
    stopped = threading.Event()
    dispatched = []
    monkeypatch.setattr(run, "_signal_spec_for", lambda name: object())
    monkeypatch.setattr(runner, "match_signal", lambda spec, details: ("signal", []))
    monkeypatch.setattr(run, "_post_self_stop", stopped.set)

    def publish_detail(_message):
        # 回调线程释放锁并输出日志时，主线程已经可以读到命中并开始等待停机。
        run._join_signal_stop()
        dispatched.append(stopped.is_set())

    monkeypatch.setattr(run, "_log_detail", publish_detail)
    run._on_signal_notification(runner.SIGNAL_NOTIFICATION, {"name": "stop"})
    run._join_signal_stop()
    assert dispatched == [True]
