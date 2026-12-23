# MeetingMind 智能会议纪要与多语种同传系统 — 需求分析与系统架构设计

## 1. 项目背景与需求分析

### 1.1 业务场景覆盖
MeetingMind 面向**高频、多语种、知识密集型**口语交流场景，覆盖三大典型业务场景：

| 场景类型 (`scene_type`) | 典型应用 | 核心痛点 | 系统核心价值 |
| --- | --- | --- | --- |
| **企业会议 (`meeting`)** | 产品周会、技术架构评审、跨部门对齐 | 专业术语易错、决议与待办遗漏、历史纪要难追溯 | 术语表自动纠偏 + 历史纪要 RAG 联查 + 9 工具 Agent 一键出稿 + 版本 Diff + 待办闭环 |
| **课程培训 (`classroom`)** | 专业课程、内部培训、技术研讨与实验辅导 | 中英混讲概念密集、课后笔记整理耗时、实验任务易漏 | 带时间戳实时双语同传 + 学术术语保留 + 培训笔记模板 + 实验行动项抽取 |
| **客户访谈 (`interview`)** | B2B 客户调研、需求沟通、技术终面评估 | 数据合规要求私有化、客户原话需精准留痕、跟进邮件耗时 | SQLite 本地私有化存储 + 客户痛点结构化提炼 + 一键中英双语跟进邮件草稿 |

### 1.2 核心功能需求（FR）
1. **FR-1 语音转写与准实时同传（ASR & Realtime）**
   - 支持音频文件上传（WAV/MP3/M4A/OGG/WEBM/FLAC），解析 WAV 时长与能量分段。内置 5 份 16 kHz 单声道 SAPI 合成示例音频（三段预置会议短音频、一段快速体验音频与一段语音提问音频）。
   - 录音使用配置的本地 faster-whisper 或云端 OpenAI Whisper 识别服务；支持**准实时麦克风分片同传**（`POST /api/meetings/{id}/transcripts/live-chunk` + 静音门限跳过，不覆盖会议主录音）与独立语音提问转写（`POST /api/asr/transcribe-snippet`）。
   - 支持实时文本/语音片段推流（REST + WebSocket `/ws/meetings/{id}/transcript`）、人工逐句校对（含参会人关联、起止时间微调、批量替换说话人、合并相邻片段）、单段与纪要译文内联校对、音频时间戳联动回放及 SRT/TXT/JSON 字幕导出。
2. **FR-2 统一会议知识库与混合 RAG 检索（Knowledge & Hybrid RAG）**
   - 统一覆盖五大知识源：**项目资料**、**历史纪要**、**专业术语表**、**参会人档案**、**会议模板**。
   - 支持真实二进制 `.pdf`（`pypdf` / `PyMuPDF`）、`.docx`（`python-docx` 段落表格交错保序）、`.xlsx`（`openpyxl`）、`.pptx`（`python-pptx`）文件解析入库，原文件持久化于 `uploads/knowledge_files/` 并支持原文件下载（`GET /api/knowledge/documents/{id}/download`）与切片/向量状态预览（`GET /api/knowledge/documents/{id}/chunks`）；支持术语表 CSV 批量导入与已发布纪要一键归档固化。
   - 优先接入 **Google Gemini 原生向量模型（`gemini-embedding-001` / `text-embedding-004` via `:batchEmbedContents`）** 并持久化存储于 `knowledge_embedding_cache`，实现**全库稠密向量召回 + BM25 + TF-IDF RRF 融合 + 可选外部 Rerank 精排**（零配置时自动回退本地 BM25 + TF-IDF）。
   - 支持文档增删改查、文件上传入库、术语别名维护、智能术语挖掘、模板管理、统一检索调试与索引重建。
3. **FR-3 大模型服务、提示词工程与纪要 Agent 编排（LLM & Agent）**
   - 完整提示词库（口语转写整理 `TRANSCRIPT_ORGANIZE_PROMPT`、上下文术语纠偏 `TERMINOLOGY_CORRECTION_PROMPT`、摘要、章节、决议、待办、风险、双语翻译润色、SQL Agent、流式问答、邮件草稿），可在「Agent 审计 → 提示词与工具」查看模板。配置兼容服务后可使用文本大模型。默认离线模式使用规则提取、转写及知识检索和 SQL 查询，候选资料供人工核对。
   - 封装 9 大标准 OpenAI Function-Calling 工具 Schema（`GET /api/agent/tools`），落库全链路调用轨迹（`AgentRunLog`）；流式语音问答在配置 LLM 时采用最多两轮真实 Function-Calling 循环（`chat_with_tools`）自主编排 `search_meeting_transcripts`、`retrieve_knowledge`、`meeting_sql_agent`，离线自动切换规则路由。
   - 纪要生成通过 `POST /api/agent/meetings/{id}/generate-minutes/stream` 推送真实 5 阶段 SSE 进度；纪要支持可视化结构化卡片双向同步编辑、多版本快照（`MinutesVersion`）、任意两版本 Unified Diff 对比与一键回滚。
   - 跟进邮件草稿支持定制语气/补充说明、在线编辑保存（`PUT`）、删除（`DELETE`）、标准 RFC 5322 `.eml` 导出（含纯文本 + HTML 多部分体）与 `mailto:` 客户端唤起。
4. **FR-4 现代会议工作台与独立 AI Agent 模块（Frontend Workbench & Standalone Agent Hub）**
   - 会议中心（`Ctrl+1`）提供跨场景会议检索与「快速体验 ▾」入口；会议工作台（`Ctrl+2`）内置 5 步可视化闭环条，分为「录音与转写」「纪要与版本」「双语对照」「确认待办」，并支持独立悬浮双语字幕、工作台内一键全流程/自主 Agent、语音问答与邮件草稿。
   - 独立顶层 **AI Agent 助手**（`Ctrl+3`）支持在工作台外以多轮对话沟通思路、跨会议 SQL/RAG 检索分析，或绑定目标会议直接调度全部 9 大执行工具（支持只读咨询开关与工作台双向跳转）。
5. **FR-5 独立后台管理、数据洞察与模型设置（Admin Console, Insights & Settings）**
   - **后台管理**（`Ctrl+6`）：专注任务 5 的 6 大业务对象完整治理——组织管理（含多跳循环父级防呆）、会议室管理（含排期冲突实时检测与 HTTP 409 保护）、参会人管理（含 CSV 批量导入）、会议管理（状态筛选与全字段 CRUD）、纪要管理（新建/编辑正文/审校发布/归档入库）与待办事项管理（状态与优先级筛选/批量确认完成/CSV 导出）。
   - **数据洞察**（`Ctrl+5`）：独立呈现仪表盘与多维统计图表、全局 Agent 运行审计（`GET /api/admin/agent-runs`）以及提示词/工具定义库。
   - **模型与设置**（`Ctrl+7` / `Ctrl+,`）：独立集中配置 LLM、Gemini Embedding、Rerank、豆包/Whisper/离线 ASR、edge-tts、SMTP 邮件直发与数据库运维，支持分目标连通性测试。

### 1.3 非功能需求（NFR）
- **离线能力**。带模型构建可使用 Whisper small 和 OPUS-MT 中英互译。无模型构建保留文字稿导入、规则提取与本地检索。词表参考与模型译文在界面中区分，详见[离线工作流](offline-workflow.md)。
- **数据持久化与安全**：同时支持 **MySQL 8.0**（PyMySQL 连接池 + `DATETIME(6)` 乐观锁 + `LONGTEXT` + `CREATE DATABASE IF NOT EXISTS` 自动建库 + `scripts/migrate_sqlite_to_mysql.py` 迁移脚本）与 SQLite 零配置模式；SQL Agent 支持双数据库方言（MySQL 只读事务 `SET SESSION TRANSACTION READ ONLY` + `CURDATE()` / SQLite `date('now')`）并强制只读 `SELECT` 白名单防注入。
- **Web 前端与全链路增强**：专注视图模式切换（简化现场录音/上传/实时发言操作）、WebSocket 双工音频分片传输与 `meeting_{id}_live.wav` 持久化、神经人声 `edge-tts` 播报、长会议 Map-Reduce 摘要归并、纪要事实与时间戳回检、SMTP 邮件直发、独立「历史版本」页签、参会人/术语 CSV 批量导入、待办 CSV 导出、文档切片向量可视化与原文件下载。

---

## 2. 核心业务流程图

### 2.1 全链路业务协同流程

```mermaid
flowchart TD
    A["会前准备: 维护组织/会议室/参会人/模板/术语表/项目资料"] --> B["创建会议并关联场景与参会人"]
    B --> C1["录音文件上传 WAV/MP3/WEBM"]
    B --> C2["实时字幕输入 / WebSocket 同传流"]
    C1 --> D["结构化转写片段 TranscriptSegment 落库"]
    C2 --> D
    D --> E["一键触发纪要 Agent 流水线"]
    E --> E1["Tool 1: 转写整理去口水词 -> cleaned_text"]
    E1 --> E2["Tool 3: 术语表别名纠偏 -> Diff 修正"]
    E2 --> E3["Tool 4: 5大知识源 Hybrid RAG 上下文检索"]
    E3 --> E4["Tool 5: 按模板生成摘要/章节/决议/风险/Markdown"]
    E4 --> E5["Tool 6: 抽取负责人/截止时间/优先级 -> ActionItem"]
    E5 --> F["生成 MinutesDocument + MinutesVersion v1 + AgentRunLog"]
    F --> G1["Tool 7: 双语同传翻译与纪要润色"]
    F --> G2["人工审校编辑 -> 自动生成 v2 / Diff 对比 / 一键回滚"]
    F --> G3["待办事项批量确认与状态流转"]
    F --> G4["Tool 8: SSE 流式问答 (RAG + 只读 SQL Agent)"]
    F --> G5["Tool 9: 生成中英双语跟进邮件草稿"]
```

### 2.2 纪要 Agent 与流式问答时序图

```mermaid
sequenceDiagram
    participant U as 用户前端工作台
    participant API as FastAPI 路由层
    participant AG as Agent 编排器
    participant RAG as Hybrid RAG 引擎
    participant LLM as LLM / 离线降级引擎
    participant DB as SQLite 数据库

    U->>API: POST /api/agent/meetings/{id}/qa/stream
    API->>AG: stream_voice_qa(db, meeting_id, question)
    AG-->>U: SSE event: trace (意图路由判断)
    AG->>RAG: get_meeting_rag_context(db, meeting_id, question)
    RAG->>DB: 查询项目资料/历史纪要/术语/参会人/模板
    RAG-->>AG: Top-K 片段与引用元数据
    AG-->>U: SSE event: trace (RAG 检索命中)
    opt 涉及统计/列表类结构化问题
        AG->>DB: 只读 SELECT 白名单校验并执行 SQL
        AG-->>U: SSE event: sql_result (sql, columns, rows)
    end
    AG->>LLM: stream_chat(prompt + transcript + rag + sql)
    loop 逐块流式生成
        LLM-->>AG: token chunk
        AG-->>U: SSE event: token
    end
    AG->>DB: 写入 AgentRunLog 轨迹
    AG-->>U: SSE event: citations & done
```

---

## 3. 系统总体架构设计

```mermaid
flowchart LR
    subgraph FE["前端界面层 (PyQt6 Fluent 桌面端 + React 18 Web 端，7 大独立模块)"]
        FE1["会议中心 & 会议工作台: 转写/双语/纪要版本/待办"]
        FE2["AI Agent 助手: 多轮对话协同 & 9工具自主调度"]
        FE3["知识库中心: 5源 Hybrid RAG 检索 & CRUD"]
        FE4["后台管理: 组织/会议室/参会人/会议/纪要/待办 6大管理"]
        FE5["数据洞察 (图表/Agent审计) & 模型与设置 (LLM/ASR/RAG/SMTP)"]
    end

    subgraph BE["后端服务层 (FastAPI + Uvicorn + Pydantic v2)"]
        R1["routers/admin/\n后台管理/会议/待办/设置"]
        R2["routers/transcription.py\n录音转写/导出/WebSocket"]
        R3["routers/knowledge.py\n知识库CRUD/上传/RAG搜索"]
        R4["routers/agent.py\n9大Agent工具/版本Diff/SSE"]

        S1["transcription_service.py\nWAV解析/VAD切分/Whisper可选"]
        S2["rag_service.py\nBM25+TF-IDF混合检索/切片"]
        S3["llm_service.py + prompts\nOpenAI兼容API + 离线降级"]
        S4["agent_service.py\n9工具编排 + 只读SQL沙箱"]
    end

    subgraph DATA["持久化存储层"]
        DB[("MySQL 8.0 / SQLite 3\n16 张核心表 (148 字段)")]
        FS[("音频与上传文件\nbackend/uploads/")]
    end

    subgraph EXT["外部可选模型服务 (零配置自动降级)"]
        E1["OpenAI-compatible LLM / Embedding API"]
        E2["OpenAI Whisper API / faster-whisper"]
    end

    FE1 & FE2 & FE3 & FE4 & FE5 -->|HTTP REST / SSE / WS| R1 & R2 & R3 & R4
    R1 --> DB
    R2 --> S1 --> DB & FS
    R3 --> S2 --> DB
    R4 --> S4 --> S2 & S3 & DB
    S1 -.可选.-> E2
    S2 & S3 -.可选.-> E1
```

---

## 4. 数据模型与 ER 关系设计（16 张核心表）

### 4.1 实体关系图（ER Diagram）

```mermaid
erDiagram
    organizations ||--o{ organizations : parent_of
    organizations ||--o{ meeting_rooms : owns
    organizations ||--o{ participants : employs
    organizations ||--o{ meetings : hosts
    organizations ||--o{ knowledge_documents : stores
    organizations ||--o{ glossary_terms : defines

    meeting_rooms ||--o{ meetings : hosts
    meeting_templates ||--o{ meetings : formats
    participants ||--o{ meetings : hosts_as
    participants ||--o{ meeting_participants : joins
    meetings ||--o{ meeting_participants : has

    meetings ||--o{ transcript_segments : contains
    participants ||--o{ transcript_segments : speaks

    meetings ||--o| minutes_documents : generates
    minutes_documents ||--o{ minutes_versions : snapshots
    meetings ||--o{ minutes_versions : tracks

    meetings ||--o{ action_items : tracks
    minutes_documents ||--o{ action_items : extracts
    participants ||--o{ action_items : assigned_to

    meetings ||--o{ knowledge_documents : archives
    meetings ||--o{ agent_run_logs : records
    meetings ||--o{ email_drafts : drafts
```

### 4.2 数据表字典摘要

| # | ORM 类名 | 数据表名 | 核心字段 | 说明与外键策略 |
| --- | --- | --- | --- | --- |
| 1 | `Organization` | `organizations` | `id, name, code(unique), description, parent_id, created_at, updated_at` | 多级组织树，`parent_id -> SET NULL` |
| 2 | `MeetingRoom` | `meeting_rooms` | `id, name, location, capacity, equipment, status, organization_id, created_at` | 会议室资源，`status: available/occupied/maintenance` |
| 3 | `Participant` | `participants` | `id, name, email, role_title, department, aliases, expertise, organization_id, created_at` | 参会人档案，支持中英文别名与专长检索 |
| 4 | `MeetingTemplate` | `meeting_templates` | `id, name, scene_type, description, sections_schema, prompt_instructions, is_default, created_at` | 纪要模板，JSON 定义章节结构与提示词指令 |
| 5 | `Meeting` | `meetings` | `id, title, scene_type, status, language, target_language, organization_id, room_id, template_id, host_id, audio_file_path, audio_duration_sec, scheduled_start, created_at, updated_at` | 会议主表，关联组织/会议室/模板/主持人 |
| 6 | `MeetingParticipant` | `meeting_participants` | `id, meeting_id, participant_id, attendance_role` | 会议-参会人多对多关联，唯一约束 `(meeting_id, participant_id)`，级联删除 |
| 7 | `TranscriptSegment` | `transcript_segments` | `id, meeting_id, seq_no, speaker_name, participant_id, start_time, end_time, text, cleaned_text, translated_text, language, confidence, source, created_at` | 带时间戳转写片段，保留原句、整理纠偏句与译文 |
| 8 | `MinutesDocument` | `minutes_documents` | `id, meeting_id(unique), title, current_version, summary, sections_json, decisions_json, risks_json, markdown_content, translated_markdown, status, created_at, updated_at` | 当前有效纪要文档（一会议一主文档） |
| 9 | `MinutesVersion` | `minutes_versions` | `id, minutes_id, meeting_id, version_number, title, summary, sections_json, decisions_json, risks_json, markdown_content, change_note, created_by, created_at` | 不可变历史版本快照，支持任意双版本 Diff 与回滚 |
| 10 | `ActionItem` | `action_items` | `id, meeting_id, minutes_id, title, description, assignee_name, assignee_id, due_date, priority, status, source_timestamp, created_at, updated_at` | 待办行动项，支持 `pending_confirm -> confirmed -> in_progress -> completed` 流转 |
| 11 | `KnowledgeDocument` | `knowledge_documents` | `id, title, category, organization_id, meeting_id, content, tags, source_filename, created_at, updated_at` | 项目资料/历史纪要/参考文档 |
| 12 | `GlossaryTerm` | `glossary_terms` | `id, source_term, target_term, category, aliases, description, organization_id, created_at` | 专业术语表与 ASR 常见误识别别名 |
| 13 | `AgentRunLog` | `agent_run_logs` | `id, meeting_id, task_type, status, input_summary, output_summary, tool_traces_json, created_at` | Agent 运行日志与工具调用轨迹 |
| 14 | `EmailDraft` | `email_drafts` | `id, meeting_id, subject, recipients, body_markdown, language, status, created_at` | 会议跟进邮件草稿 |
| 15 | `SystemSetting` | `system_settings` | `key(PK), value, updated_at` | 动态键值配置（LLM/Embedding/ASR 参数覆盖环境变量） |
| 16 | `KnowledgeEmbeddingCache` | `knowledge_embedding_cache` | `cache_key(PK), model, content_hash, vector_json, updated_at` | SQLite 持久化向量缓存表，支持零词法重合稠密语义召回（受 SQL 沙箱禁用保护） |

---

## 5. 核心 API 契约规范

### 5.1 系统与后台管理 (`routers/admin.py`)
| 方法与路径 | 说明 |
| --- | --- |
| `GET /api/health` | 健康检查，返回数据库连接状态、当前端口(`port`/`frontend_port`)、运行环境(`environment`)、`llm_mode`(`configured`/`offline_fallback`)、`asr_mode` 与已挂载路由列表 |
| `GET /api/admin/dashboard` | 后台仪表盘统计总览（各实体计数、状态分布、近期会议、待处理待办） |
| `GET /api/admin/analytics` | 后台多维数据分析（场景/状态/优先级分布、会议室利用率、组织活跃度、Agent 调用类型统计、音频与双语覆盖统计） |
| `POST /api/admin/demo/reset` | 安全清空数据库并重新灌入全套 6 场跨场景演示数据与预置 WAV 音频，同步重建 RAG 索引 |
| `GET/POST /api/admin/organizations`, `GET/PUT/DELETE /api/admin/organizations/{id}` | 组织管理 CRUD |
| `GET/POST /api/admin/rooms`, `GET/PUT/DELETE /api/admin/rooms/{id}` | 会议室管理 CRUD |
| `GET/POST /api/admin/participants`, `GET/PUT/DELETE /api/admin/participants/{id}` | 参会人管理 CRUD |
| `GET/POST /api/meetings`, `GET/PUT/DELETE /api/meetings/{id}` | 会议 CRUD（`GET /api/meetings/{id}` 返回完整聚合详情含参会人、转写、纪要、待办、运行轨迹、邮件草稿） |
| `POST /api/meetings/{id}/participants`, `DELETE /api/meetings/{id}/participants/{pid}` | 增删单条会议参会人关联 |
| `GET/POST /api/admin/minutes`, `GET/PUT/DELETE /api/admin/minutes/{id}` | 全库纪要检索、状态审核（`draft/reviewed/published`）与版本编辑 |
| `GET/POST /api/action-items`, `GET/PUT/DELETE /api/action-items/{id}` | 全局与单会议待办事项 CRUD |
| `POST /api/action-items/batch-confirm` | 待办批量确认/状态流转（Body: `{ids: number[], status: string}`） |
| `GET/PUT /api/admin/settings` | 动态读取与保存 LLM / Embedding / ASR 运行时配置 |

### 5.2 语音转写与实时字幕 (`routers/transcription.py`)
| 方法与路径 | 说明 |
| --- | --- |
| `POST /api/meetings/{id}/transcripts/upload-audio` | 上传、保存并按所选模式识别录音。替换录音与覆盖旧稿分别确认 |
| `POST /api/meetings/{id}/transcripts/retranscribe` | 重识别当前附件。已有稿件须确认 `replace_existing=true`，成功才替换。可传 `expected_updated_at` 阻止覆盖新编辑 |
| `POST /api/meetings/{id}/transcripts/realtime` | 实时文本片段写入、可选 `auto_translate` 与 WebSocket 广播 |
| `POST /api/meetings/{id}/transcripts/simulate-stream` | 场景化模拟同传流演示（支持中英文场景） |
| `POST /api/meetings/{id}/transcripts/import-text` | 批量对话文本解析导入（兼容 `[00:15] 说话人：内容` 与多行格式） |
| `GET /api/meetings/{id}/transcripts/stats` | 发言人时长占比、句数、字数、语速与语种分布统计 |
| `GET /api/meetings/{id}/transcripts/sample-audio` | 一键生成下载含 3 段能量脉冲的真实 PCM-16 WAV 测试音频 |
| `WS /ws/meetings/{id}/transcript` | 全双工实时字幕推流（支持 JSON 文本、`audio_chunk` Base64 及原生二进制音频帧）与心跳 |
| `GET /api/meetings/{id}/transcripts`, `PUT/DELETE /api/meetings/{id}/transcripts/{seg_id}` | 转写查询、校对编辑与删除 |
| `GET /api/meetings/{id}/audio` | 获取会议音频流供前端播放（含预置演示 WAV） |
| `GET /api/meetings/{id}/transcripts/export?format=srt\|txt\|json` | 导出 SRT/TXT/JSON 字幕文件 |

### 5.3 知识库与混合 RAG (`routers/knowledge.py`)
| 方法与路径 | 说明 |
| --- | --- |
| `GET/POST /api/knowledge/documents`, `PUT/DELETE /api/knowledge/documents/{id}` | 项目资料与历史纪要 CRUD |
| `POST /api/knowledge/documents/upload` | 文档文件上传入库与智能切片 |
| `GET/POST /api/knowledge/glossary`, `PUT/DELETE /api/knowledge/glossary/{id}` | 专业术语表 CRUD |
| `POST /api/knowledge/glossary/suggest` | 智能术语挖掘：扫描会议转写或文本推荐未收录专业术语与别名 |
| `GET/POST /api/knowledge/templates`, `PUT/DELETE /api/knowledge/templates/{id}` | 会议模板 CRUD |
| `POST /api/knowledge/search` | 5 大知识源混合 RAG 检索（含 `meeting_id` 溯源与 `full_content_preview` 预览） |
| `POST /api/knowledge/reindex`, `GET /api/knowledge/stats` | 索引重建与洞察统计（热门标签、分类分布、平均切片长度、打分模式） |

### 5.4 纪要 Agent 与流式问答 (`routers/agent.py`)
| 方法与路径 | 说明 |
| --- | --- |
| `POST /api/agent/test-connection` | 在线检测外部 LLM API 连通性或返回内置离线引擎状态与延迟 |
| `GET /api/agent/sql-examples` | 获取精选自然语言 SQL 数据分析快捷示例库 |
| `POST /api/agent/meetings/{id}/organize-transcript` | Tool 1: 转写整理 |
| `POST /api/agent/meetings/{id}/correct-terminology` | Tool 3: 术语纠偏 |
| `POST /api/agent/meetings/{id}/translate` | Tool 7: 双语翻译与润色（支持中→英与英→中双向） |
| `POST /api/agent/meetings/{id}/autonomous-run` / `.../stream` | 工作台内多工具自主编排 Agent（支持 SSE 实时步骤流与一键全链路闭环） |
| `POST /api/agent/chat` / `POST /api/agent/chat/stream` | 独立多轮对话与任务执行 Agent（支持全局工作区与单场会议双模式、`allow_actions` 权限控制与 SSE 步骤流） |
| `POST /api/agent/meetings/{id}/generate-minutes` | Tool 5: 一键全流程纪要 Agent 编排 |
| `GET/PUT /api/agent/meetings/{id}/minutes` | 读取或编辑纪要（自动创建新 `MinutesVersion`） |
| `GET /api/agent/meetings/{id}/minutes/export?format=md\|html` | 导出标准 Markdown 或自带打印样式的独立 HTML 会议纪要报告 |
| `GET /api/agent/meetings/{id}/minutes/versions` | 历史版本列表 |
| `GET /api/agent/meetings/{id}/minutes/versions/diff?v1=&v2=` | 任意两版本 Unified Diff 与字段对比 |
| `POST /api/agent/meetings/{id}/minutes/versions/{v}/rollback` | 一键回滚至指定历史版本 |
| `POST /api/agent/meetings/{id}/extract-action-items` | Tool 6: 待办抽取落库 |
| `POST /api/agent/sql-query` | Tool 2: 只读安全会议数据 SQL Agent |
| `POST /api/agent/meetings/{id}/qa/stream` | Tool 8: SSE 流式语音会议问答（trace/token/sql_result/citations/done） |
| `POST /api/agent/meetings/{id}/email-draft`, `GET .../email-drafts` | Tool 9: 跟进邮件草稿生成与查询 |
| `GET /api/agent/meetings/{id}/runs`, `GET /api/agent/prompts` | Agent 工具轨迹日志与提示词模板查看 |

---

## 6. 项目目录结构

```text
├── start.ps1                              # Windows PowerShell 一键启动脚本（默认 18080 / 15173）
├── README.md                              # 项目总览、端口配置、启动与测试指南
├── docs/
│   └── architecture_and_requirements.md   # 需求分析、业务流程图、系统架构与API契约
├── backend/
│   ├── run.py                             # 后端便捷启动入口（支持 MEETINGMIND_PORT=18080）
│   ├── requirements.txt                   # 纯Python/预编译轮子依赖
│   ├── pyproject.toml / pytest.ini        # 项目元信息与测试配置
│   ├── data/meetingmind.db                # SQLite 本地数据库（自动创建与幂等升级）
│   ├── uploads/                           # 会议音频持久化目录（3 份预置短音频及 2 份演示 WAV）
│   ├── app/
│   │   ├── main.py                        # FastAPI 入口、CORS(15173/5173)、lifespan、路由动态挂载
│   │   ├── core/
│   │   │   ├── config.py                  # 端口(18080/15173) + 环境变量 + SQLite 动态系统配置
│   │   │   └── database.py                # SQLAlchemy 2.0 同步引擎与 Session 管理
│   │   ├── models/entities.py             # 全部 16 张核心 ORM 数据表（148 字段）
│   │   ├── schemas/api_schemas.py         # Pydantic v2 全套请求/响应契约（含 Analytics/DemoReset）
│   │   ├── seed/
│   │   │   ├── audio_assets.py            # 示例 WAV 复用与 PCM 合成兜底
│   │   │   ├── reference_catalog.py       # 5组织/6会议室/12人/6模板/32术语/10文档定义
│   │   │   ├── sample_meetings.py         # 6场跨场景示例会议构造
│   │   │   └── seed_data.py               # 幂等初始化入口
│   │   ├── prompts/templates.py           # 11 个双语结构化提示词模板
│   │   ├── services/
│   │   │   ├── audio_io.py                # 音频元信息解析与能量 VAD 分段
│   │   │   ├── simulation_scripts.py      # 显式模拟对话脚本与轻量词表兜底
│   │   │   ├── transcription_service.py   # 录音保存、重试、统计、导入与 WebSocket 广播
│   │   │   ├── asr_service.py             # 本地与云端识别适配
│   │   │   ├── offline_translation.py     # 本地 OPUS-MT 中英互译与结构保留
│   │   │   ├── offline_lexicon.py         # 中英双向离线短语词典
│   │   │   ├── offline_extractors.py      # 日期解析与规则式决议/风险/待办识别
│   │   │   ├── glossary_miner.py          # 术语挖掘与元数据推荐
│   │   │   ├── rag_service.py             # 中英文混合分词、切片与 BM25+TF-IDF 混合检索
│   │   │   ├── llm_service.py             # OpenAI 兼容 API 与离线降级服务
│   │   │   ├── minutes_content.py         # 纪要正文摘要定位与修订同步
│   │   │   ├── agent/
│   │   │   │   ├── sql_sandbox.py         # 只读 SQL 白名单校验、执行与示例库
│   │   │   │   ├── tool_registry.py       # 9 工具 Schema 与连通性检测
│   │   │   │   ├── report_export.py       # Markdown / HTML 报告渲染导出
│   │   │   │   └── minutes_versions.py    # 纪要版本快照、Diff、回滚与归档
│   │   │   └── agent_service.py           # Agent 流程编排与流式问答门面
│   │   └── routers/
│   │       ├── admin/
│   │       │   ├── serializers.py         # 序列化、查询预加载与冲突校验辅助
│   │       │   ├── system_routes.py       # 健康检查、仪表盘、分析、重置、审计与设置
│   │       │   ├── resource_routes.py     # 组织、会议室与参会人 CRUD
│   │       │   └── meeting_routes.py      # 会议、后台纪要与待办 CRUD
│   │       ├── transcription.py           # 转写、统计、导入、导出与 WebSocket 路由
│   │       ├── knowledge.py               # 知识库 CRUD、上传、术语挖掘与 RAG 检索路由
│   │       └── agent.py                   # Agent 工具、报告导出、版本管理与 SSE 问答路由
│   └── tests/                             # 全模块单元测试与端到端联调测试
├── qt_frontend/                           # PyQt6 + Windows 11 Fluent 原生桌面端
│   ├── dialogs/                           # 抽离出的编辑弹窗、使用指南、快捷搜索与语音问答弹窗
│   ├── views/                             # 7大独立视图：会议中心、工作台、AI Agent、知识库、数据洞察、后台管理、模型与设置
│   └── widgets/                           # 图表与悬浮字幕控件
├── scripts/
│   ├── generate_demo_speech.py            # 示例 WAV 合成脚本
│   ├── migrate_sqlite_to_mysql.py         # SQLite 3 至 MySQL 8.0 16 表无损迁移脚本
│   ├── prepare_offline_model.py           # 本地 faster-whisper-small 权重准备脚本
│   ├── prepare_translation_models.py      # 本地 OPUS-MT INT8 翻译权重准备脚本
│   └── run_eval_benchmark.py              # 可复现离线评测基准脚本
└── frontend/                              # Vite + React 18 + TypeScript + Tailwind Web 前端（默认端口 15173）
```
