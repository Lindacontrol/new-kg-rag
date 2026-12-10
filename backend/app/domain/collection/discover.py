"""目录发现与候选提取。

对应 FR-COL-02：从配置的目录页出发提取候选链接，支持两级结构
（归档页 → 事件详情页 → PDF 附件）。

关键口径

- **目录单页失败不中断整批**：记下原因，继续处理其余可读页面。
- **候选必须同时过三关**：主机白名单 → 路径规则 → 标题规则。
- **详情页与附件各有独立上限**：避免一个站点把整批预算吃光。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from html.parser import HTMLParser
import re
from urllib.parse import unquote, urljoin, urlsplit

from app.domain.collection.fetcher import (
    CollectionError,
    Collector,
    HostDeferred,
    MAX_DIRECTORY_BYTES,
    RobotsUnavailable,
    canonical_url,
    is_control_path,
)

MAX_DIRECTORY_PAGES = 12
MAX_PAGE_LINKS = 4000
MAX_CANDIDATES = 500

_HEADINGS = {"h1", "h2", "h3", "h4"}
_HIDDEN = {"script", "style", "noscript", "template"}
_WHITESPACE = re.compile(r"\s+")


@dataclass
class Link:
    url: str
    title: str
    text: str


@dataclass
class Candidate:
    """一个候选材料。"""

    url: str
    title: str
    source_id: str
    kind: str = "page"  # page | attachment
    origin: str = ""  # 详情页 URL（附件候选时指向来源页）

    def as_dict(self) -> dict:
        return {
            "url": self.url,
            "title": self.title,
            "source_id": self.source_id,
            "kind": self.kind,
            "origin": self.origin,
        }


@dataclass
class DiscoveryResult:
    source_id: str
    candidates: list[Candidate] = field(default_factory=list)
    directory_pages: list[dict] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "source_id": self.source_id,
            "candidates": [item.as_dict() for item in self.candidates],
            "candidate_count": len(self.candidates),
            "directory_pages": self.directory_pages,
            "errors": self.errors,
        }


class _LinkParser(HTMLParser):
    """抽取页面里的链接与标题。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[Link] = []
        self._stack: list[tuple[str, dict]] = []
        self._current: dict | None = None
        self._in_hidden = 0
        self._text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _HIDDEN:
            self._in_hidden += 1
            return
        if self._in_hidden:
            return
        mapping = {key: (value or "") for key, value in attrs}
        if tag == "a" and mapping.get("href"):
            self._current = {"href": mapping["href"], "title": mapping.get("title", "")}
            self._text_parts = []
        elif tag in _HEADINGS:
            self._stack.append((tag, mapping))

    def handle_endtag(self, tag: str) -> None:
        if tag in _HIDDEN:
            self._in_hidden = max(0, self._in_hidden - 1)
            return
        if self._in_hidden:
            return
        if tag == "a" and self._current is not None:
            text = _WHITESPACE.sub(" ", "".join(self._text_parts)).strip()
            title = self._current["title"] or text
            self.links.append(
                Link(url=self._current["href"], title=title.strip(), text=text)
            )
            self._current = None
            self._text_parts = []
        elif tag in _HEADINGS and self._stack and self._stack[-1][0] == tag:
            self._stack.pop()

    def handle_data(self, data: str) -> None:
        if self._in_hidden:
            return
        if self._current is not None:
            self._text_parts.append(data)
        elif self._stack:
            self._stack[-1][1]["text"] = self._stack[-1][1].get("text", "") + data


def extract_links(html: str) -> list[Link]:
    parser = _LinkParser()
    parser.feed(html)
    parser.close()
    return parser.links


class _TextParser(HTMLParser):
    """抽取正文段落（用于 HTML 阅读辅助文本）。

    只取 ``<p>``、``<div>``、``<li>``、``<td>``、``<h1>``~``<h6>`` 里的文字，
    跳过脚本、样式与导航容器。**正文段落**才是材料内容——
    只抽链接文字会得到「首页」这种无信息量的结果。
    """

    _BLOCK = {"p", "div", "li", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6", "br"}
    _SKIP = {"script", "style", "noscript", "template", "head", "svg"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: list[str] = []
        self._buffer: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in self._SKIP:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag in self._BLOCK:
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth:
            return
        if tag in self._BLOCK:
            self._flush()

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        self._buffer.append(data)

    def _flush(self) -> None:
        text = _WHITESPACE.sub(" ", "".join(self._buffer)).strip()
        self._buffer = []
        if text and len(text) >= 4:
            self.lines.append(text)

    def close(self) -> None:
        super().close()
        self._flush()


def extract_text_lines(html: str) -> list[str]:
    """抽出正文行。"""

    parser = _TextParser()
    parser.feed(html)
    parser.close()
    return parser.lines


def decode_html(body: bytes, charset: str | None) -> str:
    """按 HTTP 声明或页面 meta 解码。编码不明确时保守失败。"""

    if charset:
        try:
            return body.decode(charset)
        except (LookupError, UnicodeError):
            pass
    head = body[:4096]
    match = re.search(rb'charset=["\']?([A-Za-z0-9_\-]+)', head, re.I)
    if match:
        try:
            return body.decode(match.group(1).decode("ascii"))
        except (LookupError, UnicodeError):
            pass
    try:
        return body.decode("utf-8")
    except UnicodeError:
        # 常见中文站点用 GBK，但编码不明确时不做猜测——用替换字符继续，
        # 候选标题可能不准，但不会把整页丢掉。
        return body.decode("utf-8", errors="replace")


def _absolute(base: str, href: str) -> str | None:
    try:
        url = urljoin(base, href)
    except ValueError:
        return None
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"}:
        return None
    return url


def discover_source(
    collector: Collector,
    source,
    max_pages: int = MAX_DIRECTORY_PAGES,
) -> DiscoveryResult:
    """抓取目录页并提取候选。"""

    result = DiscoveryResult(source_id=source.source_id)
    seen_urls: set[str] = set()
    seen_candidates: set[str] = set()

    for directory_url in source.directory_urls:
        if len(result.directory_pages) >= max_pages:
            break
        page_record = {"url": directory_url}
        try:
            if not collector.robots_allows(directory_url):
                page_record.update(state="skipped", reason="robots_disallowed")
                result.directory_pages.append(page_record)
                continue
            response = collector.get(directory_url, MAX_DIRECTORY_BYTES)
            page_record["http_status"] = response.status
            if response.status != 200:
                # 非 200 不是成功：状态要如实记为失败，不能标成 ok。
                page_record.update(state="failed", reason=f"http_{response.status}")
                result.directory_pages.append(page_record)
                result.errors.append(
                    {"url": directory_url, "error": f"http_{response.status}"}
                )
                continue
            page_record["state"] = "ok"
            html = decode_html(response.body, response.charset)
            links = extract_links(html)
            page_record["link_count"] = len(links)
        except HostDeferred:
            # 该主机已延期（TLS 失败等）：本主机后续条目都不再请求。
            page_record.update(state="deferred", reason="host_deferred")
            result.directory_pages.append(page_record)
            result.errors.append({"url": directory_url, "error": "host_deferred"})
            break
        except RobotsUnavailable as exc:
            # robots 无法确认 → **停止该主机**，不是跳过这一页。
            page_record.update(state="failed", reason=str(exc))
            result.directory_pages.append(page_record)
            result.errors.append({"url": directory_url, "error": str(exc)})
            break
        except CollectionError as exc:
            # 单页失败不中断整批。
            page_record.update(state="failed", reason=str(exc))
            result.directory_pages.append(page_record)
            result.errors.append({"url": directory_url, "error": str(exc)})
            continue

        for link in links[:MAX_PAGE_LINKS]:
            # 标题长度有界：空标题或超长标题的链接多为导航装饰，不是材料。
            title = link.title.strip()
            if not 2 <= len(title) <= 300 or len(link.url) > 2048:
                continue
            href = link.url.strip()
            if not href or href.startswith("#") or "\\" in href:
                continue
            absolute = _absolute(directory_url, href)
            if absolute is None:
                continue
            try:
                normalized = canonical_url(absolute, source.allowed_hosts)
            except CollectionError:
                continue
            parts = urlsplit(normalized)
            if is_control_path(parts.path):
                continue
            if not source.matches_path(unquote(parts.path)):
                continue
            if not source.matches_title(title):
                continue
            if normalized in seen_candidates:
                continue
            seen_candidates.add(normalized)
            result.candidates.append(
                Candidate(
                    url=normalized,
                    title=title,
                    source_id=source.source_id,
                )
            )
            if len(result.candidates) >= MAX_CANDIDATES:
                break

        result.directory_pages.append(page_record)
        if len(result.candidates) >= MAX_CANDIDATES:
            break

    return result


def discover_attachments(
    collector: Collector,
    source,
    detail_url: str,
    max_attachments: int | None = None,
) -> list[Candidate]:
    """从详情页提取 PDF 附件候选（两级链接的第二级）。"""

    limit = source.attachment_limit if max_attachments is None else max_attachments
    if limit <= 0:
        return []

    try:
        if not collector.robots_allows(detail_url):
            return []
        response = collector.get(detail_url, MAX_DIRECTORY_BYTES)
        if response.status != 200:
            return []
        html = decode_html(response.body, response.charset)
    except (HostDeferred, RobotsUnavailable):
        # robots 无法确认 → 停止该主机；不静默跳过这一条。
        raise
    except CollectionError:
        return []

    found: list[Candidate] = []
    seen: set[str] = set()
    for link in extract_links(html):
        if len(found) >= limit:
            break
        absolute = _absolute(detail_url, link.url)
        if absolute is None:
            continue
        try:
            normalized = canonical_url(absolute, source.allowed_hosts)
        except CollectionError:
            continue
        parts = urlsplit(normalized)
        if not parts.path.lower().endswith(".pdf"):
            continue
        if normalized in seen:
            continue
        seen.add(normalized)
        found.append(
            Candidate(
                url=normalized,
                title=link.title,
                source_id=source.source_id,
                kind="attachment",
                origin=detail_url,
            )
        )
    return found
