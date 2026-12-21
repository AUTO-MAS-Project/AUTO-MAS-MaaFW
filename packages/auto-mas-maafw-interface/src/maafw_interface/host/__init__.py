#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team
#   SPDX-License-Identifier: AGPL-3.0-or-later

"""通用 MFW、M9A、MSS 三个专项共用、但由专项进程执行的代码。

- ``owner_entry``：托管属主入口（属主服务 ``ConfigOwner``、
  ``OwnerServiceMixin``、``record_payload`` 等）；
- ``option_secrets``：任务选项里密码字段的加解密与任务快照取值；
- ``user_update``：账号保存前的任务快照准备（只做加密）；
- ``default_snapshot``：空任务队列写成项目默认队列；
- ``backup_archive``：配置恢复池的归档、恢复与预览；
- ``services`` / ``project_texts``：调MaaFW 基础服务插件的那一层，项目这一块的几句固定话；
- ``attempt_ledger``、``run_record``、``run_report``、``run_messages``、``run_notices``、``run_verdict``、
  ``signal_notice``、``proxy_quota``、``run_settings``、``telemetry_project``、``host_client``、
  ``device_state``：账号流程的记账、判定、文案与宿主胶水（使用当前任务的设备句柄）。

宿主侧模块可以导入 SDK。独立解析和 Worker 不加载本目录。
基础服务通过宿主解析器调用。
"""
