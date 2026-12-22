"""Smart glossary term mining and candidate metadata recommendation engine."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Optional

from sqlalchemy.orm import Session, joinedload

from app.models.entities import GlossaryTerm, Meeting, Participant, TranscriptSegment

_CAMEL_SPLIT_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\b)|[A-Z]?[a-z]+|\d+")

_KNOWN_TECH_TERMS: dict[str, tuple[str, str, str]] = {
    # Supply chain, warehousing & cross-border logistics
    "wms": ("仓储管理系统", "供应链与仓储", "仓储系统,W M S,wms"),
    "sku": ("最小存货单位", "供应链与仓储", "库存编码,S K U,sku"),
    "erp": ("企业资源计划系统", "供应链与仓储", "E R P,企业资源系统,erp"),
    "asn": ("提前发货通知单", "供应链与仓储", "到货预报,A S N,asn"),
    "pod": ("签收证明", "供应链与仓储", "P O D,妥投凭证,pod"),
    "ddp": ("完税后交货", "供应链与仓储", "D D P,ddp"),
    "vat": ("增值税", "财务与合规", "V A T,增值税发票,vat"),
    "edi": ("电子数据交换标准", "接口与运维", "E D I,edi"),
    "pda": ("手持扫码终端", "供应链与仓储", "P D A,扫码枪,pda"),
    "reconciliation": ("财务与库存对账", "财务与合规", "对账单,库存对账,reconciliation"),
    # Backend, database & distributed reliability
    "postgresql": ("PostgreSQL 关系数据库", "后端与数据库", "波斯特SQL,PG数据库,postgres,postgresql"),
    "postgres": ("PostgreSQL 关系数据库", "后端与数据库", "波斯特SQL,PG数据库,postgres"),
    "redis": ("Redis 内存键值数据库", "后端与数据库", "瑞迪斯,redis"),
    "rabbitmq": ("RabbitMQ 消息队列", "后端与数据库", "拉比特MQ,rabbit mq,rabbitmq"),
    "kafka": ("Kafka 分布式事件流队列", "后端与数据库", "卡夫卡,kafka"),
    "mvcc": ("多版本并发控制", "后端与数据库", "M V C C,mvcc"),
    "wal": ("预写式日志", "后端与数据库", "W A L,预写日志,wal"),
    "idempotency": ("接口与消息幂等性", "后端与数据库", "幂等键,幂等性,idempotency"),
    "deadlock": ("数据库并发死锁", "后端与数据库", "死锁,死锁排查,deadlock"),
    "sharding": ("分库分表", "后端与数据库", "数据库分片,sharding"),
    "sqlite": ("SQLite 嵌入式关系数据库", "后端与数据库", "西口莱特,S Q Lite,sqlite"),
    "fastapi": ("FastAPI 异步 Web 框架", "后端与数据库", "法斯特API,fast api,fastapi"),
    "grpc": ("高性能远程过程调用框架", "后端与数据库", "G R P C,g rpc,grpc"),
    "graphql": ("强类型图查询 API 规范", "接口与运维", "格拉夫QL,graph ql"),
    # API, observability & operations
    "webhook": ("事件回调通知接口", "接口与运维", "威布胡克,web hook,webhook"),
    "oauth2": ("开放授权协议 2.0", "财务与合规", "OAuth 2.0,oauth2"),
    "oauth": ("开放授权协议", "财务与合规", "O Auth,oauth"),
    "prometheus": ("时序监控与告警系统", "接口与运维", "普罗米修斯,prometheus"),
    "grafana": ("监控指标可视化看板", "接口与运维", "格拉法纳,grafana"),
    "opentelemetry": ("分布式链路可观测性框架", "接口与运维", "OTel,opentelemetry"),
    "blue-green": ("蓝绿无停机发布", "接口与运维", "蓝绿部署,blue green"),
    "canary release": ("金丝雀灰度发布", "接口与运维", "灰度发布,canary release"),
    "circuit breaker": ("服务熔断器", "接口与运维", "熔断器,circuit breaker"),
    "rate limiting": ("接口限流保护", "接口与运维", "接口限流,令牌桶限流"),
    "docker": ("应用容器引擎", "接口与运维", "道客,docker"),
    "kubernetes": ("容器编排平台", "接口与运维", "K8s,kubernetes"),
    "k8s": ("Kubernetes 容器编排集群", "接口与运维", "K 8 S,k8s"),
    "websocket": ("全双工实时通信协议", "接口与运维", "web socket,websocket"),
    "sse": ("服务器推送事件流", "接口与运维", "S S E,服务端事件流,sse"),
    "ci/cd": ("持续集成与持续交付", "接口与运维", "C I C D,持续集成,cicd"),
    "mtls": ("双向传输层安全认证", "财务与合规", "M T L S,双向TLS,mtls"),
    "rbac": ("基于角色的访问控制", "财务与合规", "R B A C,rbac"),
    "jwt": ("JSON 网络认证令牌", "财务与合规", "J W T,jwt"),
    "sso": ("企业单点登录", "财务与合规", "S S O,单点登录,sso"),
    "oidc": ("OpenID Connect 身份认证层", "财务与合规", "O I D C,oidc"),
    "waf": ("Web 应用防火墙", "财务与合规", "W A F,waf"),
    "cdn": ("内容分发加速网络", "接口与运维", "C D N,cdn"),
    # Security, compliance & delivery
    "iso 27001": ("信息安全管理体系标准", "财务与合规", "ISO27001,iso 27001"),
    "gdpr": ("欧盟通用数据保护条例", "财务与合规", "G D P R,gdpr"),
    "soc 2": ("安全与隐私审计框架", "财务与合规", "SOC2,soc 2"),
    "on-premise": ("本地私有化部署", "财务与合规", "on premise,on-prem,内网私有化"),
    "audit trail": ("不可篡改审计追踪", "财务与合规", "审计日志,audit trail"),
    "zero trust": ("零信任安全架构", "财务与合规", "零信任,zero trust"),
    "sla": ("服务等级协议", "研发协作", "S L A,服务可用性协议,sla"),
    "poc": ("概念验证试点部署", "研发协作", "P O C,试点验证,poc"),
    "uat": ("用户验收测试", "研发协作", "U A T,用户验收,uat"),
    "prd": ("产品需求文档", "研发协作", "P R D,需求文档,prd"),
    "rca": ("根因分析报告", "研发协作", "R C A,根因分析,rca"),
    "okr": ("目标与关键成果", "研发协作", "O K R,okr"),
    "kpi": ("关键绩效指标", "研发协作", "K P I,kpi"),
    "roi": ("投资回报率", "财务与合规", "R O I,roi"),
    "qps": ("每秒查询请求吞吐量", "接口与运维", "Q P S,qps"),
    "tps": ("每秒事务处理量", "接口与运维", "T P S,tps"),
    "p99": ("99分位尾延迟指标", "接口与运维", "P九九,p99"),
    # General engineering / meeting terms still recognized when uploaded
    "rag": ("检索增强生成", "研发协作", "R A G,rag"),
    "hybrid rag": ("混合检索增强生成", "研发协作", "混合检索,hybrid rag"),
    "asr": ("自动语音识别", "接口与运维", "A S R,asr"),
    "vad": ("语音活动检测", "接口与运维", "V A D,vad"),
    "llm": ("大语言模型", "研发协作", "L L M,llm"),
    "react": ("前端用户界面框架", "后端与数据库", "react"),
    "typescript": ("静态类型 JavaScript 超集", "后端与数据库", "type script,typescript"),
    "embedding": ("向量嵌入表示", "研发协作", "embedding"),
    "reranker": ("重排精排模型", "研发协作", "reranker"),
    "envoy": ("边缘与服务代理网关", "接口与运维", "envoy"),
    "service mesh": ("服务网格治理架构", "接口与运维", "服务网格,service mesh"),
    "istio": ("服务网格控制面", "接口与运维", "istio"),
}

_SUGGEST_EN_EXCLUDED: frozenset[str] = frozenset(
    {
        "the", "this", "that", "these", "those", "with", "from", "into", "over", "under",
        "about", "after", "before", "between", "during", "through", "where", "which",
        "while", "when", "what", "who", "whom", "whose", "there", "here", "then", "than",
        "have", "has", "had", "will", "would", "should", "could", "might", "must", "shall",
        "been", "being", "also", "very", "just", "only", "more", "most", "some", "such",
        "each", "every", "both", "other", "another", "first", "second", "third", "next",
        "last", "good", "great", "best", "high", "low", "new", "old", "big", "small",
        "hello", "everyone", "thanks", "thank", "please", "sorry", "welcome", "today",
        "tomorrow", "yesterday", "monday", "tuesday", "wednesday", "thursday", "friday",
        "saturday", "sunday", "january", "february", "march", "april", "june", "july",
        "august", "september", "october", "november", "december", "week", "month", "year",
        "meeting", "summary", "report", "update", "notes", "note", "team", "project",
        "system", "plan", "task", "item", "action", "issue", "risk", "decision", "status",
        "ok", "yes", "no", "id", "vs", "am", "pm", "mr", "ms", "mrs", "dr", "prof",
        "alpha", "beta", "final", "draft", "version", "demo", "test", "user", "admin",
        "data", "file", "code", "time", "part", "step", "list", "view", "page", "mode",
        "true", "false", "null", "none", "http", "https", "www", "com", "cn", "org",
    }
)

_EN_TERM_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?<![A-Za-z0-9])(?:[A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,}){1,2})(?![A-Za-z0-9])"),
    re.compile(r"(?<![A-Za-z0-9])[A-Za-z][A-Za-z0-9]*(?:[-/][A-Za-z0-9]+)+(?![A-Za-z0-9])"),
    re.compile(r"(?<![A-Za-z0-9])(?:[a-z]{1,4}[A-Z][A-Za-z0-9]*|[A-Z][a-z]+[A-Z][A-Za-z0-9]*|[A-Z][A-Za-z]*\d+[A-Za-z0-9]*)(?![A-Za-z0-9])"),
    re.compile(r"(?<![A-Za-z0-9])[A-Z]{2,10}(?![A-Za-z0-9])"),
    re.compile(r"(?<![A-Za-z0-9])[A-Z][a-z]{4,}(?![A-Za-z0-9])"),
)

_ZH_DOMAIN_SUFFIXES: tuple[str, ...] = (
    "负载均衡", "弹性扩容", "波次拣货", "多仓协同", "库存对账", "死信队列",
    "架构", "算法", "模型", "引擎", "协议", "沙箱", "网关", "集群", "缓存",
    "调度", "索引", "同传", "声纹", "降噪", "合规", "审计", "加密", "脱敏",
    "熔断", "限流", "压测", "回滚", "容器", "监控", "告警", "追踪", "白名单",
    "零信任", "高并发", "私有化", "微服务", "分布式", "清关", "对账", "拣货",
    "核验", "幂等", "死锁", "主从", "分片",
)
_ZH_DOMAIN_RE = re.compile(
    r"[\u4e00-\u9fff]{1,4}(?:" + "|".join(re.escape(s) for s in _ZH_DOMAIN_SUFFIXES) + r")"
)
_ZH_LEADING_TRIM_RE = re.compile(
    r"^(?:以及|并且|通过|采用|使用|支持|基于|实现|完成|优化|进行|需要|可以|我们|大家|今天|本次|这个|那个|一个|多个|所有|主要|目前|当前|关于|针对|确保|避免|提升|降低|增加|引入|接入|启动|部署|运行|配置|建立|保持|重点|结合|融合|面向|提供|新增|具备|存在|出现|的|了|和|与|在|对|把|将|是|为|及|或|并|用|按|到|从)+"
)
_VERSION_OR_UNIT_RE = re.compile(
    r"^(?:v?\d+(?:\.\d+)*|\d+(?:ms|s|kb|mb|gb|tb|px|hz|khz)?)$", re.IGNORECASE
)


def _infer_term_category(term: str, context: str) -> str:
    combined = f"{term} {context}".lower()
    if any(k in combined for k in ("wms", "sku", "erp", "asn", "pod", "ddp", "仓", "拣货", "清关", "扫码", "承运", "履约", "物流")):
        return "供应链与仓储"
    if any(k in combined for k in ("vat", "iso", "gdpr", "soc", "oauth", "mtls", "rbac", "jwt", "sso", "waf", "对账", "发票", "合规", "审计", "加密", "脱敏", "白名单", "沙箱")):
        return "财务与合规"
    if any(k in combined for k in ("k8s", "kubernetes", "docker", "istio", "envoy", "prometheus", "grafana", "webhook", "edi", "qps", "tps", "p99", "网关", "熔断", "限流", "容器", "监控", "告警", "ci/cd", "蓝绿", "灰度")):
        return "接口与运维"
    if any(k in combined for k in ("postgres", "redis", "rabbitmq", "kafka", "sqlite", "mvcc", "wal", "死锁", "幂等", "分片", "连接池", "数据库", "队列", "事务")):
        return "后端与数据库"
    if any(k in combined for k in ("uat", "poc", "prd", "rca", "sla", "okr", "kpi", "面试", "评审", "管理", "里程碑")):
        return "研发协作"
    return "技术架构"


def _build_term_pattern(term: str) -> re.Pattern[str]:
    from app.services.rag_service import _build_term_pattern as _rag_build
    return _rag_build(term)


def _split_aliases(raw: Optional[str]) -> list[str]:
    from app.services.rag_service import _split_aliases as _rag_split
    return _rag_split(raw)


def _normalize_text(text: str) -> str:
    from app.services.rag_service import _normalize_text as _rag_norm
    return _rag_norm(text)


def _generate_term_metadata(term: str, context: str) -> tuple[str, str, str]:
    """Return (suggested_target_term, category, suggested_aliases) for a candidate term."""
    low = term.lower()
    if low in _KNOWN_TECH_TERMS:
        return _KNOWN_TECH_TERMS[low]

    category = _infer_term_category(term, context)
    is_ascii = all(ord(c) < 128 for c in term)

    if is_ascii:
        target = f"{term}（{category}专业术语）"
        alias_list: list[str] = []
        if term.isupper() and 2 <= len(term) <= 6:
            alias_list.append(" ".join(term))
            alias_list.append(low)
        else:
            camel_split = " ".join(_CAMEL_SPLIT_RE.findall(term)).lower()
            if camel_split and camel_split != low:
                alias_list.append(camel_split)
            if low != term:
                alias_list.append(low)
            if "-" in term or "/" in term:
                alias_list.append(re.sub(r"[-/]", " ", term).lower())
        aliases = ",".join(dict.fromkeys(a for a in alias_list if a and a != term))
    else:
        target = term
        aliases = ""
        if len(term) >= 4:
            aliases = term[:2] + " " + term[2:]
    return target, category, aliases


def _extract_sample_context(text: str, term: str, max_len: int = 110) -> str:
    m = _build_term_pattern(term).search(text)
    if not m:
        return re.sub(r"\s+", " ", text[:max_len]).strip()
    pos = m.start()
    left_bound = max(0, pos - 60)
    right_bound = min(len(text), m.end() + 60)
    for sep in ("。", "！", "？", "\n", ".", "!", "?"):
        idx = text.rfind(sep, left_bound, pos)
        if idx != -1:
            left_bound = idx + 1
            break
    for sep in ("。", "！", "？", "\n", ".", "!", "?"):
        idx = text.find(sep, m.end(), right_bound)
        if idx != -1:
            right_bound = idx + 1
            break
    excerpt = re.sub(r"\s+", " ", text[left_bound:right_bound]).strip()
    if len(excerpt) > max_len:
        excerpt = excerpt[:max_len].rstrip() + "..."
    return excerpt


def suggest_glossary_terms(
    db: Session,
    meeting_id: Optional[int] = None,
    text: Optional[str] = None,
    organization_id: Optional[int] = None,
    limit: int = 15,
) -> dict[str, Any]:
    """Mine candidate technical acronyms, CamelCase names, and Chinese domain phrases not yet in GlossaryTerm."""
    collected_parts: list[str] = []
    effective_org_id = organization_id

    if meeting_id is not None:
        meeting = (
            db.query(Meeting)
            .options(joinedload(Meeting.minutes))
            .filter(Meeting.id == meeting_id)
            .first()
        )
        if meeting is not None:
            if effective_org_id is None:
                effective_org_id = meeting.organization_id
            segments = (
                db.query(TranscriptSegment)
                .filter(TranscriptSegment.meeting_id == meeting_id)
                .order_by(TranscriptSegment.seq_no.asc(), TranscriptSegment.id.asc())
                .all()
            )
            for seg in segments:
                seg_txt = (seg.cleaned_text or seg.text or "").strip()
                if seg_txt:
                    collected_parts.append(seg_txt)
            if not collected_parts and meeting.minutes:
                if meeting.minutes.summary:
                    collected_parts.append(meeting.minutes.summary)
                if meeting.minutes.markdown_content:
                    collected_parts.append(meeting.minutes.markdown_content)
            if not collected_parts and meeting.title:
                collected_parts.append(meeting.title)

    if text and text.strip():
        collected_parts.append(text.strip())

    analyzed_text = _normalize_text("\n".join(collected_parts)).strip()
    if not analyzed_text:
        return {
            "meeting_id": meeting_id,
            "analyzed_chars": 0,
            "suggestions": [],
        }

    # Build exclusion set from existing GlossaryTerm entries (scoped to org + global) & Participant names
    existing_lower: set[str] = set()
    term_query = db.query(GlossaryTerm)
    if effective_org_id is not None:
        term_query = term_query.filter(
            (GlossaryTerm.organization_id == effective_org_id) | (GlossaryTerm.organization_id.is_(None))
        )
    existing_terms = term_query.all()
    for gt in existing_terms:
        if gt.source_term:
            existing_lower.add(_normalize_text(gt.source_term).strip().lower())
        if gt.target_term:
            existing_lower.add(_normalize_text(gt.target_term).strip().lower())
        for al in _split_aliases(gt.aliases):
            existing_lower.add(_normalize_text(al).strip().lower())

    participant_names: set[str] = set()
    for p in db.query(Participant).all():
        if p.name:
            participant_names.add(_normalize_text(p.name).strip().lower())
        for al in _split_aliases(p.aliases):
            participant_names.add(_normalize_text(al).strip().lower())

    # Track candidate frequencies & best casing
    counts: Counter[str] = Counter()
    display_form: dict[str, str] = {}
    is_english_map: dict[str, bool] = {}

    def _record(candidate: str, is_en: bool) -> None:
        cand = candidate.strip()
        if not cand or len(cand) < 2:
            return
        low = cand.lower()
        if low in existing_lower or low in participant_names:
            return
        if is_en:
            if low in _SUGGEST_EN_EXCLUDED or _VERSION_OR_UNIT_RE.match(cand):
                return
            # Reject single generic lowercase/title words unless in known tech dictionary or multi-word
            if " " not in cand and not any(ch.isupper() for ch in cand[1:]) and not cand.isupper():
                if not any(sym in cand for sym in ("-", "/")) and not any(ch.isdigit() for ch in cand):
                    if low not in _KNOWN_TECH_TERMS:
                        return
        else:
            if len(cand) < 3 or len(cand) > 10:
                return
        counts[low] += 1
        is_english_map[low] = is_en
        # Keep the cleanest display casing (prefer mixed/upper case over all-lowercase)
        prev = display_form.get(low)
        if prev is None or (sum(1 for c in cand if c.isupper()) > sum(1 for c in prev if c.isupper())):
            display_form[low] = cand

    # 1. Scan English acronyms, CamelCase, hyphenated compounds, and known tech phrases
    occupied_spans: list[tuple[int, int]] = []
    for pat in _EN_TERM_PATTERNS:
        for m in pat.finditer(analyzed_text):
            s, e = m.start(), m.end()
            # Avoid double-counting subparts of already captured multi-word / compound phrases
            if any(s >= os and e <= oe for os, oe in occupied_spans):
                continue
            token_str = m.group(0).strip()
            low = token_str.lower()
            # Multi-word phrase: only keep if it's a known tech phrase or ends with tech noun
            if " " in token_str:
                if low not in _KNOWN_TECH_TERMS and not any(
                    low.endswith(sfx)
                    for sfx in (
                        "learning", "batching", "graph", "database", "mesh", "trust",
                        "breaker", "limiting", "tuning", "attention", "cache", "imaging",
                        "architecture", "protocol", "engine", "pipeline", "search", "agent",
                    )
                ):
                    continue
            occupied_spans.append((s, e))
            _record(token_str, is_en=True)

    # Also catch explicitly known lowercase tech terms (e.g., "grpc", "vllm", "oauth2", "kubernetes")
    for known_key in _KNOWN_TECH_TERMS:
        if known_key in existing_lower or known_key in counts:
            continue
        if known_key in analyzed_text.lower():
            matches = list(_build_term_pattern(known_key).finditer(analyzed_text))
            if matches:
                canonical = matches[0].group(0)
                for _ in matches:
                    _record(canonical, is_en=True)

    # 2. Scan Chinese domain compound phrases
    for m in _ZH_DOMAIN_RE.finditer(analyzed_text):
        raw_zh = m.group(0)
        cleaned_zh = _ZH_LEADING_TRIM_RE.sub("", raw_zh).strip()
        if len(cleaned_zh) >= 3 and cleaned_zh.lower() not in existing_lower:
            _record(cleaned_zh, is_en=False)

    # Rank candidates: prioritize known tech terms, English acronyms/CamelCase, and higher frequency
    ranked: list[tuple[float, str]] = []
    for low, freq in counts.items():
        term = display_form[low]
        is_en = is_english_map[low]
        score = float(freq) * 2.5
        if low in _KNOWN_TECH_TERMS:
            score += 6.0
        if is_en:
            score += 2.5
            if term.isupper() or any(ch.isupper() for ch in term[1:]):
                score += 1.5
        else:
            # Prefer crisp 3-6 char Chinese domain terms
            if 3 <= len(term) <= 6:
                score += 1.2
        ranked.append((score, low))

    ranked.sort(key=lambda kv: (-kv[0], -counts[kv[1]], display_form[kv[1]]))

    suggestions: list[dict[str, Any]] = []
    for _, low in ranked[: max(1, min(limit, 50))]:
        term = display_form[low]
        sample_ctx = _extract_sample_context(analyzed_text, term)
        target, category, aliases = _generate_term_metadata(term, sample_ctx)
        suggestions.append(
            {
                "source_term": term,
                "suggested_target_term": target,
                "category": category,
                "frequency": counts[low],
                "sample_context": sample_ctx,
                "suggested_aliases": aliases,
            }
        )

    return {
        "meeting_id": meeting_id,
        "analyzed_chars": len(analyzed_text),
        "suggestions": suggestions,
    }
