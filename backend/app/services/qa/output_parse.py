"""模型输出解析：容忍围栏/前后缀文字，但只接受含 answer 的 JSON 对象。"""
from __future__ import annotations

import json


def _extract_braced(text: str) -> str | None:
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return None


def parse_model_output(content):
    """返回 dict；纯文本返回值不在此处理（调用方决定）。解析失败抛 ValueError。"""
    if isinstance(content, dict):
        # 形如 {'content': '<json string>'} 的 provider 包装
        inner = content.get("content")
        if isinstance(inner, str) and set(content.keys()) <= {"content", "raw"}:
            return parse_model_output(inner)
        return content
    if not isinstance(content, str):
        raise ValueError("输出必须是 JSON 对象")
    text = content.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        # 去掉首行围栏与末行围栏
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        parsed = json.loads(text)
    except ValueError:
        braced = _extract_braced(text)
        if braced is None:
            raise ValueError("输出不是 JSON 对象") from None
        parsed = json.loads(braced)
    if not isinstance(parsed, dict):
        raise ValueError("输出必须是 JSON 对象")
    return parsed


def output_text(content) -> str:
    """从任意模型输出中取纯文本：JSON 取 answer，纯文本原样，无则空串。"""
    if isinstance(content, dict):
        inner = content.get("content")
        if isinstance(inner, (str, dict)) and set(content.keys()) <= {"content", "raw"}:
            return output_text(inner)
        answer = content.get("answer")
        return answer if isinstance(answer, str) else ""
    if isinstance(content, str):
        stripped = content.strip()
        if stripped.startswith("{") or stripped.startswith("```"):
            try:
                parsed = parse_model_output(content)
            except ValueError:
                return ""
            answer = parsed.get("answer")
            return answer if isinstance(answer, str) else ""
        return content
    return ""
