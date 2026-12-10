"""受控 HTTP 采集器。

对应 FR-COL-03 / FR-COL-04 / FR-COL-07。这是对外部网络唯一的出入口，
所有约束都落在这里，不散落到各调用点：

**访问控制不被绕过**

- 只允许配置白名单内的主机（:func:`_check_host`）。
- 遵守 ``robots.txt``；被禁止的路径**根本不请求**。
- 同主机请求之间保持访问间隔；``robots`` 声明的间隔更长时取更长者。
- 站点声明的抓取间隔超过 15 秒、或请求频率无法确认时，**停止自动采集**——
  不猜、不降级、不绕过。

**响应不被误收**

- 单份材料有大小上限，**压缩传输字节数与解压后字节数都受限**。
- 拒绝截断响应、拒绝 gzip 串接（多个成员拼接）、拒绝尾部多余数据。
- 只接受 ``identity`` / ``none`` / ``gzip`` 三种内容编码。
- PDF 校验文件头后才算有效原件。

**失败不掩盖**

- 同一主机出现 401/403/429 或 TLS 校验失败后，该主机本轮**后续条目延期**，
  不重试压制、不绕行。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import ipaddress
import re
import socket
import time
from typing import Callable
from urllib.parse import urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser
import zlib

import httpx

USER_AGENT = "GridInsightCollector/0.1"
MAX_ROBOTS_BYTES = 256 * 1024
MAX_DIRECTORY_BYTES = 2 * 1024 * 1024
DEFAULT_DELAY_SECONDS = 2.0
MAX_ACCEPTED_DELAY_SECONDS = 15.0

_PDF_MAGIC = b"%PDF-"
_PERCENT = re.compile(r"%([0-9a-fA-F]{2})")
_UNRESERVED = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._~"
)
_BAD_ESCAPE = re.compile(r"%(?:2f|5c|25)|%(?![0-9a-f]{2])", re.I)
_CONTROL_PATH = re.compile(
    r"(?:robots\.txt|sitemaps?(?:[-_.][^/]*)?|(?:atom|rss|feeds?)(?:\.[^/]*)?)\Z", re.I
)


class CollectionError(ValueError):
    """采集被策略或响应限制拒绝。"""


class HostDeferred(CollectionError):
    """该主机本轮延期（出现访问限制或 TLS 失败）。"""


class CollectionStorageError(CollectionError):
    """本地存储或完整性失败——与站点/网络故障区分开。"""


class TransportFailure(CollectionError):
    """网络传输层失败：超时、连接失败、传输中断。

    **必须是 :class:`CollectionError` 的子类**。这一点不是分类洁癖，
    而是采集命令的容错边界：命令只捕获 ``CollectionError`` 系
    （外加 ``HostDeferred`` / ``RobotsUnavailable``）来决定
    「这一条跳过，继续下一条」。

    原先这里直接重抛 ``httpx.TimeoutException`` 等原生异常，
    结果是**一个站点的超时就会让整批抓取崩溃退出**——
    隔离区的捕获索引来不及落盘，这一整轮的来源留痕就没了。
    把网络异常收敛成本项目的异常类型，才谈得上「逐条容错」。
    """

    #: 失败分类，写进请求留痕的 ``error`` 字段。
    kind: str = "transport_failed"


class RobotsUnavailable(CollectionError):
    """robots.txt 无法确认（服务器出错、TLS 失败、编码不明等）。

    这与「robots 禁止」是**两回事**：禁止是站点的明确表态，取不到是**无法确认**。
    两者都不得放行，但处理方式不同——禁止是正常结果，取不到是异常，
    因此取不到时**抛错停止**而不是静默跳过（FR-COL-07：不绕过访问控制）。
    """


class _NoRules:
    """哨兵：robots.txt 明确不存在（404/410），即该站点没有限制。"""

    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return "<NO_RULES>"


class _Unavailable:
    """哨兵：robots.txt **无法确认**（服务器出错、编码不明等）。

    一旦确认无法确认，本轮该主机就**不再请求 robots、也不放行任何路径**——
    既不重复打扰站点，也不因缓存而放行。
    """

    __slots__ = ("reason",)

    def __init__(self, reason: str) -> None:
        self.reason = reason

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"<UNAVAILABLE {self.reason}>"


#: robots.txt 明确不存在——**放行**，且与「取不到」区分开。
NO_RULES = _NoRules()


@dataclass
class RequestRecord:
    """逐请求留痕。区分 robots 阶段与正文阶段。"""

    url: str
    phase: str
    state: str
    http_status: int | None = None
    bytes: int | None = None
    error: str | None = None

    def as_dict(self) -> dict:
        return {
            "url": self.url,
            "phase": self.phase,
            "state": self.state,
            "http_status": self.http_status,
            "bytes": self.bytes,
            "error": self.error,
        }


@dataclass
class Response:
    status: int
    headers: dict
    body: bytes
    charset: str | None


@dataclass
class Collector:
    """按来源配置工作的采集器。

    ``client`` / ``resolver`` / ``sleep`` / ``clock`` 可注入，便于离线测试。
    """

    source: object
    client: httpx.Client | None = None
    resolver: Callable[[str | None], None] | None = None
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    timeout_seconds: float = 15.0

    request_log: list[RequestRecord] = field(default_factory=list)
    robots_log: list[RequestRecord] = field(default_factory=list)
    deferred_hosts: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        if self.client is None:
            self.client = httpx.Client(
                timeout=self.timeout_seconds,
                follow_redirects=False,
                trust_env=False,
                headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"},
            )
            self._owns_client = True
        else:
            self._owns_client = False
        if self.resolver is None:
            self.resolver = _reject_private_addresses
        self.delay = DEFAULT_DELAY_SECONDS
        # 缓存值有三种：RobotFileParser（有规则）/ NO_RULES（明确无规则）。
        # 「取不到」不入缓存——直接抛错停止。
        self._robots_cache: dict[str, RobotFileParser | _NoRules | _Unavailable] = {}
        self._last_request: float | None = None

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    # ---------- URL 与主机 ----------

    def _allowed_hosts(self) -> tuple[str, ...]:
        return tuple(self.source.allowed_hosts)

    def check_host(self, host: str) -> None:
        host = host.lower()
        if host not in self._allowed_hosts():
            raise CollectionError(f"主机不在白名单内：{host}")
        if host in self.deferred_hosts:
            raise HostDeferred(f"主机本轮已延期：{host}")

    # ---------- robots ----------

    def _robots_decision(self, url: str) -> str:
        """返回 ``allowed`` / ``denied`` / ``no_rules``。

        **三态必须分开**（这正是 P1-D4 修的缺陷）：

        ``no_rules``
            robots.txt **明确不存在**（404/410）——站点没有声明限制，**放行**。
        ``denied``
            robots.txt **成功取到**，但这条路径被 ``Disallow`` 禁止——**拦截**。
        `` RobotsUnavailable``（抛错）
            robots.txt **取不到或无法确认**（服务器 5xx、TLS 失败、编码不明、
            返回的是网页而不是规则）——**不能当成「没有限制」**。

        旧实现把后两者都缓存成 ``None``，而 ``None`` 在缓存分支里被解释成
        ``no_rules``（放行）。后果是：robots 请求失败时**第一条被拦、第二条开始放行**，
        这正是 FR-COL-07「不绕过访问控制」被违反的形态。

        现在用 :data:`NO_RULES` 哨兵只表示「明确无规则」，
        「取不到」一律抛 :class:`RobotsUnavailable` 停止该主机。
        """

        parts = urlsplit(url)
        origin = urlunsplit((parts.scheme, parts.netloc, "", "", ""))
        if origin not in self._robots_cache:
            robots_url = origin + "/robots.txt"
            try:
                status, _headers, raw, _charset = self._request(robots_url, MAX_ROBOTS_BYTES)
            except HostDeferred:
                # TLS 失败等已在 _request 里把该主机标记为延期，原样上抛。
                raise
            except CollectionError as exc:
                # robots 取不到 → **无法确认**，停止该主机，不放行。
                raise self._mark_unavailable(origin, f"robots.txt 无法取得：{exc}") from exc

            if status in {404, 410}:
                # 明确不存在 = 站点没有声明任何限制。
                self._robots_cache[origin] = NO_RULES
                return "no_rules"
            if status != 200:
                # 5xx/403 等：无法确认站点规则，不能当「无规则」放行。
                raise self._mark_unavailable(
                    origin, f"robots.txt 返回 HTTP {status}，无法确认访问规则"
                )
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeError:
                raise self._mark_unavailable(origin, "robots 编码不明确") from None
            head = text[:1000].lower()
            if "<html" in head or "<!doctype" in head:
                raise self._mark_unavailable(origin, "robots 返回网页而非规则")
            rules = RobotFileParser(robots_url)
            rules.parse(text.splitlines())
            delay = rules.crawl_delay(USER_AGENT)
            if delay is not None:
                if not 0 <= delay <= MAX_ACCEPTED_DELAY_SECONDS:
                    raise self._mark_unavailable(origin, "站点要求较长抓取间隔")
                self.delay = max(self.delay, delay)
            rate = rules.request_rate(USER_AGENT)
            if rate is not None:
                if rate.requests <= 0 or rate.seconds <= 0:
                    raise self._mark_unavailable(origin, "robots 请求频率无法确认")
                self.delay = max(self.delay, rate.seconds / rate.requests)
            self._robots_cache[origin] = rules
            # 首次取到规则后**同样要判定这条路径是否被允许**——
            # 只在第二次访问时判定会让第一次请求绕过 robots。
            return "allowed" if rules.can_fetch(USER_AGENT, url) else "denied"

        cached = self._robots_cache[origin]
        if isinstance(cached, _Unavailable):
            # 已确认无法确认：本轮不再请求 robots，也**不放行**。
            raise RobotsUnavailable(
                f"{cached.reason}，停止自动采集：{url}"
            )
        if cached is NO_RULES:
            return "no_rules"
        return "allowed" if cached.can_fetch(USER_AGENT, url) else "denied"

    def _mark_unavailable(self, origin: str, reason: str) -> RobotsUnavailable:
        """记录「该主机的 robots 无法确认」并返回可抛出的异常。

        缓存这个状态是为了**不重复请求 robots**（不重复打扰站点），
        同时**保证后续任何路径都不会被放行**。
        """

        self._robots_cache[origin] = _Unavailable(reason)
        return RobotsUnavailable(f"{reason}，停止自动采集")

    def robots_allows(self, url: str) -> bool:
        """robots 是否允许该路径。

        **取不到 robots 时抛 :class:`RobotsUnavailable`**——调用方必须把它
        当作「停止该主机」处理，不得当作「跳过这一条」。
        """

        return self._robots_decision(url) != "denied"

    # ---------- 请求 ----------

    def _request(self, url: str, limit: int) -> tuple[int, dict, bytes, str | None]:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        self.check_host(host)
        self.resolver(parts.hostname)

        if self._last_request is not None:
            self.sleep(max(0.0, self.delay - (self.clock() - self._last_request)))
        self._last_request = self.clock()

        with self.client.stream(
            "GET", url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"}
        ) as response:
            encoding = response.headers.get("content-encoding", "").strip().lower()
            if encoding not in {"", "identity", "none", "gzip"}:
                raise CollectionError(f"不支持该响应压缩格式：{encoding}")
            length = response.headers.get("content-length")
            if length is not None:
                if not length.isdecimal() or int(length) > limit:
                    raise CollectionError("响应长度超过限制或不合法")
            chunks: list[bytes] = []
            total = 0
            wire_total = 0
            decoder = zlib.decompressobj(16 + zlib.MAX_WBITS) if encoding == "gzip" else None
            blocks = response.iter_raw(65536) if decoder else response.iter_bytes(65536)
            try:
                for block in blocks:
                    wire_total += len(block)
                    if decoder is not None and wire_total > limit:
                        raise CollectionError("响应传输正文超过允许大小")
                    decoded = decoder.decompress(block, limit - total + 1) if decoder else block
                    total += len(decoded)
                    if total > limit:
                        raise CollectionError("响应正文超过允许大小")
                    if decoder is not None and decoder.unused_data:
                        raise CollectionError("不接收串接或含尾部数据的 gzip 响应")
                    chunks.append(decoded)
                if decoder is not None and not decoder.eof:
                    raise CollectionError("gzip 响应不完整")
            except zlib.error:
                raise CollectionError("gzip 响应无法可靠解码") from None
            return (
                response.status_code,
                dict(response.headers),
                b"".join(chunks),
                response.charset_encoding,
            )

    def get(self, url: str, limit: int) -> Response:
        """发起一次受控请求，并把结果与失败都记进日志。"""

        parts = urlsplit(url)
        phase = "robots" if parts.path == "/robots.txt" else "content"
        record = RequestRecord(url=url, phase=phase, state="started")
        log = self.robots_log if phase == "robots" else self.request_log
        log.append(record)
        try:
            status, headers, body, charset = self._request(url, limit)
        except httpx.TimeoutException as exc:
            record.state = "failed"
            record.error = "request_timeout"
            raise TransportFailure(f"请求超时：{url}") from exc
        except httpx.ConnectError as exc:
            message = str(exc).lower()
            tls = "certificate_verify_failed" in message or "certificate verify failed" in message
            record.state = "failed"
            record.error = "tls_verification_failed" if tls else "connection_failed"
            if tls:
                self._defer_host(parts.hostname or "")
            raise TransportFailure(f"连接失败：{url}") from exc
        except httpx.HTTPError as exc:
            record.state = "failed"
            record.error = "http_transport_failed"
            raise TransportFailure(f"传输失败：{url}") from exc
        except CollectionError:
            record.state = "stopped"
            record.error = "collection_policy_or_response_limit"
            raise
        else:
            record.state = "completed"
            record.http_status = status
            record.bytes = len(body)
            return Response(status=status, headers=headers, body=body, charset=charset)

    def _defer_host(self, host: str) -> None:
        host = host.lower()
        if host:
            self.deferred_hosts.add(host)


def _reject_private_addresses(host: str | None) -> None:
    """拒绝解析到私网/保留地址的主机（防 SSRF）。"""

    if not host:
        raise CollectionError("URL 缺少主机名")
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise CollectionError(f"主机名无法解析：{host}") from exc
    for info in infos:
        address = info[4][0]
        try:
            parsed = ipaddress.ip_address(address)
        except ValueError:
            continue
        if not parsed.is_global:
            raise CollectionError(f"主机解析到非公网地址，拒绝访问：{host}")


def looks_like_pdf(body: bytes) -> bool:
    return body.startswith(_PDF_MAGIC)


def canonical_url(url: str, allowed_hosts: tuple[str, ...]) -> str:
    """规范化 URL，并校验主机白名单。"""

    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host not in allowed_hosts:
        raise CollectionError(f"主机不在白名单内：{host}")
    if parts.scheme not in {"http", "https"}:
        raise CollectionError(f"不支持的协议：{parts.scheme}")

    def _percent(match: re.Match) -> str:
        char = chr(int(match.group(1), 16))
        return char if char in _UNRESERVED else "%" + match.group(1).upper()

    path = _PERCENT.sub(_percent, parts.path)
    if _BAD_ESCAPE.search(path):
        raise CollectionError(f"URL 路径转义不合法：{url}")
    # **端口必须保留**。``urlunsplit`` 传 ``parts.hostname`` 会丢掉端口，
    # 于是 ``https://example.gov.cn:443/x`` 与 ``https://example.gov.cn:8443/x``
    # 归一化成同一个 URL——两个不同的源在隔离区的 ``by_url`` 索引里
    # 挤成一条记录，第二份材料直接覆盖第一份。
    # 默认端口（http 80 / https 443）仍然省略。
    default_port = {"http": 80, "https": 443}.get(parts.scheme.lower())
    port = parts.port
    if port is not None and port == default_port:
        port = None
    netloc = host if port is None else f"{host}:{port}"
    return urlunsplit((parts.scheme.lower(), netloc, path, parts.query, ""))


def is_control_path(path: str) -> bool:
    """robots / sitemap / feed 之类不该当作候选的路径。"""

    return bool(_CONTROL_PATH.search(path.lower()))
