"""诊断报告导出（P8）：Markdown 与 PDF，且不溯源。

对应 FR-RPT-02 / AT-30：

> 导出 Markdown 与 PDF；导出内容遵循「不溯源」约定，不含原文引用与来源路径。

- 导出只使用**已落库的报告结论**，不读原始文档；
- 所有自由文本在写出前经过 :func:`sanitize`：URL、本地路径、出处/来源/原文
  标记与文档文件名一律替换为「（已隐去）」，而不是报错；
- PDF 用 reportlab 内置的中文 CID 字体（STSong-Light），不依赖外部字体文件。
"""

from __future__ import annotations

from datetime import datetime, timezone
from io import BytesIO
import json
import re
from typing import Any

__all__ = ["sanitize", "render_markdown", "render_pdf", "ExportError"]


class ExportError(RuntimeError):
    """报告内容无法导出。"""


#: 与 ``diagnosis.contracts`` 的不溯源口径一致，另补充文档文件名与章节引用。
_SOURCE_PATTERNS = (
    re.compile(r"https?://\S+", re.I),
    re.compile(r"\bwww\.\S+", re.I),
    re.compile(r"(?:^|\s)(?:[A-Za-z]:[\\/]|\\\\\S+)", re.I),
    re.compile(r"(?:出处|来源|原文)\s*[:：]\s*\S*", re.I),
    re.compile(r"\b[\w\-.]+\.(?:pdf|docx?|json|md|txt|xml|html?)\b", re.I),
)
_REDACTED = "（已隐去）"


def sanitize(text: Any) -> str:
    """去掉原文引用与来源路径。"""

    if text is None:
        return ""
    value = str(text)
    for pattern in _SOURCE_PATTERNS:
        value = pattern.sub(_REDACTED, value)
    return value


def _json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, (str, bytes)):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError) as exc:
            raise ExportError(f"报告内容不是合法 JSON：{exc}") from exc
        if isinstance(parsed, dict):
            return parsed
    return {}


def _list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


def _format_time(value: Any) -> str:
    if isinstance(value, datetime):
        moment = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return sanitize(value) if value else "未知"


MODE_LABELS = {"FAULT": "故障诊断", "DEFECT": "缺陷诊断"}
STATUS_LABELS = {"RUNNING": "执行中", "COMPLETE": "已完成",
                 "FAILED": "失败", "CANCELLED": "已取消"}


def render_markdown(report: dict[str, Any]) -> str:
    """把一条 ``diagnosis_reports`` 记录渲染为 Markdown 文本。"""

    output = _json_object(report.get("output"))
    usage = _json_object(report.get("model_usage"))
    mode = str(report.get("mode") or output.get("mode") or "")
    status = str(report.get("status") or "")
    conclusion = _json_object(output.get("conclusion"))

    lines: list[str] = []
    lines.append(f"# 诊断报告 · {MODE_LABELS.get(mode, mode)}")
    lines.append("")
    lines.append(f"- 报告编号：{sanitize(report.get('report_id'))}")
    lines.append(f"- 状态：{STATUS_LABELS.get(status, status)}")
    lines.append(f"- 创建时间：{_format_time(report.get('created_at'))}")
    title = sanitize(report.get("title"))
    if title:
        lines.append(f"- 标题：{title}")
    if output.get("release_id"):
        lines.append(f"- 知识版本：{sanitize(output.get('release_id'))}")
    if usage:
        lines.append(f"- 模型用量：轮次 {usage.get('rounds', '—')}，工具调用 {usage.get('tool_calls', '—')}")
    lines.append("")

    summary = sanitize(report.get("input_summary"))
    if summary:
        lines.extend(["## 输入摘要", "", summary, ""])

    lines.extend(["## 结论", ""])
    if conclusion.get("summary"):
        lines.append(sanitize(conclusion["summary"]))
    else:
        lines.append("（本次执行没有产出结论。）")
    lines.append("")
    if conclusion.get("insufficient"):
        lines.append("> 证据不足：未给出确定结论。")
        lines.append("")
    note = sanitize(conclusion.get("evidence_level_note"))
    if note:
        lines.extend([f"> 证据等级说明：{note}", ""])

    if mode == "DEFECT" or conclusion.get("grade") or conclusion.get("grade_unavailable_reason"):
        grade = sanitize(conclusion.get("grade")) or "未给出等级"
        lines.append(f"**等级建议**：{grade}")
        if not conclusion.get("grade"):
            reason = sanitize(conclusion.get("grade_unavailable_reason"))
            if reason:
                lines.append(f"（{reason}）")
        lines.append("")
        basis = _list(conclusion.get("grade_basis"))
        if basis:
            lines.extend(["等级依据：", "", *[f"- {sanitize(item)}" for item in basis], ""])

    candidates = _list(conclusion.get("candidates")) or _list(conclusion.get("candidate_defect_types"))
    if candidates:
        lines.extend(["## 候选与证据", ""])
        for item in candidates:
            if not isinstance(item, dict):
                continue
            rank = item.get("rank", "?")
            name = sanitize(item.get("name"))
            supporting = _list(item.get("supporting"))
            refuting = _list(item.get("refuting"))
            lines.append(f"### {rank}. {name}")
            lines.append(f"- 支持证据 {len(supporting)} 条，反证 {len(refuting)} 条")
            for evidence in supporting:
                lines.append(f"- 支持：{sanitize(_evidence_text(evidence))}")
            for evidence in refuting:
                lines.append(f"- 反证：{sanitize(_evidence_text(evidence))}")
            lines.append("")

    evidence = _list(output.get("evidence"))
    if evidence:
        lines.extend(["## 证据清单", ""])
        for item in evidence:
            lines.append(f"- {sanitize(_evidence_text(item))}")
        lines.append("")

    inapplicable = _list(output.get("inapplicable_evidence"))
    if inapplicable:
        lines.extend(["## 不适用证据（跨子域，未参与排序）", ""])
        for item in inapplicable:
            lines.append(f"- {sanitize(_evidence_text(item))}")
        lines.append("")

    conflicts = _list(conclusion.get("conflicts")) or _list(output.get("conflicts"))
    if conflicts:
        lines.extend(["## 冲突", "", *[f"- {sanitize(c)}" for c in conflicts], ""])

    missing = _list(conclusion.get("missing_information")) or _list(output.get("missing_information"))
    if missing:
        lines.extend(["## 缺失信息", "", *[f"- {sanitize(m)}" for m in missing], ""])

    advice = _list(conclusion.get("disposal_advice"))
    if advice:
        lines.extend(["## 处置建议", "", *[f"- {sanitize(a)}" for a in advice], ""])

    budget_reason = sanitize(conclusion.get("budget_reason"))
    if budget_reason:
        lines.extend([f"> 预算：{budget_reason}", ""])

    steps = _list(output.get("steps"))
    if steps:
        lines.extend(["## 执行轨迹摘要", ""])
        for step in steps:
            if not isinstance(step, dict):
                continue
            name = sanitize(step.get("step"))
            text_value = sanitize(step.get("summary"))
            reason = sanitize(step.get("reason"))
            lines.append(f"- **{name}**：{text_value}" + (f"（{reason}）" if reason else ""))
        lines.append("")

    error = sanitize(output.get("error"))
    if error:
        lines.extend(["## 错误", "", error, ""])

    lines.append("---")
    lines.append("本报告为辅助分析，仅供参考；现场操作须遵守现行规程。")
    return "\n".join(lines) + "\n"


def _evidence_text(item: Any) -> str:
    if isinstance(item, dict):
        for key in ("summary", "text", "content", "title", "snippet"):
            if item.get(key):
                return str(item[key])
        return "；".join(f"{key}={value}" for key, value in item.items() if value)
    return str(item)


def render_pdf(markdown: str) -> bytes:
    """把 Markdown 渲染成 PDF（A4，中文字体用内置 CID 字体）。"""

    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    font_name = "STSong-Light"
    try:
        pdfmetrics.getFont(font_name)
    except KeyError:
        pdfmetrics.registerFont(UnicodeCIDFont(font_name))

    base = getSampleStyleSheet()["BodyText"]
    body = ParagraphStyle("body", parent=base, fontName=font_name, fontSize=10.5,
                          leading=16)
    heading = ParagraphStyle("heading", parent=body, fontSize=15, leading=22,
                             spaceBefore=8, spaceAfter=4)
    subheading = ParagraphStyle("subheading", parent=body, fontSize=12, leading=18,
                                spaceBefore=6, spaceAfter=3)
    bullet = ParagraphStyle("bullet", parent=body, leftIndent=10)
    quote = ParagraphStyle("quote", parent=body, leftIndent=10, textColor="#555555")

    buffer = BytesIO()
    document = SimpleDocTemplate(buffer, pagesize=A4,
                                leftMargin=18 * mm, rightMargin=18 * mm,
                                topMargin=16 * mm, bottomMargin=16 * mm,
                                title="诊断报告")
    story: list[Any] = []
    for raw in markdown.splitlines():
        line = raw.rstrip()
        if not line.strip():
            story.append(Spacer(1, 4))
            continue
        if line.startswith("# "):
            style, text_value = heading, line[2:]
        elif line.startswith("## "):
            style, text_value = subheading, line[3:]
        elif line.startswith("### "):
            style, text_value = subheading, line[4:]
        elif line.startswith("> "):
            style, text_value = quote, line[2:]
        elif line.startswith("- "):
            style, text_value = bullet, "• " + line[2:]
        elif line.startswith("---"):
            story.append(Spacer(1, 6))
            continue
        else:
            style, text_value = body, line
        story.append(Paragraph(_escape(text_value), style))
    document.build(story)
    return buffer.getvalue()


def _escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
