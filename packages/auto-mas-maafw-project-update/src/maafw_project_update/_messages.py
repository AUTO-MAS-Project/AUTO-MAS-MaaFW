"""Resolve plugin messages through the public SDK in the caller's locale."""

from __future__ import annotations

import json
from importlib.resources import files

_PREFIX = "plugins.maafw_project_update."
# Also used before the host publishes its first vocabulary snapshot. Load once
# at plugin import; the teardown hook must never do file I/O.
_SOURCE: dict[str, str] = json.loads(
    files("maafw_project_update")
    .joinpath("i18n", "zh_CN.json")
    .read_text(encoding="utf-8")
)


class _DisplayText(str):
    """Preserve identity and arguments for jobs polled again in another locale."""

    key: str
    values: dict[str, object]

    def __new__(cls, text: str, key: str, values: dict[str, object]) -> _DisplayText:
        obj = super().__new__(cls, text)
        obj.key = key
        obj.values = values
        return obj

    def __getnewargs__(self) -> tuple[str, str, dict[str, object]]:
        return str(self), self.key, self.values


def tr(key: str, *, fallback: str | None = None, **values: object) -> str:
    # Importing the SDK at module scope would drag the host into pure helpers.
    from auto_mas_core.host import core

    # Do not retain exception tracebacks or other task objects in job history.
    values = {
        name: value if isinstance(value, (str, int, float)) else str(value)
        for name, value in values.items()
    }
    host_key = _PREFIX + key
    template = core.I18n.plugin_text("maafw_project_update", key)
    if template == host_key:
        template = fallback if fallback is not None else _SOURCE[host_key]
    return _DisplayText(
        template.format_map(
            {
                name: render(value) if isinstance(value, _DisplayText) else value
                for name, value in values.items()
            }
        ),
        key,
        values,
    )


def render(text: str) -> str:
    """Foreign errors, provider messages, identifiers and paths are untouched."""
    if isinstance(text, _DisplayText):
        return tr(text.key, **text.values)
    return text
