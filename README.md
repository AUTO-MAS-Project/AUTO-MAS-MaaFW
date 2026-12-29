<h1 align="center">AUTO-MAS · MaaFW 基础服务与公共库</h1>

<p align="center">为多个 MaaFramework 专项提供项目解析、更新和执行环境。</p>

<p align="center">
  <a href="https://github.com/AUTO-MAS-Project/AUTO-MAS-MaaFW/stargazers"><img alt="Stars" src="https://img.shields.io/github/stars/AUTO-MAS-Project/AUTO-MAS-MaaFW?style=flat-square"></a>
  <a href="https://github.com/AUTO-MAS-Project/AUTO-MAS-MaaFW/forks"><img alt="Forks" src="https://img.shields.io/github/forks/AUTO-MAS-Project/AUTO-MAS-MaaFW?style=flat-square"></a>
  <a href="https://github.com/AUTO-MAS-Project/AUTO-MAS-MaaFW/commits/main"><img alt="最近提交" src="https://img.shields.io/github/last-commit/AUTO-MAS-Project/AUTO-MAS-MaaFW?style=flat-square"></a>
  <a href="https://github.com/AUTO-MAS-Project/AUTO-MAS-MaaFW/graphs/contributors"><img alt="贡献人数" src="https://img.shields.io/github/contributors/AUTO-MAS-Project/AUTO-MAS-MaaFW?style=flat-square"></a>
  <a href="https://github.com/AUTO-MAS-Project/AUTO-MAS-MaaFW/actions/workflows/ci.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/AUTO-MAS-Project/AUTO-MAS-MaaFW/ci.yml?style=flat-square"></a>
  <a href="https://pypi.org/project/auto-mas-maafw-project-update/"><img alt="maafw-project-update" src="https://img.shields.io/pypi/v/auto-mas-maafw-project-update?label=maafw-project-update&amp;style=flat-square"></a>
  <a href="https://pypi.org/project/auto-mas-maafw-interface/"><img alt="maafw-interface" src="https://img.shields.io/pypi/v/auto-mas-maafw-interface?label=maafw-interface&amp;style=flat-square"></a>
  <a href="https://github.com/AUTO-MAS-Project/AUTO-MAS-MaaFW/blob/main/LICENSE"><img alt="许可证" src="https://img.shields.io/github/license/AUTO-MAS-Project/AUTO-MAS-MaaFW?style=flat-square"></a>
</p>

<!-- maintainers:start -->
**主要负责人**　[@qiyinxi](https://github.com/qiyinxi)
<!-- maintainers:end -->

## 功能介绍

[项目更新插件](packages/auto-mas-maafw-project-update/README.md) 管理项目副本、环境、执行预约和作业。[公共解析库](packages/auto-mas-maafw-interface/README.md) 负责解析项目、生成计划、识别原生库，并提供独立 Worker 使用的运行库。

通用 MFW、M9A 和 MSS 使用这两个包。MaaEnd 只使用解析库，由自身的 MXU 执行任务。

## 首次使用

1. 在 AUTO-MAS 插件中心启用所需的托管专项。使用通用 MFW、M9A 或 MSS 时，确认「MFW 项目更新」也已启用。
2. 从对应专项的托管页导入项目并检查运行环境。公共解析库随依赖安装，无需单独启用。
3. 添加账号并试运行任务。遇到版本不匹配时，核对[版本组合与验证范围](docs/sdk-compatibility.md)。

## 问题反馈

遇到问题或有功能建议，请前往 [AUTO-MAS 主仓 Issues](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues) 反馈。

## 参与贡献

先阅读[插件开发与调试](https://doc.auto-mas.top/developer/plugins/fundamentals/develop.html)。各包的依赖、代码和测试说明见 [packages](https://github.com/AUTO-MAS-Project/AUTO-MAS-MaaFW/tree/main/packages)。

<details>
<summary>开发、测试与发布说明</summary>

### 执行边界

专项向宿主声明所需的服务。宿主按账号派发任务和管理设备订阅，专项负责设备操作、任务编排、历史及可选回放。基础服务只接收计划和连接参数，每次通过属主服务读取或写回配置。独立 Worker 不加载宿主或 SDK。

[候选版本与验证范围](docs/sdk-compatibility.md) 记录本轮组合。`docs` 中带旧版本号的文档保留为历史记录。

### 本地构建

需要 Python 3.12。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install build twine
.\.venv\Scripts\python.exe scripts\build_all.py          # 两个包的 wheel 和 sdist 都打到 dist\
.\.venv\Scripts\python.exe -m twine check --strict dist\*
```

校验服务时先在配套宿主运行 `python scripts/plugin_contracts.py generate <基础服务包目录>`，再在本仓运行 `python scripts/contract_compat.py --self`。运行 `python -m pytest` 前请按[公共库开发说明](packages/auto-mas-maafw-interface/README.md)准备真实项目和历史快照。

### 发布

CI 构建两个包并校验 wheel 内容及独立导入。发布流程按包选取候选，使用 `pypi-interface`、`pypi-project-update` 两个发布环境。上传要求 `PUBLISH_ENABLED` 为 `true`，详见 [publish.yml](.github/workflows/publish.yml)。

</details>

## 关于

### 特别鸣谢

- 感谢 [MaaFramework](https://github.com/MaaXYZ/MaaFramework) 社区提供项目接口和自动化运行框架。

### 贡献者

感谢以下贡献者对本项目做出的贡献

<a href="https://github.com/AUTO-MAS-Project/AUTO-MAS-MaaFW/graphs/contributors">

  <img src="https://contrib.rocks/image?repo=AUTO-MAS-Project/AUTO-MAS-MaaFW" />

</a>

### Star History

[![仓库 Star 趋势](https://api.star-history.com/chart?repos=AUTO-MAS-Project/AUTO-MAS-MaaFW&type=date)](https://www.star-history.com/?repos=AUTO-MAS-Project/AUTO-MAS-MaaFW&type=date)

### 官方社区

欢迎加入 AUTO-MAS 项目组官方社群！

- QQ 交流群：[957750551](https://qm.qq.com/q/bd9fISNoME)
- QQ 开发者交流群：[1094208135](https://qm.qq.com/q/MJYbfjwScM)
- Telegram：[@AUTO_MAS_top](https://t.me/AUTO_MAS_top)
