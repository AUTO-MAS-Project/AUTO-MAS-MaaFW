"""项目自带解释器里没有 ``maafw-*.dist-info`` 的 binding 也要按原生库版本钉回。

MAA_bbb 的用户副本：自带解释器里只有 ``maa/``（``maa/bin`` 是 5.14.3），没有 maafw 的安装
记录；项目原生库 ``runtimes/win-x64`` 经 Mirror 酱增量包升到 6.0.0。按「没装」放过就不钉回，
agent 与 runner 协议 8 对 9，每次运行都「Agent 进程已退出」。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from maafw_project_update.environment.core.agent_env import env as agent_env


def _native(directory: Path, version: str) -> None:
    """合成原生库：版本串按 MaaFramework 内嵌的 ``v<版本>`` 形式写进 DLL 字节。"""

    directory.mkdir(parents=True, exist_ok=True)
    (directory / "MaaFramework.dll").write_bytes(
        b"\0MaaFramework v" + version.encode() + b"\0"
    )
    (directory / "MaaAgentServer.dll").write_bytes(b"\0")


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in ("MAAFW_BINARY_PATH", "AUTO_MAS_MAAFW_NATIVE_DIR"):
        monkeypatch.delenv(key, raising=False)
    root = tmp_path / "proj"
    site = root / "python" / "Lib" / "site-packages"
    _native(site / "maa" / "bin", "5.14.3")
    (site / "maa" / "__init__.py").write_text("", encoding="utf-8")
    _native(root / "runtimes" / "win-x64", "6.0.0")
    (root / "python" / "python.exe").write_bytes(b"")
    monkeypatch.setattr(agent_env, "_is_embedded_copy", lambda _path: True)
    return root


def test_binding_without_dist_info_is_repinned(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = project / "python" / "Lib" / "site-packages"
    installs: list[list[str]] = []

    def fake_pip(_python: str, packages: list[str], **_kwargs: object):
        installs.append(packages)
        (site / "maafw-6.0.0.dist-info").mkdir()
        return True, ""

    monkeypatch.setattr(agent_env, "_pip_install", fake_pip)

    assert agent_env._repin_project_python_binding(
        str(project / "python" / "python.exe"), project, {}, lambda _message: None
    )
    assert installs == [["maafw==6.0.0"]]


def test_install_missing_still_installs_when_maa_bin_matches_native(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """补装路径（健康检查报缺模块）照旧按「没装」补装：maa/ 在但导不进来，同版本也要重装。"""

    _native(project / "runtimes" / "win-x64", "5.14.3")
    site = project / "python" / "Lib" / "site-packages"
    installs: list[list[str]] = []

    def fake_pip(_python: str, packages: list[str], **_kwargs: object):
        installs.append(packages)
        (site / "maafw-5.14.3.dist-info").mkdir()
        return True, ""

    monkeypatch.setattr(agent_env, "_pip_install", fake_pip)

    assert agent_env._repin_project_python_binding(
        str(project / "python" / "python.exe"),
        project,
        {},
        lambda _message: None,
        install_missing=True,
    )
    assert installs == [["maafw==5.14.3"]]


def test_binding_without_dist_info_matching_native_is_left_alone(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _native(project / "runtimes" / "win-x64", "5.14.3")
    installs: list[list[str]] = []
    monkeypatch.setattr(
        agent_env,
        "_pip_install",
        lambda _python, packages, **_kwargs: installs.append(packages) or (True, ""),
    )

    assert not agent_env._repin_project_python_binding(
        str(project / "python" / "python.exe"), project, {}, lambda _message: None
    )
    assert installs == []
