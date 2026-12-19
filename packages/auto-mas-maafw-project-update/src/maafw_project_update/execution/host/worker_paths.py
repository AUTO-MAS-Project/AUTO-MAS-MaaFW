"""worker 子进程的导入路径（插件包新写）。

宿主时代 worker 靠 ``PYTHONPATH`` 里的宿主源码根导入 ``app.task.MaaFW.tools.core``。拆成插件包后，
worker 只需要本包（``maafw_project_update.execution.core``）和公共库，Agent 环境代码来自
``maafw_project_update.environment.core``。它们装在哪由安装方式决定（本地源码布局下各在自己的 ``src``，发行包布局下都在
``plugins/pypi/site-packages``），所以按各包的位置现算父目录，去重后交给 worker。

运行池隔离 venv 里只有 ``BASE_RUNTIME_PACKAGES``，不安装这两个包；``PYTHONPATH`` 里的
binding 目录仍排在最前（``host.environment.build_runner_environment``）。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

WORKER_PACKAGES = ("maafw_project_update", "maafw_interface")


def _package_parent(name: str) -> Path | None:
    module = sys.modules.get(name)
    package_file = getattr(module, "__file__", None) if module is not None else None
    if not package_file:
        spec = importlib.util.find_spec(name)
        package_file = spec.origin if spec is not None else None
    if not package_file:
        return None
    return Path(package_file).resolve().parent.parent


def worker_import_paths() -> list[Path]:
    """返回 worker 所需各包的父目录，按导入顺序去重。"""

    paths: list[Path] = []

    for name in WORKER_PACKAGES:
        path = _package_parent(name)
        if path is not None and path not in paths:
            paths.append(path)
    return paths
