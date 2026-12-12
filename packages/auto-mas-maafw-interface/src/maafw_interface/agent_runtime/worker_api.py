"""worker 子进程用的 agent 环境门面（``WORKER_API_VERSION = 1``）。

worker（``python -m maafw_runner.core.runner.worker``）在独立解释器中运行。
它和 Agent 环境插件共用此模块，启动 agent 时不需要加载任何服务插件。

规则：

- ``WORKER_API_VERSION`` 不变时只增不改；要破坏性改动另开 ``worker_api_v2``，旧的至少再留一个次版本。
- ``WORKER_API_VERSIONS`` 是本发行包支持的门面版本，``version`` 操作和借环境结果的 ``worker_api``
  原样回报，runner 起 worker 前核对自己用的那一版在不在。
- 本模块在 worker 里导入：只许导入 worker 本来就导入的那几个模块，不碰宿主与 SDK。
"""

from __future__ import annotations

from . import WORKER_API_VERSION, WORKER_API_VERSIONS
from .agent_env import (
    prepare_agent_envs,
    project_python_agent_binary_path,
    write_agent_compat_shims,
)
from .agent_env.env import AGENT_PROGRAM_MISSING_HINT
from .agent_env.pip_constraint import (
    AGENT_PIP_CONSTRAINT_DIR_ENV,
    agent_maafw_pip_constraint,
    apply_agent_pip_constraint,
    write_agent_pip_constraint,
)

__all__ = [
    "AGENT_PIP_CONSTRAINT_DIR_ENV",
    "AGENT_PROGRAM_MISSING_HINT",
    "WORKER_API_VERSION",
    "WORKER_API_VERSIONS",
    "agent_maafw_pip_constraint",
    "apply_agent_pip_constraint",
    "prepare_agent_envs",
    "project_python_agent_binary_path",
    "write_agent_compat_shims",
    "write_agent_pip_constraint",
]
