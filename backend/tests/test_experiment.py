"""P9 实验台：快照可复现、事件划分、泄漏自检、内部映射与对照实验。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.domain.experiment import (
    IN_DB,
    UNSEEN,
    ExperimentError,
    build_snapshot,
    canonical_digest,
    check_mapping,
    leak_check,
    run_experiments,
    split_events,
)

ROOT = Path(__file__).resolve().parents[2]


# --------------------------------------------------------------------------
# 语料快照（NFR-08：同一快照可重跑）
# --------------------------------------------------------------------------


def test_same_inputs_give_same_snapshot_digest():
    first = build_snapshot(ROOT, seed=7, config={"retrieval": "rrf"}, model={"name": "m1"})
    second = build_snapshot(ROOT, seed=7, config={"retrieval": "rrf"}, model={"name": "m1"})
    assert first["snapshot_digest"] == second["snapshot_digest"]
    assert first["files"] and all(len(value) == 64 for value in first["files"].values())


def test_any_parameter_change_changes_digest():
    base = build_snapshot(ROOT, seed=0)
    assert build_snapshot(ROOT, seed=1)["snapshot_digest"] != base["snapshot_digest"]
    assert build_snapshot(ROOT, seed=0, config={"k": 1})["snapshot_digest"] != base["snapshot_digest"]
    assert build_snapshot(ROOT, seed=0, model={"temperature": 0.2})["snapshot_digest"] != base["snapshot_digest"]


def test_snapshot_tracks_release_id():
    snapshot = build_snapshot(ROOT, release_id="rel:abc")
    assert snapshot["release_id"] == "rel:abc"


def test_snapshot_fails_without_corpus(tmp_path):
    with pytest.raises(ExperimentError):
        build_snapshot(tmp_path)


def test_canonical_digest_is_key_order_independent():
    assert canonical_digest({"a": 1, "b": 2}) == canonical_digest({"b": 2, "a": 1})


# --------------------------------------------------------------------------
# 事件划分（库内问答与未见事件分别统计）
# --------------------------------------------------------------------------


def _dataset() -> dict:
    return {
        "groups": [
            {"event_group_id": "g1", "document_ids": ["D1"]},
            {"event_group_id": "g2", "document_ids": ["D2"]},
            {"event_group_id": "g3", "document_ids": ["D3"]},
        ],
        "examples": [
            {"query_id": "q1", "event_group_id": "g1", "target_document_ids": ["D1"]},
            {"query_id": "q2", "event_group_id": "g2", "target_document_ids": ["D2"]},
            {"query_id": "q3", "event_group_id": "g2", "target_document_ids": ["D1", "D2"]},
            {"query_id": "q4", "event_group_id": "g3", "target_document_ids": ["D3"]},
        ],
    }


def test_split_events_separates_in_db_and_unseen():
    split = split_events(_dataset(), holdout_groups=["g3"])
    assert split["partitions"][IN_DB]["query_ids"] == ["q1", "q2", "q3"]
    assert split["partitions"][UNSEEN]["query_ids"] == ["q4"]
    assert split["holdout_document_ids"] == ["D3"]
    assert "分别统计" in split["scoring"]


def test_split_events_without_holdout_warns():
    split = split_events(_dataset())
    assert split["partitions"][UNSEEN]["count"] == 0
    assert "warning" in split


def test_split_events_respects_exposure_flag():
    dataset = _dataset()
    dataset["groups"][2]["development_exposed"] = False
    split = split_events(dataset)
    assert split["holdout_event_groups"] == ["g3"]
    assert split["partitions"][UNSEEN]["query_ids"] == ["q4"]


# --------------------------------------------------------------------------
# 泄漏自检（离线）
# --------------------------------------------------------------------------


def test_leak_check_clean():
    result = leak_check(_dataset(), holdout_groups=["g3"], snapshot_files=["inventory.json"])
    assert result["ok"] is True
    assert result["findings"] == []
    assert "不调用网络与模型" in result["method"]


def test_leak_check_finds_prompt_leak():
    result = leak_check(_dataset(), holdout_groups=["g3"],
                        prompt_texts=["请参考 D3 报告的结论"])
    assert result["ok"] is False
    assert any(item["check"] == "提示词" for item in result["findings"])


def test_leak_check_finds_snapshot_file_leak():
    result = leak_check(_dataset(), holdout_groups=["g3"], snapshot_files=["corpus/D3.pdf"])
    assert any(item["check"] == "报告与附件" for item in result["findings"])


def test_leak_check_finds_reprint():
    dataset = _dataset()
    dataset["groups"][0]["document_ids"] = ["D1", "D3"]  # g1 转载了留出文档
    result = leak_check(dataset, holdout_groups=["g3"])
    assert any(item["check"] == "转载" for item in result["findings"])


def test_leak_check_rejects_unknown_group():
    with pytest.raises(ExperimentError):
        leak_check(_dataset(), holdout_groups=["nope"])


# --------------------------------------------------------------------------
# 内部映射（BASE-13 / FR-MAP-01）
# --------------------------------------------------------------------------


def test_mapping_matches_source_index():
    sources = {"entries": {
        "canonical:u1": {"content_sha256": "a" * 64},
        "canonical:u2": {"content_sha256": "b" * 64},
    }}
    mapping = {"entries": {
        "canonical:u1": {"report_internal_id": "R05", "content_sha256": "a" * 64},
        "canonical:u2": {"report_internal_id": "R06", "content_sha256": "b" * 64},
    }}
    result = check_mapping(mapping, sources)
    assert result["ok"] is True
    assert result["entries_checked"] == 2


def test_mapping_reports_missing_id_hash_mismatch_and_orphans():
    sources = {"entries": {
        "canonical:u1": {"content_sha256": "a" * 64},
        "canonical:u2": {"content_sha256": "b" * 64},
        "canonical:u3": {"content_sha256": "c" * 64},
    }}
    mapping = {"entries": {
        "canonical:u1": {"content_sha256": "a" * 64},               # 缺内部 ID
        "canonical:u2": {"report_internal_id": "R06", "content_sha256": "x" * 64},  # 哈希不一致
        "canonical:u9": {"report_internal_id": "R05"},              # 来源登记里没有
    }}
    result = check_mapping(mapping, sources)
    assert result["ok"] is False
    assert result["orphan_source_entries"] == ["canonical:u3"]
    joined = "\n".join(result["problems"])
    assert "缺少原件内部 ID" in joined
    assert "内容哈希与来源登记不一致" in joined
    assert "来源登记里找不到该单元" in joined


def test_mapping_digest_is_stable():
    sources = {"entries": {}}
    first = check_mapping({"entries": {"u1": {"report_internal_id": "R1"}}}, sources)
    second = check_mapping({"entries": {"u1": {"report_internal_id": "R1"}}}, sources)
    assert first["mapping_digest"] == second["mapping_digest"]


# --------------------------------------------------------------------------
# 对照实验与消融
# --------------------------------------------------------------------------


def test_experiments_share_the_same_denominator():
    snapshot = build_snapshot(ROOT)
    result = run_experiments(ROOT, snapshot=snapshot,
                             configurations={"baseline": None})
    assert result["snapshot_digest"] == snapshot["snapshot_digest"]
    assert result["denominator"] == result["configurations"]["baseline"]["total"]
    assert result["denominator"] > 0


def test_experiments_are_deterministic_for_same_snapshot():
    snapshot = build_snapshot(ROOT, seed=3)
    first = run_experiments(ROOT, snapshot=snapshot)
    second = run_experiments(ROOT, snapshot=snapshot)
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
