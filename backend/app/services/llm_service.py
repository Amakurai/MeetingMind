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


def get_llm_config(db: Session | None = None) -> LLMConfig:
    runtime = get_runtime_settings(db)
    return LLMConfig(
        api_key=runtime.get("llm_api_key", "").strip(),
        base_url=(runtime.get("llm_base_url", "") or "https://api.openai.com/v1").strip().rstrip("/"),
        model=(runtime.get("llm_model", "") or "gpt-4o-mini").strip(),
    )


# ---------------------------------------------------------------------------
# Bilingual Offline Phrase Dictionary (ZH <-> EN)
# ---------------------------------------------------------------------------
_ZH_TO_EN_PHRASES: list[tuple[str, str]] = [
    # High-level meeting / document headings & structural phrases
    ("会议纪要", "Meeting Minutes"),
    ("课堂笔记", "Class Notes"),
    ("访谈纪要", "Interview Insights"),
    ("执行摘要", "Executive Summary"),
    ("核心议题", "Core Topics"),
    ("关键决议", "Key Decisions"),
    ("决议事项", "Key Decisions"),
    ("风险与阻塞", "Risks & Blockers"),
    ("风险点与阻塞项", "Risks & Blockers"),
    ("待办事项", "Action Items"),
    ("行动项与责任人", "Action Items & Owners"),
    ("行动项", "Action Items"),
    ("产品迭代周会", "Product Iteration Weekly Meeting"),
    ("技术架构评审", "Technical Architecture Review"),
    ("企业客户访谈", "Enterprise Customer Interview"),
    ("客户访谈", "Customer Interview"),
    ("高校课堂", "University Lecture"),
    ("大家好", "Hello everyone"),
    ("同学们好", "Hello class"),
    ("感谢接受", "Thank you for joining"),
    ("今天召开", "Today we are holding"),
    ("今天我们开一下", "Today we are holding"),
    ("重点对齐", "focusing on aligning"),
    ("主要对齐", "primarily aligning on"),
    ("核心研发进度与风险点", "core R&D progress and risks"),
    ("核心研发进度", "core R&D progress"),
    ("研发进展", "R&D progress"),
    ("进展顺利", "is progressing smoothly"),
    ("正式决议如下", "The formal decisions are as follows"),
    ("我们正式拍板结论", "We formally decided the following"),
    ("正式拍板", "formally decided"),
    ("达成共识", "reached consensus"),
    ("上线准出必过项", "a mandatory release gate"),
    ("上线必过项", "a mandatory release gate"),
    ("回归压测", "regression stress testing"),
    ("端到端 UI 验收", "end-to-end UI acceptance"),
    ("端到端验收", "end-to-end acceptance"),
    ("私有化部署", "on-premise deployment"),
    ("纯内网私有化部署", "fully on-premise intranet deployment"),
    ("离线确定性降级引擎", "deterministic offline fallback engine"),
    ("离线降级", "offline fallback"),
    ("混合检索增强生成", "Hybrid RAG"),
    ("混合检索", "hybrid search"),
    ("稀疏检索", "sparse retrieval"),
    ("语义检索", "semantic retrieval"),
    ("向量检索", "vector search"),
    ("纯向量检索", "pure vector search"),
    ("召回准确率", "recall accuracy"),
    ("召回率", "recall rate"),
    ("五大知识源", "five core knowledge sources"),
    ("项目资料", "project documents"),
    ("历史纪要", "historical minutes"),
    ("专业术语表", "domain glossary"),
    ("术语表纠偏", "glossary terminology correction"),
    ("术语纠偏", "terminology correction"),
    ("术语修正", "terminology correction"),
    ("参会人", "participants"),
    ("会议模板", "meeting templates"),
    ("会议室", "meeting rooms"),
    ("语音模块", "speech module"),
    ("语音转写", "speech transcription"),
    ("录音上传", "audio upload"),
    ("实时字幕推流", "live subtitle streaming"),
    ("实时字幕", "live subtitles"),
    ("双语同传", "bilingual simultaneous translation"),
    ("双语翻译", "bilingual translation"),
    ("同声传译", "simultaneous interpretation"),
    ("纪要历史版本", "minutes version history"),
    ("历史版本", "version history"),
    ("版本对比", "version diff"),
    ("一键回滚", "one-click rollback"),
    ("流式会议问答", "streaming meeting Q&A"),
    ("流式问答", "streaming Q&A"),
    ("跟进邮件草稿", "follow-up email draft"),
    ("邮件草稿", "email draft"),
    ("后台管理接口", "admin management APIs"),
    ("后台管理", "admin console"),
    ("动态系统配置", "dynamic system settings"),
    ("只读 SELECT 白名单校验", "strict read-only SELECT allowlist validation"),
    ("只读白名单校验", "read-only allowlist validation"),
    ("严格只读", "strictly read-only"),
    ("拦截一切写入与注入风险", "blocking all write operations and SQL injection risks"),
    ("核心表结构已定稿", "core table schema is finalized"),
    ("已经定稿", "is finalized"),
    ("说话人分离", "Speaker Diarization"),
    ("声纹平滑", "speaker smoothing"),
    ("多人同时发言", "overlapping multi-speaker speech"),
    ("多人重叠发言", "overlapping speech"),
    ("跨国投研会议", "cross-border investment research meetings"),
    ("跨国会议", "cross-border meetings"),
    ("双语路演", "bilingual roadshows"),
    ("金融合规", "financial compliance"),
    ("合规红线", "compliance red line"),
    ("严禁上传公有云", "strictly prohibited from uploading to public cloud"),
    ("内网数据库", "intranet database"),
    ("核心痛点", "core pain points"),
    ("概念验证", "POC"),
    ("试点验证", "POC validation"),
    ("试点", "pilot"),
    ("安全团队评估", "security team review"),
    ("显存墙瓶颈", "memory-wall bottleneck"),
    ("内存带宽受限", "memory-bandwidth bound"),
    ("显存带宽受限", "memory-bandwidth bound"),
    ("计算受限", "compute-bound"),
    ("注意力矩阵", "attention matrix"),
    ("融合计算", "fused computation"),
    ("零精度损失", "exact numerical accuracy with zero precision loss"),
    ("分块加载", "tiled loading"),
    ("切片重叠率", "chunk overlap ratio"),
    ("实验报告", "experiment report"),
    ("评测脚本", "evaluation script"),
    ("全体同学", "all students"),
    ("本周五前", "by this Friday"),
    ("本周四前", "by this Thursday"),
    ("本周三前", "by this Wednesday"),
    ("本周内", "within this week"),
    ("下周一", "next Monday"),
    ("下周", "next week"),
    ("本周", "this week"),
    ("周五前", "by Friday"),
    ("周四前", "by Thursday"),
    ("周三前", "by Wednesday"),
    ("明天", "tomorrow"),
    ("负责人", "Owner"),
    ("截止日期", "Due Date"),
    ("优先级", "Priority"),
    ("风险点", "risk"),
    ("阻塞项", "blocker"),
    ("风险", "risk"),
    ("决议", "decision"),
    ("结论", "conclusion"),
    ("建议", "proposal"),
    ("完成", "complete"),
    ("提交", "submit"),
    ("交付", "deliver"),
    ("优化", "optimize"),
    ("验证", "validate"),
    ("联调", "integration"),
    ("支持", "supports"),
    ("确保", "ensure"),
    ("需要", "requires"),
    ("决定", "decided to"),
    ("启动", "launch"),
    ("工作台", "workbench"),
    ("数据库", "database"),
    ("延迟", "latency"),
    ("以内", "or less"),
    ("毫秒", "ms"),
    ("均已打通", "are fully integrated"),
    ("已完成", "has completed"),
    ("已定稿", "is finalized"),
    ("非常好的问题", "Excellent question"),
    ("结论是肯定的", "The answer is yes"),
    ("工业界最佳实践", "industry best practice"),
    ("客户", "client"),
    ("企业", "enterprise"),
    ("团队", "team"),
    ("会议", "meeting"),
    ("讨论", "discussed"),
    ("纪要", "minutes"),
    ("转写", "transcript"),
    ("摘要", "summary"),
    ("章节", "section"),
    ("第一，", "First, "),
    ("第二，", "Second, "),
    ("第三，", "Third, "),
    ("第一", "First"),
    ("第二", "Second"),
    ("第三", "Third"),
    ("方面，", ": "),
    ("方面", " side"),
    ("主要", "key "),
    ("当前", "Currently, "),
    ("目前", "Currently, "),
    ("同时", "Additionally, "),
    ("并且", "and "),
    ("以及", " and "),
    ("与", " and "),
    ("和", " and "),
    ("由", "assigned to "),
    ("请", "please "),
    ("在", "by "),
    ("将", "will "),
    ("已", "already "),
    ("的", " "),
    # Medical imaging / Cloud-native gateway / LLM interview scenarios (ZH -> EN)
    ("医学影像大模型", "medical imaging foundation model"),
    ("医学影像", "medical imaging"),
    ("多中心临床验证", "multi-center clinical validation"),
    ("临床验证", "clinical validation"),
    ("肿瘤检测", "tumor detection"),
    ("病灶分割", "lesion segmentation"),
    ("假阳性率", "false positive rate"),
    ("灵敏度", "sensitivity"),
    ("特异性", "specificity"),
    ("放射科医生", "radiologists"),
    ("联邦学习", "federated learning"),
    ("数据脱敏", "data anonymization"),
    ("高并发分布式网关", "high-concurrency distributed gateway"),
    ("分布式网关", "distributed gateway"),
    ("API网关", "API gateway"),
    ("限流熔断", "rate limiting and circuit breaking"),
    ("限流", "rate limiting"),
    ("熔断", "circuit breaker"),
    ("负载均衡", "load balancing"),
    ("服务网格", "service mesh"),
    ("灰度发布", "canary deployment"),
    ("蓝绿部署", "blue-green deployment"),
    ("高可用", "high availability"),
    ("容灾切换", "disaster recovery failover"),
    ("连接池", "connection pool"),
    ("令牌桶", "token bucket"),
    ("背压控制", "backpressure control"),
    ("链路追踪", "distributed tracing"),
    ("可观测性", "observability"),
    ("吞吐量", "throughput"),
    ("压测指标", "load test metrics"),
    ("资深大模型算法工程师", "Senior LLM Algorithm Engineer"),
    ("终面访谈", "final interview"),
    ("候选人", "candidate"),
    ("强化学习对齐", "reinforcement learning alignment"),
    ("指令微调", "instruction fine-tuning"),
    ("模型量化", "model quantization"),
    ("分布式训练", "distributed training"),
    ("投机解码", "speculative decoding"),
    ("推理加速", "inference acceleration"),
    ("系统设计能力", "system design capability"),
    ("代码实现能力", "coding proficiency"),
    ("沟通协作能力", "communication and collaboration skills"),
    ("强烈推荐录用", "strong hire recommendation"),
    ("推荐录用", "hire recommendation"),
    ("工具调用", "tool calling"),
    ("上下文窗口", "context window"),
    ("幻觉抑制", "hallucination mitigation"),
    ("评测基准", "evaluation benchmark"),
]

_EN_TO_ZH_PHRASES: list[tuple[str, str]] = [
    # Headings & meeting structure
    ("Meeting Minutes", "会议纪要"),
    ("Executive Summary", "执行摘要"),
    ("Core Topics", "核心议题"),
    ("Key Decisions", "关键决议"),
    ("Risks & Blockers", "风险与阻塞"),
    ("Action Items", "待办事项"),
    ("Next Steps", "后续步骤"),
    ("Follow-up", "跟进"),
    # Conversational & meeting connectors (longest first)
    ("Good morning everyone", "各位上午好"),
    ("Good afternoon everyone", "各位下午好"),
    ("Welcome everyone to", "欢迎各位参加"),
    ("Welcome everyone", "欢迎各位"),
    ("Hello everyone", "大家好"),
    ("Thank you for joining", "感谢各位参加"),
    ("Thank you all", "感谢大家"),
    ("Thank you", "感谢"),
    ("Today we are reviewing", "今天我们重点评审"),
    ("Today we are discussing", "今天我们重点讨论"),
    ("Today we will discuss", "今天我们将讨论"),
    ("Our benchmark shows", "我们的基准测试表明"),
    ("Our results show", "我们的结果显示"),
    ("The main challenge is", "当前主要挑战在于"),
    ("The biggest risk is", "最大的风险在于"),
    ("One key concern is", "一个关键顾虑是"),
    ("We formally decided to", "我们正式决定"),
    ("We have decided to", "我们已决定"),
    ("We decided to", "我们决定"),
    ("we decided", "我们决定"),
    ("We agreed to", "我们一致同意"),
    ("We recommend", "我们建议"),
    ("We need to ensure", "我们需要确保"),
    ("We need to", "我们需要"),
    ("Please make sure", "请务必确保"),
    ("Let's make sure", "请大家确保"),
    ("Going forward", "接下来"),
    ("In summary", "总而言之"),
    ("As a next step", "作为下一步"),
    ("will complete", "将完成"),
    ("will deliver", "将交付"),
    ("will submit", "将提交"),
    ("will prepare", "将准备"),
    ("will coordinate", "将协调"),
    ("will finalize", "将定稿"),
    ("progressing smoothly", "进展顺利"),
    ("is ready for", "已准备好进入"),
    # Medical imaging foundation models (EN -> ZH)
    ("medical imaging foundation model", "医学影像大模型"),
    ("medical imaging", "医学影像"),
    ("foundation model", "基础大模型"),
    ("multi-center clinical trial", "多中心临床试验"),
    ("multi-center clinical validation", "多中心临床验证"),
    ("clinical validation", "临床验证"),
    ("clinical deployment", "临床部署"),
    ("diagnostic accuracy", "诊断准确率"),
    ("false positive rate", "假阳性率"),
    ("false negative rate", "假阴性率"),
    ("tumor segmentation", "肿瘤分割"),
    ("tumor detection", "肿瘤检测"),
    ("lesion segmentation", "病灶分割"),
    ("nodule detection", "结节检测"),
    ("3D CT scan", "三维 CT 扫描"),
    ("CT scans", "CT 影像"),
    ("CT scan", "CT 扫描"),
    ("MRI scans", "MRI 影像"),
    ("MRI", "核磁共振（MRI）"),
    ("radiologists", "放射科医生"),
    ("radiologist", "放射科医生"),
    ("radiology", "放射医学"),
    ("pathology", "病理学"),
    ("clinicians", "临床医生"),
    ("hospital intranet", "医院内网"),
    ("hospital deployment", "医院本地化部署"),
    ("patient privacy", "患者隐私保护"),
    ("data anonymization", "数据脱敏"),
    ("de-identification", "去标识化脱敏"),
    ("federated learning", "联邦学习"),
    ("HIPAA compliance", "HIPAA 合规"),
    ("regulatory compliance", "监管合规"),
    ("DICOM standard", "DICOM 影像标准"),
    ("vision encoder", "视觉编码器"),
    ("zero-shot generalization", "零样本泛化能力"),
    ("zero-shot", "零样本"),
    ("fine-tuning", "微调"),
    ("sensitivity", "灵敏度"),
    ("specificity", "特异性"),
    ("annotation", "标注"),
    ("dataset", "数据集"),
    ("benchmark", "评测基准"),
    ("inference latency", "推理延迟"),
    # Cloud-native / Distributed gateway / AI Engineering (EN -> ZH)
    ("Hybrid RAG", "混合检索增强生成（Hybrid RAG）"),
    ("Speaker Diarization", "说话人分离"),
    ("on-premise deployment", "私有化部署"),
    ("offline fallback", "离线降级"),
    ("distributed gateway", "分布式网关"),
    ("API gateway", "API 网关"),
    ("high concurrency", "高并发"),
    ("rate limiting", "限流策略"),
    ("circuit breaker", "熔断保护"),
    ("load balancing", "负载均衡"),
    ("service mesh", "服务网格"),
    ("canary deployment", "灰度发布"),
    ("gray release", "灰度发布"),
    ("backpressure", "背压控制"),
    ("disaster recovery", "容灾切换"),
    ("failover", "故障转移"),
    ("connection pool", "连接池"),
    ("token bucket", "令牌桶算法"),
    ("observability", "可观测性"),
    ("distributed tracing", "分布式链路追踪"),
    ("zero-downtime", "零停机"),
    ("throughput", "吞吐量"),
    ("microservices", "微服务"),
    ("microservice", "微服务"),
    # LLM Algorithm Interview (EN -> ZH)
    ("final interview", "终面访谈"),
    ("strong hire", "强烈推荐录用"),
    ("hire recommendation", "录用建议"),
    ("candidate", "候选人"),
    ("reinforcement learning", "强化学习"),
    ("speculative decoding", "投机解码"),
    ("distributed training", "分布式训练"),
    ("quantization", "模型量化"),
    ("context window", "上下文窗口"),
    ("hallucination", "幻觉问题"),
    ("tool calling", "工具调用"),
    ("system design", "系统设计"),
    ("onboarding", "入职"),
    # General enterprise & time vocabulary
    ("read-only", "只读"),
    ("real-time", "实时"),
    ("bilingual", "双语"),
    ("cross-border", "跨国"),
    ("architecture", "系统架构"),
    ("performance", "性能"),
    ("security", "安全性"),
    ("compliance", "合规"),
    ("scalability", "可扩展性"),
    ("reliability", "可靠性"),
    ("protocol", "协议"),
    ("evaluation", "评估"),
    ("validation", "验证"),
    ("deployment", "部署"),
    ("integration", "联调集成"),
    ("optimization", "优化"),
    ("transcript", "转写文本"),
    ("minutes", "会议纪要"),
    ("decisions", "决议事项"),
    ("decision", "决议"),
    ("action items", "待办事项"),
    ("action item", "待办事项"),
    ("blockers", "阻塞项"),
    ("blocker", "阻塞项"),
    ("risks", "风险点"),
    ("risk", "风险"),
    ("deadline", "截止日期"),
    ("by Friday", "本周五前"),
    ("by Thursday", "本周四前"),
    ("by Wednesday", "本周三前"),
    ("by Tuesday", "本周二前"),
    ("by Monday", "下周一前"),
    ("next Monday", "下周一"),
    ("next week", "下周"),
    ("this week", "本周"),
    ("tomorrow", "明天"),
    ("latency", "延迟"),
    ("recall", "召回率"),
    ("accuracy", "准确率"),
    ("database", "数据库"),
    ("glossary", "术语表"),
    ("participants", "参会人"),
    ("template", "会议模板"),
    ("meeting", "会议"),
    ("completed", "已完成"),
    ("confirmed", "已确认"),
    ("pending", "待确认"),
    ("urgent", "紧急"),
    ("high priority", "高优先级"),
    ("medium priority", "中优先级"),
    ("low priority", "低优先级"),
    ("production", "生产环境"),
    ("team", "团队"),
    ("model", "模型"),
    ("report", "报告"),
    ("review", "评审"),
    ("schedule", "排期"),
    ("milestone", "里程碑"),
    ("pipeline", "流水线"),
    ("summary", "摘要"),
    ("data", "数据"),
    ("system", "系统"),
]

# Pre-sort longest first to prevent partial prefix clobbering
_ZH_TO_EN_PHRASES.sort(key=lambda pair: len(pair[0]), reverse=True)
_EN_TO_ZH_PHRASES.sort(key=lambda pair: len(pair[0]), reverse=True)


# ---------------------------------------------------------------------------
# Heuristic Date Parsing
# ---------------------------------------------------------------------------
_WEEKDAY_MAP = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
_EN_WEEKDAY_MAP = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}


def parse_due_date(text: str, reference: datetime | None = None) -> Optional[str]:
    """Extract an explicit or relative due date expression and normalize to YYYY-MM-DD."""
    ref = reference or utc_now()
    # Explicit YYYY-MM-DD or YYYY/MM/DD
    m = re.search(r"(20\d{2})[-/年](\d{1,2})[-/月](\d{1,2})日?", text)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"

    # MM月DD日
    m = re.search(r"(\d{1,2})月(\d{1,2})日", text)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        if 1 <= month <= 12 and 1 <= day <= 31:
            return f"{ref.year:04d}-{month:02d}-{day:02d}"

    # 下周X / 本周X / 周X
    m = re.search(r"(下周|本周|这周|周)([一二三四五六日天])", text)
    if m:
        prefix, wd_char = m.group(1), m.group(2)
        target_wd = _WEEKDAY_MAP[wd_char]
        cur_wd = ref.weekday()
        if prefix == "下周":
            delta = (7 - cur_wd) + target_wd
        else:
            delta = target_wd - cur_wd
            if delta < 0:
                delta += 7
        return (ref + timedelta(days=delta)).strftime("%Y-%m-%d")

    if "今天" in text or "今日" in text or re.search(r"\btoday\b", text, re.I):
        return ref.strftime("%Y-%m-%d")
    if "明天" in text or "明日" in text or re.search(r"\btomorrow\b", text, re.I):
        return (ref + timedelta(days=1)).strftime("%Y-%m-%d")
    if "后天" in text:
        return (ref + timedelta(days=2)).strftime("%Y-%m-%d")
    if "本周内" in text or "本周" in text or re.search(r"\bthis week\b", text, re.I):
        delta = max(1, 4 - ref.weekday())
        return (ref + timedelta(days=delta)).strftime("%Y-%m-%d")
    if "下周" in text or re.search(r"\bnext week\b", text, re.I):
        return (ref + timedelta(days=7)).strftime("%Y-%m-%d")
    if "月底" in text or "本月底" in text:
        next_month = (ref.replace(day=28) + timedelta(days=4)).replace(day=1)
        return (next_month - timedelta(days=1)).strftime("%Y-%m-%d")

    m_en = re.search(
        r"\b(next\s+)?(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
        text,
        re.IGNORECASE,
    )
    if m_en:
        is_next = bool(m_en.group(1))
        target_wd = _EN_WEEKDAY_MAP[m_en.group(2).lower()]
        cur_wd = ref.weekday()
        delta = ((7 - cur_wd) + target_wd) if is_next else ((target_wd - cur_wd) % 7 or 7)
        return (ref + timedelta(days=delta)).strftime("%Y-%m-%d")

    return None


# ---------------------------------------------------------------------------
# Unified LLM Service
# ---------------------------------------------------------------------------
class LLMService:
    """Unified LLM adapter with OpenAI-compatible Chat/SSE API and intelligent offline NLP fallback."""

    def __init__(self, timeout: float = 25.0) -> None:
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
        timeout: float = 6.0,
    ) -> dict[str, Any]:
        """Probe external LLM connectivity or verify built-in offline NLP engine without throwing 500."""
        t0 = time.perf_counter()
        base_cfg = get_llm_config(db)
        effective_base = (
            (llm_base_url if llm_base_url is not None else base_cfg.base_url) or "https://api.openai.com/v1"
        ).strip().rstrip("/")
        effective_key = (
            llm_api_key if llm_api_key is not None else base_cfg.api_key
        ).strip()
        effective_model = (
            (llm_model if llm_model is not None else base_cfg.model) or "gpt-4o-mini"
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
                "message": "当前未配置外部 API Key，已启用内置高质量离线引擎（全功能稳定可用）",
            }

        url = f"{cfg.base_url}/chat/completions"
        payload = {
            "model": cfg.model,
            "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 5,
            "temperature": 0.0,
        }
        try:
            client = self._get_sync_client()
            resp = client.post(url, headers=self._headers(cfg), json=payload, timeout=timeout)
            latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
            if 200 <= resp.status_code < 300:
                return {
                    "ok": True,
                    "mode": "external_llm",
                    "model": cfg.model,
                    "base_url": cfg.base_url,
                    "latency_ms": latency_ms,
                    "message": f"外部大模型连通正常（{cfg.model}，响应耗时 {latency_ms}ms）",
                }
            detail = resp.text[:160].strip()
            return {
                "ok": False,
                "mode": "external_llm",
                "model": cfg.model,
                "base_url": cfg.base_url,
                "latency_ms": latency_ms,
                "message": f"外部大模型返回 HTTP {resp.status_code}：{detail or '请检查 API Key、Base URL 与模型名称'}",
            }
        except httpx.TimeoutException:
            latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
            return {
                "ok": False,
                "mode": "external_llm",
                "model": cfg.model,
                "base_url": cfg.base_url,
                "latency_ms": latency_ms,
                "message": f"外部模型请求超时（>{timeout:.0f}s），请检查网络或代理；业务调用时将自动降级至离线引擎",
            }
        except Exception as exc:
            latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
            return {
                "ok": False,
                "mode": "external_llm",
                "model": cfg.model,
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
    ) -> Optional[str]:
        cfg = llm_config if llm_config is not None else get_llm_config(db)
        if not cfg.is_configured:
            return None
        url = f"{cfg.base_url}/chat/completions"
        payload = {
            "model": cfg.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        try:
            client = self._get_sync_client()
            resp = client.post(url, headers=self._headers(cfg), json=payload, timeout=self.timeout)
            resp.raise_for_status()
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
            return content.strip() if isinstance(content, str) and content.strip() else None
        except Exception as exc:
            logger.warning("LLM sync API unavailable (%s); falling back to local NLP engine.", exc)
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
        url = f"{cfg.base_url}/chat/completions"
        payload = {
            "model": cfg.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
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
            url = f"{cfg.base_url}/chat/completions"
            payload = {
                "model": cfg.model,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "stream": True,
            }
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
                                delta = (
                                    chunk_obj.get("choices", [{}])[0]
                                    .get("delta", {})
                                    .get("content")
                                )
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
        sys_p, usr_p = render_prompt(
            SUMMARY_PROMPT,
            language=language,
            meeting_title=meeting_title,
            scene_type=scene_type,
            participants="、".join(participants) if participants else "未指定",
            template_instructions=template_instructions or "标准结构化纪要",
            rag_context=rag_context[:1800] if rag_context else "无额外知识库上下文",
            transcript=transcript_text[:6000],
        )
        llm_out = self.chat_completion_sync(
            [{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}],
            db=db,
            temperature=0.2,
            llm_config=llm_config,
        )
        if llm_out:
            return llm_out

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
        sys_p, usr_p = render_prompt(
            SECTIONS_PROMPT,
            language=language,
            meeting_title=meeting_title,
            scene_type=scene_type,
            template_sections=tpl_str,
            rag_context=rag_context[:1500] if rag_context else "无",
            transcript=transcript_text[:6000],
        )
        llm_out = self.chat_completion_sync(
            [{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}],
            db=db,
            temperature=0.2,
            llm_config=llm_config,
        )
        parsed = extract_json_payload(llm_out or "")
        if isinstance(parsed, list) and parsed:
            normalized = []
            for idx, item in enumerate(parsed):
                if not isinstance(item, dict):
                    continue
                pts = item.get("points") or item.get("key_points") or item.get("bullets") or []
                if isinstance(pts, str):
                    pts = [pts]
                ts = item.get("timestamp") or item.get("time_range") or ""
                normalized.append(
                    {
                        "title": str(item.get("title") or f"章节 {idx + 1}"),
                        "timestamp": str(ts),
                        "summary": str(item.get("summary") or ""),
                        "points": [str(p) for p in pts if str(p).strip()],
                        "speakers": [str(s) for s in (item.get("speakers") or [])],
                    }
                )
            if normalized:
                return normalized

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
        sys_p, usr_p = render_prompt(
            DECISIONS_PROMPT,
            language=language,
            meeting_title=meeting_title,
            rag_context=rag_context[:1200] if rag_context else "无",
            transcript=transcript_text[:6000],
        )
        llm_out = self.chat_completion_sync(
            [{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}],
            db=db,
            temperature=0.1,
            llm_config=llm_config,
        )
        parsed = extract_json_payload(llm_out or "")
        if isinstance(parsed, list) and parsed:
            out: list[dict[str, Any]] = []
            for item in parsed:
                if isinstance(item, str) and item.strip():
                    out.append({"decision": item.strip(), "owner": "", "rationale": "", "timestamp": ""})
                elif isinstance(item, dict):
                    dec = str(item.get("decision") or item.get("content") or item.get("title") or "").strip()
                    if dec:
                        out.append(
                            {
                                "decision": dec,
                                "owner": str(item.get("owner") or ""),
                                "rationale": str(item.get("rationale") or ""),
                                "timestamp": str(item.get("timestamp") or ""),
                            }
                        )
            if out:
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
        sys_p, usr_p = render_prompt(
            RISKS_PROMPT,
            language=language,
            meeting_title=meeting_title,
            rag_context=rag_context[:1200] if rag_context else "无",
            transcript=transcript_text[:6000],
        )
        llm_out = self.chat_completion_sync(
            [{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}],
            db=db,
            temperature=0.1,
            llm_config=llm_config,
        )
        parsed = extract_json_payload(llm_out or "")
        if isinstance(parsed, list) and parsed:
            out: list[dict[str, Any]] = []
            for item in parsed:
                if isinstance(item, str) and item.strip():
                    out.append(
                        {"risk": item.strip(), "severity": "medium", "mitigation": "", "owner": "", "timestamp": ""}
                    )
                elif isinstance(item, dict):
                    rk = str(item.get("risk") or item.get("content") or item.get("title") or "").strip()
                    if rk:
                        out.append(
                            {
                                "risk": rk,
                                "severity": str(item.get("severity") or "medium"),
                                "mitigation": str(item.get("mitigation") or ""),
                                "owner": str(item.get("owner") or ""),
                                "timestamp": str(item.get("timestamp") or ""),
                            }
                        )
            if out:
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
        sys_p, usr_p = render_prompt(
            ACTION_ITEMS_PROMPT,
            language=language,
            meeting_title=meeting_title,
            meeting_date=(meeting_date or utc_now()).strftime("%Y-%m-%d"),
            participants="、".join(p_names) if p_names else "未指定",
            transcript=transcript_text[:6000],
        )
        llm_out = self.chat_completion_sync(
            [{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}],
            db=db,
            temperature=0.1,
            llm_config=llm_config,
        )
        parsed = extract_json_payload(llm_out or "")
        if isinstance(parsed, list) and parsed:
            results: list[dict[str, Any]] = []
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
                results.append(
                    {
                        "title": title[:280],
                        "description": str(item.get("description") or title),
                        "assignee_name": matched_p["name"] if matched_p else (assignee_name or "待分配"),
                        "assignee_id": matched_p["id"] if matched_p else None,
                        "due_date": item.get("due_date") or parse_due_date(title, meeting_date),
                        "priority": priority,
                        "source_timestamp": ts_float,
                    }
                )
            if results:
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
        glossary_lines = "\n".join(
            f"- {g.get('source_term', '')} => {g.get('target_term', '')}"
            for g in (glossary_terms or [])[:40]
            if g.get("source_term")
        )
        sys_p, usr_p = render_prompt(
            TRANSLATION_POLISH_PROMPT,
            language="en" if target_language.lower().startswith("en") else "zh",
            source_language=source_language,
            target_language=target_language,
            glossary=glossary_lines or "None",
            content=content[:6000],
        )
        llm_out = self.chat_completion_sync(
            [{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}],
            db=db,
            temperature=0.2,
            llm_config=llm_config,
        )
        if llm_out:
            return llm_out

        return self._offline_translate(
            content=content,
            source_language=source_language,
            target_language=target_language,
            glossary_terms=glossary_terms or [],
            polish=polish,
        )

    def generate_sql_from_question(
        self,
        db: Session | None,
        question: str,
        meeting_id: int | None = None,
        llm_config: LLMConfig | None = None,
    ) -> tuple[str, str]:
        sys_p, usr_p = render_prompt(
            SQL_AGENT_PROMPT,
            language="zh",
            schema=DATABASE_SCHEMA_DESCRIPTION,
            question=question,
            meeting_id=str(meeting_id) if meeting_id is not None else "全局（未指定）",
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

        return self._offline_question_to_sql(question, meeting_id)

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

        # 1. If SQL query executed, lead with concrete structured data
        if sql_result and sql_result.get("rows") is not None:
            parts.append(f"**数据统计结论（SQL 只读查询）**\n{sql_result.get('summary', '')}")
            rows = sql_result.get("rows") or []
            cols = sql_result.get("columns") or []
            if rows and cols:
                preview_lines = []
                for row in rows[:8]:
                    if isinstance(row, dict):
                        kv = "，".join(f"{c}: {row.get(c, '—')}" for c in cols[:5])
                        preview_lines.append(f"- {kv}")
                if preview_lines:
                    parts.append("\n".join(preview_lines))

        # 2. Decisions / Risks / Summary targeted queries
        wants_decisions = any(k in q_lower for k in ("决议", "结论", "拍板", "共识", "决定", "decision"))
        wants_risks = any(k in q_lower for k in ("风险", "阻塞", "隐患", "痛点", "担心", "risk", "blocker"))
        wants_summary = any(k in q_lower for k in ("总结", "摘要", "概述", "讲了什么", "核心内容", "summary"))
        wants_actions = any(k in q_lower for k in ("待办", "行动项", "任务", "负责", "截止", "action", "todo"))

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
                f"- **{a.get('title')}**（负责人：{a.get('assignee_name') or '待分配'}，截止：{a.get('due_date') or '待定'}，状态：{a.get('status')}，优先级：{a.get('priority')}）"
                for a in action_items[:8]
            ]
            parts.append(f"**本次会议待办事项（共 {len(action_items)} 条）**\n" + "\n".join(act_lines))

        # 3. Grounded transcript citations
        if transcript_hits:
            t_lines = []
            for hit in transcript_hits[:4]:
                ts = hit.get("timestamp") or format_timestamp(hit.get("start_time"))
                sp = hit.get("speaker") or hit.get("speaker_name") or "发言人"
                txt = (hit.get("snippet") or hit.get("text") or "").strip()
                t_lines.append(f"- `[{ts}]` **{sp}**：{txt}")
            parts.append("**相关会议发言溯源**\n" + "\n".join(t_lines))

        # 4. Knowledge Base RAG citations
        if rag_hits and (
            any(k in q_lower for k in ("知识库", "资料", "术语", "历史", "文档", "模板", "rag", "规范", "标准"))
            or len(parts) < 2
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
        if not name_hint:
            return None
        hint = name_hint.strip().lower()
        for p in participants:
            pname = str(p.get("name") or "").strip()
            if pname and (hint == pname.lower() or pname.lower() in hint or hint in pname.lower()):
                return p
            aliases = [a.strip() for a in re.split(r"[,，/|;；]", str(p.get("aliases") or "")) if a.strip()]
            for al in aliases:
                if hint == al.lower() or al.lower() in hint:
                    return p
        return None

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
        scene_label_zh = {"meeting": "会议", "classroom": "课堂", "interview": "访谈"}.get(
            scene_type, "会议"
        )
        speakers = list(dict.fromkeys(s.get("speaker_name") for s in segments if s.get("speaker_name")))
        if not speakers and participants:
            speakers = participants[:5]

        max_end = max((float(s.get("end_time") or 0.0) for s in segments), default=0.0)
        duration_hint = f"（记录时长约 {format_timestamp(max_end)}）" if max_end > 0 else ""

        # Rank sentences by informativeness
        scored_sentences: list[tuple[float, int, str]] = []
        salience_re = re.compile(
            r"(决定|决议|拍板|结论|进展|完成|核心|重点|痛点|风险|目标|优化|突破|达到|采用|上线|启动|架构|实验|SLA|POC|RAG|\d+%|\d+ms)",
            re.IGNORECASE,
        )
        for idx, seg in enumerate(segments):
            txt = (seg.get("cleaned_text") or seg.get("text") or "").strip()
            if not txt:
                continue
            clauses = [c.strip() for c in re.split(r"[。！？!?]", txt) if len(c.strip()) >= 8]
            for cl in clauses:
                hits = len(salience_re.findall(cl))
                pos_bonus = 1.2 if idx == 0 or idx == len(segments) - 1 else 0.4
                length_score = min(len(cl), 90) / 60.0
                scored_sentences.append((hits * 2.0 + pos_bonus + length_score, idx, f"{seg.get('speaker_name', '发言人')}指出{cl}" if idx > 0 and len(cl) < 42 else cl))

        scored_sentences.sort(key=lambda x: x[0], reverse=True)
        picked = sorted(scored_sentences[:3], key=lambda x: x[1])
        core_points = "；".join(p[2].rstrip("。；;") for p in picked)

        if language.lower().startswith("en"):
            base_zh = self._offline_generate_summary(
                meeting_title, scene_type, segments, participants, rag_context, decisions, risks, language="zh"
            )
            return self._offline_translate(base_zh, "zh", "en", [], polish=True)

        speaker_str = "、".join(speakers[:5]) if speakers else "与会成员"
        summary_parts = [
            f"本次《{meeting_title}》{scene_label_zh}{duration_hint}由{speaker_str}共同参与，围绕核心议题展开深入交流。"
        ]
        if core_points:
            summary_parts.append(f"讨论聚焦于：{core_points}。")
        if decisions:
            dec_preview = "；".join(d.get("decision", "")[:45] for d in decisions[:2])
            summary_parts.append(f"共形成 {len(decisions)} 项关键决议（包括：{dec_preview}）。")
        if risks:
            summary_parts.append(f"同时识别出 {len(risks)} 项需重点关注的风险/阻塞项，并已明确责任人跟进闭环。")
        elif rag_context and "参考" in rag_context:
            summary_parts.append("纪要已结合企业知识库历史资料与术语规范完成校验。")
        return "".join(summary_parts)

    def _offline_generate_sections(
        self,
        scene_type: str,
        segments: list[dict[str, Any]],
        template_sections: list[dict[str, Any]],
        language: str = "zh",
    ) -> list[dict[str, Any]]:
        if not segments:
            return [
                {
                    "title": "一、议题概览",
                    "timestamp": "00:00 - 00:00",
                    "summary": "当前会议尚无转写片段，后续补充转写后可重新生成完整章节。",
                    "points": ["等待转写输入或音频上传"],
                    "speakers": [],
                }
            ]

        topic_rules: list[tuple[str, str]] = [
            ("语音转写、音频解析与实时字幕", r"语音|音频|转写|字幕|Whisper|VAD|WAV|WebSocket|声纹|说话人|麦克风|ASR"),
            ("知识库 Hybrid RAG 与术语治理", r"知识库|RAG|BM25|TF-IDF|检索|召回|术语|向量|切片|overlap|模板"),
            ("后端架构、数据安全与 SQL Agent", r"后端|FastAPI|SQLite|数据库|SQL|白名单|注入|接口|配置|权限|私有化|内网|合规|部署"),
            ("前端工作台与交互体验", r"前端|工作台|界面|UI|React|双语|同传|版本|Diff|回滚|SSE|流式|问答|抽屉"),
            ("大模型推理原理与系统优化", r"KV Cache|FlashAttention|Transformer|Prefill|Decode|显存|SRAM|HBM|注意力|推理|实验"),
            ("客户业务痛点与合作试点推进", r"客户|访谈|痛点|路演|投研|金融|POC|试点|采购|交付|报价|安全团队"),
            ("核心决议、排期与交付验收", r"决议|拍板|结论|排期|周五|周四|周三|下周|验收|压测|上线|准出|作业|报告"),
        ]

        buckets: dict[str, list[dict[str, Any]]] = {}
        bucket_order: list[str] = []

        for seg in segments:
            txt = (seg.get("cleaned_text") or seg.get("text") or "").strip()
            if not txt:
                continue
            matched_title = None
            best_hits = 0
            for title, pattern in topic_rules:
                hits = len(re.findall(pattern, txt, flags=re.IGNORECASE))
                if hits > best_hits:
                    best_hits = hits
                    matched_title = title
            if not matched_title:
                if scene_type == "classroom":
                    matched_title = "课程核心概念与师生讨论"
                elif scene_type == "interview":
                    matched_title = "客户需求洞察与沟通记录"
                else:
                    matched_title = "项目背景与综合进展对齐"

            if matched_title not in buckets:
                buckets[matched_title] = []
                bucket_order.append(matched_title)
            buckets[matched_title].append(seg)

        # If all segments fell into 1 bucket and we have >= 4 segments, split chronologically into 2-3 coherent parts
        if len(bucket_order) == 1 and len(segments) >= 4:
            tpl_titles = [
                str(t.get("title"))
                for t in template_sections
                if isinstance(t, dict) and t.get("title")
            ]
            mid = len(segments) // 2
            t1 = tpl_titles[0] if len(tpl_titles) >= 1 else "背景对齐与进展同步"
            t2 = tpl_titles[1] if len(tpl_titles) >= 2 else "深入讨论与下一步安排"
            buckets = {t1: segments[:mid], t2: segments[mid:]}
            bucket_order = [t1, t2]

        cn_nums = ["一", "二", "三", "四", "五", "六", "七", "八"]
        sections: list[dict[str, Any]] = []
        for idx, title in enumerate(bucket_order[:6]):
            segs = buckets[title]
            start_t = min(float(s.get("start_time") or 0.0) for s in segs)
            end_t = max(float(s.get("end_time") or 0.0) for s in segs)
            speakers = list(dict.fromkeys(s.get("speaker_name") or "发言人" for s in segs))
            points: list[str] = []
            for s in segs:
                txt = (s.get("cleaned_text") or s.get("text") or "").strip()
                ts = format_timestamp(s.get("start_time"))
                sp = s.get("speaker_name") or "发言人"
                points.append(f"[{ts}] {sp}：{txt}")
            first_txt = (segs[0].get("cleaned_text") or segs[0].get("text") or "").strip()
            sec_summary = first_txt[:95] + ("…" if len(first_txt) > 95 else "")
            prefix = f"{cn_nums[idx]}、" if idx < len(cn_nums) and not language.startswith("en") else f"{idx + 1}. "
            sec_title = title if title.startswith(tuple(cn_nums)) else f"{prefix}{title}"
            if language.lower().startswith("en"):
                sec_title = self._offline_translate(sec_title, "zh", "en", [])
                sec_summary = self._offline_translate(sec_summary, "zh", "en", [])
            sections.append(
                {
                    "title": sec_title,
                    "timestamp": f"{format_timestamp(start_t)} - {format_timestamp(end_t)}",
                    "summary": sec_summary,
                    "points": points,
                    "speakers": speakers,
                }
            )
        return sections

    def _offline_extract_decisions(self, segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
        decision_re = re.compile(
            r"(决定|拍板|定稿|通过|批准|正式决议|达成共识|结论是|正式启动|列为.*必过|统一采用|确定|确认将|建议.*接入|"
            r"\bdecided\b|\bdecide\b|\bagreed\b|\bapproved\b|\bfinalized\b|\bconsensus\b)",
            re.IGNORECASE,
        )
        enum_re = re.compile(r"(?:第一|第二|第三|第四|[1-4][\.、])[,，：:\s]*")

        decisions: list[dict[str, Any]] = []
        seen: set[str] = set()

        for seg in segments:
            text = (seg.get("cleaned_text") or seg.get("text") or "").strip()
            if not text:
                continue
            ts = format_timestamp(seg.get("start_time"))
            speaker = seg.get("speaker_name") or "发言人"

            # Split into sentences first
            sentences = [s.strip() for s in re.split(r"[。！？!?]", text) if s.strip()]
            for sent in sentences:
                if not decision_re.search(sent):
                    continue
                # Expand enumerated clauses ("第一，...；第二，...")
                if "；" in sent or ";" in sent:
                    sub_clauses = [c.strip() for c in re.split(r"[；;]", sent) if len(c.strip()) >= 8]
                else:
                    sub_clauses = [sent]

                for clause in sub_clauses:
                    cleaned = re.sub(r"^(好[,，]?\s*)?(我们)?(正式决议如下|正式拍板结论|正式拍板)[：:\s]*", "", clause)
                    cleaned = enum_re.sub("", cleaned).strip(" ，,：:。")
                    if len(cleaned) < 8:
                        continue
                    norm = re.sub(r"\s+", "", cleaned).lower()[:40]
                    if norm in seen:
                        continue
                    seen.add(norm)
                    decisions.append(
                        {
                            "decision": cleaned + ("。" if re.search(r"[\u4e00-\u9fff]", cleaned) else "."),
                            "owner": speaker,
                            "rationale": f"由 {speaker} 在 [{ts}] 明确提出并确认",
                            "timestamp": ts,
                        }
                    )
        return decisions

    def _offline_extract_risks(self, segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
        risk_re = re.compile(
            r"(风险|阻塞|延期|隐患|瓶颈|担心|串人|报错|中断|误差|漏召回|召回率偏低|错误率高|受限|红线|严禁|外流|合规|安全|痛点|超时|卡点|注意|"
            r"\brisk\b|\bblocker\b|\bdelay\b|\bconcern\b|\bbottleneck\b|\bcompliance\b|\berror rate\b|\bissue\b)",
            re.IGNORECASE,
        )
        high_re = re.compile(r"(严禁|红线|合规|安全|中断|报错|阻塞|注入|外流|必过|critical|blocker)", re.IGNORECASE)
        mitigation_re = re.compile(r"(需要|需|通过|补充|确保|结合|采用|方案|策略|避免)(.{4,50})")

        risks: list[dict[str, Any]] = []
        seen: set[str] = set()

        for seg in segments:
            text = (seg.get("cleaned_text") or seg.get("text") or "").strip()
            if not text:
                continue
            ts = format_timestamp(seg.get("start_time"))
            speaker = seg.get("speaker_name") or "发言人"

            for sent in re.split(r"[。！？!?]", text):
                sent = sent.strip()
                if len(sent) < 8 or not risk_re.search(sent):
                    continue
                norm = re.sub(r"\s+", "", sent).lower()[:40]
                if norm in seen:
                    continue
                seen.add(norm)
                severity = "high" if high_re.search(sent) else "medium"
                m_mit = mitigation_re.search(sent)
                mitigation = m_mit.group(0).strip(" ，,；;") if m_mit else "建议在下一阶段迭代中指定专人跟踪并制定预案。"
                risks.append(
                    {
                        "risk": sent + ("。" if re.search(r"[\u4e00-\u9fff]", sent) else "."),
                        "severity": severity,
                        "mitigation": mitigation,
                        "owner": speaker,
                        "timestamp": ts,
                    }
                )
        return risks

    def _offline_extract_action_items(
        self,
        segments: list[dict[str, Any]],
        participants: list[dict[str, Any]],
        meeting_date: datetime | None = None,
    ) -> list[dict[str, Any]]:
        action_re = re.compile(
            r"(负责|跟进|提交|完成|补充|准备|发送|发给|整理|发布|验收|压测|优化|排查|修复|联调|交付|制定|推进|安排|待办|行动项|"
            r"本周[一二三四五六日天内]|下周[一二三四五六日天]?|周[一二三四五六日天]前|明天|后天|"
            r"\baction item\b|\btodo\b|\bfollow up\b|\bsubmit\b|\bdeliver\b|\bcomplete\b|\bprepare\b|\bsend\b|\bby friday\b|\bby thursday\b)",
            re.IGNORECASE,
        )
        urgent_re = re.compile(r"(紧急|立刻|马上|必过|P0|红线|安全团队|阻塞|回归压测|urgent|asap)", re.IGNORECASE)
        high_re = re.compile(r"(重点|尽快|周三|周四|本周|核心|验收|试点|POC|平滑|联调|high|priority)", re.IGNORECASE)
        non_action_re = re.compile(r"^(大家好|同学们好|非常好的问题|结论是肯定的|顾总您好)")

        items: list[dict[str, Any]] = []
        seen_titles: set[str] = set()

        for seg in segments:
            text = (seg.get("cleaned_text") or seg.get("text") or "").strip()
            if not text:
                continue
            speaker = seg.get("speaker_name") or "发言人"
            start_time = float(seg.get("start_time") or 0.0)

            clauses = [c.strip() for c in re.split(r"[。！？!?；;]", text) if len(c.strip()) >= 8]
            for clause in clauses:
                if non_action_re.search(clause) or not action_re.search(clause):
                    continue
                # Skip purely retrospective "已完成" status reports unless paired with a future deadline/assignment
                if re.search(r"(已完成|均已打通|已定稿|已压缩)", clause) and not re.search(
                    r"(将|会|请|前完成|前提交|前补充|负责|待办|跟进|下周|本周|周[一二三四五]|明天)", clause
                ):
                    continue

                cleaned = re.sub(r"^(好[,，]?\s*)?(我们)?(正式决议如下|正式拍板结论)[：:\s]*", "", clause)
                cleaned = re.sub(r"^(?:第一|第二|第三|第四|[1-4][\.、])[,，：:\s]*", "", cleaned).strip()
                if len(cleaned) < 8:
                    continue

                # Determine assignee
                assignee_p = None
                for p in participants:
                    pname = str(p.get("name") or "").strip()
                    aliases = [
                        a.strip() for a in re.split(r"[,，/|;；]", str(p.get("aliases") or "")) if a.strip()
                    ]
                    candidates = [pname] + aliases
                    if any(c and c in cleaned for c in candidates):
                        assignee_p = p
                        break

                if assignee_p:
                    assignee_name = assignee_p["name"]
                    assignee_id = assignee_p["id"]
                elif re.search(r"(^|[,，\s])我(会|将|负责|来|这边)", cleaned):
                    sp_match = self._match_participant(speaker, participants)
                    assignee_name = sp_match["name"] if sp_match else speaker
                    assignee_id = sp_match["id"] if sp_match else None
                elif "全体同学" in cleaned:
                    assignee_name = "全体同学"
                    assignee_id = None
                else:
                    sp_match = self._match_participant(speaker, participants)
                    assignee_name = sp_match["name"] if sp_match else speaker
                    assignee_id = sp_match["id"] if sp_match else None

                due_date = parse_due_date(cleaned, meeting_date)
                if urgent_re.search(cleaned):
                    priority = "urgent"
                elif high_re.search(cleaned):
                    priority = "high"
                else:
                    priority = "medium"

                # Build crisp title
                title = cleaned
                title = re.sub(r"^由?" + re.escape(assignee_name) + r"(?:在|于|将在|将于)?", "", title).strip(" ，,：:")
                title = re.sub(r"^请" + re.escape(assignee_name) + r"?", "", title).strip(" ，,：:")
                title = re.sub(r"^我(?:会|将)(?:在|于)?", "", title).strip(" ，,：:")
                if len(title) < 6:
                    title = cleaned
                title = title[:120]

                norm_key = re.sub(r"[\s，,。\.：:]+", "", title).lower()[:30]
                if norm_key in seen_titles:
                    continue
                seen_titles.add(norm_key)

                items.append(
                    {
                        "title": title,
                        "description": cleaned,
                        "assignee_name": assignee_name,
                        "assignee_id": assignee_id,
                        "due_date": due_date,
                        "priority": priority,
                        "source_timestamp": start_time,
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

        return "\n".join(out_lines)

    def _offline_question_to_sql(
        self, question: str, meeting_id: int | None = None
    ) -> tuple[str, str]:
        q = question.strip()
        ql = q.lower()
        scoped = meeting_id is not None and any(
            k in ql for k in ("本次", "当前", "这场", "本场", "这个会议", "this meeting", "current meeting")
        )
        mid = int(meeting_id) if (scoped and meeting_id is not None) else None

        # 1. Action items per assignee leaderboard (check before general priority/status counts)
        if any(k in ql for k in ("待办", "任务", "行动", "action")) and any(
            k in ql for k in ("每人", "各位负责人", "各负责人", "按负责人", "按人", "工作量", "谁负责", "负责人排行", "排行")
        ):
            where = f"WHERE meeting_id = {mid} " if mid else ""
            return (
                "SELECT assignee_name, COUNT(*) AS total_tasks, "
                "SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS completed_tasks, "
                "SUM(CASE WHEN status = 'pending_confirm' THEN 1 ELSE 0 END) AS pending_tasks "
                f"FROM action_items {where}GROUP BY assignee_name ORDER BY total_tasks DESC LIMIT 50",
                "按负责人统计待办总数、已完成数与待确认数排行",
            )

        # 2. Detailed list of high-priority / urgent / pending / incomplete action items
        if any(k in ql for k in ("待办", "行动项", "任务", "action", "todo")) and any(
            k in ql for k in ("列出", "明细", "清单", "哪些", "未完成", "高优", "高优先级", "紧急", "未确认", "待确认", "list")
        ) and not any(k in ql for k in ("各优先级", "各状态", "按优先级", "按状态")):
            conds = []
            if mid:
                conds.append(f"a.meeting_id = {mid}")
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
            return (
                "SELECT a.id, a.title, a.assignee_name, a.due_date, a.priority, a.status, m.title AS meeting_title "
                f"FROM action_items a LEFT JOIN meetings m ON a.meeting_id = m.id {where}"
                "ORDER BY CASE a.priority WHEN 'urgent' THEN 1 WHEN 'high' THEN 2 WHEN 'medium' THEN 3 ELSE 4 END, "
                "a.due_date ASC LIMIT 50",
                "查询符合条件的高优/重点待办事项明细列表",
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

        # 5. Overdue action items
        if any(k in ql for k in ("逾期", "过期", "超期", "overdue")):
            where = f"AND a.meeting_id = {mid} " if mid else ""
            return (
                "SELECT a.id, a.title, a.assignee_name, a.due_date, a.priority, a.status, m.title AS meeting_title "
                "FROM action_items a LEFT JOIN meetings m ON a.meeting_id = m.id "
                f"WHERE a.due_date IS NOT NULL AND a.due_date < date('now') AND a.status NOT IN ('completed', 'cancelled') {where}"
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
    ) -> tuple[str, str]:
        lang = (language or "zh").lower()
        dec_list = [self._stringify_item(d, ("decision", "content", "title")) for d in decisions]
        risk_list = [self._stringify_item(r, ("risk", "content", "title")) for r in risks]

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
                        f"{a.get('due_date') or '待定'} | {a.get('priority', 'medium')} | {a.get('status', 'pending_confirm')} |"
                    )
            else:
                lines.append("- 本次会议暂无新增待办事项。")
            lines.append("")

            if risk_list:
                lines.append("### 四、风险点与关注事项")
                for r in risk_list:
                    lines.append(f"- {r}")
                lines.append("")

            if custom_note:
                lines.append("### 补充说明")
                lines.append(custom_note)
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

        def build_en() -> tuple[str, str]:
            en_title = self._offline_translate(meeting_title, "zh", "en", [])
            en_summary = self._offline_translate(summary, "zh", "en", []) if summary else (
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
                    lines.append(f"{idx}. {self._offline_translate(d, 'zh', 'en', [])}")
                lines.append("")

            lines.append("### 3. Action Items")
            if action_items:
                lines.append("| Task | Owner | Due Date | Priority | Status |")
                lines.append("| --- | --- | --- | --- | --- |")
                for a in action_items:
                    en_task = self._offline_translate(str(a.get("title", "")), "zh", "en", [])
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
                    lines.append(f"- {self._offline_translate(r, 'zh', 'en', [])}")
                lines.append("")

            if custom_note:
                lines.append("### Additional Notes")
                lines.append(self._offline_translate(custom_note, "zh", "en", []))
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
