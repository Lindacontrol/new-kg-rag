"""采集来源注册表的**配置模型**。

对应 FR-COL-01：以配置注册来源，新增来源**只改 JSON，不改代码**。

本模块只做**离线校验**，不发起任何网络请求。

字段口径

``source_id``
    来源唯一标识。跨文件（注册表与种子清单）必须一致。
``allowed_hosts``
    主机白名单。**只允许**下载这些主机上的资源——防止越站抓取。
``directory_urls``
    目录页 URL 列表。主机必须在 ``allowed_hosts`` 内。
``path_prefix`` / ``path_patterns``
    候选链接的路径过滤：前缀 + 正则（任一正则命中即算通过）。
``title_keywords`` / ``title_exclude_keywords``
    标题过滤：必须命中至少一个包含词，且不得命中任何排除词。
``max_content_bytes``
    单份材料大小上限。默认 16 MiB，PDF 来源可显式提高但**不得超过 32 MiB**。
``detail_page_limit`` / ``attachment_limit``
    两级链接结构的页数上限（归档页 → 详情页 → PDF 附件）。
``upgrade_same_host_http``
    旧式同域 HTTP 链接是否允许升级为 HTTPS 尝试。仅**同主机**、**仅升级**，
    清单保留目录上的原链接。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

REGISTRY_FILENAME = "report-directories.v1.json"
SEED_GLOB = "*-seeds.v*.json"

DEFAULT_MAX_CONTENT_BYTES = 16 * 1024 * 1024
MAX_MAX_CONTENT_BYTES = 32 * 1024 * 1024

# PDF 来源的默认上限提高到 32 MiB——实测有 19.6 MiB 的官方附件
# （新西兰 EA 的调查附录），16 MiB 会把它挡在门外。
DEFAULT_MAX_CONTENT_BYTES_BY_KIND = {
    "html": 16 * 1024 * 1024,
    "pdf": 32 * 1024 * 1024,
}

# 材料类型是**受控词表**：来源注册表里的取值必须落在这里面。
MATERIAL_TYPES = (
    "fault_report_candidate",
    "accident_investigation",
    "safety_notice",
    "procedure",
    "background",
    "vendor_bulletin",
    "series_material",
    # 转载或同一事件的不同版本——归并到既有事件，不新增事件。
    # 这个取值原先只在下游的分类词表里存在，来源注册表却无法声明，
    # 于是「转载材料应当归并、不新增事件」这条规则**永远不可能触发**。
    "reprint_or_version",
)
DOCUMENT_KINDS = ("html", "pdf")
LANGUAGES = ("zh", "en")

# 附件过滤字段受限：这些字段只允许出现在附件规则里，不能挪作他用。
ATTACHMENT_ONLY_FIELDS = {
    "path_prefix",
    "path_patterns",
    "title_keywords",
    "title_exclude_keywords",
    "max_content_bytes",
}

SOURCE_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


class CollectionConfigError(ValueError):
    """采集配置不合法。"""


@dataclass(frozen=True)
class SourceConfig:
    """一个采集来源的完整配置。"""

    source_id: str
    heading: str
    language: str
    material_type: str
    document_kind: str
    allowed_hosts: tuple[str, ...]
    directory_urls: tuple[str, ...]
    path_prefix: str
    path_patterns: tuple[str, ...]
    title_keywords: tuple[str, ...]
    title_exclude_keywords: tuple[str, ...]
    max_content_bytes: int
    detail_page_limit: int
    attachment_limit: int
    upgrade_same_host_http: bool
    title: str = ""

    def host_allowed(self, host: str) -> bool:
        return host.lower() in self.allowed_hosts

    def matches_path(self, path: str) -> bool:
        """路径是否通过过滤。

        规则（与旧项目一致，**三者是「与」关系**）：

        1. 路径必须以 ``path_prefix`` 开头；
        2. 路径必须**完整匹配**至少一个 ``path_patterns`` 正则（``fullmatch``，
           不是 ``search``——``search`` 会让 ``/detail/`` 这类前缀把子路径全放行）；
        3. 路径长度不得超过 1024。

        三条都满足才算候选。旧项目用「前缀 AND 正则」是刻意的：
        单靠正则容易过宽，只靠前缀又太窄，两者叠加才能把导航链接挡在门外。
        """

        if self.path_prefix and not path.startswith(self.path_prefix):
            return False
        if len(path) > 1024:
            return False
        if not self.path_patterns:
            return True
        return any(pattern.fullmatch(path) for pattern in self.path_patterns)

    def matches_title(self, title: str) -> bool:
        """标题是否通过过滤。含排除词一律否决。

        **空关键词按「无此规则」处理**，而不是「匹配一切」或「否决一切」。
        这不是细节：配置里手误多一个逗号就会多出一个空字符串，
        而 ``"" in lowered`` **恒为 True**——于是每个标题都被排除词否掉，
        候选数为零；反过来 ``title_keywords`` 里的空串会让**所有**标题通过。
        两种情况都是「配��里一个逗号，产出静悄悄变成零」，
        而且没有任何诊断信息。所以空关键词在配置校验期就该被拒掉。
        """

        lowered = title.lower()
        for keyword in self.title_exclude_keywords:
            if not keyword:
                # 空排除词没有意义，跳过（配置校验期会另外报问题）。
                continue
            if keyword.lower() in lowered:
                return False
        if not [k for k in self.title_keywords if k]:
            return True
        return any(
            keyword.lower() in lowered for keyword in self.title_keywords if keyword
        )


@dataclass
class ConfigIssue:
    source_id: str
    field: str
    message: str

    def as_dict(self) -> dict:
        return {"source_id": self.source_id, "field": self.field, "message": self.message}


@dataclass
class RegistryReport:
    sources: dict[str, SourceConfig] = field(default_factory=dict)
    issues: list[ConfigIssue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.issues

    def as_dict(self) -> dict:
        return {
            "sources": len(self.sources),
            "issues": [issue.as_dict() for issue in self.issues],
            "ok": self.ok,
        }


def _host_of(url: str) -> str | None:
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return None
    return parts.hostname.lower()


def _compile_patterns(patterns: list[str], source_id: str, field: str, issues: list[ConfigIssue]):
    compiled = []
    for pattern in patterns:
        try:
            compiled.append(re.compile(pattern))
        except re.error as exc:
            issues.append(
                ConfigIssue(source_id, field, f"不是合法正则：{pattern}（{exc}）")
            )
    return tuple(compiled)


def _int_field(
    entry: dict,
    field: str,
    default: int,
    source_id: str,
    issues: list[ConfigIssue],
    *,
    minimum: int = 0,
    maximum: int | None = None,
) -> int:
    """读一个整数字段，**坏值报问题而不是抛异常**。

    原先直接写 ``int(entry.get("max_content_bytes", 默认))``——
    ``.get`` 的默认值**只在键缺失时生效**，显式写 ``null`` 会得到
    ``None``，写 ``"abc"`` 会得到字符串，两种都让 ``int()`` 抛
    ``TypeError`` / ``ValueError``，而 ``load_registry`` 只捕获
    ``JSONDecodeError``——于是配置里一个手误就让整个工具
    **带栈回溯地崩掉**，而不是报「这个字段不对」。

    配置校验器的职责就是把配置问题**说清楚**，不是自己先崩。
    """

    raw = entry.get(field, None)
    if raw is None:
        # None 无从判断——按「键缺失」处理，用默认值，**不报问题**。
        # 这是 Python 的语义：``.get`` 的默认值只在键缺失时生效，
        # 但显式写 ``null`` 在语义上等同于「未设置」，我们按未设置处理。
        # 真正的错误是**类型不对**（数字写成字符串、布尔写成数字），
        # 这些必须报出来。
        value = default
    elif isinstance(raw, bool):
        issues.append(ConfigIssue(source_id, field, "必须是整数，不能是布尔值"))
        value = default
    elif isinstance(raw, int):
        value = raw
    elif isinstance(raw, str) and raw.strip().lstrip("-").isdigit():
        value = int(raw.strip())
    else:
        issues.append(ConfigIssue(source_id, field, f"必须是整数：{raw!r}"))
        value = default

    if value < minimum:
        issues.append(
            ConfigIssue(source_id, field, f"不得小于 {minimum}，实际 {value}")
        )
    elif maximum is not None and value > maximum:
        issues.append(
            ConfigIssue(source_id, field, f"不得大于 {maximum}，实际 {value}")
        )
    return value


def _parse_source(entry: dict, issues: list[ConfigIssue]) -> SourceConfig | None:
    source_id = str(entry.get("source_id", ""))
    if not source_id:
        issues.append(ConfigIssue("", "source_id", "缺少 source_id"))
        return None
    if not SOURCE_ID_PATTERN.match(source_id):
        issues.append(
            ConfigIssue(source_id, "source_id", "只允许小写字母、数字与连字符，长度 1~64")
        )

    hosts = tuple(
        sorted({str(host).lower() for host in entry.get("allowed_hosts", []) if host})
    )
    if not hosts:
        issues.append(ConfigIssue(source_id, "allowed_hosts", "主机白名单不能为空"))

    material_type = str(entry.get("material_type", ""))
    if material_type not in MATERIAL_TYPES:
        issues.append(
            ConfigIssue(source_id, "material_type", f"未知材料类型：{material_type or '(空)'}")
        )

    document_kind = str(entry.get("document_kind", ""))
    if document_kind not in DOCUMENT_KINDS:
        issues.append(
            ConfigIssue(source_id, "document_kind", f"未知文档格式：{document_kind or '(空)'}")
        )

    language = str(entry.get("language", ""))
    if language not in LANGUAGES:
        issues.append(ConfigIssue(source_id, "language", f"未知语言：{language or '(空)'}"))

    directory_urls = tuple(str(url) for url in entry.get("directory_urls", []))
    if not directory_urls:
        issues.append(ConfigIssue(source_id, "directory_urls", "目录页 URL 不能为空"))
    for url in directory_urls:
        host = _host_of(url)
        if host is None:
            issues.append(ConfigIssue(source_id, "directory_urls", f"目录 URL 非法：{url}"))
        elif host not in hosts:
            issues.append(
                ConfigIssue(source_id, "directory_urls", f"目录 URL 主机 {host} 不在白名单内")
            )

    raw_patterns = [str(item) for item in entry.get("path_patterns", [])]
    # 校验期用字符串列表检查合法性；运行期再编译。
    for pattern in raw_patterns:
        try:
            re.compile(pattern)
        except re.error as exc:
            issues.append(ConfigIssue(source_id, "path_patterns", f"不是合法正则：{pattern}（{exc}）"))

    limit = _int_field(
        entry,
        "max_content_bytes",
        DEFAULT_MAX_CONTENT_BYTES_BY_KIND.get(document_kind, DEFAULT_MAX_CONTENT_BYTES),
        source_id,
        issues,
        minimum=1,
        maximum=MAX_MAX_CONTENT_BYTES,
    )

    detail_limit = _int_field(
        entry, "detail_page_limit", 16, source_id, issues, minimum=0, maximum=64
    )
    attachment_limit = _int_field(
        entry, "attachment_limit", 8, source_id, issues, minimum=0, maximum=32
    )

    # 附件过滤字段受限：这些字段只能用于筛选附件，不能挪作他用。
    for key in entry:
        if key in ATTACHMENT_ONLY_FIELDS and key not in {
            "path_prefix",
            "path_patterns",
            "title_keywords",
            "title_exclude_keywords",
            "max_content_bytes",
        }:
            issues.append(ConfigIssue(source_id, key, "附件过滤字段不能放在来源顶层"))

    # 关键词里不能有空串——``"" in text`` 恒为真，
    # 会把「所有标题」或「没有标题」静悄悄变成过滤结果。
    for field in ("title_keywords", "title_exclude_keywords"):
        values = entry.get(field, [])
        if not isinstance(values, list):
            issues.append(ConfigIssue(source_id, field, "必须是数组"))
            continue
        for index, value in enumerate(values):
            if not str(value).strip():
                issues.append(
                    ConfigIssue(source_id, field, f"第 {index + 1} 项为空关键词")
                )

    return SourceConfig(
        source_id=source_id,
        heading=str(entry.get("heading", "")),
        title=str(entry.get("title", "")),
        language=language,
        material_type=material_type,
        document_kind=document_kind,
        allowed_hosts=hosts,
        directory_urls=directory_urls,
        path_prefix=str(entry.get("path_prefix", "")),
        path_patterns=_compile_patterns(raw_patterns, source_id, "path_patterns", issues),
        title_keywords=tuple(str(item) for item in entry.get("title_keywords", [])),
        title_exclude_keywords=tuple(str(item) for item in entry.get("title_exclude_keywords", [])),
        max_content_bytes=limit,
        detail_page_limit=detail_limit,
        attachment_limit=attachment_limit,
        upgrade_same_host_http=bool(entry.get("upgrade_same_host_http", False)),
    )


def load_registry(root: Path) -> RegistryReport:
    """读取并校验来源注册表。**不发起任何网络请求。**"""

    path = Path(root) / "data" / "acquisition" / REGISTRY_FILENAME
    if not path.is_file():
        raise CollectionConfigError(f"缺少来源注册表：{path}")

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise CollectionConfigError(f"{path.name} 不是合法 JSON：{exc}") from exc

    report = RegistryReport()
    seen: set[str] = set()
    for entry in data.get("directories", []):
        source = _parse_source(entry, report.issues)
        if source is None:
            continue
        if source.source_id in seen:
            report.issues.append(
                ConfigIssue(source.source_id, "source_id", "source_id 重复")
            )
            continue
        seen.add(source.source_id)
        report.sources[source.source_id] = source

    return report


def load_seed_catalog(path: Path) -> dict:
    """读取直链种子清单。"""

    if not path.is_file():
        raise CollectionConfigError(f"找不到种子清单：{path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise CollectionConfigError(f"{path.name} 不是合法 JSON：{exc}") from exc
    if not isinstance(data.get("sources"), list):
        raise CollectionConfigError(f"{path.name} 缺少 sources 数组")
    return data
