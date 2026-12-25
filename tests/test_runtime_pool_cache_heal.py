"""uv 缓存里混进写坏的文件时，运行池自检失败后要能自己修好；离线兜底要按索引找缓存。

uv 把缓存硬链接进环境，环境里写坏的文件在缓存里也是坏的，重建只会把它再装回来。真 uv 0.12.3
实测：``--reinstall`` / ``--refresh`` 对直连阿里云、PyPI 都无效，``--no-cache`` 重装能修好环境，缓存要
另外按包名清。后端由 Runtime 的 ``uv run`` 拉起，它一直持有缓存锁，清缓存不带 ``--force`` 会等到超时。
这里用假 uv 复现「装的是缓存里那份」「缓存按索引分目录」「缓存锁一直被占」这三点。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from maafw_project_update.environment.core.agent_env import env as agent_env
from maafw_project_update.environment.core.runtime_pool import installer

GOOD = "VALUE = 1\n"
BROKEN = "broken((("
RELAY = "http://127.0.0.1:41877/simple/"
MIRROR = "https://mirrors.aliyun.com/pypi/simple/"
INDEX_ENV = (
    "AUTO_MAS_UV_INDEX_URL",
    "AUTO_MAS_MIRROR_PACKAGE_INDEX",
    "AUTO_MAS_UV_CACHE_DIR",
    "UV_INDEX_URL",
    "UV_DEFAULT_INDEX",
    "PIP_INDEX_URL",
)


class FakeUv:
    """只认 ``cache clean`` 与 ``pip install``，环境里的 ``demo.py`` 一律来自缓存。"""

    def __init__(self, executable: Path) -> None:
        self.executable = str(executable)
        self.cache: dict[str | None, str] = {}
        self.upstream = GOOD
        self.online = True
        self.downloads = 0
        self.commands: list[list[str]] = []

    def installs(self) -> list[list[str]]:
        return [item for item in self.commands if item[1:3] == ["pip", "install"]]

    def cleans(self) -> list[list[str]]:
        return [item for item in self.commands if item[1:3] == ["cache", "clean"]]

    def run(
        self, command: list[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        if command[0] != self.executable:
            return subprocess.run(command, capture_output=True, text=True, **kwargs)
        self.commands.append(command)
        if command[1:3] == ["cache", "clean"]:
            if "--force" not in command:
                return subprocess.CompletedProcess(command, 2, "", "waiting for lock")
            if "demo" in command:
                self.cache.clear()
            return subprocess.CompletedProcess(command, 0, "", "")
        index = (
            command[command.index("--index-url") + 1]
            if "--index-url" in command
            else None
        )
        cache = {} if "--no-cache" in command else self.cache
        if index not in cache:
            if "--offline" in command or not self.online:
                return subprocess.CompletedProcess(command, 1, "", f"no {index}")
            cache[index] = self.upstream
            self.downloads += 1
        python = Path(command[command.index("--python") + 1])
        target = python.parent.parent / "Lib" / "site-packages" / "demo.py"
        if not target.exists() or "--reinstall" in command:
            target.write_text(cache[index], encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")


@pytest.fixture
def uv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeUv:
    for key in INDEX_ENV:
        monkeypatch.delenv(key, raising=False)
    executable = tmp_path / "uv.exe"
    executable.write_bytes(b"")
    monkeypatch.setenv("AUTO_MAS_UV_EXE", str(executable))
    fake = FakeUv(executable.resolve())
    monkeypatch.setattr(installer, "_run_subprocess", fake.run)
    monkeypatch.setattr(installer, "_uv_version", lambda _uv: "0.0.0")
    monkeypatch.setattr(
        installer, "_resolved_requirements_with_uv", lambda *_a, **_k: ["demo==1.0"]
    )
    monkeypatch.setattr(installer, "_BASE_IMPORT_CHECK", "import demo")
    return fake


def _build(tmp_path: Path, name: str) -> tuple[dict[str, Any], Path]:
    environment = tmp_path / "pool" / ".staging" / name / "environment"
    result = installer.install_python_runtime(
        environment, ["demo"], {}, cwd=tmp_path, bootstrap_python=sys.executable
    )
    return result, environment / "Lib" / "site-packages" / "demo.py"


def test_broken_cache_is_healed_once_and_stays_healed(
    tmp_path: Path, uv: FakeUv, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AUTO_MAS_MIRROR_PACKAGE_INDEX", RELAY)
    uv.cache[RELAY] = BROKEN

    result, installed = _build(tmp_path, "first")

    assert installed.read_text(encoding="utf-8") == GOOD
    assert result["index"]["source"] == RELAY
    assert len(uv.cleans()) == 1
    # 只清装进来的包：缓存目录可能是 Runtime 注入的，整个清掉会连累主项目
    assert uv.cleans()[0][-1] == "demo"
    assert uv.downloads == 1

    # 坏的那份已经清掉，下一次重建重新下载进缓存，再往后就不用下了
    for name, downloads in (("second", 2), ("third", 2)):
        _, rebuilt = _build(tmp_path, name)
        assert rebuilt.read_text(encoding="utf-8") == GOOD
        assert uv.downloads == downloads
    assert len(uv.cleans()) == 1


def test_cache_is_kept_when_reinstall_does_not_help(tmp_path: Path, uv: FakeUv) -> None:
    """重装也修不好说明不是缓存的问题，别清掉其它环境共用的缓存。"""

    uv.upstream = BROKEN

    with pytest.raises(RuntimeError, match="import 不成功"):
        _build(tmp_path, "first")

    assert uv.cleans() == []
    assert len(uv.installs()) == 2


def test_cache_is_kept_when_reinstall_cannot_download(
    tmp_path: Path, uv: FakeUv
) -> None:
    """没网、``UV_OFFLINE=1`` 都会走到这里：下不下来就不能清，清掉再也装不回来。"""

    uv.cache[None] = BROKEN
    uv.online = False

    with pytest.raises(RuntimeError, match="import 不成功"):
        _build(tmp_path, "first")

    assert uv.cleans() == []
    assert uv.cache == {None: BROKEN}


def test_healed_environment_survives_a_failed_cache_clean(
    tmp_path: Path, uv: FakeUv, monkeypatch: pytest.MonkeyPatch
) -> None:
    uv.cache[None] = BROKEN

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if command[1:3] == ["cache", "clean"]:
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        return uv.run(command, **kwargs)

    monkeypatch.setattr(installer, "_run_subprocess", run)
    _, installed = _build(tmp_path, "first")

    assert installed.read_text(encoding="utf-8") == GOOD


def test_offline_install_never_clears_the_cache(
    tmp_path: Path, uv: FakeUv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """离线清掉缓存就再也装不回来，只能照旧报错。"""

    monkeypatch.setenv("AUTO_MAS_MIRROR_PACKAGE_INDEX", "")
    uv.cache[None] = BROKEN

    with pytest.raises(RuntimeError, match="import 不成功"):
        _build(tmp_path, "first")

    assert uv.cleans() == []


def test_cache_is_never_cleared_without_package_names(
    tmp_path: Path, uv: FakeUv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``uv cache clean`` 不带包名会清掉整个缓存。"""

    uv.cache[None] = BROKEN
    monkeypatch.setattr(
        installer, "_resolved_requirements_with_uv", lambda *_a, **_k: []
    )

    with pytest.raises(RuntimeError, match="import 不成功"):
        _build(tmp_path, "first")

    assert uv.cleans() == []


def test_extra_packages_heal_the_published_base(tmp_path: Path, uv: FakeUv) -> None:
    _, installed = _build(tmp_path, "first")
    installed.write_text(BROKEN, encoding="utf-8")
    uv.cache[None] = BROKEN

    result = installer.install_extra_packages(
        installed.parents[2] / "Scripts" / "python.exe",
        ["extra"],
        pool_root=tmp_path / "pool",
        installed=["demo==1.0"],
        cwd=tmp_path,
        bootstrap_python=sys.executable,
    )

    assert installed.read_text(encoding="utf-8") == GOOD
    assert result["extraPackages"] == ["extra"]
    # 已装的包钉死原版本重装，不趁机升级
    assert "demo==1.0" in uv.installs()[-1]
    assert "--upgrade" not in uv.installs()[-1]


def test_offline_fallback_looks_up_each_index(
    tmp_path: Path, uv: FakeUv, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AUTO_MAS_MIRROR_PACKAGE_INDEX", f"{MIRROR};{RELAY}")
    _, installed = _build(tmp_path, "first")
    uv.cache = {RELAY: GOOD}
    uv.online = False

    def offline_only(command: list[str], **kwargs: Any):
        if command[1:3] == ["pip", "install"] and "--offline" not in command:
            return subprocess.CompletedProcess(command, 1, "", "network down")
        return uv.run(command, **kwargs)

    monkeypatch.setattr(installer, "_run_subprocess", offline_only)
    result, rebuilt = _build(tmp_path, "second")

    assert rebuilt.read_text(encoding="utf-8") == GOOD
    assert result["index"] == {
        "source": RELAY,
        "attempt": 2,
        "offline": True,
        "fallback": "cache",
    }


def test_offline_fallback_still_tries_the_default_index_last(
    tmp_path: Path, uv: FakeUv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """升级前不带索引装过的缓存在默认索引（PyPI）名下，照旧要找得到。"""

    monkeypatch.setenv("AUTO_MAS_MIRROR_PACKAGE_INDEX", RELAY)
    uv.cache[None] = GOOD
    uv.online = False

    result, _ = _build(tmp_path, "first")

    assert result["index"]["source"] is None
    assert result["index"]["fallback"] == "cache"


def test_online_error_survives_when_no_index_is_cached(
    tmp_path: Path, uv: FakeUv, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AUTO_MAS_MIRROR_PACKAGE_INDEX", f"{MIRROR};{RELAY}")
    uv.online = False

    with pytest.raises(installer.MaaFWRuntimeSourceRotationError) as caught:
        _build(tmp_path, "first")

    assert [source for source, _code, _detail in caught.value.attempts] == [
        MIRROR,
        RELAY,
    ]


@pytest.mark.parametrize(
    ("index", "trusted"),
    [
        (RELAY, ["--trusted-host", "127.0.0.1"]),
        (MIRROR, []),
        ("http://mirror.lan/simple/", []),
    ],
)
def test_pip_trusts_only_the_loopback_index(
    index: str,
    trusted: list[str],
    uv: FakeUv,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """pip 不缓存纯 HTTP 应答，标成可信主机后才会缓存中继给的包。"""

    monkeypatch.setenv("AUTO_MAS_MIRROR_PACKAGE_INDEX", index)
    commands: list[list[str]] = []

    def run(command: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        if command[1:3] == ["-m", "pip"]:
            return subprocess.CompletedProcess(command, 1, "", "No module named pip")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(agent_env.subprocess, "run", run)
    installed, _ = agent_env._pip_install(
        "python.exe", ["demo"], cwd=None, env={}, log=lambda _message: None
    )

    assert installed
    pip_command, uv_command = commands
    position = pip_command.index("--quiet") + 1
    assert pip_command[position:] == [*trusted, "--index-url", index, "demo"]
    # uv 把同名参数当成「允许不安全主机」，不能带过去
    assert "--trusted-host" not in uv_command
