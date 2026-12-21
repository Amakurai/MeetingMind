"""Idempotent & upgrade-safe demo seed data for MeetingMind (6 multi-scene meetings + playable WAVs)."""

from __future__ import annotations

import array
import json
import math
import shutil
import wave
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

import app.core.config as app_config
from app.core.config import utc_now
from app.models.entities import (
    ActionItem,
    AgentRunLog,
    EmailDraft,
    GlossaryTerm,
    KnowledgeDocument,
    Meeting,
    MeetingParticipant,
    MeetingRoom,
    MeetingTemplate,
    MinutesDocument,
    MinutesVersion,
    Organization,
    Participant,
    TranscriptSegment,
)


def _generate_pleasant_demo_wav(
    target_path: Path,
    chords: list[tuple[float, float, tuple[float, ...]]],
    duration_sec: float = 10.0,
    sample_rate: int = 16000,
) -> tuple[str, float]:
    """Copy a pre-bundled demo WAV for instant cold start, or synthesize a pleasant PCM-16 WAV as fallback."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    if target_path.exists() and target_path.stat().st_size > 1000:
        actual_dur = round(duration_sec, 2)
        try:
            with wave.open(str(target_path), "rb") as wf:
                fr = wf.getframerate()
                if fr > 0:
                    actual_dur = round(wf.getnframes() / fr, 2)
        except Exception:
            pass
        return target_path.resolve().as_posix(), actual_dur

    # Fast path: copy pre-bundled demo WAV asset when available (e.g. inside frozen EXE bundle)
    bundled_src = app_config.get_bundled_demo_wavs_dir() / target_path.name
    try:
        if (
            bundled_src.is_file()
            and bundled_src.stat().st_size > 1000
            and bundled_src.resolve() != target_path.resolve()
        ):
            shutil.copy2(bundled_src, target_path)
            actual_dur = round(duration_sec, 2)
            try:
                with wave.open(str(target_path), "rb") as wf:
                    fr = wf.getframerate()
                    if fr > 0:
                        actual_dur = round(wf.getnframes() / fr, 2)
            except Exception:
                pass
            return target_path.resolve().as_posix(), actual_dur
    except OSError:
        pass

    total_frames = int(round(duration_sec * sample_rate))
    samples = array.array("h", [0]) * total_frames
    two_pi = 2.0 * math.pi

    for start_s, end_s, freqs in chords:
        start_idx = max(0, int(round(start_s * sample_rate)))
        end_idx = min(total_frames, int(round(end_s * sample_rate)))
        seg_len = end_idx - start_idx
        if seg_len <= 0 or not freqs:
            continue
        fade_frames = max(1, min(int(0.08 * sample_rate), seg_len // 4))
        per_voice_amp = 9500.0 / len(freqs)
        inv_sr = 1.0 / sample_rate
        for offset in range(seg_len):
            idx = start_idx + offset
            t = idx * inv_sr
            if offset < fade_frames:
                env = offset / fade_frames
            elif offset > seg_len - fade_frames:
                env = (seg_len - offset) / fade_frames
            else:
                env = 1.0
            # Subtle warm vibrato envelope
            warm_env = env * (0.88 + 0.12 * math.sin(two_pi * 1.5 * t))
            val = 0.0
            for freq in freqs:
                val += math.sin(two_pi * freq * t)
            sample_int = int(val * per_voice_amp * warm_env)
            if sample_int > 32767:
                sample_int = 32767
            elif sample_int < -32768:
                sample_int = -32768
            samples[idx] = sample_int

    with wave.open(str(target_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(samples.tobytes())

    return target_path.resolve().as_posix(), round(total_frames / sample_rate, 2)


def seed_demo_data(db: Session, force: bool = False, *, commit: bool = True) -> dict[str, Any]:
    """Populate demo data. Pass commit=False to include it in the caller's transaction."""
    had_existing_data = db.query(Organization).count() > 0 or db.query(Meeting).count() > 0
    added = 0
    now = utc_now()

    # 1. Leave system settings unset so environment defaults remain effective.

    # 2. Organizations (5)
    def _ensure_org(code: str, **kwargs: Any) -> Organization:
        nonlocal added
        obj = db.query(Organization).filter(Organization.code == code).first()
        if obj is not None:
            return obj
        obj = Organization(code=code, **kwargs)
        db.add(obj)
        db.flush()
        added += 1
        return obj

    org_hq = _ensure_org(
        "NEBULA-HQ",
        name="星云智研科技有限公司",
        description="专注企业级大模型与智能会议协作平台研发的科技公司总部",
        created_at=now - timedelta(days=90),
        updated_at=now - timedelta(days=5),
    )
    org_ai = _ensure_org(
        "NEBULA-AI",
        name="AI 产品与算法中心",
        description="负责语音识别 ASR、混合 RAG 知识检索引擎与纪要 Agent 平台研发",
        parent_id=org_hq.id,
        created_at=now - timedelta(days=80),
        updated_at=now - timedelta(days=3),
    )
    org_edu = _ensure_org(
        "FUTURE-LAB",
        name="未来计算研究院（高校联合实验室）",
        description="与高校共建的 AI 系统架构课程教学及产学研合作实验中心",
        parent_id=org_hq.id,
        created_at=now - timedelta(days=60),
        updated_at=now - timedelta(days=2),
    )
    org_med = _ensure_org(
        "MED-AI",
        name="国际医学影像 AI 协作联盟",
        description="聚焦跨国多中心医学影像大模型研发、临床评估与隐私合规研究的联合组织",
        parent_id=org_hq.id,
        created_at=now - timedelta(days=50),
        updated_at=now - timedelta(days=1),
    )
    org_cloud = _ensure_org(
        "CLOUD-INFRA",
        name="云原生基础设施与网关研发部",
        description="负责全球高并发微服务网关、服务网格、可观测性与 SRE 稳定性保障",
        parent_id=org_hq.id,
        created_at=now - timedelta(days=48),
        updated_at=now - timedelta(days=1),
    )

    # 3. Meeting Rooms (6)
    def _ensure_room(name: str, **kwargs: Any) -> MeetingRoom:
        nonlocal added
        obj = db.query(MeetingRoom).filter(MeetingRoom.name == name).first()
        if obj is not None:
            return obj
        obj = MeetingRoom(name=name, **kwargs)
        db.add(obj)
        db.flush()
        added += 1
        return obj

    room_a = _ensure_room(
        "启明星大会议室 301",
        location="A座 3层 东侧",
        capacity=20,
        equipment="4K双屏投影, 阵列全向麦克风, 视频会议主机, 电子白板",
        status="available",
        organization_id=org_ai.id,
        created_at=now - timedelta(days=60),
    )
    room_b = _ensure_room(
        "量子协同讨论室 502",
        location="A座 5层 研发区",
        capacity=10,
        equipment="75寸触控智慧屏, 桌面拾音麦, 高速Wi-Fi 6E",
        status="occupied",
        organization_id=org_ai.id,
        created_at=now - timedelta(days=55),
    )
    room_c = _ensure_room(
        "图灵阶梯报告厅 B102",
        location="产学研楼 1层",
        capacity=120,
        equipment="双路录播系统, 无线领夹麦, 同声传译字幕大屏",
        status="available",
        organization_id=org_edu.id,
        created_at=now - timedelta(days=45),
    )
    room_d = _ensure_room(
        "云端贵宾洽谈室 VIP-2",
        location="总部 12层 客户中心",
        capacity=8,
        equipment="降噪拾音系统, 4K远程视讯终端, 实时双语字幕屏",
        status="available",
        organization_id=org_hq.id,
        created_at=now - timedelta(days=40),
    )
    room_e = _ensure_room(
        "极光国际远程同传厅 G405",
        location="国际交流中心 4层",
        capacity=36,
        equipment="双语同传LED大屏, 4K多机位导播, 波束成形吊顶麦, Zoom/Teams硬件桥",
        status="available",
        organization_id=org_med.id,
        created_at=now - timedelta(days=35),
    )
    room_f = _ensure_room(
        "架构评审作战室 WarRoom-701",
        location="B座 7层 架构中心",
        capacity=14,
        equipment="双85寸交互白板屏, 实时链路监控大屏, 分布式桌面拾音麦",
        status="occupied",
        organization_id=org_cloud.id,
        created_at=now - timedelta(days=30),
    )

    # 4. Participants (12)
    def _ensure_participant(name: str, **kwargs: Any) -> Participant:
        nonlocal added
        obj = db.query(Participant).filter(Participant.name == name).first()
        if obj is not None:
            return obj
        obj = Participant(name=name, **kwargs)
        db.add(obj)
        db.flush()
        added += 1
        return obj

    p_lin = _ensure_participant(
        "林致远",
        email="zhiyuan.lin@nebula-ai.cn",
        role_title="AI 产品总监",
        department="产品规划部",
        aliases="林总,Zhiyuan,Leo Lin,林致远",
        expertise="AI产品规划,会议协作SaaS,商业化路线图",
        organization_id=org_ai.id,
    )
    p_chen = _ensure_participant(
        "陈思琪",
        email="siqi.chen@nebula-ai.cn",
        role_title="首席算法架构师",
        department="算法平台部",
        aliases="思琪,Siqi,Sophia Chen,陈架构",
        expertise="Hybrid RAG,BM25,大模型Agent编排,Prompt Engineering",
        organization_id=org_ai.id,
    )
    p_wang = _ensure_participant(
        "王昊然",
        email="haoran.wang@nebula-ai.cn",
        role_title="语音与多模态研发负责人",
        department="语音算法组",
        aliases="昊然,Haoran,Howard Wang,王工",
        expertise="Whisper ASR,实时流式转写,声纹说话人分离,VAD",
        organization_id=org_ai.id,
    )
    p_zhao = _ensure_participant(
        "赵婉清",
        email="wanqing.zhao@nebula-ai.cn",
        role_title="前端架构与体验负责人",
        department="大前端工程部",
        aliases="婉清,Wanqing,Wendy Zhao",
        expertise="React,TypeScript,SSE流式交互,实时字幕可视化",
        organization_id=org_ai.id,
    )
    p_zhou = _ensure_participant(
        "周明轩",
        email="mingxuan.zhou@nebula-ai.cn",
        role_title="后端与数据安全负责人",
        department="基础架构部",
        aliases="明轩,Mingxuan,Max Zhou",
        expertise="FastAPI,SQLite/PostgreSQL,Text-to-SQL安全沙箱,微服务",
        organization_id=org_ai.id,
    )
    p_prof = _ensure_participant(
        "沈景行教授",
        email="jx.shen@future-lab.edu.cn",
        role_title="特聘教授 / 实验室主任",
        department="人工智能学院",
        aliases="沈教授,Prof. Shen,Jingxing Shen,沈老师",
        expertise="AI系统架构,Transformer推理优化,检索增强生成",
        organization_id=org_edu.id,
    )
    p_student = _ensure_participant(
        "陆嘉禾",
        email="jiahe.lu@future-lab.edu.cn",
        role_title="博士研究生 / 助教",
        department="人工智能学院",
        aliases="嘉禾,Jiahe,Kevin Lu",
        expertise="KV Cache优化,RAG评测基准,Python系统实验",
        organization_id=org_edu.id,
    )
    p_client = _ensure_participant(
        "顾承泽",
        email="chengze.gu@huaxin-fin.com",
        role_title="数字化转型副总裁（企业客户）",
        department="华信金融科技部",
        aliases="顾总,Chengze,Charles Gu,顾承泽",
        expertise="金融合规审计,私有化部署,跨国双语投研会议",
        organization_id=org_hq.id,
    )
    p_elena = _ensure_participant(
        "Dr. Elena Vance",
        email="elena.vance@med-ai.org",
        role_title="Principal Medical AI Scientist",
        department="Multimodal Imaging Lab",
        aliases="Elena,Dr. Vance,埃琳娜,Vance",
        expertise="3D U-Net,DICOM,Federated Learning,Radiology Foundation Models",
        organization_id=org_med.id,
    )
    p_marcus = _ensure_participant(
        "Dr. Marcus Chen",
        email="marcus.chen@med-ai.org",
        role_title="Clinical Radiology Research Lead",
        department="Clinical Validation Center",
        aliases="Marcus,Dr. Chen,马库斯",
        expertise="CT Segmentation,AUC-ROC Validation,HIPAA Compliance,Multi-Center Trials",
        organization_id=org_med.id,
    )
    p_sun = _ensure_participant(
        "孙毅凡",
        email="yifan.sun@nebula-ai.cn",
        role_title="首席云原生架构师",
        department="云原生网关部",
        aliases="毅凡,Yifan,Evan Sun,孙架构",
        expertise="Envoy,gRPC,Kubernetes,限流熔断,Canary Release,SRE",
        organization_id=org_cloud.id,
    )
    p_xu = _ensure_participant(
        "许知微",
        email="zhiwei.xu@candidate.dev",
        role_title="资深大模型算法工程师（候选人）",
        department="外部候选人",
        aliases="知微,Zhiwei,Vivi Xu",
        expertise="RLHF,DPO,vLLM推理加速,Tool-Calling Agent,分布式训练",
        organization_id=org_ai.id,
    )

    # 5. Meeting Templates (6)
    def _ensure_template(name: str, **kwargs: Any) -> MeetingTemplate:
        nonlocal added
        obj = db.query(MeetingTemplate).filter(MeetingTemplate.name == name).first()
        if obj is not None:
            return obj
        obj = MeetingTemplate(name=name, **kwargs)
        db.add(obj)
        db.flush()
        added += 1
        return obj

    tpl_weekly = _ensure_template(
        "产品迭代周会标准模板",
        scene_type="meeting",
        description="适用于跨职能研发与产品周会，聚焦核心进展、关键决议、风险阻塞及下周待办。",
        sections_schema=json.dumps(
            [
                {"key": "overview", "title": "会议背景与核心进展", "description": "总结本周里程碑完成情况"},
                {"key": "tech_updates", "title": "核心模块技术讨论", "description": "记录ASR、RAG与Agent关键方案讨论"},
                {"key": "decisions", "title": "关键决议事项", "description": "明确已拍板的范围、排期与方案"},
                {"key": "risks", "title": "风险点与阻塞项", "description": "列出延期风险、依赖阻塞及缓解预案"},
                {"key": "action_items", "title": "行动项与责任人", "description": "可执行任务、负责人及截止日期"},
            ],
            ensure_ascii=False,
        ),
        prompt_instructions="输出客观精炼的中文企业纪要，保留关键技术指标、责任人与时间节点，明确区分已达成决议与待确认风险。",
        is_default=True,
    )
    tpl_classroom = _ensure_template(
        "高校课堂知识笔记模板",
        scene_type="classroom",
        description="适用于高校专业课程、学术讲座与研讨课，提炼知识框架、重点概念、师生问答与课后作业。",
        sections_schema=json.dumps(
            [
                {"key": "theme", "title": "课程主题与知识脉络", "description": "本节课核心议题与前后章节联系"},
                {"key": "concepts", "title": "核心概念与原理解析", "description": "梳理关键术语、公式推导与架构要点"},
                {"key": "qa", "title": "课堂问答与讨论精华", "description": "记录学生提问与教授解答"},
                {"key": "homework", "title": "实验任务与课后作业", "description": "作业要求、参考论文及提交截止时间"},
            ],
            ensure_ascii=False,
        ),
        prompt_instructions="以清晰的教学讲义风格组织内容，准确保留中英文专业学术术语，突出难点解析与课后实践要求。",
        is_default=True,
    )
    tpl_interview = _ensure_template(
        "企业客户访谈洞察模板",
        scene_type="interview",
        description="适用于B2B客户调研、需求访谈与用户回访，提炼客户痛点、采购标准、合规要求及商机推进计划。",
        sections_schema=json.dumps(
            [
                {"key": "profile", "title": "客户背景与业务场景", "description": "客户所属行业、团队规模及高频会议场景"},
                {"key": "pain_points", "title": "核心痛点与需求清单", "description": "按优先级梳理客户现有痛点与期望功能"},
                {"key": "compliance", "title": "安全合规与部署要求", "description": "记录私有化部署、数据留存与权限诉求"},
                {"key": "next_steps", "title": "POC验证与跟进计划", "description": "明确下一步演示、报价及责任分工"},
            ],
            ensure_ascii=False,
        ),
        prompt_instructions="忠实还原客户原话中的痛点与验收指标，标注高价值商机信号与潜在采购阻力。",
        is_default=True,
    )
    tpl_review = _ensure_template(
        "技术架构评审会议模板",
        scene_type="meeting",
        description="适用于系统架构设计评审（RFC/Design Review），覆盖设计方案、权衡取舍、压测指标与上线检查项。",
        sections_schema=json.dumps(
            [
                {"key": "goals", "title": "评审目标与系统边界", "description": "明确架构改动范围与性能SLA"},
                {"key": "architecture", "title": "核心架构与数据流", "description": "总结模块拆分、接口契约与存储选型"},
                {"key": "tradeoffs", "title": "方案权衡与评审意见", "description": "记录替代方案对比及评审专家建议"},
                {"key": "checklist", "title": "上线前整改清单", "description": "安全、监控、回滚与压测必做项"},
            ],
            ensure_ascii=False,
        ),
        prompt_instructions="强调技术严谨性，清晰列出架构风险、性能瓶颈、SQL/接口安全约束和准出条件。",
        is_default=False,
    )
    tpl_symposium = _ensure_template(
        "跨国学术双语研讨会模板",
        scene_type="classroom",
        description="适用于国际学术研讨会与跨国联合课题组评审，支持中英双语要点摘要、实验基准与多中心协作计划。",
        sections_schema=json.dumps(
            [
                {"key": "background", "title": "Research Motivation & Study Scope", "description": "临床/学术问题定义与数据集规模"},
                {"key": "methodology", "title": "Model Architecture & Privacy Protocol", "description": "核心算法结构、联邦学习与合规设计"},
                {"key": "benchmarks", "title": "Quantitative Benchmarks & Limitations", "description": "关键评估指标对比与消融结论"},
                {"key": "collaboration", "title": "Cross-Center Milestones & Action Items", "description": "跨机构数据验证与论文投稿排期"},
            ],
            ensure_ascii=False,
        ),
        prompt_instructions="保持学术严谨与双语术语一致性（保留标准医学与AI英文缩写），输出清晰可对照的双语研究纪要。",
        is_default=False,
    )
    tpl_hiring = _ensure_template(
        "招聘面试评估模板",
        scene_type="interview",
        description="适用于中高级技术岗位终面与综合评估，结构化沉淀算法深度、系统设计、亮点风险与录用跟进建议。",
        sections_schema=json.dumps(
            [
                {"key": "profile", "title": "候选人背景与核心履历", "description": "岗位匹配度与代表项目概述"},
                {"key": "tech_depth", "title": "核心技术深度与实战考察", "description": "大模型对齐、推理加速与工程落地表现"},
                {"key": "highlights_risks", "title": "突出优势与潜在关注点", "description": "客观记录亮点表现及待核查项"},
                {"key": "recommendation", "title": "综合评定与后续流程", "description": "录用建议、职级参考及HR跟进项"},
            ],
            ensure_ascii=False,
        ),
        prompt_instructions="基于候选人实际回答给出有理有据的维度评分与客观评语，禁止主观臆测，明确下一步面试或Offer动作。",
        is_default=False,
    )

    # 6. Glossary Terms (34 terms across 5 core domains: AI算法 / 云原生架构 / 金融合规 / 医学影像 / 研发管理)
    glossary_specs: list[dict[str, Any]] = [
        # --- AI算法 (9) ---
        {
            "source_term": "Hybrid RAG",
            "target_term": "混合检索增强生成",
            "category": "AI算法",
            "aliases": "海布瑞德RAG,海布瑞德拉格,混合拉格,hybrid rag,海布瑞德",
            "description": "融合 BM25 稀疏检索与稠密向量语义检索的检索增强生成架构。",
            "organization_id": org_ai.id,
        },
        {
            "source_term": "BM25",
            "target_term": "BM25相关性排序算法",
            "category": "AI算法",
            "aliases": "BM二五,逼M25,bm25,BM二零五",
            "description": "基于词频饱和度与文档长度归一化的经典稀疏检索打分模型。",
            "organization_id": org_ai.id,
        },
        {
            "source_term": "Whisper",
            "target_term": "Whisper语音识别模型",
            "category": "AI算法",
            "aliases": "威斯珀,维斯珀,喂斯珀,whisper",
            "description": "OpenAI 开源的多语种自动语音识别（ASR）与语音翻译模型。",
            "organization_id": org_ai.id,
        },
        {
            "source_term": "Prompt Engineering",
            "target_term": "提示词工程",
            "category": "AI算法",
            "aliases": "普朗普特工程,prompt engineering,提示词设计",
            "description": "通过结构化系统指令、少样本示例与输出约束提升 LLM 稳定性。",
            "organization_id": org_ai.id,
        },
        {
            "source_term": "KV Cache",
            "target_term": "键值缓存",
            "category": "AI算法",
            "aliases": "K V 缓存,凯维缓存,kv cache,KV卡什",
            "description": "Transformer 自回归解码阶段缓存历史注意力 Key/Value 张量的加速技术。",
            "organization_id": org_edu.id,
        },
        {
            "source_term": "FlashAttention",
            "target_term": "闪存感知注意力算法",
            "category": "AI算法",
            "aliases": "弗莱什注意力,flash attention,快闪注意力",
            "description": "通过分块计算减少 GPU HBM 访存开销的 IO 感知精确注意力实现。",
            "organization_id": org_edu.id,
        },
        {
            "source_term": "RLHF",
            "target_term": "基于人类反馈的强化学习",
            "category": "AI算法",
            "aliases": "R L H F,阿L H F,rlhf,人类反馈强化学习",
            "description": "Reinforcement Learning from Human Feedback，用于大模型价值观与指令对齐训练。",
            "organization_id": org_ai.id,
        },
        {
            "source_term": "DPO",
            "target_term": "直接偏好优化",
            "category": "AI算法",
            "aliases": "D P O,迪皮欧,dpo,直接偏好对齐",
            "description": "Direct Preference Optimization，无需独立奖励模型即可直接利用偏好对优化语言模型。",
            "organization_id": org_ai.id,
        },
        {
            "source_term": "vLLM",
            "target_term": "vLLM高吞吐推理引擎",
            "category": "AI算法",
            "aliases": "微LLM,V L L M,vllm,维LLM",
            "description": "基于 PagedAttention 与连续批处理的高性能开源大模型服务推理框架。",
            "organization_id": org_ai.id,
        },
        # --- 云原生架构 (8) ---
        {
            "source_term": "FastAPI",
            "target_term": "FastAPI异步Web框架",
            "category": "云原生架构",
            "aliases": "法斯特API,发斯特API,fast api,fastapi",
            "description": "基于 Python 类型注解与 Pydantic 的高性能现代 Web API 框架。",
            "organization_id": org_ai.id,
        },
        {
            "source_term": "SQLite",
            "target_term": "SQLite轻量关系数据库",
            "category": "云原生架构",
            "aliases": "西口莱特,S Q Lite,sqlite,思口莱特",
            "description": "零配置嵌入式 SQL 数据库，适合本地离线优先及中小型工作台部署。",
            "organization_id": org_ai.id,
        },
        {
            "source_term": "SSE",
            "target_term": "服务器推送事件",
            "category": "云原生架构",
            "aliases": "S S E,爱思爱思E,sse,服务端事件流",
            "description": "Server-Sent Events，用于大模型流式回答和工具轨迹实时推送。",
            "organization_id": org_ai.id,
        },
        {
            "source_term": "WebSocket",
            "target_term": "全双工实时通信协议",
            "category": "云原生架构",
            "aliases": "韦伯索克特,web socket,websocket,网索克特",
            "description": "用于实时语音字幕双向推流和多人协作同步的长连接协议。",
            "organization_id": org_ai.id,
        },
        {
            "source_term": "Envoy",
            "target_term": "Envoy云原生代理网关",
            "category": "云原生架构",
            "aliases": "恩沃伊,安沃伊,envoy,恩维网关",
            "description": "面向云原生架构设计的高性能 L4/L7 边缘与服务代理，支持动态 xDS 配置。",
            "organization_id": org_cloud.id,
        },
        {
            "source_term": "Protobuf",
            "target_term": "Protocol Buffers高性能序列化协议",
            "category": "云原生架构",
            "aliases": "普罗托巴夫,proto buf,protobuf,协议缓冲",
            "description": "Google 开源的跨语言二进制结构化数据序列化格式，广泛用于高性能微服务 RPC 通信。",
            "organization_id": org_cloud.id,
        },
        {
            "source_term": "Kubernetes",
            "target_term": "Kubernetes容器编排平台",
            "category": "云原生架构",
            "aliases": "K8S,库伯内蒂斯,kubernetes,K八S",
            "description": "自动化容器部署、弹性伸缩、服务发现与故障自愈的云原生编排系统。",
            "organization_id": org_cloud.id,
        },
        {
            "source_term": "Circuit Breaker",
            "target_term": "服务熔断器",
            "category": "云原生架构",
            "aliases": "赛科特熔断,circuit breaker,熔断器模式,断路器",
            "description": "当下游依赖错误率或延迟超阈时快速失败隔离故障，防止雪崩级联宕机。",
            "organization_id": org_cloud.id,
        },
        # --- 金融合规 (6) ---
        {
            "source_term": "POC",
            "target_term": "概念验证部署",
            "category": "金融合规",
            "aliases": "P O C,皮欧西,poc,概念验证",
            "description": "Proof of Concept，面向企业客户在真实场景下开展的小范围试点验证。",
            "organization_id": org_hq.id,
        },
        {
            "source_term": "SLA",
            "target_term": "服务等级协议",
            "category": "金融合规",
            "aliases": "S L A,爱思L A,sla,服务可用性协议",
            "description": "Service Level Agreement，约定系统可用率、转写延迟与故障响应时效。",
            "organization_id": org_hq.id,
        },
        {
            "source_term": "Text-to-SQL",
            "target_term": "自然语言转SQL查询",
            "category": "金融合规",
            "aliases": "文本转西口,text to sql,文生SQL,泰克斯特SQL",
            "description": "将自然语言分析问题转换为只读安全 SQL 查询的 Agent 能力。",
            "organization_id": org_ai.id,
        },
        {
            "source_term": "SOC 2",
            "target_term": "SOC 2安全合规审计",
            "category": "金融合规",
            "aliases": "S O C 二,索克二,soc2,soc 2",
            "description": "针对 SaaS 与金融云服务安全性、可用性、机密性与隐私保护的权威审计框架。",
            "organization_id": org_hq.id,
        },
        {
            "source_term": "On-Premise",
            "target_term": "本地私有化部署",
            "category": "金融合规",
            "aliases": "昂普莱米斯,on premise,on-prem,内网私有化",
            "description": "软件与数据库完全运行在客户自有内网机房，杜绝敏感会议数据出境。",
            "organization_id": org_hq.id,
        },
        {
            "source_term": "Audit Trail",
            "target_term": "不可篡改审计追踪",
            "category": "金融合规",
            "aliases": "奥迪特轨迹,audit trail,审计留痕日志",
            "description": "完整记录纪要编辑版本、Agent 工具调用与数据查询操作以满足合规审查。",
            "organization_id": org_hq.id,
        },
        # --- 医学影像 (6) ---
        {
            "source_term": "DICOM",
            "target_term": "医学数字成像与通信标准",
            "category": "医学影像",
            "aliases": "戴康姆,D I C O M,dicom,迪康标准",
            "description": "Digital Imaging and Communications in Medicine，医院 CT/MRI 影像存储与传输国际标准。",
            "organization_id": org_med.id,
        },
        {
            "source_term": "3D U-Net",
            "target_term": "三维U型医学分割网络",
            "category": "医学影像",
            "aliases": "三D优网,3d unet,3D U Net,三维U网",
            "description": "面向体素级三维 CT/MRI 病灶与器官精准分割的经典编解码卷积架构。",
            "organization_id": org_med.id,
        },
        {
            "source_term": "Federated Learning",
            "target_term": "联邦学习",
            "category": "医学影像",
            "aliases": "费德雷特学习,federated learning,多中心联邦训练",
            "description": "原始患者影像数据不出医院，仅聚合梯度或模型权重的隐私保护协同训练范式。",
            "organization_id": org_med.id,
        },
        {
            "source_term": "AUC-ROC",
            "target_term": "受试者工作特征曲线下面积",
            "category": "医学影像",
            "aliases": "A U C R O C,奥克洛克,auc roc,ROC曲线面积",
            "description": "衡量临床影像辅助诊断模型灵敏度与特异度综合判别能力的核心指标。",
            "organization_id": org_med.id,
        },
        {
            "source_term": "CT Segmentation",
            "target_term": "CT影像病灶分割",
            "category": "医学影像",
            "aliases": "CT塞格门特,ct segmentation,肺结节CT分割",
            "description": "在计算机断层扫描三维切片中自动勾画肿瘤、血管与器官边界的算法任务。",
            "organization_id": org_med.id,
        },
        {
            "source_term": "HIPAA",
            "target_term": "美国健康保险隐私法案",
            "category": "医学影像",
            "aliases": "希帕法案,H I P A A,hipaa,医疗隐私合规",
            "description": "规范受保护健康信息（PHI）脱敏、加密与访问控制的国际医疗合规标准。",
            "organization_id": org_med.id,
        },
        # --- 研发管理 (5) ---
        {
            "source_term": "MeetingMind",
            "target_term": "MeetingMind智能会议平台",
            "category": "研发管理",
            "aliases": "米廷曼德,密廷迈德,meeting mind,会议大脑",
            "description": "星云智研推出的多语种实时转写、知识库RAG与纪要Agent一体化系统。",
            "organization_id": org_hq.id,
        },
        {
            "source_term": "VAD",
            "target_term": "语音活动检测",
            "category": "研发管理",
            "aliases": "V A D,威A地,语音检测VAD,vad",
            "description": "Voice Activity Detection，用于在音频流中切分有效语音段与静音段。",
            "organization_id": org_ai.id,
        },
        {
            "source_term": "Speaker Diarization",
            "target_term": "说话人分离",
            "category": "研发管理",
            "aliases": "说话人日志,斯皮克分离,speaker diarization,声纹区分",
            "description": "在多人会议录音中识别不同说话人片段并标注发言人身份的技术。",
            "organization_id": org_ai.id,
        },
        {
            "source_term": "Canary Release",
            "target_term": "金丝雀灰度发布",
            "category": "研发管理",
            "aliases": "卡纳里发布,canary release,金丝雀发布,灰度切流",
            "description": "先将小比例真实流量（如 1%-5%）导入新版本验证指标正常后再全量推广。",
            "organization_id": org_cloud.id,
        },
        {
            "source_term": "SRE",
            "target_term": "站点可靠性工程",
            "category": "研发管理",
            "aliases": "S R E,爱思阿E,sre,可靠性工程团队",
            "description": "Site Reliability Engineering，通过错误预算、自动化巡检与混沌工程保障高可用。",
            "organization_id": org_cloud.id,
        },
    ]

    for spec in glossary_specs:
        existing = (
            db.query(GlossaryTerm)
            .filter(GlossaryTerm.source_term == spec["source_term"])
            .first()
        )
        if existing is None:
            db.add(GlossaryTerm(**spec))
            added += 1
    db.flush()

    # 7. Knowledge Documents (10)
    kd_specs: list[dict[str, Any]] = [
        {
            "title": "MeetingMind v2.0 产品需求与里程碑规划（PRD）",
            "category": "project_doc",
            "organization_id": org_ai.id,
            "content": (
                "# MeetingMind v2.0 产品规划\n\n"
                "## 1. 核心目标\n"
                "打造面向课堂学习、企业会议与客户访谈三大场景的 AI 纪要与双语同传工作台，"
                "实现从录音上传/实时转写、术语纠偏、Hybrid RAG 资料检索到纪要 Agent 自动生成、"
                "版本历史对比与待办闭环的全流程智能化。\n\n"
                "## 2. Q4 关键性能指标（SLA）\n"
                "- 实时字幕端到端推送延迟 < 800ms（WebSocket 长连接）\n"
                "- 混合 RAG 检索引擎 Top-5 召回准确率 >= 90%，响应时间 < 150ms\n"
                "- 纪要 Agent 支持一键编排 9 大工具，且在无外网 API Key 时具备离线确定性降级能力\n"
                "- SQL Agent 必须强制只读 SELECT 白名单校验，严禁任何 DDL/DML 写入操作\n\n"
                "## 3. 版本发布窗口\n"
                "Alpha 内测版定于 12 月 5 日上线，面向华信金融开展两周私有化 POC 验证，服务端口升级为 18080/15173。"
            ),
            "tags": "PRD,v2.0,SLA,Hybrid RAG,POC",
            "source_filename": "MeetingMind_v2_PRD.md",
            "created_at": now - timedelta(days=20),
            "updated_at": now - timedelta(days=4),
        },
        {
            "title": "混合 RAG 检索与术语纠偏技术设计文档",
            "category": "project_doc",
            "organization_id": org_ai.id,
            "content": (
                "# 混合 RAG 检索引擎架构说明\n\n"
                "## 知识源覆盖\n"
                "系统统一索引五大核心会议知识源：项目资料、历史纪要、专业术语表、参会人档案与会议模板。\n\n"
                "## 检索策略\n"
                "采用中英文混合分词器（中文单双字 n-gram + 英文词干小写 + 专业词保护），"
                "结合 BM25 稀疏打分（权重 0.55）与 TF-IDF 余弦相似度（权重 0.45）；"
                "当配置了 Embedding API 时自动引入稠密向量精排。\n\n"
                "## 术语纠偏机制\n"
                "针对 Whisper 或本地 ASR 容易产生的同音误识别（如将 Hybrid RAG 误识为“海布瑞德拉格”，"
                "FastAPI 误识为“法斯特API”，SQLite 误识为“西口莱特”），"
                "Agent 在生成纪要前优先拉取组织术语表 aliases 自动替换并输出纠偏 Diff。"
            ),
            "tags": "RAG,BM25,TF-IDF,术语纠偏,架构设计",
            "source_filename": "hybrid_rag_design.md",
            "created_at": now - timedelta(days=15),
            "updated_at": now - timedelta(days=3),
        },
        {
            "title": "【历史纪要】MeetingMind v1.8 语音与安全评审纪要",
            "category": "historical_minutes",
            "organization_id": org_ai.id,
            "content": (
                "# MeetingMind v1.8 语音与安全评审纪要\n\n"
                "日期：上月 18 日 | 参会人：林致远、陈思琪、王昊然、周明轩\n\n"
                "## 核心决议\n"
                "1. 录音上传接口必须兼容 WAV/MP3/M4A/WEBM，并通过标准库 wave 真实解析 WAV 音频时长与能量切分，避免服务器缺失 ffmpeg 时崩溃。\n"
                "2. SQL Agent 仅开放只读 SELECT 权限，拦截 DROP/DELETE/UPDATE/INSERT/ALTER/PRAGMA/ATTACH 及多语句注入。\n"
                "3. 纪要文档每次人工编辑必须自动生成 MinutesVersion 不可变快照，支持任意双版本 Unified Diff 和一键回滚。\n\n"
                "## 遗留跟进\n"
                "- 王昊然负责优化多人交叉发言场景下的 Speaker Diarization 精度。\n"
                "- 周明轩负责将系统设置持久化至 SQLite system_settings 表，支持动态切换 LLM 模型与 ASR 模式。"
            ),
            "tags": "历史纪要,安全评审,SQL沙箱,版本管理",
            "source_filename": "minutes_v1_8_security_review.md",
            "created_at": now - timedelta(days=12),
            "updated_at": now - timedelta(days=12),
        },
        {
            "title": "《AI 系统架构与推理优化》课程大纲与实验指南",
            "category": "reference",
            "organization_id": org_edu.id,
            "content": (
                "# AI 系统架构与推理优化（研究生核心课）\n\n"
                "主讲教师：沈景行教授 | 助教：陆嘉禾\n\n"
                "## 第 6 讲：大模型推理加速与 RAG 系统工程\n"
                "1. Prefill 与 Decode 两阶段计算特征对比（Compute-bound vs Memory-bandwidth-bound）。\n"
                "2. KV Cache 显存占用估算与 PagedAttention 内存分页机制。\n"
                "3. FlashAttention 分块矩阵计算如何减少 HBM 读写。\n"
                "4. 企业级 Hybrid RAG 架构：文档切片 overlap 策略、BM25 与向量检索融合及幻觉抑制。\n\n"
                "## 课后实验要求\n"
                "在实验室 GPU 集群上对比不同 chunk size 与 overlap 对 RAG 召回率的影响，周五 23:59 前提交评测报告。"
            ),
            "tags": "高校课堂,KV Cache,FlashAttention,RAG实验",
            "source_filename": "ai_systems_syllabus_lec6.md",
            "created_at": now - timedelta(days=10),
            "updated_at": now - timedelta(days=2),
        },
        {
            "title": "华信金融跨国投研会议数字化需求调研提纲",
            "category": "reference",
            "organization_id": org_hq.id,
            "content": (
                "# 华信金融企业客户背景档案\n\n"
                "客户对接人：顾承泽（数字化转型副总裁）\n"
                "核心痛点：\n"
                "1. 投研团队每周有 60+ 场中英双语电话会和路演，人工整理纪要耗时超过 3 小时/场。\n"
                "2. 金融与科技专有名词频发，通用转写软件错误率高，亟需自定义术语表与历史纪要联动。\n"
                "3. 强合规监管要求：会议音频与纪要数据必须支持私有化本地落库（SQLite/内网库），禁止敏感数据未经授权外流。\n"
                "4. 希望支持会议后一键抽取行动项、发送中英双语跟进邮件，以及自然语言统计各团队待办闭环率。"
            ),
            "tags": "企业客户,华信金融,双语同传,私有化合规,POC",
            "source_filename": "huaxin_client_brief.md",
            "created_at": now - timedelta(days=7),
            "updated_at": now - timedelta(days=1),
        },
        {
            "title": "国际医学影像大模型多中心评测基准白皮书",
            "category": "project_doc",
            "organization_id": org_med.id,
            "content": (
                "# International Medical Imaging Foundation Model Benchmark\n\n"
                "## Multi-Center Study Overview\n"
                "Across 14 partner hospitals in Europe, North America, and Asia, the consortium evaluates "
                "3D U-Net + Vision Transformer backbones on 48,000 de-identified DICOM CT Segmentation volumes.\n\n"
                "## Privacy & Federated Learning Protocol\n"
                "- Zero raw patient imaging leaves hospital firewalls; Federated Learning aggregates encrypted updates.\n"
                "- Full HIPAA and GDPR de-identification pipeline verified by independent clinical auditors.\n"
                "- Target validation benchmark: macro AUC-ROC >= 0.945 and Dice similarity >= 0.89 on lung & liver nodules."
            ),
            "tags": "医学影像,DICOM,Federated Learning,AUC-ROC,HIPAA",
            "source_filename": "med_ai_multicenter_whitepaper.md",
            "created_at": now - timedelta(days=9),
            "updated_at": now - timedelta(days=1),
        },
        {
            "title": "高并发分布式网关架构设计 RFC-2026-04",
            "category": "project_doc",
            "organization_id": org_cloud.id,
            "content": (
                "# RFC-2026-04：下一代高并发分布式 API 网关设计\n\n"
                "## 架构目标\n"
                "- 单集群支撑 250,000 QPS 峰值流量，P99 网关转发延迟 <= 12ms，全年可用性 SLA 99.99%。\n"
                "- 数据面采用 Envoy + HTTP/2 gRPC 透传，控制面运行在 Kubernetes 多可用区集群。\n\n"
                "## 稳定性与保护机制\n"
                "1. 分级令牌桶限流 + 自适应 Circuit Breaker 熔断，下游错误率超 3% 自动半开探活。\n"
                "2. 全链路支持 Canary Release（1% -> 10% -> 50% -> 100%）自动回滚策略。\n"
                "3. 关键路由变更须经过 SRE 团队混沌故障演练与双活容灾压测准出。"
            ),
            "tags": "Envoy,gRPC,Kubernetes,限流熔断,Canary Release",
            "source_filename": "rfc_2026_04_distributed_gateway.md",
            "created_at": now - timedelta(days=8),
            "updated_at": now - timedelta(days=2),
        },
        {
            "title": "金融级私有化部署与数据合规安全白皮书",
            "category": "reference",
            "organization_id": org_hq.id,
            "content": (
                "# MeetingMind 金融级 On-Premise 安全与合规白皮书\n\n"
                "## 合规基线\n"
                "- 满足 SOC 2 Type II 控制项与金融机构内网数据不出域要求。\n"
                "- 支持全离线确定性 NLP/RAG/ASR 引擎运行，零外部公网依赖。\n"
                "- 全套 Audit Trail 留痕机制：记录全部 MinutesVersion 版本快照、AgentRunLog 工具轨迹与只读 SQL 审计语句。\n\n"
                "## 网络隔离建议\n"
                "生产内网推荐后端绑定 18080 端口、前端门户绑定 15173 端口，前置企业 TLS 反向代理。"
            ),
            "tags": "SOC 2,On-Premise,Audit Trail,金融合规,安全白皮书",
            "source_filename": "financial_security_whitepaper.md",
            "created_at": now - timedelta(days=6),
            "updated_at": now - timedelta(days=1),
        },
        {
            "title": "资深大模型算法工程师技术面试题库与评分卡",
            "category": "reference",
            "organization_id": org_ai.id,
            "content": (
                "# 资深大模型算法工程师（P7/P8）终面评估指南\n\n"
                "## 四大核心考察维度\n"
                "1. 后训练与对齐深度：RLHF（PPO）与 DPO 的稳定性对比、Reward Hacking 缓解策略。\n"
                "2. 高吞吐推理优化：vLLM PagedAttention、KV Cache 量化、Speculative Decoding 工程落地。\n"
                "3. Multi-Agent 与 RAG 架构：长上下文幻觉抑制、混合检索重排、工具调用容错机制。\n"
                "4. 工程协作与推动力：线上故障定位、指标驱动迭代以及跨团队沟通清晰度。"
            ),
            "tags": "招聘面试,RLHF,DPO,vLLM,评分卡",
            "source_filename": "senior_llm_interview_rubric.md",
            "created_at": now - timedelta(days=5),
            "updated_at": now - timedelta(days=1),
        },
        {
            "title": "【历史纪要】云原生网关双活容灾压测复盘纪要",
            "category": "historical_minutes",
            "organization_id": org_cloud.id,
            "content": (
                "# 云原生网关双活容灾压测复盘纪要\n\n"
                "日期：两周前 | 参会人：孙毅凡、周明轩、林致远\n\n"
                "## 压测结论\n"
                "1. 模拟单可用区断网后，Envoy 健康检查在 4.2 秒内摘除故障节点，整体请求成功率维持 99.96%。\n"
                "2. 发现长连接 gRPC 在无客户端重连抖动时易引发流量倾斜，决定引入自适应负载均衡与熔断阈值下沉。\n"
                "3. SRE 团队将在本月架构评审会上确认最终 250k QPS 峰值扩容基线与 Canary Release 自动化门禁。"
            ),
            "tags": "历史纪要,压测复盘,SRE,Envoy,熔断降级",
            "source_filename": "minutes_gateway_dr_drill.md",
            "created_at": now - timedelta(days=14),
            "updated_at": now - timedelta(days=14),
        },
    ]
    for spec in kd_specs:
        existing = (
            db.query(KnowledgeDocument)
            .filter(KnowledgeDocument.title == spec["title"])
            .first()
        )
        if existing is None:
            db.add(KnowledgeDocument(**spec))
            added += 1
    db.flush()

    # 8. Generate Playable Demo WAV Recordings in UPLOADS_DIR (3 pleasant chord tracks)
    uploads_dir = app_config.UPLOADS_DIR
    wav_weekly_path, wav_weekly_dur = _generate_pleasant_demo_wav(
        uploads_dir / "demo_meeting_weekly.wav",
        chords=[
            (0.25, 2.25, (261.63, 329.63, 392.00)),   # C major
            (2.65, 4.75, (293.66, 369.99, 440.00)),   # D major
            (5.15, 7.35, (329.63, 415.30, 493.88)),   # E major
            (7.75, 10.15, (261.63, 329.63, 523.25)),  # C octave
        ],
        duration_sec=10.5,
    )
    wav_classroom_path, wav_classroom_dur = _generate_pleasant_demo_wav(
        uploads_dir / "demo_meeting_classroom.wav",
        chords=[
            (0.20, 2.60, (220.00, 261.63, 329.63)),   # A minor
            (3.00, 5.60, (174.61, 220.00, 261.63)),   # F major
            (6.00, 9.10, (196.00, 246.94, 293.66)),   # G major
        ],
        duration_sec=9.5,
    )
    wav_medai_path, wav_medai_dur = _generate_pleasant_demo_wav(
        uploads_dir / "demo_meeting_medai_en.wav",
        chords=[
            (0.25, 2.35, (349.23, 440.00, 523.25)),   # F major
            (2.75, 4.85, (392.00, 493.88, 587.33)),   # G major
            (5.25, 7.45, (329.63, 392.00, 493.88)),   # E minor
            (7.85, 9.75, (261.63, 329.63, 392.00)),   # C major
        ],
        duration_sec=10.0,
    )

    def _attach_demo_audio_if_missing(meeting: Meeting, path_str: str, dur_sec: float) -> None:
        nonlocal added
        current = meeting.audio_file_path or ""
        if not current or not Path(current).exists():
            meeting.audio_file_path = path_str
            meeting.audio_duration_sec = dur_sec
            added += 1
        elif Path(current).name == Path(path_str).name and abs(float(meeting.audio_duration_sec or 0.0) - dur_sec) > 0.5:
            meeting.audio_duration_sec = dur_sec

    # -----------------------------------------------------------------------
    # 9. Demo Meetings (6 rich cross-scene meetings, idempotent by title)
    # -----------------------------------------------------------------------

    # === Meeting 1: 产品迭代周会 (zh->en, completed, WITH playable WAV) ===
    m1_title = "MeetingMind v2.0 产品迭代周会：Hybrid RAG 与纪要 Agent 联调"
    m1 = db.query(Meeting).filter(Meeting.title == m1_title).first()
    if m1 is None:
        m1 = Meeting(
            title=m1_title,
            scene_type="meeting",
            status="completed",
            language="zh",
            target_language="en",
            organization_id=org_ai.id,
            room_id=room_a.id,
            template_id=tpl_weekly.id,
            host_id=p_lin.id,
            audio_file_path=wav_weekly_path,
            audio_duration_sec=wav_weekly_dur,
            scheduled_start=now - timedelta(days=1, hours=3),
            created_at=now - timedelta(days=1, hours=4),
            updated_at=now - timedelta(hours=20),
        )
        db.add(m1)
        db.flush()
        added += 1

        db.add_all(
            [
                MeetingParticipant(meeting_id=m1.id, participant_id=p_lin.id, attendance_role="host"),
                MeetingParticipant(meeting_id=m1.id, participant_id=p_chen.id, attendance_role="speaker"),
                MeetingParticipant(meeting_id=m1.id, participant_id=p_wang.id, attendance_role="speaker"),
                MeetingParticipant(meeting_id=m1.id, participant_id=p_zhao.id, attendance_role="speaker"),
                MeetingParticipant(meeting_id=m1.id, participant_id=p_zhou.id, attendance_role="attendee"),
            ]
        )

        db.add_all(
            [
                TranscriptSegment(
                    meeting_id=m1.id,
                    seq_no=1,
                    speaker_name="林致远",
                    participant_id=p_lin.id,
                    start_time=0.0,
                    end_time=24.5,
                    text="嗯，大家好，今天我们开一下米廷曼德 v2.0 的产品迭代周会，主要对齐下周给华信金融做皮欧西验证前的核心研发进度和风险点。",
                    cleaned_text="大家好，今天召开 MeetingMind v2.0 产品迭代周会，重点对齐下周华信金融 POC 验证前的核心研发进度与风险点。",
                    translated_text="Hello everyone, today we are holding the MeetingMind v2.0 product iteration weekly meeting to align on core R&D progress and risks before next week's Huaxin Finance POC validation.",
                    language="zh",
                    confidence=0.97,
                    source="audio",
                ),
                TranscriptSegment(
                    meeting_id=m1.id,
                    seq_no=2,
                    speaker_name="王昊然",
                    participant_id=p_wang.id,
                    start_time=25.0,
                    end_time=58.2,
                    text="语音模块这边，威斯珀和本地能量切分VAD都已经打通了，WAV录音解析和韦伯索克特实时字幕推流延迟压到了400毫秒以内。不过有个风险点，就是多人同时抢话时说话人分离偶尔会串人。",
                    cleaned_text="语音模块方面，Whisper 与本地能量切分 VAD 均已打通，WAV 录音解析和 WebSocket 实时字幕推流延迟已压缩至 400ms 以内。主要风险在于多人同时发言时 Speaker Diarization 偶尔出现串人现象。",
                    translated_text="On the speech module, both Whisper and local energy-based VAD are integrated, keeping WAV parsing and WebSocket live subtitle latency under 400ms. One risk is occasional speaker cross-talk in Speaker Diarization during overlapping speech.",
                    language="zh",
                    confidence=0.95,
                    source="audio",
                ),
                TranscriptSegment(
                    meeting_id=m1.id,
                    seq_no=3,
                    speaker_name="陈思琪",
                    participant_id=p_chen.id,
                    start_time=59.0,
                    end_time=102.4,
                    text="那个，知识库和海布瑞德拉格这边进展很顺利。我们用BM二五加TF-IDF双路融合索引了项目资料、历史纪要、术语表、参会人和模板五类知识，召回准确率达到92%。我建议决定本周就把术语表纠偏接入纪要Agent流水线的第二步。",
                    cleaned_text="知识库与 Hybrid RAG 进展顺利。我们通过 BM25 结合 TF-IDF 混合检索覆盖了项目资料、历史纪要、术语表、参会人和模板五大知识源，召回准确率达 92%。建议本周将术语表纠偏正式接入纪要 Agent 流水线第二步。",
                    translated_text="Knowledge base and Hybrid RAG are progressing smoothly. Using BM25 plus TF-IDF hybrid search across project docs, historical minutes, glossary, participants, and templates, recall accuracy reached 92%. I propose integrating glossary correction as step 2 of the Minutes Agent pipeline this week.",
                    language="zh",
                    confidence=0.96,
                    source="audio",
                ),
                TranscriptSegment(
                    meeting_id=m1.id,
                    seq_no=4,
                    speaker_name="周明轩",
                    participant_id=p_zhou.id,
                    start_time=103.0,
                    end_time=138.6,
                    text="后端法斯特API和西口莱特的15张核心表已经定稿。文生SQL工具加了严格的只读SELECT白名单校验，拦截任何写操作和注入风险。我会在本周四之前完成全套后台管理接口和系统动态配置联调，同时把服务端口统一迁移到18080。",
                    cleaned_text="后端 FastAPI 与 SQLite 的 15 张核心表结构已定稿。Text-to-SQL 工具已完成严格只读 SELECT 白名单校验，拦截一切写入与注入风险。周明轩将在本周四前完成后台管理接口、动态系统配置联调，并将服务端口统一迁移至 18080。",
                    translated_text="The FastAPI backend and 15 core SQLite tables are finalized. The Text-to-SQL tool enforces a strict read-only SELECT allowlist to block writes and injection risks. I will finish integrating admin APIs and dynamic settings by Thursday and migrate the backend port to 18080.",
                    language="zh",
                    confidence=0.98,
                    source="audio",
                ),
                TranscriptSegment(
                    meeting_id=m1.id,
                    seq_no=5,
                    speaker_name="赵婉清",
                    participant_id=p_zhao.id,
                    start_time=139.2,
                    end_time=171.0,
                    text="前端工作台已经完成双语同传视图、大屏同传字幕模式、纪要历史版本Diff对比以及爱思爱思E流式会议问答抽屉。目前唯一担心的是大模型外网Key未配置时客户演示会不会报错，需要确保离线降级流畅。",
                    cleaned_text="前端工作台已完成双语同传视图、大屏同传字幕模式、纪要历史版本 Diff 对比以及 SSE 流式会议问答抽屉。当前主要风险是客户现场未配置外网 LLM API Key 时演示可能中断，需确保离线降级链路完全流畅。",
                    translated_text="The frontend workbench has completed the bilingual view, theater live caption mode, minutes version Diff comparison, and SSE streaming Q&A drawer. The main concern is ensuring smooth offline fallback during client demos when no external LLM API Key is configured.",
                    language="zh",
                    confidence=0.96,
                    source="audio",
                ),
                TranscriptSegment(
                    meeting_id=m1.id,
                    seq_no=6,
                    speaker_name="林致远",
                    participant_id=p_lin.id,
                    start_time=171.8,
                    end_time=196.5,
                    text="好，我们正式拍板结论：第一，离线确定性降级引擎作为上线必过项，由陈思琪周五前完成回归压测；第二，王昊然周三前补充一份多人重叠说话时的声纹平滑方案；第三，赵婉清周五前完成全工作台与后台管理的端到端UI验收。",
                    cleaned_text="正式决议如下：第一，离线确定性降级引擎作为上线准出必过项，由陈思琪在周五前完成回归压测；第二，王昊然在周三前提交多人重叠发言的声纹平滑优化方案；第三，赵婉清在周五前完成工作台与后台管理端到端 UI 验收。",
                    translated_text="Agreed decisions: First, the deterministic offline fallback engine is a release blocker, and Siqi Chen will finish regression testing by Friday; second, Haoran Wang will deliver a speaker smoothing plan for overlapping speech by Wednesday; third, Wanqing Zhao will complete end-to-end UI acceptance by Friday.",
                    language="zh",
                    confidence=0.98,
                    source="audio",
                ),
            ]
        )

        m1_sections_v1 = [
            {
                "title": "一、语音转写与实时推流进展",
                "bullets": [
                    "Whisper 与本地 VAD 能量切分均已打通，支持 WAV 音频解析。",
                    "WebSocket 实时字幕推流延迟控制在 400ms 以内，优于 800ms 的 SLA 指标。",
                ],
            },
            {
                "title": "二、知识库 Hybrid RAG 与后端数据底座",
                "bullets": [
                    "BM25 + TF-IDF 混合检索覆盖 5 大知识源，召回准确率达 92%。",
                    "FastAPI + SQLite 15 张表定稿，Text-to-SQL 已加上只读 SELECT 安全校验。",
                ],
            },
            {
                "title": "三、前端工作台联调状态",
                "bullets": [
                    "双语同传对照、大屏字幕模式、历史版本 Diff 回滚、SSE 流式问答抽屉均已开发完毕。",
                ],
            },
        ]
        m1_sections_v2 = [
            *m1_sections_v1,
            {
                "title": "四、华信金融 POC 交付准出标准（v2 补充）",
                "bullets": [
                    "全链路须支持无外网 LLM Key 的纯本地离线流畅运行，确保客户内网环境零报错。",
                    "端口统一升级为 18080（后端）与 15173（前端），周五完成全套端到端联调验收后冻结内测镜像。",
                ],
            },
        ]
        m1_decisions = [
            "将术语表纠偏正式接入纪要 Agent 流水线第二步，自动纠正 ASR 同音错词。",
            "离线确定性降级引擎列为 v2.0 上线必过准出项，确保无外网 Key 场景 100% 可用。",
            "保持 Text-to-SQL 严格只读 SELECT 白名单机制，禁止一切 DDL/DML 语句。",
        ]
        m1_risks = [
            "多人同时发言时 Speaker Diarization 可能出现串人误差，需补充声纹平滑策略。",
            "客户内网 POC 演示环境无外网访问权限，需重点验证离线 RAG 与离线纪要生成效果。",
        ]
        m1_md_v1 = (
            "# MeetingMind v2.0 产品迭代周会纪要\n\n"
            "## 执行摘要\n"
            "本次周会对齐了华信金融 POC 验证前的各模块进展：语音转写延迟已低于 400ms，Hybrid RAG 五类知识召回率达 92%，"
            "后端 15 张表与只读 SQL Agent 已定稿，前端核心工作台功能就绪。\n\n"
            "## 关键决议\n"
            "1. 将术语表纠偏接入纪要 Agent 流水线第二步。\n"
            "2. 离线确定性降级引擎列为上线必过准出项。\n"
        )
        m1_md_v2 = (
            "# MeetingMind v2.0 产品迭代周会纪要（终版）\n\n"
            "## 执行摘要\n"
            "本次周会全面复盘了 MeetingMind v2.0 面向华信金融私有化 POC 的研发进展：ASR 实时推流延迟压缩至 400ms 内，"
            "Hybrid RAG 混合检索召回率达 92%，15 张核心表与只读 SQL Agent 已定稿，服务端口升级为 18080/15173，"
            "团队明确了周五前完成离线降级回归压测与端到端验收的里程碑。\n\n"
            "## 核心议题\n"
            "### 一、语音转写与实时推流进展\n"
            "- Whisper 与本地 VAD 能量切分均已打通，支持 WAV 音频解析。\n"
            "- WebSocket 实时字幕推流延迟控制在 400ms 以内，优于 800ms 的 SLA 指标。\n\n"
            "### 二、知识库 Hybrid RAG 与后端数据底座\n"
            "- BM25 + TF-IDF 混合检索覆盖 5 大知识源，召回准确率达 92%。\n"
            "- FastAPI + SQLite 15 张表定稿，Text-to-SQL 已启用严格只读 SELECT 安全校验。\n\n"
            "### 三、华信金融 POC 交付准出标准（v2 补充）\n"
            "- 全链路须支持无外网 LLM Key 的纯本地离线流畅运行，确保客户内网环境零报错。\n\n"
            "## 关键决议\n"
            "1. 将术语表纠偏正式接入纪要 Agent 流水线第二步，自动纠正 ASR 同音错词。\n"
            "2. 离线确定性降级引擎列为 v2.0 上线必过准出项，确保无外网 Key 场景 100% 可用。\n"
            "3. 保持 Text-to-SQL 严格只读 SELECT 白名单机制，禁止一切 DDL/DML 语句。\n\n"
            "## 风险与阻塞\n"
            "- 多人同时发言时 Speaker Diarization 可能出现串人误差，需补充声纹平滑策略。\n"
            "- 客户内网 POC 演示环境无外网访问权限，需重点验证离线 RAG 与离线纪要生成效果。\n"
        )
        min1 = MinutesDocument(
            meeting_id=m1.id,
            title="MeetingMind v2.0 产品迭代周会纪要（终版）",
            current_version=2,
            summary="本次周会全面复盘了 MeetingMind v2.0 面向华信金融私有化 POC 的研发进展：ASR 推流延迟低于 400ms，Hybrid RAG 召回率达 92%，服务升级至 18080/15173 端口，团队确认周五前完成离线降级回归与全链路 UI 验收。",
            sections_json=json.dumps(m1_sections_v2, ensure_ascii=False),
            decisions_json=json.dumps(m1_decisions, ensure_ascii=False),
            risks_json=json.dumps(m1_risks, ensure_ascii=False),
            markdown_content=m1_md_v2,
            translated_markdown=(
                "# MeetingMind v2.0 Product Iteration Weekly Minutes (Final)\n\n"
                "## Executive Summary\n"
                "This weekly meeting reviewed R&D readiness for the Huaxin Finance private POC. Live WebSocket ASR latency is under 400ms, "
                "Hybrid RAG achieved 92% recall across 5 knowledge sources, ports migrated to 18080/15173, and the frontend workbench is ready for end-to-end verification before Friday.\n"
            ),
            status="published",
            created_at=now - timedelta(hours=22),
            updated_at=now - timedelta(hours=20),
        )
        db.add(min1)
        db.flush()

        db.add_all(
            [
                MinutesVersion(
                    minutes_id=min1.id,
                    meeting_id=m1.id,
                    version_number=1,
                    title="MeetingMind v2.0 产品迭代周会纪要",
                    summary="本次周会对齐了华信金融 POC 验证前的各模块进展：语音转写延迟低于 400ms，Hybrid RAG 五类知识召回率达 92%。",
                    sections_json=json.dumps(m1_sections_v1, ensure_ascii=False),
                    decisions_json=json.dumps(m1_decisions[:2], ensure_ascii=False),
                    risks_json=json.dumps(m1_risks[:1], ensure_ascii=False),
                    markdown_content=m1_md_v1,
                    change_note="AI 纪要 Agent 首次自动生成",
                    created_by="agent",
                    created_at=now - timedelta(hours=22),
                ),
                MinutesVersion(
                    minutes_id=min1.id,
                    meeting_id=m1.id,
                    version_number=2,
                    title=min1.title,
                    summary=min1.summary,
                    sections_json=min1.sections_json,
                    decisions_json=min1.decisions_json,
                    risks_json=min1.risks_json,
                    markdown_content=min1.markdown_content,
                    change_note="林致远审阅补充华信金融 POC 交付准出标准与端口规范",
                    created_by="林致远",
                    created_at=now - timedelta(hours=20),
                ),
            ]
        )

        db.add_all(
            [
                ActionItem(
                    meeting_id=m1.id,
                    minutes_id=min1.id,
                    title="完成离线确定性降级引擎回归压测并接入术语纠偏流水线",
                    description="确保无外网 LLM API Key 时纪要生成、待办抽取和流式问答全链路稳定。",
                    assignee_name="陈思琪",
                    assignee_id=p_chen.id,
                    due_date=(now + timedelta(days=3)).strftime("%Y-%m-%d"),
                    priority="urgent",
                    status="confirmed",
                    source_timestamp=175.0,
                ),
                ActionItem(
                    meeting_id=m1.id,
                    minutes_id=min1.id,
                    title="提交多人重叠发言场景下的 Speaker Diarization 声纹平滑方案",
                    description="针对交叉发言导致的说话人串人问题提供窗口平滑与置信度阈值优化。",
                    assignee_name="王昊然",
                    assignee_id=p_wang.id,
                    due_date=(now + timedelta(days=1)).strftime("%Y-%m-%d"),
                    priority="high",
                    status="in_progress",
                    source_timestamp=45.0,
                ),
                ActionItem(
                    meeting_id=m1.id,
                    minutes_id=min1.id,
                    title="完成全套后台管理 API 与 18080 端口动态配置联调",
                    description="保障组织/会议室/参会人/会议/纪要/待办 CRUD 与数据分析接口稳定运行。",
                    assignee_name="周明轩",
                    assignee_id=p_zhou.id,
                    due_date=(now + timedelta(days=2)).strftime("%Y-%m-%d"),
                    priority="high",
                    status="completed",
                    source_timestamp=125.0,
                ),
                ActionItem(
                    meeting_id=m1.id,
                    minutes_id=min1.id,
                    title="完成工作台大屏同传与后台管理端到端 UI 联调验收",
                    description="验证双语大屏模式、版本 Diff、SSE 问答抽屉在 1440x900 桌面端无布局溢出。",
                    assignee_name="赵婉清",
                    assignee_id=p_zhao.id,
                    due_date=(now + timedelta(days=3)).strftime("%Y-%m-%d"),
                    priority="medium",
                    status="pending_confirm",
                    source_timestamp=186.0,
                ),
            ]
        )

        db.add(
            AgentRunLog(
                meeting_id=m1.id,
                task_type="generate_minutes",
                status="completed",
                input_summary="会议 #1（6条转写片段，模板：产品迭代周会标准模板）",
                output_summary="已生成结构化纪要 v1，纠正 7 处专业术语并抽取 4 条行动项",
                tool_traces_json=json.dumps(
                    [
                        {"tool": "organize_transcript", "status": "ok", "duration_ms": 42, "detail": "清理口语填充词并规范标点（6条）"},
                        {"tool": "correct_terminology", "status": "ok", "duration_ms": 28, "detail": "命中并修正 7 处专业术语别名"},
                        {"tool": "retrieve_knowledge", "status": "ok", "duration_ms": 35, "detail": "检索命中 PRD、RAG 设计文档及历史安全评审纪要等 5 条高相关上下文"},
                        {"tool": "generate_minutes", "status": "ok", "duration_ms": 118, "detail": "生成摘要、3大章节、3项决议与2项风险并写入 MinutesVersion v1"},
                        {"tool": "extract_action_items", "status": "ok", "duration_ms": 31, "detail": "抽取 4 条带负责人与截止时间的待办事项"},
                    ],
                    ensure_ascii=False,
                ),
                created_at=now - timedelta(hours=22),
            )
        )

        db.add(
            EmailDraft(
                meeting_id=m1.id,
                subject="【会议纪要】MeetingMind v2.0 产品迭代周会决议与本周行动项",
                recipients="zhiyuan.lin@nebula-ai.cn, siqi.chen@nebula-ai.cn, haoran.wang@nebula-ai.cn, wanqing.zhao@nebula-ai.cn, mingxuan.zhou@nebula-ai.cn",
                body_markdown=(
                    "各位同事好：\n\n"
                    "现同步《MeetingMind v2.0 产品迭代周会》纪要及本周行动项，请查收并确认：\n\n"
                    "### 核心结论\n"
                    "1. 术语表纠偏正式接入纪要 Agent 流水线第二步。\n"
                    "2. 离线确定性降级引擎作为上线必过准出项。\n"
                    "3. 保持 Text-to-SQL 严格只读 SELECT 白名单策略。\n\n"
                    "### 行动项跟踪\n"
                    "- **陈思琪**：周五前完成离线降级回归压测（紧急）\n"
                    "- **王昊然**：周三前提交多人重叠说话声纹平滑方案（高优）\n"
                    "- **周明轩**：周四前完成后台管理与动态设置联调（已完成）\n"
                    "- **赵婉清**：周五前完成端到端 UI 验收（待确认）\n\n"
                    "祝工作顺利！\nMeetingMind AI 会议助手"
                ),
                language="zh",
                status="ready",
                created_at=now - timedelta(hours=19),
            )
        )
    else:
        _attach_demo_audio_if_missing(m1, wav_weekly_path, wav_weekly_dur)

    # === Meeting 2: 高校 AI 系统架构课堂 (zh->en, completed, WITH playable WAV) ===
    m2_title = "《AI 系统架构》第6讲：KV Cache、FlashAttention 与 Hybrid RAG 实战"
    m2 = db.query(Meeting).filter(Meeting.title == m2_title).first()
    if m2 is None:
        m2 = Meeting(
            title=m2_title,
            scene_type="classroom",
            status="completed",
            language="zh",
            target_language="en",
            organization_id=org_edu.id,
            room_id=room_c.id,
            template_id=tpl_classroom.id,
            host_id=p_prof.id,
            audio_file_path=wav_classroom_path,
            audio_duration_sec=wav_classroom_dur,
            scheduled_start=now - timedelta(days=2, hours=2),
            created_at=now - timedelta(days=2, hours=3),
            updated_at=now - timedelta(days=2),
        )
        db.add(m2)
        db.flush()
        added += 1

        db.add_all(
            [
                MeetingParticipant(meeting_id=m2.id, participant_id=p_prof.id, attendance_role="host"),
                MeetingParticipant(meeting_id=m2.id, participant_id=p_student.id, attendance_role="attendee"),
                MeetingParticipant(meeting_id=m2.id, participant_id=p_chen.id, attendance_role="guest"),
            ]
        )

        db.add_all(
            [
                TranscriptSegment(
                    meeting_id=m2.id,
                    seq_no=1,
                    speaker_name="沈景行教授",
                    participant_id=p_prof.id,
                    start_time=0.0,
                    end_time=42.0,
                    text="同学们好，今天第6讲我们重点剖析大模型推理系统中的显存墙瓶颈。首先是凯维缓存机制，在 Decode 阶段每生成一个 token 都要读取历史注意力键值，因此它是典型的内存带宽受限过程。",
                    cleaned_text="同学们好，今天第6讲重点剖析大模型推理系统中的显存墙瓶颈。首先是 KV Cache 机制，在 Decode 阶段每生成一个 token 都需读取历史注意力键值，因此属于典型的内存带宽受限过程。",
                    translated_text="Hello class. In Lecture 6 we examine the memory-wall bottleneck in LLM inference. First, with KV Cache, generating each token in the Decode phase reads historical key-value tensors, making it memory-bandwidth bound.",
                    language="zh",
                    confidence=0.97,
                    source="audio",
                ),
                TranscriptSegment(
                    meeting_id=m2.id,
                    seq_no=2,
                    speaker_name="沈景行教授",
                    participant_id=p_prof.id,
                    start_time=43.0,
                    end_time=86.5,
                    text="为了解决标准自注意力在长序列下的二次显存膨胀问题，弗莱什注意力算法通过将 Q K V 分块加载到高速 SRAM 中做融合计算，避免了把巨大的注意力矩阵写回 HBM，实现了零精度损失的加速。",
                    cleaned_text="为解决标准自注意力在长序列下的二次显存膨胀问题，FlashAttention 算法通过将 Q、K、V 分块加载至高速 SRAM 进行融合计算，避免将完整注意力矩阵写回 HBM，实现无精度损失的显著加速。",
                    translated_text="To address quadratic memory growth of standard self-attention on long sequences, FlashAttention tiles Q, K, and V into fast on-chip SRAM for fused computation, avoiding HBM materialization of the full attention matrix with exact numerical equivalence.",
                    language="zh",
                    confidence=0.96,
                    source="audio",
                ),
                TranscriptSegment(
                    meeting_id=m2.id,
                    seq_no=3,
                    speaker_name="陈思琪",
                    participant_id=p_chen.id,
                    start_time=87.0,
                    end_time=118.0,
                    text="我补充一个工业界视角：在微LLM推理引擎中，PagedAttention 像操作系统虚拟内存分页一样管理 KV Cache，把显存碎片率从 60% 降到 4% 以下，吞吐能提升 2 到 4 倍。",
                    cleaned_text="补充一个工业界视角：在 vLLM 推理引擎中，PagedAttention 借鉴操作系统虚拟内存分页管理 KV Cache，可将显存碎片率从 60% 降至 4% 以下，系统吞吐提升 2 至 4 倍。",
                    translated_text="Adding an industry perspective: in the vLLM inference engine, PagedAttention manages KV Cache like OS virtual memory paging, cutting memory fragmentation from 60% to under 4% and boosting throughput by 2x to 4x.",
                    language="zh",
                    confidence=0.97,
                    source="audio",
                ),
                TranscriptSegment(
                    meeting_id=m2.id,
                    seq_no=4,
                    speaker_name="陆嘉禾",
                    participant_id=p_student.id,
                    start_time=119.0,
                    end_time=152.0,
                    text="沈老师，我们在做企业知识问答实验时发现纯向量检索对型号编号和英文缩写经常召回不准，是不是结合BM二五做海布瑞德RAG会更稳？",
                    cleaned_text="沈老师，我们在企业知识问答实验中发现纯向量检索对型号编号与英文缩写召回率偏低，结合 BM25 构建 Hybrid RAG 是否更稳健？",
                    translated_text="Professor Shen, in our enterprise Q&A experiments, pure dense vector search often misses model numbers and English acronyms. Would combining BM25 into Hybrid RAG be more robust?",
                    language="zh",
                    confidence=0.95,
                    source="realtime",
                ),
                TranscriptSegment(
                    meeting_id=m2.id,
                    seq_no=5,
                    speaker_name="沈景行教授",
                    participant_id=p_prof.id,
                    start_time=153.0,
                    end_time=198.0,
                    text="非常好的问题！结论是肯定的：BM25 擅长精确字面与专有名词匹配，向量擅长跨语种语义泛化，二者加权融合是工业界最佳实践。课后请陆嘉禾同学整理好评测脚本，全体同学本周五前提交不同切片重叠率对召回影响的实验报告。",
                    cleaned_text="非常好的问题！结论是肯定的：BM25 擅长精确字面与专有名词匹配，向量检索擅长跨语种语义泛化，二者融合是工业界最佳实践。课后请陆嘉禾整理评测脚本，全体同学于本周五前提交不同切片重叠率对召回率影响的实验报告。",
                    translated_text="Excellent question! Yes: BM25 excels at exact lexical and terminology matching while dense vectors capture cross-lingual semantics; combining both is industry best practice. After class, Jiahe will prepare the evaluation script, and all students must submit the chunk-overlap recall experiment report by Friday.",
                    language="zh",
                    confidence=0.98,
                    source="audio",
                ),
                TranscriptSegment(
                    meeting_id=m2.id,
                    seq_no=6,
                    speaker_name="陆嘉禾",
                    participant_id=p_student.id,
                    start_time=199.0,
                    end_time=222.0,
                    text="收到沈老师！我今晚就会把标准中英文测试集和 BM25 融合打分脚本推送到课程仓库，并提醒同学们注意防止切片过短导致上下文断裂的风险。",
                    cleaned_text="收到沈老师！我今晚会将标准中英文评测集与 BM25 融合打分脚本推送至课程仓库，并提醒同学们注意切片过短引发的上下文断裂风险。",
                    translated_text="Got it, Professor Shen! Tonight I will push the standard bilingual evaluation set and BM25 hybrid scoring script to the course repository and remind students about context fragmentation risks from overly short chunks.",
                    language="zh",
                    confidence=0.96,
                    source="realtime",
                ),
            ]
        )

        m2_sections = [
            {
                "title": "一、大模型推理性能瓶颈与 KV Cache",
                "bullets": [
                    "Prefill 阶段为计算受限（Compute-bound），Decode 阶段因频繁访存历史 KV 张量成为显存带宽受限。",
                    "vLLM 采用 PagedAttention 分页机制管理 KV Cache，可将显存碎片率降至 4% 以下。",
                ],
            },
            {
                "title": "二、FlashAttention IO 感知优化",
                "bullets": [
                    "利用 GPU 片上 SRAM 分块计算注意力，消除 O(N^2) 中间矩阵写回 HBM 的瓶颈，精度零损失。",
                ],
            },
            {
                "title": "三、课堂问答：为何工业界首选 Hybrid RAG",
                "bullets": [
                    "纯向量检索对专有名词与编号敏感度不足，融合 BM25 稀疏检索可显著提升召回稳定性。",
                ],
            },
        ]
        m2_md_v1 = (
            "# 《AI 系统架构》第6讲课堂笔记（初版）\n\n"
            "## 摘要\n"
            "本节课深入讲解了 KV Cache、FlashAttention 与 Hybrid RAG 在企业级系统中的工程实践。\n"
        )
        m2_md_v2 = (
            "# 《AI 系统架构》第6讲课堂笔记（助教校对版）\n\n"
            "## 课程摘要\n"
            "沈景行教授与嘉宾陈思琪共同剖析了大模型推理的显存墙瓶颈（KV Cache、vLLM PagedAttention 与 FlashAttention 原理），"
            "并结合陆嘉禾的课堂提问阐明了 BM25 + 向量混合检索（Hybrid RAG）在工业知识问答中的优势。\n\n"
            "## 核心知识框架\n"
            "### 一、大模型推理性能瓶颈与 KV Cache\n"
            "- Prefill 为计算受限，Decode 为显存带宽受限；vLLM PagedAttention 显著降低显存碎片率。\n\n"
            "### 二、FlashAttention IO 感知优化\n"
            "- 通过片上 SRAM Tiling 融合计算，减少 HBM 访存开销，零精度损失。\n\n"
            "### 三、课堂问答：Hybrid RAG 优势\n"
            "- BM25 保障专有名词/编号精确命中，语义向量保障泛化召回。\n\n"
            "## 课后实验任务\n"
            "- 助教陆嘉禾整理实验评测脚本；全体同学本周五 23:59 前提交切片重叠率对比报告。\n"
        )
        min2 = MinutesDocument(
            meeting_id=m2.id,
            title="《AI 系统架构》第6讲课堂笔记（助教校对版）",
            current_version=2,
            summary="沈景行教授讲解了 KV Cache 显存瓶颈、FlashAttention 分块加速原理、vLLM PagedAttention 与 Hybrid RAG 混合检索实践，并布置了切片重叠率评测实验。",
            sections_json=json.dumps(m2_sections, ensure_ascii=False),
            decisions_json=json.dumps(["课程实验统一采用 Hybrid RAG（BM25 + 语义向量）作为基线架构。"], ensure_ascii=False),
            risks_json=json.dumps(["纯向量检索对型号编号与专业缩写容易漏召回；切片过短易引发上下文断裂。"], ensure_ascii=False),
            markdown_content=m2_md_v2,
            translated_markdown=(
                "# AI Systems Architecture Lecture 6 Notes\n\n"
                "## Summary\n"
                "Prof. Shen and guest speaker Siqi Chen analyzed LLM inference memory bottlenecks (KV Cache, vLLM PagedAttention, FlashAttention) and why Hybrid RAG (BM25 + semantic vectors) outperforms dense-only search on technical acronyms.\n"
            ),
            status="reviewed",
            created_at=now - timedelta(days=2),
            updated_at=now - timedelta(days=1, hours=20),
        )
        db.add(min2)
        db.flush()

        db.add_all(
            [
                MinutesVersion(
                    minutes_id=min2.id,
                    meeting_id=m2.id,
                    version_number=1,
                    title="《AI 系统架构》第6讲课堂笔记（初版）",
                    summary="本节课讲解了 KV Cache、FlashAttention 与 Hybrid RAG 核心概念。",
                    sections_json=json.dumps(m2_sections[:2], ensure_ascii=False),
                    decisions_json=json.dumps([], ensure_ascii=False),
                    risks_json=json.dumps([], ensure_ascii=False),
                    markdown_content=m2_md_v1,
                    change_note="课堂结束后 Agent 自动生成初始讲义",
                    created_by="agent",
                    created_at=now - timedelta(days=2),
                ),
                MinutesVersion(
                    minutes_id=min2.id,
                    meeting_id=m2.id,
                    version_number=2,
                    title=min2.title,
                    summary=min2.summary,
                    sections_json=min2.sections_json,
                    decisions_json=min2.decisions_json,
                    risks_json=min2.risks_json,
                    markdown_content=min2.markdown_content,
                    change_note="助教陆嘉禾补充 vLLM 分页要点、课堂问答与实验提交细则",
                    created_by="陆嘉禾",
                    created_at=now - timedelta(days=1, hours=20),
                ),
            ]
        )

        db.add_all(
            [
                ActionItem(
                    meeting_id=m2.id,
                    minutes_id=min2.id,
                    title="发布第6讲 RAG 切片重叠率评测基线脚本",
                    description="提供标准中英文评测集及 BM25/混合检索打分对比脚本。",
                    assignee_name="陆嘉禾",
                    assignee_id=p_student.id,
                    due_date=(now + timedelta(days=1)).strftime("%Y-%m-%d"),
                    priority="high",
                    status="confirmed",
                    source_timestamp=180.0,
                ),
                ActionItem(
                    meeting_id=m2.id,
                    minutes_id=min2.id,
                    title="提交不同 chunk overlap 对 RAG 召回率影响的实验报告",
                    description="对比 overlap=0/50/100 字符在专业术语查询上的 Top-5 召回率。",
                    assignee_name="全体选课同学",
                    due_date=(now + timedelta(days=4)).strftime("%Y-%m-%d"),
                    priority="medium",
                    status="pending_confirm",
                    source_timestamp=190.0,
                ),
            ]
        )
    else:
        _attach_demo_audio_if_missing(m2, wav_classroom_path, wav_classroom_dur)

    # === Meeting 3: 华信金融企业客户访谈 (zh->en, in_progress) ===
    m3_title = "华信金融企业客户访谈：跨国双语投研会议与私有化部署调研"
    m3 = db.query(Meeting).filter(Meeting.title == m3_title).first()
    if m3 is None:
        m3 = Meeting(
            title=m3_title,
            scene_type="interview",
            status="in_progress",
            language="zh",
            target_language="en",
            organization_id=org_hq.id,
            room_id=room_d.id,
            template_id=tpl_interview.id,
            host_id=p_lin.id,
            audio_duration_sec=210.0,
            scheduled_start=now - timedelta(hours=5),
            created_at=now - timedelta(hours=6),
            updated_at=now - timedelta(hours=2),
        )
        db.add(m3)
        db.flush()
        added += 1

        db.add_all(
            [
                MeetingParticipant(meeting_id=m3.id, participant_id=p_lin.id, attendance_role="host"),
                MeetingParticipant(meeting_id=m3.id, participant_id=p_client.id, attendance_role="guest"),
                MeetingParticipant(meeting_id=m3.id, participant_id=p_zhou.id, attendance_role="attendee"),
            ]
        )

        db.add_all(
            [
                TranscriptSegment(
                    meeting_id=m3.id,
                    seq_no=1,
                    speaker_name="林致远",
                    participant_id=p_lin.id,
                    start_time=0.0,
                    end_time=28.0,
                    text="顾总您好，感谢接受我们深度访谈。想重点了解华信金融投研团队目前在中英文双语路演和跨国会议记录上最大的痛点是什么？",
                    cleaned_text="顾总您好，感谢接受深度访谈。想重点了解华信金融投研团队当前在中英文双语路演与跨国会议记录上的核心痛点。",
                    translated_text="Hello Mr. Gu, thank you for joining this interview. Could you share the biggest pain points your research team faces in bilingual roadshows and cross-border meetings?",
                    language="zh",
                    confidence=0.97,
                    source="realtime",
                ),
                TranscriptSegment(
                    meeting_id=m3.id,
                    seq_no=2,
                    speaker_name="顾承泽",
                    participant_id=p_client.id,
                    start_time=29.0,
                    end_time=78.5,
                    text="我们每周有60多场跨国投研会，两个痛点最突出：一是中英文混说和金融科技缩写经常识别错，分析师事后复听整理要花三个小时；二是合规红线非常严，音频和纪要绝对不能上传公有云，必须全量昂普莱米斯留在我们内网数据库。",
                    cleaned_text="我们每周有 60 余场跨国投研会议，两大痛点最突出：第一，中英文混说及金融科技缩写识别错误率高，分析师事后整理需耗时 3 小时；第二，金融合规要求极严，音频与纪要严禁上传公有云，必须全量 On-Premise 留存内网数据库。",
                    translated_text="We hold over 60 cross-border research meetings weekly with two major pain points: first, mixed Chinese-English speech and fintech acronyms have high error rates, costing analysts 3 hours per meeting; second, strict compliance mandates that audio and minutes stay entirely On-Premise and never go to public cloud.",
                    language="zh",
                    confidence=0.96,
                    source="realtime",
                ),
                TranscriptSegment(
                    meeting_id=m3.id,
                    seq_no=3,
                    speaker_name="周明轩",
                    participant_id=p_zhou.id,
                    start_time=79.5,
                    end_time=118.0,
                    text="顾总放心，米廷曼德支持纯内网私有化部署，数据落本地西口莱特或贵司内网库，满足索克二和奥迪特轨迹审计要求；术语表支持贵司自定义上传，结合历史投研纪要做海布瑞德RAG检索。",
                    cleaned_text="顾总放心，MeetingMind 支持纯内网私有化部署，数据存储于本地 SQLite 或贵司内网数据库，满足 SOC 2 与 Audit Trail 审计要求；术语表支持自定义维护并结合历史投研纪要开展 Hybrid RAG 检索。",
                    translated_text="Rest assured, Mr. Gu. MeetingMind supports fully on-premise deployment storing data in local SQLite or your intranet database, complying with SOC 2 and Audit Trail requirements, with custom glossaries and Hybrid RAG over historical research minutes.",
                    language="zh",
                    confidence=0.97,
                    source="realtime",
                ),
                TranscriptSegment(
                    meeting_id=m3.id,
                    seq_no=4,
                    speaker_name="顾承泽",
                    participant_id=p_client.id,
                    start_time=119.0,
                    end_time=152.0,
                    text="合规审计方面我们还特别看重会后问答会不会误改数据库，另外现场路演时希望能直接把双语字幕投到会议室大屏上给海外投资人看。",
                    cleaned_text="合规审计方面我们还非常看重会后问答是否会误改数据库，另外现场路演时希望可直接将双语字幕投屏至会议室大屏供海外投资人实时观看。",
                    translated_text="For compliance auditing, we also care deeply that post-meeting Q&A can never mutate the database, and during live roadshows we want to project bilingual captions onto the meeting room screen for overseas investors.",
                    language="zh",
                    confidence=0.96,
                    source="realtime",
                ),
                TranscriptSegment(
                    meeting_id=m3.id,
                    seq_no=5,
                    speaker_name="周明轩",
                    participant_id=p_zhou.id,
                    start_time=153.0,
                    end_time=181.0,
                    text="完全满足！我们的文生SQL沙箱强制只读 SELECT 白名单并启用 SQLite query_only 模式，任何写语句直接拦截；工作台也已内置深色剧场风同传大屏字幕模式。",
                    cleaned_text="完全满足！我们的 Text-to-SQL 沙箱强制只读 SELECT 白名单并启用 SQLite query_only 模式，任何写入语句直接拦截；工作台亦内置深色剧场风同传大屏字幕模式。",
                    translated_text="Fully covered! Our Text-to-SQL sandbox enforces a strict read-only SELECT allowlist with SQLite query_only mode to block any writes, and the workbench includes a dark theater-style live bilingual caption screen.",
                    language="zh",
                    confidence=0.98,
                    source="realtime",
                ),
                TranscriptSegment(
                    meeting_id=m3.id,
                    seq_no=6,
                    speaker_name="顾承泽",
                    participant_id=p_client.id,
                    start_time=182.0,
                    end_time=210.0,
                    text="这非常契合我们的诉求！我们决定下周一正式启动为期两周的皮欧西试点，请林总本周内把私有化部署架构清单和双语演示环境发给我们安全团队评估。",
                    cleaned_text="这非常契合我们的诉求！决定下周一正式启动为期两周的 POC 试点，请林致远本周内将私有化部署架构清单与双语演示环境发送给华信安全团队评估。",
                    translated_text="That fits our needs very well! We decide to kick off a two-week POC pilot next Monday. Please send the on-premise deployment architecture checklist and bilingual demo package to our security team this week.",
                    language="zh",
                    confidence=0.98,
                    source="realtime",
                ),
            ]
        )

        m3_sections = [
            {
                "title": "一、客户场景与核心痛点",
                "bullets": [
                    "华信金融每周 60+ 场中英双语投研会，人工整理耗时约 3 小时/场。",
                    "中英混说与金融科技专业缩写易被通用 ASR 误识别。",
                ],
            },
            {
                "title": "二、合规要求与私有化部署方案",
                "bullets": [
                    "严格禁止会议音频与纪要外流至公有云，须全量 On-Premise 落库并满足 SOC 2 / Audit Trail 规范。",
                    "只读 SQL 沙箱与剧场风同传大屏字幕模式获得客户高度认可。",
                ],
            },
        ]
        m3_md_v1 = (
            "# 华信金融企业客户访谈纪要（初稿）\n\n"
            "## 摘要\n"
            "访谈确认了华信金融在双语投研会议上的高耗时与合规痛点，客户同意下周一启动两周 POC 试点。\n"
        )
        m3_md_v2 = (
            "# 华信金融企业客户访谈洞察纪要\n\n"
            "## 执行摘要\n"
            "本次深度访谈明确了华信金融每周 60+ 场双语投研会议的提效与合规诉求。客户高度认可 MeetingMind 私有化本地落库、只读 SQL 审计安全、大屏双语字幕与一键双语邮件草稿能力，决定下周一启动两周 POC 试点。\n\n"
            "## 核心痛点\n"
            "- 中英文混说及金融科技缩写转写准确率低，人工复听整理耗时 3 小时/场。\n"
            "- 合规红线严格，严禁音频与纪要上传公有云。\n\n"
            "## 关键决议\n"
            "1. 下周一正式启动华信金融两周私有化 POC 试点。\n\n"
            "## 潜在风险\n"
            "- 需提前通过华信金融安全团队的离线部署与数据隔离审计。\n"
        )
        min3 = MinutesDocument(
            meeting_id=m3.id,
            title="华信金融企业客户访谈洞察纪要",
            current_version=2,
            summary="确认华信金融双语投研提效与内网合规诉求，客户认可只读 SQL 沙箱与同传大屏，决定下周一启动两周私有化 POC 试点。",
            sections_json=json.dumps(m3_sections, ensure_ascii=False),
            decisions_json=json.dumps(["下周一正式启动华信金融两周私有化 POC 试点。"], ensure_ascii=False),
            risks_json=json.dumps(["须在本周内通过客户安全团队的内网数据合规评估。"], ensure_ascii=False),
            markdown_content=m3_md_v2,
            translated_markdown=(
                "# Huaxin Finance Customer Interview Insights\n\n"
                "## Summary\n"
                "Confirmed Huaxin Finance's pain points across 60+ weekly bilingual research meetings and strict on-premise compliance. Client decided to launch a two-week POC pilot next Monday.\n"
            ),
            status="draft",
            created_at=now - timedelta(hours=3),
            updated_at=now - timedelta(hours=2),
        )
        db.add(min3)
        db.flush()

        db.add_all(
            [
                MinutesVersion(
                    minutes_id=min3.id,
                    meeting_id=m3.id,
                    version_number=1,
                    title="华信金融企业客户访谈纪要（初稿）",
                    summary="访谈确认客户双语投研痛点与 POC 意向。",
                    sections_json=json.dumps(m3_sections[:1], ensure_ascii=False),
                    decisions_json=json.dumps([], ensure_ascii=False),
                    risks_json=json.dumps([], ensure_ascii=False),
                    markdown_content=m3_md_v1,
                    change_note="访谈实时转写后自动生成初稿",
                    created_by="agent",
                    created_at=now - timedelta(hours=3),
                ),
                MinutesVersion(
                    minutes_id=min3.id,
                    meeting_id=m3.id,
                    version_number=2,
                    title=min3.title,
                    summary=min3.summary,
                    sections_json=min3.sections_json,
                    decisions_json=min3.decisions_json,
                    risks_json=min3.risks_json,
                    markdown_content=min3.markdown_content,
                    change_note="补充安全合规审计要求、大屏同传诉求与 POC 时间节点",
                    created_by="林致远",
                    created_at=now - timedelta(hours=2),
                ),
            ]
        )

        db.add_all(
            [
                ActionItem(
                    meeting_id=m3.id,
                    minutes_id=min3.id,
                    title="向华信金融安全团队交付私有化部署架构清单与双语演示包",
                    description="包含 SQLite/内网库部署拓扑、只读 SQL 校验说明及双语同传大屏演示脚本。",
                    assignee_name="林致远",
                    assignee_id=p_lin.id,
                    due_date=(now + timedelta(days=2)).strftime("%Y-%m-%d"),
                    priority="urgent",
                    status="pending_confirm",
                    source_timestamp=192.0,
                ),
                ActionItem(
                    meeting_id=m3.id,
                    minutes_id=min3.id,
                    title="准备金融投研专用术语表导入模板供客户 POC 使用",
                    description="预置常见中英文金融与科技缩写映射，提升 POC 首周转写准确度。",
                    assignee_name="周明轩",
                    assignee_id=p_zhou.id,
                    due_date=(now + timedelta(days=3)).strftime("%Y-%m-%d"),
                    priority="medium",
                    status="pending_confirm",
                    source_timestamp=104.0,
                ),
            ]
        )

    # === Meeting 4 (NEW): 国际医学影像大模型跨国研讨会（EN→ZH） (en->zh, completed, WITH playable WAV) ===
    m4_title = "国际医学影像大模型跨国研讨会（EN→ZH）"
    m4 = db.query(Meeting).filter(Meeting.title == m4_title).first()
    if m4 is None:
        m4 = Meeting(
            title=m4_title,
            scene_type="classroom",
            status="completed",
            language="en",
            target_language="zh",
            organization_id=org_med.id,
            room_id=room_e.id,
            template_id=tpl_symposium.id,
            host_id=p_elena.id,
            audio_file_path=wav_medai_path,
            audio_duration_sec=wav_medai_dur,
            scheduled_start=now - timedelta(days=3, hours=1),
            created_at=now - timedelta(days=3, hours=2),
            updated_at=now - timedelta(days=2, hours=18),
        )
        db.add(m4)
        db.flush()
        added += 1

        db.add_all(
            [
                MeetingParticipant(meeting_id=m4.id, participant_id=p_elena.id, attendance_role="host"),
                MeetingParticipant(meeting_id=m4.id, participant_id=p_marcus.id, attendance_role="speaker"),
                MeetingParticipant(meeting_id=m4.id, participant_id=p_prof.id, attendance_role="speaker"),
                MeetingParticipant(meeting_id=m4.id, participant_id=p_student.id, attendance_role="attendee"),
            ]
        )

        db.add_all(
            [
                TranscriptSegment(
                    meeting_id=m4.id,
                    seq_no=1,
                    speaker_name="Dr. Elena Vance",
                    participant_id=p_elena.id,
                    start_time=0.0,
                    end_time=34.0,
                    text="Good morning everyone across Zurich, Boston, and Beijing. Today we review our multi-center 3d unet foundation model benchmark trained across 48,000 de-identified dicom volumes for pulmonary nodule CT Segmentation.",
                    cleaned_text="Good morning everyone across Zurich, Boston, and Beijing. Today we review our multi-center 3D U-Net foundation model benchmark trained across 48,000 de-identified DICOM volumes for pulmonary nodule CT Segmentation.",
                    translated_text="苏黎世、波士顿和北京的各位专家早上好。今天我们共同评审基于 48,000 例脱敏 DICOM 影像构建的多中心 3D U-Net 肺结节 CT 影像病灶分割基础模型评测基准。",
                    language="en",
                    confidence=0.98,
                    source="audio",
                ),
                TranscriptSegment(
                    meeting_id=m4.id,
                    seq_no=2,
                    speaker_name="Dr. Marcus Chen",
                    participant_id=p_marcus.id,
                    start_time=35.0,
                    end_time=72.5,
                    text="Our external clinical validation across six Asian and European hospitals achieved a macro auc roc of 0.952 and Dice score of 0.904, outperforming single-center baselines by 6.8 percent on low-dose scans.",
                    cleaned_text="Our external clinical validation across six Asian and European hospitals achieved a macro AUC-ROC of 0.952 and Dice score of 0.904, outperforming single-center baselines by 6.8 percent on low-dose scans.",
                    translated_text="我们在六家亚欧合作医院开展的外部临床验证取得了 0.952 的宏平均 AUC-ROC 与 0.904 的 Dice 系数，在低剂量 CT 扫描上较单中心基线高出 6.8 个百分点。",
                    language="en",
                    confidence=0.97,
                    source="audio",
                ),
                TranscriptSegment(
                    meeting_id=m4.id,
                    seq_no=3,
                    speaker_name="Dr. Elena Vance",
                    participant_id=p_elena.id,
                    start_time=73.5,
                    end_time=112.0,
                    text="Crucially, because we use federated learning with differential privacy, zero raw patient scans leave hospital firewalls, ensuring full hipaa and GDPR compliance. One remaining risk is scanner domain shift on older 16-slice CT devices.",
                    cleaned_text="Crucially, because we use Federated Learning with differential privacy, zero raw patient scans leave hospital firewalls, ensuring full HIPAA and GDPR compliance. One remaining risk is scanner domain shift on older 16-slice CT devices.",
                    translated_text="关键在于我们采用结合差分隐私的联邦学习架构，任何原始患者影像均不出医院防火墙，完整满足 HIPAA 与 GDPR 合规要求。当前剩余风险在于老旧 16 排 CT 设备上的域偏移问题。",
                    language="en",
                    confidence=0.97,
                    source="audio",
                ),
                TranscriptSegment(
                    meeting_id=m4.id,
                    seq_no=4,
                    speaker_name="沈景行教授",
                    participant_id=p_prof.id,
                    start_time=113.0,
                    end_time=148.0,
                    text="Thank you Elena and Marcus. From a systems perspective, adding lightweight KV Cache compression and FlashAttention to the radiology report generator cuts inference latency by 47 percent on hospital edge GPUs.",
                    cleaned_text="Thank you Elena and Marcus. From a systems perspective, adding lightweight KV Cache compression and FlashAttention to the radiology report generator cuts inference latency by 47 percent on hospital edge GPUs.",
                    translated_text="感谢 Elena 和 Marcus。从系统架构视角看，在放射科报告生成模块引入轻量 KV Cache 压缩与 FlashAttention 后，医院边缘 GPU 上的推理延迟降低了 47%。",
                    language="en",
                    confidence=0.96,
                    source="audio",
                ),
                TranscriptSegment(
                    meeting_id=m4.id,
                    seq_no=5,
                    speaker_name="Dr. Marcus Chen",
                    participant_id=p_marcus.id,
                    start_time=149.0,
                    end_time=184.0,
                    text="We formally decide to freeze v1.2 weights for the multi-center clinical pilot next month. However, we must add an automated scanner calibration filter to mitigate the 16-slice domain shift risk before regulatory submission.",
                    cleaned_text="We formally decide to freeze v1.2 weights for the multi-center clinical pilot next month. However, we must add an automated scanner calibration filter to mitigate the 16-slice domain shift risk before regulatory submission.",
                    translated_text="我们正式决议冻结 v1.2 模型权重用于下月多中心临床试点。但在提交监管审批前，必须补充自动扫描仪校准过滤器，以缓解 16 排老旧设备的域偏移风险。",
                    language="en",
                    confidence=0.98,
                    source="audio",
                ),
                TranscriptSegment(
                    meeting_id=m4.id,
                    seq_no=6,
                    speaker_name="Dr. Elena Vance",
                    participant_id=p_elena.id,
                    start_time=185.0,
                    end_time=218.0,
                    text="Action items: Marcus will publish the six-hospital calibration audit by next Wednesday; Professor Shen's lab will deliver the FlashAttention edge inference container by Friday; and I will circulate the joint Nature Medicine manuscript draft.",
                    cleaned_text="Action items: Marcus will publish the six-hospital calibration audit by next Wednesday; Professor Shen's lab will deliver the FlashAttention edge inference container by Friday; and I will circulate the joint Nature Medicine manuscript draft.",
                    translated_text="行动项分工如下：Marcus 下周三前发布六院设备校准审计报告；沈教授实验室本周五前交付基于 FlashAttention 的边缘推理容器镜像；我负责向全体合作方分发《Nature Medicine》联合论文初稿。",
                    language="en",
                    confidence=0.98,
                    source="audio",
                ),
            ]
        )

        m4_sections = [
            {
                "title": "1. Multi-Center 3D U-Net Clinical Benchmark",
                "bullets": [
                    "Evaluated across 48,000 de-identified DICOM CT Segmentation scans at 6 Asian and European hospitals.",
                    "Achieved macro AUC-ROC of 0.952 and Dice 0.904 (+6.8% over single-center baselines on low-dose CT).",
                ],
            },
            {
                "title": "2. Federated Learning Compliance & Edge Acceleration",
                "bullets": [
                    "Federated Learning + differential privacy ensures zero raw patient scans leave hospitals (HIPAA / GDPR compliant).",
                    "Adding KV Cache compression and FlashAttention reduced edge GPU radiology report latency by 47%.",
                ],
            },
        ]
        m4_md_v1 = (
            "# International Medical Imaging LLM Symposium (Draft v1)\n\n"
            "## Summary\n"
            "Reviewed multi-center 3D U-Net DICOM benchmark (AUC-ROC 0.952) and Federated Learning HIPAA protocol.\n"
        )
        m4_md_v2 = (
            "# International Medical Imaging LLM Symposium Minutes (EN)\n\n"
            "## Executive Summary\n"
            "Consortium leads from Zurich, Boston, and Beijing validated the v1.2 3D U-Net CT Segmentation benchmark "
            "(macro AUC-ROC 0.952, Dice 0.904 across 6 hospitals) under HIPAA-compliant Federated Learning, and aligned on "
            "FlashAttention edge deployment and 16-slice scanner calibration ahead of next month's clinical pilot.\n\n"
            "## Key Decisions\n"
            "1. Freeze v1.2 weights for next month's six-hospital clinical pilot.\n"
            "2. Integrate FlashAttention + KV Cache compression into the hospital edge inference container.\n\n"
            "## Risks\n"
            "- Domain shift on legacy 16-slice CT scanners requires an automated calibration filter prior to regulatory filing.\n"
        )
        m4_zh_md = (
            "# 国际医学影像大模型跨国研讨会纪要（中文译稿）\n\n"
            "## 执行摘要\n"
            "来自苏黎世、波士顿与北京的联合研究团队完成了基于 48,000 例脱敏 DICOM 影像的 3D U-Net v1.2 多中心临床评审"
            "（六家医院外部验证宏平均 AUC-ROC 达 0.952、Dice 达 0.904）。全流程通过联邦学习与差分隐私满足 HIPAA/GDPR 要求，"
            "并就医院边缘 GPU 的 FlashAttention 推理加速及老旧 16 排 CT 域偏移校准达成一致。\n\n"
            "## 核心决议\n"
            "1. 正式冻结 v1.2 权重，下月启动六院多中心临床试点。\n"
            "2. 将 FlashAttention 与 KV Cache 压缩合入医院边缘推理容器。\n\n"
            "## 风险提示\n"
            "- 老旧 16 排 CT 扫描仪存在域偏移风险，提交监管审批前须上线自动校准过滤器。\n"
        )
        min4 = MinutesDocument(
            meeting_id=m4.id,
            title="International Medical Imaging LLM Symposium Minutes",
            current_version=2,
            summary="Validated v1.2 3D U-Net CT Segmentation benchmark (AUC-ROC 0.952) under HIPAA-compliant Federated Learning, froze pilot weights, and assigned calibration & edge FlashAttention tasks.",
            sections_json=json.dumps(m4_sections, ensure_ascii=False),
            decisions_json=json.dumps(
                [
                    "Freeze v1.2 weights for next month's six-hospital clinical pilot.",
                    "Deploy FlashAttention + KV Cache compression on hospital edge GPUs (-47% latency).",
                ],
                ensure_ascii=False,
            ),
            risks_json=json.dumps(
                ["Legacy 16-slice CT scanner domain shift must be mitigated before regulatory submission."],
                ensure_ascii=False,
            ),
            markdown_content=m4_md_v2,
            translated_markdown=m4_zh_md,
            status="published",
            created_at=now - timedelta(days=3),
            updated_at=now - timedelta(days=2, hours=18),
        )
        db.add(min4)
        db.flush()

        db.add_all(
            [
                MinutesVersion(
                    minutes_id=min4.id,
                    meeting_id=m4.id,
                    version_number=1,
                    title="International Medical Imaging LLM Symposium (Draft)",
                    summary="Initial automated summary of 3D U-Net multi-center benchmark.",
                    sections_json=json.dumps(m4_sections[:1], ensure_ascii=False),
                    decisions_json=json.dumps([], ensure_ascii=False),
                    risks_json=json.dumps([], ensure_ascii=False),
                    markdown_content=m4_md_v1,
                    change_note="AI Agent initial English minutes generation",
                    created_by="agent",
                    created_at=now - timedelta(days=3),
                ),
                MinutesVersion(
                    minutes_id=min4.id,
                    meeting_id=m4.id,
                    version_number=2,
                    title=min4.title,
                    summary=min4.summary,
                    sections_json=min4.sections_json,
                    decisions_json=min4.decisions_json,
                    risks_json=min4.risks_json,
                    markdown_content=min4.markdown_content,
                    change_note="Dr. Elena Vance finalized clinical pilot freeze & edge latency numbers",
                    created_by="Dr. Elena Vance",
                    created_at=now - timedelta(days=2, hours=18),
                ),
            ]
        )

        db.add_all(
            [
                ActionItem(
                    meeting_id=m4.id,
                    minutes_id=min4.id,
                    title="Publish six-hospital 16-slice CT scanner calibration audit report",
                    description="Quantify domain shift across legacy devices and define automated normalization thresholds.",
                    assignee_name="Dr. Marcus Chen",
                    assignee_id=p_marcus.id,
                    due_date=(now + timedelta(days=4)).strftime("%Y-%m-%d"),
                    priority="high",
                    status="confirmed",
                    source_timestamp=190.0,
                ),
                ActionItem(
                    meeting_id=m4.id,
                    minutes_id=min4.id,
                    title="Deliver FlashAttention + KV Cache hospital edge inference container",
                    description="Package reproducible Docker image targeting 47% latency reduction on edge GPUs.",
                    assignee_name="沈景行教授",
                    assignee_id=p_prof.id,
                    due_date=(now + timedelta(days=3)).strftime("%Y-%m-%d"),
                    priority="high",
                    status="in_progress",
                    source_timestamp=198.0,
                ),
                ActionItem(
                    meeting_id=m4.id,
                    minutes_id=min4.id,
                    title="Circulate joint Nature Medicine manuscript draft to all consortium leads",
                    description="Include updated 48,000 DICOM validation tables and HIPAA Federated Learning appendix.",
                    assignee_name="Dr. Elena Vance",
                    assignee_id=p_elena.id,
                    due_date=(now + timedelta(days=5)).strftime("%Y-%m-%d"),
                    priority="medium",
                    status="pending_confirm",
                    source_timestamp=206.0,
                ),
            ]
        )

        db.add(
            AgentRunLog(
                meeting_id=m4.id,
                task_type="translate_and_polish",
                status="completed",
                input_summary="英文跨国医学研讨会（6条英文转写 + 纪要全文 EN→ZH 双向翻译）",
                output_summary="已完成 6 条字幕英译中同传与中文医学纪要润色，保留 DICOM/3D U-Net/AUC-ROC/HIPAA 标准术语",
                tool_traces_json=json.dumps(
                    [
                        {"tool": "correct_terminology", "status": "ok", "duration_ms": 24, "detail": "规范 6 处医学影像专有名词大小写与缩写"},
                        {"tool": "translate_and_polish", "status": "ok", "duration_ms": 94, "detail": "完成 EN→ZH 逐句同传与纪要全文中文润色"},
                    ],
                    ensure_ascii=False,
                ),
                created_at=now - timedelta(days=2, hours=19),
            )
        )

        db.add(
            EmailDraft(
                meeting_id=m4.id,
                subject="[Minutes / 会议纪要] International Medical Imaging LLM Symposium — v1.2 Pilot Freeze",
                recipients="elena.vance@med-ai.org, marcus.chen@med-ai.org, jx.shen@future-lab.edu.cn, jiahe.lu@future-lab.edu.cn",
                body_markdown=(
                    "Dear Consortium Colleagues / 各位联合实验室同仁：\n\n"
                    "Attached are the bilingual minutes from our Medical Imaging LLM Symposium.\n"
                    "- **Decision**: Freeze v1.2 3D U-Net weights (AUC-ROC 0.952) for next month's six-hospital clinical pilot.\n"
                    "- **Next Steps**: Calibration audit (Dr. Marcus Chen), Edge FlashAttention container (Prof. Shen), Manuscript draft (Dr. Elena Vance).\n\n"
                    "Best regards,\nMeetingMind Bilingual Assistant"
                ),
                language="bilingual",
                status="ready",
                created_at=now - timedelta(days=2, hours=17),
            )
        )
    else:
        _attach_demo_audio_if_missing(m4, wav_medai_path, wav_medai_dur)

    # === Meeting 5 (NEW): 高并发分布式网关架构评审会 (meeting, completed, zh->en) ===
    m5_title = "高并发分布式网关架构评审会"
    m5 = db.query(Meeting).filter(Meeting.title == m5_title).first()
    if m5 is None:
        m5 = Meeting(
            title=m5_title,
            scene_type="meeting",
            status="completed",
            language="zh",
            target_language="en",
            organization_id=org_cloud.id,
            room_id=room_f.id,
            template_id=tpl_review.id,
            host_id=p_sun.id,
            audio_duration_sec=245.0,
            scheduled_start=now - timedelta(days=1, hours=8),
            created_at=now - timedelta(days=1, hours=9),
            updated_at=now - timedelta(days=1, hours=5),
        )
        db.add(m5)
        db.flush()
        added += 1

        db.add_all(
            [
                MeetingParticipant(meeting_id=m5.id, participant_id=p_sun.id, attendance_role="host"),
                MeetingParticipant(meeting_id=m5.id, participant_id=p_zhou.id, attendance_role="speaker"),
                MeetingParticipant(meeting_id=m5.id, participant_id=p_chen.id, attendance_role="speaker"),
                MeetingParticipant(meeting_id=m5.id, participant_id=p_lin.id, attendance_role="attendee"),
            ]
        )

        db.add_all(
            [
                TranscriptSegment(
                    meeting_id=m5.id,
                    seq_no=1,
                    speaker_name="孙毅凡",
                    participant_id=p_sun.id,
                    start_time=0.0,
                    end_time=38.0,
                    text="各位好，今天评审 RFC-2026-04 下一代分布式网关架构。核心目标是单集群扛住 25 万 QPS 峰值，P99 转发延迟不超过 12 毫秒，全年爱思L A达到四个九。",
                    cleaned_text="各位好，今天评审 RFC-2026-04 下一代分布式网关架构。核心目标是单集群支撑 250,000 QPS 峰值，P99 转发延迟 <= 12ms，全年 SLA 达到 99.99%。",
                    translated_text="Hello everyone, today we review RFC-2026-04 for our next-generation distributed API gateway targeting 250,000 peak QPS per cluster, P99 forwarding latency under 12ms, and 99.99% annual SLA.",
                    language="zh",
                    confidence=0.98,
                    source="audio",
                ),
                TranscriptSegment(
                    meeting_id=m5.id,
                    seq_no=2,
                    speaker_name="孙毅凡",
                    participant_id=p_sun.id,
                    start_time=39.0,
                    end_time=82.0,
                    text="数据面我们选型恩沃伊代理并开启全链路 HTTP/2 吉RPC 透传，控制面跑在库伯内蒂斯三可用区集群上，借助动态 xDS 下发路由规则，避免重载连接断流。",
                    cleaned_text="数据面选型 Envoy 代理并开启全链路 HTTP/2 gRPC 透传，控制面部署于 Kubernetes 三可用区集群，通过动态 xDS 下发路由规则避免重载断流。",
                    translated_text="For the data plane we select Envoy with end-to-end HTTP/2 gRPC passthrough, while the control plane runs on a three-AZ Kubernetes cluster pushing dynamic xDS routes without connection drops.",
                    language="zh",
                    confidence=0.97,
                    source="audio",
                ),
                TranscriptSegment(
                    meeting_id=m5.id,
                    seq_no=3,
                    speaker_name="周明轩",
                    participant_id=p_zhou.id,
                    start_time=83.0,
                    end_time=122.0,
                    text="我提一个关键风险点：上次双活容灾压测里，长连接吉RPC在后端 Pod 滚动升级时出现过流量倾斜，导致单节点 CPU 飙到 95%。必须配上赛科特熔断和客户端连接最大存活时间抖动。",
                    cleaned_text="提出一个关键风险点：上次双活容灾压测中，长连接 gRPC 在后端 Pod 滚动升级时曾发生流量倾斜导致单节点 CPU 飙升至 95%。必须配置 Circuit Breaker 熔断与连接最大存活时间随机抖动。",
                    translated_text="One key risk: during the last active-active DR drill, long-lived gRPC connections caused traffic skew during Pod rolling upgrades, spiking single-node CPU to 95%. We must add Circuit Breaker protection and max-connection-age jitter.",
                    language="zh",
                    confidence=0.97,
                    source="audio",
                ),
                TranscriptSegment(
                    meeting_id=m5.id,
                    seq_no=4,
                    speaker_name="陈思琪",
                    participant_id=p_chen.id,
                    start_time=123.0,
                    end_time=158.0,
                    text="针对大模型爱思爱思E流式问答和韦伯索克特实时同传接口，网关侧还要单独放开长连接空闲超时并禁用响应缓冲，否则前端打字机流会被网关攒包延迟。",
                    cleaned_text="针对大模型 SSE 流式问答与 WebSocket 实时同传接口，网关侧须独立放开长连接空闲超时并禁用响应缓冲，避免前端打字机流出现攒包延迟。",
                    translated_text="For LLM SSE streaming Q&A and WebSocket live captions, the gateway must configure dedicated idle timeouts and disable response buffering so typewriter streaming is never delayed.",
                    language="zh",
                    confidence=0.96,
                    source="audio",
                ),
                TranscriptSegment(
                    meeting_id=m5.id,
                    seq_no=5,
                    speaker_name="林致远",
                    participant_id=p_lin.id,
                    start_time=159.0,
                    end_time=198.0,
                    text="发布策略怎么控风险？我建议严格走卡纳里发布，从 1% 内部流量开始观测 P99 延迟与 5xx 比率，同时爱思阿E团队提前准备好一键切回老网关的回滚演练。",
                    cleaned_text="发布策略如何控险？建议严格执行 Canary Release，从 1% 内部流量起观测 P99 延迟与 5xx 比率，同时 SRE 团队提前验证一键切回旧网关的回滚预案。",
                    translated_text="How do we control rollout risk? I recommend strict Canary Release starting at 1% internal traffic while watching P99 latency and 5xx rates, with SRE pre-testing one-click rollback to the legacy gateway.",
                    language="zh",
                    confidence=0.97,
                    source="audio",
                ),
                TranscriptSegment(
                    meeting_id=m5.id,
                    seq_no=6,
                    speaker_name="孙毅凡",
                    participant_id=p_sun.id,
                    start_time=199.0,
                    end_time=245.0,
                    text="全部采纳！正式评审决议：第一，采用 Envoy + Kubernetes + 自适应熔断方案，补充 gRPC 连接抖动配置；第二，为 SSE 和 WebSocket 建独立零缓冲路由组；第三，本周四由我完成 25 万 QPS 全链路压测报告，周明轩周五前完成零缓冲流式代理联调，SRE 团队下周一开展金丝雀演练。",
                    cleaned_text="全部采纳！正式评审决议：第一，采用 Envoy + Kubernetes + 自适应 Circuit Breaker 方案并补充 gRPC 连接抖动；第二，为 SSE 与 WebSocket 建立独立零缓冲路由组；第三，孙毅凡本周四提交 250k QPS 压测报告，周明轩周五前完成零缓冲流式代理联调，SRE 团队下周一开展 Canary Release 演练。",
                    translated_text="All adopted! Formal review decisions: first, approve Envoy + Kubernetes + adaptive Circuit Breaker with gRPC connection jitter; second, create dedicated zero-buffering routes for SSE and WebSocket; third, Yifan will deliver the 250k QPS load test report by Thursday, Mingxuan will finish zero-buffer streaming proxy integration by Friday, and SRE will run a Canary Release drill next Monday.",
                    language="zh",
                    confidence=0.98,
                    source="audio",
                ),
            ]
        )

        m5_sections = [
            {
                "title": "一、架构目标与核心选型（RFC-2026-04）",
                "bullets": [
                    "单集群 250,000 QPS 峰值吞吐、P99 转发延迟 <= 12ms、99.99% SLA。",
                    "数据面采用 Envoy + HTTP/2 gRPC 透传，控制面运行于三可用区 Kubernetes 集群。",
                ],
            },
            {
                "title": "二、评审意见：长连接与流式接口专项优化",
                "bullets": [
                    "引入 Circuit Breaker 自适应熔断与 gRPC max-connection-age 抖动消除 Pod 升级流量倾斜。",
                    "为 SSE 流式问答与 WebSocket 实时字幕配置独立零缓冲路由组与长空闲超时。",
                ],
            },
            {
                "title": "三、灰度发布与回滚准出检查",
                "bullets": [
                    "严格按 1% -> 10% -> 50% -> 100% Canary Release 阶梯切流，SRE 预演一键回滚。",
                ],
            },
        ]
        m5_md_v1 = (
            "# 高并发分布式网关架构评审纪要（初版）\n\n"
            "## 摘要\n"
            "评审通过 RFC-2026-04 的 Envoy + Kubernetes 250k QPS 网关方案。\n"
        )
        m5_md_v2 = (
            "# 高并发分布式网关架构评审会纪要（终审版）\n\n"
            "## 执行摘要\n"
            "本次架构评审会正式通过 RFC-2026-04（Envoy + Kubernetes 250,000 QPS 分布式网关）技术方案，"
            "针对 gRPC 滚动升级流量倾斜与 SSE/WebSocket 流式缓冲风险补充了 Circuit Breaker、连接抖动与零缓冲路由组方案，"
            "并明确了 Canary Release 灰度演练与压测准出排期。\n\n"
            "## 关键决议\n"
            "1. 批准采用 Envoy 数据面 + 三可用区 Kubernetes 控制面方案。\n"
            "2. 强制启用自适应 Circuit Breaker 与 gRPC 连接最大存活抖动配置。\n"
            "3. 为 SSE 与 WebSocket 建立独立零缓冲路由组。\n\n"
            "## 风险点与缓解措施\n"
            "- gRPC 长连接在 Pod 滚动升级期间易引发单节点 CPU 飙升至 95%（通过连接抖动与熔断缓解）。\n"
            "- 网关默认缓冲机制可能阻塞 SSE 流式输出（通过零缓冲独立路由解决）。\n"
        )
        min5 = MinutesDocument(
            meeting_id=m5.id,
            title="高并发分布式网关架构评审会纪要（终审版）",
            current_version=2,
            summary="正式评审通过 RFC-2026-04（Envoy + Kubernetes 250k QPS）架构方案，明确 gRPC 熔断抖动、SSE/WebSocket 零缓冲路由与 Canary Release 灰度演练准出标准。",
            sections_json=json.dumps(m5_sections, ensure_ascii=False),
            decisions_json=json.dumps(
                [
                    "批准 Envoy + 三可用区 Kubernetes 分布式网关方案（250k QPS / P99 <= 12ms / SLA 99.99%）。",
                    "强制启用自适应 Circuit Breaker 与 gRPC max-connection-age 随机抖动。",
                    "为 SSE 与 WebSocket 独立配置零缓冲路由组及长连接空闲超时。",
                ],
                ensure_ascii=False,
            ),
            risks_json=json.dumps(
                [
                    "gRPC 长连接在后端 Pod 滚动升级时可能导致流量倾斜与单机 CPU 飙升至 95%。",
                    "网关响应缓冲若未关闭将导致前端 SSE 流式问答攒包延迟。",
                ],
                ensure_ascii=False,
            ),
            markdown_content=m5_md_v2,
            translated_markdown=(
                "# High-Concurrency Distributed Gateway Architecture Review Minutes\n\n"
                "## Executive Summary\n"
                "Approved RFC-2026-04 (Envoy + 3-AZ Kubernetes targeting 250k QPS, P99 <= 12ms, 99.99% SLA), "
                "mandated Circuit Breaker + gRPC connection jitter, created zero-buffering SSE/WebSocket routes, and scheduled Canary Release drills.\n"
            ),
            status="published",
            created_at=now - timedelta(days=1, hours=6),
            updated_at=now - timedelta(days=1, hours=5),
        )
        db.add(min5)
        db.flush()

        db.add_all(
            [
                MinutesVersion(
                    minutes_id=min5.id,
                    meeting_id=m5.id,
                    version_number=1,
                    title="高并发分布式网关架构评审纪要（初版）",
                    summary="评审通过 RFC-2026-04 核心技术方案。",
                    sections_json=json.dumps(m5_sections[:1], ensure_ascii=False),
                    decisions_json=json.dumps(["批准 Envoy + Kubernetes 架构方案。"], ensure_ascii=False),
                    risks_json=json.dumps([], ensure_ascii=False),
                    markdown_content=m5_md_v1,
                    change_note="纪要 Agent 首次自动生成架构评审稿",
                    created_by="agent",
                    created_at=now - timedelta(days=1, hours=6),
                ),
                MinutesVersion(
                    minutes_id=min5.id,
                    meeting_id=m5.id,
                    version_number=2,
                    title=min5.title,
                    summary=min5.summary,
                    sections_json=min5.sections_json,
                    decisions_json=min5.decisions_json,
                    risks_json=min5.risks_json,
                    markdown_content=min5.markdown_content,
                    change_note="孙毅凡补充 gRPC 抖动风险缓解方案与 SSE 零缓冲路由要求",
                    created_by="孙毅凡",
                    created_at=now - timedelta(days=1, hours=5),
                ),
            ]
        )

        db.add_all(
            [
                ActionItem(
                    meeting_id=m5.id,
                    minutes_id=min5.id,
                    title="完成 250,000 QPS Envoy 集群全链路压测与 P99 延迟报告",
                    description="验证三可用区容灾切换与自适应熔断触发阈值下的吞吐与尾延迟指标。",
                    assignee_name="孙毅凡",
                    assignee_id=p_sun.id,
                    due_date=(now + timedelta(days=2)).strftime("%Y-%m-%d"),
                    priority="urgent",
                    status="in_progress",
                    source_timestamp=220.0,
                ),
                ActionItem(
                    meeting_id=m5.id,
                    minutes_id=min5.id,
                    title="完成 SSE 与 WebSocket 零缓冲独立路由组联调测试",
                    description="确保流式语音会议问答与实时字幕经网关转发零攒包延迟。",
                    assignee_name="周明轩",
                    assignee_id=p_zhou.id,
                    due_date=(now + timedelta(days=3)).strftime("%Y-%m-%d"),
                    priority="high",
                    status="confirmed",
                    source_timestamp=232.0,
                ),
                ActionItem(
                    meeting_id=m5.id,
                    minutes_id=min5.id,
                    title="组织 Canary Release 1% 灰度与一键回滚混沌演练",
                    description="联合 SRE 团队完成自动化回滚门禁验证与故障切换演练记录。",
                    assignee_name="孙毅凡",
                    assignee_id=p_sun.id,
                    due_date=(now + timedelta(days=6)).strftime("%Y-%m-%d"),
                    priority="high",
                    status="pending_confirm",
                    source_timestamp=240.0,
                ),
            ]
        )

        db.add(
            AgentRunLog(
                meeting_id=m5.id,
                task_type="generate_minutes",
                status="completed",
                input_summary="架构评审会（6条转写，模板：技术架构评审会议模板）",
                output_summary="已纠正 7 处云原生术语并生成含风险与决议的架构评审纪要",
                tool_traces_json=json.dumps(
                    [
                        {"tool": "organize_transcript", "status": "ok", "duration_ms": 36, "detail": "规整 6 条评审发言文本"},
                        {"tool": "correct_terminology", "status": "ok", "duration_ms": 22, "detail": "修正 Envoy/gRPC/Kubernetes/Circuit Breaker/Canary Release/SRE/SLA"},
                        {"tool": "retrieve_knowledge", "status": "ok", "duration_ms": 29, "detail": "召回 RFC-2026-04 与双活容灾复盘历史纪要"},
                        {"tool": "generate_minutes", "status": "ok", "duration_ms": 105, "detail": "按技术评审模板输出 3 章节与 2 项核心风险"},
                    ],
                    ensure_ascii=False,
                ),
                created_at=now - timedelta(days=1, hours=6),
            )
        )

    # === Meeting 6 (NEW): 资深大模型算法工程师终面访谈 (interview, in_progress, zh->en) ===
    m6_title = "资深大模型算法工程师终面访谈"
    m6 = db.query(Meeting).filter(Meeting.title == m6_title).first()
    if m6 is None:
        m6 = Meeting(
            title=m6_title,
            scene_type="interview",
            status="in_progress",
            language="zh",
            target_language="en",
            organization_id=org_ai.id,
            room_id=room_b.id,
            template_id=tpl_hiring.id,
            host_id=p_chen.id,
            audio_duration_sec=205.0,
            scheduled_start=now - timedelta(hours=2),
            created_at=now - timedelta(hours=2, minutes=30),
            updated_at=now - timedelta(minutes=30),
        )
        db.add(m6)
        db.flush()
        added += 1

        db.add_all(
            [
                MeetingParticipant(meeting_id=m6.id, participant_id=p_chen.id, attendance_role="host"),
                MeetingParticipant(meeting_id=m6.id, participant_id=p_lin.id, attendance_role="speaker"),
                MeetingParticipant(meeting_id=m6.id, participant_id=p_xu.id, attendance_role="guest"),
            ]
        )

        db.add_all(
            [
                TranscriptSegment(
                    meeting_id=m6.id,
                    seq_no=1,
                    speaker_name="陈思琪",
                    participant_id=p_chen.id,
                    start_time=0.0,
                    end_time=30.0,
                    text="许知微你好，欢迎来到资深大模型算法工程师终面。先请你结合最近主导的项目，谈谈在指令微调后选择 R L H F 还是迪皮欧的工程权衡。",
                    cleaned_text="许知微你好，欢迎参加资深大模型算法工程师终面。请结合最近主导的项目，谈谈在指令微调后选择 RLHF 与 DPO 的工程权衡。",
                    translated_text="Hello Zhiwei, welcome to the final interview for Senior LLM Algorithm Engineer. Based on your recent project, could you discuss the engineering trade-offs between RLHF and DPO after SFT?",
                    language="zh",
                    confidence=0.98,
                    source="realtime",
                ),
                TranscriptSegment(
                    meeting_id=m6.id,
                    seq_no=2,
                    speaker_name="许知微",
                    participant_id=p_xu.id,
                    start_time=31.0,
                    end_time=78.0,
                    text="我们在多轮工具调用场景对比过两种路线：早期用 PPO 做 R L H F 时显存开销大且容易出现 Reward Hacking 导致回复啰嗦；切换到在线迭代迪皮欧并辅以规则校验器过滤负样本后，训练显存节省了 40%，工具参数准确率从 84% 提到 93.5%。",
                    cleaned_text="我们在多轮工具调用场景对比过两种路线：早期采用 PPO 实施 RLHF 时显存开销大且易出现 Reward Hacking 导致回复冗余；切换为在线迭代 DPO 并结合规则校验器过滤负样本后，训练显存节省 40%，工具参数准确率由 84% 提升至 93.5%。",
                    translated_text="We compared both paths for multi-turn tool calling: PPO-based RLHF consumed heavy VRAM and suffered from reward hacking verbosity, whereas iterative online DPO paired with rule-based negative filtering cut training memory by 40% and lifted tool-argument accuracy from 84% to 93.5%.",
                    language="zh",
                    confidence=0.97,
                    source="realtime",
                ),
                TranscriptSegment(
                    meeting_id=m6.id,
                    seq_no=3,
                    speaker_name="陈思琪",
                    participant_id=p_chen.id,
                    start_time=79.0,
                    end_time=108.0,
                    text="非常扎实的实战经验。推理侧如果遇到 32K 长会议转写并发总结，微LLM 集群的显存与首字延迟你会如何优化？",
                    cleaned_text="非常扎实的实战经验。推理侧面对 32K 长会议转写并发摘要任务时，你会如何优化 vLLM 集群的显存占用与首字延迟？",
                    translated_text="Solid hands-on experience. On the serving side, how would you optimize vLLM memory footprint and time-to-first-token for concurrent 32K-context meeting summarization?",
                    language="zh",
                    confidence=0.97,
                    source="realtime",
                ),
                TranscriptSegment(
                    meeting_id=m6.id,
                    seq_no=4,
                    speaker_name="许知微",
                    participant_id=p_xu.id,
                    start_time=109.0,
                    end_time=154.0,
                    text="我会组合三招：第一开启 Prefix Caching 复用系统提示词和企业术语表前缀的凯维缓存；第二启用 Chunked Prefill 避免长上下文请求阻塞短问答；第三用 FP8 KV Cache 量化配合连续批处理，我们线上实测首字延迟下降 52%，单卡并发翻倍。",
                    cleaned_text="我会组合三项优化：第一，开启 Prefix Caching 复用系统提示词与企业术语表前缀的 KV Cache；第二，启用 Chunked Prefill 防止长上下文请求阻塞短问答；第三，使用 FP8 KV Cache 量化结合连续批处理，线上实测首字延迟下降 52%，单卡并发翻倍。",
                    translated_text="I would combine three levers: first, enable Prefix Caching to reuse KV Cache across shared system prompts and enterprise glossaries; second, turn on Chunked Prefill so long inputs do not block short Q&A; third, apply FP8 KV Cache quantization with continuous batching, which cut TTFT by 52% and doubled per-GPU concurrency in production.",
                    language="zh",
                    confidence=0.98,
                    source="realtime",
                ),
                TranscriptSegment(
                    meeting_id=m6.id,
                    seq_no=5,
                    speaker_name="林致远",
                    participant_id=p_lin.id,
                    start_time=155.0,
                    end_time=182.0,
                    text="知微对算法与推理系统结合理解很深。请问你最快什么时候可以到岗？另外我们目前也有私有化低资源场景，对小尺寸模型蒸馏是否也有经验？",
                    cleaned_text="知微对算法与推理系统结合理解很深。请问最快何时可到岗？此外我们有私有化低资源部署场景，你在小尺寸模型蒸馏方面是否具备经验？",
                    translated_text="Zhiwei, your grasp of combining algorithms with inference systems is impressive. What is your earliest start date, and do you also have experience distilling smaller models for on-premise low-resource deployments?",
                    language="zh",
                    confidence=0.97,
                    source="realtime",
                ),
                TranscriptSegment(
                    meeting_id=m6.id,
                    seq_no=6,
                    speaker_name="许知微",
                    participant_id=p_xu.id,
                    start_time=183.0,
                    end_time=205.0,
                    text="我做过 72B 到 7B 的结构化 JSON 抽取蒸馏，准确率保留 96% 以上。如果流程顺利，我可以在三周内完成交接入职，非常期待加入 MeetingMind 团队！",
                    cleaned_text="我主导过 72B 至 7B 的结构化 JSON 抽取蒸馏，准确率保留 96% 以上。若流程顺利可在三周内完成交接入职，非常期待加入 MeetingMind 团队！",
                    translated_text="I led 72B-to-7B distillation for structured JSON extraction retaining over 96% accuracy. If everything goes smoothly, I can complete handover and onboard within three weeks—very excited to join the MeetingMind team!",
                    language="zh",
                    confidence=0.98,
                    source="realtime",
                ),
            ]
        )

        m6_sections = [
            {
                "title": "一、后训练对齐深度（RLHF vs DPO）",
                "bullets": [
                    "具备完整多轮工具调用对齐落地经验，通过在线迭代 DPO + 规则校验将显存降 40%、工具调用准确率升至 93.5%。",
                ],
            },
            {
                "title": "二、高吞吐推理与低资源蒸馏能力",
                "bullets": [
                    "熟练运用 vLLM Prefix Caching、Chunked Prefill 与 FP8 KV Cache 量化（TTFT 降低 52%，并发翻倍）。",
                    "具备 72B->7B 结构化抽取蒸馏实战，高度契合私有化部署路线。",
                ],
            },
            {
                "title": "三、综合评估与录用建议",
                "bullets": [
                    "算法深度与系统工程能力双优，建议给出 Strong Hire（P7+ 职级参考），最快三周到岗。",
                ],
            },
        ]
        m6_md_v1 = (
            "# 资深大模型算法工程师终面评估纪要（初稿）\n\n"
            "## 摘要\n"
            "候选人许知微在 DPO 工具调用对齐、vLLM 推理加速与 72B->7B 模型蒸馏上表现突出，建议录用。\n"
        )
        m6_md_v2 = (
            "# 资深大模型算法工程师终面评估纪要（面试官复核版）\n\n"
            "## 执行摘要\n"
            "候选人许知微（Vivi Xu）在 RLHF/DPO 工具调用对齐、vLLM 32K 长上下文推理加速及私有化小模型蒸馏等维度均展现出扎实的一线落地成果，"
            "面试官一致评定为 **Strong Hire**，建议进入背调与 Offer 审批流程。\n\n"
            "## 核心亮点\n"
            "- 在线迭代 DPO 将工具参数准确率提升至 93.5%，显存节省 40%。\n"
            "- vLLM Prefix Caching + Chunked Prefill + FP8 KV Cache 量化使首字延迟降低 52%。\n"
            "- 72B->7B 蒸馏保留 96%+ 结构化抽取精度，契合金融私有化低资源部署。\n\n"
            "## 风险与核查项\n"
            "- 需在背景调查阶段核实原团队 72B 蒸馏项目上线规模及三周离职交接排期确定性。\n"
        )
        min6 = MinutesDocument(
            meeting_id=m6.id,
            title="资深大模型算法工程师终面评估纪要（面试官复核版）",
            current_version=2,
            summary="候选人许知微在 DPO 对齐、vLLM 长文本推理优化及 72B->7B 蒸馏上表现优异，面试官一致评定 Strong Hire，建议推进背调与 Offer 流程。",
            sections_json=json.dumps(m6_sections, ensure_ascii=False),
            decisions_json=json.dumps(["面试官一致通过终面，评定 Strong Hire（建议 P7+ 职级）并启动 Offer 审批。"], ensure_ascii=False),
            risks_json=json.dumps(["需核实候选人三周内完成现岗位交接的时间确定性及竞业限制情况。"], ensure_ascii=False),
            markdown_content=m6_md_v2,
            translated_markdown=(
                "# Senior LLM Algorithm Engineer Final Interview Evaluation\n\n"
                "## Executive Summary\n"
                "Candidate Zhiwei Xu demonstrated strong production depth across iterative DPO tool-calling alignment (93.5% accuracy), "
                "vLLM serving optimization (-52% TTFT), and 72B-to-7B distillation. Unanimous **Strong Hire** recommendation.\n"
            ),
            status="reviewed",
            created_at=now - timedelta(hours=1),
            updated_at=now - timedelta(minutes=30),
        )
        db.add(min6)
        db.flush()

        db.add_all(
            [
                MinutesVersion(
                    minutes_id=min6.id,
                    meeting_id=m6.id,
                    version_number=1,
                    title="资深大模型算法工程师终面评估纪要（初稿）",
                    summary="候选人许知微在 DPO、vLLM 与模型蒸馏维度表现优秀。",
                    sections_json=json.dumps(m6_sections[:2], ensure_ascii=False),
                    decisions_json=json.dumps([], ensure_ascii=False),
                    risks_json=json.dumps([], ensure_ascii=False),
                    markdown_content=m6_md_v1,
                    change_note="访谈结束后 Agent 生成初始评估稿",
                    created_by="agent",
                    created_at=now - timedelta(hours=1),
                ),
                MinutesVersion(
                    minutes_id=min6.id,
                    meeting_id=m6.id,
                    version_number=2,
                    title=min6.title,
                    summary=min6.summary,
                    sections_json=min6.sections_json,
                    decisions_json=min6.decisions_json,
                    risks_json=min6.risks_json,
                    markdown_content=min6.markdown_content,
                    change_note="陈思琪与林致远补充 Strong Hire 终审评定与背调关注项",
                    created_by="陈思琪",
                    created_at=now - timedelta(minutes=30),
                ),
            ]
        )

        db.add_all(
            [
                ActionItem(
                    meeting_id=m6.id,
                    minutes_id=min6.id,
                    title="提交许知微终面 Strong Hire 评语并触发 P7+ 定级与 Offer 审批",
                    description="附上 DPO 与 vLLM 技术考察亮点，同步 HRBP 启动背调与薪资沟通。",
                    assignee_name="陈思琪",
                    assignee_id=p_chen.id,
                    due_date=(now + timedelta(days=1)).strftime("%Y-%m-%d"),
                    priority="urgent",
                    status="pending_confirm",
                    source_timestamp=188.0,
                ),
                ActionItem(
                    meeting_id=m6.id,
                    minutes_id=min6.id,
                    title="与候选人确认三周入职交接窗口与竞业合规声明",
                    description="确保入职时间对齐 MeetingMind Q1 私有化小模型蒸馏里程碑。",
                    assignee_name="林致远",
                    assignee_id=p_lin.id,
                    due_date=(now + timedelta(days=2)).strftime("%Y-%m-%d"),
                    priority="high",
                    status="pending_confirm",
                    source_timestamp=198.0,
                ),
            ]
        )

    db.flush()

    orgs_total = db.query(Organization).count()
    rooms_total = db.query(MeetingRoom).count()
    participants_total = db.query(Participant).count()
    templates_total = db.query(MeetingTemplate).count()
    glossary_total = db.query(GlossaryTerm).count()
    docs_total = db.query(KnowledgeDocument).count()
    meetings_total = db.query(Meeting).count()

    if commit:
        db.commit()

    if added == 0 and not force:
        return {
            "seeded": False,
            "reason": "database_already_populated",
            "organizations": orgs_total,
            "rooms": rooms_total,
            "participants": participants_total,
            "templates": templates_total,
            "glossary_terms": glossary_total,
            "knowledge_documents": docs_total,
            "meetings": meetings_total,
        }

    return {
        "seeded": True,
        "upgraded": had_existing_data and not force,
        "added_records": added,
        "organizations": orgs_total,
        "rooms": rooms_total,
        "participants": participants_total,
        "templates": templates_total,
        "glossary_terms": glossary_total,
        "knowledge_documents": docs_total,
        "meetings": meetings_total,
        "demo_audio_files": [
            "demo_meeting_weekly.wav",
            "demo_meeting_classroom.wav",
            "demo_meeting_medai_en.wav",
        ],
    }
