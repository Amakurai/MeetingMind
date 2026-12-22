# 本地模型与离线工作流

## 沙箱模式

启动时传入 `--demo`（或打包时带有沙箱标记文件）会启用隔离沙箱模式，窗口标题显示「沙箱模式」。默认数据目录为 `%LOCALAPPDATA%\MeetingMind\sandbox`。沙箱模式会清除从启动终端继承的云服务密钥并强制 `ASR_MODE=local` 与 `HF_HUB_OFFLINE=1`；数据库内已手动保存的配置仍会生效。

## 运行方式选择

| 使用情形 | 操作 | 结果 |
| --- | --- | --- |
| Windows 目录版 | 保留整个 `dist\MeetingMind` 文件夹，运行其中的 `MeetingMind.exe` | 从旁边的 `_internal` 读取模型，冷启动更快 |
| Windows 单文件版 | 运行 `dist\MeetingMind.exe` | 需要可写的临时目录与足够解包空间 |
| 不带模型运行 | 导入已有文字稿，或先保存录音 | 未配置识别服务时不会用模拟文本替代录音；配置后可重试 |
| 源码运行 | 安装离线依赖并指定模型目录环境变量 | 本地模型按需加载，识别时不会自动下载权重 |

常规版本默认数据库位于 `%LOCALAPPDATA%\MeetingMind\data`，录音位于同级 `uploads`。如需隔离多份数据，可传入 `--data-dir`。迁移或备份前请退出程序并复制完整工作区。

## 本地使用说明

1. **系统设置核对**：默认语音模式为 `local`。语音、文本生成与向量检索相互独立，纯本地运行请勿配置外部服务。
2. **录音与转写**：新建会议并选择源语言。本地模型识别不自动区分多人声纹，未标注说话人可手动修订或批量替换。
3. **录音替换与防覆盖**：每场会议关联一份主录音。上传新录音时替换附件与覆盖文字稿需分别确认，替换前会校验可解码性。已有文字稿重新识别须显式确认，并发编辑冲突时会拒绝覆盖。
4. **纪要修订与版本**：无外部文本大模型时，离线规则提取可能无法覆盖所有隐含语境，建议人工复核否定句、负责人和截止日期。编辑后保存会生成新版本，并发冲突时保留本地草稿供另存。
5. **双向翻译**：支持中英文互译。修订原文、整理句或术语后，受影响片段的旧译文会被清除。缺少本地翻译模型时将显示「词表参考」标识。
6. **初始数据**：示例数据仅在新建空数据库时自动载入，可通过 `MEETINGMIND_SKIP_SEED=1` 跳过。后台重置会清空当前工作区业务数据与设置。

## 构建与本地模型准备

Windows 构建环境采用 Python 3.12 x64 与 Node.js 24：

```powershell
.\build_exe.ps1 -Mode onedir -OfflineASR -OfflineTranslation
.\build_exe.ps1 -Mode onefile -OfflineASR -OfflineTranslation
```

源码环境准备离线权重：

```powershell
python -m pip install -r backend\requirements.txt -r backend\requirements-offline.txt
$models = Join-Path $env:LOCALAPPDATA "MeetingMindModels"
$env:MEETINGMIND_OFFLINE_MODEL_DIR = Join-Path $models "whisper-small"
$env:MEETINGMIND_TRANSLATION_DIR = Join-Path $models "translation"
python scripts\prepare_offline_model.py $env:MEETINGMIND_OFFLINE_MODEL_DIR
python scripts\prepare_translation_models.py $env:MEETINGMIND_TRANSLATION_DIR
```

语音模型目录需要 `config.json`、`model.bin`、`tokenizer.json`、`vocabulary.txt`；中英翻译目录包含 `zh-en` 与 `en-zh` 两个子目录。已有原始翻译模型压缩包时，可传 `--archives` 复用。

## 自动化自检

### 隐藏原生窗口自检（适用于带模型与示例音频的构建）

```powershell
$run = Join-Path $env:TEMP ("MeetingMind-check-" + [guid]::NewGuid())
$exe = Resolve-Path ".\MeetingMind.exe"
$process = Start-Process -FilePath $exe -WindowStyle Hidden -Wait -PassThru -ArgumentList @(
    "--smoke-test", "--smoke-demo", "--port", "0",
    "--data-dir", ('"{0}"' -f $run), "--smoke-out", ('"{0}.json"' -f $run)
)
$process.ExitCode
Get-Content -LiteralPath "$run.json" -Raw -Encoding UTF8
```

### 指定音频自检

```powershell
$run = Join-Path $env:TEMP ("MeetingMind-audio-" + [guid]::NewGuid())
$exe = Resolve-Path ".\dist\MeetingMind\MeetingMind.exe"
Start-Process -FilePath $exe -WindowStyle Hidden -Wait -ArgumentList @(
    "--smoke-test", "--port", "0",
    "--data-dir", ('"{0}"' -f $run),
    "--smoke-out", ('"{0}.json"' -f $run),
    "--smoke-audio", '"C:\Samples\meeting.wav"', "--smoke-language", "zh"
)
Get-Content -LiteralPath "$run.json" -Encoding UTF8
```

## 接口兼容与并发控制

- 音频上传响应 `status` 取值为 `transcribed`、`audio_only`、`no_speech` 或 `unavailable`，以 `replaced_existing` 判断是否替换了旧稿。
- 重试识别接口为 `POST /api/meetings/{id}/transcripts/retranscribe`。已有文字稿且未传 `replace_existing=true` 时返回 HTTP 409；支持传入 `expected_updated_at` 防止覆盖新编辑。
- 生成、保存与回滚纪要支持 `expected_version`（首次生成为 `0`），冲突返回 HTTP 409。另存草稿可通过 `draft_base_version` 标识初始编辑版本。
- 系统设置 GET 接口不返回明文 API Key；省略密钥字段保留原值，传空字符串清除。
- 数据库以 UTC 存储时间，桌面界面与报告按本地时区展示。

## 模型来源与许可

- 语音识别：[Systran faster-whisper-small](https://huggingface.co/Systran/faster-whisper-small/tree/536b0662742c02347bc0e980a01041f333bce120)，许可文件见 [Whisper-LICENSE.txt](Whisper-LICENSE.txt)。
- 双向翻译：赫尔辛基大学 Language Technology Research Group 发布的 [OPUS-MT 中译英](https://object.pouta.csc.fi/Tatoeba-MT-models/zho-eng/opus-2020-07-17.zip) 与 [英译中](https://object.pouta.csc.fi/Tatoeba-MT-models/eng-zho/opus-2020-07-17.zip)（CC BY 4.0），按 CTranslate2 指南转换为 CPU INT8。
