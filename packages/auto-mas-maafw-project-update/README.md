<!-- auto-mas:i18n
{"display_name_i18n":{"de_DE":"MFW-Projektaktualisierung","sv_SE":"MFW-projektuppdatering","zh_TW":"MFW 專案更新","zh_CN":"MFW 项目更新","en":"MFW Project Update","ja":"MFW プロジェクト更新"},"description_i18n":{"de_DE":"Kopien von MFW-Projekten importieren, aktualisieren und pflegen.","sv_SE":"Importera, uppdatera och underhåll kopior av MFW-projekt.","zh_TW":"匯入、更新與維護 MFW 專案副本。","zh_CN":"导入、更新与维护 MFW 项目副本。","en":"Import, update and maintain MFW project copies.","ja":"MFW プロジェクトのコピーをインポート・更新・保守します。"},"tags_i18n":{"de_DE":["MaaFramework","Dienst"],"sv_SE":["MaaFramework","Tjänst"],"zh_TW":["MaaFramework","服務外掛"],"zh_CN":["MaaFramework","服务插件"],"en":["MaaFramework","Service"],"ja":["MaaFramework","サービス"]}}
-->

<h1 align="center">AUTO-MAS · MFW 项目更新</h1>

<p align="center">为 MaaFramework 专项管理项目副本、更新和运行环境。</p>

<p align="center">
  <a href="https://github.com/AUTO-MAS-Project/AUTO-MAS-MaaFW/stargazers"><img alt="Stars" src="https://img.shields.io/github/stars/AUTO-MAS-Project/AUTO-MAS-MaaFW?style=flat-square"></a>
  <a href="https://github.com/AUTO-MAS-Project/AUTO-MAS-MaaFW/forks"><img alt="Forks" src="https://img.shields.io/github/forks/AUTO-MAS-Project/AUTO-MAS-MaaFW?style=flat-square"></a>
  <a href="https://github.com/AUTO-MAS-Project/AUTO-MAS-MaaFW/commits/main"><img alt="最近提交" src="https://img.shields.io/github/last-commit/AUTO-MAS-Project/AUTO-MAS-MaaFW?style=flat-square"></a>
  <a href="https://github.com/AUTO-MAS-Project/AUTO-MAS-MaaFW/graphs/contributors"><img alt="贡献人数" src="https://img.shields.io/github/contributors/AUTO-MAS-Project/AUTO-MAS-MaaFW?style=flat-square"></a>
  <a href="https://github.com/AUTO-MAS-Project/AUTO-MAS-MaaFW/actions/workflows/ci.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/AUTO-MAS-Project/AUTO-MAS-MaaFW/ci.yml?style=flat-square"></a>
  <a href="https://pypi.org/project/auto-mas-maafw-project-update/"><img alt="PyPI" src="https://img.shields.io/pypi/v/auto-mas-maafw-project-update?style=flat-square"></a>
  <a href="https://github.com/AUTO-MAS-Project/AUTO-MAS-MaaFW/blob/main/LICENSE"><img alt="许可证" src="https://img.shields.io/github/license/AUTO-MAS-Project/AUTO-MAS-MaaFW?style=flat-square"></a>
</p>

<!-- maintainers:start -->
**主要负责人**　[@qiyinxi](https://github.com/qiyinxi)
<!-- maintainers:end -->

## 功能介绍

MFW、M9A 和 MSS 通过这项服务导入项目、管理版本并准备运行环境。服务为每次执行分配项目副本，跟踪任务进度，结束后释放占用。

## 首次使用

1. 在插件中心确认「MFW 项目更新」和要使用的专项已启用。
2. 从专项的托管设置导入项目，在项目页面查看当前来源和版本。
3. 通过专项检查更新和准备环境，确认项目可用后再运行任务。

停用这项服务也会影响依赖它的专项。请先结束正在运行的任务。

## 问题反馈

遇到问题或有功能建议，请前往 [AUTO-MAS 主仓 Issues](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues) 反馈。

## 参与贡献

先阅读[插件开发与调试](https://doc.auto-mas.top/developer/plugins/fundamentals/develop.html)。插件源码位于 [src](https://github.com/AUTO-MAS-Project/AUTO-MAS-MaaFW/tree/main/packages/auto-mas-maafw-project-update/src)，SDK 和第三方依赖见 [pyproject.toml](https://github.com/AUTO-MAS-Project/AUTO-MAS-MaaFW/blob/main/packages/auto-mas-maafw-project-update/pyproject.toml)。构建和发布步骤见[仓库首页](https://github.com/AUTO-MAS-Project/AUTO-MAS-MaaFW)。

<details>
<summary>开发、测试与发布说明</summary>

保留插件 ID `maafw_project_update` 和项目管理路由。运行环境与执行进程随这个插件一起启停。专项通过服务调用，每次从宿主取得实际提供方。

- `maafw.project.v1` 保留宿主读取图标、列出来源、复制项目和重新导入四个入口。检测路径由通用 MaaFW 专项提供。
- `maafw.project.v2` 与 `maafw.update.v2` 负责视图、预约、导入与更新。更新结果由所属专项写回。
- `maafw.runtime.v2` 和 `maafw.run.v2` 负责环境检查、前置任务、正式计划和执行收尾。
- `maafw.project.v2.status`、`maafw.project.v2.import`、`maafw.runtime.v2.prepare`、`maafw.update.v2.manual`、`maafw.update.v2.manual_job` 和 `maafw.update.v2.mirror_cdk` 供专项的编辑页使用，请求、返回与进度结构见 [contract.py](src/maafw_project_update/contract.py)。
- `maafw.job.v2` 通过 `job_id` 查询进度、请求停止和关闭作业。`reservation_id` 标识占用的视图，作业关闭后仍须单独释放预约。进程未确认退出时保留占用。

精确依赖见 [pyproject.toml](pyproject.toml)。服务清单由宿主生成器按 [插件声明](src/maafw_project_update/plugin.py) 生成。

### 语言资源

项目导入、同步、运行环境、更新结果与停用提示使用宿主插件词表，提供简体中文和英文。请求中的路径、项目名称、版本、第三方错误原文和诊断日志保持原样；市场卡片继续使用本文开头的独立多语言元数据。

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
