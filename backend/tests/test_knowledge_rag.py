"""Comprehensive unit & API tests for MeetingMind Knowledge Base and Hybrid RAG Engine."""

from __future__ import annotations

import io
import json
import zipfile

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import set_setting
from app.models.entities import (
    GlossaryTerm,
    KnowledgeDocument,
    Meeting,
    MinutesDocument,
    Organization,
)
from app.seed.seed_data import seed_demo_data
from app.services.rag_service import (
    chunk_text,
    find_glossary_matches,
    get_index_stats,
    get_meeting_rag_context,
    rebuild_index,
    search_knowledge,
    search_knowledge_with_meta,
    tokenize,
)


def _make_minimal_docx_bytes(paragraphs: list[str]) -> bytes:
    """Create a valid minimal .docx archive purely with Python stdlib."""
    body_xml = "".join(
        f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs
    )
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body_xml}</w:body>"
        "</w:document>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", document_xml.encode("utf-8"))
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 1. Tokenizer & Smart Chunker Unit Tests
# ---------------------------------------------------------------------------
def test_mixed_tokenizer_chinese_english_and_protected_terms():
    tokens = tokenize(
        "我们正在优化 Hybrid RAG 与 FlashAttention 的 Text-to-SQL 检索效率",
        protected_terms={"hybrid rag", "text-to-sql", "flashattention"},
    )
    assert "__term__:hybrid rag" in tokens
    assert "__term__:text-to-sql" in tokens
    assert "__term__:flashattention" in tokens
    assert "flash" in tokens and "attention" in tokens
    assert "sql" in tokens
    # Chinese bigrams
    assert "检索" in tokens
    assert "优化" in tokens
    assert "效率" in tokens
    cjk_tokens = tokenize("仓储系统告警，需检查仓储系统连接。", protected_terms={"仓储系统", "poc"})
    assert "__term__:仓储系统" in cjk_tokens
    assert "__term__:poc" not in cjk_tokens

    # English lightweight stemming aligns inflections
    stem_a = tokenize("optimizing deployments and architectures")
    stem_b = tokenize("optimize deployment architecture")
    assert set(stem_a) & set(stem_b)


def test_smart_chunker_headings_overlap_and_provenance():
    long_md = (
        "# 系统总体架构\n\n"
        + ("语音转写模块采用本地 VAD 能量切分与 Whisper 多级降级策略，保障低延迟与离线可用性。" * 10)
        + "\n\n## 混合 RAG 检索设计\n\n"
        + ("知识库统一覆盖项目资料、历史纪要、术语表、参会人档案与会议模板五大知识源，采用 BM25 加 TF-IDF 余弦融合排序。" * 10)
        + "\n\n## 安全沙箱规范\n\n"
        + ("Text-to-SQL Agent 强制执行只读 SELECT 白名单，禁止一切写操作与多语句注入。" * 8)
    )
    chunks = chunk_text(long_md, chunk_size=320, overlap=60)
    assert len(chunks) >= 3
    assert all(ch["total_chunks"] == len(chunks) for ch in chunks)
    assert [ch["chunk_index"] for ch in chunks] == list(range(len(chunks)))
    headings = {ch["section_heading"] for ch in chunks}
    assert "系统总体架构" in headings
    assert "混合 RAG 检索设计" in headings
    assert "安全沙箱规范" in headings
    # Check offsets are valid and non-decreasing
    for ch in chunks:
        assert 0 <= ch["char_start"] <= ch["char_end"] <= len(long_md)
        assert len(ch["text"]) > 0
    # Verify adjacent chunks inside the same long section share overlap text
    overlap_found = False
    for i in range(len(chunks) - 1):
        tail = chunks[i]["text"][-25:]
        if tail and tail in chunks[i + 1]["text"]:
            overlap_found = True
            break
    assert overlap_found


# ---------------------------------------------------------------------------
# 2. 5-Source Hybrid RAG Retrieval Accuracy & Provenance Tests
# ---------------------------------------------------------------------------
def test_hybrid_search_all_five_knowledge_sources(db_session: Session):
    seed_demo_data(db_session)
    stats = rebuild_index(db_session)

    # Verify all 5 sources are indexed with non-zero counts
    assert stats["status"] == "ok"
    assert stats["total_documents"] >= 30
    assert stats["total_chunks"] >= stats["total_documents"]
    for cat in ("project_doc", "historical_minutes", "glossary", "participant", "template"):
        assert stats["by_category"][cat] >= 1
        assert stats["chunks_by_category"][cat] >= 1

    # (a) Project doc retrieval (Chinese + English technical query)
    doc_hits = search_knowledge(
        db_session,
        query="WMS 波次拣货 ASN 到货预报 P95 死信队列",
        categories=["project_doc"],
        top_k=5,
    )
    assert len(doc_hits) >= 1
    assert doc_hits[0]["source_type"] == "project_doc"
    assert "WMS" in doc_hits[0]["title"] or "仓储" in doc_hits[0]["title"]
    assert doc_hits[0]["score"] > 0
    assert doc_hits[0]["metadata"]["bm25_score"] > 0
    assert doc_hits[0]["metadata"]["tfidf_score"] > 0
    assert len(doc_hits[0]["matched_terms"]) >= 1

    # (b) Historical minutes retrieval - KnowledgeDocument(historical_minutes)
    hist_kb_hits = search_knowledge(
        db_session,
        query="v3.3 华东仓 上线复盘 库存校准 幂等键",
        categories=["historical_minutes"],
        top_k=5,
    )
    assert len(hist_kb_hits) >= 1
    assert hist_kb_hits[0]["source_type"] == "historical_minutes"
    assert hist_kb_hits[0]["metadata"]["origin"] == "knowledge_document"
    assert "v3.3" in hist_kb_hits[0]["title"]

    # (c) Historical minutes retrieval - Published MinutesDocument provenance
    hist_min_hits = search_knowledge(
        db_session,
        query="WMS v3.4 封板 幂等性回归 断网补传 终版",
        categories=["historical_minutes"],
        top_k=5,
    )
    assert any(h["metadata"].get("origin") == "minutes_document" for h in hist_min_hits)
    pub_hit = next(h for h in hist_min_hits if h["metadata"].get("origin") == "minutes_document")
    assert pub_hit["metadata"]["status"] == "published"
    assert pub_hit["metadata"]["version"] == 2
    assert pub_hit["metadata"]["meeting_id"] is not None

    # (d) Glossary retrieval via ASR misrecognized alias
    glossary_hits = search_knowledge(
        db_session,
        query="拉比特MQ",
        categories=["glossary"],
        top_k=5,
    )
    assert len(glossary_hits) >= 1
    assert glossary_hits[0]["source_type"] == "glossary"
    assert glossary_hits[0]["metadata"]["source_term"] == "RabbitMQ"

    # (e) Participant retrieval via English alias & expertise
    part_alias_hits = search_knowledge(
        db_session,
        query="Mina Li",
        categories=["participant"],
        top_k=3,
    )
    assert len(part_alias_hits) >= 1
    assert part_alias_hits[0]["metadata"]["name"] == "李敏"

    part_skill_hits = search_knowledge(
        db_session,
        query="PDA手持终端 离线扫码补传",
        categories=["participant"],
        top_k=3,
    )
    assert len(part_skill_hits) >= 1
    assert part_skill_hits[0]["metadata"]["name"] == "王鹏"

    # (f) Template retrieval
    tpl_hits = search_knowledge(
        db_session,
        query="课程与技术培训 讲座 实验任务 讲义",
        categories=["template"],
        top_k=3,
    )
    assert len(tpl_hits) >= 1
    assert tpl_hits[0]["source_type"] == "template"
    assert "课程" in tpl_hits[0]["title"]


def test_unpublished_minutes_excluded_until_published(db_session: Session):
    seed_demo_data(db_session)
    org = db_session.query(Organization).first()
    meeting = Meeting(
        title="量子加密专项内部评审会",
        scene_type="meeting",
        status="completed",
        organization_id=org.id,
    )
    db_session.add(meeting)
    db_session.flush()

    draft_min = MinutesDocument(
        meeting_id=meeting.id,
        title="量子加密协议选型纪要草稿",
        current_version=1,
        summary="讨论了抗量子密码 Kyber768 密钥封装方案。",
        markdown_content="# 量子加密协议\n\n采用 Kyber768 抗量子密钥封装。",
        status="draft",
    )
    db_session.add(draft_min)
    db_session.commit()

    # Draft minutes should NOT appear in historical_minutes search
    hits_draft = search_knowledge(
        db_session, query="Kyber768 抗量子密钥封装", categories=["historical_minutes"], top_k=5
    )
    assert not any(h["source_id"] == draft_min.id and h["metadata"].get("origin") == "minutes_document" for h in hits_draft)

    # Publishing it makes it automatically searchable (fingerprint auto-refresh)
    draft_min.status = "published"
    db_session.commit()

    hits_pub = search_knowledge(
        db_session, query="Kyber768 抗量子密钥封装", categories=["historical_minutes"], top_k=5
    )
    assert any(
        h["source_id"] == draft_min.id and h["metadata"].get("origin") == "minutes_document"
        for h in hits_pub
    )


def test_organization_scoping_and_parent_inheritance(db_session: Session):
    seed_demo_data(db_session)
    org_hq = db_session.query(Organization).filter(Organization.code == "LT-HQ").first()
    org_rd = db_session.query(Organization).filter(Organization.code == "LT-RD").first()
    org_train = db_session.query(Organization).filter(Organization.code == "ENG-TRAIN").first()

    # Child org (LT-RD) inherits parent HQ doc ("百川服饰") but excludes sibling ENG-TRAIN doc ("数据库系统实现")
    hits_rd_hq = search_knowledge(
        db_session, query="百川服饰 多币种对账 私有化部署", organization_id=org_rd.id, top_k=5
    )
    assert any("百川服饰" in h["title"] for h in hits_rd_hq)

    hits_rd_train = search_knowledge(
        db_session,
        query="MVCC WAL 第4讲 杨建国 郑凯",
        categories=["project_doc", "participant"],
        organization_id=org_rd.id,
        top_k=5,
    )
    assert all(h["metadata"].get("organization_id") != org_train.id for h in hits_rd_train)

    # Unrelated org isolation
    org_ext = Organization(name="外部独立伙伴", code="EXT-PARTNER", description="独立外部组织")
    db_session.add(org_ext)
    db_session.flush()
    ext_doc = KnowledgeDocument(
        title="外部独立机密协议X99",
        category="project_doc",
        organization_id=org_ext.id,
        content="本文件仅限 EXT-PARTNER 内部查阅，代号 ZETA-9981。",
    )
    db_session.add(ext_doc)
    db_session.commit()

    # Searching under org_hq should NOT see org_ext document
    hits_hq = search_knowledge(
        db_session, query="ZETA-9981 外部独立机密协议X99", organization_id=org_hq.id
    )
    assert not any(
        h["source_id"] == ext_doc.id and h["source_type"] == "project_doc" for h in hits_hq
    )
    hits_hq_unique = search_knowledge(db_session, query="ZETA-9981", organization_id=org_hq.id)
    assert hits_hq_unique == []

    # Searching under org_ext DOES find it as top hit
    hits_ext = search_knowledge(db_session, query="ZETA-9981", organization_id=org_ext.id)
    assert len(hits_ext) == 1
    assert hits_ext[0]["source_id"] == ext_doc.id


# ---------------------------------------------------------------------------
# 3. Glossary Matching & Meeting RAG Context Tests
# ---------------------------------------------------------------------------
def test_find_glossary_matches_aliases_and_word_boundaries(db_session: Session):
    seed_demo_data(db_session)
    org_rd = db_session.query(Organization).filter(Organization.code == "LT-RD").first()

    asr_text = (
        "今天核对仓储系统进度，重点排查拉比特MQ回调与库存编码校验，"
        "同时确认威布胡克重推和下周百川试点验证，记得跑优A T用例。"
    )
    matches = find_glossary_matches(db_session, asr_text, organization_id=org_rd.id)
    by_source = {m["source_term"]: m for m in matches}

    assert "WMS" in by_source
    assert by_source["WMS"]["matched_text"] == "仓储系统"
    assert by_source["WMS"]["needs_correction"] is True

    assert "RabbitMQ" in by_source
    assert by_source["RabbitMQ"]["matched_text"] == "拉比特MQ"
    assert by_source["RabbitMQ"]["match_type"] == "alias"

    assert "SKU" in by_source
    assert by_source["SKU"]["matched_text"] == "库存编码"

    assert "Webhook" in by_source
    assert by_source["Webhook"]["matched_text"] == "威布胡克"

    assert "UAT" in by_source
    assert by_source["UAT"]["matched_text"] == "优A T"

    assert "POC" in by_source  # inherited from parent org_hq
    assert by_source["POC"]["matched_text"] == "试点验证"

    # Word boundary guard: 'epoch', 'pocket', 'evade', 'island' must NOT trigger POC / VAD / SLA
    false_pos_text = "The epoch pocket evades island metrics with steady baseline."
    fp_matches = find_glossary_matches(db_session, false_pos_text)
    assert fp_matches == []


def test_get_meeting_rag_context_structured_output(db_session: Session):
    seed_demo_data(db_session)
    meeting = db_session.query(Meeting).order_by(Meeting.id.asc()).first()
    assert meeting is not None

    ctx = get_meeting_rag_context(
        db_session,
        meeting_id=meeting.id,
        query_text="仓储系统 拉比特MQ 波斯特SQL 百川服饰 POC 风险点",
        top_k=10,
    )
    assert ctx["meeting_id"] == meeting.id
    assert ctx["organization_id"] == meeting.organization_id
    assert len(ctx["hits"]) >= 3
    assert len(ctx["citations"]) == len(ctx["hits"])
    assert len(ctx["project_docs"]) >= 1
    assert len(ctx["historical_minutes"]) >= 1
    assert len(ctx["glossary"]) >= 1
    assert len(ctx["participants"]) >= 1
    assert len(ctx["templates"]) >= 1
    assert any(m["source_term"] == "WMS" for m in ctx["glossary_matches"])
    assert "### 项目资料与参考文档" in ctx["context_text"]

    # Non-existent meeting_id degrades gracefully
    fallback_ctx = get_meeting_rag_context(db_session, meeting_id=999999, query_text="WMS")
    assert fallback_ctx["meeting_id"] == 999999
    assert len(fallback_ctx["hits"]) >= 1


def test_optional_embedding_api_enhancement_and_fallback(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
):
    seed_demo_data(db_session)
    set_setting(db_session, "embedding_api_key", "sk-test-dummy-key")
    set_setting(db_session, "embedding_base_url", "https://mock-embedding.local/v1")

    # 1. Mock successful OpenAI-compatible /embeddings response
    class _FakeResponse:
        def __init__(self, count: int) -> None:
            self._count = count

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            # Query gets [1, 0, 0], first candidate [0.95, 0.05, 0], rest [0.2, 0.8, 0]
            data = []
            for i in range(self._count):
                vec = [1.0, 0.0, 0.0] if i == 0 else ([0.95, 0.05, 0.0] if i == 1 else [0.2, 0.8, 0.0])
                data.append({"index": i, "embedding": vec})
            return {"data": data}

    def _fake_post(self, url, headers=None, json=None, **kwargs):
        return _FakeResponse(len(json["input"]))

    monkeypatch.setattr(httpx.Client, "post", _fake_post)
    res_emb = search_knowledge_with_meta(db_session, query="Hybrid RAG 混合检索", top_k=5)
    assert res_emb["scoring_mode"] == "hybrid_bm25_tfidf_embedding"
    assert res_emb["total"] >= 1
    assert res_emb["hits"][0]["metadata"]["embedding_score"] is not None

    # 2. Mock network error -> seamless fallback to local BM25 + TF-IDF
    def _failing_post(self, url, headers=None, json=None, **kwargs):
        raise httpx.ConnectError("mock offline")

    monkeypatch.setattr(httpx.Client, "post", _failing_post)
    res_fallback = search_knowledge_with_meta(db_session, query="Text-to-SQL 只读白名单", top_k=5)
    assert res_fallback["scoring_mode"] == "hybrid_bm25_tfidf"
    assert res_fallback["total"] >= 1


# ---------------------------------------------------------------------------
# 4. REST API CRUD, File Upload Ingestion, Search & Reindex Tests
# ---------------------------------------------------------------------------
def test_knowledge_router_mounted_and_stats(seeded_client: TestClient):
    health = seeded_client.get("/api/health")
    assert health.status_code == 200
    assert "knowledge" in health.json()["loaded_routers"]

    stats_res = seeded_client.get("/api/knowledge/stats")
    assert stats_res.status_code == 200
    stats = stats_res.json()
    assert stats["total_documents"] >= 30
    assert stats["total_chunks"] >= stats["total_documents"]
    assert set(stats["by_category"].keys()) == {
        "project_doc",
        "historical_minutes",
        "glossary",
        "participant",
        "template",
    }

    reindex_res = seeded_client.post("/api/knowledge/reindex")
    assert reindex_res.status_code == 200
    assert reindex_res.json()["status"] == "ok"


def test_knowledge_documents_crud_and_file_uploads(seeded_client: TestClient):
    # List initial seeded docs
    list_res = seeded_client.get("/api/knowledge/documents")
    assert list_res.status_code == 200
    assert len(list_res.json()) >= 5

    # Create document via JSON API
    create_res = seeded_client.post(
        "/api/knowledge/documents",
        json={
            "title": "声纹分离算法压测报告",
            "category": "project_doc",
            "content": "多人同时发言场景采用 ECAPA-TDNN 声纹平滑窗口，将串人率从 12% 降至 2.1%。",
            "tags": "ASR,ECAPA-TDNN,声纹",
        },
    )
    assert create_res.status_code == 201
    created = create_res.json()
    doc_id = created["id"]
    assert created["title"] == "声纹分离算法压测报告"

    # Immediately searchable via Hybrid RAG
    search_res = seeded_client.post(
        "/api/knowledge/search",
        json={"query": "ECAPA-TDNN 声纹平滑 串人率", "categories": ["project_doc"], "top_k": 5},
    )
    assert search_res.status_code == 200
    s_body = search_res.json()
    assert s_body["total"] >= 1
    assert s_body["hits"][0]["source_id"] == doc_id
    assert len(s_body["hits"][0]["matched_terms"]) >= 1
    assert s_body["hits"][0]["highlights"] == s_body["hits"][0]["matched_terms"]
    assert s_body["category_counts"]["project_doc"] >= 1

    # Update document
    upd_res = seeded_client.put(
        f"/api/knowledge/documents/{doc_id}",
        json={"title": "声纹分离算法压测报告 v2", "tags": "ASR,ECAPA-TDNN,v2"},
    )
    assert upd_res.status_code == 200
    assert upd_res.json()["title"] == "声纹分离算法压测报告 v2"

    # Upload long .md file (verify chunking & indexing)
    md_content = (
        "# 星云集群 GPU 调度白皮书\n\n"
        + ("在推理集群中通过动态批处理 Continuous Batching 与 PagedAttention 提升吞吐量 3.4 倍。" * 12)
        + "\n\n## 监控告警阈值\n\n"
        + ("当单卡显存占用超过 92% 或 TTFT 首字延迟超过 450ms 时自动触发弹性扩容。" * 10)
    )
    up_md = seeded_client.post(
        "/api/knowledge/documents/upload",
        files={"file": ("gpu_scheduler_guide.md", md_content.encode("utf-8"), "text/markdown")},
        data={"category": "project_doc", "tags": "GPU,Continuous Batching"},
    )
    assert up_md.status_code == 201
    up_md_data = up_md.json()
    assert up_md_data["title"] == "gpu_scheduler_guide"
    assert up_md_data["source_filename"] == "gpu_scheduler_guide.md"
    assert up_md_data["chunk_count"] >= 2
    assert up_md_data["indexed"] is True

    # Search uploaded MD content
    md_search = seeded_client.post(
        "/api/knowledge/search",
        json={"query": "Continuous Batching TTFT 首字延迟 450ms", "top_k": 5},
    )
    assert md_search.status_code == 200
    assert md_search.json()["hits"][0]["source_id"] == up_md_data["id"]

    # Upload .csv file
    csv_bytes = "模块,负责人,SLA目标\n实时字幕网关,王鹏,延迟小于350ms\n纪要Agent流水线,李敏,离线零报错\n".encode("utf-8")
    up_csv = seeded_client.post(
        "/api/knowledge/documents/upload",
        files={"file": ("sla_matrix.csv", csv_bytes, "text/csv")},
        data={"title": "模块 SLA 指标表", "category": "project_doc"},
    )
    assert up_csv.status_code == 201
    assert "实时字幕网关" in up_csv.json()["content"]
    assert "延迟小于350ms" in up_csv.json()["content"]

    # Upload .json file
    json_bytes = json.dumps({"release": "v2.5", "codename": "Aurora-RAG"}, ensure_ascii=False).encode("utf-8")
    up_json = seeded_client.post(
        "/api/knowledge/documents/upload",
        files={"file": ("release_meta.json", json_bytes, "application/json")},
    )
    assert up_json.status_code == 201
    assert "Aurora-RAG" in up_json.json()["content"]

    # Upload real minimal .docx file (handled via python-docx or pure-Python stdlib XML)
    docx_bytes = _make_minimal_docx_bytes(
        ["企业合规审计补充说明", "所有金融投研录音必须在本地加密归档至少 180 天，禁止上传公网。"]
    )
    up_docx = seeded_client.post(
        "/api/knowledge/documents/upload",
        files={
            "file": (
                "compliance_policy.docx",
                docx_bytes,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        data={"title": "合规审计 DOCX 规范"},
    )
    assert up_docx.status_code == 201
    assert "180 天" in up_docx.json()["content"]

    # Upload empty file -> 400
    up_empty = seeded_client.post(
        "/api/knowledge/documents/upload",
        files={"file": ("empty.txt", b"", "text/plain")},
    )
    assert up_empty.status_code == 400

    # Delete document & confirm 404 afterwards
    del_res = seeded_client.delete(f"/api/knowledge/documents/{doc_id}")
    assert del_res.status_code == 200
    assert del_res.json()["deleted"] is True
    assert seeded_client.get(f"/api/knowledge/documents/{doc_id}").status_code == 404


def test_glossary_and_templates_crud_and_rag_sync(seeded_client: TestClient):
    # --- Glossary CRUD ---
    g_list = seeded_client.get("/api/knowledge/glossary")
    assert g_list.status_code == 200
    initial_g = len(g_list.json())
    assert initial_g >= 15

    g_create = seeded_client.post(
        "/api/knowledge/glossary",
        json={
            "source_term": "LoRA",
            "target_term": "低秩自适应微调",
            "category": "大模型训练",
            "aliases": "劳拉微调,罗拉微调,lora",
            "description": "Low-Rank Adaptation，通过冻结主权重并注入低秩矩阵高效微调大模型。",
        },
    )
    assert g_create.status_code == 201
    gid = g_create.json()["id"]

    # Search new glossary term via alias
    g_search = seeded_client.post(
        "/api/knowledge/search",
        json={"query": "劳拉微调", "categories": ["glossary"], "top_k": 3},
    )
    assert g_search.status_code == 200
    assert g_search.json()["hits"][0]["source_id"] == gid
    assert g_search.json()["hits"][0]["metadata"]["source_term"] == "LoRA"

    # Filter & Update glossary
    g_filter = seeded_client.get("/api/knowledge/glossary", params={"q": "LoRA"})
    assert g_filter.status_code == 200
    assert any(item["id"] == gid for item in g_filter.json())

    g_upd = seeded_client.put(
        f"/api/knowledge/glossary/{gid}",
        json={"aliases": "劳拉微调,罗拉微调,洛拉,lora"},
    )
    assert g_upd.status_code == 200
    assert "洛拉" in g_upd.json()["aliases"]

    # Delete glossary
    g_del = seeded_client.delete(f"/api/knowledge/glossary/{gid}")
    assert g_del.status_code == 200
    assert g_del.json()["deleted"] is True

    # --- Templates CRUD ---
    t_list = seeded_client.get("/api/knowledge/templates")
    assert t_list.status_code == 200
    assert len(t_list.json()) >= 4

    t_create = seeded_client.post(
        "/api/knowledge/templates",
        json={
            "name": "董事会季度战略复盘模板",
            "scene_type": "meeting",
            "description": "面向高管与董事会的季度 OKR 复盘、财务指标审查与战略投资决议模板。",
            "sections_schema": [
                {"key": "okr", "title": "季度OKR达成回顾"},
                {"key": "finance", "title": "营收与预算执行"},
                {"key": "strategy", "title": "战略决议与授权"},
            ],
            "prompt_instructions": "语言庄重精准，突出财务数据同比环比变化及董事会表决结果。",
            "is_default": False,
        },
    )
    assert t_create.status_code == 201
    t_data = t_create.json()
    tid = t_data["id"]
    assert len(t_data["sections"]) == 3

    # Search template via Hybrid RAG
    t_search = seeded_client.post(
        "/api/knowledge/search",
        json={"query": "董事会 季度 OKR 财务指标 表决结果", "categories": ["template"], "top_k": 3},
    )
    assert t_search.status_code == 200
    assert t_search.json()["hits"][0]["source_id"] == tid

    # Update template
    t_upd = seeded_client.put(
        f"/api/knowledge/templates/{tid}",
        json={"name": "董事会季度战略复盘模板（升级版）", "is_default": True},
    )
    assert t_upd.status_code == 200
    assert t_upd.json()["is_default"] is True

    # Delete template
    t_del = seeded_client.delete(f"/api/knowledge/templates/{tid}")
    assert t_del.status_code == 200
    assert t_del.json()["deleted"] is True
    assert seeded_client.get(f"/api/knowledge/templates/{tid}").status_code == 404


# ---------------------------------------------------------------------------
# 5. Round-2 Upgrades: Stats Insights, Glossary Mining & Full Preview / meeting_id
# ---------------------------------------------------------------------------
def test_knowledge_stats_insights_fields(seeded_client: TestClient):
    res = seeded_client.get("/api/knowledge/stats")
    assert res.status_code == 200
    stats = res.json()

    # Backward-compatible base fields
    assert stats["status"] == "ok"
    assert stats["total_documents"] >= 30
    assert stats["total_chunks"] >= stats["total_documents"]

    # New insight fields
    assert isinstance(stats["hot_tags"], list)
    assert 1 <= len(stats["hot_tags"]) <= 12
    assert all("tag" in item and "count" in item and item["count"] >= 1 for item in stats["hot_tags"])

    assert isinstance(stats["glossary_by_category"], list)
    assert len(stats["glossary_by_category"]) >= 3
    assert sum(item["count"] for item in stats["glossary_by_category"]) == stats["by_category"]["glossary"]

    assert isinstance(stats["template_by_scene"], list)
    assert len(stats["template_by_scene"]) >= 3
    assert sum(item["count"] for item in stats["template_by_scene"]) == stats["by_category"]["template"]

    assert isinstance(stats["avg_chunk_length"], float)
    assert stats["avg_chunk_length"] > 20.0
    assert stats["scoring_mode"] == "hybrid_bm25_tfidf"

    # Reindex returns the exact same insights structure
    re_res = seeded_client.post("/api/knowledge/reindex")
    assert re_res.status_code == 200
    assert re_res.json()["hot_tags"] == stats["hot_tags"]
    assert re_res.json()["scoring_mode"] == "hybrid_bm25_tfidf"


def test_glossary_term_mining_from_text_and_meeting(seeded_client: TestClient):
    # 1. Mine candidate terms from direct technical text (should exclude existing WMS / PostgreSQL / OAuth2 / Prometheus)
    sample_text = (
        "本次架构评审决定将内部微服务通信统一迁移至 gRPC 与 mTLS 双向认证，"
        "事件流接入 Kafka 并使用 OpenTelemetry 链路追踪和 Elasticsearch 检索。"
        "原有 WMS、PostgreSQL、OAuth2 与 Prometheus 保持兼容。gRPC 延迟目标低于 15ms。"
        "同时补齐多仓协同与库存对账告警。"
    )
    res = seeded_client.post(
        "/api/knowledge/glossary/suggest",
        json={"text": sample_text, "limit": 15},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["meeting_id"] is None
    assert body["analyzed_chars"] == len(sample_text)
    suggestions = body["suggestions"]
    assert len(suggestions) >= 5

    found_terms = {s["source_term"].lower(): s for s in suggestions}
    # Existing glossary terms must be excluded
    assert "wms" not in found_terms
    assert "postgresql" not in found_terms
    assert "oauth2" not in found_terms
    assert "prometheus" not in found_terms

    # New acronyms / CamelCase / Chinese domain phrases must be surfaced with rich metadata
    for expected in ("grpc", "mtls", "kafka", "opentelemetry"):
        assert expected in found_terms, f"Expected '{expected}' in {list(found_terms.keys())}"
        item = found_terms[expected]
        assert item["suggested_target_term"]
        assert item["category"]
        assert item["frequency"] >= 1
        assert item["sample_context"]
        assert isinstance(item["suggested_aliases"], str)

    assert found_terms["grpc"]["frequency"] >= 2
    assert any(
        any("\u4e00" <= ch <= "\u9fff" for ch in s["source_term"]) for s in suggestions
    )

    # 2. One-click adopt gRPC into glossary -> next suggest call must automatically exclude gRPC
    adopt_res = seeded_client.post(
        "/api/knowledge/glossary",
        json={
            "source_term": found_terms["grpc"]["source_term"],
            "target_term": found_terms["grpc"]["suggested_target_term"],
            "category": found_terms["grpc"]["category"],
            "aliases": found_terms["grpc"]["suggested_aliases"],
        },
    )
    assert adopt_res.status_code == 201

    res_after = seeded_client.post(
        "/api/knowledge/glossary/suggest",
        json={"text": sample_text, "limit": 15},
    )
    assert res_after.status_code == 200
    after_terms = {s["source_term"].lower() for s in res_after.json()["suggestions"]}
    assert "grpc" not in after_terms

    # 3. Mine candidate terms directly from a seeded meeting's transcripts
    meetings = seeded_client.get("/api/meetings").json()
    assert len(meetings) >= 1
    meeting_id = meetings[0]["id"]
    # Add a fresh realtime/direct transcript mentioning Kubernetes & WebRTC if needed? First test as-is:
    m_res = seeded_client.post(
        "/api/knowledge/glossary/suggest",
        json={"meeting_id": meeting_id, "limit": 10},
    )
    assert m_res.status_code == 200
    m_body = m_res.json()
    assert m_body["meeting_id"] == meeting_id
    assert m_body["analyzed_chars"] > 0
    assert isinstance(m_body["suggestions"], list)

    # 4. Non-existent meeting_id returns 404
    nf_res = seeded_client.post(
        "/api/knowledge/glossary/suggest",
        json={"meeting_id": 999999},
    )
    assert nf_res.status_code == 404


def test_rag_search_full_content_preview_and_meeting_id_provenance(seeded_client: TestClient):
    meetings = seeded_client.get("/api/meetings").json()
    assert len(meetings) >= 1
    target_meeting_id = meetings[0]["id"]

    # 1. Long historical_minutes KnowledgeDocument linked to meeting_id (> 1500 chars)
    long_content = (
        "# 跨区域容灾演练历史纪要（代号 PHOENIX-8848）\n\n"
        + ("本次容灾演练验证了多活数据库自动切换与异地流量调度策略，RTO 控制在 28 秒以内。" * 45)
    )
    assert len(long_content) > 1500
    create_res = seeded_client.post(
        "/api/knowledge/documents",
        json={
            "title": "跨区域容灾演练历史纪要 PHOENIX-8848",
            "category": "historical_minutes",
            "meeting_id": target_meeting_id,
            "content": long_content,
            "tags": "容灾演练,多活,PHOENIX-8848",
        },
    )
    assert create_res.status_code == 201

    search_res = seeded_client.post(
        "/api/knowledge/search",
        json={"query": "PHOENIX-8848 跨区域容灾演练 RTO", "categories": ["historical_minutes"], "top_k": 5},
    )
    assert search_res.status_code == 200
    hits = search_res.json()["hits"]
    assert len(hits) >= 1

    top_hit = hits[0]
    assert top_hit["metadata"]["meeting_id"] == target_meeting_id
    assert "full_content_preview" in top_hit
    assert len(top_hit["full_content_preview"]) > len(top_hit["snippet"])
    assert len(top_hit["full_content_preview"]) <= 1203
    assert top_hit["full_content_preview"].endswith("...")
    assert top_hit["metadata"]["full_content_preview"] == top_hit["full_content_preview"]

    # 2. Published MinutesDocument hit also stably carries meeting_id & full_content_preview
    pub_search = seeded_client.post(
        "/api/knowledge/search",
        json={
            "query": "WMS v3.4 封板 幂等性回归 断网补传 终版",
            "categories": ["historical_minutes"],
            "top_k": 5,
        },
    )
    assert pub_search.status_code == 200
    pub_hits = [
        h for h in pub_search.json()["hits"] if h["metadata"].get("origin") == "minutes_document"
    ]
    assert len(pub_hits) >= 1
    assert isinstance(pub_hits[0]["metadata"]["meeting_id"], int)
    assert len(pub_hits[0]["full_content_preview"]) >= len(pub_hits[0]["snippet"])
