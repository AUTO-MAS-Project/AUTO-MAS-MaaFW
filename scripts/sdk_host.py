"""按插件模板核对产物声明，并从官方 SDK 标签固定本批次验收宿主。"""

import os
import re
import subprocess
import tomllib
from email.parser import BytesParser
from pathlib import Path
from zipfile import ZipFile

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import Version

PLUGIN = "auto-mas-maafw-project-update"
LIBRARY = "auto-mas-maafw-interface"
REPO = "https://github.com/AUTO-MAS-Project/AUTO-MAS.git"
PREFIX = "refs/tags/sdk/v"


def sdk_constraint(dependencies: list[str]) -> SpecifierSet:
    """接受精确版本或有上下界的兼容区间。"""
    core = [
        r
        for r in map(Requirement, dependencies)
        if canonicalize_name(r.name) == "auto-mas-core"
    ]
    if len(core) != 1 or core[0].url or core[0].marker or core[0].extras:
        raise ValueError("须声明唯一、无条件的 auto-mas-core 依赖")
    spec = core[0].specifier
    operators = {item.operator for item in spec}
    if len(spec) == 1 and operators == {"=="} and "*" not in str(spec):
        return spec
    if len(spec) == 2 and operators == {">=", "<"}:
        return spec
    raise ValueError("须声明精确版本或有上下界的 SDK 兼容区间")


def batch_sdk(dist: Path, project: Path) -> SpecifierSet:
    """公共库不依赖 SDK，单发公共库时使用同仓配套插件的声明。"""
    declared = sdk_constraint(
        tomllib.loads(project.read_text("utf-8"))["project"]["dependencies"]
    )
    seen = set()
    for wheel in dist.rglob("*.whl"):
        with ZipFile(wheel) as archive:
            [path] = [
                p for p in archive.namelist() if p.endswith(".dist-info/METADATA")
            ]
            fields = BytesParser().parsebytes(archive.read(path), headersonly=True)
        name = canonicalize_name(fields["Name"])
        dependencies = fields.get_all("Requires-Dist", [])
        if name not in (PLUGIN, LIBRARY) or name in seen:
            raise ValueError(f"非预期或重复的发行包 {name}")
        seen.add(name)
        if name == PLUGIN and sdk_constraint(dependencies) != declared:
            raise ValueError("wheel 与 pyproject.toml 的 SDK 声明不一致")
        if name == LIBRARY and any(
            canonicalize_name(Requirement(d).name) == "auto-mas-core"
            for d in dependencies
        ):
            raise ValueError("公共库不应依赖 auto-mas-core")
    if not seen:
        raise ValueError("缺少待验收的 wheel")
    return declared


def resolve_host(spec: SpecifierSet, refs: str) -> tuple[str, str]:
    """匹配 PEP 440 版本，禁止无标签回退及同版本多提交。"""
    commits: dict[Version, str] = {}
    for line in refs.splitlines():
        sha, ref = line.split()
        if not ref.startswith(PREFIX) or not re.fullmatch("[0-9a-f]{40}", sha):
            raise ValueError("官方 SDK 标签或提交无效")
        version = Version(ref.removeprefix(PREFIX))
        if not spec.contains(version, prereleases=True):
            continue
        if commits.setdefault(version, sha) != sha:
            raise ValueError(f"SDK {version} 没有唯一的宿主提交")
    if not commits:
        raise ValueError(f"未找到唯一的 SDK {spec} 宿主提交")
    latest = max(commits)
    return str(latest), commits[latest]


if __name__ == "__main__":
    spec = batch_sdk(Path("dist"), Path("packages") / PLUGIN / "pyproject.toml")
    refs = subprocess.check_output(
        ["git", "ls-remote", "--tags", "--refs", REPO, PREFIX + "*"], text=True
    )
    sdk, sha = resolve_host(spec, refs)
    print(f"SDK {sdk} -> {sha}")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        print(f"sha={sha}", file=output)
        print(f"sdk={sdk}", file=output)
        print(f"spec={spec}", file=output)
