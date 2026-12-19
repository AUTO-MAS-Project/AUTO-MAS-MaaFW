"""独立执行进程只加载计划和运行库。"""

import subprocess
import sys

from maafw_project_update.execution.host.worker_paths import worker_import_paths


def test_worker_imports_without_host_or_service_plugin():
    # 用生产代码计算导入目录。即使各 wheel 共用 site-packages，也不允许加载宿主和插件。
    code = """
import sys
sys.path[:0] = sys.argv[1:]
for module in ("app", "auto_mas_core", "maafw_project_update.plugin", "maafw_project_update.environment.host"):
    sys.modules[module] = None
from maafw_project_update.execution.core.runner import runner
from maafw_project_update.environment.core.agent_env import prepare_agent_envs
assert callable(prepare_agent_envs)
"""
    subprocess.run(
        [sys.executable, "-I", "-B", "-c", code, *map(str, worker_import_paths())],
        check=True,
        timeout=30,
    )
