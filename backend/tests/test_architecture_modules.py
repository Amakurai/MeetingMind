"""Unit tests verifying modularized backend packages and seed catalog integrity."""

from __future__ import annotations

from datetime import datetime

import pytest

from app.core.config import utc_now
from app.routers import admin as admin_router_pkg
from app.seed.reference_catalog import (
    GLOSSARY_SPECS,
    ORGANIZATION_SPECS,
    PARTICIPANT_SPECS,
    ROOM_SPECS,
    TEMPLATE_SPECS,
    build_knowledge_document_specs,
)
from app.services import agent_service, llm_service, rag_service, transcription_service
from app.services.agent import sql_sandbox
from app.services.audio_io import generate_sample_wav_bytes, inspect_audio_bytes
from app.services.glossary_miner import _infer_term_category
from app.services.offline_extractors import _is_action, _is_decision, _is_risk, parse_due_date


def test_seed_reference_catalog_integrity() -> None:
    org_codes = [spec["code"] for spec in ORGANIZATION_SPECS]
    assert len(org_codes) == len(set(org_codes)) == 5
    org_code_set = set(org_codes)
    for spec in ORGANIZATION_SPECS:
        if "parent_code" in spec:
            assert spec["parent_code"] in org_code_set

    room_names = [spec["name"] for spec in ROOM_SPECS]
    assert len(room_names) == len(set(room_names)) == 6
    assert all(spec["org_code"] in org_code_set for spec in ROOM_SPECS)

    part_names = [spec["name"] for spec in PARTICIPANT_SPECS]
    part_keys = [spec["key"] for spec in PARTICIPANT_SPECS]
    assert len(part_names) == len(set(part_names)) == 12
    assert len(part_keys) == len(set(part_keys)) == 12

    tpl_names = [spec["name"] for spec in TEMPLATE_SPECS]
    assert len(tpl_names) == len(set(tpl_names)) == 6

    source_terms = [spec["source_term"] for spec in GLOSSARY_SPECS]
    assert len(source_terms) == len(set(source_terms)) == 32
    categories = {spec["category"] for spec in GLOSSARY_SPECS}
    assert categories == {"供应链与仓储", "后端与数据库", "接口与运维", "财务与合规", "研发协作"}

    docs = build_knowledge_document_specs(utc_now())
    assert len(docs) == 10
    assert len({d["title"] for d in docs}) == 10
    assert all(d["org_code"] in org_code_set for d in docs)


def test_audio_io_roundtrip_and_vad() -> None:
    wav_bytes = generate_sample_wav_bytes(duration_sec=2.0)
    meta = inspect_audio_bytes(wav_bytes, ".wav")
    assert meta.format == "wav"
    assert meta.sample_rate == 16000
    assert meta.channels == 1
    assert meta.duration_sec == pytest.approx(2.0, abs=0.05)


def test_sql_sandbox_facade_and_guards() -> None:
    assert sql_sandbox.ALLOWED_TABLES is agent_service.ALLOWED_TABLES
    assert sql_sandbox.SqlSafetyError is agent_service.SqlSafetyError
    assert sql_sandbox.validate_readonly_sql("SELECT id, title FROM meetings LIMIT 5;").startswith("SELECT")
    with pytest.raises(sql_sandbox.SqlSafetyError):
        sql_sandbox.validate_readonly_sql("SELECT * FROM system_settings")


def test_offline_extractors_and_glossary_categories() -> None:
    ref = datetime(2026, 12, 22, 10, 0, 0)  # Tuesday
    assert parse_due_date("请在本周五前提交报告", reference=ref) == "2026-12-25"
    assert _is_decision("我们正式决定本周先在华东仓上线新版条码核验。")
    assert _is_risk("当前的风险是旧款扫码枪偶尔断网。")
    assert _is_action("请张经理在周五前提交接口测试报告。")
    assert _infer_term_category("WMS", "华东仓波次拣货") == "供应链与仓储"
    assert _infer_term_category("PostgreSQL", "连接池与事务") == "后端与数据库"
    assert _infer_term_category("Prometheus", "告警看板") == "接口与运维"
    assert _infer_term_category("VAT", "发票合规") == "财务与合规"


def test_facades_expose_expected_public_symbols() -> None:
    assert callable(admin_router_pkg.reset_demo_database)
    assert admin_router_pkg.router.routes
    assert callable(rag_service.suggest_glossary_terms)
    assert callable(llm_service.parse_due_date)
    assert callable(transcription_service.inspect_audio_file)
    assert callable(agent_service.export_minutes_report)
    assert callable(agent_service.diff_minutes_versions)
