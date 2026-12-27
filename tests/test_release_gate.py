"""对本仓发布工作流的真实核验片段做正反例，不联网、不执行候选。"""

import hashlib
import json
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path
from zipfile import ZipFile

import pytest

ROOT = Path(__file__).parents[1]
WORKFLOW = (ROOT / ".github/workflows/check-wheels.yml").read_text(encoding="utf-8")
CHECK, EVIDENCE = [
    textwrap.dedent(snippet)
    for snippet in re.findall(r"<<'PY'\n(.*?)\n +PY\n", WORKFLOW, re.S)
]
HOST = "a" * 40
SDK = "5.10.0b2"
ADAPTER = "auto-mas-maafw-adapter"


def _wheel(tmp, package=ADAPTER, platform="any", core=f"=={SDK}"):
    stem = package.replace("-", "_") + "-1.0"
    file = tmp / "dist" / package / f"{stem}-py3-none-{platform}.whl"
    file.parent.mkdir(parents=True, exist_ok=True)
    metadata = f"Name: {package}\nVersion: 1.0\n"
    if core:
        metadata += f"Requires-Dist: auto-mas-core{core}\n"
    with ZipFile(file, "w") as archive:
        archive.writestr(stem + ".dist-info/METADATA", metadata)
    return dict(
        path=file.as_posix(),
        wheel_sha256=hashlib.sha256(file.read_bytes()).hexdigest(),
        package_name=package,
        plugin_id=package if package == ADAPTER else None,
        version="1.0",
    )


def test_sdk_host_uses_wheel_and_unique_official_tag(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    from sdk_host import LIBRARY, PLUGIN, batch_sdk, resolve_host

    project = tmp_path / "pyproject.toml"
    project.write_text(
        f'[project]\ndependencies = ["auto-mas-core=={SDK}"]', encoding="utf8"
    )
    _wheel(tmp_path, LIBRARY, core="")
    dist = tmp_path / "dist"
    assert str(batch_sdk(dist, project)) == f"=={SDK}"
    _wheel(tmp_path, PLUGIN)
    version = batch_sdk(dist, project)
    refs = f"{'b' * 40} refs/tags/sdk/v{SDK}.dev6"
    with pytest.raises(ValueError, match="唯一"):
        resolve_host(version, refs)
    refs += f"\n{HOST} refs/tags/sdk/v{SDK}"
    assert resolve_host(version, refs) == (SDK, HOST)
    with pytest.raises(ValueError, match="唯一"):
        resolve_host(version, refs + f"\n{'c' * 40} refs/tags/sdk/v{SDK}")
    project.write_text(
        '[project]\ndependencies = ["auto-mas-core==5.10.0b1"]', encoding="utf8"
    )
    with pytest.raises(ValueError, match="不一致"):
        batch_sdk(dist, project)


def test_bounded_range_selects_latest_compatible_host(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    from sdk_host import PLUGIN, batch_sdk, resolve_host, sdk_constraint

    spec = f">={SDK},<5.11"
    project = tmp_path / "pyproject.toml"
    project.write_text(
        f'[project]\ndependencies = ["auto-mas-core{spec}"]', encoding="utf8"
    )
    wheel = _wheel(tmp_path, PLUGIN, core=spec)
    constraint = batch_sdk(tmp_path / "dist", project)
    refs = (
        f"{HOST} refs/tags/sdk/v{SDK}\n"
        f"{'b' * 40} refs/tags/sdk/v5.10.0b10\n"
        f"{'c' * 40} refs/tags/sdk/v5.11.0b1"
    )
    assert resolve_host(constraint, refs) == ("5.10.0b10", "b" * 40)
    with pytest.raises(ValueError):
        sdk_constraint([f"auto-mas-core>={SDK}"])
    _reports(tmp_path, [wheel])
    assert _run(tmp_path, EVIDENCE, SDK_SPEC=str(constraint)).returncode == 0
    assert _run(tmp_path, EVIDENCE, SDK_SPEC=">=5.9,<5.11").returncode != 0


def _reports(
    tmp, wheels, *, runtime="PASS", batch=101, attempt=1, only=None, **changes
):
    for os_name, system in [("windows", "windows"), ("ubuntu", "linux")]:
        if only and os_name != only:
            continue
        directory = (
            tmp / "reports" / f"plugin-compliance-{batch}-{os_name}-latest-{attempt}"
        )
        directory.mkdir(parents=True, exist_ok=True)
        selected = [
            entry
            for entry in wheels
            if entry["path"].endswith("-any.whl") or system in entry["path"]
        ]
        data = {
            "stage_status": {"static": "PASS", "install": "PASS", "runtime": runtime},
            "blocked": False,
            "tool_error": False,
            "findings": [],
            "host_commit": HOST,
            "host_core_version": SDK,
            "platform": f"3.12.16-{system}-amd64",
            "enforcement_mode": "enforce-strict",
            "candidate_origin": "official",
            "runtime_skips": {},
            "provenance": selected,
            "skipped_wheels": [entry for entry in wheels if entry not in selected],
        }
        if os_name == "ubuntu":
            data.update(changes)
        (directory / "plugin-compliance.json").write_text(
            json.dumps(data), encoding="utf-8"
        )


def _run(cwd, snippet, count=1, **env):
    return subprocess.run(
        [sys.executable, "-I", "-X", "utf8", "-c", snippet],
        cwd=cwd,
        env={
            **os.environ,
            "PYTHONUTF8": "1",
            "HOST_SHA": HOST,
            "TARGET_SDK": SDK,
            "SDK_SPEC": f"=={SDK}",
            "EXPECTED": str(count),
            "ATTEMPT": "1",
            "BATCH": "101",
            **env,
        },
        text=True,
        encoding="utf-8",
        capture_output=True,
    )


def test_release_copies_only_verified_platform_files(tmp_path):
    wheels = [
        _wheel(tmp_path, platform="windows"),
        _wheel(tmp_path, platform="linux"),
        _wheel(tmp_path, "auto-mas-maafw-interface", core=""),
    ]
    _reports(tmp_path, wheels)
    (tmp_path / "dist" / "unchecked.tar.gz").write_bytes(b"not checked")
    run = _run(tmp_path, EVIDENCE, len(wheels))
    assert run.returncode == 0, run.stderr
    verified = {
        file.name: hashlib.sha256(file.read_bytes()).hexdigest()
        for file in (tmp_path / "verified").rglob("*")
        if file.is_file()
    }
    assert verified == {Path(x["path"]).name: x["wheel_sha256"] for x in wheels}


def test_pure_library_is_not_a_skipped_plugin(tmp_path):
    _reports(
        tmp_path,
        [_wheel(tmp_path, "auto-mas-maafw-interface", core="")],
        runtime="NOT_APPLICABLE",
    )
    run = _run(tmp_path, EVIDENCE)
    assert run.returncode == 0, run.stderr


def test_retry_one_platform_can_reuse_other_platform_from_same_build(tmp_path):
    wheel = _wheel(tmp_path)
    _reports(tmp_path, [wheel], blocked=True)
    # 只有 Ubuntu 重跑。Windows 的成功报告仍属于第一次尝试。
    _reports(tmp_path, [wheel], only="ubuntu", attempt=2)
    run = _run(tmp_path, EVIDENCE, ATTEMPT="2")
    assert run.returncode == 0, run.stderr


def test_latest_retry_failure_cannot_fall_back_to_old_success(tmp_path):
    wheel = _wheel(tmp_path)
    _reports(tmp_path, [wheel], attempt=9)
    _reports(tmp_path, [wheel], only="ubuntu", attempt=10, blocked=True)
    assert _run(tmp_path, EVIDENCE, ATTEMPT="10").returncode != 0


def test_full_rebuild_requires_its_own_reports_even_for_identical_wheel(tmp_path):
    wheel = _wheel(tmp_path)
    _reports(tmp_path, [wheel])
    _reports(tmp_path, [wheel], batch=102, only="windows", attempt=2)
    assert _run(tmp_path, EVIDENCE, BATCH="102", ATTEMPT="2").returncode != 0
    _reports(tmp_path, [wheel], batch=102, only="ubuntu", attempt=2)
    run = _run(tmp_path, EVIDENCE, BATCH="102", ATTEMPT="2")
    assert run.returncode == 0, run.stderr


def test_publish_retry_downloads_the_verified_artifact_by_id():
    # 只重跑上传时，GitHub 不会重新执行 build/check/evidence。
    # 传入实际 ID，不能按发布作业的新 attempt 推导上游产物名。
    publish = (ROOT / ".github/workflows/publish.yml").read_text(encoding="utf-8")
    upload = publish.split("\n  publish:\n", 1)[1]
    assert "github.run_attempt" not in upload
    assert (
        "artifact-ids: ${{ needs.compliance.outputs.verified_artifact_id }}" in upload
    )
    assert "needs.compliance.outputs.verified_digest" in upload
    assert "artifact_id: ${{ steps.verified.outputs.artifact-id }}" in WORKFLOW
    assert "value: ${{ jobs.evidence.outputs.artifact_id }}" in WORKFLOW
    assert "name: python-distributions-${{ github.run_attempt }}" in publish
    assert "wheel_artifact_id: ${{ needs.build.outputs.wheel_artifact_id }}" in publish


@pytest.mark.parametrize(
    "changes",
    [
        {"runtime": "NOT_RUN"},
        {"runtime": "NOT_APPLICABLE"},
        {"runtime": "NOT_VERIFIED"},
        {"stage_status": {"static": "PASS", "install": "NOT_RUN", "runtime": "PASS"}},
        {"tool_error": True},
        {"blocked": True},
        {"host_commit": "0" * 40},
        {"host_core_version": "2.0"},
        {"enforcement_mode": "shadow"},
        {"findings": [{"severity": "WARN", "exempted": True, "tool_error": False}]},
        {"provenance": []},
    ],
)
def test_one_incomplete_platform_blocks_release(tmp_path, changes):
    _reports(tmp_path, [_wheel(tmp_path)], **changes)
    assert _run(tmp_path, EVIDENCE).returncode != 0


@pytest.mark.parametrize(
    "failure", ["changed", "skipped", "count", "range", "missing_core"]
)
def test_wheel_and_sdk_must_match(tmp_path, failure):
    core = {"range": f">={SDK}", "missing_core": ""}.get(failure, f"=={SDK}")
    wheels = [_wheel(tmp_path, core=core)]
    if failure == "skipped":
        wheels.append(_wheel(tmp_path, platform="macosx"))
    _reports(tmp_path, wheels)
    if failure == "changed":
        Path(wheels[0]["path"]).write_bytes(b"replacement")
    count = len(wheels) + int(failure == "count")
    assert _run(tmp_path, EVIDENCE, count).returncode != 0


@pytest.mark.parametrize(
    ("mode", "event", "ref", "allowed"),
    [
        ("shadow", "pull_request", "refs/pull/42/merge", True),
        ("shadow", "workflow_dispatch", "refs/heads/main", True),
        ("enforce-strict", "push", "refs/heads/main", True),
        ("enforce-strict", "pull_request", "refs/pull/42/merge", False),
        ("enforce-strict", "push", "refs/heads/topic", False),
    ],
)
def test_only_release_executes_runtime(tmp_path, mode, event, ref, allowed):
    _wheel(tmp_path)
    host = tmp_path / "host"
    (host / "scripts").mkdir(parents=True)
    # 只替换 CLI 的执行边界，记录收到的参数与环境。
    (host / "scripts/plugin_compliance_check.py").write_text(
        """import json, os, sys
from pathlib import Path
assert not any(k.startswith(('GITHUB_', 'ACTIONS_', 'GH_')) for k in os.environ)
Path('args').write_text(json.dumps(sys.argv))
print(json.dumps(dict(host_core_version=os.environ['TARGET_SDK'],host_commit=os.environ['HOST_SHA'],
 stage_status={},findings=[],provenance=[],skipped_wheels=[])))
""",
        encoding="utf-8",
    )
    run = _run(
        host,
        CHECK,
        MODE=mode,
        GITHUB_EVENT_NAME=event,
        GITHUB_REF=ref,
        GITHUB_REPOSITORY="AUTO-MAS-Project/AUTO-MAS-MaaFW",
        GITHUB_STEP_SUMMARY="summary",
    )
    assert (run.returncode == 0) is allowed, run.stderr
    if not allowed:
        assert not (host / "args").exists()
        return
    args = json.loads((host / "args").read_text())
    assert ("--runtime" in args) is (mode == "enforce-strict")
    assert args[args.index("--candidate-origin") + 1] == (
        "official" if mode == "enforce-strict" else "community"
    )
    assert (
        Path(args[args.index("--find-links") + 1])
        == (tmp_path / "dist" / ADAPTER).resolve()
    )
