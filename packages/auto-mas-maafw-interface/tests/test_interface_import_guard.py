from __future__ import annotations

import ast
import sys
from pathlib import Path

import maafw_interface

# 扫实际导入的那份包（装成 wheel 时就是 site-packages 里的那份），不是源码树
SRC = Path(maafw_interface.__file__).parent
ALLOWED = {"maafw_interface", "pydantic", "json5"}
NATIVE_ALLOWED = ALLOWED | {"packaging"}


def test_no_host_or_undeclared_imports() -> None:
    violations: list[str] = []
    for path in SRC.rglob("*.py"):
        # 只有共用运行库需要探测原生库及版本，单独解析 PI 时仍保持轻量。
        allowed = (
            NATIVE_ALLOWED
            if path.relative_to(SRC).parts[0] == "native"
            else ALLOWED
        )
        if path.is_relative_to(SRC / "host"):
            allowed = allowed | {"auto_mas_core"}
            if path == SRC / "host" / "device_config.py":
                # 与 host 可选依赖一致。只在调用设备发现时使用 SDK 已加载的工具。
                allowed = allowed | {"maa.toolkit"}
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    continue
                names = [node.module or ""]
            else:
                continue
            for name in names:
                root = name.split(".", 1)[0]
                if name.startswith("maafw_interface.host") and not path.is_relative_to(
                    SRC / "host"
                ):
                    violations.append(f"{path}:{node.lineno}: {name}")
                if name == "app" or name.startswith("app."):
                    violations.append(f"{path}:{node.lineno}: {name}")
                elif (
                    root not in sys.stdlib_module_names
                    and root not in allowed
                    and name not in allowed
                    and root != ""
                ):
                    violations.append(f"{path}:{node.lineno}: {name}")
    assert not violations, "interface 导入越界：\n" + "\n".join(violations)
