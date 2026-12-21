"""离开宿主导入普通库和 worker 运行模块，宿主专用子模块由插件合规检查验证。"""

from __future__ import annotations

import importlib
import pkgutil
import sys
import traceback

FORBIDDEN = ("app", "auto_mas_core")


def _walk(root: str) -> list[str]:
    module = importlib.import_module(root)
    names = [root]
    path = getattr(module, "__path__", None)
    if path is not None:
        names.extend(
            info.name
            for info in pkgutil.walk_packages(path, prefix=root + ".")
            if info.name != "maafw_interface.host"
            and not info.name.startswith("maafw_interface.host.")
        )
    return names


def main() -> None:
    # Windows 控制台默认代码页打不出中文；-I 下 PYTHONIOENCODING 不生效，这里自己改
    sys.stdout.reconfigure(encoding="utf-8")
    roots = sys.argv[1:]
    if not roots:
        raise SystemExit("至少给一个包名")
    failed: list[tuple[str, str]] = []
    total = 0
    for root in roots:
        try:
            names = _walk(root)
        except Exception:  # noqa: BLE001
            failed.append((root, traceback.format_exc(limit=3)))
            continue
        for name in names:
            total += 1
            try:
                importlib.import_module(name)
            except Exception:  # noqa: BLE001
                failed.append((name, traceback.format_exc(limit=3)))
    leaked = [name for name in FORBIDDEN if name in sys.modules]
    print(f"模块 {total} 个，失败 {len(failed)} 个，带出的宿主模块：{leaked or '无'}")
    for name, error in failed:
        print(f"--- {name}\n{error}")
    if failed or leaked:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
