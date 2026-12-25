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


@pytest.mark.parametrize("locale", ["en", "ja"])
def test_catalogs_match_calls_and_placeholders(locale):
    prefix = "plugins.maafw_project_update."
    zh, translated = _messages("zh_CN"), _messages(locale)
    assert translated and set(zh) == set(translated)
    for key, source in zh.items():
        assert key.startswith(prefix) and source.strip() and translated[key].strip()

        def fields(template):
            return {field for _, field, _, _ in Formatter().parse(template) if field}

        assert fields(source) == fields(translated[key]), key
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
    assert referenced == set(translated)


@pytest.fixture
def language(monkeypatch):
    active = ["zh_CN"]
    catalogs = {locale: _messages(locale) for locale in ("zh_CN", "en", "ja")}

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


@pytest.mark.parametrize(
    ("locale", "expected"),
    [
        ("en", "MFW project update failed: bad {value}"),
        ("ja", "MFW プロジェクトの更新に失敗しました：bad {value}"),
    ],
)
def test_polled_job_uses_current_language(language, locale, expected):
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    job = update_job._ManualUpdateJob(script_id="abc", owner="example", started_at=now)
    job.finished_at = now
    job.result = MaaFWApiReply.error(
        500, tr("update.failed", reason=ValueError("bad {value}"))
    )
    language[0] = locale
    result = update_job._job_data(job).result
    assert result.code == 500
    assert result.message == expected


def test_shared_version_success_through_update_response_and_job(language):
    from datetime import datetime, timezone

    from maafw_project_update.api.update import _apply_reply
    from maafw_project_update.core.project_update.updater import (
        MaaFWProjectUpdateResult,
    )
    from maafw_project_update.host.view_update import (
        ViewUpdateOutcome,
        _normalize_result,
    )

    upstream_message = "供应方原文 {v} / Δ"
    core_result = MaaFWProjectUpdateResult(
        checked=True,
        updated=False,
        current_version="old",
        source="github",
        message=upstream_message,
    )
    version = "v2-{build}"
    outcome = ViewUpdateOutcome(
        result=core_result,
        lineage="test",
        payload_before="old",
        payload_after="already-present",
        version_before="v1",
        version_after=version,
    )
    req = SimpleNamespace(can_check=True, current_version="v1")
    outcome.result = _normalize_result(outcome, "stable", None)
    assert outcome.result.updated and outcome.result.checked
    assert outcome.result.latest_version == version
    reply = _apply_reply(req, outcome)
    assert (
        reply.out_fields()["message"]
        == f"已切换到 {version}（同项目其他托管已下载过这一版本）"
    )
    now = datetime.now(timezone.utc)
    job = update_job._ManualUpdateJob(script_id="demo", owner="owner", started_at=now)
    job.result, job.finished_at = reply, now
    language[0] = "en"
    english = f"Switched to {version} (already downloaded by another configuration for this project)."
    assert reply.out_fields()["message"] == english
    assert update_job._job_data(job).result.message == english
    # A genuine update from the provider must retain its own message, verbatim.
    core_result.updated = True
    outcome.result = core_result
    outcome.result = _normalize_result(outcome, "stable", None)
    assert _apply_reply(req, outcome).out_fields()["message"] == upstream_message
