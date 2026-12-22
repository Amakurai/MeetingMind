# MeetingMind 智能会议同传与纪要系统 v2.4.0

[验收对照与三分钟讲稿](docs/验收与演示.md) · [需求与架构](docs/architecture_and_requirements.md) · [本地模型与自检](docs/offline-workflow.md)

### 第一次演示

解压 `MeetingMind-v2.4.0-Windows-x64-Offline.zip` 后保留整个文件夹，运行其中的 `MeetingMind/MeetingMind.exe`。看到标题「独立演示区」后，在会议大厅点 **识别示例录音**。跟着右上角按钮走完转写、纪要、翻译和待办。按 **F1** 查看当前步骤和话术。时间紧时可选 **用示例文字**。

演示版带 Whisper small 和 OPUS-MT 双向中英翻译模型。未配置文本大模型时，纪要使用规则提取，问答结合转写检索、知识库和只读 SQL。可在「后台管理与分析 → Agent 审计」分别查看执行轨迹和提示词设计。示例音频由 Windows SAPI 合成。六场预置案例用于浏览业务数据，配套短音频和说明文字不逐句对应。

### 使用自己的材料

1. 新建会议，选择源语言和目标语言。在「录音与转写」中上传文件、使用本地录音或实时同传。也能导入多行文字，或在底部输入一句发言，按回车同步到悬浮字幕。
2. 每场会议只关联一份主录音。已有文字稿时，桌面端会在重新识别或上传前询问是否替换。要保留上一份转写和校对内容，请另建会议。识别未成功时可以重试。
3. 先校对人名、专业术语和期限。已识别的主录音可点时间回听。点击「生成纪要」查看生成依据和待确认任务。
4. 在卡片或 Markdown 中修改，保存为新版本后可对比、回滚、发布入库或导出。若有版本冲突，可以保留本地草稿或确认将草稿另存为新版本。任务面板的状态与保存的纪要快照分开维护。
5. 双语对照可翻译文字稿和纪要。原文变化后要重新翻译。模型译文中的金额、日期、人名、否定句需核对。缺少模型时的「词表参考」仅替换词表短语。

## 主要功能

- PyQt6 和 PyQt6-Fluent-Widgets 提供原生 Windows 桌面界面，FastAPI 和 SQLite 在本机运行。支持浅色和深色、全局搜索（Ctrl+K）、新建会议（Ctrl+N）、四个主页面（Ctrl+1 到 Ctrl+4）和演示讲解（F1）。另有可选 React 网页前端。
- Windows 麦克风以 16 kHz 单声道 PCM 采集。实时模式按停顿分片，按序提交、跳过静音并经 WebSocket 同步字幕。分片不覆盖主录音。支持 WAV、MP3、M4A、OGG、WEBM 和 FLAC 上传，支持 SRT、TXT 和 JSON 转写导出。
- 项目资料、历史纪要、专业术语、参会人档案、会议模板统一检索。资料支持 PDF 和 DOCX 抽取，使用 BM25 与 TF-IDF 余弦组合打分，可选外部向量服务。纪要可发布到知识库。
- Agent 的五步生成过程通过 SSE 推送。后端提供 9 个工具定义与 11 个双语提示词模板。可以查看原句、匹配资料和 SQL 结果，按负责人确认任务，生成、编辑和导出邮件草稿。
- 后台管理组织、会议室、参会人、会议、纪要和待办，另有 Agent 审计、统计图表和系统设置。

## 快速开始（Windows 独立桌面版）

### 方式一　自行构建的普通单文件版

以下示例适用于自行构建的常规单文件版本。本次课堂演示请使用上面的目录版。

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

> 如源码目录下的程序无法直接打开，可把完整程序目录复制到普通用户目录后再运行。目录版需要保留整个 `_internal` 文件夹。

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
# 课堂演示目录版，含本地模型、独立工作区和隐藏窗口全流程自检
.\build_exe.ps1 -Mode onedir -Demo -OfflineASR -OfflineTranslation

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
| 课堂演示版或 `--demo` | `%LOCALAPPDATA%\MeetingMindDemo\workspace\data\` 与 `uploads\` | `%LOCALAPPDATA%\MeetingMindDemo\workspace\logs\desktop.log` |
| 默认桌面 EXE 模式 | `%LOCALAPPDATA%\MeetingMind\data\` 与 `uploads\` | `%LOCALAPPDATA%\MeetingMind\logs\desktop.log` |
| 便携模式 (`--portable`) | `<程序所在目录>\MeetingMindData\data\` 与 `uploads\` | `<程序所在目录>\MeetingMindData\logs\desktop.log` |
| 自定义目录 (`--data-dir`) | `<指定目录>\data\` 与 `uploads\` | `<指定目录>\logs\desktop.log` |
| 源码开发模式 (`-Dev`) | `backend\data\` 与 `backend\uploads\` | 控制台 / `backend\logs\` |

---

## 预置演示数据

只在首次建库时自动载入示例。普通模式在新建库前设置 `MEETINGMIND_SKIP_SEED=1` 可跳过。后续启动会保留已有库和删除记录。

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
Set-Location -LiteralPath backend
python -m pip install -r requirements-dev.txt
python -m pytest -v
```

### 前端类型检查与生产构建

```powershell
Set-Location -LiteralPath frontend
npm ci
npm test
npm run build
```

### 桌面端一键打包与自检

```powershell
.\build_exe.ps1 -Mode onefile
```
