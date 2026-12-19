#   AUTO-MAS: A Multi-Script, Multi-Config Management and Automation Software
#   Copyright © 2025-2026 AUTO-MAS Team
#   SPDX-License-Identifier: AGPL-3.0-or-later

"""三个专项调MaaFW 基础服务插件（运行、agent 环境、项目 / 项目更新）的那一层。

口径见 MFW 服务化实施方案 §2.2–§2.5、§3。通用部分（起止轮询、取消收尾、忙重试、线程桥）在解析库
``maafw_interface.host.service_calls``，这里只放专项要的那层：

- :class:`ServiceSlot`：专项包里模块级一份，插件 ``on_enable`` 绑宿主给的解析器、``on_disable`` 解；
  外壳、声明函数手里没有插件实例，从槽里取。槽里存的是宿主的解析器（注册表的实时视图），不是服务。
- :class:`ServiceClient`：每次调用都现取（忙重试的每一次尝试也现取），回 :class:`Reply`；生命周期
  钩子里用 :meth:`ServiceClient.call_once`（只试一次）；工作线程里用 :meth:`ServiceClient.call_sync`
  （同步服务）或 :meth:`ServiceClient.call_threadsafe`（异步服务，线程桥）。
- :class:`Operation`：一个长操作（``<族>_start`` → ``_poll`` → ``_close``），被取消时按族走取消规则
  （:data:`FAMILY_CANCEL_RULES`）；:meth:`Operation.stop` 是同步的停止入口，宿主同步回调里用，不等。
- :func:`event_dispatcher`：按事件 ``type`` 分派到专项原有的日志、进度点、记账回调。
- :class:`ProjectOpener` / :func:`open_project`：打开项目（项目服务的 ``open_*``）加专项在预约里的
  几步，被停时的宽限与「等工作做完再交回预约」照项目更新原来的 ``hold`` 搬来。
- 操作名常量元组（专项拼 ``requires``）与各请求构造函数（只出 JSON 值的字典）。

不导入MaaFW 基础服务插件，也不导入宿主（SDK 只在用到时于函数体内取）。
"""

from __future__ import annotations

import asyncio
import functools
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, TypeVar

from maafw_interface.host.service_calls import (
    CANCEL_DETACH,
    CANCEL_GRACE,
    CANCEL_HAND_OVER,
    CANCEL_WAIT_DONE,
    CODE_SERVICE_UNAVAILABLE,
    CODE_UNKNOWN_HANDLE,
    POLL_WAIT_SECONDS,
    ServiceOperation,
    ServiceProtocolError,
    ServiceResolver,
    ServiceUnavailable,
    call_service,
    call_service_once,
    call_service_sync,
    call_service_threadsafe,
    service_unavailable_result,
)

from ._logging import get_logger
from .project_texts import describe_open_failure

logger = get_logger("MFW 服务调用")
_T = TypeVar("_T")

# ---------------------------------------------------------------------------
# 名字
# ---------------------------------------------------------------------------

RUNNER = "maafw.run.v2"
AGENT_ENV = "maafw.runtime.v2"
PROJECT = "maafw.project.v2"
PROJECT_UPDATE = "maafw.update.v2"
RUNNER_PRETASK = "maafw.run.v2.pretask"
RUNNER_PLAN = "maafw.run.v2.plan"
RUNNER_FINISH = "maafw.run.v2.finish"
AGENT_ENV_RUNTIME_CHECK = "maafw.runtime.v2.check"
PROJECT_MANAGED_FIND = "maafw.project.v2.find"
PROJECT_PEEK = "maafw.project.v2.peek"
PROJECT_CONTEXT = "maafw.project.v2.context"
PROJECT_RUN_RESERVE = "maafw.project.v2.reserve"
PROJECT_RUN_RELEASE = "maafw.project.v2.release"
PROJECT_OPEN = "maafw.project.v2.open"
PROJECT_CONFIRM = "maafw.project.v2.confirm"
PROJECT_FINISH = "maafw.project.v2.finish"
PROJECT_REPAIR = "maafw.project.v2.repair"
PROJECT_VIEW_ENSURE = "maafw.project.v2.ensure_view"
PROJECT_SCRIPT_CLONED = "maafw.project.v2.cloned"
PROJECT_SCRIPT_REMOVED = "maafw.project.v2.removed"
PROJECT_UPDATE_UPDATE = "maafw.update.v2.apply"
PROJECT_UPDATE_DISCOVER = "maafw.update.v2.discover"

FAMILY_CANCEL_RULES: dict[str, str] = {
    RUNNER_PRETASK: CANCEL_WAIT_DONE,
    RUNNER_PLAN: CANCEL_WAIT_DONE,
    PROJECT_OPEN: CANCEL_GRACE,
    PROJECT_CONFIRM: CANCEL_WAIT_DONE,
    PROJECT_REPAIR: CANCEL_HAND_OVER,
    PROJECT_FINISH: CANCEL_DETACH,
    PROJECT_VIEW_ENSURE: CANCEL_DETACH,
    PROJECT_SCRIPT_CLONED: CANCEL_DETACH,
    PROJECT_SCRIPT_REMOVED: CANCEL_DETACH,
    PROJECT_UPDATE_UPDATE: CANCEL_WAIT_DONE,
    PROJECT_UPDATE_DISCOVER: CANCEL_GRACE,
}
#: ``_stop`` 认 ``reason``（``cancelled`` / ``stop_requested``）的族。
STOP_REASON_FAMILIES = frozenset({PROJECT_OPEN, PROJECT_CONFIRM, PROJECT_UPDATE_UPDATE})
#: 开始前用户已停时请求里带 ``stop_requested=true`` 的族。
STOP_REQUESTED_FAMILIES = frozenset({PROJECT_CONFIRM, PROJECT_UPDATE_UPDATE})
STOP_REASON_CANCELLED = "cancelled"
STOP_REASON_STOP_REQUESTED = "stop_requested"

#: 运行服务的失败 code（判定按它们分支，``run_verdict``）。
CODE_RUN_TIMEOUT = "run_timeout"
CODE_PRETASK_FAILED = "pretask_failed"
CODE_TASK_DEADLINE_EXPIRED = "task_deadline_expired"
CODE_RUN_FAILED = "run_failed"

#: 槽还没绑（插件没启用或已停用）时 :class:`ServiceUnavailable` 的 ``reason``。
REASON_UNBOUND = "unbound"

#: 提供方重载 / 停用后句柄失效、服务拿不到时的固定话（实施方案 §1 第 12 条）。
UNKNOWN_HANDLE_MESSAGES: dict[str, str] = {
    RUNNER: "MFW 运行插件已重新加载或停用，本次运行的结果拿不到了",
    AGENT_ENV: "MFW agent 环境插件已重新加载或停用，本次环境准备的结果拿不到了",
    PROJECT: "MFW 项目插件已重新加载或停用，本次项目操作的结果拿不到了",
}

# 抄自项目更新（积木仓 AST 测试钉住两边相等）：
#: 打开项目时用户停止后，等专项那段工作收尾的上限（``project_session._ENV_PREPARE_CANCEL_GRACE_SECONDS``）。
ENV_PREPARE_CANCEL_GRACE_SECONDS = 2.0


def cancel_rule_for(family: str) -> str:
    """长操作族的取消规则；不在表里的族按 :data:`CANCEL_DETACH`（被取消即脱手）。"""

    return FAMILY_CANCEL_RULES.get(family, CANCEL_DETACH)


def unavailable_message(name: str) -> str:
    """服务名所属那块的固定话（``unknown_handle`` / ``service_unavailable`` 用同一句）。

    项目与项目更新是同一个插件，用项目那句。
    """

    if name.startswith(RUNNER + ".") or name == RUNNER:
        return UNKNOWN_HANDLE_MESSAGES[RUNNER]
    if name.startswith(AGENT_ENV + ".") or name == AGENT_ENV:
        return UNKNOWN_HANDLE_MESSAGES[AGENT_ENV]
    return UNKNOWN_HANDLE_MESSAGES[PROJECT]


# ---------------------------------------------------------------------------
# 结果与异常
# ---------------------------------------------------------------------------


class ServiceError(Exception):
    """共用库自己的服务调用异常的基类（:class:`ServiceFailure`）。

    拿不到服务是解析库的 :class:`ServiceUnavailable`、回包形状不对是 :class:`ServiceProtocolError`，
    这里原样再导出，不另起一套。
    """


class ServiceFailure(ServiceError):
    """服务回了预期内的失败（``ok: false``）。``str(exc)`` 就是提供方给的 ``message``。

    专项原来让异常往上抛、文案取 ``str(exc)`` 的地方（判定、日志），换成它以后文案逐字不变；
    判定按 ``code`` 分支（:mod:`maafw_interface.host.run_verdict`）。
    """

    def __init__(
        self, code: str, message: str, detail: Mapping[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail: dict[str, Any] = dict(detail or {})

    def __str__(self) -> str:
        return self.message


def _optional_str(value: Any) -> str | None:
    return None if value is None else str(value)


@dataclass(frozen=True)
class Reply:
    """一次服务调用的结果。``data`` 是回包原样（含 ``ok``），其余是从里面取出的常用字段。

    - 成功 ``ok=True``；良性跳过 ``ok=True``、``outcome="skipped"``（:attr:`skipped`），``reason`` 是
      ``switching`` / ``updating`` / ``occupied`` 等，``message`` 是给用户的原文；
    - 失败 ``ok=False``（:attr:`failed`），``code`` / ``message`` / ``detail``。

    不认识的 ``code`` 照常当失败，不认识的字段忽略（提供方次版本加东西不打断旧专项）。
    """

    ok: bool
    data: Mapping[str, Any] = field(default_factory=dict)
    code: str | None = None
    message: str | None = None
    detail: Mapping[str, Any] = field(default_factory=dict)
    outcome: str | None = None
    reason: str | None = None

    @classmethod
    def from_result(cls, value: Any, *, name: str = "") -> Reply:
        """回包 → :class:`Reply`；不是带布尔 ``ok`` 的字典抛 :class:`ServiceProtocolError`。"""

        if not isinstance(value, Mapping) or not isinstance(value.get("ok"), bool):
            raise ServiceProtocolError(f"服务 {name} 回的不是带布尔 ok 的字典")
        detail = value.get("detail")
        return cls(
            ok=value["ok"],
            data=dict(value),
            code=_optional_str(value.get("code")),
            message=_optional_str(value.get("message")),
            detail=dict(detail) if isinstance(detail, Mapping) else {},
            outcome=_optional_str(value.get("outcome")),
            reason=_optional_str(value.get("reason")),
        )

    @property
    def skipped(self) -> bool:
        return self.ok and self.outcome == "skipped"

    @property
    def failed(self) -> bool:
        return not self.ok

    @property
    def lost(self) -> bool:
        """提供方没了：句柄失效（``unknown_handle``）或服务拿不到（``service_unavailable``）。"""

        return self.code in (CODE_UNKNOWN_HANDLE, CODE_SERVICE_UNAVAILABLE)

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    def failure(self) -> ServiceFailure:
        """这份失败对应的 :class:`ServiceFailure`（``str()`` 是 ``message``）。"""

        return ServiceFailure(self.code or "", self.message or "", self.detail)

    def expect_ok(self) -> Reply:
        """失败就抛 :class:`ServiceFailure`，否则返回自己。"""

        if self.failed:
            raise self.failure()
        return self


def ensure_json(value: Any, path: str = "request") -> None:
    """请求里只能放 JSON 值（``None``、布尔、数、字符串、列表、键为字符串的字典）。

    不合格是专项自己的 bug（把 ``Path``、模型对象塞进去了），抛 ``TypeError``；文案只带位置和类型名，
    不带值（请求里有解密后的密码）。
    """

    if value is None or isinstance(value, (str, bool, int, float)):
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError(
                    f"服务请求 {path} 的键不是字符串（{type(key).__name__}）"
                )
            ensure_json(item, f"{path}.{key}")
        return
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            ensure_json(item, f"{path}[{index}]")
        return
    raise TypeError(f"服务请求里只能放 JSON 值：{path} 是 {type(value).__name__}")


def _request(request: Mapping[str, Any] | None) -> dict[str, Any]:
    payload = dict(request or {})
    ensure_json(payload)
    return payload


def _unavailable_reply(name: str, exc: ServiceUnavailable) -> Reply:
    return Reply.from_result(
        service_unavailable_result(exc, unavailable_message(name)), name=name
    )


# ---------------------------------------------------------------------------
# 取服务
# ---------------------------------------------------------------------------


class ServiceSlot:
    """专项包里模块级一份，记住宿主给插件的服务解析器（``self.services``）。

    插件 ``on_enable`` 第一步 :meth:`bind`，``on_disable`` 最后一步 :meth:`unbind`。槽本身也照解析器的
    形状提供 :meth:`require`，每次都转给此刻绑着的解析器；没绑时抛 :class:`ServiceUnavailable`
    （``reason="unbound"``），还在跑的后台收尾据此自行结束。
    """

    def __init__(self, plugin_id: str) -> None:
        self.plugin_id = plugin_id
        self._resolver: ServiceResolver | None = None

    def bind(self, resolver: ServiceResolver) -> None:
        self._resolver = resolver

    def unbind(self) -> None:
        self._resolver = None

    @property
    def bound(self) -> bool:
        return self._resolver is not None

    def resolver(self) -> ServiceResolver:
        """此刻绑着的解析器；工作线程要用时在起线程前于事件循环上取好交进去。"""

        resolver = self._resolver
        if resolver is None:
            raise ServiceUnavailable(self.plugin_id, REASON_UNBOUND)
        return resolver

    def require(self, name: str) -> Any:
        resolver = self._resolver
        if resolver is None:
            raise ServiceUnavailable(name, REASON_UNBOUND)
        return resolver.require(name)

    @property
    def accepting(self) -> bool:
        resolver = self._resolver
        if resolver is None:
            return True  # 没绑由 require 报 unbound
        return getattr(resolver, "accepting", True) is not False


class ServiceClient:
    """专项调服务的客户端。每次调用都现取，不缓存服务对象，也不缓存提供方的版本信息。

    ``source`` 是专项的 :class:`ServiceSlot`（通常），或一个解析器（工作线程里用 :meth:`for_thread`
    得到的那种）。``caller`` 只进后端 debug 日志。每次调用记一行 debug：服务名、耗时、``ok`` /
    ``code``；不记请求（请求里可能有解密后的密码、代理凭据）。
    """

    def __init__(
        self, source: ServiceSlot | ServiceResolver, *, caller: str = ""
    ) -> None:
        self._source = source
        self.caller = caller

    @property
    def source(self) -> ServiceSlot | ServiceResolver:
        return self._source

    def resolver(self) -> ServiceResolver:
        source = self._source
        if isinstance(source, ServiceSlot):
            return source.resolver()
        return source

    def for_thread(self) -> ServiceClient:
        """起工作线程前在事件循环上调：取好此刻的解析器，线程里每次调用、每次重试都经它现取。

        顺手把本模块的惰性 logger 在这里取好：线程里不做冷导入（几个线程并发冷导入会在导入锁上死锁）。
        """

        getattr(logger, "debug", None)
        return ServiceClient(self.resolver(), caller=self.caller)

    def _trace(self, name: str, started: float, reply: Reply) -> None:
        elapsed = time.monotonic() - started
        who = f"（{self.caller}）" if self.caller else ""
        logger.debug(
            f"服务调用 {name}{who}：{elapsed:.3f}s，"
            + ("ok" if reply.ok else f"失败 {reply.code}")
        )

    async def call(
        self,
        name: str,
        request: Mapping[str, Any] | None = None,
        **service_kwargs: Any,
    ) -> Reply:
        """调一次服务（异步或同步方法都行）。提供方暂停准入时退避重试；拿不到服务回
        ``service_unavailable`` 的 :class:`Reply`；提供方自己的 bug（直接抛异常）原样上抛。"""

        payload = _request(request)
        started = time.monotonic()
        try:
            value = await call_service(self._source, name, payload, **service_kwargs)
        except ServiceUnavailable as exc:
            reply = _unavailable_reply(name, exc)
        else:
            reply = Reply.from_result(value, name=name)
        self._trace(name, started, reply)
        return reply

    async def call_once(
        self, name: str, request: Mapping[str, Any] | None = None
    ) -> Reply:
        """生命周期钩子（``on_enable`` / ``on_disable`` 等）里用：只试一次、不重试，``require`` 与
        调用的异常原样上抛，调用方照原来的写法记 warning。"""

        payload = _request(request)
        started = time.monotonic()
        reply = Reply.from_result(
            await call_service_once(self._source, name, payload), name=name
        )
        self._trace(name, started, reply)
        return reply

    def call_sync(self, name: str, request: Mapping[str, Any] | None = None) -> Reply:
        """工作线程里调**同步**服务（属主操作、``desktop_check``）：现取、忙时 ``time.sleep`` 退避。"""

        payload = _request(request)
        started = time.monotonic()
        try:
            value = call_service_sync(self._source, name, payload)
        except ServiceUnavailable as exc:
            reply = _unavailable_reply(name, exc)
        else:
            reply = Reply.from_result(value, name=name)
        self._trace(name, started, reply)
        return reply

    def call_threadsafe(
        self,
        loop: asyncio.AbstractEventLoop,
        name: str,
        request: Mapping[str, Any] | None = None,
    ) -> Reply:
        """工作线程里调**异步**服务：经线程桥在事件循环 ``loop``（起线程前取好）上跑 :meth:`call`。"""

        payload = _request(request)
        started = time.monotonic()
        try:
            value = call_service_threadsafe(loop, self._source, name, payload)
        except ServiceUnavailable as exc:
            reply = _unavailable_reply(name, exc)
        else:
            reply = Reply.from_result(value, name=name)
        self._trace(name, started, reply)
        return reply

    def operation(
        self,
        family: str,
        *,
        on_event: Callable[[dict[str, Any]], Any] | None = None,
        on_start: Callable[[str], Any] | None = None,
        on_result: Callable[[dict[str, Any]], Any] | None = None,
        wait: float = POLL_WAIT_SECONDS,
        limit: int | None = None,
    ) -> Operation:
        """一个长操作（还没开始）；:meth:`Operation.run` 跑它，:meth:`Operation.stop` 同步停它。"""

        return Operation(
            self,
            family,
            on_event=on_event,
            on_start=on_start,
            on_result=on_result,
            wait=wait,
            limit=limit,
        )

    async def run(
        self,
        family: str,
        request: Mapping[str, Any] | None = None,
        **options: Any,
    ) -> Reply:
        """跑一个长操作到底：``self.operation(family, **options).run(request)``。"""

        return await self.operation(family, **options).run(request)


# ---------------------------------------------------------------------------
# 长操作
# ---------------------------------------------------------------------------


class Operation:
    """一个长操作：``<族>_start`` → 循环 ``<族>_poll``（先按 ``seq`` 把事件交给 ``on_event``、再看
    ``done``）→ ``<族>_close``。被取消时按族的取消规则收尾后重抛 ``CancelledError``
    （:data:`FAMILY_CANCEL_RULES`，实施方案 §2.5）。

    :meth:`stop` 是同步的：宿主在同步回调里通知专项停止时调它，不 ``await``——先置本地标记；已有
    句柄就在事件循环上补发 ``_stop``；``_start`` 还在途就等它回来再补发；还没 ``_start`` 的，支持的族
    （:data:`STOP_REQUESTED_FAMILIES`）在请求里带 ``stop_requested=true``。之后照常轮询到 ``done``。
    """

    def __init__(
        self,
        client: ServiceClient,
        family: str,
        *,
        on_event: Callable[[dict[str, Any]], Any] | None = None,
        on_start: Callable[[str], Any] | None = None,
        on_result: Callable[[dict[str, Any]], Any] | None = None,
        wait: float = POLL_WAIT_SECONDS,
        limit: int | None = None,
    ) -> None:
        self.family = family
        self.cancel_rule = cancel_rule_for(family)
        self._last_seq = 0
        self._on_event = on_event
        self._operation = ServiceOperation(
            client.source,
            family,
            cancel_rule=self.cancel_rule,
            unavailable_message=unavailable_message(family),
            on_event=self._deliver,
            on_start=on_start,
            on_result=on_result,
            wait=wait,
            limit=limit,
        )

    def _deliver(self, event: dict[str, Any]) -> None:
        self._last_seq = max(self._last_seq, _event_seq(event))
        if self._on_event is not None:
            self._on_event(event)

    @property
    def handle(self) -> str | None:
        return self._operation.handle

    @property
    def cursor(self) -> int:
        """最后一条已交给回调的事件序号。"""
        return self._last_seq

    @property
    def stop_grace(self) -> float | None:
        return self._operation.stop_grace

    @property
    def result(self) -> dict[str, Any] | None:
        return self._operation.result

    @property
    def stop_requested(self) -> bool:
        return self._operation.stop_requested

    def stop(self, reason: str | None = None) -> None:
        """同步停止入口：只置标记、在事件循环上补发 ``_stop``，不等。重复调用只算一次。

        ``reason`` 只对 :data:`STOP_REASON_FAMILIES` 有意义，缺省 ``stop_requested``（收尾期间用户
        点了停止）；别的族不带。
        """

        if self.family in STOP_REASON_FAMILIES:
            reason = reason or STOP_REASON_STOP_REQUESTED
        else:
            reason = None
        self._operation.request_stop(reason)

    async def run(
        self, request: Mapping[str, Any] | None = None, **start_kwargs: Any
    ) -> Reply:
        payload = _request(request)
        if self.stop_requested and self.family in STOP_REQUESTED_FAMILIES:
            payload["stop_requested"] = True
        value = await self._operation.run(payload, **start_kwargs)
        return Reply.from_result(value, name=self.family)


async def run_operation(
    client: ServiceClient,
    family: str,
    request: Mapping[str, Any] | None = None,
    **options: Any,
) -> Reply:
    """:class:`Operation` 的一次性写法。"""

    return await client.run(family, request, **options)


async def follow_handle(
    client: ServiceClient,
    family: str,
    handle: str,
    *,
    on_event: Callable[[dict[str, Any]], Any] | None = None,
    timeout: float | None = None,
    wait: float = POLL_WAIT_SECONDS,
    cursor: int = 0,
) -> Reply | None:
    """轮询一个已经开始的句柄到 ``done``，返回终态结果；``timeout`` 秒还没完返回 None。

    事件按 ``seq`` 去重后交给 ``on_event``；``cursor`` 是之前已经交过的最后一条（接手别人轮询过的
    句柄时给，见 :attr:`Operation.cursor`）。句柄失效（``unknown_handle``）或服务拿不到时返回那份
    失败。不 ``_close``——句柄交给谁收由调用方定（打开项目交 ``open_release``，修复交 ``run_release``）。
    """

    source = client.source
    deadline = None if timeout is None else time.monotonic() + timeout
    cursor = max(0, int(cursor))
    last_seq = cursor
    while True:
        poll_wait = wait
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            poll_wait = min(poll_wait, remaining)
        name = "maafw.job.v2.poll"
        try:
            value = await call_service(
                source, name, {"job_id": handle, "cursor": cursor, "wait": poll_wait}
            )
        except ServiceUnavailable as exc:
            return _unavailable_reply(name, exc)
        if not isinstance(value, Mapping):
            raise ServiceProtocolError(f"{name} 回的不是字典")
        if not value.get("ok"):
            return Reply.from_result(value, name=name)
        events = [
            item for item in value.get("events") or [] if isinstance(item, Mapping)
        ]
        for event in sorted(events, key=_event_seq):
            seq = _event_seq(event)
            if seq <= last_seq:
                continue
            last_seq = seq
            if on_event is not None:
                on_event(dict(event))
        try:
            cursor = max(cursor, int(value.get("cursor", last_seq)), last_seq)
        except (TypeError, ValueError):
            cursor = max(cursor, last_seq)
        if value.get("done"):
            result = value.get("result")
            if not isinstance(result, Mapping):
                raise ServiceProtocolError(f"{name} 结束了却没有结果")
            return Reply.from_result(result, name=family)


def _event_seq(event: Mapping[str, Any]) -> int:
    try:
        return int(event.get("seq") or 0)
    except (TypeError, ValueError):
        return 0


# ---------------------------------------------------------------------------
# 事件分派
# ---------------------------------------------------------------------------


def event_dispatcher(
    *,
    log: Callable[..., Any] | None = None,
    point: Callable[..., Any] | None = None,
    record: Callable[[Any], Any] | None = None,
    stage: Callable[[str, bool | None], Any] | None = None,
    download: Callable[[int, int | None], Any] | None = None,
    progress: Callable[[Mapping[str, Any]], Any] | None = None,
) -> Callable[[Mapping[str, Any]], None]:
    """按事件 ``type`` 分派给专项原有的回调（实施方案 §2.4 的六种）：

    - ``log`` → ``log(message, warning=bool, at=float | None)``（``at`` 交给 ``format_user_log_line``，
      轮询晚到的那一点不改账号日志的时间戳）；
    - ``point`` → ``point(stage, state=…, key=…)``；
    - ``record`` → ``record(data)``；``stage`` → ``stage(stage, ok)``；
    - ``download`` → ``download(received, total)``；``progress`` → ``progress(data)``。

    没给回调的类型、不认识的类型记一行 debug 后忽略（提供方次版本可能加新事件）。
    """

    def dispatch(event: Mapping[str, Any]) -> None:
        kind = event.get("type")
        if kind == "log" and log is not None:
            at = event.get("at")
            log(
                str(event.get("message", "")),
                warning=bool(event.get("warning")),
                at=float(at) if isinstance(at, (int, float)) else None,
            )
        elif kind == "point" and point is not None:
            point(
                event.get("stage"),
                state=event.get("state") or "entered",
                key=event.get("key") or "",
            )
        elif kind == "record" and record is not None:
            record(event.get("data"))
        elif kind == "stage" and stage is not None:
            stage(event.get("stage"), event.get("ok"))
        elif kind == "download" and download is not None:
            download(event.get("received"), event.get("total"))
        elif kind == "progress" and progress is not None:
            data = event.get("data")
            progress(data if isinstance(data, Mapping) else {})
        else:
            logger.debug(f"忽略服务事件：{kind}")

    return dispatch


# ---------------------------------------------------------------------------
# 后台小任务
# ---------------------------------------------------------------------------

_BACKGROUND: set[asyncio.Future[Any]] = set()


def _spawn(coro: Awaitable[Any]) -> asyncio.Future[Any]:
    task = asyncio.ensure_future(coro)
    _BACKGROUND.add(task)
    task.add_done_callback(_background_done)
    return task


def _background_done(task: asyncio.Future[Any]) -> None:
    _BACKGROUND.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.warning(f"服务调用的后台收尾失败: {exc!r}")


async def _complete(coro: Awaitable[_T]) -> tuple[_T, bool]:
    """把 ``coro`` 跑完，期间调用方的取消先记下不打断；返回 ``(结果, 是否被取消过)``。

    原来那几步是同步的（放预约、拍快照），取消到不了；换成服务调用后照这个口径：做完再把取消抛出去。
    ``coro`` 自己的异常原样上抛。
    """

    task = asyncio.ensure_future(coro)
    interrupted = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.done():
                break
            interrupted = True
        except Exception:  # noqa: BLE001 - 结果下面统一取
            break
    return task.result(), interrupted


# ---------------------------------------------------------------------------
# 打开项目
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProjectOpenResult:
    """一次打开项目的结局（项目服务 ``open`` 的终态）。

    - ``kind``：``opened`` / ``stopped`` / ``failed``；
    - ``reason``：``failed`` 时给用户的原句（导入失败的原文、「请设置包含 interface.json …」、
      提供方没了的那句固定话）；
    - ``lease``：``{"view_path", "interface_path", "version"}``；
    - ``record_update``：要写回的项目记录 ``{"report", "source_version", "imported_at"}``，**不论结局都要
      先写回**；
    - ``env_confirm_needed``：本轮收尾要不要确认运行环境。
    """

    kind: str
    reason: str = ""
    lease: Mapping[str, Any] | None = None
    record_update: Mapping[str, Any] | None = None
    env_confirm_needed: bool = False


def _open_result(reply: Reply) -> ProjectOpenResult:
    if reply.failed:
        record_update = reply.detail.get("record_update")
        return ProjectOpenResult(
            "failed",
            reason=reply.message or "",
            record_update=record_update if isinstance(record_update, Mapping) else None,
            env_confirm_needed=bool(reply.detail.get("env_confirm_needed")),
        )
    record_update = reply.get("record_update")
    lease = reply.get("lease")
    return ProjectOpenResult(
        "stopped" if reply.outcome == "stopped" else "opened",
        lease=lease if isinstance(lease, Mapping) else None,
        record_update=record_update if isinstance(record_update, Mapping) else None,
        env_confirm_needed=bool(reply.get("env_confirm_needed")),
    )


def _current_process_scope() -> Any:
    from auto_mas_core.host.utils_common_process_scope import current_process_scope

    return current_process_scope.get()


class ProjectOpener:
    """打开项目的四步，替掉项目更新 ``MaaFWProjectSession`` 的 ``reserve`` / ``prepare`` / ``hold`` /
    ``release``（专项的 ``_check`` 结构不变）：

    1. :meth:`reserve`：``open_start``（拿预约 + 开始补视图）；拿不到预约返回良性跳过的 :class:`Reply`；
    2. 专项建一个任务做「:meth:`prepare` + 自己在预约里的几步」（写回项目记录、补默认队列……）；
    3. :meth:`hold` 等它：被取消时置 :attr:`stopping`、发 ``open_stop``，在
       :data:`ENV_PREPARE_CANCEL_GRACE_SECONDS` 内等任务做完；等不到就把 ``open_release`` 交给任务的
       完成回调，再把取消抛出去；
    4. :meth:`release`：``open_release``（已交给完成回调时什么都不做）。
    """

    def __init__(
        self,
        client: ServiceClient,
        *,
        on_event: Callable[[dict[str, Any]], Any] | None = None,
    ) -> None:
        self._client = client
        self._on_event = on_event
        self._handle: str | None = None
        self._reservation_id: str | None = None
        self._stopping = False

    @property
    def handle(self) -> str | None:
        return self._handle

    @property
    def stopping(self) -> bool:
        """打开项目期间用户停止了（:meth:`hold` 被取消）：调用方在预约里的后续步骤不再开始。"""

        return self._stopping

    async def reserve(self, request: Mapping[str, Any]) -> Reply | None:
        """``open_start``。拿到预约返回 None（之后必须 :meth:`release`）；拿不到返回那份
        :class:`Reply`：良性跳过时 ``message`` 是 ``SKIP_*`` 原文，失败时是给用户的原句。"""

        reply = await self._client.call(PROJECT_OPEN, request)
        handle = reply.get("job_id")
        if reply.ok and not reply.skipped and isinstance(handle, str) and handle:
            self._handle = handle
            self._reservation_id = reply["reservation_id"]
            return None
        return reply

    async def prepare(self) -> ProjectOpenResult:
        """轮询 ``open`` 到结束（补视图的逐行日志交给 ``on_event``），返回结局。"""

        handle = self._handle
        if handle is None:
            return ProjectOpenResult("failed", reason=unavailable_message(PROJECT))
        reply = await follow_handle(
            self._client, PROJECT_OPEN, handle, on_event=self._on_event
        )
        assert reply is not None  # 没给 timeout
        return _open_result(reply)

    def _stop_in_background(self, reason: str) -> None:
        handle = self._handle
        if handle is None:
            return
        _spawn(
            self._client.call("maafw.job.v2.stop", {"job_id": handle, "reason": reason})
        )

    async def hold(self, work: asyncio.Task[_T]) -> _T:
        """持着预约等 ``work``（:meth:`prepare` 加调用方在预约里的那几步）。

        补视图、组同步都在提供方的工作线程里改视图：用户这时点停止，``await`` 会立刻抛出，线程却还在
        写。预约必须等它收完再放，否则马上重开、编辑页准备环境或手动更新都能拿到预约，同时动同一棵
        视图。被取消时置位停止标记（后面的步骤不再开始）、让提供方停下，在有限宽限内等 ``work`` 做完；
        等不到就把交回预约交给它的完成回调（:meth:`release` 那时什么都不做），再把取消抛出去。
        """

        process_scope = _current_process_scope()
        if process_scope is not None:
            process_scope.retain_worker(work)
        try:
            return await asyncio.shield(work)
        except asyncio.CancelledError:
            self._stopping = True
            self._stop_in_background(STOP_REASON_CANCELLED)
            if process_scope is None or not process_scope.closed:
                with suppress(BaseException):
                    await asyncio.wait_for(
                        asyncio.shield(work),
                        timeout=ENV_PREPARE_CANCEL_GRACE_SECONDS,
                    )
            if not work.done() and self._handle is not None:
                handle, self._handle = self._handle, None
                work.add_done_callback(
                    functools.partial(
                        _release_after_work, self._client, handle, self._reservation_id
                    )
                )
            raise

    async def release(self) -> None:
        """``open_release``（已交给任务完成回调、或没拿到预约时什么都不做）。"""

        handle, self._handle = self._handle, None
        if handle is not None:
            await _release_open(self._client, handle, self._reservation_id)


async def _release_open(client: ServiceClient, handle: str, token: str | None) -> None:
    try:
        reply = await client.call(PROJECT_RUN_RELEASE, {"reservation_id": token})
    finally:
        await client.call("maafw.job.v2.close", {"job_id": handle})
    if reply.failed:
        logger.warning(f"交回 MFW 项目预约没成功：{reply.message}")


def _release_after_work(
    client: ServiceClient, handle: str, token: str | None, task: asyncio.Future[Any]
) -> None:
    """停止后交出去的预约：工作收完再交回；顺手取走异常，免得报「never retrieved」。"""

    if not task.cancelled():
        task.exception()
    _spawn(_release_open(client, handle, token))


async def open_project(
    client: ServiceClient,
    request: Mapping[str, Any],
    *,
    inside: Callable[[ProjectOpener, ProjectOpenResult], Awaitable[str | None]],
    after: Callable[[], Awaitable[str | None]] | None = None,
    on_event: Callable[[dict[str, Any]], Any] | None = None,
) -> str | None:
    """专项运行前检查里打开项目的整段：返回 None 表示打开了，往下走；字符串是给用户的那句。

    ``request`` 用 :func:`open_request` 组，带上这一轮开始的时刻（``round_started_at``）。

    - 拿不到预约：返回 ``open_start`` 的跳过原文（``SKIP_*``，专项照旧 ``in BENIGN_SKIPS`` 判良性跳过）；
    - ``inside(opener, 结局)``：在预约里、受 :meth:`ProjectOpener.hold` 保护的那段（写回项目记录、看
      ``opener.stopping``、记 lease、补默认队列），返回问题原句或 None；
    - ``after()``：``hold`` 之后、交回预约之前的那步（拿托管 X 锁），返回问题原句或 None；
    - 这几步抛出的异常翻成 ``describe_open_failure`` 的那句；最后总是交回预约。
    """

    opener = ProjectOpener(client, on_event=on_event)
    skipped = await opener.reserve(request)
    if skipped is not None:
        return skipped.message or ""
    script_id = str(request.get("script_id") or "")

    async def work() -> str | None:
        return await inside(opener, await opener.prepare())

    try:
        # 此时已经拿到预约，事件循环拒绝创建任务也要走 release。
        operation = work()
        try:
            task = asyncio.create_task(operation)
        except BaseException:
            operation.close()
            raise
        if problem := await opener.hold(task):
            return problem
        if after is not None:
            return await after()
        return None
    except Exception as exc:  # noqa: BLE001 - OSError 之类也要给用户一句话
        return describe_open_failure(script_id, exc)
    finally:
        await opener.release()


# ---------------------------------------------------------------------------
def _json(value: Any) -> Any:
    """转成 JSON 值：模型 ``model_dump(mode="json")``、路径出字符串、元组 / 集合出列表、时刻出 ISO。"""

    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        return dump(mode="json")
    if hasattr(value, "__fspath__"):
        return str(value.__fspath__())
    if isinstance(value, Mapping):
        return {str(key): _json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json(item) for item in value]
    isoformat = getattr(value, "isoformat", None)
    if callable(isoformat):
        return str(isoformat())
    return value


def _alias_dump(model: Any) -> Any:
    """解析库模型按别名出字典（控制器、agent 声明）；``None`` 原样。"""

    if model is None:
        return None
    dump = getattr(model, "model_dump", None)
    if callable(dump):
        return dump(mode="json", by_alias=True)
    return _json(model)


def _optional(**fields: Any) -> dict[str, Any]:
    """只放不是 ``None`` 的可选字段（提供方缺省等于旧行为）。"""

    return {key: _json(value) for key, value in fields.items() if value is not None}


# ---- 运行 ------------------------------------------------------------------


def pretask_request(
    *,
    account: str,
    project_path: Any,
    pretasks: Iterable[Any],
    run_time_limit_minutes: int | None,
    plan_env: Mapping[str, str] | None,
    extra_env: Mapping[str, str] | None,
    secrets: Iterable[str],
) -> dict[str, Any]:
    return {
        "reservation_id": account,
        "project_path": _json(project_path),
        "pretasks": [_json(item) for item in pretasks],
        "run_time_limit_minutes": run_time_limit_minutes,
        "plan_env": {str(k): str(v) for k, v in (plan_env or {}).items()},
        "extra_env": {str(k): str(v) for k, v in (extra_env or {}).items()},
        "secrets": [str(item) for item in secrets],
    }


def plan_request(
    *,
    account: str,
    project_path: Any,
    plan: Any,
    device_config: Any,
    runtime_pool_root: Any,
    runtime_pool_id: str,
    lease_owner: str,
    run_time_limit_minutes: int,
    attachment_root: Any,
    task_time_limit_seconds: int = 0,
    task_time_limit_overrides: Mapping[str, int] | None = None,
    task_deadlines: Mapping[str, float] | None = None,
    loop_guard: bool = False,
    run_secrets: Iterable[str] = (),
    project_log_secrets: Iterable[str] = (),
    redaction_notice: str | None = None,
    game_started_at: float | None = None,
    game_start_disk_quiet: bool = False,
    game_wait_seconds: Any = None,
    proxy_url: str | None = None,
    agent_plans: Iterable[Any] | None = None,
    extra_env: Mapping[str, str] | None = None,
    avd_emulator_id: str | None = None,
) -> dict[str, Any]:
    """``plan_start`` 的请求。

    ``plan`` 整份 ``model_dump(mode="json")`` 过边界；它的 ``declaredAgents`` 带 ``exclude=True``，整份
    dump 时会被丢掉，所以另带 ``declared_agents``（每个 ``model_dump(mode="json", by_alias=True)``），
    提供方还原后交给借环境（实施方案 §3.2、§11 D1）。``avd_emulator_id`` 非空时带
    ``avd: {"emulator_id"}``（ModAVD），否则 ``avd`` 为 null。
    """

    declared = getattr(plan, "declaredAgents", None) or []
    return {
        "reservation_id": account,
        "project_path": _json(project_path),
        "plan": _json(plan),
        "declared_agents": [_alias_dump(agent) for agent in declared],
        "device_config": _json(device_config),
        "runtime_pool_root": _json(runtime_pool_root),
        "runtime_pool_id": str(runtime_pool_id or ""),
        "lease_owner": str(lease_owner),
        "run_time_limit_minutes": int(run_time_limit_minutes),
        "attachment_root": _json(attachment_root),
        "task_time_limit_seconds": int(task_time_limit_seconds or 0),
        "task_time_limit_overrides": {
            str(k): int(v) for k, v in (task_time_limit_overrides or {}).items()
        },
        "task_deadlines": {str(k): float(v) for k, v in (task_deadlines or {}).items()},
        "loop_guard": bool(loop_guard),
        "run_secrets": [str(item) for item in run_secrets],
        "project_log_secrets": [str(item) for item in project_log_secrets],
        "redaction_notice": redaction_notice,
        "game_started_at": game_started_at,
        "game_start_disk_quiet": bool(game_start_disk_quiet),
        "game_wait_seconds": _json(game_wait_seconds),
        "proxy_url": proxy_url,
        "agent_plans": (
            None if agent_plans is None else [_json(item) for item in agent_plans]
        ),
        "extra_env": {str(k): str(v) for k, v in (extra_env or {}).items()},
        "avd": None if not avd_emulator_id else {"emulator_id": str(avd_emulator_id)},
    }


# ---- agent 环境 ------------------------------------------------------------


def runtime_check_request(project_path: Any) -> dict[str, Any]:
    return {"project_path": _json(project_path)}


# ---- 项目 / 项目更新 --------------------------------------------------------


def script_request(script_id: str) -> dict[str, Any]:
    """只带托管 id 的请求：``managed_find``、``project_peek``、``run_reserve``。"""

    return {"script_id": str(script_id)}


def project_context_request(
    record: Mapping[str, Any], *, with_view_import_check: bool = False
) -> dict[str, Any]:
    return {
        "record": dict(record),
        "with_view_import_check": bool(with_view_import_check),
    }


def open_request(
    *,
    script_id: str,
    owner: str,
    record: Mapping[str, Any],
    script_name: str | None = None,
    round_started_at: float | datetime | str | None = None,
) -> dict[str, Any]:
    """``round_started_at``：这一轮开始的时刻（专项的 ``time.time()``），过边界出 ISO 8601 字符串；
    项目更新还原成秒数交给会话（原先打开项目的会话请求里就带着它）。不传就不带（提供方缺省 0）。"""

    request = {"script_id": str(script_id), "owner": str(owner), "record": dict(record)}
    request.update(
        _optional(script_name=script_name, round_started_at=_instant(round_started_at))
    )
    return request


def _instant(value: float | datetime | str | None) -> str | None:
    """时刻出 ISO 8601 字符串：秒数（``time.time()``）按本地时区带偏移出，datetime 出 ``isoformat()``，
    字符串原样，空值 None。"""

    if value is None or isinstance(value, str):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    return datetime.fromtimestamp(float(value), timezone.utc).astimezone().isoformat()


def confirm_request(
    *,
    script_id: str,
    owner: str,
    record: Mapping[str, Any],
    phase: str,
) -> dict[str, Any]:
    """``phase``：``BeforeRun`` / ``AfterRun``。开始前已停时由 :class:`Operation` 补 ``stop_requested``。"""

    return {
        "script_id": str(script_id),
        "owner": str(owner),
        "record": dict(record),
        "phase": phase,
    }


def finish_request(
    *,
    script_id: str,
    owner: str,
    script_name: str,
    record: Mapping[str, Any],
    sync_group: bool,
    round_started_at: float,
) -> dict[str, Any]:
    return {
        "script_id": str(script_id),
        "owner": str(owner),
        "script_name": str(script_name),
        "record": dict(record),
        "sync_group": bool(sync_group),
        "round_started_at": float(round_started_at),
    }


def repair_request(
    *,
    reservation_id: str,
    script_id: str,
    script_name: str,
    record: Mapping[str, Any],
    kind: str,
    already_checked: bool,
) -> dict[str, Any]:
    return {
        "reservation_id": reservation_id,
        "script_id": str(script_id),
        "script_name": str(script_name),
        "record": dict(record),
        "kind": str(kind),
        "already_checked": bool(already_checked),
    }


def view_ensure_request(script_id: str | None, fallback_path: Any) -> dict[str, Any]:
    return {
        "script_id": None if script_id is None else str(script_id),
        "fallback_path": _json(fallback_path),
    }


def script_cloned_request(
    *,
    source_id: str,
    target_id: str,
    owner: str,
    source_record: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "source_id": str(source_id),
        "target_id": str(target_id),
        "owner": str(owner),
        "source_record": dict(source_record),
    }


def script_removed_request(*, script_id: str, owner: str) -> dict[str, Any]:
    return {"script_id": str(script_id), "owner": str(owner)}


def update_request(
    *,
    script_id: str,
    owner: str,
    script_name: str,
    record: Mapping[str, Any],
    phase: str,
    prefetch_paths: Any = None,
    round_started_at: float | datetime | str | None = None,
) -> dict[str, Any]:
    """开始前已停时由 :class:`Operation` 补 ``stop_requested``。"""

    request = {
        "script_id": str(script_id),
        "owner": str(owner),
        "script_name": str(script_name),
        "record": dict(record),
        "phase": phase,
    }
    request.update(
        _optional(
            prefetch_paths=prefetch_paths,
            round_started_at=_instant(round_started_at),
        )
    )
    return request


def project_job_request(
    *, script_id: str, owner: str, record: Mapping[str, Any]
) -> dict[str, Any]:
    """``prefetch_start``、``discover_start`` 的请求。"""

    return {"script_id": str(script_id), "owner": str(owner), "record": dict(record)}
