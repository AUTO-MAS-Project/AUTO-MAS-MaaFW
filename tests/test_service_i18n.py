"""The service has no Vue panel: exercise its actual API and string contracts."""

from __future__ import annotations

import ast
import copy
import json
from importlib.resources import files
from string import Formatter
from types import SimpleNamespace

import pytest
from auto_mas_core.host import core
from maafw_project_update._messages import render, tr
from maafw_project_update.api import embedded, update_job
from maafw_project_update.api.common import MaaFWApiReply
from maafw_project_update.host.embedded_project import describe_follow_source_sync


def _messages(locale):
    return json.loads(
        files("maafw_project_update")
        .joinpath("i18n", f"{locale}.json")
        .read_text(encoding="utf-8")
    )


def test_catalogs_match_calls_and_placeholders():
    prefix = "plugins.maafw_project_update."
    zh, en = _messages("zh_CN"), _messages("en")
    assert en and set(zh) == set(en)
    for key, source in zh.items():
        assert key.startswith(prefix) and source.strip() and en[key].strip()

        def fields(template):
            return {field for _, field, _, _ in Formatter().parse(template) if field}

        assert fields(source) == fields(en[key]), key
    referenced = {
        prefix + node.args[0].value
        for path in files("maafw_project_update").rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "tr"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    }
    assert referenced == set(en)


@pytest.fixture
def language(monkeypatch):
    active = ["zh_CN"]
    catalogs = {locale: _messages(locale) for locale in ("zh_CN", "en")}

    def lookup(name, key):
        assert name == "maafw_project_update"
        full = f"plugins.{name}.{key}"
        return catalogs[active[0]].get(full, full)

    monkeypatch.setattr(core, "I18n", SimpleNamespace(plugin_text=lookup))
    return active


@pytest.mark.asyncio
async def test_project_api_and_stop_reason_follow_request_locale(language):
    names = ["Project {A}.中文", "999"]
    text = tr("interface.previewReady", name=names[0], count=names[1])
    reply = MaaFWApiReply(message=text)
    cloned = copy.deepcopy(reply)
    assert (
        cloned.out_fields()["message"]
        == "已读取 MFW 项目 Project {A}.中文，共 999 个任务"
    )
    language[0] = "en"
    assert (
        cloned.out_fields()["message"]
        == "Loaded MFW project Project {A}.中文 (999 tasks)."
    )
    assert (
        tr("blocker.updates", count=2)
        == "MFW projects still updating: 2. Wait for the updates to finish."
    )
    assert (
        embedded._describe_source_path_error("", "驱动器根目录")
        == _messages("en")["plugins.maafw_project_update.import.driveRoot"]
    )
    assert "Source checkout" in describe_follow_source_sync(
        {"changed": [], "files": 2}, manual=True, source_form=True
    )
    assert render("source: {arbitrary}") == "source: {arbitrary}"


def test_polled_job_uses_current_language(language):
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    job = update_job._ManualUpdateJob(script_id="abc", owner="example", started_at=now)
    job.finished_at = now
    job.result = MaaFWApiReply.error(
        500, tr("update.failed", reason=ValueError("bad {value}"))
    )
    language[0] = "en"
    result = update_job._job_data(job).result
    assert result.code == 500
    assert result.message == "MFW project update failed: bad {value}"
