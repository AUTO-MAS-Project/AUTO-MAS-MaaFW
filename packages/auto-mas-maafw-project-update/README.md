<!-- auto-mas:i18n
{"display_name_i18n":{"de_DE":"MFW-Projektaktualisierung","sv_SE":"MFW-projektuppdatering","zh_TW":"MFW 專案更新","zh_CN":"MFW 项目更新","en":"MFW Project Update","ja":"MFW プロジェクト更新"},"description_i18n":{"de_DE":"Kopien von MFW-Projekten importieren, aktualisieren und pflegen.","sv_SE":"Importera, uppdatera och underhåll kopior av MFW-projekt.","zh_TW":"匯入、更新與維護 MFW 專案副本。","zh_CN":"导入、更新与维护 MFW 项目副本。","en":"Import, update and maintain MFW project copies.","ja":"MFW プロジェクトのコピーをインポート・更新・保守します。"},"tags_i18n":{"de_DE":["MaaFramework","Dienst"],"sv_SE":["MaaFramework","Tjänst"],"zh_TW":["MaaFramework","服務外掛"],"zh_CN":["MaaFramework","服务插件"],"en":["MaaFramework","Service"],"ja":["MaaFramework","サービス"]}}
-->

# AUTO-MAS MaaFW 基础服务

保留插件 ID `maafw_project_update` 和项目管理路由。运行环境与执行进程随这个插件一起启停。专项通过服务调用，每次从宿主取得实际提供方。

- `maafw.project.v1` 保留宿主读取图标、列出来源、复制项目和重新导入四个入口。检测路径由通用 MaaFW 专项提供。
- `maafw.project.v2` 与 `maafw.update.v2` 负责视图、预约、导入与更新。更新结果由所属专项写回。
- `maafw.runtime.v2` 和 `maafw.run.v2` 负责环境检查、前置任务、正式计划和执行收尾。
- `maafw.project.v2.status`、`maafw.project.v2.import`、`maafw.runtime.v2.prepare`、`maafw.update.v2.manual`、`maafw.update.v2.manual_job`、`maafw.update.v2.manual_stop` 和 `maafw.update.v2.mirror_cdk` 供专项的编辑页使用，请求、返回与进度结构见 [contract.py](src/maafw_project_update/contract.py)。 `manual_stop` 接受 `script_id` 和 `job_id`，仅请求停止本次更新；安全收尾前作业仍为 `running`，已结束作业的结果不变，最终结果通过 `manual_job` 查询。
- `maafw.job.v2` 通过 `job_id` 查询进度、请求停止和关闭作业。`reservation_id` 标识占用的视图，作业关闭后仍须单独释放预约。进程未确认退出时保留占用。

精确依赖见 [pyproject.toml](pyproject.toml)。服务清单由宿主生成器按 [插件声明](src/maafw_project_update/plugin.py) 生成。

## 语言资源

项目导入、同步、运行环境、更新结果与停用提示使用宿主插件词表，提供简体中文和英文。请求中的路径、项目名称、版本、第三方错误原文和诊断日志保持原样；市场卡片继续使用本文开头的独立多语言元数据。
