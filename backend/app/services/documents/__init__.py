"""P4-A：文档解析适配器（见 parse.py）。"""
from __future__ import annotations

from app.services.documents.parse import (
    ADAPTERS,
    PageBlock,
    ParsedDocument,
    ProcedureClause,
    parse_document,
    parse_procedure,
    parse_public_case,
    parse_report,
    parse_vendor,
)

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
