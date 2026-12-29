import asyncio
import json
import socket
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from app.core.background_tasks import BackgroundTaskRegistry
from app.plugin.services import ServiceRegistry
from maafw_project_update.api import update, update_job
from maafw_project_update.api.common import MaaFWApiReply
from maafw_project_update.core.project_update import state
from maafw_project_update.core.project_update.updater import MaaFWProjectUpdateError
from maafw_project_update.host import (
    embedded_project,
    project_path,
    project_session,
    view_update,
)
from maafw_project_update.host.update_session import UpdateProxy
from maafw_project_update.plugin import NO_CLEANUP_ENV, Plugin

SID = str(UUID("01234567-89ab-4def-8abc-0123456789ab"))
LINEAGE = "0123456789ab"
PAYLOAD = "v1.0.0-12345678"


@pytest.mark.asyncio
async def test_manual_stop_drains_real_reservation_and_lineage(monkeypatch, tmp_path):
    """Actual beta.4 host group, provider manual service and update orchestration.
    Substitute only managed configuration/runtime-pool lookup and external download.
    Stop is requested through the real exported service.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(NO_CLEANUP_ENV, "1")
    monkeypatch.setattr(state, "default_project_lock_root", lambda: tmp_path / "locks")

    def network_forbidden(*args, **kwargs):
        raise AssertionError("real network forbidden in #1381 fixture")

    monkeypatch.setattr(socket.socket, "connect", network_forbidden)
    view = embedded_project.embedded_project_dir(SID)
    view.mkdir(parents=True)
    (view / "resource" / "base" / "pipeline").mkdir(parents=True)
    (view / "resource" / "base" / "pipeline" / "a.json").write_text(
        "{}", encoding="utf-8"
    )
    (view / "interface.json").write_text(
        json.dumps(
            {
                "interface_version": 2,
                "name": "fixture-only",
                "version": "v1.0.0",
                "controller": [{"name": "desktop", "type": "Win32"}],
                "resource": [{"name": "base", "path": ["{PROJECT_DIR}/resource/base"]}],
                "task": [],
            }
        ),
        encoding="utf-8",
    )
    embedded_project.write_view_marker(
        view, {"lineage": LINEAGE, "payload": PAYLOAD, "version": "v1.0.0"}
    )
    marker_before = embedded_project.read_view_marker(view)
    original = view / "fixture-original.bin"
    original.write_bytes(b"original-project-never-modified")
    partial = tmp_path / "inert-partial-download.bin"

    registry = BackgroundTaskRegistry()
    group = registry.register_group("project-updates", max_running=2, max_retained=2)
    services = ServiceRegistry()
    plugin = Plugin()
    plugin.bind_services(services)
    plugin.bind_background_tasks(group)
    # Use real service registry and exact declared exported handlers.
    for name, method in plugin.provides_services.items():
        services.register(name, getattr(plugin, method), owner="fixture-provider")
    managed = SimpleNamespace(
        owner_name="fixture-owner",
        Info=SimpleNamespace(Name="fixture"),
        is_locked=False,
    )
    # Match the real managed-config lookup contract: a missing ID raises KeyError.
    monkeypatch.setattr(
        update_job, "maafw_managed", {SID: managed, "other": managed}.__getitem__
    )

    async def typed_request(script_id, action):
        assert script_id == SID and action == "apply"
        return update._UpdateRequest(
            script_id=script_id,
            action=action,
            script_config=managed,
            root_path=view,
            interface=update.load_interface_model_cached(view),
            source_config={"channel": "stable", "mirror_cdk": ""},
            proxy=UpdateProxy.parse("", warn=lambda _: None),
            panel=update._UpdatePanel(script_id),
        )

    monkeypatch.setattr(update, "_open_update_request", typed_request)
    monkeypatch.setattr(
        project_session,
        "_runtime_pool_route_async",
        AsyncMock(return_value=SimpleNamespace(root=tmp_path / "runtime-pool")),
    )
    monkeypatch.setattr(update, "maafw_group_members", lambda _: [])

    began, saw_stop, cleaned, may_exit = (threading.Event() for _ in range(4))
    captured = []

    async def fake_download(
        project, model, *, cancel_event, send_log, payload, **kwargs
    ):
        assert project.resolve() == view.resolve()
        assert str(model.version) == "v1.0.0"
        assert payload.lineage == LINEAGE and payload.payload_id == PAYLOAD
        captured.append(cancel_event)

        def inert_worker():
            partial.write_bytes(b"local-fixture-transfer-first-part")
            send_log("fixture-download-started")
            began.set()
            assert cancel_event.wait(5), "token never reached local worker"
            saw_stop.set()
            assert may_exit.wait(5), "fixture did not release worker cleanup"
            partial.unlink()
            cleaned.set()
            send_log("fixture-download-cancelled-after-cleanup")
            raise MaaFWProjectUpdateError(
                "fixture local download stopped", cancelled=True
            )

        return await asyncio.to_thread(inert_worker)

    monkeypatch.setattr(update, "update_maafw_project_if_needed", fake_download)

    await plugin.on_enable()
    request = asyncio.create_task(
        services.get("maafw.update.v2.manual")({"script_id": SID, "action": "apply"})
    )
    rejoined = None
    # All cancellation signals in this fixture occur only inside its fresh synthetic app-root.
    try:
        if not await asyncio.to_thread(began.wait, 4):
            if request.done():
                pytest.fail(f"did not reach fake download: {request.result()!r}")
            pytest.fail("did not reach fake download within 4 seconds")
        assert len(captured) == 1
        real_job = update_job._jobs[SID]
        assert captured[0] is real_job.cancel_event and not captured[0].is_set()
        snapshot = (
            await services.get("maafw.update.v2.manual_job")({"script_id": SID})
        )["data"]
        assert snapshot["state"] == "running" and snapshot["jobId"] == real_job.job_id
        assert project_path.is_project_path_reserved(view)
        assert project_path.is_project_updating(view)
        assert view_update.lineage_update_lock(LINEAGE).locked()
        print(
            f"RUNNING: manual job={snapshot['jobId']}; real view reservation and lineage held; partial bytes={partial.stat().st_size}"
        )

        # Actual exposed manual action validation and separate generic operations handle table.
        unsupported = await services.get("maafw.update.v2.manual")(
            {"script_id": SID, "action": "stop", "job_id": real_job.job_id}
        )
        generic = await services.get("maafw.job.v2.stop")({"job_id": real_job.job_id})
        assert unsupported["ok"] is False and generic["ok"] is False
        assert not captured[0].is_set()
        print(
            f"NO STOP API: manual stop={unsupported!r}; generic stop={generic!r}; token remains unset"
        )

        # Existing page disconnect/rejoin must not stop or duplicate background work.
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        assert not captured[0].is_set()
        rejoined = asyncio.create_task(
            services.get("maafw.update.v2.manual")(
                {"script_id": SID, "action": "apply"}
            )
        )
        await asyncio.sleep(0)
        assert len(captured) == 1 and update_job._jobs[SID] is real_job

        stop = services.get("maafw.update.v2.manual_stop")
        assert stop is not None, "manual update stop service missing"
        payload = {"script_id": SID, "job_id": real_job.job_id}
        for invalid in ({"script_id": SID}, {"script_id": SID, "job_id": ""}):
            assert (await stop(invalid))["code"] == "invalid_request"
        for mismatch in (
            {**payload, "script_id": "other"},
            {**payload, "script_id": "missing"},
            {**payload, "job_id": "old-job"},
        ):
            reply = await stop(mismatch)
            assert reply["ok"] is False and reply["detail"]["http_code"] == 404
        managed.owner_name = "another-owner"
        try:
            assert (await stop(payload))["ok"] is False
        finally:
            managed.owner_name = "fixture-owner"
        assert not captured[0].is_set()
        accepted = {"ok": True, "job_id": real_job.job_id, "state": "stop_requested"}
        assert await stop(payload) == accepted
        assert await stop(payload) == accepted
        assert await asyncio.to_thread(saw_stop.wait, 3)
        snap = (await services.get("maafw.update.v2.manual_job")({"script_id": SID}))[
            "data"
        ]
        assert snap["state"] == "running" and not rejoined.done()
        assert not cleaned.is_set() and partial.exists()
        assert project_path.is_project_path_reserved(
            view
        ) and project_path.is_project_updating(view)
        assert view_update.lineage_update_lock(LINEAGE).locked()
        assert await project_path.try_reserve_project_path(view) is None
        assert await plugin.teardown_blockers()
        print(
            "TOKEN SET: worker observed stop; STILL running while cleanup is held; real view and lineage locks remain; another reservation rejected"
        )

        may_exit.set()
        result = await asyncio.wait_for(rejoined, 4)
        final = (await services.get("maafw.update.v2.manual_job")({"script_id": SID}))[
            "data"
        ]
        assert cleaned.is_set() and not partial.exists()
        assert not result["ok"] and result["job_id"] == real_job.job_id
        assert final["state"] == "finished" and final["result"]["code"] == 400
        assert "fixture local download stopped" in result["message"]
        assert not project_path.is_project_path_reserved(
            view
        ) and not project_path.is_project_updating(view)
        assert not view_update.lineage_update_lock(LINEAGE).locked()
        assert embedded_project.read_view_marker(view) == marker_before
        assert original.read_bytes() == b"original-project-never-modified"
        new_reservation = await project_path.try_reserve_project_path(view)
        assert new_reservation
        await project_path.release_project_path(new_reservation)
        assert not await plugin.teardown_blockers()
        print(
            f"FINISHED: code={final['result']['code']}; exact job retained; partial removed; original marker and bytes unchanged; next reservation succeeds"
        )
        assert await stop(payload) == {**accepted, "state": "finished"}

        # A new update of the same script cannot be cancelled by the old page's ID.
        for signal in (began, saw_stop, cleaned, may_exit):
            signal.clear()
        rejoined = asyncio.create_task(
            services.get("maafw.update.v2.manual")(
                {"script_id": SID, "action": "apply"}
            )
        )
        assert await asyncio.to_thread(began.wait, 4)
        subsequent = update_job._jobs[SID]
        assert subsequent.job_id != real_job.job_id and len(captured) == 2
        assert (await stop(payload))["ok"] is False
        assert not subsequent.cancel_event.is_set()
        assert (await stop({"script_id": SID, "job_id": subsequent.job_id}))[
            "state"
        ] == "stop_requested"
        assert await asyncio.to_thread(saw_stop.wait, 3)
        may_exit.set()
        assert not (await asyncio.wait_for(rejoined, 4))["ok"]
        assert cleaned.is_set() and not partial.exists()
        assert not await plugin.teardown_blockers()
    finally:
        may_exit.set()
        # Always permit the isolated worker to exit; never leave test process operations pending.
        job = update_job._jobs.get(SID)
        if job is not None:
            job.cancel_event.set()
        await registry.shutdown(timeout=5)
        await plugin.on_disable()
        await asyncio.gather(
            request, *([rejoined] if rejoined else []), return_exceptions=True
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before_work", "during_finalization", "finished"])
async def test_manual_stop_timing_does_not_override_actual_result(monkeypatch, when):
    """Stop is a request, not a replacement result or retroactive cancellation."""
    monkeypatch.setenv(NO_CLEANUP_ENV, "1")
    registry = BackgroundTaskRegistry()
    group = registry.register_group("project-updates", max_running=1, max_retained=1)
    services = ServiceRegistry()
    plugin = Plugin()
    plugin.bind_services(services)
    plugin.bind_background_tasks(group)
    for name, method in plugin.provides_services.items():
        services.register(name, getattr(plugin, method), owner="fixture-provider")
    managed = SimpleNamespace(owner_name="owner")
    monkeypatch.setattr(update_job, "maafw_managed", lambda _: managed)
    entered, release = asyncio.Event(), asyncio.Event()

    async def completing_work(script_id, action):
        # Substitute a successful operation that can no longer be interrupted.
        entered.set()
        await release.wait()
        return MaaFWApiReply(message="done")

    work = AsyncMock(side_effect=completing_work)
    monkeypatch.setattr(update, "update_project", work)
    await plugin.on_enable()
    request = asyncio.create_task(
        services.get("maafw.update.v2.manual")({"script_id": SID, "action": "apply"})
    )
    try:
        if when == "before_work":
            # The real group's scheduled worker has not yet run.
            await asyncio.sleep(0)
            assert not entered.is_set()
        else:
            await asyncio.wait_for(entered.wait(), 3)
        job = update_job._jobs[SID]
        assert not job.cancel_event.is_set()
        stop = services.get("maafw.update.v2.manual_stop")
        payload = {"script_id": SID, "job_id": job.job_id}

        if when == "finished":
            release.set()
            assert (await asyncio.wait_for(request, 3))["ok"]
        else:
            assert await stop(payload) == {
                "ok": True,
                "job_id": job.job_id,
                "state": "stop_requested",
            }
            assert job.cancel_event.is_set()
            if when == "before_work":
                outcome = await asyncio.wait_for(request, 3)
                assert not outcome["ok"]
                assert outcome["detail"]["http_code"] == 500
                work.assert_not_awaited()
                assert not entered.is_set()
            else:
                assert not request.done()
                snapshot = await services.get("maafw.update.v2.manual_job")(
                    {"script_id": SID}
                )
                assert snapshot["data"]["state"] == "running"
                release.set()
                assert (await asyncio.wait_for(request, 3))["ok"]

        before = await services.get("maafw.update.v2.manual_job")({"script_id": SID})
        assert before["data"]["state"] == "finished"
        assert before["data"]["result"]["code"] == (
            500 if when == "before_work" else 200
        )
        assert await stop(payload) == {
            "ok": True,
            "job_id": job.job_id,
            "state": "finished",
        }
        assert job.cancel_event.is_set() == (when != "finished")
        assert (
            await services.get("maafw.update.v2.manual_job")({"script_id": SID})
            == before
        )
    finally:
        release.set()
        await registry.shutdown(timeout=5)
        await plugin.on_disable()
        await asyncio.gather(request, return_exceptions=True)
