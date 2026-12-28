import asyncio
from concurrent.futures import Future
from types import SimpleNamespace

import httpx
import pytest

pytest.importorskip("auto_mas_core", reason="区间读取器由 AUTO-MAS 宿主提供")

from maafw_project_update.core.project_update import transport, updater
from maafw_project_update.core.project_update.timing import StageTimer


@pytest.fixture
def range_delta():
    from maafw_project_update.core.project_update import range_delta

    return range_delta


@pytest.mark.parametrize(
    ("mirror_seconds", "switch"),
    [(189.7 / 0.15, False), (50.0, True), (None, False)],
)
def test_slow_github_compares_remaining_delta_with_mirror_full(
    range_delta, mirror_seconds, switch
):
    mirror = ("gh-proxy (Cloudflare)", "https://mirror.example/release.zip")
    sample = Future()
    logs = []
    guard = range_delta.RangeMirrorSpeedGuard(lambda: sample, logs.append)
    reader = SimpleNamespace(received=650_000, network_seconds=650_000 / 76_100)

    guard.observe(reader)
    assert logs == []  # The incremental transfer size is not known yet.

    guard.planned_total = 9_000_000
    reader.network_seconds = 9.0
    guard.observe(reader)
    assert len(logs) == 1
    assert guard.preferred_mirror is None

    sample.set_result((mirror, mirror_seconds) if mirror_seconds is not None else None)
    if switch:
        with pytest.raises(range_delta.HealSkip, match="下载全量包预计"):
            guard.observe(reader)
        assert guard.preferred_mirror == mirror
    else:
        guard.observe(reader)
        assert guard.preferred_mirror is None
        assert "继续下载增量" in logs[-1]


def test_unknown_directory_size_still_starts_a_bounded_probe(range_delta):
    sample = Future()
    guard = range_delta.RangeMirrorSpeedGuard(lambda: sample, lambda _: None)

    guard.observe(
        SimpleNamespace(received=8_500_000, network_seconds=guard.hard_limit + 1)
    )
    assert guard.preferred_mirror is None
    guard.close()
    assert sample.cancelled()


@pytest.mark.parametrize("mirror_seconds", [75.0, 900.0])
def test_slow_streaming_zip_directory_compares_a_lower_bound(
    range_delta, monkeypatch, tmp_path, mirror_seconds
):
    sample = Future()
    logs = []
    mirror = ("mirror", "https://mirror.example/release.zip")
    guard = range_delta.RangeMirrorSpeedGuard(lambda: sample, logs.append)

    def open_directory(reader):
        assert guard.phase == "读文件目录"
        assert guard.planned_total == 10_000_000
        # A chunk arrives repeatedly, so no individual read times out.
        reader.received, reader.network_seconds = 500_000, 20.0
        reader.on_chunk(reader)
        assert len(logs) == 1
        sample.set_result((mirror, mirror_seconds))
        reader.received, reader.network_seconds = 750_000, 30.0
        reader.on_chunk(reader)
        raise range_delta.zipfile.BadZipFile("test ends after directory read")

    def make_reader(*args, on_chunk, **kwargs):
        return SimpleNamespace(
            received=0, network_seconds=0.0, on_chunk=on_chunk, close=lambda: None
        )

    monkeypatch.setattr(range_delta, "RangeHTTPReader", make_reader)
    monkeypatch.setattr(range_delta, "_central_directory_bytes", lambda _: 10_000_000)
    monkeypatch.setattr(range_delta.zipfile, "ZipFile", open_directory)

    reason = "读取 GitHub ZIP 目录" if mirror_seconds == 75.0 else "test ends"
    with pytest.raises(range_delta.RangeDeltaUnavailable, match=reason):
        range_delta.open_range_delta(
            "https://github.com/example/example/releases/download/v2/project.zip",
            189_700_000,
            old_manifest={},
            old_payload_dir=tmp_path,
            lineage="test",
            target_version="v2",
            workdir=tmp_path,
            proxy=None,
            cancelled=lambda: False,
            send_log=logs.append,
            speed_guard=guard,
        )
    assert guard.preferred_mirror == (mirror if mirror_seconds == 75.0 else None)


@pytest.mark.asyncio
async def test_mirror_probe_measures_full_get_and_rejects_bad_samples(monkeypatch):
    mirrors = [
        ("slow", "https://slow.example/release.zip"),
        ("html", "https://html.example/release.zip"),
        ("wrong size", "https://wrong-size.example/release.zip"),
        ("fast", "https://fast.example/release.zip"),
    ]
    zip_prefix = b"PK\x03\x04" + bytes(8)
    requested = []

    async def serve(request):
        assert "range" not in request.headers
        requested.append(request.url.host)
        if request.url.host == "slow.example":
            await asyncio.sleep(0.05)
        if request.url.host == "html.example":
            return httpx.Response(200, content=b"<html>error!")
        if request.url.host == "wrong-size.example":
            return httpx.Response(
                200, headers={"Content-Length": "13"}, content=zip_prefix
            )
        return httpx.Response(200, content=zip_prefix)

    client = httpx.AsyncClient(transport=httpx.MockTransport(serve))
    monkeypatch.setattr(transport.httpx, "AsyncClient", lambda **_: client)
    estimated = await transport.probe_mirror_full_downloads(
        mirrors, package_size=len(zip_prefix), proxy=None
    )
    assert set(requested) == {httpx.URL(url).host for _, url in mirrors}
    assert estimated is not None
    assert estimated[0] == mirrors[-1]
    assert estimated[1] > 0


@pytest.mark.asyncio
async def test_mirror_probe_counts_connection_delay_only_once(monkeypatch):
    mirror = ("mirror", "https://mirror.example/release.zip")
    size = 1024**3
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(
        transport, "time", SimpleNamespace(perf_counter=lambda: clock.now)
    )

    class MirrorStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            clock.now += 0.1
            yield b"PK\x03\x04" + bytes(2 * 1024**2 - 4)
            clock.now += 0.1
            yield bytes(2 * 1024**2)

    async def serve(request):
        clock.now += 0.8
        return httpx.Response(
            200, headers={"Content-Length": str(size)}, stream=MirrorStream()
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(serve))
    monkeypatch.setattr(transport.httpx, "AsyncClient", lambda **_: client)
    estimated = await transport.probe_mirror_full_downloads(
        [mirror], package_size=size, proxy=None
    )
    assert estimated is not None
    assert estimated[0] == mirror
    assert estimated[1] == pytest.approx(52.0)


@pytest.mark.asyncio
async def test_range_fallback_tries_measured_mirror_first(
    range_delta, monkeypatch, tmp_path
):
    mirrors = [
        ("slow", "https://slow.example/release.zip"),
        ("fast", "https://fast.example/release.zip"),
    ]
    reader = SimpleNamespace(received=650_000, network_seconds=9.0, requests=6)
    closed = []
    loop = asyncio.get_running_loop()
    fetching = asyncio.Event()

    async def probe(alternates, *, package_size, proxy):
        assert alternates == mirrors
        assert package_size == 189_700_000
        # 此用例验证已打开的增量包会关闭。测速必须在开始取文件后才返回，
        # 否则首次 observe 就可能决定回退，此时还没有可关闭的增量包。
        await fetching.wait()
        return alternates[1], 40.0

    def open_range(*args, speed_guard, **kwargs):
        speed_guard.planned_total = 9_000_000
        speed_guard.observe(reader)
        return SimpleNamespace(
            speed_guard=speed_guard,
            reader=reader,
            fetch={"file"},
            fetch_bytes=8_350_000,
            fetch_expanded=9_000_000,
            planned_bytes=9_000_000,
            reuse=set(),
            transferred=reader.received,
            close=lambda: closed.append(True),
        )

    def fetch_range(delta, *args, **kwargs):
        loop.call_soon_threadsafe(fetching.set)
        delta.speed_guard._probe.result(timeout=3)
        try:
            delta.speed_guard.observe(reader)
        except range_delta.HealSkip as exc:
            raise updater.RangeDeltaUnavailable(str(exc)) from exc
        pytest.fail("the faster mirror should trigger the whole-package fallback")

    monkeypatch.setattr(updater, "probe_mirror_full_downloads", probe)
    monkeypatch.setattr(updater, "open_range_delta", open_range)
    monkeypatch.setattr(updater, "fetch_range_delta", fetch_range)
    monkeypatch.setattr(updater, "_check_disk_space", lambda *args, **kwargs: None)
    payload = SimpleNamespace(
        manifest=lambda: {},
        directory=lambda: tmp_path,
        lineage="test",
    )
    candidate = SimpleNamespace(size=189_700_000, sha256="a" * 64)
    logs = []
    outcome = await updater._range_delta_package(
        "https://github.com/example/example/releases/download/v2/project.zip",
        candidate,
        payload,
        tmp_path / "range",
        target_version="v2",
        proxy=None,
        send_log=logs.append,
        progress=None,
        operation_id="test",
        timer=StageTimer(),
        cancelled=lambda: False,
        alternates=mirrors,
    )

    assert outcome is None
    assert mirrors[0][0] == "fast"
    assert closed == [True]
    assert "按测速结果切换到镜像全量下载" in logs[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("rid, reuse", [("111", True), ("222", False), (None, False)])
async def test_prefetch_needs_the_same_release_asset(tmp_path, monkeypatch, rid, reuse):
    url = "https://github.com/example/test/releases/download/v1/project.zip"
    original = updater.MaaFWProjectUpdateCandidate(
        "github", "v1", url, artifact_id="111", size=3
    )
    candidate = updater.MaaFWProjectUpdateCandidate(
        "github", "v1", url, artifact_id=rid, size=3
    )
    archive = tmp_path / "old.zip"
    archive.write_bytes(b"old")
    observed = []

    async def download(**kwargs):
        observed.append(kwargs["prefetched_path"])
        raise OSError("download boundary")

    monkeypatch.setattr(updater, "download_resumable", download)
    monkeypatch.setattr(
        updater, "default_operation_root", lambda: tmp_path / "operations"
    )
    with pytest.raises(updater.MaaFWProjectUpdateError, match="download boundary"):
        await updater.apply_maafw_project_update(
            tmp_path,
            candidate,
            payload=SimpleNamespace(
                by="account", staging_root=tmp_path, lineage="example"
            ),
            download_paths={original.prefetch_key: str(archive), url: str(archive)},
        )
    assert observed == [archive if reuse else None]
