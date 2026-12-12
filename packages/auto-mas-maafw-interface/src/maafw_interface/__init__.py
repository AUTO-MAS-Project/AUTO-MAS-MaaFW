"""共用解析库。保留惰性入口，worker 单独引用日志模块时无需加载解析栈。"""

__all__ = ["MaaFWInterfaceService"]


def __getattr__(name: str):
    if name != "MaaFWInterfaceService":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from .interface import MaaFWInterfaceService

    globals()[name] = MaaFWInterfaceService
    return MaaFWInterfaceService


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
