"""账号执行期间借还插件内部的运行环境。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from contextlib import suppress
from typing import Any

from maafw_interface.host.service_calls import (
    ServiceUnavailable,
)

from ...environment.host.services import AgentEnvServices
from ._sdk import get_logger

logger = get_logger("MaaFW 插件自动代理")

AGENT_ENV_UNAVAILABLE_MESSAGE = "运行环境未就绪"
_POLL_WAIT_SECONDS = 1.0


class EnvironmentBorrow:
    """借一次运行环境：``borrow_start`` → 轮询到结束 → ``borrow_close``。

    - ``on_log``：借环境过程中的日志行（在事件循环线程上同步调）。
    - :meth:`run` 成功返回借环境结果字典（租约归调用方，用完 :func:`return_environment`）；失败抛
      ``RuntimeError``（文案是 agent 环境给的原文）。
    - :meth:`request_stop`：调用方被取消时调，发 ``borrow_stop``（``_start`` 还在途就等它回来再发），
      不等；:meth:`run` 照常轮询到结束。被停后借成的，agent 环境自己还掉。
    """

    def __init__(
        self,
        resolver: AgentEnvServices,
        request: Mapping[str, Any],
        *,
        on_log: Callable[[str], Any],
    ) -> None:
        self._resolver = resolver
        self._request = dict(request)
        self._on_log = on_log
        self.handle: str | None = None
        self._cursor = 0
        self._stop_requested = False
        self._stop_sent = False
        self._closed = False

    async def run(self) -> dict[str, Any]:
        try:
            started = await self._resolver.borrow_start(self._request)
        except ServiceUnavailable as exc:
            raise RuntimeError(AGENT_ENV_UNAVAILABLE_MESSAGE) from exc
        if not isinstance(started, Mapping) or not started.get("ok"):
            raise RuntimeError(_failure_message(started))
        self.handle = str(started.get("handle") or "")
        try:
            if self._stop_requested:
                await self._send_stop()
            result = await self._poll_until_done()
        finally:
            await self._close()
        if not result.get("ok"):
            raise RuntimeError(_failure_message(result))
        return result

    def request_stop(self) -> None:
        if self._stop_requested:
            return
        self._stop_requested = True
        if self.handle:
            task = asyncio.ensure_future(self._send_stop())
            _keep(task)

    async def _send_stop(self) -> None:
        if self._stop_sent or not self.handle:
            return
        self._stop_sent = True
        with suppress(ServiceUnavailable):
            await self._resolver.borrow_stop(
                {"handle": self.handle, "reason": "cancelled"},
            )

    async def _poll_until_done(self) -> dict[str, Any]:
        while True:
            try:
                reply = await self._resolver.borrow_poll(
                    {
                        "handle": self.handle,
                        "cursor": self._cursor,
                        "wait": _POLL_WAIT_SECONDS,
                    },
                )
            except ServiceUnavailable as exc:
                self._closed = True
                raise RuntimeError(AGENT_ENV_UNAVAILABLE_MESSAGE) from exc
            if not isinstance(reply, Mapping) or not reply.get("ok"):
                # 句柄失效（agent 环境被重载 / 停用）：不再 close
                self._closed = True
                raise RuntimeError(_failure_message(reply))
            events = [e for e in reply.get("events") or [] if isinstance(e, Mapping)]
            for event in sorted(events, key=lambda item: int(item.get("seq") or 0)):
                seq = int(event.get("seq") or 0)
                if seq <= self._cursor:
                    continue
                self._cursor = seq
                if event.get("type") == "log":
                    self._on_log(str(event.get("message") or ""))
            with suppress(TypeError, ValueError):
                self._cursor = max(self._cursor, int(reply.get("cursor") or 0))
            if reply.get("done"):
                result = reply.get("result")
                if not isinstance(result, Mapping):
                    raise RuntimeError(AGENT_ENV_UNAVAILABLE_MESSAGE)
                return dict(result)

    async def _close(self) -> None:
        if self._closed or not self.handle:
            return
        self._closed = True
        try:
            await self._resolver.borrow_close({"handle": self.handle})
        except Exception as exc:  # noqa: BLE001 - close 失败不影响结果
            logger.debug(f"借运行环境的句柄没能关掉: {exc!r}")


def lease_fields(result: Mapping[str, Any]) -> dict[str, Any]:
    """借环境结果里还环境要的四个标识。"""

    return {
        "runtime_pool_root": result.get("runtime_pool_root"),
        "runtime_id": result.get("runtime_id"),
        "lease_id": result.get("lease_id"),
        "binding_version": result.get("binding_version"),
    }


async def return_environment(
    resolver: AgentEnvServices, fields: Mapping[str, Any]
) -> dict[str, Any] | None:
    """按四个标识还环境（``borrow_return``）；失败照原来的口径由调用方吞掉。"""

    if resolver is None:
        raise RuntimeError(AGENT_ENV_UNAVAILABLE_MESSAGE)
    try:
        reply = await resolver.borrow_return(dict(fields))
    except ServiceUnavailable as exc:
        raise RuntimeError(AGENT_ENV_UNAVAILABLE_MESSAGE) from exc
    if isinstance(reply, Mapping) and not reply.get("ok"):
        raise RuntimeError(_failure_message(reply))
    return dict(reply) if isinstance(reply, Mapping) else None


def _failure_message(reply: Any) -> str:
    if isinstance(reply, Mapping):
        message = reply.get("message")
        if isinstance(message, str) and message:
            return message
    return AGENT_ENV_UNAVAILABLE_MESSAGE


_BACKGROUND: set[asyncio.Future[Any]] = set()


def _keep(task: asyncio.Future[Any]) -> None:
    _BACKGROUND.add(task)

    def _done(done: asyncio.Future[Any]) -> None:
        _BACKGROUND.discard(done)
        if not done.cancelled() and done.exception() is not None:
            logger.debug(f"借运行环境的停止没发出去: {done.exception()!r}")

    task.add_done_callback(_done)
