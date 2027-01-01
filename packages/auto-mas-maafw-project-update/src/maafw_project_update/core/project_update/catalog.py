# SPDX-License-Identifier: AGPL-3.0-or-later
"""Download a supported MFW project for the normal directory-import flow."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from maafw_interface.interface.loader import load_interface_model
from packaging.version import Version

from .apply import _find_package_root, _safe_extract_zip
from .transport import download_resumable

PROJECTS = {
    "maasp": ("ArsvineZhu/MaaSilverPalace", "MaaSilverPalace"),
}


async def download_project(
    catalog_id: str,
    parent: Path,
    *,
    proxy_url: str | None,
    progress: Callable[[str, float | None], None],
) -> Path:
    repo, name = PROJECTS[catalog_id]
    parent = parent.resolve(strict=True)
    proxy = httpx.Proxy(proxy_url) if proxy_url else None
    progress("downloading", 0)
    async with httpx.AsyncClient(
        proxy=proxy, follow_redirects=True, timeout=30
    ) as client:
        response = await client.get(
            f"https://api.github.com/repos/{repo}/releases/latest",
            headers={"Accept": "application/vnd.github+json"},
        )
        response.raise_for_status()
        release = response.json()

    tag = release["tag_name"]
    version = Version(tag.removeprefix("v"))
    if release["draft"] or release["prerelease"] or version.is_prerelease:
        raise ValueError("The latest release is not a stable version")
    target = parent / f"{name}-{version}"
    if target.exists():
        raise FileExistsError(f"Import the existing project directory: {target}")
    filename = f"{name}-win-x86_64-{tag}.zip"
    asset = next((item for item in release["assets"] if item["name"] == filename), None)
    if asset is None:
        raise ValueError(f"Release does not contain the full package: {filename}")

    def report(stage: str, done: int, total: int | None) -> None:
        progress(stage, min(100.0, 100.0 * done / total) if total else None)

    package = await download_resumable(
        source="github_release",
        version=tag,
        download_url=asset["browser_download_url"],
        expected_sha256=asset.get("digest"),
        expected_size=asset["size"],
        proxy=proxy,
        progress=lambda data: report(
            "downloading", data["downloaded_bytes"], data.get("total_bytes")
        ),
    )

    def extract() -> Path:
        with TemporaryDirectory(dir=parent) as directory:
            unpacked = Path(directory) / "package"
            unpacked.mkdir()
            _safe_extract_zip(
                package.path,
                unpacked,
                progress=lambda data: report(
                    "extracting", data["extractedFiles"], data.get("extractTotalFiles")
                ),
            )
            root = _find_package_root(unpacked)
            model = load_interface_model(root)
            if model.name != name or Version(model.version) != version:
                raise ValueError(
                    "Downloaded project identity or version does not match the release"
                )
            root.rename(target)
        return target

    return await asyncio.to_thread(extract)
