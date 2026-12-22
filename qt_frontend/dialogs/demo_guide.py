"""A short, contextual rehearsal guide for explaining one complete meeting."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QDialog, QHBoxLayout, QLabel, QVBoxLayout
from qfluentwidgets import ComboBox, PrimaryPushButton, PushButton, StrongBodyLabel, SubtitleLabel

from qt_frontend.theme import apply_surface_qss, palette_tokens

SAMPLE_SUMMARY = "先在教室试用双语字幕，提前准备录音，以应对网络不稳定。"
STEPS = (
    (
        "从大厅开始",
        "演示一次课堂测试的分工",
        "在会议大厅点「识别示例录音」。程序会新建一场会议，处理约 20 秒的合成录音。",
        "这次讨论要决定在哪里试用双语字幕，还要安排测试报告和备用录音。我们从录音开始，看看两件事最后交给了谁。",
        "时间紧可以点「用示例文字」。这种方式跳过了语音识别，讲解时请说明。",
    ),
    (
        "转写与校对",
        "先核对系统听到了什么",
        "看时间列和转写内容。点带 ▶ 的时间可以回听，再点播放器暂停。之后点右上角「生成纪要」。",
        "这里能查到每句话在录音中的位置。姓名和专业词可以人工校对，确认后再整理成纪要。",
        "示例录音约 00:09 提到网络风险。说话人显示「未标注」时，需要人工补充。",
    ),
    (
        "生成依据",
        "核对决议来自哪句发言",
        "在「纪要与版本」看右侧「生成依据」，指出术语修正和检索资料。左侧往下滚动查看决议、风险与待办。",
        "系统先整理转写，把词表里的“会议大脑”统一成 MeetingMind，再检索相关资料。从本场发言中提取了试用双语字幕的决定和网络不稳定的风险。",
        "离线演示用本地规则提取纪要，检索片段供核对。配置文本大模型后可将资料作为生成上下文。",
    ),
    (
        "人工修订",
        "留下一份可以比较的修订记录",
        "点「卡片编辑」，替换「执行摘要」后点「保存为新版本」。右侧「版本历史」显示两个版本的差异。",
        "我把备用录音和网络风险的关系补进摘要。保存后可以对比修改前后，也能恢复旧版本。",
        "点下方「复制示例摘要」后返回操作，粘贴到执行摘要框。回滚会新增版本，旧记录仍然保留。",
    ),
    (
        "双语与问答",
        "用语音问出负责人，再看查询结果",
        "点「翻译转写」看中英对照。打开「语音问答」，点「示例语音提问」，再展开「只读 SQL 查询」看两位负责人。",
        "这段语音问的是本场待办。系统识别问题后按会议编号查表，逐步返回答案。我还能展开查询结果核实。",
        "也可以点「本场有哪些决议和风险？」查看带时间的原话。人名、称谓和日期要校对。",
    ),
    (
        "确认待办",
        "回到说话的那一刻核实分工",
        "关闭问答，点「核对待办」。先点王老师这一行的时间回听，再点「4 确认待办」。不勾选时可点「确认全部」，核对弹窗后确认。",
        "王老师周五前交测试报告，李老师周四前准备备用录音。系统提出建议，人可以回听、修改，再确认任务。",
        "勾选后只确认选中的待办。纯文字示例会定位到原句，不能回放录音。",
    ),
    (
        "邮件与导出",
        "把确认后的信息交付给参会人",
        "点「生成邮件草稿」，核对摘要和分工。关闭草稿，回「2 纪要与版本」点「导出」，选择 HTML 或 Markdown。",
        "会后有两份材料，一份是可留档的纪要，另一份是供人复核的跟进邮件。系统只生成草稿。",
        "需要下次检索时可点「发布入库」。任务面板的后续状态变化和已保存的纪要正文分开维护。",
    ),
    (
        "实时字幕",
        "没有麦克风也能演示字幕同步",
        "另建中文转英文的会议，打开「悬浮字幕」，回工作台底部输入一句话并按回车。要用麦克风时，点「实时同传」，结束后点「停止同传」。",
        "文字可以直接推送到字幕窗。有麦克风时，系统按说话停顿分段识别和翻译，因此会有短暂延迟。",
        "可输入「请王老师在周五前提交测试报告。」实时分片不保存为整段录音，需要回听请用「本地录音」或上传文件。",
    ),
    (
        "知识库检索",
        "用一条术语展示检索来源",
        "打开「知识库中心」，输入「会议大脑」并点「检索知识库」。也可只勾选历史纪要，检索刚发布的会议标题。",
        "知识库支持项目资料、历史纪要、术语、参会人和模板五类检索。我可以按来源缩小范围，核对生成时参考了什么。",
        "点「收起结果」返回资料列表。候选资料与本场会议原话应分开核对。",
    ),
    (
        "后台管理",
        "让老师看到记录存在哪里",
        "打开「后台管理与分析」，指出六类业务数据。在「Agent 审计」点「轨迹」看执行过程，点「提示词与工具」看模板。",
        "前面确认的待办能在后台继续跟进。这里可以查每次生成的记录，也能查看大模型的提示词设计。",
        "演示到这里即可。系统设置中的重置会清空当前工作区，重复演示可直接从大厅创建新示例。",
    ),
)


class DemoGuide(QDialog):
    """Open at the current task. Browsing the guide never modifies meeting data."""

    def __init__(self, index: int, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("MeetingMind  ·  演示讲解")
        self.resize(560, 456)
        self.setMinimumWidth(500)
        apply_surface_qss(self)
        tokens = palette_tokens()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(11)
        self.select = ComboBox(self)
        for number, (short, *_) in enumerate(STEPS, 1):
            self.select.addItem(f"{number:02d}    {short}")
        self.select.setFixedWidth(185)
        top = QHBoxLayout()
        top.addWidget(self.select)
        top.addStretch()
        top.addWidget(StrongBodyLabel("主线  01 – 07     选讲  08 – 10", self))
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
        self.action.setStyleSheet(f"font-size: 15px; color:{tokens['text']};")
        self.speech.setStyleSheet(
            f"background:{tokens['accent_bg']};border:1px solid {tokens['accent_border']};"
            f"border-radius:7px;padding:12px;font-size:16px;color:{tokens['text']};"
        )
        self.tip.setStyleSheet(f"font-size: 13px;color:{tokens['text_secondary']};")
        layout.addWidget(self.action)
        layout.addWidget(StrongBodyLabel("可以这样讲", self))
        layout.addWidget(self.speech)
        layout.addWidget(self.tip)
        layout.addStretch()
        bottom = QHBoxLayout()
        self.prev = PushButton("上一步", self)
        self.next = PushButton("下一步", self)
        self.copy_btn = PushButton("复制示例摘要", self)
        back = PrimaryPushButton("返回操作", self)
        self.prev.clicked.connect(lambda: self.select.setCurrentIndex(self.select.currentIndex() - 1))
        self.next.clicked.connect(lambda: self.select.setCurrentIndex(self.select.currentIndex() + 1))
        self.copy_btn.clicked.connect(self._copy_summary)
        back.clicked.connect(self.accept)
        bottom.addWidget(self.prev)
        bottom.addWidget(self.next)
        bottom.addWidget(self.copy_btn)
        bottom.addStretch()
        bottom.addWidget(back)
        layout.addLayout(bottom)
        self.select.currentIndexChanged.connect(self._display)
        self.select.setCurrentIndex(index)
        self._display(index)

    def _display(self, index: int) -> None:
        _, heading, action, speech, tip = STEPS[index]
        self.heading.setText(heading)
        self.action.setText(action)
        self.speech.setText(speech)
        self.tip.setText(tip)
        self.prev.setEnabled(index > 0)
        self.next.setEnabled(index < len(STEPS) - 1)
        self.copy_btn.setVisible(index == 3)
        self.copy_btn.setText("复制示例摘要")

    def _copy_summary(self) -> None:
        QApplication.clipboard().setText(SAMPLE_SUMMARY)
        self.copy_btn.setText("已复制摘要")
