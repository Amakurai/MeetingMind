# MeetingMind — 智能会议纪要、多语种实时同传与知识库 RAG Agent 桌面系统 (v2.1)

MeetingMind 是一套面向**企业会议、高校课堂、跨国研讨与客户/招聘访谈**场景的一体化 AI 会议协同桌面软件，集成了**本地录音/上传与语音转写、沉浸式大屏双语同传字幕、五大知识源混合 RAG 检索与智能术语挖掘、九大工具纪要 Agent 编排（含严格只读 SQL Agent 与 SSE 流式问答）、多版本纪要 Diff/回滚与应用内 HTML 报告打印导出、待办确认闭环**以及**可视化后台管理系统**。

v2.1 全面升级为**单进程独立 Windows 桌面应用（`.exe`）**：不再需要前后端分离分别启动，双击即可打开原生 Edge WebView2 桌面窗口，内置**高质量离线确定性降级引擎**（零配置 100% 离线可用），配置任意 OpenAI-compatible API Key 后自动无缝升级为真实大模型与 Whisper 云端推理。

---

## 核心特性（v2.1 桌面端与全面优化）

1. **一体化单进程 Windows 桌面端（`MeetingMind.exe`）**：
   - 将 FastAPI + SQLite 后端与预构建 React 静态工作台打包为单个独立桌面可执行文件（`dist\MeetingMind.exe`，约 33 MB），内置 Edge WebView2 原生窗口与自动降级机制（WebView2 不可用时自动切换 Edge/Chrome `--app=` 独立窗口 + 系统托盘）。
   - 支持单实例防重复启动（重复双击自动聚焦已有窗口）、原生 Windows 另存为对话框、一键打开本地数据目录、SQLite WAL 热备份（`sqlite3.backup()`）、便携模式（`--portable`）及关闭窗口自动优雅落盘（`PRAGMA wal_checkpoint(TRUNCATE)`）。
2. **本地麦克风录音、语音转写与点击时间戳联动**：
   - 支持浏览器/WebView 本地麦克风实时录音（`MediaRecorder` 自动转 16 kHz 单声道 WAV 上传）及 WAV/MP3/M4A/OGG/WEBM/FLAC 音频上传（200 MB 流式上传防护）；纯 Python 真实解析 WAV 时长与 RMS 能量 VAD 分段。
   - 点击任意转写片段或待办事项时间戳即可直接跳转并播放对应秒数录音；内置 3 份可播放演示 WAV，支持批量文本导入、WebSocket 全双工实时推流与断线指数退避重连、发言人统计、SRT/TXT/JSON 原生另存导出。
3. **沉浸式大屏双语同传字幕模式（Live Caption Theater Mode）**：
   - 深色剧场风全屏双语字幕视图，支持三档字号切换、底部实时发送发言与一键模拟同传上屏；支持 **中→英** 与 **英→中** 双向同传与润色。
4. **五大知识源混合 RAG 检索与智能术语挖掘**：
   - 统一索引**项目资料、历史纪要、专业术语表、参会人档案、会议模板**（文档上传支持 20 MB 安全限流）；
   - 纯 Python 中英文混合分词 + 段落 overlap 切片 + **BM25 + TF-IDF 余弦混合排序**（可选接入 Embedding API）；v2.1 升级为线程安全单调缓存版本 + 正则/Embedding LRU 缓存，编辑术语/模板即时生效且内存有界。
5. **九大工具纪要 Agent、加固只读 SQL 分析与流式问答**：
   - 编排转写整理、术语纠偏、混合 RAG 检索、模板化纪要生成、待办抽取、双语翻译润色、**安全加固只读 `SELECT` SQL Agent**（SQLite 词法校验拦截引号/反引号/方括号/逗号连接绕过、禁止访问 `system_settings` 敏感配置、独立只读连接防止连接池污染）、SSE 非阻塞流式问答、中英双语跟进邮件草稿。
   - 新增零依赖 XSS 安全 Markdown 渲染器（覆盖问答抽屉、双语对照与纪要分栏预览）及**应用内 HTML 报告预览模态框**（一键打印 / 另存 PDF / 另存 HTML）。
6. **可视化后台管理、桌面快捷键与全局体验优化**：
   - SQL 聚合加速的仪表盘与多维度图表分析面板、7 大模块完整 CRUD、模型连通性在线检测与一键重置演示数据；
   - 新增全局 `ErrorBoundary` 崩溃恢复保护、可折叠侧边栏、未保存纪要离开提醒及桌面快捷键（`Ctrl+K` 全局搜索、`Ctrl+N` 新建会议、`Ctrl+1..4` 页面切换、`Esc` 关闭弹窗/抽屉）。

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
# 默认：以单进程一体化桌面窗口启动（若缺少 frontend/dist 会自动构建）
.\start.ps1

# 启动已打包的 dist\MeetingMind.exe（可组合 -Portable / -Browser）
.\start.ps1 -Exe
.\start.ps1 -Exe -Portable

# 开发者热重载模式（分别启动 FastAPI 后端 + Vite HMR 前端开发服务器）
.\start.ps1 -Dev
.\start.ps1 -Dev -BackendPort 18080 -FrontendPort 15173 -Reload
```

---

## 一键打包生成独立 `.exe`（`build_exe.ps1`）

项目提供全自动洁净打包脚本，会自动完成：
1. 前端 TypeScript 校验与 Vite 生产构建（`frontend/dist`）；
2. 在纯 ASCII 路径 `%LOCALAPPDATA%\MeetingMindBuildVenv` 创建/复用基于官方 CPython 的精简虚拟环境（避免 Anaconda 全局环境膨胀与低完整性/中文目录 `venv` 限制）；
3. 调用 `PyInstaller` + `MeetingMind.spec` 打包前端静态资源、演示 WAV、应用图标及 WebView2 运行时桥接库；
4. 自动执行 `--smoke-test` 验证健康检查、SPA 静态页面、资源文件与示例会议数据。

```powershell
# 默认打包单文件独立桌面程序 -> dist\MeetingMind.exe（约 33 MB）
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

## 预置演示数据（自动幂等初始化）

首次启动自动幂等灌入全套跨场景演示数据（亦可在「后台管理 -> 系统设置」点击「重置演示数据」一键恢复）：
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

默认零配置即可 100% 离线运行。如需接入真实大模型或 Whisper API，可通过以下任一方式配置：

1. **后台管理页面动态配置（推荐）**：进入「后台管理 -> 系统设置」，填写 `LLM Base URL`、`LLM API Key`、`LLM Model` 及 `ASR 模式`，保存后可点击「测试模型连通性」在线验证延迟与引擎模式。
2. **环境变量配置**：
   - `MEETINGMIND_DATA_DIR`（自定义本地数据目录）
   - `MEETINGMIND_HOST`（默认 `127.0.0.1`） / `MEETINGMIND_PORT`（默认 `18080`）
   - `LLM_API_KEY` / `OPENAI_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL`
   - `EMBEDDING_API_KEY` / `EMBEDDING_BASE_URL` / `EMBEDDING_MODEL`
   - `ASR_MODE`（`local` | `whisper_api` | `faster_whisper`）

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
npx tsc --noEmit
npm run build
```

### 桌面端一键打包与自检

```powershell
.\build_exe.ps1 -Mode onefile
```
