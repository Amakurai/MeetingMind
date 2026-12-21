"""Knowledge Base CRUD, File Upload Ingestion, Hybrid RAG Search & Index Management Router."""

from __future__ import annotations

import csv
import io
import json
import zipfile
from pathlib import Path
from typing import Any, Optional
import xml.etree.ElementTree as ET

import anyio
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session, joinedload

from app.core.config import utc_now
from app.core.database import get_db
from app.models.entities import (
    GlossaryTerm,
    KnowledgeDocument,
    Meeting,
    MeetingTemplate,
    Organization,
)
from app.schemas.api_schemas import (
    GlossaryTermCreate,
    GlossaryTermRead,
    GlossaryTermUpdate,
    KnowledgeDocumentCreate,
    KnowledgeDocumentRead,
    KnowledgeDocumentUpdate,
    KnowledgeSearchHit,
    KnowledgeSearchRequest,
    KnowledgeSearchResponse,
    MeetingTemplateCreate,
    MeetingTemplateRead,
    MeetingTemplateUpdate,
)
from app.services.rag_service import (
    chunk_text,
    get_index_stats,
    invalidate_rag_cache,
    rebuild_index,
    search_knowledge_with_meta,
    suggest_glossary_terms,
)

router = APIRouter(tags=["knowledge"])

MAX_KNOWLEDGE_UPLOAD_BYTES = 20 * 1024 * 1024  # 20 MB limit
_UPLOAD_READ_CHUNK_BYTES = 1024 * 1024  # 1 MB streaming read chunks


# ---------------------------------------------------------------------------
# Extended Response & Request Schemas (100% compatible with api_schemas & frontend)
# ---------------------------------------------------------------------------
class KnowledgeDocumentUploadRead(KnowledgeDocumentRead):
    chunk_count: int = 0
    indexed: bool = True


class KnowledgeSearchHitOut(KnowledgeSearchHit):
    highlights: list[str] = Field(default_factory=list)
    full_content_preview: str = ""


class KnowledgeSearchResponseOut(KnowledgeSearchResponse):
    hits: list[KnowledgeSearchHitOut]
    results: list[KnowledgeSearchHitOut] = Field(default_factory=list)
    scoring_mode: str = "hybrid_bm25_tfidf"


class GlossarySuggestRequest(BaseModel):
    meeting_id: Optional[int] = None
    text: Optional[str] = None
    organization_id: Optional[int] = None
    limit: int = Field(default=15, ge=1, le=50)


class GlossarySuggestionItem(BaseModel):
    source_term: str
    suggested_target_term: str
    category: str
    frequency: int
    sample_context: str
    suggested_aliases: str = ""


class GlossarySuggestResponse(BaseModel):
    meeting_id: Optional[int] = None
    analyzed_chars: int
    suggestions: list[GlossarySuggestionItem] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Serialization & File Extraction Helpers
# ---------------------------------------------------------------------------
def _serialize_document(doc: KnowledgeDocument) -> KnowledgeDocumentRead:
    data = KnowledgeDocumentRead.model_validate(doc)
    data.organization_name = doc.organization.name if doc.organization else None
    return data


def _decode_text_bytes(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _extract_docx_text(raw: bytes) -> str:
    """Extract text from .docx using python-docx if available, or stdlib zipfile + XML fallback."""
    docx_err: Optional[Exception] = None
    try:
        import docx  # type: ignore

        document = docx.Document(io.BytesIO(raw))
        paragraphs = [p.text.strip() for p in document.paragraphs if p.text and p.text.strip()]
        for table in document.tables:
            for row in table.rows:
                cells = [c.text.strip() for c in row.cells if c.text and c.text.strip()]
                if cells:
                    paragraphs.append(" | ".join(cells))
        if paragraphs:
            return "\n\n".join(paragraphs)
    except ImportError:
        pass
    except Exception as exc:
        docx_err = exc

    # Pure-Python stdlib fallback for .docx (ZIP + word/document.xml)
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            if "word/document.xml" not in zf.namelist():
                raise HTTPException(
                    status_code=400,
                    detail="上传的 DOCX 文件缺少正文内容（word/document.xml），请确认文件完整或改用 .txt/.md",
                )
            xml_bytes = zf.read("word/document.xml")
        root = ET.fromstring(xml_bytes)
        paragraphs = []
        for elem in root.iter():
            if elem.tag.endswith("}p"):
                texts = [
                    node.text
                    for node in elem.iter()
                    if node.tag.endswith("}t") and node.text
                ]
                line = "".join(texts).strip()
                if line:
                    paragraphs.append(line)
        return "\n\n".join(paragraphs)
    except HTTPException:
        raise
    except Exception as exc:
        detail_err = docx_err or exc
        raise HTTPException(
            status_code=400,
            detail=f"解析 DOCX 文件失败（{detail_err}），请确认文件未损坏或改用 .txt/.md/.json/.csv",
        ) from exc


def _extract_pdf_text(raw: bytes) -> str:
    """Extract text from .pdf using pypdf, PyPDF2, or PyMuPDF (fitz) with clear fallback guidance."""
    pdf_reader_cls = None
    try:
        from pypdf import PdfReader  # type: ignore

        pdf_reader_cls = PdfReader
    except ImportError:
        try:
            from PyPDF2 import PdfReader  # type: ignore

            pdf_reader_cls = PdfReader
        except ImportError:
            pdf_reader_cls = None

    if pdf_reader_cls is not None:
        try:
            reader = pdf_reader_cls(io.BytesIO(raw))
            pages = []
            for idx, page in enumerate(reader.pages, start=1):
                txt = (page.extract_text() or "").strip()
                if txt:
                    pages.append(f"## 第 {idx} 页\n{txt}")
            if pages:
                return "\n\n".join(pages)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"解析 PDF 文件失败：{exc}") from exc

    # Fallback / native high-fidelity engine: PyMuPDF (pymupdf / fitz)
    fitz_mod = None
    try:
        import pymupdf as fitz_mod  # type: ignore
    except ImportError:
        try:
            import fitz as fitz_mod  # type: ignore
        except ImportError:
            fitz_mod = None

    if fitz_mod is not None:
        try:
            with fitz_mod.open(stream=raw, filetype="pdf") as pdf_doc:
                pages = []
                for idx, page in enumerate(pdf_doc, start=1):
                    txt = (page.get_text("text") or "").strip()
                    if txt:
                        pages.append(f"## 第 {idx} 页\n{txt}")
                return "\n\n".join(pages)
        except Exception as exc:
            if not raw.startswith(b"%PDF-") and b"\x00" not in raw[:2048]:
                return _decode_text_bytes(raw)
            raise HTTPException(status_code=400, detail=f"解析 PDF 文件失败：{exc}") from exc

    # Allow plain-text content gracefully if someone uploaded text with .pdf extension
    if not raw.startswith(b"%PDF-") and b"\x00" not in raw[:2048]:
        return _decode_text_bytes(raw)
    raise HTTPException(
        status_code=400,
        detail="当前运行环境未安装 pypdf 或 PyMuPDF，暂无法解析二进制 PDF 文件；请安装 pypdf 后重试。",
    )


def _extract_uploaded_file_content(filename: str, raw: bytes) -> str:
    if not raw:
        raise HTTPException(status_code=400, detail="上传文件内容为空")

    ext = Path(filename or "upload.txt").suffix.lower()

    if ext in (".txt", ".md", ".markdown", ".log", ".yaml", ".yml", ".rst", ""):
        return _decode_text_bytes(raw)

    if ext == ".json":
        text = _decode_text_bytes(raw)
        try:
            parsed = json.loads(text)
            return json.dumps(parsed, ensure_ascii=False, indent=2)
        except Exception:
            return text

    if ext == ".csv":
        text = _decode_text_bytes(raw)
        rows = list(csv.reader(io.StringIO(text)))
        if not rows:
            return ""
        headers = [h.strip() for h in rows[0]]
        if len(rows) == 1:
            return " | ".join(headers)
        lines: list[str] = [" | ".join(headers)]
        for row in rows[1:]:
            if not any(cell.strip() for cell in row):
                continue
            pairs = []
            for idx, cell in enumerate(row):
                val = cell.strip()
                if not val:
                    continue
                col = headers[idx] if idx < len(headers) and headers[idx] else f"列{idx + 1}"
                pairs.append(f"{col}: {val}")
            if pairs:
                lines.append("；".join(pairs))
        return "\n".join(lines)

    if ext == ".docx":
        return _extract_docx_text(raw)

    if ext == ".pdf":
        return _extract_pdf_text(raw)

    # Graceful fallback for other plain-text files without null bytes
    if b"\x00" not in raw[:4096]:
        return _decode_text_bytes(raw)

    raise HTTPException(
        status_code=400,
        detail=f"不支持的文件格式 '{ext}'，当前支持 .txt / .md / .json / .csv / .docx（安装 pypdf 后支持 .pdf）。",
    )


def _validate_optional_refs(
    db: Session,
    organization_id: Optional[int] = None,
    meeting_id: Optional[int] = None,
) -> None:
    if organization_id is not None and db.get(Organization, organization_id) is None:
        raise HTTPException(status_code=404, detail=f"组织 ID={organization_id} 不存在")
    if meeting_id is not None and db.get(Meeting, meeting_id) is None:
        raise HTTPException(status_code=404, detail=f"会议 ID={meeting_id} 不存在")


# ---------------------------------------------------------------------------
# Knowledge Documents CRUD & Upload
# ---------------------------------------------------------------------------
@router.get("/api/knowledge/documents", response_model=list[KnowledgeDocumentRead])
def list_knowledge_documents(
    category: Optional[str] = Query(default=None),
    organization_id: Optional[int] = Query(default=None),
    meeting_id: Optional[int] = Query(default=None),
    q: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
) -> list[KnowledgeDocumentRead]:
    query = db.query(KnowledgeDocument).options(joinedload(KnowledgeDocument.organization))
    if category:
        query = query.filter(KnowledgeDocument.category == category)
    if organization_id is not None:
        query = query.filter(KnowledgeDocument.organization_id == organization_id)
    if meeting_id is not None:
        query = query.filter(KnowledgeDocument.meeting_id == meeting_id)
    if q:
        like = f"%{q.strip()}%"
        query = query.filter(
            or_(
                KnowledgeDocument.title.ilike(like),
                KnowledgeDocument.content.ilike(like),
                KnowledgeDocument.tags.ilike(like),
                KnowledgeDocument.source_filename.ilike(like),
            )
        )
    rows = query.order_by(KnowledgeDocument.updated_at.desc(), KnowledgeDocument.id.desc()).all()
    return [_serialize_document(d) for d in rows]


async def _read_upload_bytes_bounded(
    file: UploadFile, max_bytes: int = MAX_KNOWLEDGE_UPLOAD_BYTES
) -> bytes:
    """Read uploaded file incrementally and reject files exceeding max_bytes with HTTP 413."""
    if getattr(file, "size", None) is not None and file.size > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"上传文件过大（上限 {max_bytes // (1024 * 1024)} MB），请精简或拆分后再上传",
        )
    buf = bytearray()
    while True:
        chunk = await file.read(_UPLOAD_READ_CHUNK_BYTES)
        if not chunk:
            break
        if len(buf) + len(chunk) > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"上传文件过大（上限 {max_bytes // (1024 * 1024)} MB），请精简或拆分后再上传",
            )
        buf.extend(chunk)
    return bytes(buf)


@router.post(
    "/api/knowledge/documents/upload",
    response_model=KnowledgeDocumentUploadRead,
    status_code=status.HTTP_201_CREATED,
)
async def upload_knowledge_document(
    file: UploadFile = File(...),
    title: Optional[str] = Form(default=None),
    category: str = Form(default="project_doc"),
    organization_id: Optional[int] = Form(default=None),
    meeting_id: Optional[int] = Form(default=None),
    tags: str = Form(default=""),
    db: Session = Depends(get_db),
) -> KnowledgeDocumentUploadRead:
    await anyio.to_thread.run_sync(_validate_optional_refs, db, organization_id, meeting_id)
    raw_bytes = await _read_upload_bytes_bounded(file, MAX_KNOWLEDGE_UPLOAD_BYTES)
    filename = file.filename or "uploaded_document.txt"
    extracted_content = (
        await anyio.to_thread.run_sync(_extract_uploaded_file_content, filename, raw_bytes)
    ).strip()
    if not extracted_content:
        raise HTTPException(status_code=400, detail="未能从上传文件中提取到有效文本内容")

    doc_title = (title or "").strip() or Path(filename).stem or "未命名知识文档"

    def _persist_and_index() -> KnowledgeDocumentUploadRead:
        doc = KnowledgeDocument(
            title=doc_title[:300],
            category=(category or "project_doc").strip() or "project_doc",
            organization_id=organization_id,
            meeting_id=meeting_id,
            content=extracted_content,
            tags=(tags or "").strip(),
            source_filename=filename[:300],
        )
        db.add(doc)
        db.commit()

        loaded = (
            db.query(KnowledgeDocument)
            .options(joinedload(KnowledgeDocument.organization))
            .filter(KnowledgeDocument.id == doc.id)
            .first()
        )
        invalidate_rag_cache()
        rebuild_index(db)

        chunks = chunk_text(extracted_content, chunk_size=450, overlap=80)
        base = _serialize_document(loaded)
        return KnowledgeDocumentUploadRead(
            **base.model_dump(),
            chunk_count=max(1, len(chunks)),
            indexed=True,
        )

    return await anyio.to_thread.run_sync(_persist_and_index)


@router.post(
    "/api/knowledge/documents",
    response_model=KnowledgeDocumentRead,
    status_code=status.HTTP_201_CREATED,
)
def create_knowledge_document(
    payload: KnowledgeDocumentCreate,
    db: Session = Depends(get_db),
) -> KnowledgeDocumentRead:
    _validate_optional_refs(
        db, organization_id=payload.organization_id, meeting_id=payload.meeting_id
    )
    doc = KnowledgeDocument(**payload.model_dump())
    db.add(doc)
    db.commit()

    loaded = (
        db.query(KnowledgeDocument)
        .options(joinedload(KnowledgeDocument.organization))
        .filter(KnowledgeDocument.id == doc.id)
        .first()
    )
    invalidate_rag_cache()
    return _serialize_document(loaded)


@router.get("/api/knowledge/documents/{doc_id}", response_model=KnowledgeDocumentRead)
def get_knowledge_document(
    doc_id: int,
    db: Session = Depends(get_db),
) -> KnowledgeDocumentRead:
    doc = (
        db.query(KnowledgeDocument)
        .options(joinedload(KnowledgeDocument.organization))
        .filter(KnowledgeDocument.id == doc_id)
        .first()
    )
    if not doc:
        raise HTTPException(status_code=404, detail="知识文档不存在")
    return _serialize_document(doc)


@router.put("/api/knowledge/documents/{doc_id}", response_model=KnowledgeDocumentRead)
def update_knowledge_document(
    doc_id: int,
    payload: KnowledgeDocumentUpdate,
    db: Session = Depends(get_db),
) -> KnowledgeDocumentRead:
    doc = db.get(KnowledgeDocument, doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="知识文档不存在")
    updates = payload.model_dump(exclude_unset=True)
    _validate_optional_refs(
        db,
        organization_id=updates.get("organization_id"),
        meeting_id=updates.get("meeting_id"),
    )
    for k, v in updates.items():
        setattr(doc, k, v)
    doc.updated_at = utc_now()
    db.commit()

    loaded = (
        db.query(KnowledgeDocument)
        .options(joinedload(KnowledgeDocument.organization))
        .filter(KnowledgeDocument.id == doc_id)
        .first()
    )
    invalidate_rag_cache()
    return _serialize_document(loaded)


@router.delete("/api/knowledge/documents/{doc_id}")
def delete_knowledge_document(
    doc_id: int,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    doc = db.get(KnowledgeDocument, doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="知识文档不存在")
    db.delete(doc)
    db.commit()
    invalidate_rag_cache()
    return {"deleted": True, "id": doc_id}


# ---------------------------------------------------------------------------
# Glossary Terms CRUD
# ---------------------------------------------------------------------------
@router.get("/api/knowledge/glossary", response_model=list[GlossaryTermRead])
def list_glossary_terms(
    category: Optional[str] = Query(default=None),
    organization_id: Optional[int] = Query(default=None),
    q: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
) -> list[GlossaryTermRead]:
    query = db.query(GlossaryTerm)
    if category:
        query = query.filter(GlossaryTerm.category == category)
    if organization_id is not None:
        query = query.filter(GlossaryTerm.organization_id == organization_id)
    if q:
        like = f"%{q.strip()}%"
        query = query.filter(
            or_(
                GlossaryTerm.source_term.ilike(like),
                GlossaryTerm.target_term.ilike(like),
                GlossaryTerm.aliases.ilike(like),
                GlossaryTerm.description.ilike(like),
                GlossaryTerm.category.ilike(like),
            )
        )
    rows = query.order_by(GlossaryTerm.id.asc()).all()
    return [GlossaryTermRead.model_validate(r) for r in rows]


@router.post(
    "/api/knowledge/glossary",
    response_model=GlossaryTermRead,
    status_code=status.HTTP_201_CREATED,
)
def create_glossary_term(
    payload: GlossaryTermCreate,
    db: Session = Depends(get_db),
) -> GlossaryTermRead:
    _validate_optional_refs(db, organization_id=payload.organization_id)
    term = GlossaryTerm(**payload.model_dump())
    db.add(term)
    db.commit()
    db.refresh(term)
    invalidate_rag_cache()
    return GlossaryTermRead.model_validate(term)


@router.post("/api/knowledge/glossary/suggest", response_model=GlossarySuggestResponse)
def suggest_glossary_api(
    payload: GlossarySuggestRequest,
    db: Session = Depends(get_db),
) -> GlossarySuggestResponse:
    if payload.meeting_id is not None and db.get(Meeting, payload.meeting_id) is None:
        raise HTTPException(status_code=404, detail=f"会议 ID={payload.meeting_id} 不存在")
    result = suggest_glossary_terms(
        db=db,
        meeting_id=payload.meeting_id,
        text=payload.text,
        organization_id=payload.organization_id,
        limit=payload.limit,
    )
    return GlossarySuggestResponse(**result)


@router.get("/api/knowledge/glossary/{term_id}", response_model=GlossaryTermRead)
def get_glossary_term(term_id: int, db: Session = Depends(get_db)) -> GlossaryTermRead:
    term = db.get(GlossaryTerm, term_id)
    if not term:
        raise HTTPException(status_code=404, detail="术语词条不存在")
    return GlossaryTermRead.model_validate(term)


@router.put("/api/knowledge/glossary/{term_id}", response_model=GlossaryTermRead)
def update_glossary_term(
    term_id: int,
    payload: GlossaryTermUpdate,
    db: Session = Depends(get_db),
) -> GlossaryTermRead:
    term = db.get(GlossaryTerm, term_id)
    if not term:
        raise HTTPException(status_code=404, detail="术语词条不存在")
    updates = payload.model_dump(exclude_unset=True)
    _validate_optional_refs(db, organization_id=updates.get("organization_id"))
    for k, v in updates.items():
        setattr(term, k, v)
    db.commit()
    db.refresh(term)
    invalidate_rag_cache()
    return GlossaryTermRead.model_validate(term)


@router.delete("/api/knowledge/glossary/{term_id}")
def delete_glossary_term(term_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    term = db.get(GlossaryTerm, term_id)
    if not term:
        raise HTTPException(status_code=404, detail="术语词条不存在")
    db.delete(term)
    db.commit()
    invalidate_rag_cache()
    return {"deleted": True, "id": term_id}


# ---------------------------------------------------------------------------
# Meeting Templates CRUD
# ---------------------------------------------------------------------------
@router.get("/api/knowledge/templates", response_model=list[MeetingTemplateRead])
def list_meeting_templates(
    scene_type: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
) -> list[MeetingTemplateRead]:
    query = db.query(MeetingTemplate)
    if scene_type:
        query = query.filter(MeetingTemplate.scene_type == scene_type)
    if q:
        like = f"%{q.strip()}%"
        query = query.filter(
            or_(
                MeetingTemplate.name.ilike(like),
                MeetingTemplate.description.ilike(like),
                MeetingTemplate.prompt_instructions.ilike(like),
                MeetingTemplate.sections_schema.ilike(like),
            )
        )
    rows = query.order_by(MeetingTemplate.is_default.desc(), MeetingTemplate.id.asc()).all()
    return [MeetingTemplateRead.model_validate(r) for r in rows]


@router.post(
    "/api/knowledge/templates",
    response_model=MeetingTemplateRead,
    status_code=status.HTTP_201_CREATED,
)
def create_meeting_template(
    payload: MeetingTemplateCreate,
    db: Session = Depends(get_db),
) -> MeetingTemplateRead:
    if payload.is_default:
        db.query(MeetingTemplate).filter(
            MeetingTemplate.scene_type == payload.scene_type,
            MeetingTemplate.is_default.is_(True),
        ).update({MeetingTemplate.is_default: False})
    tpl = MeetingTemplate(**payload.model_dump())
    db.add(tpl)
    db.commit()
    db.refresh(tpl)
    invalidate_rag_cache()
    return MeetingTemplateRead.model_validate(tpl)


@router.get("/api/knowledge/templates/{template_id}", response_model=MeetingTemplateRead)
def get_meeting_template(template_id: int, db: Session = Depends(get_db)) -> MeetingTemplateRead:
    tpl = db.get(MeetingTemplate, template_id)
    if not tpl:
        raise HTTPException(status_code=404, detail="会议模板不存在")
    return MeetingTemplateRead.model_validate(tpl)


@router.put("/api/knowledge/templates/{template_id}", response_model=MeetingTemplateRead)
def update_meeting_template(
    template_id: int,
    payload: MeetingTemplateUpdate,
    db: Session = Depends(get_db),
) -> MeetingTemplateRead:
    tpl = db.get(MeetingTemplate, template_id)
    if not tpl:
        raise HTTPException(status_code=404, detail="会议模板不存在")
    updates = payload.model_dump(exclude_unset=True)
    target_scene = updates.get("scene_type", tpl.scene_type)
    if updates.get("is_default") is True:
        db.query(MeetingTemplate).filter(
            MeetingTemplate.scene_type == target_scene,
            MeetingTemplate.id != template_id,
            MeetingTemplate.is_default.is_(True),
        ).update({MeetingTemplate.is_default: False})
    for k, v in updates.items():
        setattr(tpl, k, v)
    db.commit()
    db.refresh(tpl)
    invalidate_rag_cache()
    return MeetingTemplateRead.model_validate(tpl)


@router.delete("/api/knowledge/templates/{template_id}")
def delete_meeting_template(template_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    tpl = db.get(MeetingTemplate, template_id)
    if not tpl:
        raise HTTPException(status_code=404, detail="会议模板不存在")
    db.delete(tpl)
    db.commit()
    invalidate_rag_cache()
    return {"deleted": True, "id": template_id}


# ---------------------------------------------------------------------------
# Unified Hybrid RAG Search, Reindex & Stats
# ---------------------------------------------------------------------------
@router.post("/api/knowledge/search", response_model=KnowledgeSearchResponseOut)
def search_knowledge_api(
    payload: KnowledgeSearchRequest,
    db: Session = Depends(get_db),
) -> KnowledgeSearchResponseOut:
    res = search_knowledge_with_meta(
        db=db,
        query=payload.query,
        categories=payload.categories,
        organization_id=payload.organization_id,
        top_k=payload.top_k,
    )
    hit_models = [KnowledgeSearchHitOut(**h) for h in res["hits"]]
    return KnowledgeSearchResponseOut(
        query=res["query"],
        total=res["total"],
        hits=hit_models,
        results=hit_models,
        category_counts=res["category_counts"],
        scoring_mode=res["scoring_mode"],
    )


@router.post("/api/knowledge/reindex")
def reindex_knowledge_api(db: Session = Depends(get_db)) -> dict[str, Any]:
    return rebuild_index(db)


@router.get("/api/knowledge/stats")
def knowledge_stats_api(db: Session = Depends(get_db)) -> dict[str, Any]:
    return get_index_stats(db)
