"""运行环境插件与独立 worker 共享 v1 接口，旧版 worker 仍能启动。"""

import asyncio
import subprocess
import sys

from maafw_agent_env.core import worker_api as legacy_api
from maafw_agent_env.host.services import AgentEnvServices
from maafw_interface.agent_runtime import worker_api
from maafw_runner.host.agent_env_client import worker_api_supported
from maafw_runner.host.worker_paths import worker_import_paths


def test_agent_service_and_legacy_worker_agree_on_v1():
    version = asyncio.run(AgentEnvServices().version({}))
    assert version["ok"]
    assert 1 in version["worker_api"]
    assert worker_api_supported(version)
    assert not worker_api_supported({"worker_api": []})
    assert legacy_api.WORKER_API_VERSION == 1
    for name in legacy_api.__all__:
        assert getattr(legacy_api, name) is getattr(worker_api, name)


def test_worker_imports_without_host_or_service_plugin():
    # 用生产代码计算导入目录。即使各 wheel 共用 site-packages，也不允许加载宿主和插件。
    code = """
import sys
sys.path[:0] = sys.argv[1:]
for module in ("app", "auto_mas_core", "maafw_agent_env", "maafw_project_update"):
    sys.modules[module] = None
from maafw_runner.core.runner import runner
from maafw_interface.agent_runtime.worker_api import prepare_agent_envs
assert callable(prepare_agent_envs)
"""
    subprocess.run(
        [sys.executable, "-I", "-B", "-c", code, *map(str, worker_import_paths())],
        check=True,
        timeout=30,
    )
