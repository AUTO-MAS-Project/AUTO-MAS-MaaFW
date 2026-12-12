"""Agent 环境插件和 worker 共用的纯 Python 运行库，不依赖宿主或插件。

宿主侧只需读取版本号，避免在插件登记时就加载运行池和环境安装器。
"""

WORKER_API_VERSION = 1
WORKER_API_VERSIONS = (WORKER_API_VERSION,)
