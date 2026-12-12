"""Persistent document import, review and publication workflow."""
from __future__ import annotations

import base64
import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from sqlalchemy import text

from app.services.documents.extract import DocumentExtractor
from app.services.documents.parse import parse_document
from app.services.release_service import ReleaseService, WorkerLease

# 界面用的人类可读阶段名；数据库仍存 PARSE/EXTRACT/REVIEW/PUBLISH。
PHASE_LABELS = {"PARSE": "文档解析", "EXTRACT": "知识抽取", "REVIEW": "人工审核", "PUBLISH": "知识发布"}
STATUS_LABELS = {"QUEUED": "排队中", "RUNNING": "处理中", "WAITING_REVIEW": "待审核",
                "SUCCEEDED": "已发布", "FAILED": "失败", "CANCELLED": "已取消"}


def _now():
    return datetime.now(UTC).replace(tzinfo=None)


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _encode_cursor(created_at, job_id: str) -> str:
    raw = json.dumps({"c": created_at.isoformat(timespec="microseconds"), "j": job_id},
                     separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _decode_cursor(cursor: str):
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        payload = json.loads(raw.decode("utf-8"))
        return datetime.fromisoformat(payload["c"]), str(payload["j"])
    except Exception as exc:
        raise ValueError("任务列表游标无效，请刷新后重试") from exc


def _as_datetime(value):
    """MySQL 驱动返回 datetime；测试替身或 JSON 往返后可能是字符串。"""

    if value is None or isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(tzinfo=None)


def _as_iso(value):
    parsed = _as_datetime(value)
    return parsed.isoformat() if parsed else None


class DocumentWorkflow:
    def __init__(self, connection, *, extractor=None, runtime=None, release_service=None,
                 receiver=None, bundle_builder=None, parsed_loader=None):
        self.connection = connection
        self.extractor = extractor or DocumentExtractor()
        self.runtime = runtime
        self.release_service = release_service
        self.receiver = receiver
        self.bundle_builder = bundle_builder
        self.parsed_loader = parsed_loader

    def _admin(self, actor):
        if actor.user.role != "admin" or not actor.user.enabled or actor.user.must_reset:
            raise PermissionError("administrator access required")

    def receive(self, actor, data, *, filename, document_kind="report", subdomain="transmission", source_kind="internal_case"):
        self._admin(actor)
        if self.receiver is None:
            raise RuntimeError("document receiver is not configured")
        doc = self.receiver.receive(data, filename=filename, document_kind=document_kind, subdomain=subdomain)
        now, doc_id, job_id = _now(), "doc:" + uuid.uuid4().hex, "job:" + uuid.uuid4().hex
        # Duplicate content remains auditable but is not imported a second time.
        existing = self.connection.execute(text("SELECT document_id, current_job_id FROM documents WHERE sha256=:sha"), {"sha": doc.sha256}).first()
        if existing:
            # 同一内容不二次导入，但仍要能继续已有任务（否则前端拿不到 job_id）。
            self._restore_original_if_missing(existing[0], doc.sha256, Path(doc.storage_path))
            return {"document_id": existing[0], "job_id": existing[1], "duplicate": True}
        request = {"filename": doc.original_filename, "sha256": doc.sha256, "storage_id": doc.storage_id,
                   "storage_path": str(doc.storage_path), "byte_size": doc.byte_size, "page_count": doc.page_count,
                   "mime_type": doc.mime_type, "document_kind": document_kind, "subdomain": subdomain}
        # storage_key 存放原始文件的仓库内相对路径，读取时直接使用。
        self.connection.execute(text("INSERT INTO documents (document_id,filename,storage_key,sha256,byte_size,page_count,document_kind,source_kind,subdomain,uploaded_by,created_at) VALUES (:id,:name,:key,:sha,:size,:pages,:kind,:source,:sub,:actor,:now)"),
            {"id":doc_id,"name":doc.original_filename,"key":Path(doc.storage_path).name,"sha":doc.sha256,"size":doc.byte_size,"pages":doc.page_count,"kind":document_kind,"source":source_kind,"sub":subdomain,"actor":actor.user.user_id,"now":now})
        self.connection.execute(text("INSERT INTO jobs (job_id,kind,document_id,actor_id,status,phase,request_json,revision,attempt,created_at,updated_at) VALUES (:job,'DOCUMENT_IMPORT',:doc,:actor,'QUEUED','PARSE',:req,1,0,:now,:now)"),
            {"job":job_id,"doc":doc_id,"actor":actor.user.user_id,"req":_json(request),"now":now})
        self.connection.execute(text("UPDATE documents SET current_job_id=:job WHERE document_id=:doc"), {"job":job_id,"doc":doc_id})
        return {"document_id":doc_id,"job_id":job_id,"duplicate":False}

    def _restore_original_if_missing(self, document_id: str, sha256: str, received_path: Path):
        """重传同一内容时，若库里指向的原文已丢失（旧的无卷部署），就地把原文补回来。"""

        row = self.connection.execute(text("SELECT storage_key FROM documents WHERE document_id=:id"), {"id": document_id}).first()
        if not row:
            return
        root = getattr(getattr(self.receiver, "storage_root", None), "__fspath__", lambda: None)()
        if not root:
            return
        target = Path(root) / row[0]
        if target.is_file():
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(received_path.read_bytes())

    def _owned(self, job_id, actor):
        self._admin(actor)
        row = self.connection.execute(text("SELECT j.*,d.filename,d.storage_key,d.document_kind,d.subdomain,d.byte_size,d.page_count FROM jobs j JOIN documents d ON d.document_id=j.document_id WHERE j.job_id=:id"), {"id":job_id}).mappings().first()
        if not row:
            raise KeyError("job not found")
        return row

    # ---------- 任务列表 ----------

    def list_jobs(self, actor, *, limit: int = 20, cursor: str | None = None):
        """按上传时间倒序分页列出文档处理任务。

        游标是 (created_at, job_id) 的不透明编码：新增任务不会让已加载的页错位。
        """
        self._admin(actor)
        if type(limit) is not int or not 1 <= limit <= 100:
            limit = 20
        predicate, params = "", {"limit": limit + 1}
        if cursor:
            created, job_id = _decode_cursor(cursor)
            predicate = " AND (j.created_at < :c OR (j.created_at = :c AND j.job_id < :j))"
            params.update(c=created, j=job_id)
        rows = self.connection.execute(text(
            "SELECT j.job_id,j.status,j.phase,j.error_message,j.created_at,j.updated_at,"
            " d.document_id,d.filename,d.byte_size,d.page_count"
            " FROM jobs j JOIN documents d ON d.document_id=j.document_id"
            " WHERE j.kind='DOCUMENT_IMPORT'" + predicate +
            " ORDER BY j.created_at DESC,j.job_id DESC LIMIT :limit"), params).mappings().all()
        items = [{
            "job_id": row["job_id"], "document_id": row["document_id"],
            "filename": row["filename"], "status": row["status"], "phase": row["phase"],
            "status_label": STATUS_LABELS.get(row["status"], row["status"]),
            "phase_label": PHASE_LABELS.get(row["phase"], row["phase"] or ""),
            "error_message": row["error_message"],
            "byte_size": row["byte_size"], "page_count": row["page_count"],
            "uploaded_at": _as_iso(row["created_at"]),
            "updated_at": _as_iso(row["updated_at"]),
        } for row in rows[:limit]]
        next_cursor = _encode_cursor(_as_datetime(rows[limit - 1]["created_at"]), rows[limit - 1]["job_id"]) if len(rows) > limit else None
        return {"items": items, "next_cursor": next_cursor}

    # ---------- 处理 ----------

    def _mark(self, job_id, *, status, phase, error_message=None, attempt_delta=0):
        # 数据库约束要求 RUNNING 的任务必须持有租约：这里同时写入令牌与过期时间；
        # 离开 RUNNING 时清空租约，避免残留的令牌被当作活动任务。
        now = _now()
        running = status == "RUNNING"
        self.connection.execute(text(
            "UPDATE jobs SET status=:status,phase=:phase,error_message=:err,"
            " attempt=attempt+:delta,lease_token=:token,lease_expires_at=:expires,"
            " updated_at=:now WHERE job_id=:job"),
            {"status": status, "phase": phase, "err": error_message,
             "delta": attempt_delta, "now": now, "job": job_id,
             "token": uuid.uuid4().hex if running else None,
             "expires": now + timedelta(minutes=5) if running else None})

    def _save_draft(self, job_id, document_id: str, extracted: dict) -> int:
        now = _now()
        revision = self.connection.execute(text("SELECT COALESCE(MAX(draft_revision),0)+1 FROM import_drafts WHERE job_id=:job"), {"job": job_id}).scalar_one()
        self.connection.execute(text("INSERT INTO import_drafts (job_id,draft_revision,document_id,event_id,candidate_json,validation_json,updated_at) VALUES (:job,:rev,:doc,NULL,:candidate,:validation,:now) ON DUPLICATE KEY UPDATE draft_revision=VALUES(draft_revision),candidate_json=VALUES(candidate_json),validation_json=VALUES(validation_json),updated_at=VALUES(updated_at)"),
            {"job": job_id, "rev": revision, "doc": document_id, "candidate": _json(extracted),
             "validation": _json({"quality_marks": extracted.get("quality_marks", [])}), "now": now})
        return int(revision)

    def process(self, job_id, actor, parsed_loader=None):
        """解析 + 抽取一次，并把结果存为待审核草稿。

        这是本部署里的「文档处理 Worker」：由上传或用户点击触发，同步执行。
        失败时把任务标记为 FAILED 并保留错误说明（提交事务，避免被请求回滚丢弃），
        然后原样抛出异常，让调用方看到具体原因。
        """
        row = self._owned(job_id, actor)
        loader = parsed_loader or self.parsed_loader
        phase = "PARSE"
        try:
            if loader is None:
                raise RuntimeError("document parser is not configured")
            self._mark(job_id, status="RUNNING", phase="PARSE")
            parsed_document = loader(job_id)
            phase = "EXTRACT"
            self._mark(job_id, status="RUNNING", phase="EXTRACT")
            extracted = self.extractor.extract(parsed_document).candidate
            revision = self._save_draft(job_id, row["document_id"], extracted)
            self._mark(job_id, status="WAITING_REVIEW", phase="REVIEW", attempt_delta=1)
            return {"job_id": job_id, "revision": revision, "candidate": extracted}
        except Exception as exc:
            message = str(exc)[:500] or type(exc).__name__
            self._mark(job_id, status="FAILED", phase=phase, error_message=message, attempt_delta=1)
            # 失败态必须保留：请求随后会因异常回滚，这里先独立提交。
            commit = getattr(self.connection, "commit", None)
            if callable(commit):
                commit()
            raise

    def retry(self, job_id, actor, parsed_loader=None):
        """重新解析并抽取（已失败或已审核的任务都可以重来）。"""
        self._owned(job_id, actor)
        return self.process(job_id, actor, parsed_loader=parsed_loader)

    def extract(self, job_id, actor, parsed_document=None):
        row = self._owned(job_id, actor)
        if parsed_document is None:
            raise ValueError("parsed document is required; load it from protected storage")
        extracted = self.extractor.extract(parsed_document).candidate
        revision = self._save_draft(job_id, row["document_id"], extracted)
        self._mark(job_id, status="WAITING_REVIEW", phase="REVIEW")
        return {"job_id": job_id, "revision": revision, "candidate": extracted}

    def preview(self, job_id, actor):
        row = self._owned(job_id, actor)
        draft = self.connection.execute(text("SELECT draft_revision,candidate_json,validation_json FROM import_drafts WHERE job_id=:job"), {"job": job_id}).mappings().first()
        if not draft:
            raise KeyError("draft not found")
        return {"job_id": job_id, "filename": row["filename"], "revision": draft["draft_revision"],
                "candidate": draft["candidate_json"], "validation": draft["validation_json"]}

    def edit(self, job_id, actor, candidate, *, expected_revision):
        self._owned(job_id, actor)
        now = _now()
        result = self.connection.execute(text("UPDATE import_drafts SET candidate_json=:candidate,draft_revision=draft_revision+1,updated_at=:now WHERE job_id=:job AND draft_revision=:rev"), {"candidate": _json(candidate), "now": now, "job": job_id, "rev": expected_revision})
        if result.rowcount != 1:
            raise RuntimeError("draft revision conflict; refresh before editing")
        return self.preview(job_id, actor)

    def publish(self, job_id, actor, *, selected_events, excluded_events=(), expected_revision, idempotency_key):
        draft = self.preview(job_id, actor)
        if int(draft["revision"]) != int(expected_revision):
            raise RuntimeError("draft revision conflict")
        candidate = draft["candidate"]
        if isinstance(candidate, str): candidate = json.loads(candidate)
        excluded = set(excluded_events)
        selected = [e for e in selected_events if e not in excluded]
        # Persist exclusions independently so a retry cannot silently re-include them.
        prior = self.connection.execute(text("SELECT request_json FROM jobs WHERE job_id=:job"), {"job": job_id}).scalar_one()
        if isinstance(prior, str): prior=json.loads(prior)
        sticky = set(prior.get("excluded_events", [])) | excluded
        prior.update({"excluded_events":sorted(sticky),"selected_events":selected})
        token = uuid.uuid4().hex
        updated = self.connection.execute(text("UPDATE jobs SET request_json=:req,phase='PUBLISH',status='RUNNING',attempt=attempt+1,lease_token=:token,lease_expires_at=:expires,updated_at=:now WHERE job_id=:job AND status IN ('WAITING_REVIEW','FAILED')"),
            {"req":_json(prior),"token":token,"expires":_now()+timedelta(minutes=5),"now":_now(),"job":job_id})
        if updated.rowcount != 1:
            raise RuntimeError("job is not ready to publish or is already claimed")
        chosen = [e for e in candidate.get("events",[]) if e.get("event_id") in selected and e.get("event_id") not in sticky]
        if not chosen:
            raise ValueError("no selected events remain after sticky exclusions")
        # Require caller-configured schema-aware bundle factory; never fabricate a bundle.
        if self.bundle_builder is None:
            raise RuntimeError("bundle_builder is not configured")
        bundle = self.bundle_builder(candidate, chosen, selected, sticky)
        # 同一草稿修订 + 同一选择集合 → 同一幂等键：失败重试不会重复发布。
        idempotency_key = idempotency_key or hashlib.sha256(
            _json({"job": job_id, "revision": int(expected_revision),
                   "selected": sorted(selected), "excluded": sorted(sticky)}).encode("utf-8")
        ).hexdigest()
        lease = WorkerLease.for_job(job_id, token, actor.user.user_id)
        service: ReleaseService = self.release_service
        if service is None or self.runtime is None:
            raise RuntimeError("release service/runtime is not configured")
        release_id = service.build_release(bundle, lease=lease, actor_id=actor.user.user_id, idempotency_key=idempotency_key)
        service.project_release(release_id, bundle)
        service.activate_release(release_id)
        unmapped = list(getattr(self.bundle_builder, "last_unmapped_facts", ()) or ())
        result = {"release_id": release_id}
        if unmapped:
            result["unmapped_facts"] = unmapped
        self.connection.execute(text("UPDATE jobs SET status='SUCCEEDED',result_json=:result,updated_at=:now WHERE job_id=:job"), {"result":_json(result),"now":_now(),"job":job_id})
        self.connection.execute(text("UPDATE documents SET published_release_id=:release WHERE document_id=(SELECT document_id FROM jobs WHERE job_id=:job)"), {"release":release_id,"job":job_id})
        return result

    def status(self, job_id, actor):
        row=self._owned(job_id,actor)
        payload = {key:row[key] for key in ("job_id","status","phase","revision","attempt","error_code","error_message","target_release_id")}
        payload.update({
            "filename": row["filename"], "byte_size": row["byte_size"], "page_count": row["page_count"],
            "status_label": STATUS_LABELS.get(row["status"], row["status"]),
            "phase_label": PHASE_LABELS.get(row["phase"], row["phase"] or ""),
            "updated_at": _as_iso(row["updated_at"]),
            "uploaded_at": _as_iso(row["created_at"]),
        })
        return payload
