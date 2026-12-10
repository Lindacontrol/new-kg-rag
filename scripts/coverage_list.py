"""P10 覆盖清单生成（AT-50 / NFR-14）。

从**活动知识代**里实际已发布的知识单元与图谱节点统计各运检子域的材料数，
输出 Markdown 与 JSON。清单只声明**有材料**的子域；没有材料的子域不列。

用法（在仓库根目录执行）：

    py -3.12 scripts/coverage_list.py
    py -3.12 scripts/coverage_list.py --output runtime/coverage/coverage.json
    py -3.12 scripts/coverage_list.py --md 规划/覆盖清单.md --dry-run

数据库不可用时如实报告（退出码 2），不会编造覆盖数据。
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT / "backend",):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))


def collect() -> dict:
    """读取活动代并统计各子域材料。"""

    from app.core.config import get_settings
    from app.core.db import build_engine, session_scope
    from app.repositories.knowledge import KnowledgeRepository

    settings = get_settings()
    engine = build_engine(settings)
    try:
        with session_scope(engine) as connection:
            knowledge = KnowledgeRepository(connection)
            release_id = knowledge.active_release_id()
            if not release_id:
                return {"active_release_id": None, "subdomains": [],
                        "note": "当前没有活动知识代（尚未发布任何知识）。"}
            chunks = knowledge.read_chunks(release_id)
            nodes = knowledge.read_nodes(release_id)
    finally:
        engine.dispose()

    per_subdomain: dict[str, dict] = {}
    unlabeled_nodes = 0

    def bucket(name: str) -> dict:
        return per_subdomain.setdefault(name, {
            "subdomain": name, "chunks": 0, "nodes": 0,
            "documents": set(), "unit_kinds": Counter(), "evidence_levels": Counter(),
        })

    for chunk in chunks:
        if not chunk.subdomain:
            # 没有子域标注的材料不能算作任何子域的覆盖。
            continue
        entry = bucket(chunk.subdomain)
        entry["chunks"] += 1
        entry["unit_kinds"][chunk.unit_kind] += 1
        entry["evidence_levels"][chunk.evidence_level] += 1
        if chunk.document_id:
            entry["documents"].add(chunk.document_id)
    for node in nodes:
        subdomain = str((node.properties or {}).get("subdomain") or "")
        if not subdomain:
            unlabeled_nodes += 1
            continue
        bucket(subdomain)["nodes"] += 1

    subdomains = []
    for entry in sorted(per_subdomain.values(), key=lambda item: item["subdomain"]):
        subdomains.append({
            "subdomain": entry["subdomain"],
            "chunks": entry["chunks"],
            "nodes": entry["nodes"],
            "documents": sorted(entry["documents"]),
            "unit_kinds": dict(sorted(entry["unit_kinds"].items())),
            "evidence_levels": dict(sorted(entry["evidence_levels"].items())),
        })
    return {"active_release_id": release_id, "subdomains": subdomains,
            "unlabeled_nodes": unlabeled_nodes}


def render_markdown(result: dict) -> str:
    now = result.get("generated_at") or ""
    lines = [
        "# 当前覆盖清单（自动生成）",
        "",
        "> 由 `scripts/coverage_list.py` 从活动知识代生成，随材料增减更新。",
        "> 清单是系统能力的**如实描述**，不是预设的验收承诺（BASE-19 / NFR-14）：",
        "> 没有材料的子域不列，也不构成缺陷。",
        "",
        f"- 生成时间：{now}",
        f"- 活动知识代：`{result.get('active_release_id') or '（无）'}`",
        "",
    ]
    if result.get("unlabeled_nodes"):
        lines.extend([f"> 另有 {result['unlabeled_nodes']} 个图谱节点没有子域标注，未计入任何子域。", ""])
    subdomains = result.get("subdomains") or []
    if not subdomains:
        lines.extend(["当前没有已发布材料。", ""])
        return "\n".join(lines)

    lines.extend([
        "## 按子域",
        "",
        "| 运检子域 | 知识单元 | 图谱节点 | 涉及文档 | 覆盖状态 |",
        "| --- | --- | --- | --- | --- |",
    ])
    for entry in subdomains:
        lines.append(
            f"| {entry['subdomain']} | {entry['chunks']} | {entry['nodes']} "
            f"| {len(entry['documents'])} | 有材料 |"
        )
    lines.extend(["", f"已声明覆盖的子域数：**{len(subdomains)}**。", ""])
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path,
                        default=ROOT / "runtime" / "coverage" / "coverage-latest.json")
    parser.add_argument("--md", type=Path, default=None,
                        help="同时写出 Markdown（默认不覆盖 规划/覆盖清单.md）")
    args = parser.parse_args()

    try:
        result = collect()
    except Exception as exc:  # 数据库不可用时如实报告
        print(f"无法读取已发布知识：{exc}", file=sys.stderr)
        return 2
    result["generated_at"] = datetime.now(timezone.utc).isoformat()

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    markdown = render_markdown(result)
    if args.md:
        args.md.parent.mkdir(parents=True, exist_ok=True)
        args.md.write_text(markdown, encoding="utf-8")

    print(f"活动知识代：{result.get('active_release_id') or '（无）'}")
    print(f"有材料的子域：{len(result.get('subdomains') or [])}")
    print(f"记录已写入：{args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
