"""同一发布按界面程序分包时，按导入来源的界面程序选包。"""

import pytest
from maafw_project_update.core.project_update.updater import (
    _select_github_release_asset,
)

# MRA v3.2.7 的 Windows x64 发行包
ASSETS = [f"MRA-win-x86_64-{shell}-v3.2.7.zip" for shell in ("MFAA", "MXU", "PiCLI")]


def _select(hint):
    release = {
        "assets": [
            {"name": name, "browser_download_url": f"https://example.invalid/{name}"}
            for name in ASSETS
        ]
    }
    return _select_github_release_asset(
        release,
        r"\.zip$",
        project_name="MRA",
        project_shell_hint=hint,
        prefer_windows_x64=True,
    )


@pytest.mark.parametrize(
    ("hint", "expected"),
    [("MFAAvalonia", ASSETS[0]), ("MXU", ASSETS[1]), ("MaaPiCli", ASSETS[2])],
)
def test_select_package_by_imported_shell(hint, expected):
    url, reason = _select(hint)
    assert (url, reason) == (f"https://example.invalid/{expected}", "")


def test_unknown_shell_is_not_guessed():
    url, reason = _select("")
    assert url is None
    assert "ambiguous" in reason


@pytest.mark.parametrize(
    "setup",
    [
        "MaaSilverPalace-win-x86_64-1.1.2-online.zip",
        "MaaSilverPalace-Setup-win-x86_64-1.1.3.zip",
    ],
)
def test_select_portable_mfw_package_instead_of_installer(setup):
    full = "MaaSilverPalace-win-x86_64-1.1.3.zip"
    names = [setup, full, "MaaSilverPalace-linux-x86_64-1.1.3.zip"]
    release = {
        "assets": [
            {"name": name, "browser_download_url": f"https://example.invalid/{name}"}
            for name in names
        ]
    }
    assert _select_github_release_asset(
        release, r"\.zip$", project_name="MaaSilverPalace", prefer_windows_x64=True
    ) == (f"https://example.invalid/{full}", "")
