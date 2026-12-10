"""实验台（P9）：语料快照、事件划分、泄漏自检、内部映射与对照实验运行。

对应需求 8.5 节与 NFR-08：

- 固定语料、事件划分、模型参数与方法配置，记录耗时与用量；
- 同一快照可重跑对照组；随机性与外部服务变化如实记录；
- 开发知识库与正式实验快照分开；**未见事件诊断**评测须排除该事件的全部
  报告、附件、转载与派生知识；库内问答与未见事件诊断成绩**分别统计**。

本模块是**离线实验**代码：不调用网络与模型生成，不写产品库。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Iterable, Mapping

from app.domain.qa_regression import (
    NoHitBackend,
    RetrievalBackend,
    run_qa_regression,
)

__all__ = [
    "ExperimentError",
    "IN_DB",
    "UNSEEN",
    "canonical_digest",
    "build_snapshot",
    "split_events",
    "leak_check",
    "check_mapping",
    "run_experiments",
]

IN_DB = "in_db"
UNSEEN = "unseen"


class ExperimentError(RuntimeError):
    """实验输入不合法或不可复现。"""


def canonical_digest(payload: Any) -> str:
    """对 JSON 可序列化内容做稳定摘要（键排序、无多余空白）。"""

    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_json(path: Path) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ExperimentError(f"找不到实验输入：{path}") from exc
    except ValueError as exc:
        raise ExperimentError(f"实验输入不是合法 JSON：{path}：{exc}") from exc


# --------------------------------------------------------------------------
# 语料快照
# --------------------------------------------------------------------------

#: 进入快照的语料文件（相对仓库根）。内容哈希随快照记录。
SNAPSHOT_SOURCES = (
    "data/corpus/inventory.v1.json",
    "data/corpus/qa-regression.v1.json",
    "data/corpus/exposure-baseline.v1.json",
    "data/corpus/extraction-holdout.v1.json",
    "data/corpus/report-source-index.v1.json",
)


def build_snapshot(root: Path, *, config: Mapping[str, Any] | None = None,
                   model: Mapping[str, Any] | None = None,
                   seed: int = 0, release_id: str | None = None) -> dict:
    """构建一次实验快照描述。

    同一输入得到同一 ``snapshot_digest``；任何文件、参数或随机种子变化都会
    改变摘要，因此「同一快照可重跑对照组」可以被验证。

    ``release_id`` 是知识库的活动知识代（可空：离线实验不依赖数据库）。
    """

    root = Path(root)
    files: dict[str, str] = {}
    for relative in SNAPSHOT_SOURCES:
        path = root / relative
        if path.exists():
            files[relative] = _file_sha256(path)
    if not files:
        raise ExperimentError("没有找到任何语料文件，无法构建快照。")

    inventory = _read_json(root / "data/corpus/inventory.v1.json")
    qa = _read_json(root / "data/corpus/qa-regression.v1.json")

    payload = {
        "schema_version": 1,
        "release_id": release_id,
        "inventory_digest": inventory.get("inventory_digest"),
        "qa_dataset_id": qa.get("dataset_id"),
        "files": files,
        "config": dict(config or {}),
        "model": dict(model or {}),
        "seed": int(seed),
    }
    snapshot = dict(payload)
    snapshot["snapshot_digest"] = canonical_digest(payload)
    return snapshot


# --------------------------------------------------------------------------
# 事件划分
# --------------------------------------------------------------------------

def split_events(qa_dataset: Mapping[str, Any],
                 *, holdout_groups: Iterable[str] = (),
                 snapshot: Mapping[str, Any] | None = None) -> dict:
    """把评测分成「库内问答」与「未见事件诊断」两套，成绩分别统计。

    ``holdout_groups`` 是**留出的未见事件**（它们不进入开发知识库）。
    判定依据是事件组 ID：库内 = 全部目标文档都不属于留出事件。
    没有暴露标记的数据集也能用：显式给出的留出清单优先于
    ``development_exposed`` 标记。
    """

    holdout = {str(group) for group in holdout_groups}
    groups = {group.get("event_group_id"): group for group in qa_dataset.get("groups", [])}
    for group_id, group in groups.items():
        if group_id in holdout:
            continue
        if group.get("development_exposed") is False:
            holdout.add(group_id)

    holdout_docs: set[str] = set()
    for group_id in holdout:
        holdout_docs.update(groups.get(group_id, {}).get("document_ids", []))

    partitions: dict[str, list[str]] = {IN_DB: [], UNSEEN: []}
    for example in qa_dataset.get("examples", []):
        targets = set(example.get("target_document_ids") or [])
        group_id = example.get("event_group_id")
        bucket = UNSEEN if (group_id in holdout or targets & holdout_docs) else IN_DB
        partitions[bucket].append(example.get("query_id", ""))

    result = {
        "holdout_event_groups": sorted(holdout),
        "holdout_document_ids": sorted(holdout_docs),
        "partitions": {name: {"count": len(ids), "query_ids": ids}
                       for name, ids in partitions.items()},
        # 两套成绩分别统计（8.5 节要求）；任何合并总分只作补充，不作主指标。
        "scoring": "in_db 与 unseen 分别统计，不合并为主指标",
        "note": ("未见事件在库中无材料，unseen 分区的正确答案应为如实说明材料不足；"
                 "in_db 分区按回归集判定。"),
    }
    if snapshot is not None:
        result["snapshot_digest"] = snapshot.get("snapshot_digest")
    if not holdout:
        result["warning"] = "当前数据集没有未见事件（全部事件都在开发集内），unseen 分区为空。"
    return result


# --------------------------------------------------------------------------
# 泄漏自检（离线，不调用网络与模型）
# --------------------------------------------------------------------------

def leak_check(qa_dataset: Mapping[str, Any], *, holdout_groups: Iterable[str],
               prompt_texts: Iterable[str] = (),
               snapshot_files: Iterable[str] = ()) -> dict:
    """检查留出事件是否泄漏进快照文件、提示词或题目本身。

    四个检查项（对应 8.5 节「排除该事件的全部报告、附件、转载与派生知识」）：

    1. **报告与附件**：留出事件的文档 ID 是否出现在快照语料清单里；
    2. **转载**：留出文档是否被其他事件组的文档清单引用（重复组）；
    3. **派生知识**：留出事件组的题目是否出现在库内分区（划分错误）；
    4. **提示词**：留出文档 ID 是否出现在任何提示词文本里。
    """

    holdout = {str(group) for group in holdout_groups}
    groups = {group.get("event_group_id"): group for group in qa_dataset.get("groups", [])}
    if not holdout <= set(groups):
        unknown = sorted(holdout - set(groups))
        raise ExperimentError(f"未知的留出事件组：{', '.join(unknown)}")

    holdout_docs: set[str] = set()
    for group_id in holdout:
        holdout_docs.update(groups[group_id].get("document_ids", []))

    findings: list[dict] = []

    for relative in snapshot_files:
        name = Path(relative).name
        for doc_id in sorted(holdout_docs):
            if doc_id in name:
                findings.append({"check": "报告与附件",
                                 "detail": f"快照语料 {relative} 含留出文档 {doc_id}"})

    for group_id, group in groups.items():
        if group_id in holdout:
            continue
        shared = holdout_docs & set(group.get("document_ids", []))
        if shared:
            findings.append({"check": "转载",
                             "detail": f"事件组 {group_id} 引用了留出文档 {', '.join(sorted(shared))}"})

    split = split_events(qa_dataset, holdout_groups=holdout)
    unseen_ids = set(split["partitions"][UNSEEN]["query_ids"])
    for example in qa_dataset.get("examples", []):
        query_id = example.get("query_id")
        if example.get("event_group_id") in holdout and query_id not in unseen_ids:
            findings.append({"check": "派生知识",
                             "detail": f"留出事件的题目 {query_id} 没有进入 unseen 分区"})

    prompt_blob = "\n".join(str(text) for text in prompt_texts)
    for doc_id in sorted(holdout_docs):
        if doc_id in prompt_blob:
            findings.append({"check": "提示词", "detail": f"提示词含留出文档 {doc_id}"})

    return {
        "holdout_event_groups": sorted(holdout),
        "holdout_document_ids": sorted(holdout_docs),
        "findings": findings,
        "ok": not findings,
        # 明确记录「没有联网/没有调模型」，避免把静态检查当成动态验证。
        "method": "离线静态检查：不调用网络与模型",
    }


# --------------------------------------------------------------------------
# 内部映射维护（BASE-13 / FR-MAP-01）
# --------------------------------------------------------------------------

def check_mapping(mapping: Mapping[str, Any],
                  source_index: Mapping[str, Any]) -> dict:
    """核对「知识单元 → 原件」内部映射与来源登记一致。

    映射只用于评测、论文分析与质量回归，**不出现在界面与导出**。
    每个条目必须能解析到登记的原件（内容哈希一致）。
    """

    entries = mapping.get("entries", mapping) if isinstance(mapping, Mapping) else {}
    sources = source_index.get("entries", {}) if isinstance(source_index, Mapping) else {}

    problems: list[str] = []
    checked = 0
    for unit_id, entry in entries.items():
        if not isinstance(entry, Mapping):
            problems.append(f"{unit_id}：条目不是对象")
            continue
        if not entry.get("report_internal_id"):
            problems.append(f"{unit_id}：缺少原件内部 ID")
        content = entry.get("content_sha256")
        original = sources.get(unit_id)
        if original is None:
            problems.append(f"{unit_id}：来源登记里找不到该单元")
        elif content and original.get("content_sha256") != content:
            problems.append(f"{unit_id}：内容哈希与来源登记不一致")
        checked += 1

    orphan_sources = sorted(set(sources) - set(entries))
    return {
        "mapping_digest": canonical_digest(entries),
        "entries_checked": checked,
        "orphan_source_entries": orphan_sources,
        "problems": problems,
        "ok": not problems,
    }


# --------------------------------------------------------------------------
# 对照实验与消融
# --------------------------------------------------------------------------

def run_experiments(root: Path, *,
                    configurations: Mapping[str, RetrievalBackend | None] | None = None,
                    snapshot: Mapping[str, Any] | None = None) -> dict:
    """在同一快照上跑多组配置，返回逐组的可比较结果。

    - 每组跑的是**同一批题目**（同一快照），因此分母一致；
    - 每组记录判定分布（耗时与用量由调用方记入配置）；
    - 配置里的后端若是真实模型后端，外部服务变化应写入 ``snapshot['model']``。
    """

    configurations = dict(configurations or {"baseline_no_hit": None})
    if snapshot is None:
        snapshot = build_snapshot(root)
    results: dict[str, Any] = {}
    for name, backend in configurations.items():
        report = run_qa_regression(root, backend or NoHitBackend())
        results[name] = report.as_dict()
    denominators = {name: result["total"] for name, result in results.items()}
    if len(set(denominators.values())) > 1:
        raise ExperimentError(f"各配置的题目分母不一致：{denominators}")
    return {
        "snapshot_digest": snapshot.get("snapshot_digest"),
        "seed": snapshot.get("seed"),
        "model": snapshot.get("model", {}),
        "configurations": results,
        "denominator": next(iter(denominators.values()), 0),
    }
