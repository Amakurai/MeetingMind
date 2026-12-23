"""Unified LLM client (OpenAI-compatible REST & SSE streaming) + deterministic offline NLP fallback engine."""

from __future__ import annotations

import asyncio
import atexit
import json
import logging
import re
import threading
import time
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Optional

import httpx
from sqlalchemy.orm import Session

from app.core.config import get_runtime_settings, utc_now
from app.services.offline_translation import translate_local
from app.prompts.templates import (
    ACTION_ITEMS_PROMPT,
    DATABASE_SCHEMA_DESCRIPTION,
    DECISIONS_PROMPT,
    EMAIL_DRAFT_PROMPT,
    MEETING_QA_PROMPT,
    RISKS_PROMPT,
    SECTIONS_PROMPT,
    SQL_AGENT_PROMPT,
    SUMMARY_PROMPT,
    TERMINOLOGY_CORRECTION_PROMPT,
    TRANSCRIPT_ORGANIZE_PROMPT,
    TRANSLATION_POLISH_PROMPT,
    render_prompt,
)

logger = logging.getLogger("meetingmind.llm")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def format_timestamp(seconds: float | int | None) -> str:
    """Format seconds into MM:SS or HH:MM:SS."""
    if seconds is None:
        return "00:00"
    total = max(0, int(round(float(seconds))))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def extract_json_payload(raw: str) -> Any:
    """Robustly parse JSON object or array from an LLM response (handling markdown code fences)."""
    if not raw:
        return None
    text = raw.strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, flags=re.IGNORECASE)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except Exception:
        pass
    for open_ch, close_ch in (("[", "]"), ("{", "}")):
        start = text.find(open_ch)
        end = text.rfind(close_ch)
        if start != -1 and end > start:
            try:
                return json.loads(text[start : end + 1])
            except Exception:
                continue
    return None


@dataclass
class LLMConfig:
    api_key: str
    base_url: str
    model: str

    @property
    def is_configured(self) -> bool:
        key = (self.api_key or "").strip()
        if not key or key.lower() in {"none", "null", "demo", "offline", "placeholder"}:
            return False
        return bool((self.base_url or "").strip())


DEEPSEEK_DEFAULT_BASE_URL = "https://api.deepseek.com/v1"
DEEPSEEK_DEFAULT_MODEL = "deepseek-flash"
DEEPSEEK_REASONING_MODEL = "deepseek-v4-pro"
_DEEPSEEK_RETIRED_FLASH_ALIASES = {"deepseek-chat", "deepseek-v3", "gpt-4o-mini"}
_DEEPSEEK_RETIRED_PRO_ALIASES = {"deepseek-reasoner", "deepseek-r1"}


def is_deepseek_endpoint(base_url: str) -> bool:
    return "api.deepseek.com" in (base_url or "").strip().lower()


def resolve_effective_llm_model(base_url: str, model: str) -> str:
    """Resolve the effective upstream model ID, auto-upgrading retired DeepSeek aliases."""
    cleaned = (model or "").strip()
    if is_deepseek_endpoint(base_url):
        low = cleaned.lower()
        if not low or low in _DEEPSEEK_RETIRED_FLASH_ALIASES:
            return DEEPSEEK_DEFAULT_MODEL
        if low in _DEEPSEEK_RETIRED_PRO_ALIASES:
            return DEEPSEEK_REASONING_MODEL
        return cleaned
    return cleaned or "gpt-4o-mini"


def _prepare_chat_payload(
    cfg: LLMConfig,
    payload: dict[str, Any],
    *,
    for_probe: bool = False,
    for_tools: bool = False,
) -> tuple[dict[str, Any], str]:
    """Normalize provider model ID and DeepSeek V4 thinking/token parameters."""
    prepared = dict(payload)
    eff_model = resolve_effective_llm_model(cfg.base_url, cfg.model)
    prepared["model"] = eff_model
    if is_deepseek_endpoint(cfg.base_url):
        low = eff_model.lower()
        is_pro_reasoning = any(tag in low for tag in ("v4-pro", "reasoner", "thinking"))
        if for_probe or not is_pro_reasoning:
            prepared["thinking"] = {"type": "disabled"}
        else:
            min_tokens = 4096 if for_tools else 8192
            prepared["max_tokens"] = max(int(prepared.get("max_tokens") or 2048), min_tokens)
    return prepared, eff_model


def get_llm_config(db: Session | None = None) -> LLMConfig:
    runtime = get_runtime_settings(db)
    base_url = (runtime.get("llm_base_url", "") or DEEPSEEK_DEFAULT_BASE_URL).strip().rstrip("/")
    default_model = DEEPSEEK_DEFAULT_MODEL if is_deepseek_endpoint(base_url) else "gpt-4o-mini"
    return LLMConfig(
        api_key=runtime.get("llm_api_key", "").strip(),
        base_url=base_url,
        model=(runtime.get("llm_model", "") or default_model).strip(),
    )


class _IncompleteCompletion(Exception):
    """The provider responded, but did not return a complete text answer."""

    def __init__(self, reason: str | None):
        self.reason = reason
        super().__init__("Incomplete model response")


def _translation_cut(text: str) -> int:
    """Split the source near its midpoint, preferring line, sentence and word boundaries."""
    middle = len(text) // 2
    margin = max(1, len(text) // 4)
    for pattern in (r"\n", r"[。！？!?]|\.(?=\s)", r"\s"):
        cuts = (m.end() for m in re.finditer(pattern, text) if margin <= m.end() <= len(text) - margin)
        cut = min(cuts, key=lambda pos: abs(pos - middle), default=None)
        if cut is not None:
            return cut
    return middle


from app.services.offline_extractors import (
    _ACTION,
    _COMMITMENT,
    _DECISION,
    _EN_WEEKDAY_MAP,
    _NO_RISK,
    _NOT_ACTION,
    _PRIORITY_ZH,
    _RISK,
    _SENTENCE_BOUNDARY,
    _STATUS_ZH,
    _TENTATIVE,
    _WEEKDAY_MAP,
    _action_owner,
    _is_action,
    _is_decision,
    _is_risk,
    _participant_index,
    _segment_text,
    _sentences,
    _speaker_name,
    _statement_key,
    parse_due_date,
)
from app.services.offline_lexicon import (
    EN_TO_ZH_PHRASES as _EN_TO_ZH_PHRASES,
    ZH_TO_EN_PHRASES as _ZH_TO_EN_PHRASES,
)


# ---------------------------------------------------------------------------
# Unified LLM Service
# ---------------------------------------------------------------------------
def _chat_completions_url(base_url: str) -> str:
    cleaned = (base_url or "https://api.openai.com/v1").strip().rstrip("/")
    if cleaned.endswith("/chat/completions"):
        return cleaned
    return f"{cleaned}/chat/completions"


class LLMService:
    """Unified LLM adapter with OpenAI-compatible Chat/SSE API and intelligent offline NLP fallback."""

    def __init__(self, timeout: float = 60.0) -> None:
        self.timeout = timeout
        self._client_lock = threading.Lock()
        self._sync_client: Optional[httpx.Client] = None

    def _get_sync_client(self) -> httpx.Client:
        """Lazily create and reuse a thread-safe pooled synchronous httpx.Client."""
        with self._client_lock:
            if self._sync_client is None or self._sync_client.is_closed:
                self._sync_client = httpx.Client(
                    timeout=self.timeout,
                    limits=httpx.Limits(
                        max_connections=16,
                        max_keepalive_connections=8,
                        keepalive_expiry=30.0,
                    ),
                )
            return self._sync_client

    def close(self) -> None:
        """Close the shared HTTP connection pool cleanly on shutdown."""
        with self._client_lock:
            if self._sync_client is not None and not self._sync_client.is_closed:
                try:
                    self._sync_client.close()
                except Exception:
                    pass
            self._sync_client = None

    def _headers(self, cfg: LLMConfig) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {cfg.api_key}",
            "Content-Type": "application/json",
        }

    # --- Connectivity Probe (External LLM or Offline Engine) ---
    def test_connection(
        self,
        db: Session | None = None,
        llm_base_url: str | None = None,
        llm_api_key: str | None = None,
        llm_model: str | None = None,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        """Probe external LLM connectivity or verify built-in offline NLP engine without throwing 500."""
        t0 = time.perf_counter()
        base_cfg = get_llm_config(db)
        effective_base = (
            (llm_base_url if llm_base_url is not None else base_cfg.base_url) or DEEPSEEK_DEFAULT_BASE_URL
        ).strip().rstrip("/")
        effective_key = (
            llm_api_key if llm_api_key is not None else base_cfg.api_key
        ).strip()
        fallback_model = DEEPSEEK_DEFAULT_MODEL if is_deepseek_endpoint(effective_base) else "gpt-4o-mini"
        effective_model = (
            (llm_model if llm_model is not None else base_cfg.model) or fallback_model
        ).strip()

        cfg = LLMConfig(api_key=effective_key, base_url=effective_base, model=effective_model)
        if not cfg.is_configured:
            # Lightweight local NLP self-check
            _ = self._offline_translate("测试连通性", "zh", "en", [])
            latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
            return {
                "ok": True,
                "mode": "offline_fallback",
                "model": "MeetingMind Local NLP Engine",
                "base_url": effective_base,
                "latency_ms": latency_ms,
                "message": "当前未配置外部 LLM API Key，正运行在本地离线规则降级模式（配置 DeepSeek / OpenAI 等兼容接口可解锁大模型摘要、精准翻译与自主工具调用）",
            }

        url = _chat_completions_url(cfg.base_url)
        payload, resolved_model = _prepare_chat_payload(
            cfg,
            {
                "model": cfg.model,
                "messages": [{"role": "user", "content": "ping"}],
                "max_tokens": 16,
                "temperature": 0.0,
            },
            for_probe=True,
        )
        upgrade_note = (
            f"（已由旧版 {cfg.model} 自动映射至最新 {resolved_model}）"
            if resolved_model != cfg.model
            else ""
        )
        try:
            client = self._get_sync_client()
            resp = client.post(url, headers=self._headers(cfg), json=payload, timeout=timeout)
            latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
            if 200 <= resp.status_code < 300:
                return {
                    "ok": True,
                    "mode": "external_llm",
                    "model": resolved_model,
                    "base_url": cfg.base_url,
                    "latency_ms": latency_ms,
                    "message": f"外部大模型连通正常（{resolved_model}{upgrade_note}，响应耗时 {latency_ms}ms）",
                }
            detail = resp.text[:160].strip()
            return {
                "ok": False,
                "mode": "external_llm",
                "model": resolved_model,
                "base_url": cfg.base_url,
                "latency_ms": latency_ms,
                "message": f"外部大模型返回 HTTP {resp.status_code}：{detail or '请检查 API Key、Base URL 与模型名称'}",
            }
        except httpx.TimeoutException:
            latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
            return {
                "ok": False,
                "mode": "external_llm",
                "model": resolved_model,
                "base_url": cfg.base_url,
                "latency_ms": latency_ms,
                "message": f"外部模型请求超时（>{timeout:.0f}s），请检查网络或代理；业务调用时将自动降级至离线引擎",
            }
        except Exception as exc:
            latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
            return {
                "ok": False,
                "mode": "external_llm",
                "model": resolved_model,
                "base_url": cfg.base_url,
                "latency_ms": latency_ms,
                "message": f"无法连接外部模型服务（{exc}）；业务调用时将自动降级至离线引擎",
            }

    # --- Sync Chat Completion ---
    def chat_completion_sync(
        self,
        messages: list[dict[str, str]],
        db: Session | None = None,
        temperature: float = 0.2,
        max_tokens: int = 2048,
        llm_config: LLMConfig | None = None,
        *,
        require_complete: bool = False,
    ) -> Optional[str]:
        """Return None on connection failure. Strict callers can distinguish incomplete responses."""
        cfg = llm_config if llm_config is not None else get_llm_config(db)
        if not cfg.is_configured:
            return None
        url = _chat_completions_url(cfg.base_url)
        payload, _ = _prepare_chat_payload(
            cfg,
            {
                "model": cfg.model,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
            },
        )
        resp = None
        for attempt in range(2):
            try:
                client = self._get_sync_client()
                resp = client.post(url, headers=self._headers(cfg), json=payload, timeout=self.timeout)
                if resp.status_code in {429, 500, 502, 503, 504} and attempt == 0:
                    time.sleep(0.4)
                    continue
                resp.raise_for_status()
                break
            except httpx.TimeoutException as exc:
                if attempt == 0:
                    time.sleep(0.3)
                    continue
                logger.warning("LLM sync API timed out (%s).", exc)
                return None
            except Exception as exc:
                logger.warning("LLM sync API unavailable (%s).", exc)
                return None
        if resp is None:
            return None

        try:
            choice = resp.json()["choices"][0]
            # Some compatible providers omit this field. An explicit null is not a final result.
            reason = choice.get("finish_reason", "stop")
            message = choice.get("message") or {}
            content = message.get("content")
            if message.get("refusal") or message.get("tool_calls") or message.get("function_call"):
                reason = "non_text_response"
            if isinstance(reason, str) and reason.lower() == "stop" and isinstance(content, str) and content.strip():
                return content.strip()
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            reason = "invalid_response"
        if require_complete:
            raise _IncompleteCompletion(reason)
        return None

    # --- Async Chat Completion ---
    async def chat_completion(
        self,
        messages: list[dict[str, str]],
        db: Session | None = None,
        temperature: float = 0.2,
        max_tokens: int = 2048,
        llm_config: LLMConfig | None = None,
    ) -> Optional[str]:
        cfg = llm_config if llm_config is not None else get_llm_config(db)
        if not cfg.is_configured:
            return None
        url = _chat_completions_url(cfg.base_url)
        payload, _ = _prepare_chat_payload(
            cfg,
            {
                "model": cfg.model,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
            },
        )
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(url, headers=self._headers(cfg), json=payload)
                resp.raise_for_status()
                data = resp.json()
                content = data["choices"][0]["message"]["content"]
                return content.strip() if isinstance(content, str) and content.strip() else None
        except Exception as exc:
            logger.warning("LLM async API unavailable (%s); falling back to local NLP engine.", exc)
            return None

    # --- True SSE Streaming Chat Completion + Smooth Offline Fallback ---
    async def stream_chat(
        self,
        messages: list[dict[str, str]],
        db: Session | None = None,
        temperature: float = 0.3,
        max_tokens: int = 1800,
        fallback_text: str = "",
        chunk_size: int = 16,
        delay_sec: float = 0.004,
        llm_config: LLMConfig | None = None,
    ) -> AsyncGenerator[str, None]:
        cfg = llm_config if llm_config is not None else get_llm_config(db)
        emitted_any = False

        if cfg.is_configured:
            url = _chat_completions_url(cfg.base_url)
            payload, _ = _prepare_chat_payload(
                cfg,
                {
                    "model": cfg.model,
                    "messages": messages,
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                    "stream": True,
                },
            )
            try:
                async with httpx.AsyncClient(timeout=self.timeout) as client:
                    async with client.stream(
                        "POST", url, headers=self._headers(cfg), json=payload
                    ) as resp:
                        resp.raise_for_status()
                        async for raw_line in resp.aiter_lines():
                            line = raw_line.strip()
                            if not line or not line.startswith("data:"):
                                continue
                            data_str = line[5:].strip()
                            if data_str == "[DONE]":
                                break
                            try:
                                chunk_obj = json.loads(data_str)
                                choices = chunk_obj.get("choices") or []
                                if not choices:
                                    continue
                                delta = (choices[0].get("delta") or {}).get("content")
                                if delta:
                                    emitted_any = True
                                    yield delta
                            except Exception:
                                continue
            except Exception as exc:
                logger.warning("LLM streaming API failed (%s); switching to local stream fallback.", exc)

        if not emitted_any:
            text = fallback_text or "暂未检索到足够的会议上下文来回答该问题，请补充转写或知识库资料后再试。"
            step = max(4, chunk_size)
            for idx in range(0, len(text), step):
                yield text[idx : idx + step]
                if delay_sec > 0:
                    await asyncio.sleep(delay_sec)

    # --- OpenAI-Compatible Function Calling / Tool Orchestration ---
    def chat_with_tools(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        db: Session | None = None,
        llm_config: LLMConfig | None = None,
        timeout: float = 30.0,
    ) -> Optional[dict[str, Any]]:
        """Invoke an OpenAI-compatible model with tool schemas; return parsed tool_calls or None on fallback."""
        cfg = llm_config if llm_config is not None else get_llm_config(db)
        if not cfg.is_configured or not tools:
            return None
        url = _chat_completions_url(cfg.base_url)
        payload, _ = _prepare_chat_payload(
            cfg,
            {
                "model": cfg.model,
                "messages": messages,
                "tools": tools,
                "tool_choice": "auto",
                "temperature": 0.0,
                "max_tokens": 1024,
            },
            for_tools=True,
        )
        try:
            client = self._get_sync_client()
            resp = client.post(url, headers=self._headers(cfg), json=payload, timeout=timeout)
            resp.raise_for_status()
            data = resp.json()
            message = data["choices"][0]["message"]
        except Exception as exc:
            logger.warning("LLM tool-calling API unavailable (%s); falling back to heuristic routing.", exc)
            return None

        raw_calls = message.get("tool_calls") or []
        parsed_calls: list[dict[str, Any]] = []
        for idx, tc in enumerate(raw_calls):
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function") or {}
            fn_name = str(fn.get("name") or "").strip()
            if not fn_name:
                continue
            raw_args = fn.get("arguments")
            parsed_args: dict[str, Any] = {}
            if isinstance(raw_args, dict):
                parsed_args = raw_args
            elif isinstance(raw_args, str) and raw_args.strip():
                try:
                    loaded = json.loads(raw_args)
                    if isinstance(loaded, dict):
                        parsed_args = loaded
                except Exception:
                    parsed_args = {}
            parsed_calls.append(
                {
                    "id": str(tc.get("id") or f"call_{idx + 1}"),
                    "name": fn_name,
                    "arguments": parsed_args,
                }
            )
        return {
            "tool_calls": parsed_calls,
            "content": str(message.get("content") or "").strip(),
            "raw_message": message,
        }

    # --- Transcript Smoothing & Contextual Terminology Correction (Online LLM + Offline None) ---
    def organize_utterance(
        self,
        db: Session | None,
        speaker_name: str,
        raw_text: str,
        language: str = "zh",
        llm_config: LLMConfig | None = None,
    ) -> Optional[str]:
        """Use TRANSCRIPT_ORGANIZE_PROMPT when an external LLM is configured; return None offline."""
        cfg = llm_config if llm_config is not None else get_llm_config(db)
        text = (raw_text or "").strip()
        if not cfg.is_configured or len(text) < 4:
            return None
        # The prompt window is 1500 chars. Rewriting a longer utterance from a
        # truncated prompt would silently drop its tail, so keep the complete
        # rule-cleaned text instead (callers fall back when this returns None).
        if len(text) > 1500:
            return None
        sys_p, usr_p = render_prompt(
            TRANSCRIPT_ORGANIZE_PROMPT,
            language=language or "zh",
            speaker_name=speaker_name or "发言人",
            raw_text=text[:1500],
        )
        llm_out = self.chat_completion_sync(
            [{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}],
            db=db,
            temperature=0.1,
            max_tokens=600,
            llm_config=cfg,
        )
        if not llm_out:
            return None
        cleaned = llm_out.strip()
        if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in {'"', "'", "“", "「"}:
            cleaned = cleaned[1:-1].strip()
        return cleaned or None

    def correct_terminology_with_llm(
        self,
        db: Session | None,
        text: str,
        glossary_terms: list[dict[str, Any]],
        language: str = "zh",
        llm_config: LLMConfig | None = None,
    ) -> Optional[dict[str, Any]]:
        """Use TERMINOLOGY_CORRECTION_PROMPT to fix contextual homophones when an LLM is configured."""
        cfg = llm_config if llm_config is not None else get_llm_config(db)
        clean_text = (text or "").strip()
        if not cfg.is_configured or not clean_text or not glossary_terms:
            return None
        if len(clean_text) > 1500:
            return None
        glossary_lines = []
        for g in glossary_terms[:60]:
            src = str(g.get("source_term") or "").strip()
            tgt = str(g.get("target_term") or "").strip()
            aliases = str(g.get("aliases") or "").strip()
            if not src:
                continue
            entry = src
            if tgt:
                entry += f" ({tgt})"
            if aliases:
                entry += f" | 常见误识别: {aliases}"
            glossary_lines.append(f"- {entry}")
        if not glossary_lines:
            return None

        sys_p, usr_p = render_prompt(
            TERMINOLOGY_CORRECTION_PROMPT,
            language=language or "zh",
            glossary="\n".join(glossary_lines),
            text=clean_text[:1500],
        )
        llm_out = self.chat_completion_sync(
            [{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}],
            db=db,
            temperature=0.0,
            max_tokens=800,
            llm_config=cfg,
        )
        parsed = extract_json_payload(llm_out or "")
        if not isinstance(parsed, dict):
            return None
        corrected = str(parsed.get("corrected_text") or "").strip()
        raw_reps = parsed.get("replacements")
        replacements: list[dict[str, str]] = []
        if isinstance(raw_reps, list):
            for rep in raw_reps:
                if not isinstance(rep, dict):
                    continue
                orig = str(rep.get("original") or "").strip()
                corr = str(rep.get("corrected") or "").strip()
                term = str(rep.get("term") or corr).strip()
                if orig and corr and orig != corr:
                    replacements.append({"original": orig, "corrected": corr, "term": term})
        if not corrected:
            return None
        return {"corrected_text": corrected, "replacements": replacements}

    def organize_utterances_batch(
        self,
        items: list[tuple[int, str, str]],
        language: str = "zh",
        llm_config: LLMConfig | None = None,
    ) -> dict[int, str]:
        """Batch-clean up to 15 utterances in one LLM call to avoid N+1 API requests."""
        cfg = llm_config if llm_config is not None else get_llm_config(None)
        if not cfg.is_configured or not items:
            return {}
        out: dict[int, str] = {}
        batch_size = 15
        for start in range(0, len(items), batch_size):
            batch = [(idx, spk, txt) for idx, spk, txt in items[start : start + batch_size] if 4 <= len(txt) <= 1500]
            if not batch:
                continue
            payload = [{"index": idx, "speaker": spk, "text": txt} for idx, spk, txt in batch]
            sys_prompt = (
                "你是专业会议速记整理助手。请批量整理下列口语转写，去除口头禅、重复卡顿并补全标点，"
                "严禁改变原意、数字、人名、日期或新增未说内容。"
                "严格输出 JSON 数组，每项格式为 {\"index\": 整数, \"cleaned_text\": \"整理后文本\"}。"
                if not (language or "zh").lower().startswith("en")
                else "You clean spoken meeting utterances in batch without changing facts, names, dates, or numbers. "
                "Output strict JSON array: [{\"index\": int, \"cleaned_text\": str}]."
            )
            llm_out = self.chat_completion_sync(
                [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
                ],
                db=None,
                temperature=0.1,
                max_tokens=2200,
                llm_config=cfg,
            )
            parsed = extract_json_payload(llm_out or "")
            if isinstance(parsed, list):
                valid_indices = {idx for idx, _, _ in batch}
                for row in parsed:
                    if not isinstance(row, dict):
                        continue
                    try:
                        r_idx = int(row.get("index"))
                    except (TypeError, ValueError):
                        continue
                    cleaned = str(row.get("cleaned_text") or "").strip()
                    if r_idx in valid_indices and cleaned:
                        out[r_idx] = cleaned
        return out

    def correct_terminology_batch(
        self,
        items: list[tuple[int, str]],
        glossary_terms: list[dict[str, Any]],
        language: str = "zh",
        llm_config: LLMConfig | None = None,
    ) -> dict[int, dict[str, Any]]:
        """Batch contextual terminology correction across up to 12 utterances per LLM call."""
        cfg = llm_config if llm_config is not None else get_llm_config(None)
        if not cfg.is_configured or not items or not glossary_terms:
            return {}
        glossary_lines = []
        for g in glossary_terms[:60]:
            src = str(g.get("source_term") or "").strip()
            tgt = str(g.get("target_term") or "").strip()
            aliases = str(g.get("aliases") or "").strip()
            if not src:
                continue
            entry = src + (f" ({tgt})" if tgt else "") + (f" | 误识别: {aliases}" if aliases else "")
            glossary_lines.append(f"- {entry}")
        if not glossary_lines:
            return {}
        glossary_block = "\n".join(glossary_lines)
        out: dict[int, dict[str, Any]] = {}
        batch_size = 12
        for start in range(0, len(items), batch_size):
            batch = [(idx, txt) for idx, txt in items[start : start + batch_size] if 2 <= len(txt) <= 1500]
            if not batch:
                continue
            payload = [{"index": idx, "text": txt} for idx, txt in batch]
            sys_prompt = (
                "你是会议专业术语纠偏专家。仅依据给定术语表修正语音识别同音/近音错词，未涉及术语的句子保持原样。"
                "严格输出 JSON 数组，格式为 "
                "[{\"index\": 整数, \"corrected_text\": \"修正后文本\", \"replacements\": [{\"original\": \"原词\", \"corrected\": \"标准术语\", \"term\": \"标准术语\"}]}]。"
            )
            usr_prompt = f"术语表：\n{glossary_block}\n\n待纠偏句子：\n{json.dumps(payload, ensure_ascii=False)}"
            llm_out = self.chat_completion_sync(
                [{"role": "system", "content": sys_prompt}, {"role": "user", "content": usr_prompt}],
                db=None,
                temperature=0.0,
                max_tokens=2400,
                llm_config=cfg,
            )
            parsed = extract_json_payload(llm_out or "")
            if isinstance(parsed, list):
                valid_indices = {idx for idx, _ in batch}
                for row in parsed:
                    if not isinstance(row, dict):
                        continue
                    try:
                        r_idx = int(row.get("index"))
                    except (TypeError, ValueError):
                        continue
                    corrected = str(row.get("corrected_text") or "").strip()
                    if r_idx not in valid_indices or not corrected:
                        continue
                    reps = []
                    if isinstance(row.get("replacements"), list):
                        for rep in row["replacements"]:
                            if not isinstance(rep, dict):
                                continue
                            orig = str(rep.get("original") or "").strip()
                            corr = str(rep.get("corrected") or "").strip()
                            term = str(rep.get("term") or corr).strip()
                            if orig and corr and orig != corr:
                                reps.append({"original": orig, "corrected": corr, "term": term})
                    out[r_idx] = {"corrected_text": corrected, "replacements": reps}
        return out

    # -----------------------------------------------------------------------
    # High-Level Task Methods (Online LLM -> Seamless Offline NLP Engine)
    # -----------------------------------------------------------------------
    def generate_summary(
        self,
        db: Session | None,
        meeting_title: str,
        scene_type: str,
        segments: list[dict[str, Any]],
        participants: list[str],
        template_instructions: str = "",
        rag_context: str = "",
        decisions: list[dict[str, Any]] | None = None,
        risks: list[dict[str, Any]] | None = None,
        language: str = "zh",
        llm_config: LLMConfig | None = None,
    ) -> str:
        transcript_text = self._format_transcript_lines(segments)
        summaries: list[str] = []
        for batch in self._transcript_batches(transcript_text):
            sys_p, usr_p = render_prompt(
                SUMMARY_PROMPT,
                language=language,
                meeting_title=meeting_title,
                scene_type=scene_type,
                participants="、".join(participants) if participants else "未指定",
                template_instructions=template_instructions or "标准结构化纪要",
                rag_context=rag_context[:1800] if rag_context else "无额外知识库上下文",
                transcript=batch,
            )
            llm_out = self.chat_completion_sync(
                [{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}],
                db=db,
                temperature=0.2,
                llm_config=llm_config,
            )
            if llm_out and llm_out.strip():
                summaries.append(llm_out.strip())
        if summaries:
            if len(summaries) > 1:
                reduce_sys = (
                    "你是资深会议纪要主编。请将多段分段会议摘要合并精炼为一份连贯、不重复的全局执行摘要（200~400字），保留关键决议、数字、负责人与核心结论。"
                    if not (language or "zh").lower().startswith("en")
                    else "You are an executive meeting editor. Consolidate these multi-part summaries into one cohesive, non-redundant executive summary preserving key decisions, figures, and owners."
                )
                reduced = self.chat_completion_sync(
                    [
                        {"role": "system", "content": reduce_sys},
                        {
                            "role": "user",
                            "content": f"会议标题：{meeting_title}\n\n分段摘要：\n"
                            + "\n\n---\n\n".join(summaries),
                        },
                    ],
                    db=db,
                    temperature=0.15,
                    max_tokens=1024,
                    llm_config=llm_config,
                )
                if reduced and reduced.strip():
                    return reduced.strip()
            return "\n\n".join(summaries)

        return self._offline_generate_summary(
            meeting_title=meeting_title,
            scene_type=scene_type,
            segments=segments,
            participants=participants,
            rag_context=rag_context,
            decisions=decisions or [],
            risks=risks or [],
            language=language,
        )

    def generate_sections(
        self,
        db: Session | None,
        meeting_title: str,
        scene_type: str,
        segments: list[dict[str, Any]],
        template_sections: list[dict[str, Any]] | None = None,
        rag_context: str = "",
        language: str = "zh",
        llm_config: LLMConfig | None = None,
    ) -> list[dict[str, Any]]:
        transcript_text = self._format_transcript_lines(segments)
        tpl_str = json.dumps(template_sections or [], ensure_ascii=False)
        normalized_all: list[dict[str, Any]] = []
        seen_sections: set[tuple[str, str, tuple[str, ...]]] = set()
        llm_parsed_ok = False
        for batch in self._transcript_batches(transcript_text):
            sys_p, usr_p = render_prompt(
                SECTIONS_PROMPT,
                language=language,
                meeting_title=meeting_title,
                scene_type=scene_type,
                template_sections=tpl_str,
                rag_context=rag_context[:1500] if rag_context else "无",
                transcript=batch,
            )
            llm_out = self.chat_completion_sync(
                [{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}],
                db=db,
                temperature=0.2,
                llm_config=llm_config,
            )
            parsed = extract_json_payload(llm_out or "")
            if not isinstance(parsed, list):
                continue
            llm_parsed_ok = True
            for item in parsed:
                if not isinstance(item, dict):
                    continue
                pts = item.get("points") or item.get("key_points") or item.get("bullets") or []
                if isinstance(pts, str):
                    pts = [pts]
                ts = item.get("timestamp") or item.get("time_range") or ""
                section = {
                    "title": str(item.get("title") or f"章节 {len(normalized_all) + 1}"),
                    "timestamp": str(ts),
                    "summary": str(item.get("summary") or ""),
                    "points": [str(p) for p in pts if str(p).strip()],
                    "speakers": [str(s) for s in (item.get("speakers") or [])],
                }
                key = (section["title"], section["summary"], tuple(section["points"]))
                if key in seen_sections:
                    continue
                seen_sections.add(key)
                normalized_all.append(section)
        if normalized_all or llm_parsed_ok:
            return normalized_all

        return self._offline_generate_sections(
            scene_type=scene_type,
            segments=segments,
            template_sections=template_sections or [],
            language=language,
        )

    def extract_decisions(
        self,
        db: Session | None,
        meeting_title: str,
        segments: list[dict[str, Any]],
        rag_context: str = "",
        language: str = "zh",
        llm_config: LLMConfig | None = None,
    ) -> list[dict[str, Any]]:
        transcript_text = self._format_transcript_lines(segments)
        out: list[dict[str, Any]] = []
        seen_decisions: set[str] = set()
        llm_parsed_ok = False
        for batch in self._transcript_batches(transcript_text):
            sys_p, usr_p = render_prompt(
                DECISIONS_PROMPT,
                language=language,
                meeting_title=meeting_title,
                rag_context=rag_context[:1200] if rag_context else "无",
                transcript=batch,
            )
            llm_out = self.chat_completion_sync(
                [{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}],
                db=db,
                temperature=0.1,
                llm_config=llm_config,
            )
            parsed = extract_json_payload(llm_out or "")
            if not isinstance(parsed, list):
                continue
            llm_parsed_ok = True
            for item in parsed:
                if isinstance(item, str) and item.strip():
                    candidate = {"decision": item.strip(), "owner": "", "rationale": "", "timestamp": ""}
                elif isinstance(item, dict):
                    dec = str(item.get("decision") or item.get("content") or item.get("title") or "").strip()
                    if not dec:
                        continue
                    candidate = {
                        "decision": dec,
                        "owner": str(item.get("owner") or ""),
                        "rationale": str(item.get("rationale") or ""),
                        "timestamp": str(item.get("timestamp") or ""),
                    }
                else:
                    continue
                dedupe_key = " ".join(candidate["decision"].split()).casefold()
                if dedupe_key not in seen_decisions:
                    seen_decisions.add(dedupe_key)
                    out.append(candidate)
        if out or llm_parsed_ok:
            return out

        return self._offline_extract_decisions(segments)

    def extract_risks(
        self,
        db: Session | None,
        meeting_title: str,
        segments: list[dict[str, Any]],
        rag_context: str = "",
        language: str = "zh",
        llm_config: LLMConfig | None = None,
    ) -> list[dict[str, Any]]:
        transcript_text = self._format_transcript_lines(segments)
        out: list[dict[str, Any]] = []
        seen_risks: set[str] = set()
        llm_parsed_ok = False
        for batch in self._transcript_batches(transcript_text):
            sys_p, usr_p = render_prompt(
                RISKS_PROMPT,
                language=language,
                meeting_title=meeting_title,
                rag_context=rag_context[:1200] if rag_context else "无",
                transcript=batch,
            )
            llm_out = self.chat_completion_sync(
                [{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}],
                db=db,
                temperature=0.1,
                llm_config=llm_config,
            )
            parsed = extract_json_payload(llm_out or "")
            if not isinstance(parsed, list):
                continue
            llm_parsed_ok = True
            for item in parsed:
                if isinstance(item, str) and item.strip():
                    candidate = {
                        "risk": item.strip(), "severity": "medium", "mitigation": "",
                        "owner": "", "timestamp": "",
                    }
                elif isinstance(item, dict):
                    rk = str(item.get("risk") or item.get("content") or item.get("title") or "").strip()
                    if not rk:
                        continue
                    candidate = {
                        "risk": rk,
                        "severity": str(item.get("severity") or "medium"),
                        "mitigation": str(item.get("mitigation") or ""),
                        "owner": str(item.get("owner") or ""),
                        "timestamp": str(item.get("timestamp") or ""),
                    }
                else:
                    continue
                dedupe_key = " ".join(candidate["risk"].split()).casefold()
                if dedupe_key not in seen_risks:
                    seen_risks.add(dedupe_key)
                    out.append(candidate)
        if out or llm_parsed_ok:
            return out

        return self._offline_extract_risks(segments)

    def extract_action_items(
        self,
        db: Session | None,
        meeting_title: str,
        segments: list[dict[str, Any]],
        participants: list[dict[str, Any]],
        meeting_date: datetime | None = None,
        language: str = "zh",
        llm_config: LLMConfig | None = None,
    ) -> list[dict[str, Any]]:
        transcript_text = self._format_transcript_lines(segments)
        p_names = [p.get("name", "") for p in participants if p.get("name")]
        results: list[dict[str, Any]] = []
        seen_tasks: set[tuple[str, str]] = set()
        llm_parsed_ok = False
        for batch in self._transcript_batches(transcript_text):
            sys_p, usr_p = render_prompt(
                ACTION_ITEMS_PROMPT,
                language=language,
                meeting_title=meeting_title,
                meeting_date=(meeting_date or utc_now()).strftime("%Y-%m-%d"),
                participants="、".join(p_names) if p_names else "未指定",
                transcript=batch,
            )
            llm_out = self.chat_completion_sync(
                [{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}],
                db=db,
                temperature=0.1,
                llm_config=llm_config,
            )
            parsed = extract_json_payload(llm_out or "")
            if not isinstance(parsed, list):
                continue
            llm_parsed_ok = True
            for item in parsed:
                if not isinstance(item, dict):
                    continue
                title = str(item.get("title") or "").strip()
                if not title:
                    continue
                assignee_name = str(item.get("assignee_name") or "").strip()
                matched_p = self._match_participant(assignee_name, participants)
                src_ts = item.get("source_timestamp")
                ts_float = self._parse_ts_to_float(src_ts)
                priority = str(item.get("priority") or "medium").lower()
                if priority not in {"low", "medium", "high", "urgent"}:
                    priority = "medium"
                task = {
                    "title": title[:280],
                    "description": str(item.get("description") or title),
                    "assignee_name": matched_p["name"] if matched_p else (assignee_name or "待分配"),
                    "assignee_id": matched_p["id"] if matched_p else None,
                    "due_date": item.get("due_date") or parse_due_date(title, meeting_date),
                    "priority": priority,
                    "source_timestamp": ts_float,
                }
                dedupe_key = (" ".join(task["title"].split()).casefold(), task["assignee_name"].casefold())
                if dedupe_key not in seen_tasks:
                    seen_tasks.add(dedupe_key)
                    results.append(task)
        if results or llm_parsed_ok:
            return results

        return self._offline_extract_action_items(segments, participants, meeting_date)

    def translate_text(
        self,
        db: Session | None,
        content: str,
        source_language: str = "zh",
        target_language: str = "en",
        glossary_terms: list[dict[str, Any]] | None = None,
        polish: bool = True,
        llm_config: LLMConfig | None = None,
    ) -> str:
        if not content or not content.strip():
            return ""
        llm_config = llm_config or get_llm_config(db)
        if not llm_config.is_configured:
            return self._offline_translate(content, source_language, target_language, glossary_terms or [], polish)
        glossary_lines = "\n".join(
            f"- {g.get('source_term', '')} => {g.get('target_term', '')}"
            for g in (glossary_terms or [])[:40]
            if g.get("source_term")
        )
        translated = []
        # Process source ranges in reading order, with at most three levels of
        # splitting per input chunk. Never append the provider's partial reply.
        pending = [(0, len(content), 0)]
        while pending:
            start, end, depth = pending.pop()
            if end - start > 6000:
                boundary = content.rfind("\n", start + 3000, start + 6000)
                cut = boundary + 1 if boundary >= 0 else start + 6000
                pending.append((cut, end, 0))
                end = cut
            piece = content[start:end]
            if not piece.strip():
                continue
            sys_p, usr_p = render_prompt(
                TRANSLATION_POLISH_PROMPT,
                language="en" if target_language.lower().startswith("en") else "zh",
                source_language=source_language,
                target_language=target_language,
                glossary=glossary_lines or "None",
                content=piece,
            )
            try:
                result = self.chat_completion_sync(
                    [{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}],
                    db=db,
                    temperature=0.2,
                    llm_config=llm_config,
                    require_complete=True,
                )
            except _IncompleteCompletion as exc:
                if exc.reason == "length":
                    cut = start + _translation_cut(piece)
                    if depth < 3 and content[start:cut].strip() and content[cut:end].strip():
                        pending.append((cut, end, depth + 1))
                        pending.append((start, cut, depth + 1))
                        continue
                    raise ValueError("云端译文超出输出长度限制，已保留原有译文。请缩短原文或更换模型后重试。") from exc
                raise ValueError("云端未返回完整译文，已保留原有译文。请检查模型配置后重试。") from exc
            if not result:
                if depth or translated:
                    raise ValueError("云端翻译中断，已保留原有译文。请检查网络后重试。")
                # If the service was unreachable from the start, translate the
                # whole document locally once. Never mix a fallback into a retry.
                return self._offline_translate(content, source_language, target_language, glossary_terms or [], polish)
            translated.append(result)
        return "\n".join(translated)

    @staticmethod
    def _detect_sql_dialect(db: Session | None) -> str:
        if db is None:
            return "sqlite"
        try:
            bind = db.get_bind()
            name = str(getattr(getattr(bind, "dialect", None), "name", "") or "").lower()
            if "mysql" in name:
                return "mysql"
        except Exception:
            pass
        return "sqlite"

    def generate_sql_from_question(
        self,
        db: Session | None,
        question: str,
        meeting_id: int | None = None,
        llm_config: LLMConfig | None = None,
    ) -> tuple[str, str]:
        dialect = self._detect_sql_dialect(db)
        sys_p, usr_p = render_prompt(
            SQL_AGENT_PROMPT,
            language="zh",
            schema=DATABASE_SCHEMA_DESCRIPTION,
            question=question,
            meeting_id=str(meeting_id) if meeting_id is not None else "全局（未指定）",
        )
        if dialect == "mysql":
            sys_p += (
                "\n【当前运行数据库方言：MySQL 8.0】请生成标准 MySQL 8.0 只读 SELECT 语法"
                "（例如当前日期用 CURDATE()，日期格式化用 DATE_FORMAT，字符串拼接用 CONCAT，切勿使用 SQLite 专有的 strftime 或 date('now')）。"
            )
        llm_out = self.chat_completion_sync(
            [{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}],
            db=db,
            temperature=0.0,
            llm_config=llm_config,
        )
        parsed = extract_json_payload(llm_out or "")
        if isinstance(parsed, dict) and parsed.get("sql"):
            return str(parsed["sql"]).strip(), str(parsed.get("explanation") or "由 LLM SQL Agent 生成")

        return self._offline_question_to_sql(question, meeting_id, db=db)

    def repair_sql_from_error(
        self,
        db: Session | None,
        question: str,
        failed_sql: str,
        error_msg: str,
        meeting_id: int | None = None,
        llm_config: LLMConfig | None = None,
    ) -> Optional[tuple[str, str]]:
        """Ask the LLM once to fix an invalid SQLite/MySQL SELECT query using the execution error."""
        cfg = llm_config if llm_config is not None else get_llm_config(db)
        if not cfg.is_configured:
            return None
        dialect = self._detect_sql_dialect(db)
        dialect_label = "MySQL 8.0" if dialect == "mysql" else "SQLite"
        sys_p, usr_p = render_prompt(
            SQL_AGENT_PROMPT,
            language="zh",
            schema=DATABASE_SCHEMA_DESCRIPTION,
            question=question,
            meeting_id=str(meeting_id) if meeting_id is not None else "全局（未指定）",
        )
        if dialect == "mysql":
            sys_p += (
                "\n【当前运行数据库方言：MySQL 8.0】请生成标准 MySQL 8.0 只读 SELECT 语法"
                "（例如当前日期用 CURDATE()，日期格式化用 DATE_FORMAT，字符串拼接用 CONCAT，切勿使用 SQLite 专有的 strftime 或 date('now')）。"
            )
        repair_msg = (
            f"上一条生成的 SQL 执行失败，请修正并仅返回合法只读 {dialect_label} SELECT：\n"
            f"失败 SQL：{failed_sql}\n"
            f"报错信息：{error_msg}\n"
            "请以 JSON 返回 {\"sql\": \"...\", \"explanation\": \"...\"}"
        )
        llm_out = self.chat_completion_sync(
            [
                {"role": "system", "content": sys_p},
                {"role": "user", "content": usr_p},
                {"role": "user", "content": repair_msg},
            ],
            db=db,
            temperature=0.0,
            llm_config=cfg,
        )
        parsed = extract_json_payload(llm_out or "")
        if isinstance(parsed, dict) and parsed.get("sql"):
            return str(parsed["sql"]).strip(), str(parsed.get("explanation") or "由 LLM SQL Agent 自动修正")
        return None

    def generate_email_draft(
        self,
        db: Session | None,
        meeting_title: str,
        meeting_date: str,
        recipients: str,
        summary: str,
        decisions: list[Any],
        action_items: list[dict[str, Any]],
        risks: list[Any],
        language: str = "zh",
        custom_note: str | None = None,
        llm_config: LLMConfig | None = None,
        glossary_terms: list[dict[str, Any]] | None = None,
    ) -> tuple[str, str]:
        dec_str = "\n".join(f"- {self._stringify_item(d, ('decision', 'content', 'title'))}" for d in decisions) or "无"
        risk_str = "\n".join(f"- {self._stringify_item(r, ('risk', 'content', 'title'))}" for r in risks) or "无"
        act_str = (
            "\n".join(
                f"- {a.get('title', '')} | 负责人：{a.get('assignee_name') or '待分配'} | "
                f"截止：{a.get('due_date') or '待定'} | 优先级：{a.get('priority', 'medium')}"
                for a in action_items
            )
            or "无"
        )
        sys_p, usr_p = render_prompt(
            EMAIL_DRAFT_PROMPT,
            language="en" if language == "en" else "zh",
            meeting_title=meeting_title,
            meeting_date=meeting_date,
            email_language=language,
            tone="专业、清晰、友好" + (f"；补充要求：{custom_note}" if custom_note else ""),
            recipients=recipients or "全体参会人",
            summary=summary or "详见本次会议纪要",
            decisions=dec_str,
            action_items=act_str,
            risks=risk_str,
        )
        llm_out = self.chat_completion_sync(
            [{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}],
            db=db,
            temperature=0.25,
            llm_config=llm_config,
        )
        parsed = extract_json_payload(llm_out or "")
        if isinstance(parsed, dict) and parsed.get("subject") and parsed.get("body_markdown"):
            return str(parsed["subject"]).strip(), str(parsed["body_markdown"]).strip()

        return self._offline_generate_email_draft(
            meeting_title=meeting_title,
            meeting_date=meeting_date,
            summary=summary,
            decisions=decisions,
            action_items=action_items,
            risks=risks,
            language=language,
            custom_note=custom_note,
            glossary_terms=glossary_terms or [],
        )

    def build_qa_messages(
        self,
        meeting_title: str,
        question: str,
        transcript_context: str,
        minutes_context: str,
        rag_context: str,
        sql_context: str,
        history: list[dict[str, str]] | None = None,
    ) -> list[dict[str, str]]:
        sys_p, usr_p = render_prompt(
            MEETING_QA_PROMPT,
            language="zh",
            meeting_title=meeting_title,
            question=question,
            transcript_context=transcript_context or "当前暂无直接匹配的转写片段。",
            minutes_context=minutes_context or "当前会议尚未生成纪要文档。",
            rag_context=rag_context or "无相关知识库片段。",
            sql_context=sql_context or "本次提问未触发 SQL 统计查询。",
        )
        msgs: list[dict[str, str]] = [{"role": "system", "content": sys_p}]
        for turn in (history or [])[-4:]:
            role = turn.get("role")
            content = turn.get("content")
            if role in {"user", "assistant"} and content:
                msgs.append({"role": role, "content": content[:800]})
        msgs.append({"role": "user", "content": usr_p})
        return msgs

    def compose_offline_qa_answer(
        self,
        meeting_title: str,
        question: str,
        transcript_hits: list[dict[str, Any]],
        minutes_data: dict[str, Any] | None,
        rag_hits: list[dict[str, Any]],
        sql_result: dict[str, Any] | None,
        action_items: list[dict[str, Any]],
    ) -> str:
        """Synthesize a high-signal, grounded, timestamp-cited response for streaming QA fallback."""
        q_lower = question.lower()
        parts: list[str] = []

        # A task list is easier to read as one assignment per line. The client
        # can still show the full query and all returned rows on request.
        if sql_result and sql_result.get("rows") is not None:
            rows = sql_result.get("rows") or []
            cols = sql_result.get("columns") or []
            if {"title", "assignee_name", "due_date", "status"}.issubset(cols):
                scope = "本场会议" if "本场会议" in sql_result.get("summary", "") else "查询结果"
                parts.append(f"**{scope} · 找到 {len(rows)} 项符合条件的待办**")
                assignments = []
                for row in rows[:8]:
                    item = row if isinstance(row, dict) else dict(zip(cols, row))
                    who = item.get("assignee_name") or "未指派"
                    status = _STATUS_ZH.get(item.get("status"), item.get("status") or "未知")
                    meeting = f"　《{item['meeting_title']}》" if scope == "查询结果" and item.get("meeting_title") else ""
                    assignments.append(f"- **{who}**　{item.get('title')}　"
                                       f"截止 {item.get('due_date') or '待定'} · {status}{meeting}")
                if assignments:
                    parts.append("\n".join(assignments))
                if len(rows) > 8:
                    parts.append("更多记录可展开查询结果查看。")
            else:
                parts.append(f"**只读 SQL 查询**\n{sql_result.get('summary', '')}")
                if rows and cols:
                    parts.append("\n".join("- " + "，".join(f"{c} {row.get(c, '—')}" for c in cols[:5])
                                           for row in rows[:8] if isinstance(row, dict)))

        # 2. Decisions / Risks / Summary targeted queries
        wants_decisions = any(k in q_lower for k in ("决议", "结论", "拍板", "共识", "决定", "decision"))
        wants_risks = any(k in q_lower for k in ("风险", "阻塞", "隐患", "痛点", "担心", "risk", "blocker"))
        wants_summary = any(k in q_lower for k in ("总结", "摘要", "概述", "讲了什么", "核心内容", "summary"))
        wants_actions = any(k in q_lower for k in ("待办", "代办", "行动项", "任务", "负责", "截止", "action", "todo"))

        if minutes_data:
            if wants_summary and minutes_data.get("summary"):
                parts.append(f"**会议执行摘要（《{meeting_title}》）**\n{minutes_data['summary']}")
            if wants_decisions:
                decs = minutes_data.get("decisions") or []
                if decs:
                    lines = [f"{i + 1}. {self._stringify_item(d, ('decision', 'content', 'title'))}" for i, d in enumerate(decs)]
                    parts.append("**核心决议事项**\n" + "\n".join(lines))
            if wants_risks:
                risks = minutes_data.get("risks") or []
                if risks:
                    lines = [f"- {self._stringify_item(r, ('risk', 'content', 'title'))}" for r in risks]
                    parts.append("**识别到的风险点与阻塞项**\n" + "\n".join(lines))

        if wants_actions and action_items and not sql_result:
            act_lines = [
                f"- **{a.get('title')}**（负责人：{a.get('assignee_name') or '待分配'}，截止：{a.get('due_date') or '待定'}，状态：{_STATUS_ZH.get(a.get('status'), '未知')}，优先级：{_PRIORITY_ZH.get(a.get('priority'), '未知')}）"
                for a in action_items[:8]
            ]
            parts.append(f"**本次会议待办事项（共 {len(action_items)} 条）**\n" + "\n".join(act_lines))

        # Task status comes from the tracker. Old spoken instructions can be
        # stale or cancelled and must not contradict a filtered result.
        if transcript_hits and not sql_result:
            t_lines = []
            for hit in transcript_hits[:4]:
                ts = hit.get("timestamp") or format_timestamp(hit.get("start_time"))
                sp = hit.get("speaker") or hit.get("speaker_name") or "发言人"
                txt = (hit.get("snippet") or hit.get("text") or "").strip()
                speaker = f"{sp}　" if sp not in ("未标注", "发言人") else ""
                t_lines.append(f"- `[{ts}]` {speaker}{txt}")
            parts.append("**相关会议发言溯源**\n" + "\n".join(t_lines))

        # 4. Knowledge Base RAG citations
        if rag_hits and (
            any(k in q_lower for k in ("知识库", "资料", "术语", "历史", "文档", "模板", "rag", "规范", "标准"))
            or not parts
        ):
            r_lines = []
            for hit in rag_hits[:4]:
                st = hit.get("source_type", "knowledge")
                title = hit.get("title", "参考资料")
                snip = (hit.get("snippet") or "").strip().replace("\n", " ")[:150]
                r_lines.append(f"- **[{st}] {title}**：{snip}")
            parts.append("**知识库 Hybrid RAG 参考资料**\n" + "\n".join(r_lines))

        if not parts:
            parts.append(
                f"关于《{meeting_title}》的提问「{question}」，当前会议记录中未检出直接匹配的语句。"
                "建议补充相关转写或先运行「一键生成结构化纪要」后再追问。"
            )

        return "\n\n".join(parts)

    # -----------------------------------------------------------------------
    # Offline Heuristic Implementations
    # -----------------------------------------------------------------------
    @staticmethod
    def _format_transcript_lines(segments: list[dict[str, Any]]) -> str:
        lines = []
        for s in segments:
            ts = format_timestamp(s.get("start_time", 0.0))
            sp = s.get("speaker_name") or "发言人"
            txt = (s.get("cleaned_text") or s.get("text") or "").strip()
            if txt:
                lines.append(f"[{ts}] {sp}: {txt}")
        return "\n".join(lines)

    @staticmethod
    def _stringify_item(item: Any, keys: tuple[str, ...]) -> str:
        if isinstance(item, str):
            return item.strip()
        if isinstance(item, dict):
            for k in keys:
                val = item.get(k)
                if val:
                    extra = f" [{item['timestamp']}]" if item.get("timestamp") else ""
                    return f"{str(val).strip()}{extra}"
        return str(item)

    @staticmethod
    def _parse_ts_to_float(val: Any) -> Optional[float]:
        if val is None or val == "":
            return None
        if isinstance(val, (int, float)):
            return float(val)
        s = str(val).strip()
        m = re.match(r"^(?:(\d+):)?(\d{1,2}):(\d{2})$", s)
        if m:
            h = int(m.group(1) or 0)
            mins = int(m.group(2))
            sec = int(m.group(3))
            return float(h * 3600 + mins * 60 + sec)
        try:
            return float(s)
        except Exception:
            return None

    @staticmethod
    def _match_participant(
        name_hint: str, participants: list[dict[str, Any]]
    ) -> Optional[dict[str, Any]]:
        if not name_hint or not name_hint.strip():
            return None
        hint = name_hint.strip().casefold()

        def _candidates(p: dict[str, Any]) -> list[str]:
            name = str(p.get("name") or "").strip()
            raw_aliases = re.split(r"[,，/|;；]", str(p.get("aliases") or ""))
            return [v.casefold() for v in [name, *(a.strip() for a in raw_aliases)] if v.strip()]

        def _contains(haystack: str, needle: str) -> bool:
            # ASCII names need token boundaries ("Li" must not match "Alice");
            # CJK names have no separators, so an unambiguous substring is allowed.
            if needle.isascii():
                return re.search(
                    rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", haystack
                ) is not None
            return needle in haystack

        # Prefer an exact name/alias match regardless of participant ordering.
        for p in participants:
            if hint in _candidates(p):
                return p

        # Accept a partial match only when exactly one participant fits.
        matches: list[dict[str, Any]] = []
        for p in participants:
            for cand in _candidates(p):
                if len(cand) >= 2 and len(hint) >= 2 and (
                    _contains(hint, cand) or _contains(cand, hint)
                ):
                    matches.append(p)
                    break
        if matches and all(m is matches[0] for m in matches):
            return matches[0]
        return None

    @staticmethod
    def _transcript_batches(text: str, limit: int = 6000) -> list[str]:
        """Split formatted transcript on line boundaries so long meetings are not truncated."""
        if len(text) <= limit:
            return [text]
        batches: list[str] = []
        current: list[str] = []
        current_len = 0
        for raw_line in text.splitlines(keepends=True):
            line = raw_line
            while len(line) > limit:
                if current:
                    batches.append("".join(current))
                    current, current_len = [], 0
                batches.append(line[:limit])
                line = line[limit:]
            if current and current_len + len(line) > limit:
                batches.append("".join(current))
                current, current_len = [], 0
            current.append(line)
            current_len += len(line)
        if current:
            batches.append("".join(current))
        return [b for b in batches if b.strip()] or [text[:limit]]

    def _offline_generate_summary(
        self,
        meeting_title: str,
        scene_type: str,
        segments: list[dict[str, Any]],
        participants: list[str],
        rag_context: str,
        decisions: list[dict[str, Any]],
        risks: list[dict[str, Any]],
        language: str = "zh",
    ) -> str:
        # Quoting the transcript keeps names, figures and the speaker's language intact.
        english = language.lower().startswith("en")
        sentences = dict.fromkeys(
            sentence for seg in segments for sentence in _sentences(_segment_text(seg))
        )
        if not sentences:
            return "No transcript available." if english else "暂无可用转写。"

        def score(sentence: str) -> tuple[bool, bool, int]:
            salient = _is_decision(sentence) or _is_risk(sentence) or _is_action(sentence)
            return salient, bool(re.search(r"\d", sentence)), min(len(sentence), 90)

        # Rank first, then restore the original order, including within one ASR segment.
        selected = set(sorted(sentences, key=score, reverse=True)[:3])
        excerpt = " ".join(s for s in sentences if s in selected)
        limit = 700 if english else 350
        if len(excerpt) > limit:
            excerpt = excerpt[:limit].rstrip() + "…"
        if not meeting_title:
            return excerpt
        return f"{meeting_title} — {excerpt}" if english else f"《{meeting_title}》{excerpt}"

    def _offline_generate_sections(
        self,
        scene_type: str,
        segments: list[dict[str, Any]],
        template_sections: list[dict[str, Any]],
        language: str = "zh",
    ) -> list[dict[str, Any]]:
        english = language.lower().startswith("en")
        entries = [(seg, text) for seg in segments if (text := _segment_text(seg))]
        if not entries:
            return []

        # Keep chapters contiguous. Topic buckets used to mix unrelated turns and
        # give overlapping time ranges, sometimes dropping the seventh topic.
        count = min(6, (len(entries) + 2) // 3)
        sections: list[dict[str, Any]] = []
        for idx in range(count):
            group = entries[idx * len(entries) // count : (idx + 1) * len(entries) // count]
            start = min(float(seg.get("start_time") or 0) for seg, _ in group)
            end = max(float(seg.get("end_time") or seg.get("start_time") or 0) for seg, _ in group)
            speakers = []
            points = []
            for seg, text in group:
                speaker = _speaker_name(seg)
                if speaker and speaker not in speakers:
                    speakers.append(speaker)
                label = speaker + (": " if english else "：") if speaker else ""
                points.append(f"[{format_timestamp(seg.get('start_time'))}] {label}{text}")

            # Only describe topics for which there is evidence in this chapter.
            sentences = [s for _, text in group for s in _sentences(text)]
            topics = [
                ("Decisions" if english else "决议", _is_decision),
                ("Risks" if english else "风险", _is_risk),
                ("Follow-up" if english else "待办", _is_action),
            ]
            labels = [label for label, predicate in topics if any(map(predicate, sentences))]
            heading = (" / " if english else "、").join(labels) or ("Discussion" if english else "讨论记录")
            # Short chapters are already covered in full by the timestamped points.
            summary = ""
            if len(group) >= 3:
                summary = next((s for s in sentences if _is_decision(s) or _is_risk(s)), sentences[0])
                if len(summary) > 180:
                    summary = summary[:180].rstrip() + "…"
            prefix = f"{idx + 1}. " if english else "一二三四五六"[idx] + "、"
            sections.append(
                {
                    "title": prefix + heading,
                    "timestamp": f"{format_timestamp(start)} - {format_timestamp(end)}",
                    "summary": summary,
                    "points": points,
                    "speakers": speakers,
                }
            )
        return sections

    def _offline_extract_decisions(self, segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
        decisions: list[dict[str, Any]] = []
        seen: set[str] = set()
        for seg in segments:
            for sentence in _sentences(_segment_text(seg)):
                # A formal numbered resolution can span several semicolon-delimited
                # clauses. Do not promote unrelated clauses just because they follow it.
                enumerated = False
                for clause in re.split(r"[；;]\s*", sentence):
                    clause = clause.strip()
                    if _is_decision(clause):
                        enumerated = True
                    elif not (
                        enumerated and re.match(r"第[一二三四五六七八九十]+[，、,]|[0-9]+[、.]\s", clause)
                        and not _TENTATIVE.search(clause)
                    ):
                        enumerated = False
                        continue
                    key = _statement_key(clause)
                    if key and key not in seen:
                        seen.add(key)
                        decisions.append(
                            {
                                "decision": clause,
                                "owner": "",
                                "rationale": "",
                                "timestamp": format_timestamp(seg.get("start_time")),
                            }
                        )
        return decisions

    def _offline_extract_risks(self, segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
        risks: list[dict[str, Any]] = []
        seen: set[str] = set()
        for seg in segments:
            for sentence in _sentences(_segment_text(seg)):
                if not _is_risk(sentence):
                    continue
                key = _statement_key(sentence)
                if key in seen:
                    continue
                seen.add(key)
                high = re.search(r"高风险|严重|中断|阻塞|\b(?:high risk|critical|blocker)\b", sentence, re.I)
                mitigation = re.search(r"(?:缓解措施|应对方案|mitigation)\s*[:：]\s*(.+)", sentence, re.I)
                risks.append(
                    {
                        "risk": sentence,
                        "severity": "high" if high else "medium",
                        "mitigation": mitigation.group(1) if mitigation else "",
                        "owner": "",
                        "timestamp": format_timestamp(seg.get("start_time")),
                    }
                )
        return risks

    def _offline_extract_action_items(
        self,
        segments: list[dict[str, Any]],
        participants: list[dict[str, Any]],
        meeting_date: datetime | None = None,
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        seen: set[tuple[str, str, str | None]] = set()
        roster = _participant_index(participants)
        for seg in segments:
            for sentence in _sentences(_segment_text(seg)):
                for clause in re.split(r"[；;]\s*|[，,]\s*(?=我(?:负责|来|会|将)|需要)", sentence):
                    clause = clause.strip()
                    if not _is_action(clause):
                        continue
                    name, participant_id = _action_owner(clause, _speaker_name(seg), roster)
                    due = parse_due_date(clause, meeting_date)
                    key = (_statement_key(clause), name, due)
                    if key in seen:
                        continue
                    seen.add(key)
                    priority = "medium"
                    if re.search(r"紧急|立刻|马上|阻塞|\b(?:p0|urgent|asap)\b", clause, re.I):
                        priority = "urgent"
                    elif re.search(r"重点|尽快|本周|\bhigh priority\b", clause, re.I):
                        priority = "high"
                    elif re.search(r"后续|可选|\blow priority\b", clause, re.I):
                        priority = "low"

                    items.append(
                        {
                            "title": clause.rstrip("。.!！")[:120],
                            "description": clause,
                            "assignee_name": name,
                            "assignee_id": participant_id,
                            "due_date": due,
                            "priority": priority,
                            "source_timestamp": float(seg.get("start_time") or 0),
                        }
                    )
        return items

    def _offline_translate(
        self,
        content: str,
        source_language: str,
        target_language: str,
        glossary_terms: list[dict[str, Any]],
        polish: bool = True,
    ) -> str:
        src = (source_language or "zh").lower()
        tgt = (target_language or "en").lower()
        if src == tgt:
            return content.strip()
        local = translate_local(content, src, tgt, glossary_terms)
        if local:
            return local
        if not ((src.startswith("zh") and tgt.startswith("en")) or
                (src.startswith("en") and tgt.startswith("zh"))):
            return "[未配置此语种翻译，保留原文] " + content

        # Build glossary mapping (longest first)
        glossary_pairs: list[tuple[str, str]] = []
        for g in glossary_terms:
            s_term = str(g.get("source_term") or "").strip()
            t_term = str(g.get("target_term") or "").strip()
            if not s_term or not t_term:
                continue
            if tgt.startswith("en"):
                # If target_term is Chinese and source_term is English, map target_term -> source_term
                if re.search(r"[\u4e00-\u9fff]", t_term) and not re.search(r"[\u4e00-\u9fff]", s_term):
                    glossary_pairs.append((t_term, s_term))
                else:
                    glossary_pairs.append((s_term, t_term))
            elif tgt.startswith("zh"):
                if re.search(r"[\u4e00-\u9fff]", t_term):
                    glossary_pairs.append((s_term, t_term))
                else:
                    glossary_pairs.append((t_term, s_term))
        glossary_pairs.sort(key=lambda x: len(x[0]), reverse=True)

        lines = content.splitlines()
        out_lines: list[str] = []

        for line in lines:
            if not line.strip():
                out_lines.append("")
                continue

            # Preserve markdown heading / list prefix
            m_prefix = re.match(r"^(\s*(?:#{1,6}\s+|[-*]\s+|\d+\.\s+)?)(.*)$", line)
            prefix = m_prefix.group(1) if m_prefix else ""
            body = m_prefix.group(2) if m_prefix else line

            translated = body
            if tgt.startswith("en"):
                # 1. Apply glossary
                for k, v in glossary_pairs:
                    if k and k in translated:
                        translated = translated.replace(k, f" {v} ")
                # 2. Apply ZH -> EN phrase dictionary
                for zh_p, en_p in _ZH_TO_EN_PHRASES:
                    if zh_p in translated:
                        translated = translated.replace(zh_p, f" {en_p} ")
                # 3. Normalize punctuation
                translated = (
                    translated.replace("，", ", ")
                    .replace("。", ". ")
                    .replace("；", "; ")
                    .replace("：", ": ")
                    .replace("（", " (")
                    .replace("）", ") ")
                    .replace("、", ", ")
                    .replace("“", '"')
                    .replace("”", '"')
                    .replace("《", '"')
                    .replace("》", '"')
                )
                translated = re.sub(r"\s+([,.;:!?\)])", r"\1", translated)
                translated = re.sub(r"\(\s+", "(", translated)
                translated = re.sub(r"\s{2,}", " ", translated).strip()
                if polish and translated and translated[0].islower():
                    translated = translated[0].upper() + translated[1:]
                # If residual Chinese remains, keep clear bilingual gloss tag for transparency
                if re.search(r"[\u4e00-\u9fff]", translated) and not re.search(r"[A-Za-z]{3,}", translated):
                    translated = f"[EN] {translated}"
            elif tgt.startswith("zh"):
                for k, v in glossary_pairs:
                    if k:
                        is_ascii_k = bool(re.fullmatch(r"[A-Za-z0-9\s._-]+", k))
                        pat = (
                            rf"(?<![A-Za-z0-9]){re.escape(k)}(?![A-Za-z0-9])"
                            if is_ascii_k
                            else re.escape(k)
                        )
                        translated = re.sub(pat, v, translated, flags=re.IGNORECASE)
                for en_p, zh_p in _EN_TO_ZH_PHRASES:
                    is_ascii_p = bool(re.fullmatch(r"[A-Za-z0-9\s._&'-]+", en_p))
                    pat = (
                        rf"(?<![A-Za-z0-9]){re.escape(en_p)}(?![A-Za-z0-9])"
                        if is_ascii_p
                        else re.escape(en_p)
                    )
                    translated = re.sub(pat, zh_p, translated, flags=re.IGNORECASE)
                if polish:
                    translated = re.sub(r"\s*,\s*", "，", translated)
                    translated = re.sub(r"\s*;\s*", "；", translated)
                    translated = re.sub(r"\s*:\s*(?!//)", "：", translated)
                    translated = re.sub(r"\s*\?\s*", "？", translated)
                    translated = re.sub(r"\s*!\s*", "！", translated)
                    translated = re.sub(r"(?<!\d)\.(?!\d)", "。", translated)
                    # Collapse spaces between adjacent Chinese characters while preserving ASCII spacing
                    translated = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", translated)
                    translated = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[，。；：？！])", "", translated)
                translated = re.sub(r"\s{2,}", " ", translated).strip()
            else:
                # Other target languages (e.g. ja): preserve glossary terms & add target label
                for k, v in glossary_pairs:
                    if k and k in translated:
                        translated = translated.replace(k, f"{v} ({k})")
                translated = f"[{tgt.upper()}] {translated}"

            out_lines.append(f"{prefix}{translated}")

        return "[词表参考] " + "\n".join(out_lines)

    def _offline_question_to_sql(
        self, question: str, meeting_id: int | None = None, db: Session | None = None
    ) -> tuple[str, str]:
        q = question.strip()
        ql = q.lower().replace("代办", "待办")
        scoped = meeting_id is not None and any(
            k in ql for k in ("本次", "这次", "当前", "这场", "本场", "这个会议", "本次会议", "this meeting", "current meeting")
        )
        mid = int(meeting_id) if (scoped and meeting_id is not None) else None

        # Detect explicit assignee / participant name mentioned in question
        matched_assignee: str | None = None
        if db is not None:
            try:
                from app.models.entities import Participant

                names = [
                    str(row[0]).strip()
                    for row in db.query(Participant.name).all()
                    if row[0] and len(str(row[0]).strip()) >= 2
                ]
                names.sort(key=len, reverse=True)
                for pname in names:
                    if pname.lower() in ql:
                        matched_assignee = pname
                        break
            except Exception:
                matched_assignee = None

        # 1. Action items per assignee leaderboard (check before general priority/status counts)
        if any(k in ql for k in ("待办", "任务", "行动", "action")) and any(
            k in ql for k in ("每人", "各位负责人", "各负责人", "按负责人", "按人", "工作量", "负责人排行", "排行")
        ):
            where = f"WHERE meeting_id = {mid} " if mid else ""
            return (
                "SELECT assignee_name, COUNT(*) AS total_tasks, "
                "SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS completed_tasks, "
                "SUM(CASE WHEN status = 'pending_confirm' THEN 1 ELSE 0 END) AS pending_tasks "
                f"FROM action_items {where}GROUP BY assignee_name ORDER BY total_tasks DESC LIMIT 50",
                "按负责人统计待办总数、已完成数与待确认数排行",
            )

        # 2. Detailed list of high-priority / urgent / pending / incomplete / assignee action items
        if any(k in ql for k in ("待办", "行动项", "任务", "action", "todo")) and (
            matched_assignee is not None
            or any(
                k in ql for k in ("列出", "明细", "清单", "哪些", "查询", "谁负责", "列一下", "未完成", "高优", "高优先级", "紧急", "未确认", "待确认", "list")
            )
        ) and not any(k in ql for k in ("各优先级", "各状态", "按优先级", "按状态")):
            conds = []
            if mid:
                conds.append(f"a.meeting_id = {mid}")
            if matched_assignee:
                safe_name = matched_assignee.replace("'", "''")
                conds.append(f"a.assignee_name LIKE '%{safe_name}%'")
            if any(k in ql for k in ("紧急", "urgent")) and any(k in ql for k in ("高优", "高优先级", "high")):
                conds.append("a.priority IN ('urgent', 'high')")
            elif any(k in ql for k in ("紧急", "urgent")):
                conds.append("a.priority = 'urgent'")
            elif any(k in ql for k in ("高优", "高优先级", "high")):
                conds.append("a.priority = 'high'")
            if any(k in ql for k in ("未确认", "待确认", "pending")):
                conds.append("a.status = 'pending_confirm'")
            elif any(k in ql for k in ("已完成", "completed")):
                conds.append("a.status = 'completed'")
            elif any(k in ql for k in ("进行中", "in_progress")):
                conds.append("a.status = 'in_progress'")
            elif any(k in ql for k in ("未完成", "open", "incomplete")):
                conds.append("a.status NOT IN ('completed', 'cancelled')")
            where = ("WHERE " + " AND ".join(conds) + " ") if conds else ""
            desc = (
                f"查询负责人「{matched_assignee}」的待办明细"
                if matched_assignee
                else ("查询本场会议的待办明细" if mid else "查询全部会议的待办明细")
            )
            return (
                "SELECT a.id, a.title, a.assignee_name, a.due_date, a.priority, a.status, m.title AS meeting_title "
                f"FROM action_items a LEFT JOIN meetings m ON a.meeting_id = m.id {where}"
                "ORDER BY CASE a.priority WHEN 'urgent' THEN 1 WHEN 'high' THEN 2 WHEN 'medium' THEN 3 ELSE 4 END, "
                "a.due_date ASC LIMIT 50",
                desc,
            )

        # 3. Action items by priority
        if any(k in ql for k in ("优先级", "priority")) and any(
            k in ql for k in ("待办", "任务", "行动", "action", "todo", "统计", "数量", "分布")
        ):
            where = f"WHERE meeting_id = {mid} " if mid else ""
            return (
                f"SELECT priority, COUNT(*) AS item_count FROM action_items {where}"
                "GROUP BY priority ORDER BY item_count DESC LIMIT 50",
                "按优先级统计待办事项数量",
            )

        # 4. Action items by status / general action item stats
        if any(k in ql for k in ("待办", "行动项", "任务", "action", "todo")) and any(
            k in ql for k in ("状态", "分布", "统计", "汇总", "多少", "数量", "count", "status")
        ) and not any(k in ql for k in ("负责人", "每人", "按人", "未确认", "待确认", "逾期", "列出")):
            where = f"WHERE meeting_id = {mid} " if mid else ""
            return (
                f"SELECT status, COUNT(*) AS item_count FROM action_items {where}"
                "GROUP BY status ORDER BY item_count DESC LIMIT 50",
                "按状态统计待办事项分布",
            )

        # 5. Overdue action items (dialect-aware: CURDATE() for MySQL, date('now') for SQLite)
        if any(k in ql for k in ("逾期", "过期", "超期", "overdue")):
            where = f"AND a.meeting_id = {mid} " if mid else ""
            is_mysql = bool(
                db is not None
                and db.get_bind() is not None
                and "mysql" in str(db.get_bind().dialect.name).lower()
            )
            today_expr = "CURDATE()" if is_mysql else "date('now')"
            return (
                "SELECT a.id, a.title, a.assignee_name, a.due_date, a.priority, a.status, m.title AS meeting_title "
                "FROM action_items a LEFT JOIN meetings m ON a.meeting_id = m.id "
                f"WHERE a.due_date IS NOT NULL AND a.due_date < {today_expr} AND a.status NOT IN ('completed', 'cancelled') {where}"
                "ORDER BY a.due_date ASC LIMIT 50",
                "查询当前已逾期的未完成待办事项",
            )

        # 6. General action items fallback list
        if any(k in ql for k in ("待办", "行动项", "任务", "action", "todo")):
            where = f"WHERE a.meeting_id = {mid} " if mid else ""
            return (
                "SELECT a.id, a.title, a.assignee_name, a.due_date, a.priority, a.status, m.title AS meeting_title "
                f"FROM action_items a LEFT JOIN meetings m ON a.meeting_id = m.id {where}"
                "ORDER BY a.created_at DESC LIMIT 50",
                "查询待办事项明细列表",
            )

        # 6. Meeting rooms & occupancy
        if any(k in ql for k in ("会议室", "房间", "room", "占用", "空闲", "可用")):
            return (
                "SELECT r.id, r.name, r.location, r.capacity, r.status, o.name AS organization_name, "
                "COUNT(m.id) AS meeting_count "
                "FROM meeting_rooms r "
                "LEFT JOIN organizations o ON r.organization_id = o.id "
                "LEFT JOIN meetings m ON m.room_id = r.id "
                "GROUP BY r.id ORDER BY meeting_count DESC, r.id ASC LIMIT 50",
                "查询各会议室容量、占用状态及关联会议数",
            )

        # 7. Organization distribution
        if any(k in ql for k in ("组织", "机构", "公司", "organization")):
            return (
                "SELECT o.id, o.name, o.code, "
                "(SELECT COUNT(*) FROM meetings m WHERE m.organization_id = o.id) AS meeting_count, "
                "(SELECT COUNT(*) FROM participants p WHERE p.organization_id = o.id) AS participant_count, "
                "(SELECT COUNT(*) FROM meeting_rooms r WHERE r.organization_id = o.id) AS room_count "
                "FROM organizations o ORDER BY meeting_count DESC, o.id ASC LIMIT 50",
                "统计各组织的会议数、参会人数与会议室数量",
            )

        # 8. Participants stats
        if any(k in ql for k in ("参会人", "成员", "人员", "发言人", "participant")) and not any(
            k in ql for k in ("转写", "发言次数", "时长")
        ):
            return (
                "SELECT p.id, p.name, p.role_title, p.department, p.email, "
                "COUNT(mp.meeting_id) AS attended_meetings "
                "FROM participants p LEFT JOIN meeting_participants mp ON p.id = mp.participant_id "
                "GROUP BY p.id ORDER BY attended_meetings DESC, p.id ASC LIMIT 50",
                "查询参会人信息及参会场次统计",
            )

        # 9. Transcript speaker statistics
        if any(k in ql for k in ("转写", "发言次数", "发言时长", "说话人", "transcript", "speaker")):
            where = f"WHERE meeting_id = {mid} " if mid else ""
            return (
                "SELECT speaker_name, COUNT(*) AS segment_count, "
                "ROUND(SUM(end_time - start_time), 1) AS total_seconds "
                f"FROM transcript_segments {where}GROUP BY speaker_name ORDER BY segment_count DESC LIMIT 50",
                "按说话人统计转写片段数与总发言时长",
            )

        # 10. Glossary stats
        if any(k in ql for k in ("术语", "glossary")):
            return (
                "SELECT category, COUNT(*) AS term_count FROM glossary_terms "
                "GROUP BY category ORDER BY term_count DESC LIMIT 50",
                "按分类统计专业术语表条目数量",
            )

        # 11. Knowledge docs stats
        if any(k in ql for k in ("知识库", "项目资料", "知识文档", "knowledge")):
            return (
                "SELECT category, COUNT(*) AS doc_count FROM knowledge_documents "
                "GROUP BY category ORDER BY doc_count DESC LIMIT 50",
                "按分类统计知识库文档数量",
            )

        # 12. Minutes & version stats
        if any(k in ql for k in ("纪要", "版本", "minutes")):
            return (
                "SELECT d.id, d.meeting_id, d.title, d.current_version, d.status, "
                "(SELECT COUNT(*) FROM minutes_versions v WHERE v.minutes_id = d.id) AS version_count "
                "FROM minutes_documents d ORDER BY d.updated_at DESC LIMIT 50",
                "查询会议纪要状态与历史版本数量",
            )

        # 13. Agent run logs
        if any(k in ql for k in ("agent", "日志", "工具调用", "运行")):
            return (
                "SELECT task_type, status, COUNT(*) AS run_count FROM agent_run_logs "
                "GROUP BY task_type, status ORDER BY run_count DESC LIMIT 50",
                "按任务类型统计 Agent 工具运行次数",
            )

        # 14. Meetings count / scene / status stats
        if any(k in ql for k in ("会议数", "多少场", "场景", "会议统计", "会议分布", "how many meetings")):
            return (
                "SELECT scene_type, status, COUNT(*) AS meeting_count, "
                "ROUND(AVG(audio_duration_sec), 1) AS avg_duration_sec "
                "FROM meetings GROUP BY scene_type, status ORDER BY meeting_count DESC LIMIT 50",
                "按场景类型与状态统计会议数量及平均时长",
            )

        # 15. Default comprehensive meeting overview
        return (
            "SELECT m.id, m.title, m.scene_type, m.status, o.name AS organization_name, r.name AS room_name, "
            "(SELECT COUNT(*) FROM transcript_segments ts WHERE ts.meeting_id = m.id) AS transcript_count, "
            "(SELECT COUNT(*) FROM action_items ai WHERE ai.meeting_id = m.id) AS action_item_count "
            "FROM meetings m "
            "LEFT JOIN organizations o ON m.organization_id = o.id "
            "LEFT JOIN meeting_rooms r ON m.room_id = r.id "
            "ORDER BY m.created_at DESC LIMIT 20",
            "查询会议总览（含组织、会议室、转写数与待办数）",
        )

    def _offline_generate_email_draft(
        self,
        meeting_title: str,
        meeting_date: str,
        summary: str,
        decisions: list[Any],
        action_items: list[dict[str, Any]],
        risks: list[Any],
        language: str = "zh",
        custom_note: str | None = None,
        glossary_terms: list[dict[str, Any]] | None = None,
    ) -> tuple[str, str]:
        lang = (language or "zh").lower()
        dec_list = [self._stringify_item(d, ("decision", "content", "title")) for d in decisions]
        risk_list = [self._stringify_item(r, ("risk", "content", "title")) for r in risks]
        glossary = glossary_terms or []
        note_clean = (custom_note or "").strip()
        # Avoid leaking AI tone/formatting prompt instructions verbatim into the email body
        is_tone_directive = bool(
            note_clean
            and re.search(
                r"^(?:语气|风格|请以|请用|用.*语气|tone\s*:|style\s*:|keep it\b|make it\b)",
                note_clean,
                re.I,
            )
        )
        effective_note = "" if is_tone_directive else note_clean

        def build_zh() -> tuple[str, str]:
            subject = f"【会议纪要与跟进】{meeting_title}（{meeting_date}）"
            lines = [
                "各位参会同事好：",
                "",
                f"感谢参与《{meeting_title}》（时间：{meeting_date}）。现将本次会议的核心摘要、决议事项及行动待办同步如下，请查收并确认：",
                "",
                "### 一、执行摘要",
                summary or "本次会议已按议程完成核心议题讨论，详情请见工作台完整纪要。",
                "",
            ]
            if dec_list:
                lines.append("### 二、关键决议事项")
                for idx, d in enumerate(dec_list, 1):
                    lines.append(f"{idx}. {d}")
                lines.append("")

            lines.append("### 三、待办事项与责任人")
            if action_items:
                lines.append("| 任务事项 | 负责人 | 截止日期 | 优先级 | 状态 |")
                lines.append("| --- | --- | --- | --- | --- |")
                for a in action_items:
                    lines.append(
                        f"| {a.get('title', '')} | {a.get('assignee_name') or '待分配'} | "
                        f"{a.get('due_date') or '待定'} | {_PRIORITY_ZH.get(a.get('priority'), '中')} | {_STATUS_ZH.get(a.get('status'), '待确认')} |"
                    )
            else:
                lines.append("- 本次会议暂无新增待办事项。")
            lines.append("")

            if risk_list:
                lines.append("### 四、风险点与关注事项")
                for r in risk_list:
                    lines.append(f"- {r}")
                lines.append("")

            if effective_note:
                lines.append("### 补充说明")
                lines.append(effective_note)
                lines.append("")

            lines.extend(
                [
                    "如对以上纪要或待办归属有任何补充修改，请直接回复本邮件或在 MeetingMind 会议工作台中在线修订。",
                    "",
                    "顺颂商祺！",
                    "MeetingMind AI 智能会议助手",
                ]
            )
            return subject, "\n".join(lines)

        def _maybe_en(text: str) -> str:
            if not text or not re.search(r"[\u4e00-\u9fff]", text):
                return text
            return self._offline_translate(text, "zh", "en", glossary)

        def build_en() -> tuple[str, str]:
            en_title = _maybe_en(meeting_title)
            en_summary = _maybe_en(summary) if summary else (
                "The meeting concluded as scheduled. Please find the key takeaways and action items below."
            )
            subject = f"[Meeting Follow-Up] {en_title} ({meeting_date})"
            lines = [
                "Hi Team,",
                "",
                f"Thank you for attending **{en_title}** ({meeting_date}). Please review the summary, key decisions, and follow-up action items below:",
                "",
                "### 1. Executive Summary",
                en_summary,
                "",
            ]
            if dec_list:
                lines.append("### 2. Key Decisions")
                for idx, d in enumerate(dec_list, 1):
                    lines.append(f"{idx}. {_maybe_en(d)}")
                lines.append("")

            lines.append("### 3. Action Items")
            if action_items:
                lines.append("| Task | Owner | Due Date | Priority | Status |")
                lines.append("| --- | --- | --- | --- | --- |")
                for a in action_items:
                    en_task = _maybe_en(str(a.get("title", "")))
                    lines.append(
                        f"| {en_task} | {a.get('assignee_name') or 'TBD'} | "
                        f"{a.get('due_date') or 'TBD'} | {a.get('priority', 'medium')} | {a.get('status', 'pending_confirm')} |"
                    )
            else:
                lines.append("- No new action items recorded.")
            lines.append("")

            if risk_list:
                lines.append("### 4. Risks & Blockers")
                for r in risk_list:
                    lines.append(f"- {_maybe_en(r)}")
                lines.append("")

            if effective_note:
                lines.append("### Additional Notes")
                lines.append(_maybe_en(effective_note))
                lines.append("")

            lines.extend(
                [
                    "Please reply directly or update the minutes in MeetingMind Workbench if any adjustments are needed.",
                    "",
                    "Best regards,",
                    "MeetingMind AI Assistant",
                ]
            )
            return subject, "\n".join(lines)

        if lang == "en":
            return build_en()
        if lang == "bilingual":
            zh_sub, zh_body = build_zh()
            en_sub, en_body = build_en()
            return f"{zh_sub} / {en_sub}", f"{zh_body}\n\n---\n\n{en_body}"
        return build_zh()


llm_service = LLMService()
atexit.register(llm_service.close)
