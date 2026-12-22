# MeetingMind 智能会议纪要与多语种同传系统 v2.4.2

[系统架构与接口说明](docs/architecture_and_requirements.md) · [本地模型与离线工作流](docs/offline-workflow.md)

MeetingMind 是一套面向日常项目会议、技术培训课程与客户访谈的本地优先（Local-first）会议协作工具。支持录音上传与麦克风采集、中英双向翻译、统一知识库混合检索、结构化纪要生成、版本对比回滚、待办事项追踪以及后台数据管理。

## 核心功能

- **原生桌面工作台与可选 Web 前端**：默认基于 PyQt6 与 PyQt6-Fluent-Widgets 构建 Windows 桌面界面，内置 FastAPI，同时支持 **MySQL 8.0**（通过 `.env` 一键切换，附带无损迁移脚本）与零配置 SQLite；支持浅色/深色主题、全局搜索（`Ctrl+K`）、新建会议（`Ctrl+N`）、页面切换（`Ctrl+1` ~ `Ctrl+4`）以及使用指南（`F1`）。同时提供经过精简优化的 React + TypeScript 网页前端。
- **语音转写、实时同传与神经语音播报**：支持 16 kHz 单声道 PCM 麦克风采集与静音跳过分片提交，实时录音自动持久化为 `meeting_{id}_live.wav`，经 WebSocket 双工音视频帧同步至悬浮字幕/同传大屏；支持豆包 ASR 说话人分离、WAV/MP3/M4A/OGG/WEBM/FLAC 上传、SRT/TXT/JSON 导出，以及基于 `edge-tts` 的自然人声问答播报（`POST /api/asr/tts`）。
- **统一知识库与 Google Gemini 向量混合 RAG**：索引项目资料、历史纪要、专业术语表、参会人档案和会议模板五类来源；支持 `.pdf`、`.docx`、`.xlsx`、`.pptx`、`.md`/`.txt`/`.csv` 文件解析、原文件持久化下载、切片与向量化预览及术语 CSV 批量导入；采用 **Google Gemini 原生向量模型（`gemini-embedding-001` / `:batchEmbedContents`）** 持久化全库向量 + **BM25 + TF-IDF + 全库稠密向量 RRF 混合召回**，并支持外部 Rerank 精排 API。
- **纪要流水线、长会议 Map-Reduce 与邮件直发**：按“转写整理 → 术语纠偏 → 知识检索 → 纪要生成（含长会议 Map-Reduce 归并 & 事实时间戳核验） → 待办抽取”五阶段通过 SSE 推送进度，并封装 9 工具自主编排 Agent；支持通过后台配置的 SMTP 直接发送跟进邮件或导出标准 `.eml`。
- **版本修订与待办闭环**：支持卡片与 Markdown 双模式编辑、独立「历史版本」全量快照预览/Diff/回滚、归档入库、Markdown/HTML 报告导出及待办 CSV 导出。
- **后台管理与系统设置**：维护组织架构（含层级树）、会议室（含基于 `duration_min` 的排期冲突检测与日程总览）、参会人（支持 CSV 批量导入）、会议模板、会议、纪要与待办事项，提供统计图表、Agent 运行审计、MySQL 数据库状态面板与动态模型/SMTP 配置。

## 系统架构

后端按职责拆分为清晰模块：

- `backend/app/routers/admin/`：拆分为 `serializers.py`、`system_routes.py`、`resource_routes.py`、`meeting_routes.py`。
- `backend/app/services/agent/`：拆分为 `sql_sandbox.py`、`tool_registry.py`、`report_export.py`、`minutes_versions.py`，由 `agent_service.py` 统一编排。
- `backend/app/services/`：独立拆出 `audio_io.py`、`simulation_scripts.py`、`offline_lexicon.py`、`offline_extractors.py`、`glossary_miner.py`。
- `backend/app/seed/`：拆分为 `audio_assets.py`、`reference_catalog.py`、`sample_meetings.py`、`seed_data.py`。
- `qt_frontend/dialogs/`：各视图弹窗独立抽离为 `workbench_dialogs.py`、`admin_dialogs.py`、`knowledge_dialogs.py` 与 `help_guide.py`。

详见 [architecture_and_requirements.md](docs/architecture_and_requirements.md)。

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

## 数据库切换（MySQL 8.0）与环境变量

系统支持 **MySQL 8.0**（推荐生产/演示部署）与零配置 SQLite 自动回退：

1. 复制项目根目录的 `.env.example` 为 `.env`，填入 `MYSQL_HOST` / `MYSQL_PORT` / `MYSQL_USER` / `MYSQL_PASSWORD` / `MYSQL_DATABASE`（或直接设置 `DATABASE_URL=mysql+pymysql://root:密码@127.0.0.1:3306/meetingmind?charset=utf8mb4`）。启动时后端将自动建库建表。
2. 如需将已有 SQLite 数据无损迁移到 MySQL 8.0，运行：
   ```powershell
   python scripts/migrate_sqlite_to_mysql.py
   ```

在「后台管理 → 系统设置」中可分别配置 LLM、Google Gemini Embedding（推荐 `gemini-embedding-001`）、Rerank 精排、ASR、edge-tts 音色与 SMTP 邮件发信参数并测试连通性；设置接口不回显明文密钥。也支持以下环境变量：

- `DATABASE_URL` 或 `MYSQL_HOST` / `MYSQL_PORT` / `MYSQL_USER` / `MYSQL_PASSWORD` / `MYSQL_DATABASE`
- `MEETINGMIND_DATA_DIR` / `MEETINGMIND_SKIP_SEED`
- `MEETINGMIND_HOST`（默认 `127.0.0.1`） / `MEETINGMIND_PORT`（默认 `18080`）
- `LLM_API_KEY` / `OPENAI_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL`
- `GEMINI_API_KEY` / `EMBEDDING_API_KEY`、`EMBEDDING_PROVIDER`（`auto`/`gemini`/`openai`）、`EMBEDDING_BASE_URL`、`EMBEDDING_MODEL`（默认 `gemini-embedding-001`）
- `RERANK_API_KEY`、`RERANK_BASE_URL`、`RERANK_MODEL`
- `ASR_MODE`（`doubao_asr`、`openai_whisper`、`local`、`faster_whisper`）、`ASR_API_KEY`、`ASR_BASE_URL`、`ASR_MODEL`
- `SMTP_HOST`、`SMTP_PORT`、`SMTP_USERNAME`、`SMTP_PASSWORD`、`SMTP_FROM`、`TTS_VOICE`
- `MEETINGMIND_OFFLINE_MODEL_DIR`、`MEETINGMIND_TRANSLATION_DIR`

## 自动化测试

```powershell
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
