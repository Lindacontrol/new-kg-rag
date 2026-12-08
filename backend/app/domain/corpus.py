"""种子语料基线：13 份内部报告的可复现校验。

对应路线图 P0 的「数据基线」一项：把已有的 13 份种子报告变成**能跑的校验**，
而不是只躺着几个哈希。

规范化口径（沿用旧项目 ``fenced-page-text-nfkc-casefold-no-whitespace-v1``）：
1. 只取 ``## PDF 第 N 页`` 下的 ```text 逐页正文；
2. 页码必须从 1 开始连续、不重复，否则视为提取产物损坏；
3. 只删除**装饰性页脚**（形如 ``- 12 -`` 的整行），不动任何数值、标点与日期；
4. 规范化 = NFKC + casefold + 去全部空白。

注意：本模块**不联网、不调模型、不连接数据库**，纯本地计算。
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import unicodedata

NORMALIZATION_ID = "fenced-page-text-nfkc-casefold-no-whitespace-v1"

PAGE_PATTERN = re.compile(r"^## PDF 第 ([0-9]+) 页\s*\n+```text\n(.*?)^```[ \t]*$", re.M | re.S)
DECORATIVE_FOOTER = re.compile(r"^\s*-\s*\d+\s*-\s*$", re.M)


class CorpusError(RuntimeError):
    """语料基线校验失败。"""


@dataclass(frozen=True)
class SeedDocument:
    doc_id: str
    markdown_path: Path
    pdf_sha256: str
    markdown_sha256: str
    normalized_text_sha256: str
    pdf_pages: int
    normalized_chars: int
    low_text_pages: tuple[int, ...]


@dataclass(frozen=True)
class SeedCheck:
    doc_id: str
    markdown_sha256_ok: bool
    normalized_sha256_ok: bool
    page_count_ok: bool
    normalized_chars_ok: bool
    expected_chars: int
    actual_chars: int

    @property
    def ok(self) -> bool:
        return (
            self.markdown_sha256_ok
            and self.normalized_sha256_ok
            and self.page_count_ok
            and self.normalized_chars_ok
        )


def read_markdown_text(path: Path) -> str:
    """读取整理稿正文，并把换行统一为 LF。

    整理稿在不同机器上可能是 CRLF（Windows 检出的旧文件尤其如此），
    逐页提取的正则以 ``\\n`` 为准，因此这里统一换行。
    哈希仍按**原始字节**计算，不受此影响。
    """

    return path.read_bytes().decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


def extract_pages(markdown: str) -> list[tuple[int, str]]:
    """从逐页 Markdown 中抽取页面正文。"""

    pages = PAGE_PATTERN.findall(markdown)
    if not pages:
        raise CorpusError("Markdown 没有标准逐页提取文本，须先本机提取并核对。")
    numbers = [int(number) for number, _ in pages]
    if numbers != list(range(1, len(pages) + 1)):
        raise CorpusError("提取页必须从 1 开始连续且不重复。")
    return [(number, text) for number, text in pages]


def normalize_text(markdown: str) -> tuple[str, int]:
    """返回 (规范化文本, 页数)。口径见模块文档。"""

    pages = extract_pages(markdown)
    body = "\n".join(DECORATIVE_FOOTER.sub("", text) for _, text in pages)
    normalized = "".join(unicodedata.normalize("NFKC", body).casefold().split())
    if not normalized:
        raise CorpusError("没有可用于盘点的已提取文本。")
    return normalized, len(pages)


def normalized_sha256(normalized: str) -> str:
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def load_inventory(root: Path) -> dict:
    path = Path(root) / "data" / "corpus" / "inventory.v1.json"
    return json.loads(path.read_text(encoding="utf-8"))


def find_seed_markdown(reports_root: Path, doc_id: str) -> Path | None:
    matches = sorted(Path(reports_root).glob(f"{doc_id}_*.md"))
    return matches[0] if matches else None


def load_seed_documents(root: Path) -> list[SeedDocument]:
    """读取清单并定位每份种子报告的整理稿。"""

    inventory = load_inventory(root)
    reports_root = Path(root) / "internal" / "corpus" / "reports"
    documents: list[SeedDocument] = []
    for entry in inventory["documents"]:
        path = find_seed_markdown(reports_root, entry["doc_id"])
        if path is None:
            raise CorpusError(f"找不到 {entry['doc_id']} 的整理稿：{reports_root}")
        documents.append(
            SeedDocument(
                doc_id=entry["doc_id"],
                markdown_path=path,
                pdf_sha256=entry["pdf_sha256"],
                markdown_sha256=entry["markdown_sha256"],
                normalized_text_sha256=entry["normalized_text_sha256"],
                pdf_pages=int(entry["pdf_pages"]),
                normalized_chars=int(entry["normalized_chars"]),
                low_text_pages=tuple(entry.get("low_text_pages", ())),
            )
        )
    return documents


def check_seed_documents(root: Path) -> list[SeedCheck]:
    """逐份核对 13 份种子的整理稿哈希、规范化哈希、页数与字符数。"""

    results: list[SeedCheck] = []
    for document in load_seed_documents(root):
        raw = document.markdown_path.read_bytes()
        markdown_sha = hashlib.sha256(raw).hexdigest()
        normalized, pages = normalize_text(read_markdown_text(document.markdown_path))
        results.append(
            SeedCheck(
                doc_id=document.doc_id,
                markdown_sha256_ok=markdown_sha == document.markdown_sha256,
                normalized_sha256_ok=(
                    normalized_sha256(normalized) == document.normalized_text_sha256
                ),
                page_count_ok=pages == document.pdf_pages,
                normalized_chars_ok=len(normalized) == document.normalized_chars,
                expected_chars=document.normalized_chars,
                actual_chars=len(normalized),
            )
        )
    return results


def seed_baseline_report(root: Path) -> dict:
    """生成可留档的种子基线报告。"""

    results = check_seed_documents(root)
    inventory = load_inventory(root)
    return {
        "normalization": NORMALIZATION_ID,
        "documents": len(results),
        "pages": sum(entry["pdf_pages"] for entry in inventory["documents"]),
        "passed": sum(1 for item in results if item.ok),
        "failed": [item.doc_id for item in results if not item.ok],
        "details": [
            {
                "doc_id": item.doc_id,
                "markdown_sha256_ok": item.markdown_sha256_ok,
                "normalized_sha256_ok": item.normalized_sha256_ok,
                "page_count_ok": item.page_count_ok,
                "normalized_chars_ok": item.normalized_chars_ok,
                "normalized_chars": item.actual_chars,
                "expected_chars": item.expected_chars,
            }
            for item in results
        ],
    }