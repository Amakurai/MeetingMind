# 本地模型与验收说明

## 课堂演示版

打开解压目录内的 `MeetingMind.exe`，标题会显示「独立演示区」。其默认数据目录为 `%LOCALAPPDATA%\MeetingMindDemo\workspace`。演示版带模型并清除从启动终端继承的云服务密钥，已有演示区数据库里自行保存的配置仍会生效。普通版本的目录规则见下表。

桌面端重演可从大厅点「识别示例录音」或「用示例文字」。按 F1 看到当前讲解。切换会议前先保存校对稿和译文。生成及保存时请等待处理完成。遇到版本冲突可以保留草稿或另存新版本。

## 选择运行方式

| 使用情形 | 操作 | 结果 |
| --- | --- | --- |
| Windows 目录版 | 保留整个 `dist\MeetingMind` 文件夹，打开其中的 `MeetingMind.exe` | 程序从旁边的 `_internal` 读取模型，适合日常使用 |
| Windows 单文件版 | 双击 `dist\MeetingMind.exe` | 运行时需要可写的临时目录和足够的解包空间 |
| 不带模型运行 | 导入已有文字稿，或先录音保存 | 本地录音不会自动变成场景示例文字。配置识别服务后可以重试 |
| 从源码运行 | 使用下方命令准备依赖，设置模型目录后启动 | 离线模型在首次使用时加载，应用不会在识别时自动下载权重 |

普通版本默认数据库位于 `%LOCALAPPDATA%\MeetingMind\data`，录音位于同级 `uploads`。两个版本使用相同的默认工作区。已有配置会保留。若想隔离数据，启动时使用 `--data-dir` 指定其他目录。迁移和升级前关闭程序并复制完整工作区，保留原路径信息。数据库备份本身不包含录音，机密配置也需妥善保管。

## 本机使用

1. 核对系统设置。默认语音模式为 `local`。若已有云端配置，页面会显示语音目标地址。语音、文本生成和向量检索是独立设置。要纯本地运行，请确认没有启用外部服务，也不要使用浏览器的在线听写。
2. 创建会议，选择源语言。录音停止后识别，也可上传本地文件。语音识别不区分多位说话人，需人工校对未标注的姓名。时间轴上的识别评分仅用于辅助校对。
3. 每场会议关联一份录音。上传新录音时，替换附件与覆盖原稿分别确认。替换前会验证可解码的样本，损坏或无法验证的新文件不会取代原录音。精简环境没有 PyAV 时，可先将压缩音频转为 PCM WAV。已保存的录音可在回放区重新识别。如已有文字稿，先确认是否替换整份稿件及人工校对内容。取消、识别失败、确认后又发生编辑时，保留原稿。重试不会追加一份重复文字。
4. 纪要依据文字稿生成。离线规则提取无法理解全部语境，请复核否定、负责人、期限与条件。人工编辑的内容请先保存为新版本。编辑器会同步正文内的标准摘要与摘要栏，两处均修改但内容不一致时会提示核对。修订后的 Markdown 和 HTML 以该版正文为准，正文增删待办不会改动任务面板，导出也不会再附上面板中的旧任务。桌面端生成或回滚期间暂停编辑。版本冲突时会显示版本号，并允许保留草稿或另存新版本。
5. 批量翻译支持中文和英文互译。校对原文、整理句或纠正术语后，受影响片段的旧译文会清除，请重新翻译。只改说话人或时间戳不影响译文。云端服务明确报告输出长度超限时，程序只拆分未完成的部分，最多再拆三层。重试仍未完成时保留先前的译文。兼容服务若省略终止原因，仍需人工核对末段。模型可能误解缩写、人名、语气和数字。金额、日期、时间与词表中的匹配项会尝试保留。若占位信息异常，相关句子以原文和核对提示展示。没有模型时，词表参考只进行短语替换。其他语言的完整翻译需配置兼容的文本服务。
6. 演示内容仅在新建数据库时载入。普通版本首次启动前可设置 `MEETINGMIND_SKIP_SEED=1` 跳过。后台重置会清除当前业务数据和自定义设置，不用于普通刷新。

## 构建和配置

本次 Windows 构建采用 Python 3.12 x64、Node.js 24。下列选项可单独使用。准备模型时需要联网和额外的临时存储空间，打包后可断网运行。

```powershell
.\build_exe.ps1 -Mode onedir -OfflineASR -OfflineTranslation
.\build_exe.ps1 -Mode onefile -OfflineASR -OfflineTranslation
```

源码方式使用项目根目录的 Python 环境。若通过 Python 脚本准备权重，请用同一环境安装可选依赖。

```powershell
python -m pip install -r backend\requirements.txt -r backend\requirements-offline.txt
$models = Join-Path $env:LOCALAPPDATA "MeetingMindModels"
$env:MEETINGMIND_OFFLINE_MODEL_DIR = Join-Path $models "whisper-small"
$env:MEETINGMIND_TRANSLATION_DIR = Join-Path $models "translation"
python scripts\prepare_offline_model.py $env:MEETINGMIND_OFFLINE_MODEL_DIR
python scripts\prepare_translation_models.py $env:MEETINGMIND_TRANSLATION_DIR
```

语音模型目录需要 `config.json`、`model.bin`、`tokenizer.json`、`vocabulary.txt`。中英翻译目录包含 `zh-en` 和 `en-zh` 两个子目录。已有原版翻译模型压缩包时，可向准备脚本传入 `--archives` 指定存放 `zho-eng.zip` 和 `eng-zho.zip` 的目录。脚本校验文件摘要后再转换，重新构建时复用已校验的副本。自定义下载路径不要放进 Git。

## 目录演示版自检

在 Windows 上从解压后的程序目录执行下列命令。它在新目录中打开隐藏窗口，走示例录音、纪要、版本、翻译、语音问答、静音定位、待办确认和邮件草稿链路。这个自检只适用于带本地模型和演示素材的 Windows 桌面版。

```powershell
$run = Join-Path $env:TEMP ("MeetingMind-demo-" + [guid]::NewGuid())
$exe = Resolve-Path ".\MeetingMind.exe"
$process = Start-Process -FilePath $exe -WindowStyle Hidden -Wait -PassThru -ArgumentList @(
    "--smoke-test", "--smoke-demo", "--port", "0",
    "--data-dir", ('"{0}"' -f $run), "--smoke-out", ('"{0}.json"' -f $run)
)
$process.ExitCode
Get-Content -LiteralPath "$run.json" -Raw -Encoding UTF8
```

## 本地验收

在新的临时目录内用本人有权使用的短录音验证。以下例子会创建独立工作区并保留自检结果。启动命令中的录音路径需要对应实际文件。不要使用只有脉冲的测试 WAV 检验人声识别。

```powershell
$run = Join-Path $env:TEMP ("MeetingMind-check-" + [guid]::NewGuid())
$exe = Resolve-Path ".\dist\MeetingMind\MeetingMind.exe"
Start-Process -FilePath $exe -WindowStyle Hidden -Wait -ArgumentList @(
    "--smoke-test", "--port", "0",
    "--data-dir", ('"{0}"' -f $run),
    "--smoke-out", ('"{0}.json"' -f $run),
    "--smoke-audio", '"C:\Samples\meeting.wav"', "--smoke-language", "zh"
)
Get-Content -LiteralPath "$run.json" -Encoding UTF8
```

基础自检验证启动、静态资源、演示库和接口路由。加入 `--smoke-audio` 后还需通过本地识别、文字稿与纪要回读、导出。已安装相应方向的翻译模型时也会回读译文。自检不控制桌面窗口，不能代替真实麦克风权限、长会、多人口音及付费服务测试。

## 接口兼容与冲突

- 音频上传响应的 `status` 取值为 `transcribed`、`audio_only`、`no_speech` 或 `unavailable`。以 `replaced_existing` 判断本次是否实际替换了文字稿。
- 上传使用表单字段 `replace_audio`、`expected_audio`、`expected_asr_target` 和 `replace_existing`。重试使用 `POST /api/meetings/{id}/transcripts/retranscribe`。已有文字稿且未传查询参数 `replace_existing=true` 时返回 HTTP 409。桌面端还会传入原录音路径、看到的识别目标和确认时的 `expected_updated_at`，避免覆盖新校对内容或把录音发给变化后的识别服务。
- 生成、保存和回滚纪要可传入 `expected_version`。首次生成使用 0。收到 HTTP 409 时先保留草稿并读取最新内容。用户确认另存旧草稿时，`expected_version` 仍为当前已核对的版本，`draft_base_version` 标记最初编辑的版本，用于区分标题、摘要及正文的修改。再次发生并发写入仍会被拒绝。
- 读取系统设置时不会返回明文 API Key。省略密钥字段会保留原值，传空字符串会清除。界面通过专门的清除操作发出该请求。
- 数据库仍按 UTC 保存时间。桌面界面和本机报告按所在设备的时区显示，纯日期不做时区偏移。

## 模型来源

语音使用 [Systran 转换的 Whisper small](https://huggingface.co/Systran/faster-whisper-small/tree/536b0662742c02347bc0e980a01041f333bce120)，保留 [Whisper 许可](Whisper-LICENSE.txt)。翻译使用赫尔辛基大学 Language Technology Research Group 发布的 [OPUS-MT 中译英](https://object.pouta.csc.fi/Tatoeba-MT-models/zho-eng/opus-2020-07-17.zip) 与 [英译中](https://object.pouta.csc.fi/Tatoeba-MT-models/eng-zho/opus-2020-07-17.zip) 原始 Marian 模型。按 [CTranslate2 的 OPUS-MT 指南](https://opennmt.net/CTranslate2/guides/opus_mt.html) 转换为 CPU INT8。两个原始包的许可文件均为 CC BY 4.0，转换后的目录保留原始说明、许可、来源和转换记录。
