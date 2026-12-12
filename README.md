# AUTO-MAS-MaaFW

AUTO-MAS 的 MFW 积木仓库：把宿主里的通用 MaaFramework 引擎（原 `app/task/MaaFW`）拆成五个可以单独发版的 Python 包（两块是普通库，三块是 AUTO-MAS 插件），外加一个三个专项共用的库。通用 MFW、M9A、MSS 三个专项插件（各自的仓库 `AUTO-MAS-MaaFW-Adapter`、`AUTO-MAS-M9A-Adapter`、`AUTO-MAS-MSS-Adapter`）在它们之上运行。

当前预发布版沿用 0.3 系列的[服务契约](docs/service-contract-0.3.md)连接专项与三个服务插件。当前源码依赖宿主的配置集合信号、显式设备句柄和后台任务组。联调前请核对各包 `pyproject.toml` 中的 SDK 版本。早期版本的已知问题见 [0.3.0](docs/known-issues-0.3.0.md)、[0.2.0](docs/known-issues-0.2.0.md) 和 [0.1.0](docs/known-issues-0.1.0.md)。

## 验证范围

本轮仅适配现有开发 SDK `5.10.0b2.dev2`。依赖 Core 的四个共享包和三个专项使用独立的 `1.0.0a1` 预发布版本。两个独立库沿用 0.3 系列。旧 SDK 保留 0.x 维护线。发布前请核对[候选范围与发行验收](docs/sdk-compatibility.md)。

## 六个包

| 目录 | 发行包 | 导入名 | 类型 | 做什么 |
| --- | --- | --- | --- | --- |
| `packages/auto-mas-maafw-interface` | `auto-mas-maafw-interface` | `maafw_interface` | 库 | 解析 `interface.json`、建运行计划、Win32 控制器匹配、日志打码、共享 Agent 运行库 |
| `packages/auto-mas-maafw-native` | `auto-mas-maafw-native` | `maafw_native` | 库 | 识别项目自带的 MaaFramework 原生库版本与架构、`data/mfw` 目录布局 |
| `packages/auto-mas-maafw-agent-env` | `auto-mas-maafw-agent-env` | `maafw_agent_env` | 插件（服务 `maafw.agent_env.v1.*`） | 运行池与项目 agent 的 Python 环境 |
| `packages/auto-mas-maafw-runner` | `auto-mas-maafw-runner` | `maafw_runner` | 插件（服务 `maafw.runner.v1.*`） | 跑运行计划：worker 子进程、超时与打转保护、失败截图、运行前设置、设备与桌面游戏 |
| `packages/auto-mas-maafw-project-update` | `auto-mas-maafw-project-update` | `maafw_project_update` | 插件（服务 `maafw.project.v1.*`、`maafw.project_update.v1.*`） | 项目副本、视图、导入与更新、维护清理、`/api/plugin/maafw_project_update/maafw/*` 端点、托管属主登记 |
| `packages/auto-mas-maafw-adapter-kit` | `auto-mas-maafw-adapter-kit` | `maafw_adapter_kit` | 库（不进插件市场） | 三个专项共用、不属于任何积木的代码：托管属主入口、任务选项密码加解密、账号保存前准备、默认任务队列、配置恢复池 |

每个包按各自的 `pyproject.toml` 独立发版。服务插件的 `version` 操作也应返回对应的包版本。

## 依赖关系

发行包之间的依赖（`pyproject.toml` 的 `dependencies`）：

```
maafw_interface → maafw_native          （共享运行库经原生库识别版本与平台）
        ▲               ▲
        ├───────────────┤
        │       maafw_adapter_kit       （库，三个专项共用：只导入两块库，SDK 在函数体内取）
        │               ▲
 maafw_agent_env        │               （插件，依赖两块库）
     ▲       ▲          │
 maafw_runner   maafw_project_update    （插件，依赖两块库与 agent 环境）
     ▲       ▲          │
   maafw_adapter / m9a_adapter / mss_adapter（专项插件，另仓；依赖上面六个包）
```

运行时插件之间只经服务调用（每个操作一个服务名 `maafw.<族>.v1.<操作>`，契约见 [`docs/service-contract-0.3.md`](docs/service-contract-0.3.md)）：

- 运行 `requires` agent 环境的借还环境 5 个操作，项目更新 `requires` agent 环境的 15 个操作；agent 环境不 `requires` 任何服务。
- 专项经 `requires` 声明需要的运行、Agent 环境和项目更新服务。项目更新从 SDK 公开的服务目录核对 `maafw.owner.<专项>.v1.*` 的属主，经当前服务解析器调用。停用、回滚、重载都跟随宿主的服务生命周期。

- 三个插件和专项共用库精确依赖宿主提供的 `auto-mas-core`。两个独立库保留次版本上限。服务契约发生破坏性变更时另开 `v2` 操作。
- 三方依赖（pydantic、psutil、numpy、maafw 等）由宿主提供，插件包不声明。
- 插件之间不直接导入。worker 和 Agent 环境插件共用 `maafw_interface.agent_runtime.worker_api`，独立 worker 运行时无需导入 Agent 环境插件或宿主 SDK。

## 本地构建

需要 Python 3.12。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install build twine
.\.venv\Scripts\python.exe scripts\build_all.py          # 六个包的 wheel 和 sdist 都打到 dist\
.\.venv\Scripts\python.exe -m twine check --strict dist\*
```

只打一个包：`scripts\build_all.py auto-mas-maafw-runner --outdir dist\runner`。

不碰宿主的部分可以单独验导入（两块库、worker 侧的 `core/` 和专项共用库）：

```powershell
python -m venv .smoke
.\.smoke\Scripts\python.exe -m pip install --no-deps (Get-ChildItem dist\*.whl)
.\.smoke\Scripts\python.exe -m pip install pydantic json5 packaging
.\.smoke\Scripts\python.exe -I scripts\smoke_import.py maafw_interface maafw_native maafw_agent_env.core maafw_runner.core maafw_adapter_kit
```

插件类和 `host/` 下的模块在导入期要 SDK，而 SDK 自己在顶层导入宿主（`app`），所以只能在宿主环境里导入。本地联调的做法（把各包目录联接到联调宿主树的 `plugins\` 下）见拆分契约文档 §6。

## 发布

- CI 构建六个包，执行 `twine check --strict`，检查 wheel 不带测试并验证独立导入。PR 使用固定宿主运行影子检查，完整报告保留在 Actions 产物中。
- 发布（`.github/workflows/publish.yml`）：主分支上包版本变化时，先校验该批产物，经 Windows 和 Linux 严格检查及摘要复核后，仅上传同批 wheel；也可以打包级标签 `<发行包名>-v<版本>`（如 `auto-mas-maafw-runner-v0.1.1`）补发，或手动触发。走 PyPI Trusted Publishing，每个包一个发布环境：`pypi-interface`、`pypi-native`、`pypi-agent-env`、`pypi-runner`、`pypi-project-update`、`pypi-adapter-kit`。
- 保险：仓库变量 `PUBLISH_ENABLED` 不是 `true` 时只构建不上传。

## 其它目录

- `tests/`：两块库与宿主原件的等价对拍（要本地的宿主快照 `_src/`，不进 CI）。
- `scripts/`：构建、发布选包、导入检查，以及抽库时用过的对照脚本。
- `docs/notes/`：抽两块库时留下的过程文档（任务说明、进度、文件来源表、宿主切换清单）。

## 许可证

AGPL-3.0-or-later，见 [LICENSE](LICENSE)。
