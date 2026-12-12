# MFW 候选兼容范围

本批只验证 [AUTO-MAS dev 188ed773a](https://github.com/AUTO-MAS-Project/AUTO-MAS/commit/188ed773a38a32e36d99a60b96b91c0dd3f7eaa9) 提供的 `auto-mas-core==5.10.0b2.dev2`，不依赖宿主草稿 #2569。没有对正式版、相邻 SDK 开发修订或整包升级作出兼容承诺。

| 发行包 | 本轮候选 | 兼容约束 |
| --- | --- | --- |
| `auto-mas-maafw-interface`、`auto-mas-maafw-native` | 0.3.2、0.3.1 | 独立于宿主，保留 0.3 线 |
| Kit、Agent 环境、项目更新、运行器 | 1.0.0a1 | 精确依赖上述 Core |
| 通用 MFW、M9A、MSS 专项 | 1.0.0a1 | 同一个 Core、1.x 配套服务及 Kit |

旧线已经发行的 0.x 插件声明了较宽的 SDK 版本范围。依赖求解成功不能单独证明旧包能在新宿主上工作。验证时须检查最终选中的包版本、文件摘要和安装结果，不能让缺包自动回落到旧实现。

## 升级与回退

1. 在隔离环境中安装上一批已发布的九个包，核对实际 SDK，保存旧包版本和摘要。使用真实旧配置时先按宿主流程备份配置、数据和历史记录。
2. 固定 Core，从同一个候选源联合求解九包。拿掉新 Kit 后应拒绝换装，原环境文件、版本和依赖检查结果应保持不变。
3. 补齐候选后检查安装目录里的 METADATA、RECORD 和旧文件残留。在同一份用户数据中复核账号、队列顺序、计划引用、面板保存回读、停用与重新启用。
4. 只在已验收组合上切换。缺包、未完成迁移或外部接口仍依赖旧入口时保留旧组合。正式换入失败时遵循宿主对应版本的回退流程。

## 调用方迁移

- 通用外壳与项目探测使用 `/api/plugin/maafw_adapter/maafw/*`。项目资源与更新使用 `/api/plugin/maafw_project_update/maafw/*`。插件不能在宿主的 `/api/scripts/maafw/*` 命名空间注册别名。仍调用这个旧前缀的客户端须先完成迁移。
- 手动项目更新通过 `POST /api/plugin/maafw_project_update/maafw/update/job` 按托管读取状态和事件。环境准备使用响应日志或服务轮询。依赖旧专属 WebSocket 实时推送的外部客户端需单独验证。
- 新专项通过宿主的服务目录发布属主操作。旧的显式登记和撤销服务仍保留给 v1 调用方。发现的服务不完整、被密封或归属不一致时，不得依据不完整清单删除项目数据。

## 发行与上架

按 [T04](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues/2439) 和 [T19](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues/2468)，PR 保留影子诊断。发行时按平台核对同一份 wheel、规则提交和宿主版本，记录静态、安装、动态各阶段。未运行、未验证和工具失败都要单独记录。单包探针在正常启用时无法证明 BASE-R05，须另查启用失败后的清理与重载。

按 [T16](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues/2451)、[T17](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues/2452) 和 [T18](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues/2453)，候选检查通过后，仍需取得实际发行源的文件并对照摘要，用发行宿主验证旧档和失败恢复。未核验的组合不启用，未完成验收的候选不上架。正式 SDK 及其配套包应按 [版本规则](https://github.com/AUTO-MAS-Project/AUTO-MAS/blob/188ed773a38a32e36d99a60b96b91c0dd3f7eaa9/docs/plugin/sdk-version-ci.md) 单独验证。
