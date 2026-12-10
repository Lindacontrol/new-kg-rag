"""公开资料采集管线的命令行入口。

四个子命令（对应 P1 阶段出口判据）：

``discover``
    读目录页，列出候选链接。**只列不下载**，用于先看规则是否对。
``crawl``
    读目录页并下载正文，落隔离区。
``fetch-seed``
    按「直链种子清单」下载明确已知的单份材料。
``review-corpus``
    隔离与来源绑定自检。**不联网、不调模型、不写库。**

另有 ``plan`` 子命令：纯离线检查配置，不发任何请求。

所有命令：

- 不调用模型、不写正式库、不写评测集；
- 下载物一律落 ``runtime/acquisition/``（隔离区，不进仓库）；
- 访问限制不绕过。

用法::

    python -m app.cli collection plan
    python -m app.cli collection discover --source nea-safety-archive --run-id nea-preview-01
    python -m app.cli collection crawl --source nea-safety-archive --limit 20 --run-id nea-crawl-01
    python -m app.cli collection fetch-seed --catalog data/acquisition/public-report-seeds.v1.json --apply
    python -m app.cli collection review-corpus --manifest <清单> --reservations <预留>
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import UTC, datetime
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit

from app.core.config import PROJECT_ROOT
from app.domain.collection.config import (
    DEFAULT_MAX_CONTENT_BYTES,
    CollectionConfigError,
    SourceConfig,
    load_registry,
    load_seed_catalog,
)
from app.domain.collection.discover import (
    Candidate,
    discover_attachments,
    discover_source,
)
from app.domain.collection.fetcher import (
    CollectionError,
    Collector,
    HostDeferred,
    RobotsUnavailable,
    canonical_url,
)
from app.domain.collection.isolation import audit_isolation, load_json
from app.domain.collection.quarantine import Quarantine, StoredFile
from app.domain.collection.screen import group_by_event, screen_candidate

ROOT = PROJECT_ROOT
QUARANTINE = ROOT / "runtime" / "acquisition"
RUNS = QUARANTINE / "runs"


def _write_run(run_id: str, payload: dict) -> Path:
    RUNS.mkdir(parents=True, exist_ok=True)
    path = RUNS / f"{run_id}.json"
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return path


def _selected_sources(report, names: list[str]) -> list[SourceConfig]:
    if not names:
        return list(report.sources.values())
    chosen = []
    for name in names:
        if name not in report.sources:
            raise CollectionConfigError(f"未注册的来源：{name}")
        chosen.append(report.sources[name])
    return chosen


def cmd_plan(args: argparse.Namespace) -> int:
    """离线检查配置。不发起任何网络请求。"""

    report = load_registry(ROOT)
    print(f"来源注册表：{len(report.sources)} 个来源")
    for source in sorted(report.sources.values(), key=lambda item: item.source_id):
        print(
            f"  - {source.source_id}: {source.material_type} / {source.document_kind} "
            f"/ 目录 {len(source.directory_urls)} 页 / 上限 {source.max_content_bytes // 1024 // 1024} MiB"
        )
    if not report.ok:
        print(f"\n配置问题 {len(report.issues)} 条：")
        for issue in report.issues:
            print(f"  ! [{issue.source_id}] {issue.field}: {issue.message}")
        return 1
    print("\n配置校验通过。")
    return 0


def cmd_discover(args: argparse.Namespace) -> int:
    """读目录页并列出候选。只列不下载。"""

    report = load_registry(ROOT)
    if not report.ok:
        print("配置校验未通过，拒绝启动：", file=sys.stderr)
        for issue in report.issues:
            print(f"  ! [{issue.source_id}] {issue.field}: {issue.message}", file=sys.stderr)
        return 1

    sources = _selected_sources(report, args.source)
    results = []
    all_candidates: list[Candidate] = []

    for source in sources:
        collector = Collector(source, timeout_seconds=args.timeout_seconds)
        try:
            result = discover_source(collector, source, max_pages=args.max_pages)
        finally:
            collector.close()
        results.append(result.as_dict())
        all_candidates.extend(result.candidates)
        print(
            f"{source.source_id}: 候选 {len(result.candidates)} 条，"
            f"目录页 {len(result.directory_pages)} 个，错误 {len(result.errors)} 条"
        )
        for candidate in result.candidates[: args.show]:
            print(f"    {candidate.url}  {candidate.title[:50]}")

    payload = {
        "version": 1,
        "scope": "collection_discover",
        "started_at": datetime.now(UTC).isoformat(),
        "results": results,
        "candidate_count": len(all_candidates),
    }
    path = _write_run(args.run_id, payload)
    print(f"\n共 {len(all_candidates)} 条候选。执行记录：{path}")
    return 0


def cmd_crawl(args: argparse.Namespace) -> int:
    """读目录页并下载正文，落隔离区。"""

    report = load_registry(ROOT)
    if not report.ok:
        print("配置校验未通过，拒绝启动：", file=sys.stderr)
        return 1

    sources = _selected_sources(report, args.source)
    quarantine = Quarantine(root=QUARANTINE)
    quarantine.ensure()
    index = quarantine.load_index()

    downloaded = 0
    states: Counter[str] = Counter()
    entries: list[dict] = []
    candidate_total = 0

    for source in sources:
        collector = Collector(source, timeout_seconds=args.timeout_seconds)
        try:
            result = discover_source(collector, source, max_pages=args.max_pages)
            candidate_total += len(result.candidates)

            # **两级结构需要各自的下载预算**（FR-COL-02：详情页 → PDF 附件）。
            # 原先两级共用一个 ``--limit`` 计数器，而目录页候选通常远多于
            # 附件数——第一级就把额度用光，第二级（``discover_attachments``）
            # **一次都不会被调用**，两级结构等于没实现。
            # 现在给附件级单独一份预算，两级互不挤占。
            page_budget = args.limit
            attachment_budget = min(
                args.limit, source.attachment_limit
            )

            for candidate in result.candidates:
                if downloaded >= page_budget:
                    break
                try:
                    if not collector.robots_allows(candidate.url):
                        states["robots_disallowed"] += 1
                        continue
                    response = collector.get(candidate.url, source.max_content_bytes)
                    if response.status != 200:
                        states[f"http_{response.status}"] += 1
                        entries.append(
                            {"url": candidate.url, "state": f"http_{response.status}"}
                        )
                        continue
                    stored = quarantine.store(
                        url=candidate.url,
                        source_id=source.source_id,
                        body=response.body,
                        content_type=response.headers.get("content-type", ""),
                        index=index,
                    )
                except HostDeferred as exc:
                    states["host_deferred"] += 1
                    entries.append({"url": candidate.url, "state": "host_deferred", "error": str(exc)})
                    break  # 该主机本轮后续条目延期
                except RobotsUnavailable as exc:
                    # robots 无法确认 → **停止该主机**（FR-COL-07：不绕过）。
                    states["robots_unavailable"] += 1
                    entries.append(
                        {"url": candidate.url, "state": "robots_unavailable", "error": str(exc)}
                    )
                    break
                except CollectionError as exc:
                    states["failed"] += 1
                    entries.append({"url": candidate.url, "state": "failed", "error": str(exc)})
                    continue

                states[stored.state] += 1
                downloaded += 1
                entries.append(stored.as_dict())

            # 两级结构：详情页 → PDF 附件。
            # 附件级用**自己的**预算，不受目录页级消耗影响。
            attachments_downloaded = 0
            if source.attachment_limit > 0:
                for candidate in result.candidates[: source.detail_page_limit]:
                    if attachments_downloaded >= attachment_budget:
                        break
                    try:
                        attachments = discover_attachments(collector, source, candidate.url)
                    except RobotsUnavailable as exc:
                        states["robots_unavailable"] += 1
                        entries.append(
                            {
                                "url": candidate.url,
                                "state": "robots_unavailable",
                                "error": str(exc),
                            }
                        )
                        break
                    except HostDeferred:
                        states["host_deferred"] += 1
                        break
                    for attachment in attachments:
                        if attachments_downloaded >= attachment_budget:
                            break
                        try:
                            if not collector.robots_allows(attachment.url):
                                continue
                            response = collector.get(
                                attachment.url, source.max_content_bytes
                            )
                            if response.status != 200:
                                states[f"http_{response.status}"] += 1
                                continue
                            stored = quarantine.store(
                                url=attachment.url,
                                source_id=source.source_id,
                                body=response.body,
                                content_type=response.headers.get("content-type", ""),
                                index=index,
                            )
                        except HostDeferred:
                            states["host_deferred"] += 1
                            break
                        except RobotsUnavailable as exc:
                            states["robots_unavailable"] += 1
                            entries.append(
                                {
                                    "url": attachment.url,
                                    "state": "robots_unavailable",
                                    "error": str(exc),
                                }
                            )
                            break
                        except CollectionError:
                            states["failed"] += 1
                            continue
                        states[stored.state] += 1
                        downloaded += 1
                        attachments_downloaded += 1
                        entries.append(stored.as_dict())
        finally:
            collector.close()

    quarantine.save_index(index)

    payload = {
        "version": 1,
        "scope": "collection_crawl",
        "started_at": datetime.now(UTC).isoformat(),
        "candidate_total": candidate_total,
        "downloaded": downloaded,
        "states": dict(states),
        "entries": entries,
        "approved_for_knowledge": 0,
        "approved_for_evaluation": 0,
    }
    path = _write_run(args.run_id, payload)

    print(f"候选 {candidate_total} 条，下载 {downloaded} 份")
    for state, count in states.most_common():
        print(f"  {state}: {count}")
    print(f"执行记录：{path}")
    return 0


def _seed_source_config(item: dict, default_kind: str = "report") -> SourceConfig:
    """由**种子条目本身**构造来源配置。

    种子条目与来源注册表里的「目录来源」**不是一回事**：

    - 注册表里的来源 = 「这个站的这个栏目」，有目录页、有过滤规则；
    - 种子条目 = 「**这一份**已核实的材料」，有直链 URL 和自己的
      ``allowed_hosts``。

    原先 ``fetch-seed`` 拿种子的 ``source_id`` 去注册表里查，
    于是**仓库里每一个种子都是 ``unknown_source``**——
    4 条、9 条，一个都下不了：这个命令从来没真正工作过。

    正确做法是：种子自带主机白名单与材料类型，**自己就是来源**。
    目录页为空（不需要发现），路径与标题规则为空（不需要过滤），
    因为直链已经精确到单份材料。
    """

    hosts = tuple(
        sorted({str(host).lower() for host in item.get("allowed_hosts", []) if host})
    )
    material_type = str(item.get("material_type", "accident_investigation"))
    document_kind = str(item.get("document_kind", default_kind))
    return SourceConfig(
        source_id=str(item.get("source_id", "seed")),
        heading=str(item.get("title", "")),
        title=str(item.get("title", "")),
        language="",
        material_type=material_type,
        document_kind=document_kind,
        allowed_hosts=hosts,
        directory_urls=(),
        path_prefix="",
        path_patterns=(),
        title_keywords=(),
        title_exclude_keywords=(),
        max_content_bytes=DEFAULT_MAX_CONTENT_BYTES,
        detail_page_limit=0,
        attachment_limit=0,
        upgrade_same_host_http=False,
    )


def cmd_fetch_seed(args: argparse.Namespace) -> int:
    """按直链种子清单下载明确已知的单份材料。"""

    report = load_registry(ROOT)
    if not report.ok:
        print("配置校验未通过，拒绝启动：", file=sys.stderr)
        return 1

    catalog = load_seed_catalog(args.catalog)
    quarantine = Quarantine(root=QUARANTINE)
    quarantine.ensure()
    index = quarantine.load_index()

    entries = []
    states: Counter[str] = Counter()

    for item in catalog["sources"]:
        source_id = item.get("source_id", "")
        if args.source_id and source_id not in args.source_id:
            continue

        # F20：下载开关与筛选状态**必须在这里生效**。
        # 预留种子文件声明了 ``reserved_only_no_development_admission``，
        # 意思是「这份材料只留给独立测试，开发阶段不许用」——
        # 如果下载器不看这个标记，预留材料就会被拉进开发隔离区，
        # 这道隔离就只剩 JSON 里的一句话了。
        if not item.get("download_enabled", True):
            states["download_disabled"] += 1
            entries.append({"source_id": source_id, "state": "download_disabled"})
            continue

        policy = str(catalog.get("policy") or "")
        screening_status = str(item.get("screening_status") or "")
        if "reserved_only_no_development_admission" in policy:
            states["reserved_for_evaluation_only"] += 1
            entries.append(
                {
                    "source_id": source_id,
                    "state": "reserved_for_evaluation_only",
                    "reason": "该清单声明只供独立评测使用，不得进入开发隔离区",
                }
            )
            continue
        if screening_status == "reserved":
            states["reserved_for_evaluation_only"] += 1
            entries.append(
                {
                    "source_id": source_id,
                    "state": "reserved_for_evaluation_only",
                    "reason": "该材料标记为预留，只供独立评测使用",
                }
            )
            continue

        url = item.get("url", "")
        expected_kind = item.get("expected_kind", "")
        source = _seed_source_config(item)
        if not source.allowed_hosts:
            states["missing_allowed_hosts"] += 1
            entries.append(
                {"source_id": source_id, "state": "missing_allowed_hosts"}
            )
            continue
        try:
            normalized = canonical_url(url, source.allowed_hosts)
        except CollectionError as exc:
            states["host_not_allowed"] += 1
            entries.append({"source_id": source_id, "state": "host_not_allowed", "error": str(exc)})
            continue

        collector = Collector(source, timeout_seconds=args.timeout_seconds)
        try:
            if not collector.robots_allows(normalized):
                states["robots_disallowed"] += 1
                entries.append({"source_id": source_id, "state": "robots_disallowed"})
                continue
            response = collector.get(normalized, source.max_content_bytes)
            if response.status != 200:
                states[f"http_{response.status}"] += 1
                entries.append({"source_id": source_id, "state": f"http_{response.status}"})
                continue
            if expected_kind == "pdf" and not response.body.startswith(b"%PDF-"):
                states["not_pdf"] += 1
                entries.append({"source_id": source_id, "state": "not_pdf"})
                continue
            stored = quarantine.store(
                url=normalized,
                source_id=source_id,
                body=response.body,
                content_type=response.headers.get("content-type", ""),
                index=index,
            )
            states[stored.state] += 1
            entries.append(stored.as_dict())
        except HostDeferred as exc:
            states["host_deferred"] += 1
            entries.append({"source_id": source_id, "state": "host_deferred", "error": str(exc)})
        except RobotsUnavailable as exc:
            states["robots_unavailable"] += 1
            entries.append(
                {"source_id": source_id, "state": "robots_unavailable", "error": str(exc)}
            )
        except CollectionError as exc:
            states["failed"] += 1
            entries.append({"source_id": source_id, "state": "failed", "error": str(exc)})
        finally:
            collector.close()

    quarantine.save_index(index)

    payload = {
        "version": 1,
        "scope": "collection_fetch_seed",
        "started_at": datetime.now(UTC).isoformat(),
        "catalog": str(args.catalog),
        "states": dict(states),
        "entries": entries,
        "approved_for_knowledge": 0,
        "approved_for_evaluation": 0,
    }
    path = _write_run(args.run_id, payload)

    print(f"种子 {len(catalog['sources'])} 条，处理完成")
    for state, count in states.most_common():
        print(f"  {state}: {count}")
    print(f"执行记录：{path}")
    return 0


def cmd_reindex(args: argparse.Namespace) -> int:
    """对隔离区**已保存**的原件重跑文本提取与索引。

    提取逻辑升级后（例如换了解析器），已落盘的原件不必重下——
    重跑提取即可。这条命令**不联网**。
    """

    quarantine = Quarantine(root=QUARANTINE)
    index = quarantine.load_index()
    refreshed = 0
    unchanged = 0

    for sha256, record in list(index["by_hash"].items()):
        path = quarantine.root / record["path"]
        if not path.is_file():
            continue
        stored = StoredFile(
            url=(record.get("urls") or [""])[0],
            source_id=record.get("source_id", ""),
            path=record["path"],
            sha256=sha256,
            size=record.get("size", 0),
            content_type=record.get("content_type", ""),
            extension=record.get("extension", ""),
            state="already_saved",
        )
        before = record.get("text_sha256")
        quarantine._extract_text(stored, index)
        if stored.text_sha256 != before:
            refreshed += 1
        else:
            unchanged += 1

    quarantine.save_index(index)
    print(f"重跑文本提取：更新 {refreshed} 份，未变 {unchanged} 份")
    return 0


def cmd_review_corpus(args: argparse.Namespace) -> int:
    """隔离与来源绑定自检。不联网、不调模型、不写库。"""

    manifest = load_json(args.manifest)
    reservations = load_json(args.reservations) if args.reservations else {"candidates": []}
    report = audit_isolation(manifest, reservations, ROOT)

    print(f"自检 {report.checked_cases} 个案例")
    if report.ok:
        print("未发现开发/测试隔离问题。")
    else:
        print(f"发现 {len(report.findings)} 条问题：")
        for finding in report.findings:
            print(f"  ! [{finding.code}] {finding.subject} {finding.detail}")

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(report.as_dict(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"自检报告：{args.output}")
    return 0 if report.ok else 1


def cmd_screen(args: argparse.Namespace) -> int:
    """对已下载的原件做筛选与事件归并。"""

    quarantine = Quarantine(root=QUARANTINE)
    index = quarantine.load_index()
    report = load_registry(ROOT)

    screened = []
    for url, record in index["by_url"].items():
        source_id = record.get("source_id", "") or index["by_hash"].get(
            record.get("sha256", ""), {}
        ).get("source_id", "")
        source = report.sources.get(source_id)
        material_type = source.material_type if source else "background"
        text = ""
        text_path = record.get("text_path")
        if text_path:
            path = QUARANTINE / text_path
            if path.is_file():
                text = path.read_text(encoding="utf-8", errors="replace")
        screened.append(screen_candidate(url, source_id, material_type, text))

    groups = group_by_event(screened)
    eligible = [item for item in screened if item.eligible_for_event]
    multi = [item for item in screened if item.contains_multiple_events]

    payload = {
        "version": 1,
        "scope": "collection_screen",
        "started_at": datetime.now(UTC).isoformat(),
        "screened": [item.as_dict() for item in screened],
        "eligible_count": len(eligible),
        "multi_event_count": len(multi),
        "group_count": len(groups),
    }
    path = _write_run(args.run_id, payload)

    print(f"筛选 {len(screened)} 条，可作独立事件来源 {len(eligible)} 条")
    print(f"事件分组 {len(groups)} 个，需人工拆分的多事件材料 {len(multi)} 条")
    for item in multi[:10]:
        print(f"  ! 多事件待拆：{item.url}")
    print(f"执行记录：{path}")
    print("\n注意：筛选结果只是人工准入依据，本命令不写图谱、不写评测集。")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="collection", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    plan = sub.add_parser("plan", help="离线检查来源注册表")
    plan.set_defaults(func=cmd_plan)

    for name, help_text in (
        ("discover", "读目录页列出候选（不下载）"),
        ("crawl", "读目录页并下载正文到隔离区"),
    ):
        item = sub.add_parser(name, help=help_text)
        item.add_argument("--source", action="append", default=[])
        item.add_argument("--run-id", default=f"{name}-latest")
        item.add_argument("--limit", type=int, default=20)
        item.add_argument("--max-pages", type=int, default=12)
        item.add_argument("--timeout-seconds", type=float, default=15.0)
        item.add_argument("--show", type=int, default=10)
        item.set_defaults(func=cmd_discover if name == "discover" else cmd_crawl)

    seed = sub.add_parser("fetch-seed", help="按直链种子清单下载")
    seed.add_argument("--catalog", type=Path, required=True)
    seed.add_argument("--source-id", action="append", default=[])
    seed.add_argument("--run-id", default="fetch-seed-latest")
    seed.add_argument("--timeout-seconds", type=float, default=15.0)
    seed.set_defaults(func=cmd_fetch_seed)

    review = sub.add_parser("review-corpus", help="隔离与来源绑定自检")
    review.add_argument("--manifest", type=Path, required=True)
    review.add_argument("--reservations", type=Path)
    review.add_argument("--output", type=Path)
    review.set_defaults(func=cmd_review_corpus)

    screen = sub.add_parser("screen", help="筛选已下载材料并归并事件")
    screen.add_argument("--run-id", default="screen-latest")
    screen.set_defaults(func=cmd_screen)

    reindex = sub.add_parser("reindex", help="重跑隔离区已存原件的文本提取（不联网）")
    reindex.set_defaults(func=cmd_reindex)

    return parser


def main_collection(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except CollectionConfigError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main_collection())
