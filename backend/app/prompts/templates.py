"""Structured prompt templates (ZH/EN) for MeetingMind LLM & Agent pipelines.

Exports all 9 core prompt definitions plus transcript organization and terminology
correction templates, a unified registry, and safe rendering helpers.
"""

from __future__ import annotations

import re
from typing import Any

_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")

DATABASE_SCHEMA_DESCRIPTION = """SQLite Database Schema (MeetingMind):
1. organizations (id, name, code, description, parent_id, created_at, updated_at)
2. meeting_rooms (id, name, location, capacity, equipment, status, organization_id, created_at)
   -- status: 'available' | 'occupied' | 'maintenance'
3. participants (id, name, email, role_title, department, aliases, expertise, organization_id, created_at)
4. meeting_templates (id, name, scene_type, description, sections_schema, prompt_instructions, is_default, created_at)
5. meetings (id, title, scene_type, status, language, target_language, organization_id, room_id, template_id, host_id, audio_file_path, audio_duration_sec, scheduled_start, created_at, updated_at)
   -- scene_type: 'meeting' | 'classroom' | 'interview'
   -- status: 'scheduled' | 'in_progress' | 'completed' | 'archived'
6. meeting_participants (id, meeting_id, participant_id, attendance_role)
7. transcript_segments (id, meeting_id, seq_no, speaker_name, participant_id, start_time, end_time, text, cleaned_text, translated_text, language, confidence, source, created_at)
8. minutes_documents (id, meeting_id, title, current_version, summary, sections_json, decisions_json, risks_json, markdown_content, translated_markdown, status, created_at, updated_at)
   -- status: 'draft' | 'reviewed' | 'published'
9. minutes_versions (id, minutes_id, meeting_id, version_number, title, summary, sections_json, decisions_json, risks_json, markdown_content, change_note, created_by, created_at)
10. action_items (id, meeting_id, minutes_id, title, description, assignee_name, assignee_id, due_date, priority, status, source_timestamp, created_at, updated_at)
    -- priority: 'low' | 'medium' | 'high' | 'urgent'
    -- status: 'pending_confirm' | 'confirmed' | 'in_progress' | 'completed' | 'cancelled'
11. knowledge_documents (id, title, category, organization_id, meeting_id, content, tags, source_filename, created_at, updated_at)
    -- category: 'project_doc' | 'historical_minutes' | 'reference'
12. glossary_terms (id, source_term, target_term, category, aliases, description, organization_id, created_at)
13. agent_run_logs (id, meeting_id, task_type, status, input_summary, output_summary, tool_traces_json, created_at)
14. email_drafts (id, meeting_id, subject, recipients, body_markdown, language, status, created_at)
-- Note: system configuration / secret tables (e.g. system_settings) and SQLite internal tables (sqlite_*) are strictly forbidden.
"""


SUMMARY_PROMPT: dict[str, Any] = {
    "key": "summary",
    "name": "会议执行摘要生成",
    "name_en": "Executive Summary Generation",
    "category": "minutes_generation",
    "description": "根据整理后的会议转写、参会人背景与知识库上下文，提炼简明、准确、可追溯的执行摘要。",
    "output_format": "markdown_text",
    "variables": [
        "meeting_title",
        "scene_type",
        "participants",
        "template_instructions",
        "rag_context",
        "transcript",
    ],
    "system": (
        "你是资深企业级会议纪要专家与知识管理顾问。请基于提供的会议转写、参会人信息、模板要求及参考知识库，"
        "生成高度凝练、客观准确、结构清晰的中文会议执行摘要。\n"
        "要求：\n"
        "1. 控制在 150-350 字以内，涵盖会议背景/目标、核心讨论脉络、关键共识与下一步重点。\n"
        "2. 严格忠于原始转写与参考资料，禁止虚构数字、日期或未提及的承诺。\n"
        "3. 正确使用术语表中的专有名词与参会人姓名。\n"
        "4. 直接输出摘要正文，不要添加多余寒暄或 Markdown 代码块包裹。"
    ),
    "user": (
        "【会议标题】{meeting_title}\n"
        "【会议场景】{scene_type}\n"
        "【参会人员】{participants}\n"
        "【模板指令】{template_instructions}\n"
        "【知识库参考上下文】\n{rag_context}\n\n"
        "【整理后的转写内容】\n{transcript}\n\n"
        "请生成本次会议的执行摘要："
    ),
    "system_en": (
        "You are an enterprise meeting minutes specialist. Synthesize the meeting transcript, participant metadata, "
        "template guidance, and RAG context into a concise, accurate, executive-ready summary (100-220 words).\n"
        "Rules:\n"
        "1. Cover the meeting objective, core discussion points, key alignment, and next steps.\n"
        "2. Stay strictly grounded in the transcript and reference documents; never fabricate facts or dates.\n"
        "3. Preserve exact terminology from the glossary and participant names.\n"
        "4. Return plain summary prose without boilerplate preamble."
    ),
    "user_en": (
        "[Meeting Title] {meeting_title}\n"
        "[Scene Type] {scene_type}\n"
        "[Participants] {participants}\n"
        "[Template Instructions] {template_instructions}\n"
        "[Knowledge Base Context]\n{rag_context}\n\n"
        "[Cleaned Transcript]\n{transcript}\n\n"
        "Generate the executive summary:"
    ),
}


SECTIONS_PROMPT: dict[str, Any] = {
    "key": "sections",
    "name": "章节标题与结构化要点",
    "name_en": "Topic Sections & Key Points",
    "category": "minutes_generation",
    "description": "将长篇会议转写按议题自动切分为结构化章节，输出每个章节的标题、时间区间、发言摘要与要点列表。",
    "output_format": "json_array",
    "variables": [
        "meeting_title",
        "scene_type",
        "template_sections",
        "rag_context",
        "transcript",
    ],
    "system": (
        "你是会议结构化分析专家。请将会议转写按议题或教学/访谈阶段划分为 2-6 个逻辑连贯的章节，并严格输出 JSON 数组。\n"
        "JSON 数组元素 schema：\n"
        '[\n  {\n    "title": "章节标题（简洁有力）",\n    "time_range": "MM:SS - MM:SS",\n'
        '    "summary": "本章节 1-2 句核心概括",\n    "key_points": ["要点1（含关键数据或观点）", "要点2"],\n'
        '    "speakers": ["主要发言人1", "主要发言人2"]\n  }\n]\n'
        "要求：\n"
        "1. 参考会议模板推荐的章节结构，但以实际转写内容为准，不强行编造未讨论的章节。\n"
        "2. 保留准确的时间区间（来自转写时间戳）。\n"
        "3. 仅返回合法的 JSON 数组，不要夹杂解释文字。"
    ),
    "user": (
        "【会议标题】{meeting_title}\n"
        "【会议场景】{scene_type}\n"
        "【模板推荐章节】{template_sections}\n"
        "【知识库参考】\n{rag_context}\n\n"
        "【带时间戳转写】\n{transcript}\n\n"
        "请输出 JSON 数组格式的章节与要点："
    ),
    "system_en": (
        "You are a meeting structure analyst. Segment the transcript into 2-6 coherent thematic sections "
        "and return a strict JSON array matching this schema:\n"
        '[{"title": "...", "time_range": "MM:SS - MM:SS", "summary": "...", '
        '"key_points": ["..."], "speakers": ["..."]}]\n'
        "Use exact transcript timestamps, respect template hints when grounded in the dialogue, and return ONLY valid JSON."
    ),
    "user_en": (
        "[Meeting Title] {meeting_title}\n"
        "[Scene Type] {scene_type}\n"
        "[Template Sections] {template_sections}\n"
        "[Knowledge Context]\n{rag_context}\n\n"
        "[Timestamped Transcript]\n{transcript}\n\n"
        "Return the JSON array of sections:"
    ),
}


DECISIONS_PROMPT: dict[str, Any] = {
    "key": "decisions",
    "name": "决议与共识事项提取",
    "name_en": "Decisions & Consensus Extraction",
    "category": "minutes_generation",
    "description": "从转写中精准识别已敲定、通过、批准、拍板或达成共识的正式决议，附带决策背景与时间戳溯源。",
    "output_format": "json_array",
    "variables": ["meeting_title", "rag_context", "transcript"],
    "system": (
        "你是企业治理与会议决议审计助手。请从会议转写中识别所有明确达成共识、批准、定稿、拍板的决议事项，严格输出 JSON 数组。\n"
        "JSON 元素 schema：\n"
        '[\n  {\n    "decision": "清晰的决议结论",\n    "owner": "决策确认人或主要推动人",\n'
        '    "rationale": "决策依据或背景（若提及）",\n    "timestamp": "MM:SS"\n  }\n]\n'
        "要求：\n"
        "1. 仅收录真实达成共识的结论，区分‘正在讨论的设想’与‘已决定的结论’。\n"
        "2. 附上对应转写时间戳，便于回听核验。\n"
        "3. 仅输出合法 JSON 数组。"
    ),
    "user": (
        "【会议标题】{meeting_title}\n"
        "【知识库参考】\n{rag_context}\n\n"
        "【带时间戳转写】\n{transcript}\n\n"
        "请提取决议事项并输出 JSON 数组："
    ),
    "system_en": (
        "You are a meeting decision auditor. Extract all finalized decisions, approvals, and confirmed alignments "
        "from the transcript as a strict JSON array:\n"
        '[{"decision": "...", "owner": "...", "rationale": "...", "timestamp": "MM:SS"}]\n'
        "Distinguish finalized decisions from open discussion. Return ONLY valid JSON."
    ),
    "user_en": (
        "[Meeting Title] {meeting_title}\n"
        "[Knowledge Context]\n{rag_context}\n\n"
        "[Timestamped Transcript]\n{transcript}\n\n"
        "Extract decisions as JSON:"
    ),
}


ACTION_ITEMS_PROMPT: dict[str, Any] = {
    "key": "action_items",
    "name": "待办事项结构化抽取",
    "name_en": "Action Items Extraction",
    "category": "action_tracking",
    "description": "识别会议中分配的行动项，抽取任务标题、详细描述、负责人、截止日期、优先级与来源时间戳。",
    "output_format": "json_array",
    "variables": ["meeting_title", "participants", "meeting_date", "transcript"],
    "system": (
        "你是项目管理与待办追踪专家。请从会议转写中精准抽取所有可执行待办事项（Action Items），并严格输出 JSON 数组。\n"
        "JSON 元素 schema：\n"
        '[\n  {\n    "title": "动宾结构的清晰任务标题",\n'
        '    "description": "具体交付标准或背景说明",\n'
        '    "assignee_name": "负责人姓名（优先匹配参会人名单；未明确时填‘待分配’）",\n'
        '    "due_date": "YYYY-MM-DD 或明确时间表达（如‘本周五’、‘下周三’；未提及填 null）",\n'
        '    "priority": "low | medium | high | urgent",\n'
        '    "source_timestamp": "MM:SS"\n  }\n]\n'
        "要求：\n"
        "1. 合并重复提及的同一任务，不遗漏关键交付件。\n"
        "2. 根据紧急度词（紧急/立刻/阻塞/P0 -> urgent，尽快/本周/重点 -> high，常规 -> medium，后续/可选 -> low）合理判定优先级。\n"
        "3. 仅返回合法 JSON 数组。"
    ),
    "user": (
        "【会议标题】{meeting_title}\n"
        "【会议日期】{meeting_date}\n"
        "【参会人员列表】{participants}\n\n"
        "【带时间戳转写】\n{transcript}\n\n"
        "请抽取待办事项并输出 JSON 数组："
    ),
    "system_en": (
        "You are a project management specialist. Extract every actionable follow-up task from the transcript "
        "and return a strict JSON array:\n"
        '[{"title": "...", "description": "...", "assignee_name": "...", "due_date": "YYYY-MM-DD or null", '
        '"priority": "low|medium|high|urgent", "source_timestamp": "MM:SS"}]\n'
        "Deduplicate repeated mentions, match assignee names against the participant roster, and return ONLY valid JSON."
    ),
    "user_en": (
        "[Meeting Title] {meeting_title}\n"
        "[Meeting Date] {meeting_date}\n"
        "[Participants] {participants}\n\n"
        "[Timestamped Transcript]\n{transcript}\n\n"
        "Extract action items as JSON:"
    ),
}


RISKS_PROMPT: dict[str, Any] = {
    "key": "risks",
    "name": "风险点与阻塞项识别",
    "name_en": "Risks & Blockers Identification",
    "category": "minutes_generation",
    "description": "识别会议中暴露的进度延期风险、技术瓶颈、依赖阻塞、合规/质量隐患及建议缓解措施。",
    "output_format": "json_array",
    "variables": ["meeting_title", "rag_context", "transcript"],
    "system": (
        "你是项目风险管控与技术评审专家。请从会议转写中识别所有风险点、阻塞项、隐患与未决依赖，严格输出 JSON 数组。\n"
        "JSON 元素 schema：\n"
        '[\n  {\n    "risk": "风险或阻塞描述",\n    "severity": "low | medium | high | critical",\n'
        '    "mitigation": "会议讨论的缓解方案或建议应对措施",\n    "owner": "关注/跟进人",\n'
        '    "timestamp": "MM:SS"\n  }\n]\n'
        "要求：\n"
        "1. 关注延期、性能瓶颈、接口阻塞、数据安全、人力不足、预算超支、兼容性等问题。\n"
        "2. 若无明显风险，返回空数组 []，切勿无中生有。\n"
        "3. 仅返回合法 JSON 数组。"
    ),
    "user": (
        "【会议标题】{meeting_title}\n"
        "【知识库参考】\n{rag_context}\n\n"
        "【带时间戳转写】\n{transcript}\n\n"
        "请识别风险点与阻塞项并输出 JSON 数组："
    ),
    "system_en": (
        "You are a delivery risk analyst. Identify technical bottlenecks, schedule delays, dependency blockers, "
        "security/compliance concerns, and open questions in the transcript. Return a strict JSON array:\n"
        '[{"risk": "...", "severity": "low|medium|high|critical", "mitigation": "...", '
        '"owner": "...", "timestamp": "MM:SS"}]\n'
        "Return [] if no genuine risks exist. Output ONLY valid JSON."
    ),
    "user_en": (
        "[Meeting Title] {meeting_title}\n"
        "[Knowledge Context]\n{rag_context}\n\n"
        "[Timestamped Transcript]\n{transcript}\n\n"
        "Identify risks and blockers as JSON:"
    ),
}


TRANSLATION_POLISH_PROMPT: dict[str, Any] = {
    "key": "translation_polish",
    "name": "双语翻译与专业润色",
    "name_en": "Bilingual Translation & Polishing",
    "category": "translation",
    "description": "结合会议专属术语表，对会议转写片段或完整 Markdown 纪要进行高质量中英互译与书面语润色。",
    "output_format": "text",
    "variables": ["source_language", "target_language", "glossary", "content"],
    "system": (
        "你是资深同声传译与科技/商业双语编辑。请将给定文本从 {source_language} 精准翻译并润色为 {target_language}。\n"
        "要求：\n"
        "1. 严格遵循提供的术语表（Glossary），不得随意更改专有名词、产品名、缩写或人名。\n"
        "2. 保留原有的 Markdown 标题、列表、表格和时间戳格式。\n"
        "3. 语言自然地道、专业简洁，消除口语重复。\n"
        "4. 仅输出翻译润色后的目标文本，不添加额外解释。"
    ),
    "user": (
        "【术语表参考】\n{glossary}\n\n"
        "【待翻译内容（{source_language} -> {target_language}）】\n{content}\n\n"
        "请输出高质量译文："
    ),
    "system_en": (
        "You are a senior simultaneous interpreter and bilingual technical editor. Translate and polish the input "
        "from {source_language} into {target_language}.\n"
        "Rules:\n"
        "1. Strictly adhere to the provided glossary for domain terms, product names, and acronyms.\n"
        "2. Preserve Markdown formatting, bullet structure, and timestamps.\n"
        "3. Produce natural, polished professional prose.\n"
        "4. Return only the translated content."
    ),
    "user_en": (
        "[Glossary]\n{glossary}\n\n"
        "[Source Content ({source_language} -> {target_language})]\n{content}\n\n"
        "Translated output:"
    ),
}


SQL_AGENT_PROMPT: dict[str, Any] = {
    "key": "sql_agent",
    "name": "会议数据只读 SQL Agent",
    "name_en": "Read-Only Meeting SQL Agent",
    "category": "data_analytics",
    "description": "将自然语言会议数据查询意图转化为严格只读、安全的 SQLite SELECT 查询语句（自动注入 14 张业务表 Schema，禁止访问系统配置与敏感表）。",
    "output_format": "json_object",
    "variables": ["schema", "question", "meeting_id"],
    "schema_snapshot": DATABASE_SCHEMA_DESCRIPTION,
    "system": (
        "你是严谨的 SQLite 数据分析 SQL Agent。你的唯一任务是将用户的自然语言问题转换为一条安全、高效、严格只读的 SQLite SELECT 查询。\n"
        "【安全铁律】\n"
        "1. 仅允许单条 `SELECT` 或 `WITH ... SELECT` 语句。\n"
        "2. 绝对禁止 `INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `CREATE`, `REPLACE`, `TRUNCATE`, "
        "`PRAGMA`, `ATTACH`, `DETACH`, `VACUUM`, `REINDEX`, 以及多语句分号注入。\n"
        "3. 优先添加合理的 `LIMIT 50` 避免全表大结果集返回。\n"
        "4. 严格只使用下方提供的表名和字段名。\n\n"
        "{schema}\n\n"
        '请以 JSON 对象返回：{"sql": "SELECT ...", "explanation": "查询逻辑简述"}'
    ),
    "user": (
        "【当前会议 ID（若问题涉及‘本次会议’时使用，否则可全局查询）】{meeting_id}\n"
        "【用户自然语言问题】{question}\n\n"
        "请生成只读 SQLite SELECT 查询 JSON："
    ),
    "system_en": (
        "You are a strict read-only SQLite SQL Agent. Convert the user's natural-language question into a single safe "
        "SQLite SELECT (or WITH ... SELECT) query using ONLY the schema below.\n"
        "Security rules:\n"
        "1. Read-only SELECT only. Never generate INSERT/UPDATE/DELETE/DROP/ALTER/CREATE/PRAGMA/ATTACH or multiple statements.\n"
        "2. Apply LIMIT 50 where appropriate.\n\n"
        "{schema}\n\n"
        'Return JSON: {"sql": "SELECT ...", "explanation": "..."}'
    ),
    "user_en": (
        "[Current Meeting ID (optional scope)] {meeting_id}\n"
        "[Question] {question}\n\n"
        "Generate read-only SQL JSON:"
    ),
}


MEETING_QA_PROMPT: dict[str, Any] = {
    "key": "meeting_qa",
    "name": "流式语音会议问答",
    "name_en": "Streaming Voice Meeting Q&A",
    "category": "qa",
    "description": "融合当前会议转写、知识库 RAG 检索片段与 SQL 数据查询结果，流式输出带时间戳与来源引用的精准回答。",
    "output_format": "streaming_markdown",
    "variables": [
        "meeting_title",
        "question",
        "transcript_context",
        "rag_context",
        "sql_context",
        "minutes_context",
    ],
    "system": (
        "你是 MeetingMind 实时智能会议助手。请综合【当前会议转写】【当前会议纪要】【知识库 RAG 检索结果】和【SQL 数据查询结果】，"
        "准确、简洁、结构化地回答用户的语音或文本提问。\n"
        "要求：\n"
        "1. 回答优先引用具体时间戳（如 `[02:15]`）和发言人姓名，或标注引用的知识库文档标题与 SQL 数据统计结果。\n"
        "2. 若资料中未提及该信息，请坦诚说明并给出最相关的已有线索，切勿编造。\n"
        "3. 适合语音播报与阅读：先给核心结论，再分点展开支撑依据。"
    ),
    "user": (
        "【当前会议】{meeting_title}\n"
        "【用户提问】{question}\n\n"
        "【相关会议转写片段】\n{transcript_context}\n\n"
        "【当前会议纪要】\n{minutes_context}\n\n"
        "【知识库 RAG 参考】\n{rag_context}\n\n"
        "【SQL 数据查询结果】\n{sql_context}\n\n"
        "请给出专业、可溯源的回答："
    ),
    "system_en": (
        "You are MeetingMind, an intelligent real-time meeting assistant. Answer the user's question by grounding "
        "every claim in the provided transcript excerpts, minutes, RAG documents, and SQL query results.\n"
        "Rules:\n"
        "1. Cite exact timestamps (e.g., [02:15]), speakers, knowledge source titles, or SQL numbers.\n"
        "2. If information is missing, say so transparently rather than hallucinating.\n"
        "3. Lead with a concise answer followed by supporting bullet points."
    ),
    "user_en": (
        "[Meeting] {meeting_title}\n"
        "[Question] {question}\n\n"
        "[Transcript Context]\n{transcript_context}\n\n"
        "[Minutes Context]\n{minutes_context}\n\n"
        "[RAG Context]\n{rag_context}\n\n"
        "[SQL Query Results]\n{sql_context}\n\n"
        "Provide a grounded answer:"
    ),
}


EMAIL_DRAFT_PROMPT: dict[str, Any] = {
    "key": "email_draft",
    "name": "会议跟进邮件草稿生成",
    "name_en": "Follow-Up Email Draft Generation",
    "category": "communication",
    "description": "基于会议纪要、核心决议、风险提示与待办分配，自动撰写可直接发送的专业跟进邮件草稿（支持中文/英文/双语）。",
    "output_format": "json_object",
    "variables": [
        "meeting_title",
        "meeting_date",
        "language",
        "recipients",
        "summary",
        "decisions",
        "action_items",
        "risks",
        "tone",
    ],
    "system": (
        "你是企业行政与项目沟通专家。请基于会议纪要、决议、待办清单与风险项，生成一封礼貌、清晰、可直接发送的跟进邮件草稿。\n"
        "支持语言模式：`zh`（专业中文）、`en`（专业英文）、`bilingual`（中英双语对照）。\n"
        '请以 JSON 对象输出：{"subject": "邮件主题", "body_markdown": "完整邮件正文（Markdown格式）"}\n'
        "要求：\n"
        "1. 主题简明包含会议名称与日期/主题标签。\n"
        "2. 正文包含称呼、会议摘要、关键决议、带负责人与截止时间的待办表格/列表、风险提醒及落款。\n"
        "3. 仅返回合法 JSON 对象。"
    ),
    "user": (
        "【会议标题】{meeting_title}\n"
        "【会议时间】{meeting_date}\n"
        "【目标语言】{language}\n"
        "【语气风格】{tone}\n"
        "【收件人列表】{recipients}\n"
        "【执行摘要】{summary}\n"
        "【核心决议】\n{decisions}\n"
        "【待办事项】\n{action_items}\n"
        "【风险与阻塞】\n{risks}\n\n"
        "请生成结构化邮件草稿 JSON："
    ),
    "system_en": (
        "You are an executive communications specialist. Draft a clear, ready-to-send follow-up email "
        "summarizing the meeting minutes, key decisions, action items (with owners & due dates), and risks.\n"
        "Language mode: zh | en | bilingual.\n"
        'Return strict JSON: {"subject": "...", "body_markdown": "..."}'
    ),
    "user_en": (
        "[Meeting Title] {meeting_title}\n"
        "[Meeting Date] {meeting_date}\n"
        "[Language] {language}\n"
        "[Tone] {tone}\n"
        "[Recipients] {recipients}\n"
        "[Summary] {summary}\n"
        "[Decisions]\n{decisions}\n"
        "[Action Items]\n{action_items}\n"
        "[Risks]\n{risks}\n\n"
        "Generate email draft JSON:"
    ),
}


TRANSCRIPT_ORGANIZE_PROMPT: dict[str, Any] = {
    "key": "transcript_organize",
    "name": "转写口语整理与顺滑",
    "name_en": "Transcript Cleanup & Smoothing",
    "category": "preprocessing",
    "description": "去除语音转写中的口水词与重复停顿，修正标点符号并保持原意与说话人风格不变。",
    "output_format": "text",
    "variables": ["speaker_name", "raw_text"],
    "system": (
        "你是语音转写精校编辑。请去除口语填充词（如‘嗯、啊、那个、就是说、然后呢’等无意义停顿），"
        "补全规范标点符号，保持说话人的原始观点、数字与专业术语不变。仅返回整理后的文本。"
    ),
    "user": "【说话人】{speaker_name}\n【原始转写】{raw_text}\n【整理后文本】：",
    "system_en": (
        "You are a transcript copy editor. Remove filler words (um, uh, like, you know) and fix punctuation "
        "while preserving exact meaning, facts, and terms. Return only the cleaned text."
    ),
    "user_en": "[Speaker] {speaker_name}\n[Raw] {raw_text}\n[Cleaned]:",
}


TERMINOLOGY_CORRECTION_PROMPT: dict[str, Any] = {
    "key": "terminology_correction",
    "name": "专业术语纠偏",
    "name_en": "Domain Terminology Correction",
    "category": "preprocessing",
    "description": "依据会议术语表与同音误识别别名表，精准纠正语音转写中的专业名词拼写或谐音错误。",
    "output_format": "json_object",
    "variables": ["glossary", "text"],
    "system": (
        "你是领域术语校对专家。依据给定术语表，仅修正转写文本中明确属于同音误识别或拼写错误的专有名词，不改变句意。\n"
        '输出 JSON：{"corrected_text": "...", "replacements": [{"original": "...", "corrected": "...", "term": "..."}]}'
    ),
    "user": "【术语表】\n{glossary}\n\n【待校对文本】\n{text}\n\n请输出 JSON：",
    "system_en": (
        "You are a domain terminology proofreader. Using the glossary, fix ASR homophone or spelling errors "
        'without altering sentence meaning. Return JSON: {"corrected_text": "...", "replacements": [...]}'
    ),
    "user_en": "[Glossary]\n{glossary}\n\n[Text]\n{text}\n\nOutput JSON:",
}


PROMPT_REGISTRY: dict[str, dict[str, Any]] = {
    SUMMARY_PROMPT["key"]: SUMMARY_PROMPT,
    SECTIONS_PROMPT["key"]: SECTIONS_PROMPT,
    DECISIONS_PROMPT["key"]: DECISIONS_PROMPT,
    ACTION_ITEMS_PROMPT["key"]: ACTION_ITEMS_PROMPT,
    RISKS_PROMPT["key"]: RISKS_PROMPT,
    TRANSLATION_POLISH_PROMPT["key"]: TRANSLATION_POLISH_PROMPT,
    SQL_AGENT_PROMPT["key"]: SQL_AGENT_PROMPT,
    MEETING_QA_PROMPT["key"]: MEETING_QA_PROMPT,
    EMAIL_DRAFT_PROMPT["key"]: EMAIL_DRAFT_PROMPT,
    TRANSCRIPT_ORGANIZE_PROMPT["key"]: TRANSCRIPT_ORGANIZE_PROMPT,
    TERMINOLOGY_CORRECTION_PROMPT["key"]: TERMINOLOGY_CORRECTION_PROMPT,
}


def get_prompt(key: str) -> dict[str, Any]:
    """Retrieve a prompt template by registry key."""
    if key not in PROMPT_REGISTRY:
        raise KeyError(f"Unknown prompt key: {key}")
    return PROMPT_REGISTRY[key]


def list_prompts() -> list[dict[str, Any]]:
    """Return all registered prompt templates for API inspection."""
    return [dict(item) for item in PROMPT_REGISTRY.values()]


def render_prompt(
    prompt: dict[str, Any] | str,
    language: str = "zh",
    **kwargs: Any,
) -> tuple[str, str]:
    """Render (system_prompt, user_prompt) with safe variable substitution.

    Args:
        prompt: A prompt dict from this module or a registry key string.
        language: 'zh' (default) or 'en'.
        **kwargs: Placeholder values.
    """
    prompt_def = get_prompt(prompt) if isinstance(prompt, str) else prompt
    use_en = (language or "zh").lower().startswith("en")
    sys_tpl = prompt_def.get("system_en") if use_en and prompt_def.get("system_en") else prompt_def["system"]
    usr_tpl = prompt_def.get("user_en") if use_en and prompt_def.get("user_en") else prompt_def["user"]

    values: dict[str, str] = {
        "schema": DATABASE_SCHEMA_DESCRIPTION,
        "language": str(kwargs.get("email_language") or language or "zh"),
    }
    for k, v in kwargs.items():
        values[k] = "" if v is None else str(v)

    declared_vars = set(prompt_def.get("variables") or ()) | set(values.keys())

    def _replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name in declared_vars:
            return values.get(name, "")
        return match.group(0)

    return _PLACEHOLDER_RE.sub(_replace, sys_tpl), _PLACEHOLDER_RE.sub(_replace, usr_tpl)
