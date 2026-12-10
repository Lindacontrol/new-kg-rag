"""组装文档导入 / 审核 / 发布工作流。

这是「谁把零件接起来」的唯一位置：解析器、抽取器、发布服务、
候选 → bundle 适配器都在这里按配置实例化。
"""
from __future__ import annotations

from pathlib import Path

from sqlalchemy import text

from app.domain.schema import get_schema
from app.domain.schema_runtime import SchemaRuntime
from app.services.documents.bundle import CandidateBundleBuilder
from app.services.documents.extract import DocumentExtractor
from app.services.documents.parse import parse_document
from app.services.documents.receive import DocumentReceiver
from app.services.documents.workflow import DocumentWorkflow
from app.services.live_projections import build_projections
from app.services.release_service import ReleaseService
from app.web.documents import create_documents_router

__all__ = ["create_documents_router", "build_document_workflow", "runtime_from_settings"]


def schema_hint(runtime: SchemaRuntime) -> str:
    """把配置里的受控词表浓缩成一段提示，抽取时直接使用。

    内容全部来自 schema 配置：新增类型或词项不需要改这里。
    """

    node_types = runtime.schema.node_types()
    primary = [
        name
        for name in ("Event", "Asset", "Observation")
        if name in node_types
    ]
    lines = ["Allowed values:"]
    for name in primary:
        spec = node_types[name]
        lines.append(f"- {name} fields: {', '.join(spec.required_fields)}")
    lines.append(f"- event_kind: {', '.join(runtime.vocab.event_kinds)}")
    lines.append(f"- source_kind: {', '.join(runtime.vocab.source_kinds)}")
    asset_classes = sorted(runtime.schema.asset_class_tree)
    if asset_classes:
        lines.append(f"- asset_class: {', '.join(asset_classes)}")
    features = runtime.features()
    if features:
        lines.append(f"- observation feature_code: {', '.join(sorted(features))}")
    lines.append(
        "- 每条 fact 必须带 fact_state 与 certainty；无法确定取值时 value 为 null、"
        "fact_state 为 unknown、certainty 为 unresolved。"
    )
    return "\n".join(lines)


def runtime_from_settings(settings) -> SchemaRuntime:
    # ``get_schema(root)`` 会在 root 下拼 ``data/schema``，因此传入仓库根；
    # ``schema_root`` 本身是 ``<根>/data/schema``，上溯两级才是仓库根。
    return SchemaRuntime(get_schema(Path(settings.schema_root).parents[1]))


def build_document_workflow(connection, settings) -> DocumentWorkflow:
    """按当前配置组装一个文档工作流。

    投影未配置时 ``build_projections`` 会 fail-closed 抛错；
    这不影响解析、抽取与审核，只有发布会因此被拒绝。
    """

    runtime = runtime_from_settings(settings)

    try:
        projections = build_projections(settings)
    except RuntimeError:
        projections = {}

    release_service = ReleaseService(
        connection.engine,
        runtime,
        connection=connection,
        graph=projections.get("graph"),
        lexical=projections.get("lexical"),
        vector=projections.get("vector"),
    )

    storage_root = Path(settings.runtime_root) / "documents"

    def seen_shas():
        rows = connection.execute(text("SELECT sha256 FROM documents"))
        return [row[0] for row in rows]

    receiver = DocumentReceiver(
        settings=settings, storage_root=storage_root, seen_shas=seen_shas
    )

    # 解析结果缓存：上传时文件已写入受保护目录，提取时按任务重读并解析一次，
    # 审核期间（预览 / 编辑 / 发布）复用同一份解析结果。
    parsed_cache: dict[str, object] = {}

    def parsed_loader(job_id):
        if job_id in parsed_cache:
            return parsed_cache[job_id]
        row = connection.execute(
            text(
                "SELECT d.storage_key, d.filename, d.document_kind, d.subdomain"
                " FROM jobs j JOIN documents d ON d.document_id = j.document_id"
                " WHERE j.job_id = :job"
            ),
            {"job": job_id},
        ).mappings().first()
        if row is None:
            raise KeyError("job not found")
        path = storage_root / row["storage_key"]
        if not path.is_file():
            raise FileNotFoundError(f"原始文件不存在：{path.name}")
        received = DocumentReceiver(
            settings=settings, storage_root=storage_root
        ).receive(
            path.read_bytes(),
            filename=row["filename"],
            document_kind=row["document_kind"],
            subdomain=row["subdomain"],
        )
        parsed = parse_document(received)
        parsed_cache[job_id] = parsed
        return parsed

    return DocumentWorkflow(
        connection,
        extractor=DocumentExtractor(schema_hint=schema_hint(runtime)),
        runtime=runtime,
        release_service=release_service,
        receiver=receiver,
        bundle_builder=CandidateBundleBuilder(runtime=runtime),
        parsed_loader=parsed_loader,
    )
