"""采集配置校验测试。"""

from __future__ import annotations

import json

from app.domain.acquisition_config import (
    AcquisitionConfigError,
    validate_acquisition_config,
)


def test_repository_acquisition_config_is_valid(project_root):
    report = validate_acquisition_config(project_root)
    assert report.problems == []
    assert report.ok is True
    assert report.directories > 0
    assert report.seeds > 0


def test_missing_registry_raises(tmp_path):
    try:
        validate_acquisition_config(tmp_path)
    except AcquisitionConfigError:
        return
    raise AssertionError("缺少来源注册表时应当报错")


def test_host_outside_allowed_hosts_is_problem(tmp_path):
    acquisition = tmp_path / "data" / "acquisition"
    acquisition.mkdir(parents=True)
    (acquisition / "report-directories.v1.json").write_text(
        json.dumps(
            {
                "version": 1,
                "directories": [
                    {
                        "source_id": "s1",
                        "allowed_hosts": ["example.com"],
                        "directory_urls": ["https://other.com/list"],
                        "path_patterns": [],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    report = validate_acquisition_config(tmp_path)
    assert not report.ok
    assert any("不在 allowed_hosts 内" in item.message for item in report.problems)


def test_invalid_regex_is_problem(tmp_path):
    acquisition = tmp_path / "data" / "acquisition"
    acquisition.mkdir(parents=True)
    (acquisition / "report-directories.v1.json").write_text(
        json.dumps(
            {
                "version": 1,
                "directories": [
                    {
                        "source_id": "s1",
                        "allowed_hosts": ["example.com"],
                        "directory_urls": [],
                        "path_patterns": ["([unclosed"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    report = validate_acquisition_config(tmp_path)
    assert not report.ok
    assert any("合法正则" in item.message for item in report.problems)


def test_unknown_screening_status_is_problem(tmp_path):
    acquisition = tmp_path / "data" / "acquisition"
    acquisition.mkdir(parents=True)
    (acquisition / "report-directories.v1.json").write_text(
        json.dumps({"version": 1, "directories": []}), encoding="utf-8"
    )
    (acquisition / "x-seeds.v1.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "policy": "p",
                "sources": [
                    {
                        "source_id": "s1",
                        "url": "https://example.com/a.pdf",
                        "allowed_hosts": ["example.com"],
                        "screening_status": "totally_unknown",
                        "material_type": "fault_report_candidate",
                        "download_enabled": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    report = validate_acquisition_config(tmp_path)
    assert not report.ok
    assert any("screening_status" in item.message for item in report.problems)
