# MeetingMind — 智能会议纪要、多语种实时同传与知识库 RAG Agent 桌面系统 (v2.3)

MeetingMind 是一套面向**企业会议、高校课堂、跨国研讨与客户/招聘访谈**场景的一体化 AI 会议协同桌面软件，集成了**本地录音/上传与语音转写、沉浸式大屏双语同传字幕、五大知识源混合 RAG 检索与智能术语挖掘、九大工具纪要 Agent 编排（含严格只读 SQL Agent 与 SSE 流式问答）、多版本纪要 Diff/回滚与应用内 HTML 报告打印导出、待办确认闭环**以及**可视化后台管理系统**。

Windows 版将前后端封装在同一个程序中。带模型的版本支持本机录音识别和中英互译，精简版支持录音保存、文字稿导入、离线整理与检索。外部语音和语言服务分别配置，使用前请核对录音和文字的发送目标。

### 第一次使用

1. 新建会议并选好源语言与目标翻译语言（自动读取系统设置默认偏好，并实时校验会议室排期冲突）。点击「本地录音」或「准实时同传收音」直接通过麦克风采集 16kHz WAV 分片并自动识别翻译，也可拖入已有音频文件。预置的 3 份示例 WAV 均为 16kHz 单声道真实中英文语音（可直接用于离线或云端语音识别验收）。
2. 识别失败时可另存或重试。每场会议只关联一份录音。上传新录音时，程序会先确认替换意图并检查新文件能否解码。是否同时覆盖文字稿由「覆盖旧转写」控制。对当前录音重新识别时，已有稿件会单独要求确认，识别成功才整稿替换，不会重复追加。
3. 先听原声校对「未标注」的说话人和专有名词，再运行纪要生成。离线纪要按原文提取，待办由人确认。未识别出的结论、指派或期限仍需核对。旧数据中标记为模拟的片段不会被自动删除。
4. 「双语翻译与同传」可以翻译文字稿和纪要。校对后，原文有变化的条目需重新翻译。机器译文中的金额、日期、人名和否定句需要人工核对。标注「词表参考」的内容只做了词语替换。
5. 人工编辑纪要后先保存新版本，再打印或导出。遇到版本冲突，可预览最新内容，选择载入新版或确认将草稿另存。修订后的完整正文按该版内容导出，任务面板里的后续变更需单独维护。

详见[本地模型与验收说明](docs/offline-workflow.md)。

---

## 核心特性（v2.3 原生 Windows 11 Fluent 桌面版与全流程闭环）

1. **原生 PyQt6 + Windows 11 Fluent Design 单进程桌面端（`MeetingMind.exe`）**：
   - 彻底告别 Web 壳套页面感，采用 **`PyQt6` + `PyQt6-Fluent-Widgets`** 重构原生 Windows 11 Fluent 桌面界面（深青灰 `#0F766E` 主题色、支持浅色/深色模式实时切换、无边框 Fluent 侧栏导航、`QPainter` 抗锯齿统计图表、高密度表格与分页栏），内嵌 FastAPI + SQLite 本地引擎于单一进程中运行。
   - 同时保留可选的 `--webview` / `--browser` / `-Dev` Web 启动模式；支持单实例防重复启动、原生 Windows 文件对话框、一键打开本地数据目录、SQLite WAL 热备份（`sqlite3.backup()`）、便携模式（`--portable`）与关闭自动优雅落盘（`PRAGMA wal_checkpoint(TRUNCATE)`）。
2. **原生 Windows 音频采集、准实时麦克风同传与批量转写校对**：
   - 内置 Windows 原生 WinMM / QtMultimedia 16kHz 单声道 PCM 采集引擎，支持本地整段录音与**准实时分段收音同传**（`POST /api/meetings/{id}/transcripts/live-chunk`，4 秒 16kHz PCM WAV 分片 + 静音门限跳过 + WebSocket 实时广播，且不覆盖会议主录音）及 WAV/MP3/M4A/OGG/WEBM/FLAC 音频上传（200 MB 流式上传防护）。
   - 内置 3 份真实中英文口语人声演示 WAV（`demo_meeting_weekly.wav`、`demo_meeting_classroom.wav`、`demo_meeting_medai_en.wav`）；转写面板支持点击时间戳联动回放、右侧句段校对面板、批量替换说话人、合并相邻片段以及 SRT/TXT/JSON 原生导出。
3. **独立置顶半透明桌面悬浮同传字幕窗（`FloatingCaptionWindow`）与译文校对**：
   - 原生 Windows 置顶无边框半透明悬浮字幕条，可自由拖拽悬浮于腾讯会议、Zoom、Teams 或 PPT 放映界面上方，支持字号 `A-/A+` 调节、WebSocket 实时同步与一键麦克风实时同传；工作台内置 **中→英 / 英→中** 双语对照校对视图（转写与纪要译文均可在线校对保存）。
4. **五大知识源混合 RAG 检索、真实 PDF/DOCX 解析与纪要一键归档**：
   - 统一索引**项目资料、历史纪要、专业术语表、参会人档案、会议模板**（支持真实二进制 `.pdf`、`PyMuPDF`/`pypdf` 与 `.docx`、`python-docx` 文档解析入库，20 MB 安全限流），并支持会议纪要一键归档至知识库「历史纪要」（自动幂等去重索引，知识库页同步展示已发布纪要）。
   - 纯 Python 中英文混合分词 + 段落 overlap 切片 + **BM25 + TF-IDF 余弦混合排序**（可选接入 Embedding API）；线程安全单调缓存版本 + 正则/Embedding LRU 缓存，编辑术语/模板即时生效且内存有界。
5. **OpenAI Function-Calling 九大工具纪要 Agent、SSE 实时进度与邮件闭环**：
   - 注册标准 OpenAI Tool Calling Schema（`GET /api/agent/tools`），编排转写整理（含 `TRANSCRIPT_ORGANIZE_PROMPT`）、术语纠偏（含 `TERMINOLOGY_CORRECTION_PROMPT`）、混合 RAG 检索、模板化纪要生成、待办抽取、双语翻译润色、**安全加固只读 `SELECT` SQL Agent**、**OpenAI Function-Calling 多轮工具调用 + SSE 流式语音问答**（支持麦克风直录语音转写提问 `POST /api/asr/transcribe-snippet`）以及跟进邮件草稿全生命周期（定制补充说明、在线编辑保存、删除、标准 RFC 5322 `.eml` 导出与 `mailto:` 唤起）。
   - 纪要生成通过 `POST /api/agent/meetings/{id}/generate-minutes/stream` 推送真实 5 阶段 SSE 进度；纪要支持**可视化结构化卡片双向同步编辑**、Markdown 编辑、多版本 Unified Diff 对比回滚以及应用内 HTML 打印报告预览导出。
6. **8 大模块企业级后台管理、桌面快捷键与全局体验优化**：
   - SQL 聚合加速的仪表盘与多维度图表分析面板；完整支持**组织层级管理（防多跳循环父子校验）、会议室排期冲突检测（HTTP 409 拦截与强制预约）、参会人档案、会议管理、纪要预览审校发布、待办管理、全局 Agent 运行审计（`agent_runs`）与系统设置（LLM / Embedding / ASR 三类服务独立配置与连通性测试、默认会议语言偏好）**，配合轻量分页与数据初始化工具。
   - 内置全局 `ErrorBoundary` 崩溃恢复保护、可折叠侧边栏、未保存纪要离开提醒及桌面快捷键（`Ctrl+K` 全局搜索、`Ctrl+N` 新建会议、`Ctrl+1..4` 页面切换、`Esc` 关闭弹窗/抽屉）。

详细需求分析、业务流程图、系统架构、15 张核心表 ER 模型与 API 契约见 [docs/architecture_and_requirements.md](docs/architecture_and_requirements.md)。

---

## 快速开始（Windows 独立桌面版）

### 方式一：直接运行独立桌面程序 `dist\MeetingMind.exe`（推荐）

构建完成后，直接运行独立单文件程序即可（无需安装 Python 或 Node.js）：

```powershell
# 默认原生桌面窗口模式（数据默认存储在 %LOCALAPPDATA%\MeetingMind）
.\dist\MeetingMind.exe

# 便携模式（数据保存在程序同级 MeetingMindData\ 目录，拷贝文件夹即可迁移）
.\dist\MeetingMind.exe --portable

# 指定自定义数据目录（完全支持中文路径）
.\dist\MeetingMind.exe --data-dir "D:\MeetingMind数据"

# 指定首选本地端口（默认优先 18080，占用时自动分配空闲端口；0 为自动分配）
.\dist\MeetingMind.exe --port 18080

# 使用 Edge/Chrome 独立应用窗口 (--app=) + 系统托盘模式
.\dist\MeetingMind.exe --browser

# 无窗口自动化自检模式（用于打包/CI 验收）
.\dist\MeetingMind.exe --smoke-test --port 0 --smoke-out "$env:TEMP\mm_smoke.json"
```

> **Windows 目录安全标签提示**：若项目源码目录位于带有 Windows `Low Mandatory Level` 标签的受限/沙盒父目录下，Windows 内核会阻止直接启动该目录下的 `.exe`（退出码 `0xC0000142`）。将 `dist\MeetingMind.exe` 复制到桌面、`%LOCALAPPDATA%\MeetingMind\` 或任意普通目录（支持中文路径）即可正常双击运行。

### 方式二：使用 `start.ps1` 一键启动

```powershell
# 默认：单进程启动原生 PyQt6 Windows 11 Fluent 桌面窗口（无需 Node.js）
.\start.ps1

# 启动已打包的 dist\MeetingMind.exe（可组合 -Portable / -Browser）
.\start.ps1 -Exe
.\start.ps1 -Exe -Portable

# 可选 Web / 开发者热重载模式（FastAPI + Vite HMR）
.\start.ps1 -Browser
.\start.ps1 -Dev -BackendPort 18080 -FrontendPort 15173 -Reload
```

---

## 一键打包生成独立 `.exe`（`build_exe.ps1`）

项目提供全自动洁净打包脚本，会自动完成：
1. 默认以纯 Python **PyQt6 + Windows 11 Fluent Design** 原生前端打包（无需强制编译 Node/Vite，兼容 `-SkipFrontendBuild`）；
2. 在纯 ASCII 路径 `%LOCALAPPDATA%\MeetingMindBuildVenv` 创建/复用基于官方 CPython 的精简虚拟环境（避免 Anaconda 全局环境膨胀与低完整性/中文目录 `venv` 限制）；
3. 调用 `PyInstaller` + `MeetingMind.spec` 打包 `qt_frontend`、`PyQt6`、`PyQt6-Fluent-Widgets`、演示 WAV 与全新 Win11 应用图标（剔除冗余 WebEngine/QtQuick 等大型子模块）；
4. 自动执行 `--smoke-test` 验证健康检查、`qt_frontend` 客户端就绪与示例会议数据。

```powershell
# 含语音识别和双向翻译，首次构建需联网准备本地模型
.\build_exe.ps1 -Mode onedir -OfflineASR -OfflineTranslation

# 默认精简版，不含模型
# dist\MeetingMind.exe
.\build_exe.ps1

# 打包目录版 -> dist\MeetingMind\MeetingMind.exe（冷启动更快）
.\build_exe.ps1 -Mode onedir

# 复用现有前端 dist 产物快速重打包
.\build_exe.ps1 -SkipFrontendBuild

# 强制重建洁净打包虚拟环境
.\build_exe.ps1 -RecreateVenv
```

### 本地数据与日志位置

| 模式 | 数据库与上传目录 | 运行日志 |
| --- | --- | --- |
| 默认桌面 EXE 模式 | `%LOCALAPPDATA%\MeetingMind\data\` 与 `uploads\` | `%LOCALAPPDATA%\MeetingMind\logs\desktop.log` |
| 便携模式 (`--portable`) | `<程序所在目录>\MeetingMindData\data\` 与 `uploads\` | `<程序所在目录>\MeetingMindData\logs\desktop.log` |
| 自定义目录 (`--data-dir`) | `<指定目录>\data\` 与 `uploads\` | `<指定目录>\logs\desktop.log` |
| 源码开发模式 (`-Dev`) | `backend\data\` 与 `backend\uploads\` | 控制台 / `backend\logs\` |

---

## 预置演示数据

只在首次建库时自动载入示例。新建库前设置 `MEETINGMIND_SKIP_SEED=1` 可跳过。后续启动会保留已有库和删除记录。

**重置演示数据会清空现有会议、录音关联与设置。** 数据库导出不含录音文件。重置、迁移或升级前请退出程序，另行备份完整数据目录，包括 `data` 与 `uploads`。恢复时请留意旧记录可能引用原绝对路径。

- **5 个组织**：星云智研科技有限公司、AI 产品与算法中心、未来计算研究院、国际医学影像 AI 协作联盟、云原生基础设施与网关研发部
- **6 间会议室**：涵盖大会议室、研发讨论室、阶梯报告厅、贵宾洽谈室、国际远程同传厅与架构评审作战室
- **12 位参会人**：含中英文别名、邮箱、部门职位与技术专长（含两位国际医学专家与云原生架构师）
- **6 套会议模板**：产品周会、高校课堂、客户访谈、技术架构评审、跨国学术双语研讨会、招聘面试评估
- **34 条专业术语表**：覆盖 `AI算法`、`云原生架构`、`金融合规`、`医学影像`、`研发管理` 五大领域，每条均内置常见 ASR 同音误识别别名
- **10 份知识库文档**：PRD、混合 RAG 设计、RFC-2026-04 网关设计、金融安全白皮书、医学影像多中心白皮书、课程大纲、面试题库与历史纪要
- **6 场完整跨场景示例会议**（含 3 份打包内置的 `demo_*.wav` 可直接播放演示录音）：
  1. MeetingMind v2.0 产品迭代周会（ZH→EN，含演示 WAV）
  2. 《AI 系统架构》第6讲：KV Cache、FlashAttention 与 Hybrid RAG 实战（ZH→EN，含演示 WAV）
  3. 华信金融企业客户访谈：跨国双语投研与私有化调研（ZH→EN）
  4. 国际医学影像大模型跨国研讨会（**EN→ZH 反向英译中同传**，含演示 WAV）
  5. 高并发分布式网关架构评审会（技术评审，ZH→EN）
  6. 资深大模型算法工程师终面访谈（招聘评估，ZH→EN）

---

## 可选外部大模型与 ASR 配置

1. **后台设置**。在「后台管理 → 系统设置」中可分别配置对话模型（LLM）、向量检索模型（Embedding）、语音识别模式（本地/云端 ASR）与新建会议默认语言，并可分别点击「测试 LLM 连通性」「测试 Embedding 连通性」「测试语音识别状态」进行在线检测。设置接口仅返回密钥是否已配置的布尔状态，留空保留原密钥，清除请使用界面清除操作。
2. **环境变量配置**：
   - `MEETINGMIND_DATA_DIR`（自定义本地数据目录）
   - `MEETINGMIND_HOST`（默认 `127.0.0.1`） / `MEETINGMIND_PORT`（默认 `18080`）
   - `LLM_API_KEY` / `OPENAI_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL`
   - `EMBEDDING_API_KEY` / `EMBEDDING_BASE_URL` / `EMBEDDING_MODEL`
   - `ASR_MODE`（`local`、`openai_whisper` 或 `faster_whisper`，兼容原有 `whisper_api`）
   - `ASR_API_KEY`、`ASR_BASE_URL`、`ASR_MODEL`
   - `MEETINGMIND_OFFLINE_MODEL_DIR` 与 `MEETINGMIND_TRANSLATION_DIR` 可指定外部本地模型目录

---

## 自动化测试与构建验证

### 后端全套测试（pytest）

```powershell
cd backend
python -m pytest -v
```

### 前端类型检查与生产构建

```powershell
cd frontend
npm ci
npm test
npm run build
```

### 桌面端一键打包与自检

```powershell
.\build_exe.ps1 -Mode onefile
```
