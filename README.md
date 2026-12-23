# MeetingMind 智能会议纪要与多语种同传系统 v2.4.2

[系统架构与接口说明](docs/architecture_and_requirements.md) · [本地模型与离线工作流](docs/offline-workflow.md)

MeetingMind 是一套面向日常项目会议、技术培训课程与客户访谈的本地优先（Local-first）会议协作工具。支持录音上传与麦克风采集、中英双向翻译、统一知识库混合检索、结构化纪要生成、版本对比回滚、待办事项追踪以及后台数据管理。

## 核心功能

- **原生桌面工作台与可选 Web 前端**：默认基于 PyQt6 与 PyQt6-Fluent-Widgets 构建 Windows 桌面界面，内置 FastAPI，同时支持 **MySQL 8.0**（通过 `.env` 一键切换，附带无损迁移脚本）与零配置 SQLite；支持浅色/深色主题、全局搜索（`Ctrl+K`）、新建会议（`Ctrl+N`）、页面切换（`Ctrl+1` ~ `Ctrl+7`）、模型设置快捷键（`Ctrl+,`）以及使用指南（`F1`）。同时提供信息架构完全对齐的 React + TypeScript 网页前端。
- **语音转写、实时同传与神经语音播报**：支持 16 kHz 单声道 PCM 麦克风采集与静音跳过分片提交，实时录音自动持久化为 `meeting_{id}_live.wav`，经 WebSocket 双工音视频帧同步至悬浮字幕/同传大屏；支持豆包 ASR 说话人分离、WAV/MP3/M4A/OGG/WEBM/FLAC 上传、SRT/TXT/JSON 导出，以及基于 `edge-tts` 的自然人声问答播报（`POST /api/asr/tts`）。
- **统一知识库与 Google Gemini 向量混合 RAG**：索引项目资料、历史纪要、专业术语表、参会人档案和会议模板五类来源；支持 `.pdf`、`.docx`、`.xlsx`、`.pptx`、`.md`/`.txt`/`.csv` 文件解析、原文件持久化下载、切片与向量化预览及术语 CSV 批量导入；采用 **Google Gemini 原生向量模型（`gemini-embedding-001` / `:batchEmbedContents`）** 持久化全库向量 + **BM25 + TF-IDF + 全库稠密向量 RRF 混合召回**，并支持外部 Rerank 精排 API。
- **纪要流水线、长会议 Map-Reduce 与邮件直发**：按“转写整理 → 术语纠偏 → 知识检索 → 纪要生成（含长会议 Map-Reduce 归并 & 事实时间戳核验） → 待办抽取”五阶段通过 SSE 推送进度，并封装 9 工具自主编排 Agent；支持通过后台配置的 SMTP 直接发送跟进邮件或导出标准 `.eml`。
- **版本修订与待办闭环**：支持卡片与 Markdown 双模式编辑、独立「历史版本」全量快照预览/Diff/回滚、归档入库、Markdown/HTML 报告导出及待办 CSV 导出。
- **独立 AI Agent 助手 + 工作台一键闭环**：顶层新增独立「AI Agent」（`Ctrl+3`）模块，支持以多轮自然语言对话沟通、跨会议检索分析（SQL 统计 / Hybrid RAG / 会议盘点），也可绑定指定会议直接调度 9 大执行工具；同时在「会议工作台」内部完整保留「自主 Agent」一键闭环入口，支持双向一键跳转。
- **清晰的 7 大功能模块与工作台 5 步引导**：顶层导航划分为「会议中心」「会议工作台」「AI Agent」「知识库中心」「数据洞察」「后台管理」与独立「模型与设置」页；会议工作台内置 5 步可视化进度条（转写 → 纪要 → 双语 → 待办 → 交付），一步一步引导跑完全流程。
- **数据洞察、后台管理与独立模型设置**：「数据洞察」独立呈现统计图表与 Agent 运行审计（含提示词/工具库）；「后台管理」专注完整支持组织管理、会议室管理、参会人管理（含 CSV 批量导入）、会议管理、纪要管理（含新建/编辑/归档）与待办事项管理（含批量确认/CSV 导出）；「模型与设置」独立集中配置 LLM、Gemini Embedding、Rerank、豆包 ASR、edge-tts、SMTP 与数据库运维。

## 系统架构

后端按职责拆分为清晰模块：

- `backend/app/routers/admin/`：拆分为 `serializers.py`、`system_routes.py`、`resource_routes.py`、`meeting_routes.py`。
- `backend/app/services/agent/`：拆分为 `sql_sandbox.py`、`tool_registry.py`、`report_export.py`、`minutes_versions.py`，由 `agent_service.py` 统一编排。
- `backend/app/services/`：独立拆出 `audio_io.py`、`simulation_scripts.py`、`offline_lexicon.py`、`offline_extractors.py`、`glossary_miner.py`。
- `backend/app/seed/`：拆分为 `audio_assets.py`、`reference_catalog.py`、`sample_meetings.py`、`seed_data.py`。
- `qt_frontend/dialogs/`：各视图弹窗独立抽离为 `workbench_dialogs.py`、`admin_dialogs.py`、`knowledge_dialogs.py` 与 `help_guide.py`。

详见 [architecture_and_requirements.md](docs/architecture_and_requirements.md)。

## 环境要求

| 组件 | 版本要求 | 说明 |
| --- | --- | --- |
| 操作系统 | Windows 10 (1903+) / Windows 11 (x64) | 桌面端与独立 EXE 运行环境 |
| Python | 3.12+（推荐 3.12 / 3.14） | 后端服务与 PyQt6 桌面端（打包构建使用 Python 3.12） |
| Node.js | 20+（可选） | 仅在 Web 前端开发、测试或构建时使用 |
| MySQL | 8.0+（可选） | 未配置时自动回退零配置 SQLite 3 |

## 项目目录结构

```text
MeetingMind/
├── .env.example                 # 环境变量配置模板（占位符，不含真实密钥）
├── start.ps1                    # Windows PowerShell 一键启动脚本
├── build_exe.ps1                # PyInstaller 独立 EXE 构建脚本
├── desktop_app.py               # 原生桌面端主启动入口（内嵌 FastAPI）
├── assets/                      # 应用图标资源
├── backend/                     # FastAPI 后端（4 大路由域 114 业务接口、16 核心服务、16 ORM 表）
│   ├── app/
│   │   ├── core/                # 配置管理、数据库引擎与跨站 Origin 防护
│   │   ├── models/entities.py   # 16 张核心数据表定义（148 字段）
│   │   ├── prompts/             # 11 套双语结构化提示词模板
│   │   ├── routers/             # admin/ (43)、transcription (18)、knowledge (23)、agent (30)
│   │   ├── schemas/             # Pydantic v2 请求/响应模型
│   │   ├── seed/                # 幂等示例数据与演示 WAV 资产
│   │   └── services/            # 16 个核心业务服务模块（含 agent/ 子包）
│   ├── requirements.txt         # 后端运行依赖清单
│   ├── requirements-dev.txt     # 后端开发与测试依赖清单
│   ├── uploads/                 # 预置 demo_*.wav 与运行时上传目录
│   └── tests/                   # Pytest 后端与桌面端自动化测试套件
├── qt_frontend/                 # PyQt6 + Win11 Fluent 原生桌面端（26 个业务模块，7 视图）
├── frontend/                    # React 18 + TypeScript + Vite Web 前端（31 个源码文件）
├── scripts/
│   ├── generate_demo_speech.py       # 重新生成预置中文/英文示例音频
│   ├── migrate_sqlite_to_mysql.py    # SQLite 3 至 MySQL 8.0 16 表无损迁移脚本
│   ├── prepare_offline_model.py      # 可选：准备本地 faster-whisper-small 权重
│   ├── prepare_translation_models.py # 可选：准备本地 OPUS-MT INT8 互译权重
│   └── run_eval_benchmark.py         # 可复现离线评测脚本（延迟/RAG/术语/待办/SQL 沙箱）
└── docs/                        # 架构需求文档、离线工作流说明与开源许可
```

## 依赖安装与离线模型准备

```powershell
# 1. 安装后端与 PyQt6 桌面端运行依赖（建议在虚拟环境中执行）
python -m pip install -r backend/requirements.txt

# 2. （可选）安装 Web 前端依赖（仅 Web 开发/测试/构建模式需要）
Set-Location -LiteralPath frontend
npm ci
Set-Location -LiteralPath ..

# 3. （可选）准备纯离线语音识别与双向翻译模型权重
python scripts/prepare_offline_model.py
python scripts/prepare_translation_models.py
```

## 快速开始

### 源码运行（推荐开发方式）

```powershell
# 启动原生 PyQt6 桌面工作台（无需 Node.js）
.\start.ps1

# 启动 Web 开发模式（FastAPI + Vite HMR）
.\start.ps1 -Dev -BackendPort 18080 -FrontendPort 15173 -Reload

# 浏览器应用模式
.\start.ps1 -Browser
```

### 构建 Windows 独立桌面版

```powershell
# 默认精简单文件版（不含本地模型）-> dist\MeetingMind.exe
.\build_exe.ps1

# 目录版，冷启动更快 -> dist\MeetingMind\MeetingMind.exe
.\build_exe.ps1 -Mode onedir

# 内嵌本地 Whisper small 与 OPUS-MT 双向翻译模型
.\build_exe.ps1 -Mode onedir -OfflineASR -OfflineTranslation
```

### 桌面端启动参数

```powershell
.\dist\MeetingMind.exe                     # 默认模式（%LOCALAPPDATA%\MeetingMind）
.\dist\MeetingMind.exe --portable          # 便携模式（程序同级 MeetingMindData\）
.\dist\MeetingMind.exe --data-dir "D:\MM"  # 自定义数据目录（支持中文路径）
.\dist\MeetingMind.exe --demo              # 隔离沙箱目录模式
.\dist\MeetingMind.exe --port 18080        # 指定首选监听端口
.\dist\MeetingMind.exe --browser           # Edge/Chrome 独立应用窗口 + 托盘
.\dist\MeetingMind.exe --smoke-test --port 0 --smoke-out "$env:TEMP\mm_smoke.json"
```

### 数据与日志目录

| 运行模式 | 数据库与上传目录 | 运行日志 |
| --- | --- | --- |
| 默认桌面版 | `%LOCALAPPDATA%\MeetingMind\data\` 与 `uploads\` | `%LOCALAPPDATA%\MeetingMind\logs\desktop.log` |
| 沙箱模式 (`--demo`) | `%LOCALAPPDATA%\MeetingMind\sandbox\data\` 与 `uploads\` | `%LOCALAPPDATA%\MeetingMind\sandbox\logs\desktop.log` |
| 便携模式 (`--portable`) | `<程序目录>\MeetingMindData\data\` 与 `uploads\` | `<程序目录>\MeetingMindData\logs\desktop.log` |
| 自定义目录 (`--data-dir`) | `<指定目录>\data\` 与 `uploads\` | `<指定目录>\logs\desktop.log` |
| 源码开发模式 | `backend\data\` 与 `backend\uploads\` | 控制台 / `backend\logs\` |

## 内置示例数据

仅在首次创建空数据库时载入（新建库前设置 `MEETINGMIND_SKIP_SEED=1` 可跳过）。后续启动保留所有用户修改与删除记录。

- **5 个组织**：联拓软件有限公司、产品与研发部、工程实训中心、欧洲仓配与本地化交付组、基础平台与运维部
- **6 间会议室**：3楼 大会议室 301、5楼 研发讨论间 502、实训楼阶梯教室 204、10楼 客户接待室 1002、国际视频会议室 405、6楼 架构评审室 608
- **12 位参会人**：涵盖产品、后端、终端、前端、测试、课程主讲、助教、企业客户、海外仓运营、运维与候选人档案
- **6 套会议模板**：产品迭代周会、课程与技术培训笔记、企业客户需求访谈、技术方案评审、跨国业务双语周会、技术招聘面试评估
- **32 条专业术语**：覆盖 `供应链与仓储`、`后端与数据库`、`接口与运维`、`财务与合规`、`研发协作` 五大领域，含常见同音误识别别名
- **10 份知识库文档**：PRD、PDA 离线设计、历史复盘纪要、数据库实验指导、客户需求提纲、欧洲仓清关规范、RFC-2026-08、内网安全指引、面试评估标准
- **6 场跨场景示例会议**（含 3 份内置 `demo_meeting_*.wav` 语音示例及 2 份快速体验音频）：
  1. 仓储与订单系统 v3.4 迭代周会：波次拣货与欧洲仓接口联调（ZH→EN）
  2. 《数据库系统实现》第4讲：MVCC、隔离级别与死锁排查（ZH→EN）
  3. 百川服饰客户需求访谈：多币种对账与内网部署调研（ZH→EN）
  4. 欧洲海外仓清关与履约周会（EN→ZH）
  5. 订单扣减与库存一致性架构评审会（ZH→EN）
  6. 高级后端开发工程师技术终面（ZH→EN）

> 示例音频由 Windows SAPI 离线语音合成，可通过 `python scripts\generate_demo_speech.py` 重新生成。后台“重置数据”会清空当前工作区，执行前请退出程序并备份完整数据目录（含 `data` 与 `uploads`）。

## 数据库初始化、迁移（MySQL 8.0）与环境变量

- **自动初始化**：首次启动时后端通过 SQLAlchemy 2.0 按 `backend/app/models/entities.py` 自动创建全部 **16 张核心数据表（148 字段）** 并幂等灌入 6 场示例会议与演示资产（无需手动执行建表 SQL；设置 `MEETINGMIND_SKIP_SEED=1` 可跳过示例数据）。
- **默认零配置 SQLite 3**：未设置 `DATABASE_URL` / `MYSQL_*` 时自动使用本地 SQLite 文件。
- **切换 MySQL 8.0**：

1. 复制项目根目录的 `.env.example` 为 `.env`，填入 `MYSQL_HOST` / `MYSQL_PORT` / `MYSQL_USER` / `MYSQL_PASSWORD` / `MYSQL_DATABASE`（或直接设置 `DATABASE_URL=mysql+pymysql://root:密码@127.0.0.1:3306/meetingmind?charset=utf8mb4`）。启动时后端将自动建库建表。
2. 如需将已有 SQLite 数据无损迁移到 MySQL 8.0，运行：
   ```powershell
   python scripts/migrate_sqlite_to_mysql.py
   ```

在左侧导航独立「模型与设置」页面（`Ctrl+7` / `Ctrl+,`）中可分别配置 LLM、Google Gemini Embedding（推荐 `gemini-embedding-001`）、Rerank 精排、ASR、edge-tts 音色与 SMTP 邮件发信参数并测试连通性；设置接口不回显明文密钥。也支持以下环境变量：

- `DATABASE_URL` 或 `MYSQL_HOST` / `MYSQL_PORT` / `MYSQL_USER` / `MYSQL_PASSWORD` / `MYSQL_DATABASE`
- `MEETINGMIND_DATA_DIR` / `MEETINGMIND_SKIP_SEED`
- `MEETINGMIND_HOST`（默认 `127.0.0.1`） / `MEETINGMIND_PORT`（默认 `18080`）
- `LLM_API_KEY` / `OPENAI_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL`
- `GEMINI_API_KEY` / `EMBEDDING_API_KEY`、`EMBEDDING_PROVIDER`（`auto`/`gemini`/`openai`）、`EMBEDDING_BASE_URL`、`EMBEDDING_MODEL`（默认 `gemini-embedding-001`）
- `RERANK_API_KEY`、`RERANK_BASE_URL`、`RERANK_MODEL`
- `ASR_MODE`（`doubao_asr`、`openai_whisper`、`local`、`faster_whisper`）、`ASR_API_KEY`、`ASR_BASE_URL`、`ASR_MODEL`
- `SMTP_HOST`、`SMTP_PORT`、`SMTP_USERNAME`、`SMTP_PASSWORD`、`SMTP_FROM`、`TTS_VOICE`
- `MEETINGMIND_OFFLINE_MODEL_DIR`、`MEETINGMIND_TRANSLATION_DIR`

## 核心功能验证步骤

1. **启动与健康检查**：运行 `.\start.ps1`（或双击独立 EXE），访问 `http://127.0.0.1:18080/api/health` 确认服务在线、数据库已连通且 6 场示例会议已加载。
2. **录音上传与转写**：在「会议中心」打开任意会议或点击「快速体验」，上传 WAV/MP3 或体验内置示例音频，核对带时间戳转写列表及逐句校对保存。
3. **五阶段纪要与版本回滚**：在「会议工作台」触发纪要生成，确认五阶段 SSE 进度流、结构化摘要/决议/风险、版本历史 v1/v2 Diff 对比与一键回滚。
4. **知识库混合 RAG 与 AI Agent**：在「知识库中心」上传参考文档并检索测试词法/向量召回；在「AI Agent」（`Ctrl+3`）测试只读 SQL 跨会统计与单会工具调用审计。
5. **待办确认与导出交付**：在「确认待办」点击“原句”跳转对应时间点，批量确认后导出 Markdown/HTML 纪要报告、SRT 字幕、待办 CSV 及标准 `.eml` 邮件草稿。

## 自动化测试与可复现评测

```powershell
# 可复现离线评测（隔离临时 SQLite：延迟 / 20 查询混合 RAG / 术语纠偏 / 离线待办 F1 / SQL 沙箱）
python scripts/run_eval_benchmark.py

# 后端与 PyQt 测试
Set-Location -LiteralPath backend
python -m pip install -r requirements-dev.txt
python -m pytest -v

# Web 前端测试与生产构建
Set-Location -LiteralPath frontend
npm ci
npm test -- --run
npm run build
```
