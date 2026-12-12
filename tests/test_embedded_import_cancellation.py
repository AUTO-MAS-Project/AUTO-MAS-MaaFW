"""终止导入不得在实际写回完成前释放项目和配置锁。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from maafw_project_update.api import embedded


@pytest.mark.asyncio
async def test_import_finishes_write_before_cancellation(monkeypatch, tmp_path):
    order = []
    writing = asyncio.Event()
    finish = asyncio.Event()
    owner = SimpleNamespace(owner_name="demo", Info=SimpleNamespace(Name="demo"))

    async def write(*args, **kwargs):
        writing.set()
        await finish.wait()
        order.append("write")

    monkeypatch.setattr(embedded, "embedded_project_dir", lambda _: tmp_path)
    monkeypatch.setattr(
        embedded, "try_reserve_project_path", AsyncMock(return_value="reserved")
    )
    monkeypatch.setattr(embedded, "maafw_managed", lambda _: owner)
    monkeypatch.setattr(
        embedded.owners, "lock_managed", AsyncMock(return_value="locked")
    )
    monkeypatch.setattr(embedded, "follow_source_switch_on", lambda _: False)
    monkeypatch.setattr(embedded, "import_channel", lambda *_: "stable")
    monkeypatch.setattr(embedded, "resolve_update_proxy_url", lambda _: "")
    monkeypatch.setattr(
        embedded,
        "import_embedded_project",
        lambda *args, **kwargs: {"report": {}, "sourceVersion": "1", "importedAt": ""},
    )
    monkeypatch.setattr(embedded.owners, "write_or_raise", write)
    monkeypatch.setattr(
        embedded.owners,
        "unlock_managed",
        AsyncMock(side_effect=lambda *_: order.append("unlock")),
    )
    monkeypatch.setattr(embedded, "effective_channel", lambda *_: "stable")
    monkeypatch.setattr(embedded, "_propagate_view_to_group", AsyncMock())
    monkeypatch.setattr(
        embedded,
        "release_project_path",
        AsyncMock(side_effect=lambda _: order.append("release")),
    )

    task = asyncio.create_task(embedded._embed_from_source("demo", str(tmp_path)))
    try:
        await asyncio.wait_for(writing.wait(), 2)
        for _ in range(2):
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            assert not order
    finally:
        finish.set()
        await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()
    assert order == ["write", "unlock", "release"]
