"""采集管线测试（FR-COL-01~09）。

全部**离线**：用假客户端替代网络，验证策略逻辑而非真实站点行为。
真实站点可用性由 P1 的实测环节验证，不在单元测试里做。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import tempfile

import pytest

from app.domain.collection.config import (
    CollectionConfigError,
    SourceConfig,
    load_registry,
    load_seed_catalog,
)
from app.domain.collection.discover import decode_html, discover_source, extract_links
from app.domain.collection.fetcher import (
    CollectionError,
    Collector,
    HostDeferred,
    RobotsUnavailable,
    canonical_url,
    is_control_path,
    looks_like_pdf,
)
from app.domain.collection.isolation import audit_isolation
from app.domain.collection.quarantine import Quarantine
from app.domain.collection.screen import (
    classify_material,
    detect_multiple_events,
    extract_event_date,
    extract_line_identity,
    group_by_event,
    screen_candidate,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
REGISTRY = PROJECT_ROOT / "data" / "acquisition" / "report-directories.v1.json"


# --------------------------------------------------------------------------
# 假客户端
# --------------------------------------------------------------------------


class FakeResponse:
    def __init__(self, status: int, body: bytes, headers: dict | None = None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}
        self.charset_encoding = None

    def iter_bytes(self, chunk_size: int = 65536):
        yield self._body

    def iter_raw(self, chunk_size: int = 65536):
        yield self._body


class FakeStream:
    """httpx 的 ``stream()`` 返回一个上下文管理器，上面直接带迭代方法。"""

    def __init__(self, response: FakeResponse):
        self.response = response
        self.status_code = response.status_code
        self.headers = response.headers
        self.charset_encoding = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def iter_bytes(self, chunk_size: int = 65536):
        yield self.response._body

    def iter_raw(self, chunk_size: int = 65536):
        yield self.response._body


class FakeClient:
    """按 URL 前缀返回预置响应。记录请求过的 URL。"""

    def __init__(self, responses: dict[str, FakeResponse]):
        self.responses = responses
        self.requested: list[str] = []

    def stream(self, method: str, url: str, headers=None):
        self.requested.append(url)
        for prefix, response in self.responses.items():
            if url.startswith(prefix):
                return FakeStream(response)
        return FakeStream(FakeResponse(404, b"not found"))
    def close(self):
        pass


def _source(**overrides) -> SourceConfig:
    base = dict(
        source_id="test-source",
        heading="测试来源",
        language="zh",
        material_type="safety_notice",
        document_kind="html",
        allowed_hosts=("example.gov.cn",),
        directory_urls=("https://example.gov.cn/list/",),
        path_prefix="/detail/",
        path_patterns=(),
        title_keywords=(),
        title_exclude_keywords=(),
        max_content_bytes=16 * 1024 * 1024,
        detail_page_limit=4,
        attachment_limit=2,
        upgrade_same_host_http=False,
    )
    base.update(overrides)
    return SourceConfig(**base)


# --------------------------------------------------------------------------
# FR-COL-01 来源注册表
# --------------------------------------------------------------------------


def test_registry_is_valid():
    report = load_registry(PROJECT_ROOT)
    assert report.ok, [issue.as_dict() for issue in report.issues]
    assert len(report.sources) >= 11


def test_registry_has_no_duplicate_source_ids():
    data = json.loads(REGISTRY.read_text(encoding="utf-8"))
    ids = [entry["source_id"] for entry in data["directories"]]
    assert len(ids) == len(set(ids))


def test_registry_directory_hosts_are_whitelisted():
    """目录页主机必须在白名单内，否则会越站抓取。"""

    from urllib.parse import urlsplit

    report = load_registry(PROJECT_ROOT)
    for source in report.sources.values():
        for url in source.directory_urls:
            host = (urlsplit(url).hostname or "").lower()
            assert host in source.allowed_hosts, f"{source.source_id}: {url}"


def test_registry_size_limits_within_bounds():
    from app.domain.collection.config import MAX_MAX_CONTENT_BYTES

    report = load_registry(PROJECT_ROOT)
    for source in report.sources.values():
        assert 0 < source.max_content_bytes <= MAX_MAX_CONTENT_BYTES


def test_seed_catalog_shape(tmp_path):
    catalog = {"sources": [{"source_id": "x", "url": "https://example.gov.cn/a.pdf"}]}
    path = tmp_path / "seeds.json"
    path.write_text(json.dumps(catalog), encoding="utf-8")
    assert load_seed_catalog(path)["sources"][0]["source_id"] == "x"

    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"nope": []}), encoding="utf-8")
    with pytest.raises(CollectionConfigError):
        load_seed_catalog(bad)


# --------------------------------------------------------------------------
# FR-COL-03 受控下载
# --------------------------------------------------------------------------


def test_canonical_url_rejects_foreign_host():
    with pytest.raises(CollectionError):
        canonical_url("https://evil.example/a", ("example.gov.cn",))


def test_canonical_url_rejects_non_http_scheme():
    with pytest.raises(CollectionError):
        canonical_url("file:///etc/passwd", ("example.gov.cn",))


def test_size_limit_rejects_oversized_response():
    body = b"x" * 100
    client = FakeClient({"https://example.gov.cn/": FakeResponse(200, body)})
    collector = Collector(_source(), client=client, resolver=lambda host: None)
    with pytest.raises(CollectionError, match="超过允许大小"):
        collector.get("https://example.gov.cn/big", limit=10)


def test_unsupported_content_encoding_is_rejected():
    client = FakeClient(
        {"https://example.gov.cn/": FakeResponse(200, b"x", {"content-encoding": "br"})}
    )
    collector = Collector(_source(), client=client, resolver=lambda host: None)
    with pytest.raises(CollectionError, match="压缩格式"):
        collector.get("https://example.gov.cn/a", limit=1000)


def test_pdf_header_detection():
    assert looks_like_pdf(b"%PDF-1.7 rest")
    assert not looks_like_pdf(b"<html>")


def test_control_paths_are_recognised():
    assert is_control_path("/robots.txt")
    assert is_control_path("/sitemap.xml")
    assert not is_control_path("/detail/1.html")


def test_private_address_is_rejected():
    from app.domain.collection.fetcher import _reject_private_addresses

    with pytest.raises(CollectionError):
        _reject_private_addresses("127.0.0.1")
    with pytest.raises(CollectionError):
        _reject_private_addresses("192.168.1.1")


# --------------------------------------------------------------------------
# FR-COL-07 访问限制
# --------------------------------------------------------------------------


def test_deferred_host_blocks_further_requests():
    """出现 TLS 失败后该主机本轮延期，后续条目不再请求。"""

    client = FakeClient({"https://example.gov.cn/": FakeResponse(200, b"ok")})
    collector = Collector(_source(), client=client, resolver=lambda host: None)
    collector.deferred_hosts.add("example.gov.cn")
    with pytest.raises(HostDeferred):
        collector.get("https://example.gov.cn/a", limit=1000)
    assert client.requested == []


def test_robots_disallowed_path_is_not_requested():
    """robots 禁止的路径根本不请求。"""

    robots = b"User-agent: *\nDisallow: /detail/\n"
    page = b"<html><a href='/detail/1.html'>x</a></html>"
    client = FakeClient(
        {
            "https://example.gov.cn/robots.txt": FakeResponse(200, robots),
            "https://example.gov.cn/list/": FakeResponse(200, page),
        }
    )
    collector = Collector(_source(), client=client, resolver=lambda host: None)
    assert collector.robots_allows("https://example.gov.cn/detail/1.html") is False


def test_robots_server_error_stops_both_attempts():
    """robots 返回 5xx → **无法确认规则**。

    这是 P1-D4 修的核心缺陷：旧实现把「取不到」与「无规则」都缓存成 ``None``，
    而 ``None`` 在缓存分支被解释成「无规则 → 放行」。后果是**第一条被拦、第二条放行**。
    现在两次都必须拦，且第二次不得因为缓存而放行。
    """

    client = FakeClient(
        {"https://example.gov.cn/robots.txt": FakeResponse(500, b"server error")}
    )
    collector = Collector(_source(), client=client, resolver=lambda host: None)

    with pytest.raises(RobotsUnavailable):
        collector.robots_allows("https://example.gov.cn/detail/1.html")
    with pytest.raises(RobotsUnavailable):
        collector.robots_allows("https://example.gov.cn/detail/2.html")

    # robots 只应被请求一次（第二次走「不可确认」的拒绝，不重新联网）。
    assert client.requested.count("https://example.gov.cn/robots.txt") == 1
    # 业务页面**一次都不能请求**。
    assert not any("detail" in url for url in client.requested)


def test_robots_missing_is_allowed():
    """robots.txt 明确不存在（404）→ 站点没有声明限制 → 放行。"""

    client = FakeClient(
        {"https://example.gov.cn/robots.txt": FakeResponse(404, b"not found")}
    )
    collector = Collector(_source(), client=client, resolver=lambda host: None)
    assert collector.robots_allows("https://example.gov.cn/detail/1.html") is True
    assert collector.robots_allows("https://example.gov.cn/detail/2.html") is True


def test_robots_allowed_path_is_allowed():
    """robots 明确允许 → 放行。"""

    client = FakeClient(
        {
            "https://example.gov.cn/robots.txt": FakeResponse(
                200, b"User-agent: *\nAllow: /\n"
            )
        }
    )
    collector = Collector(_source(), client=client, resolver=lambda host: None)
    assert collector.robots_allows("https://example.gov.cn/detail/1.html") is True


def test_robots_html_instead_of_rules_stops():
    """robots 返回 HTML 而非规则 → 无法确认 → 停止，不放行。"""

    client = FakeClient(
        {
            "https://example.gov.cn/robots.txt": FakeResponse(
                200, b"<!DOCTYPE html><html><body>oops</body></html>"
            )
        }
    )
    collector = Collector(_source(), client=client, resolver=lambda host: None)
    with pytest.raises(RobotsUnavailable):
        collector.robots_allows("https://example.gov.cn/detail/1.html")


def test_crawl_marks_robots_unavailable_and_stops_host():
    """robots 不可确认 → 该主机本轮停止，其余主机照常。"""

    client = FakeClient(
        {
            "https://example.gov.cn/robots.txt": FakeResponse(500, b"err"),
            "https://other.gov.cn/robots.txt": FakeResponse(
                200, b"User-agent: *\nAllow: /\n"
            ),
            "https://other.gov.cn/list/": FakeResponse(
                200, "<a href='/detail/1.html'>事故通报</a>".encode("utf-8")
            ),
        }
    )
    source = _source(directory_urls=("https://example.gov.cn/list/",))
    collector = Collector(source, client=client, resolver=lambda host: None)
    result = discover_source(collector, source, max_pages=2)

    assert result.candidates == []
    assert any("robots" in err["error"].lower() for err in result.errors)


# --------------------------------------------------------------------------
# FR-COL-02 目录发现
# --------------------------------------------------------------------------


def test_extract_links_skips_hidden_and_keeps_text():
    html = """
    <html><body>
      <script>var a='/bad';</script>
      <a href="/detail/1.html" title="事故通报">事故通报标题</a>
      <a href="/other/2.html">无关</a>
    </body></html>
    """
    links = extract_links(html)
    urls = [link.url for link in links]
    assert "/detail/1.html" in urls
    assert "/other/2.html" in urls
    detail = next(link for link in links if link.url == "/detail/1.html")
    assert detail.title == "事故通报"


def _fake_client(pages: dict[str, bytes], robots: bytes = b"User-agent: *\nAllow: /\n") -> FakeClient:
    """构造一个假客户端。robots 与业务页面分开响应。"""

    responses = {"https://example.gov.cn/robots.txt": FakeResponse(200, robots)}
    for prefix, body in pages.items():
        responses[prefix] = FakeResponse(200, body)
    return FakeClient(responses)


def test_discover_applies_path_and_title_filters():
    """路径过滤是「前缀 AND 正则」——两者都要满足，导航链接才挡得住。"""

    html = """
    <html><body>
      <a href="/detail/keep.html">事故通报</a>
      <a href="/detail/drop.html">无关内容</a>
      <a href="/elsewhere/x.html">事故通报</a>
      <a href="/detail/nested/deep.html">事故通报</a>
    </body></html>
    """.encode("utf-8")
    client = _fake_client({"https://example.gov.cn/list/": html})
    source = _source(
        title_keywords=("事故通报",),
        path_prefix="/detail/",
        path_patterns=(re.compile(r"/detail/[a-z0-9]+\.html"),),
    )
    collector = Collector(source, client=client, resolver=lambda host: None)
    result = discover_source(collector, source, max_pages=2)

    urls = [item.url for item in result.candidates]
    assert any(url.endswith("/detail/keep.html") for url in urls)
    # 标题不匹配 → 排除。
    assert not any(url.endswith("/detail/drop.html") for url in urls)
    # 前缀不匹配 → 排除。
    assert not any("/elsewhere/" in url for url in urls)
    # 前缀匹配但正则不完整匹配（多一层目录）→ 排除。
    assert not any(url.endswith("/detail/nested/deep.html") for url in urls)


def test_discover_rejects_navigation_links_with_short_titles():
    """标题过短（导航装饰）不得成为候选。"""

    html = b"<html><body><a href='/detail/a.html'>x</a></body></html>"
    client = _fake_client({"https://example.gov.cn/list/": html})
    source = _source(title_keywords=())
    collector = Collector(source, client=client, resolver=lambda host: None)
    result = discover_source(collector, source, max_pages=2)
    assert result.candidates == []


def test_discover_records_page_failure_without_aborting_batch():
    """目录单页失败要记原因并继续，不中断整批。"""

    client = _fake_client(
        {
            "https://example.gov.cn/ok": "<a href='/detail/1.html'>事故通报</a>".encode("utf-8"),
        }
    )
    # 「bad」页固定返回 500 —— 单独构造一个客户端。
    client.responses["https://example.gov.cn/bad"] = FakeResponse(500, b"err")
    source = _source(
        directory_urls=("https://example.gov.cn/bad", "https://example.gov.cn/ok"),
        title_keywords=(),
    )
    collector = Collector(source, client=client, resolver=lambda host: None)
    result = discover_source(collector, source, max_pages=4)

    assert len(result.candidates) == 1
    assert any(page.get("state") != "ok" for page in result.directory_pages)


def test_decode_html_handles_gbk_charset():
    body = "<html><head><meta charset='gbk'></head><body>中文</body></html>".encode("gbk")
    assert "中文" in decode_html(body, None)


# --------------------------------------------------------------------------
# FR-COL-03/04 隔离落盘与去重
# --------------------------------------------------------------------------


def test_quarantine_dedups_by_content_hash(tmp_path):
    quarantine = Quarantine(root=tmp_path)
    index = quarantine.load_index()
    body = b"%PDF-1.4 content"

    first = quarantine.store("https://example.gov.cn/a", "s", body, "application/pdf", index)
    second = quarantine.store("https://example.gov.cn/b", "s", body, "application/pdf", index)

    assert first.state == "saved"
    assert second.state == "duplicate_content"
    assert first.sha256 == second.sha256
    assert index["by_url"]["https://example.gov.cn/a"]["path"] == index["by_url"][
        "https://example.gov.cn/b"
    ]["path"]


def test_quarantine_reuses_existing_file(tmp_path):
    quarantine = Quarantine(root=tmp_path)
    index = quarantine.load_index()
    body = b"hello"
    first = quarantine.store("https://example.gov.cn/a", "s", body, "text/plain", index)
    again = quarantine.store("https://example.gov.cn/a", "s", body, "text/plain", index)
    assert first.state == "saved"
    assert again.state == "already_saved"


def test_quarantine_keeps_file_when_text_extraction_fails(tmp_path):
    """无法提取文字的原件仍保留原件，不丢弃。"""

    quarantine = Quarantine(root=tmp_path)
    index = quarantine.load_index()
    stored = quarantine.store(
        "https://example.gov.cn/a.pdf", "s", b"%PDF-1.4 broken", "application/pdf", index
    )
    assert (tmp_path / stored.path).is_file()
    assert stored.text_state in {
        "pdftotext_unavailable",
        "pdftotext_failed",
        "extracted",
        "invalid_pdf_header",
    }


# --------------------------------------------------------------------------
# FR-COL-06 筛选与事件归并
# --------------------------------------------------------------------------


def test_material_class_mapping():
    assert classify_material("fault_report_candidate") == "independent_report"
    assert classify_material("background") == "background"
    assert classify_material("safety_notice") == "notice_summary"
    # 未知类型按背景资料处理——宁保守，不虚增事件数。
    assert classify_material("something_unknown") == "background"


def test_extract_event_date():
    assert extract_event_date("2026年4月20日发生故障") == "2026-04-20"
    assert extract_event_date("故障发生在 2026-04-21 ") == "2026-04-21"
    assert extract_event_date("没有日期") is None
    # 非法日期不得被接受。
    assert extract_event_date("2026-13-45") is None


def test_extract_line_identity():
    assert extract_line_identity("110kV双晓786线跳闸") == "110kV双晓786线"
    assert extract_line_identity("没有线路") == ""


def test_detect_multiple_events():
    text = "2026年4月20日某线路跳闸。2026年5月10日另一线路故障停运。"
    assert detect_multiple_events(text) is True
    single = "2026年4月20日某线路跳闸。"
    assert detect_multiple_events(single) is False


def test_background_material_is_not_eligible_for_event():
    result = screen_candidate("https://x/1", "s", "background", "2026年4月20日跳闸")
    assert result.eligible_for_event is False
    assert any("不可作为独立事件来源" in note for note in result.notes)


def test_multi_event_material_is_flagged():
    text = "2026年4月20日线路A跳闸。2026年5月10日线路B故障停运。"
    result = screen_candidate("https://x/1", "s", "safety_notice", text)
    assert result.contains_multiple_events is True
    assert any("拆分" in note for note in result.notes)


def test_event_grouping_merges_same_event_versions():
    text = "2026年4月20日110kV双晓786线跳闸重合闸成功。"
    a = screen_candidate("https://x/a", "s", "safety_notice", text)
    b = screen_candidate("https://x/b", "s", "safety_notice", text)
    groups = group_by_event([a, b])
    assert len(groups) == 1


def test_event_grouping_keeps_different_events_apart():
    a = screen_candidate(
        "https://x/a", "s", "safety_notice", "2026年4月20日110kV双晓786线跳闸。"
    )
    b = screen_candidate(
        "https://x/b", "s", "safety_notice", "2026年4月21日110kV牛仙4A9线跳闸。"
    )
    groups = group_by_event([a, b])
    assert len(groups) == 2


# --------------------------------------------------------------------------
# FR-COL-08 隔离与来源绑定自检
# --------------------------------------------------------------------------


def test_isolation_detects_reserved_source_used_in_development(tmp_path):
    raw = b"original bytes"
    text = b"reading text"

    manifest = {
        "cases": [
            {
                "case_id": "case-1",
                "source_file": "objects/raw.bin",
                "reading_text": "objects/raw.text",
                "source_sha256": hashlib.sha256(raw).hexdigest(),
                "reading_text_sha256": hashlib.sha256(text).hexdigest(),
                "source_url": "https://example.gov.cn/holdout.pdf",
                "source_id": "reserved-1",
                "event_group_id": "grp-1",
            }
        ]
    }
    (tmp_path / "objects").mkdir()
    (tmp_path / "objects" / "raw.bin").write_bytes(raw)
    (tmp_path / "objects" / "raw.text").write_bytes(text)

    reservations = {
        "candidates": [
            {
                "source_id": "reserved-1",
                "url": "https://example.gov.cn/holdout.pdf",
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
        ]
    }
    report = audit_isolation(manifest, reservations, tmp_path)
    assert not report.ok
    codes = {finding.code for finding in report.findings}
    assert "RESERVED_SOURCE_USED_IN_DEVELOPMENT" in codes


def test_isolation_passes_for_clean_manifest(tmp_path):
    raw = b"original bytes"
    text = b"reading text"
    manifest = {
        "cases": [
            {
                "case_id": "case-1",
                "source_file": "objects/raw.bin",
                "reading_text": "objects/raw.text",
                "source_sha256": hashlib.sha256(raw).hexdigest(),
                "reading_text_sha256": hashlib.sha256(text).hexdigest(),
                "source_url": "https://example.gov.cn/dev.pdf",
                "source_id": "dev-1",
                "event_group_id": "grp-1",
            }
        ]
    }
    (tmp_path / "objects").mkdir()
    (tmp_path / "objects" / "raw.bin").write_bytes(raw)
    (tmp_path / "objects" / "raw.text").write_bytes(text)

    report = audit_isolation(manifest, {"candidates": []}, tmp_path)
    assert report.ok
    assert report.checked_cases == 1


def test_isolation_rejects_path_traversal(tmp_path):
    manifest = {
        "cases": [
            {
                "case_id": "case-1",
                "source_file": "../outside.bin",
                "reading_text": "objects/raw.text",
                "source_sha256": "x",
                "reading_text_sha256": "y",
            }
        ]
    }
    report = audit_isolation(manifest, {"candidates": []}, tmp_path)
    assert not report.ok
    assert any(finding.code == "EVIDENCE_PATH_INVALID" for finding in report.findings)

# --------------------------------------------------------------------------
# 回归：审计发现的缺陷逐条锁定
# --------------------------------------------------------------------------


def test_transport_failure_is_a_collection_error():
    """**网络超时必须收敛成本项目的异常类型**。

    原先 ``httpx.TimeoutException`` 被原样重抛，而采集命令只捕获
    ``CollectionError`` 系——于是一个站点超时就会让**整批抓取崩溃退出**，
    隔离区的捕获索引来不及落盘，这一轮的来源留痕全丢。
    """

    import httpx

    from app.domain.collection.fetcher import TransportFailure

    assert issubclass(TransportFailure, CollectionError)
    assert issubclass(TransportFailure, ValueError)


def test_quarantine_keeps_source_id_per_url():
    """**去重时不能把来源弄丢**。

    同一份内容可能来自多个站点（官方站 + 转载站）。
    原先 ``by_hash`` 记录只留第一个来源的 id，``by_url`` 里的
    ``record.get("source_id", source_id)`` 于是**永远返回第一个来源**，
    筛选时按错来源的 ``material_type`` 归类，事件归并跟着错。
    """

    quarantine = Quarantine(root=Path(tempfile.mkdtemp()))
    quarantine.ensure()
    index = quarantine.load_index()

    body = b"same content"
    quarantine.store(
        url="https://a.gov.cn/1.pdf",
        source_id="source-a",
        body=body,
        content_type="application/pdf",
        index=index,
    )
    stored = quarantine.store(
        url="https://b.gov.cn/2.pdf",
        source_id="source-b",
        body=body,
        content_type="application/pdf",
        index=index,
    )

    assert stored.state == "duplicate_content"
    # 每条 URL 必须记着**自己**的来源。
    assert index["by_url"]["https://b.gov.cn/2.pdf"]["source_id"] == "source-b"
    # 全部来源都留痕。
    assert index["by_url"]["https://b.gov.cn/2.pdf"]["source_ids"] == [
        "source-a",
        "source-b",
    ]


def test_isolation_reads_reserved_sources_key():
    """**预留清单用 ``sources`` 键**——审计必须读得到。

    原先只读 ``candidates``，仓库里三个种子文件用的都是 ``sources``，
    于是预留材料数恒为 0，「预留材料有没有混进开发集」这个检查
    **从来没生效过**。
    """

    reservations = {
        "sources": [
            {"source_id": "reserved-1", "url": "https://x.gov.cn/a.pdf"},
            {"source_id": "reserved-2", "url": "https://y.gov.cn/b.pdf"},
        ]
    }
    report = audit_isolation({"cases": []}, reservations, Path(tempfile.mkdtemp()))
    assert report.reserved_sources == 2


def test_reserved_seed_file_is_not_empty():
    """仓库里的预留种子文件必须真的被审计读到。"""

    path = PROJECT_ROOT / "data" / "acquisition" / "reserved-domestic-seeds.v1.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    report = audit_isolation(
        {"cases": []}, data, PROJECT_ROOT
    )
    assert report.reserved_sources == len(data["sources"])


def test_config_reports_bad_limits_instead_of_crashing():
    """**配置里的坏数值要报问题，不能抛栈**。

    原先 ``int(entry.get("max_content_bytes", 默认))`` 遇到显式 ``null``
    会抛 ``TypeError``、遇到字符串会抛 ``ValueError``，而 ``load_registry``
    只捕获 ``JSONDecodeError``——于是配置里一个手误就让整个工具
    带栈回溯地崩掉，而不是报「这个字段不对」。
    """

    import app.domain.collection.config as config_module

    entry = {
        "source_id": "src-bad",
        "allowed_hosts": ["example.gov.cn"],
        "material_type": "safety_notice",
        "document_kind": "html",
        "language": "zh",
        "directory_urls": ["https://example.gov.cn/list/"],
        "max_content_bytes": "not-a-number",
    }
    issues: list = []
    config_module._parse_source(entry, issues)
    assert issues, "字符串形式的上限必须报问题"
    assert any(issue.field == "max_content_bytes" for issue in issues)


def test_empty_title_keyword_does_not_filter_everything():
    """**空关键词按「无此规则」处理**。

    ``"" in lowered`` 恒为真，所以一个空的排除词会让**所有**标题被否；
    一个空的包含词会让**所有**标题通过。都是「配��里多一个逗号，
    产出静悄悄变成零」，而且没有任何诊断。

    本项目的处理是**两层**：配置校验期**报问题**（拒绝启动），
    而 ``matches_title`` 运行时**跳过**空串——这样即使校验被绕过，
    也不会把所有标题静悄悄过滤掉。
    """

    source = _source(title_exclude_keywords=("",), title_keywords=("通报",))
    assert source.matches_title("事故通报") is True

    source_all = _source(title_keywords=("",))
    # 空关键词在运行时被跳过 → 相当于「无包含词规则」→ 全部通过。
    assert source_all.matches_title("任意标题") is True

    # 配置校验期必须报问题。
    import app.domain.collection.config as config_module

    entry = {
        "source_id": "src-bad",
        "allowed_hosts": ["example.gov.cn"],
        "material_type": "safety_notice",
        "document_kind": "html",
        "language": "zh",
        "directory_urls": ["https://example.gov.cn/list/"],
        "title_keywords": ["", "通报"],
    }
    issues: list = []
    config_module._parse_source(entry, issues)
    assert any(issue.field == "title_keywords" for issue in issues)


def test_same_day_in_two_formats_is_one_event():
    """**同一天的两种写法不是两个事件**。

    ``2026年4月20日`` 与 ``2026-04-20`` 是同一天，按原文串比较会数成
    两个日期，一份讲单场事故的材料被判成「可能含多个事件」，
    白白多进人工拆分队列。
    """

    text = "2026年4月20日线路跳闸。报告日期2026-04-20，故障已处理。"
    assert detect_multiple_events(text) is False


def test_two_distinct_events_are_not_merged():
    """**两场不同的事件不能被并成一场**。

    日期相同、过程词相近，但取不到线路身份时，如果硬凑归并键，
    两份材料会得到同一个键，被并成同一个事件。
    """

    first = screen_candidate(
        url="https://x.gov.cn/1",
        source_id="s",
        material_type="fault_report_candidate",
        text="2026年4月20日电网一次跳闸。",
    )
    second = screen_candidate(
        url="https://x.gov.cn/2",
        source_id="s",
        material_type="fault_report_candidate",
        text="2026年4月20日电网二次跳闸。",
    )

    groups = group_by_event([first, second])
    # 线路身份缺失 → 维度不全 → 不做自动归并，各自单独成组。
    assert len(groups) == 2
    assert all(key.startswith("incomplete::") for key in groups)


def test_same_event_in_two_wordings_is_merged():
    """**同一场事件的两种写法要归并成一场**。

    「…跳闸，重合闸成功」与「…故障跳闸」讲的是同一件事。
    原先过程词取**出现顺序**的前三个，两种写法取到不同的词，
    同一事件被拆成两组——事件数虚高，正是这模块最要防的事。
    """

    first = screen_candidate(
        url="https://x.gov.cn/1",
        source_id="s",
        material_type="fault_report_candidate",
        text="2026年4月20日110kV双晓786线跳闸，重合闸成功。",
    )
    second = screen_candidate(
        url="https://x.gov.cn/2",
        source_id="s",
        material_type="fault_report_candidate",
        text="2026年4月20日110kV双晓786线故障跳闸。",
    )

    groups = group_by_event([first, second])
    assert len(groups) == 1


def test_reprint_material_class_is_reachable():
    """**「转载/版本」这一类必须够得着**。

    原先 ``MATERIAL_TYPE_TO_CLASS`` 里没有这个键，``classify_material``
    把它落到 ``background``，「转载材料应归并而非新增事件」这条规则
    成了永远不可能触发的死条款。
    """

    assert classify_material("reprint_or_version") == "reprint_or_version"


def test_canonical_url_keeps_the_port():
    """**归一化 URL 不能把端口丢掉**。

    ``https://example.gov.cn:443/x`` 与 ``https://example.gov.cn:8443/x``
    是两个不同的源，丢掉端口后它们变成同一个 URL，
    隔离区的 ``by_url`` 索引会把两个源混成一条记录。
    """

    assert (
        canonical_url("https://example.gov.cn:8443/a", ("example.gov.cn",))
        == "https://example.gov.cn:8443/a"
    )
