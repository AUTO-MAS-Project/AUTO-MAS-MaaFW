# AUTO-MAS-MaaFW

MaaFW、M9A 和 MSS 共用两个发行包。MaaEnd 只使用公共库，通过自身的 MXU 执行任务。

| 发行包 | 职责 |
| --- | --- |
| [auto-mas-maafw-interface](packages/auto-mas-maafw-interface/README.md) | 解析项目、生成计划、识别原生库，提供独立 Worker 所需的运行库和专项复用模块 |
| [auto-mas-maafw-project-update](packages/auto-mas-maafw-project-update/README.md) | 宿主插件，维护项目、环境、执行预约和作业 |

## 执行边界

专项向宿主声明所需的服务。宿主按账号派发任务和管理设备订阅，专项负责设备操作、任务编排、历史及可选回放。基础服务只接收计划和连接参数，每次通过属主服务读取或写回配置。独立 Worker 不加载宿主或 SDK。

[候选版本与验证范围](docs/sdk-compatibility.md) 记录本轮组合。`docs` 中带旧版本号的文档保留为历史记录。

## 本地构建

需要 Python 3.12。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install build twine
.\.venv\Scripts\python.exe scripts\build_all.py          # 两个包的 wheel 和 sdist 都打到 dist\
.\.venv\Scripts\python.exe -m twine check --strict dist\*
```

校验服务时先在配套宿主运行 `python scripts/plugin_contracts.py generate <基础服务包目录>`，再在本仓运行 `python scripts/contract_compat.py --self`。运行 `python -m pytest` 前请按[公共库开发说明](packages/auto-mas-maafw-interface/README.md)准备真实项目和历史快照。

## 发布

CI 构建两个包并校验 wheel 内容及独立导入。发布流程按包选取候选，使用 `pypi-interface`、`pypi-project-update` 两个发布环境。上传要求 `PUBLISH_ENABLED` 为 `true`，详见 [publish.yml](.github/workflows/publish.yml)。

## 许可

AGPL-3.0-or-later，见 [LICENSE](LICENSE)。
