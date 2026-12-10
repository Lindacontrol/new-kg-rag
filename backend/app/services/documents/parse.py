"""P4-A: document parsing adapters."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable

from app.services.documents.receive import ReceivedDocument


@dataclass(frozen=True)
class PageBlock:
    page_number: int
    text: str


@dataclass(frozen=True)
class ProcedureClause:
    clause_id: str
    clause_number: str
    chapter_path: str
    text: str
    applies_to: tuple[str, ...] = ()
    page_number: int | None = None


@dataclass(frozen=True)
class ParsedDocument:
    storage_id: str
    document_kind: str
    subdomain: str
    original_filename: str
    sha256: str
    page_count: int
    pages: tuple[PageBlock, ...]
    cleaned_text: str
    procedure_clauses: tuple[ProcedureClause, ...] = ()
    metadata: dict = field(default_factory=dict)


_WHITESPACE_RE = re.compile(r"[ \t]+")
_BLANK_LINES_RE = re.compile(r"\n{3,}")
_PAGE_FOOTER_RE = re.compile(r"^\s*第\s*\d+\s*页\s*$", re.MULTILINE)
_CLAUSE_NUMBER_RE = re.compile(r"^\s*(?:(?:第\s*\d+(?:\.\d+)*\s*[章节条])|(?:\d+(?:\.\d+){1,3}))\s*")
_CHAPTER_RE = re.compile(r"^#{0,3}\s*(第\s*[一二三四五六七八九十百\d]+\s*[章节篇])")
_APPLIES_KEYWORDS = {
    "Line": ("线路", "输电", "导线", "杆塔"),
    "Transformer": ("主变", "变压器", "主变压器"),
    "Breaker": ("断路器", "开关"),
    "CT": ("电流互感器", "CT"),
    "PT": ("电压互感器", "PT"),
}


def _clean_page(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _WHITESPACE_RE.sub(" ", text)
    text = _PAGE_FOOTER_RE.sub("", text)
    lines = [ln.rstrip() for ln in text.split("\n")]
    text = "\n".join(lines)
    text = _BLANK_LINES_RE.sub("\n\n", text)
    return text.strip()


def _clean_full(pages):
    return "\n\n".join(_clean_page(p) for p in pages).strip()


def _infer_applies(text):
    found = []
    for cls, kws in _APPLIES_KEYWORDS.items():
        if any(kw in text for kw in kws):
            found.append(cls)
    return tuple(found)


def _extract_clauses(pages):
    clauses = []
    current_chapter = ""
    idx = 0
    for page_no, raw in enumerate(pages, start=1):
        text = _clean_page(raw)
        for line in text.split("\n"):
            m_ch = _CHAPTER_RE.match(line.strip())
            if m_ch:
                current_chapter = m_ch.group(1).strip()
                continue
            m_cl = _CLAUSE_NUMBER_RE.match(line.strip())
            if m_cl:
                num = m_cl.group(0).strip()
                body = line.strip()[len(num):].strip()
                idx += 1
                clauses.append(
                    ProcedureClause(
                        clause_id="clause:%d" % idx,
                        clause_number=num,
                        chapter_path=current_chapter,
                        text=body,
                        page_number=page_no,
                    )
                )
    return tuple(clauses)


def _build_parsed(doc, clauses=()):
    pages = tuple(PageBlock(page_number=i + 1, text=p) for i, p in enumerate(doc.pages))
    cleaned = _clean_full(doc.pages)
    fixed = []
    for c in clauses:
        applies = c.applies_to or _infer_applies(c.text + " " + c.chapter_path)
        fixed.append(
            ProcedureClause(
                clause_id=c.clause_id,
                clause_number=c.clause_number,
                chapter_path=c.chapter_path,
                text=c.text,
                applies_to=applies,
                page_number=c.page_number,
            )
        )
    return ParsedDocument(
        storage_id=doc.storage_id,
        document_kind=doc.document_kind,
        subdomain=doc.subdomain,
        original_filename=doc.original_filename,
        sha256=doc.sha256,
        page_count=doc.page_count,
        pages=pages,
        cleaned_text=cleaned,
        procedure_clauses=tuple(fixed),
        metadata={"is_duplicate": doc.is_duplicate},
    )


def parse_report(doc):
    return _build_parsed(doc)


def parse_public_case(doc):
    return _build_parsed(doc)


def parse_procedure(doc):
    clauses = _extract_clauses(doc.pages)
    return _build_parsed(doc, clauses=clauses)


def parse_vendor(doc):
    return _build_parsed(doc)


ADAPTERS = {
    "report": parse_report,
    "public_case": parse_public_case,
    "procedure": parse_procedure,
    "vendor": parse_vendor,
}


def parse_document(doc):
    adapter = ADAPTERS.get(doc.document_kind)
    if adapter is None:
        raise ValueError("未知 document_kind：%s" % doc.document_kind)
    return adapter(doc)


__all__ = [
    "ADAPTERS",
    "PageBlock",
    "ParsedDocument",
    "ProcedureClause",
    "parse_document",
    "parse_procedure",
    "parse_public_case",
    "parse_report",
    "parse_vendor",
]
