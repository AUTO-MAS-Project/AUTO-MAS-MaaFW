# 更新日志

## [1.0.0a1] - 2026-12-12

- 用现有 SDK 提供一致的账号标签，项目协程创建失败时也会交回预约。
- 此预发布版仅支持 `auto-mas-core==5.10.0b2.dev2`。旧 SDK 兼容修复保留在 0.x 版本线。
- 统一清除队列回包里的口令与密文，并标记保存时应保留的全局密码。
- 将专项共用代码登记为共享库，取消操作后等项目作业退出再释放资源。
- 提供配置集合信号接入与导入完成后的默认任务队列处理。

## [0.3.1] - 2026-11-25

- `default_snapshot.fill_default_task_snapshots` 多一个只能按名字传的 `holds_lock`：托管锁着是因为宿主替这一轮运行持着它的锁时（专项在运行前检查里带上），空任务队列照常写成默认队列；不带时托管锁着照旧不写。修的是搬进插件后运行前那一处补写被跳过：宿主先拿到托管的锁再把任务交给专项，共用库看到「锁着」就不写。0.3.0 的专项不传这个参数，行为不变。

## [0.3.0] - 2026-11-25

- 服务化后的第一版：插件之间只经服务调用，0.2 的分发式服务名已删（契约见积木仓 `docs/service-contract-0.3.md`）。
- 从运行积木整份搬来专项账号流程用的那组模块：`attempt_ledger`、`run_record`、`run_report`、`run_messages`、`run_notices`、`run_verdict`、`signal_notice`、`proxy_quota`、`run_settings`、`telemetry_project`、`host_client`，另从 `device_config` 切出 `device_state`（`MaaFWAdbDeviceState`、`choose_game_package`、`optional_int`）。文案、判定与记账口径一字不动；只是改读解析库的 `run_events` 与信号常量，记账的附件收运行结果里的字典，`judge_attempt` 认运行服务的失败 code（`run_timeout`、`pretask_failed`），`host_client` 的事件出口改成收字典的回调，`format_user_log_line` 多一个可选的事件时刻 `at`。运行积木里的原模块照旧可用。
- 新模块 `services`（专项调三块服务插件的那一层：服务槽、客户端、结果与异常、长操作与同步停止、事件分派、打开项目与交回运行预约两个助手、操作名常量元组、各请求构造函数）与 `project_texts`（三句良性跳过原文与打开项目失败的那句话）。
- `owner_entry` 加属主服务的新形：`record_payload`（托管记录转成只含 JSON 值的字典，导入时间出 ISO 字符串）、`ConfigOwner`、`OwnerServiceMixin`、`owner_provides`、`write_or_raise`。
- `services.open_request` 多一个可选的 `round_started_at`（这一轮开始的时刻，过边界出 ISO 字符串）：原先打开项目的会话请求里就带着它，项目更新收尾清原生日志备份要用；不传就不带。
- `services.release_run_reservation` 停止分支开运行前设置的退出确认时带 `after_scope=true`：快照照旧当场拍，运行服务先等作用域收尾再等确认退出（原先的先后）；不认这个字段的旧运行服务照旧当场开始等。
- `services.release_run_reservation` 停止分支带着修复作业时，作用域保留的那个后台任务先跟住修复作业到结束（它还发的日志照样交给 `on_repair_event`）再 `run_release`，交回也在这个任务里做（原来就是在这个任务里 `await shield(核对任务)` 之后才放）。
- `default_snapshot`、`option_secrets` 算视图目录、判视图健康改读两块库（`maafw_native.layout.view_dir`、`maafw_interface.interface.loader.has_interface_file`，与项目更新同一算法），不再在函数体内导入项目更新。新依赖 `auto-mas-maafw-native`。
- 删除旧的属主对象入口 `BuiltinConfigOwner`（连同只给它用的 `_owners`、`_record`、`_patch_data`），专项一律用 `ConfigOwner` / `OwnerServiceMixin`；本包不再导入项目更新插件，也不再依赖 `auto-mas-maafw-project-update`。
- `services.update_request` 多一个可选的 `round_started_at`，写法同 `open_request`：原先发起更新的会话请求里也带着它；不传就不带。
- `ConfigOwner.write`、`write_or_raise` 多一个参数 `holds_lock`：调用方所在的上下文持有这个托管的宿主 X 锁时（插件路径上宿主 L2 建 L3 之前拿的那把）照持票的写法直接提交原节点，另记一行「更新托管配置（持锁的运行流程写回项目记录）: <托管 id>」。修 0.2.0 起运行时打开项目真的导入 / 重建 / 重新同步后写回被宿主拒绝（「托管 … 正在运行, 无法更新配置项」）、整轮失败。不带这个参数时行为不变；只是 Python 参数，经属主服务进来的写回用不了它。

## [0.2.0] - 2026-11-22

- 首次独立：三个专项（通用 MFW、M9A、MSS）共用的五个模块从 `auto-mas-maafw-project-update` 的 `glue/` 搬来，行为不变：`owner_entry`、`option_secrets`、`user_update`、`default_snapshot`、`backup_archive`。
- 和搬来前的差别只在导入：宿主 SDK 与项目更新插件都改在函数体内取，离开宿主也能导入；`backup_archive` 不再依赖宿主先导入过公共归档模块；`BuiltinConfigOwner.owner_protocol` 写成字面值 1（与项目更新 0.1.0 的 `OWNER_PROTOCOL` 相同）。
- `BuiltinConfigOwner.list_managed` 判断托管是否完整加载改读宿主的 `managed_configs_loaded()`（有托管因所属插件不可用而旁挂时为假；旧宿主退回 `script_config_loaded_intact`），同宿主迁移分支 506598b1a。
