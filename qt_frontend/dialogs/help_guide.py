"""Contextual in-app User Guide and keyboard shortcuts dialog."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QDialog, QHBoxLayout, QLabel, QVBoxLayout
from qfluentwidgets import ComboBox, PrimaryPushButton, PushButton, StrongBodyLabel, SubtitleLabel

from qt_frontend.theme import apply_surface_qss, palette_tokens

SAMPLE_SUMMARY = "本周先在华东仓上线新版扫码入库，并提前准备离线扫码方案以应对旧款扫码枪断网。"

GUIDE_SECTIONS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "快速开始",
        "创建会议或运行示例流程",
        "在会议大厅点击「新建会议」(Ctrl+N)，填写标题与源/目标语言。也可以点击「识别示例录音」或「用示例文字」快速体验完整流程。",
        "「识别示例录音」会新建一场独立会议并调用本地语音识别处理约 25 秒的合成音频；「用示例文字」直接导入五句文本，跳过语音识别阶段。",
        "每场会议的数据相互独立，可随时在会议大厅新增或删除。",
    ),
    (
        "转写与校对",
        "录音上传、实时录入与逐句修订",
        "在「录音与转写」标签页上传 WAV/MP3/M4A/OGG/WEBM/FLAC 录音、使用本地麦克风录音，或导入多行文字稿。",
        "点击表格中带 ▶ 的时间戳可联动回放主录音。右侧校对栏支持修订说话人、原文、校对稿和译文，修改原文后对应旧译文会被清空以防错配。",
        "识别完成后如出现未标注说话人，可使用「批量替换说话人」快速统一命名。",
    ),
    (
        "纪要与依据",
        "自动生成结构化纪要并追溯来源",
        "点击右上角「生成纪要」，系统会按整理、术语纠偏、知识库检索、纪要生成、待办抽取五个步骤流式执行。",
        "右侧「生成依据」展示命中的术语修正记录与知识库检索片段，方便对照原话核对决议、风险与责任人。",
        "未配置外部大模型时，系统使用本地规则提取生成纪要；配置 OpenAI 兼容服务后可切换为大模型推理。",
    ),
    (
        "版本与对比",
        "卡片编辑、Markdown 与历史回滚",
        "在「纪要与版本」切换卡片编辑或 Markdown 编辑模式，保存后会自动生成新的不可变版本快照。",
        "右侧「版本历史」支持查看任意两个版本的文本差异，并可一键回滚（回滚会生成新版本，历史记录始终保留）。",
        "如遇到并发版本冲突，界面会保留当前本地草稿，支持核对最新版本后另存。",
    ),
    (
        "双语与问答",
        "中英双向翻译、悬浮字幕与语音问答",
        "在「双语对照」点击「翻译转写」可生成逐句双语对照；点击「悬浮字幕」可在会议期间同步显示实时字幕。",
        "打开「会议问答」可通过文字或语音提问，结合当前会议转写、知识库和只读 SQL 查询返回答案及依据。",
        "模型译文中的金额、日期、专有名词和否定句建议人工复核；缺少翻译模型时将标注「词表参考」。",
    ),
    (
        "待办与交付",
        "核对任务来源并生成邮件草稿",
        "在「确认待办」标签页点击时间列回听原句或定位发言，核实负责人与截止日期后批量确认或单独勾选确认。",
        "确认后可点击「生成邮件草稿」整理跟进邮件，支持编辑与导出 .eml；纪要正文支持导出 Markdown 或 HTML 报告。",
        "需要沉淀至后续检索时，可在纪要页点击「发布入库」将其归档为历史纪要。",
    ),
    (
        "知识库管理",
        "维护五类知识源与混合检索",
        "在「知识库中心」管理项目资料、历史纪要、专业术语表和会议模板，支持 PDF/DOCX 文件上传解析。",
        "检索页面支持按来源类别与组织范围过滤，结合 BM25 与 TF-IDF 混合打分（可选外部向量服务精排）。",
        "在术语表中维护常见同音误识别别名，可显著提升转写后自动纠偏的命中率。",
    ),
    (
        "后台与设置",
        "业务数据维护、审计与模型配置",
        "在「后台管理与分析」维护组织架构、会议室、参会人、会议、纪要与待办，并查看统计图表。",
        "「Agent 审计」提供每次运行的工具调用轨迹，以及提示词模板与已注册工具定义。",
        "「系统设置」支持分别配置 LLM、Embedding 和 ASR 参数并在线测试连通性；重置操作会清空当前工作区，请提前备份数据目录。",
    ),
    (
        "快捷键速查",
        "常用桌面操作快捷键",
        "Ctrl+N：新建会议    Ctrl+K：全局搜索    Ctrl+1 ~ Ctrl+4：切换四大主页面    F1：打开使用指南。",
        "在会议工作台底部的发言输入框中按 Enter，可直接向当前会议追加实时发言并同步到悬浮字幕窗口。",
        "深浅色主题切换位于左下角导航栏底部，切换后会即时更新图表、标签与 Markdown 预览。",
    ),
)

# Compatibility alias for existing callers.
STEPS = GUIDE_SECTIONS


class HelpGuideDialog(QDialog):
    """Read-only contextual user guide dialog."""

    def __init__(self, index: int = 0, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("MeetingMind  ·  使用指南")
        self.resize(560, 440)
        self.setMinimumWidth(500)
        apply_surface_qss(self)
        tokens = palette_tokens()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(12)

        self.select = ComboBox(self)
        for number, (short, *_) in enumerate(GUIDE_SECTIONS, 1):
            self.select.addItem(f"{number:02d}    {short}")
        self.select.setFixedWidth(185)

        top = QHBoxLayout()
        top.addWidget(self.select)
        top.addStretch()
        top.addWidget(StrongBodyLabel("功能说明与快捷键", self))
        layout.addLayout(top)

        self.heading = SubtitleLabel("", self)
        self.heading.setWordWrap(True)
        layout.addWidget(self.heading)

        self.action = QLabel(self)
        self.speech = QLabel(self)
        self.tip = QLabel(self)
        for label in (self.action, self.speech, self.tip):
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.action.setStyleSheet(f"font-size: 14px; color:{tokens['text']};")
        self.speech.setStyleSheet(
            f"background:{tokens['accent_bg']};border:1px solid {tokens['accent_border']};"
            f"border-radius:7px;padding:12px;font-size:14px;color:{tokens['text']};"
        )
        self.tip.setStyleSheet(f"font-size: 13px;color:{tokens['text_secondary']};")

        layout.addWidget(self.action)
        layout.addWidget(StrongBodyLabel("说明", self))
        layout.addWidget(self.speech)
        layout.addWidget(self.tip)
        layout.addStretch()

        bottom = QHBoxLayout()
        self.prev = PushButton("上一节", self)
        self.next = PushButton("下一节", self)
        back = PrimaryPushButton("关闭", self)
        self.prev.clicked.connect(lambda: self.select.setCurrentIndex(self.select.currentIndex() - 1))
        self.next.clicked.connect(lambda: self.select.setCurrentIndex(self.select.currentIndex() + 1))
        back.clicked.connect(self.accept)
        bottom.addWidget(self.prev)
        bottom.addWidget(self.next)
        bottom.addStretch()
        bottom.addWidget(back)
        layout.addLayout(bottom)

        safe_idx = max(0, min(index, len(GUIDE_SECTIONS) - 1))
        self.select.currentIndexChanged.connect(self._display)
        self.select.setCurrentIndex(safe_idx)
        self._display(safe_idx)

    def _display(self, index: int) -> None:
        _, heading, action, detail, tip = GUIDE_SECTIONS[index]
        self.heading.setText(heading)
        self.action.setText(action)
        self.speech.setText(detail)
        self.tip.setText(tip)
        self.prev.setEnabled(index > 0)
        self.next.setEnabled(index < len(GUIDE_SECTIONS) - 1)


# Compatibility alias
DemoGuide = HelpGuideDialog
