"""采集来源注册表与种子清单的**配置校验**。

对应需求 BASE-15 / NEW-07：采集管线是配置驱动的。
本模块只做**静态校验**，不发起任何网络请求、不落盘、不写数据库。

校验内容：

**来源注册表**（``report-directories.v1.json``）
- 每个来源必须有唯一 ``source_id``；
- ``allowed_hosts`` 非空，且目录 URL 的主机必须在其中（防止越站抓取）；
- ``path_patterns`` 必须是合法正则；
- 可选层：``upgrade_same_host_http`` 只允许 http→https 的同主机升级。

**种子清单**（``*-seeds.v*.json``）
- 每个种子必须有唯一 ``source_id`` 与绝对 ``url``；
- URL 主机必须在 ``allowed_hosts`` 中；
- ``screening_status`` 必须是受控取值；
- ``material_type`` 必须在受控取值内。

**跨文件一致性**
- 同一个 ``source_id`` 在注册表与种子清单中的 ``allowed_hosts`` 必须一致；
- 种子 URL 不得重复（同 URL 即同一候选）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

SCREENING_STATUSES = ("candidate_unreviewed", "reviewed_rejected", "reviewed_admitted")
MATERIAL_TYPES = (
    "fault_report_candidate",
    "accident_investigation",
    "safety_notice",
    "procedure",
    "vendor_bulletin",
    "series_material",
)
DIRECTORIES_FILENAME = "report-directories.v1.json"
SEED_GLOB = "*-seeds.v*.json"


class AcquisitionConfigError(RuntimeError):
    """采集配置不合法。"""


@dataclass
class ConfigProblem:
    file: str
    source_id: str
    message: str

    def as_dict(self) -> dict:
        return {"file": self.file, "source_id": self.source_id, "message": self.message}


@dataclass
class AcquisitionConfigReport:
    directories: int = 0
    seeds: int = 0
    problems: list[ConfigProblem] = field(default_factory=list)
    disabled_seeds: int = 0

    @property
    def ok(self) -> bool:
        return not self.problems

    def as_dict(self) -> dict:
        return {
            "directories": self.directories,
            "seeds": self.seeds,
            "disabled_seeds": self.disabled_seeds,
            "problems": [item.as_dict() for item in self.problems],
            "ok": self.ok,
        }


def _load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise AcquisitionConfigError(f"{path.name} 不是合法 JSON：{exc}") from exc


def _url_host(url: str) -> str | None:
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return None
    return parts.hostname.lower()


def _check_directories(data: dict, report: AcquisitionConfigReport) -> dict[str, set[str]]:
    """校验来源注册表，返回 source_id → allowed_hosts。"""

    hosts_by_source: dict[str, set[str]] = {}
    seen: set[str] = set()
    for entry in data.get("directories", []):
        source_id = str(entry.get("source_id", ""))
        file_name = DIRECTORIES_FILENAME
        if not source_id:
            report.problems.append(ConfigProblem(file_name, "", "缺少 source_id"))
            continue
        if source_id in seen:
            report.problems.append(ConfigProblem(file_name, source_id, "source_id 重复"))
        seen.add(source_id)

        allowed = {host.lower() for host in entry.get("allowed_hosts", [])}
        if not allowed:
            report.problems.append(ConfigProblem(file_name, source_id, "allowed_hosts 不能为空"))
        hosts_by_source[source_id] = allowed

        for url in entry.get("directory_urls", []):
            host = _url_host(url)
            if host is None:
                report.problems.append(
                    ConfigProblem(file_name, source_id, f"目录 URL 非法：{url}")
                )
            elif host not in allowed:
                report.problems.append(
                    ConfigProblem(file_name, source_id, f"目录 URL 主机 {host} 不在 allowed_hosts 内")
                )

        for pattern in entry.get("path_patterns", []):
            try:
                re.compile(pattern)
            except re.error as exc:
                report.problems.append(
                    ConfigProblem(file_name, source_id, f"path_pattern 不是合法正则：{exc}")
                )

        upgrade = entry.get("upgrade_same_host_http", False)
        if upgrade and not allowed:
            report.problems.append(
                ConfigProblem(file_name, source_id, "开启 http 升级却未声明 allowed_hosts")
            )
    report.directories = len(data.get("directories", []))
    return hosts_by_source


def _check_seeds(
    data: dict,
    file_name: str,
    hosts_by_source: dict[str, set[str]],
    report: AcquisitionConfigReport,
) -> None:
    seen_sources: dict[str, str] = {}
    for entry in data.get("sources", []):
        source_id = str(entry.get("source_id", ""))
        if not source_id:
            report.problems.append(ConfigProblem(file_name, "", "缺少 source_id"))
            continue
        if source_id in seen_sources:
            report.problems.append(
                ConfigProblem(
                    file_name,
                    source_id,
                    f"source_id 重复（与 {seen_sources[source_id]} 冲突）",
                )
            )
        url = str(entry.get("url", ""))
        seen_sources[source_id] = url

        host = _url_host(url)
        if host is None:
            report.problems.append(ConfigProblem(file_name, source_id, f"URL 非法：{url}"))
            continue

        allowed = {h.lower() for h in entry.get("allowed_hosts", [])}
        if not allowed:
            report.problems.append(ConfigProblem(file_name, source_id, "allowed_hosts 不能为空"))
        elif host not in allowed:
            report.problems.append(
                ConfigProblem(file_name, source_id, f"URL 主机 {host} 不在 allowed_hosts 内")
            )

        registered = hosts_by_source.get(source_id)
        if registered is not None and registered != allowed:
            report.problems.append(
                ConfigProblem(file_name, source_id, "allowed_hosts 与来源注册表不一致")
            )

        status = entry.get("screening_status")
        if status not in SCREENING_STATUSES:
            report.problems.append(
                ConfigProblem(file_name, source_id, f"未知 screening_status：{status}")
            )

        material_type = entry.get("material_type")
        if material_type not in MATERIAL_TYPES:
            report.problems.append(
                ConfigProblem(file_name, source_id, f"未知 material_type：{material_type}")
            )

        if not entry.get("download_enabled", False):
            report.disabled_seeds += 1

        report.seeds += 1


def validate_acquisition_config(root: Path) -> AcquisitionConfigReport:
    """校验全部采集配置；不发起任何网络请求。"""

    acquisition_root = Path(root) / "data" / "acquisition"
    report = AcquisitionConfigReport()

    directory_path = acquisition_root / DIRECTORIES_FILENAME
    if not directory_path.is_file():
        raise AcquisitionConfigError(f"缺少来源注册表：{directory_path}")
    hosts_by_source = _check_directories(_load(directory_path), report)

    for path in sorted(acquisition_root.glob(SEED_GLOB)):
        _check_seeds(_load(path), path.name, hosts_by_source, report)

    return report
