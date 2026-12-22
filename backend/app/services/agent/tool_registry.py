"""Agent tool schema definitions, display labels, and provider connectivity probes."""

from __future__ import annotations

import time
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.core.config import get_runtime_settings
from app.services.asr_service import bundled_model, canonical_mode
from app.services.llm_service import llm_service

TOOL_LABELS: dict[str, str] = {
    "organize_transcript": "转写口语整理",
    "meeting_sql_agent": "会议数据只读 SQL Agent",
    "correct_terminology": "专业术语纠偏",
    "retrieve_knowledge": "混合 RAG 知识检索",
    "generate_minutes": "结构化纪要生成",
    "extract_action_items": "行动待办抽取",
    "translate_and_polish": "双语翻译与润色",
    "stream_voice_qa": "流式语音会议问答",
    "generate_email_draft": "跟进邮件草稿生成",
    "intent_router": "问答意图路由",
    "transcript_search": "会议转写溯源检索",
}

AGENT_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_meeting_transcripts",
            "description": "在当前会议的带时间戳转写片段中检索与问题最相关的发言原话、说话人与时间点。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "检索关键词或问题要点"},
                    "top_k": {"type": "integer", "description": "返回片段数，默认 5", "default": 5},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "retrieve_knowledge",
            "description": "在五大知识源（项目资料、历史纪要、专业术语表、参会人信息、会议模板）中执行混合 RAG 检索。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "知识库检索查询词"},
                    "top_k": {"type": "integer", "description": "返回命中条数，默认 6", "default": 6},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "meeting_sql_agent",
            "description": "执行严格只读 SELECT 查询统计会议、待办事项、参会人、会议室、组织、术语或运行日志等结构化数据。",
            "parameters": {
                "type": "object",
                "properties": {
                    "question": {"type": "string", "description": "自然语言统计或清单查询问题"},
                },
                "required": ["question"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "organize_transcript",
            "description": "整理会议转写文本，去除口语填充词、修正标点并顺滑语病。",
            "parameters": {
                "type": "object",
                "properties": {
                    "merge_adjacent": {"type": "boolean", "description": "是否合并相邻同说话人碎句", "default": True},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "correct_terminology",
            "description": "基于专业术语表和上下文语境纠正转写文本中的专业名词误识别或同音错字。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_minutes",
            "description": "编排整理、纠偏、RAG 检索并生成带版本号的结构化会议纪要与 Markdown 报告。",
            "parameters": {
                "type": "object",
                "properties": {
                    "template_id": {"type": "integer", "description": "会议模板 ID"},
                    "language": {"type": "string", "description": "目标纪要语言（zh / en）"},
                    "custom_instructions": {"type": "string", "description": "额外生成要求"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "extract_action_items",
            "description": "从会议转写与纪要中抽取带负责人、截止日期与优先级的待办事项清单。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "translate_and_polish",
            "description": "结合术语表对会议转写和纪要全文执行双语翻译与专业润色。",
            "parameters": {
                "type": "object",
                "properties": {
                    "source_language": {"type": "string", "description": "源语言"},
                    "target_language": {"type": "string", "description": "目标语言"},
                    "include_minutes": {"type": "boolean", "default": True},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_email_draft",
            "description": "基于会议纪要摘要、关键决议、待办清单与风险项起草可发送的跟进邮件草稿。",
            "parameters": {
                "type": "object",
                "properties": {
                    "language": {"type": "string", "enum": ["zh", "en", "bilingual"], "default": "zh"},
                    "recipients": {"type": "string", "description": "收件人邮箱列表"},
                    "custom_note": {"type": "string", "description": "补充语气或重点说明"},
                },
            },
        },
    },
]


def get_agent_tool_schemas() -> list[dict[str, Any]]:
    """Return registered OpenAI-compatible function-calling schemas for all MeetingMind Agent tools."""
    return [dict(item) for item in AGENT_TOOL_SCHEMAS]



def test_llm_connection(
    db: Session,
    llm_base_url: str | None = None,
    llm_api_key: str | None = None,
    llm_model: str | None = None,
    target: str = "llm",
    embedding_base_url: str | None = None,
    embedding_api_key: str | None = None,
    embedding_model: str | None = None,
    asr_mode: str | None = None,
    asr_base_url: str | None = None,
    asr_api_key: str | None = None,
    asr_model: str | None = None,
) -> dict[str, Any]:
    """Test connectivity/readiness for external LLM, Embedding vector model, or ASR speech service."""
    tgt = (target or "llm").strip().lower()
    if tgt == "llm":
        return llm_service.test_connection(
            db=db,
            llm_base_url=llm_base_url,
            llm_api_key=llm_api_key,
            llm_model=llm_model,
        )

    runtime = get_runtime_settings(db)
    t0 = time.perf_counter()

    if tgt == "embedding":
        eff_base = (
            (embedding_base_url if embedding_base_url is not None else runtime.get("embedding_base_url"))
            or (llm_base_url if llm_base_url is not None else runtime.get("llm_base_url"))
            or "https://api.openai.com/v1"
        ).strip().rstrip("/")
        eff_key = (
            embedding_api_key if embedding_api_key is not None else runtime.get("embedding_api_key", "")
        ).strip()
        if not eff_key and eff_base == (runtime.get("llm_base_url") or "").strip().rstrip("/"):
            eff_key = (runtime.get("llm_api_key") or "").strip()
        eff_model = (
            (embedding_model if embedding_model is not None else runtime.get("embedding_model"))
            or "text-embedding-3-small"
        ).strip()
        if not eff_key:
            latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
            return {
                "ok": True,
                "mode": "hybrid_bm25_tfidf",
                "model": "Local BM25 + Char-Ngram TF-IDF",
                "base_url": eff_base,
                "latency_ms": latency_ms,
                "message": "未配置 Embedding API Key，当前已启用内置稀疏混合检索（BM25 + 字符 N-gram TF-IDF）",
            }
        try:
            with httpx.Client(timeout=8.0) as client:
                resp = client.post(
                    f"{eff_base}/embeddings",
                    headers={"Authorization": f"Bearer {eff_key}", "Content-Type": "application/json"},
                    json={"model": eff_model, "input": ["MeetingMind connectivity probe"]},
                )
            latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
            if 200 <= resp.status_code < 300:
                payload = resp.json()
                dim = len(payload.get("data", [{}])[0].get("embedding") or [])
                return {
                    "ok": True,
                    "mode": "external_embedding",
                    "model": eff_model,
                    "base_url": eff_base,
                    "latency_ms": latency_ms,
                    "message": f"Embedding 向量服务连通正常（{eff_model}，维度 {dim}，耗时 {latency_ms}ms）",
                }
            return {
                "ok": False,
                "mode": "external_embedding",
                "model": eff_model,
                "base_url": eff_base,
                "latency_ms": latency_ms,
                "message": f"Embedding 接口返回 HTTP {resp.status_code}：{resp.text[:160].strip() or '请检查模型和凭据'}",
            }
        except Exception as exc:
            latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
            return {
                "ok": False,
                "mode": "external_embedding",
                "model": eff_model,
                "base_url": eff_base,
                "latency_ms": latency_ms,
                "message": f"无法连接 Embedding 服务（{exc}）；RAG 检索时将自动降级为内置 BM25 + TF-IDF",
            }

    if tgt == "asr":
        merged = dict(runtime)
        if asr_mode is not None:
            merged["asr_mode"] = asr_mode
        if asr_base_url is not None:
            merged["asr_base_url"] = asr_base_url
        if asr_api_key is not None:
            merged["asr_api_key"] = asr_api_key
        if asr_model is not None:
            merged["asr_model"] = asr_model
        mode = canonical_mode(merged)
        eff_base = (merged.get("asr_base_url") or merged.get("llm_base_url") or "https://api.openai.com/v1").strip().rstrip("/")
        eff_model = (merged.get("asr_model") or "whisper-1").strip()
        if mode == "openai_whisper":
            eff_key = (merged.get("asr_api_key") or "").strip()
            if not eff_key and eff_base == (merged.get("llm_base_url") or "").strip().rstrip("/"):
                eff_key = (merged.get("llm_api_key") or "").strip()
            if not eff_key:
                latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
                return {
                    "ok": False,
                    "mode": "openai_whisper",
                    "model": eff_model,
                    "base_url": eff_base,
                    "latency_ms": latency_ms,
                    "message": "云端语音识别模式缺少 ASR API Key，请填写后重试。",
                }
            try:
                with httpx.Client(timeout=8.0) as client:
                    resp = client.get(f"{eff_base}/models", headers={"Authorization": f"Bearer {eff_key}"})
                latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
                if 200 <= resp.status_code < 300:
                    return {
                        "ok": True,
                        "mode": "openai_whisper",
                        "model": eff_model,
                        "base_url": eff_base,
                        "latency_ms": latency_ms,
                        "message": f"云端语音识别服务连通正常（{eff_model}，耗时 {latency_ms}ms）",
                    }
                return {
                    "ok": False,
                    "mode": "openai_whisper",
                    "model": eff_model,
                    "base_url": eff_base,
                    "latency_ms": latency_ms,
                    "message": f"云端语音服务返回 HTTP {resp.status_code}，请核对 Base URL 与 API Key。",
                }
            except Exception as exc:
                latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
                return {
                    "ok": False,
                    "mode": "openai_whisper",
                    "model": eff_model,
                    "base_url": eff_base,
                    "latency_ms": latency_ms,
                    "message": f"无法连接云端语音识别服务（{exc}）",
                }

        model_dir = bundled_model()
        has_fw = False
        try:
            import faster_whisper  # noqa: F401
            has_fw = True
        except ImportError:
            has_fw = False
        latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
        if has_fw and (model_dir is not None or mode == "faster_whisper"):
            return {
                "ok": True,
                "mode": "faster_whisper",
                "model": str(model_dir) if model_dir else eff_model,
                "base_url": "local",
                "latency_ms": latency_ms,
                "message": "本地 faster-whisper 离线语音识别引擎已就绪",
            }
        return {
            "ok": False,
            "mode": "local_energy_vad",
            "model": eff_model,
            "base_url": "local",
            "latency_ms": latency_ms,
            "message": "当前环境未检测到本地 faster-whisper 模型文件，请切换为云端 Whisper API 或运行 scripts/prepare_offline_model.py 准备离线模型。",
        }

    return {
        "ok": False,
        "mode": tgt,
        "model": "",
        "base_url": "",
        "latency_ms": 1,
        "message": f"不支持的连通性检测目标：{target}",
    }

