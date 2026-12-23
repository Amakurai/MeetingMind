"""Native Fluent dialog for creating and editing meetings with live room conflict detection."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from PyQt6.QtCore import QDateTime, Qt
from PyQt6.QtWidgets import (
    QDateTimeEdit,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CaptionLabel,
    CheckBox,
    ComboBox,
    LineEdit,
    MessageBoxBase,
    SpinBox,
    SubtitleLabel,
)

from qt_frontend.api_client import BackendClient
from qt_frontend.theme import LANG_LABELS, MEETING_STATUS_LABELS, SCENE_LABELS, apply_dialog_qss
from qt_frontend.ui_utils import WorkerPool


def parse_utc_iso_to_local_naive(raw: str) -> datetime:
    """Convert backend naive-UTC or aware ISO timestamp into a local naive datetime for QDateTimeEdit."""
    s = str(raw).strip().replace(" ", "T")
    if s.endswith("Z"):
        dt = datetime.fromisoformat(s[:-1] + "+00:00")
    else:
        dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone().replace(tzinfo=None)


def local_naive_to_aware_iso(dt: datetime) -> str:
    """Serialize a local naive datetime with explicit local UTC offset so backend stores exact UTC instant."""
    return dt.astimezone().isoformat(timespec="seconds")


class MeetingEditDialog(MessageBoxBase):
    """Create or edit a meeting with room conflict detection, defaults, and participant selection."""

    def __init__(
        self,
        client: BackendClient,
        *,
        orgs: list[dict[str, Any]],
        rooms: list[dict[str, Any]],
        participants: list[dict[str, Any]],
        templates: list[dict[str, Any]],
        settings: dict[str, Any] | None = None,
        meeting: dict[str, Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._meeting = meeting
        self._workers = WorkerPool()
        self._participant_checks: list[tuple[int, CheckBox]] = []
        self._conflict_check_id = 0

        self.titleLabel = SubtitleLabel("编辑会议信息" if meeting else "新建会议", self)
        self.viewLayout.addWidget(self.titleLabel)

        # Scroll container so dialog stays comfortable on 1080p/768p & high-DPI displays without clipping actions
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setMinimumHeight(180)
        scroll.setMaximumHeight(540)
        scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.scroll = scroll

        body = QWidget(scroll)
        self._form_body = body
        form = QFormLayout(body)
        form.setContentsMargins(2, 4, 8, 4)
        form.setSpacing(10)

        # Title
        self.title_edit = LineEdit(body)
        self.title_edit.setPlaceholderText("例如：Q2 仓储接口联调评审会")
        if meeting:
            self.title_edit.setText(str(meeting.get("title") or ""))
        form.addRow("会议标题 *", self.title_edit)

        # Scene & Status row
        row_ss = QHBoxLayout()
        row_ss.setSpacing(8)
        self.scene_combo = ComboBox(body)
        for code, lbl in SCENE_LABELS.items():
            self.scene_combo.addItem(lbl, userData=code)
        self.status_combo = ComboBox(body)
        for code, lbl in MEETING_STATUS_LABELS.items():
            self.status_combo.addItem(lbl, userData=code)
        row_ss.addWidget(self.scene_combo, 1)
        row_ss.addWidget(self.status_combo, 1)
        form.addRow("场景与状态", row_ss)

        # Source & Target language
        row_lang = QHBoxLayout()
        row_lang.setSpacing(8)
        self.src_lang_combo = ComboBox(body)
        self.tgt_lang_combo = ComboBox(body)
        for code in ("zh", "en", "ja"):
            self.src_lang_combo.addItem(LANG_LABELS[code], userData=code)
            self.tgt_lang_combo.addItem(LANG_LABELS[code], userData=code)
        row_lang.addWidget(CaptionLabel("源语种:", body))
        row_lang.addWidget(self.src_lang_combo, 1)
        row_lang.addWidget(CaptionLabel("目标语种:", body))
        row_lang.addWidget(self.tgt_lang_combo, 1)
        form.addRow("同传语种", row_lang)

        # Organization & Room
        row_or = QHBoxLayout()
        row_or.setSpacing(8)
        self.org_combo = ComboBox(body)
        self.org_combo.addItem("不指定组织", userData=None)
        for o in orgs:
            self.org_combo.addItem(str(o.get("name") or f"组织 #{o['id']}"), userData=int(o["id"]))

        self.room_combo = ComboBox(body)
        self.room_combo.addItem("不指定会议室 / 线上", userData=None)
        for r in rooms:
            cap = r.get("capacity") or ""
            suffix = f" ({cap}人)" if cap else ""
            self.room_combo.addItem(f"{r.get('name', '')}{suffix}", userData=int(r["id"]))
        row_or.addWidget(self.org_combo, 1)
        row_or.addWidget(self.room_combo, 1)
        form.addRow("组织与会议室", row_or)

        # Start time & Duration
        row_dt = QHBoxLayout()
        row_dt.setSpacing(8)
        self.start_edit = QDateTimeEdit(body)
        self.start_edit.setCalendarPopup(True)
        self.start_edit.setDisplayFormat("yyyy-MM-dd HH:mm")
        self.start_edit.setMinimumHeight(32)
        self.duration_spin = SpinBox(body)
        self.duration_spin.setRange(15, 480)
        self.duration_spin.setSingleStep(15)
        self.duration_spin.setValue(60)
        self.duration_spin.setSuffix(" 分钟")
        row_dt.addWidget(self.start_edit, 1)
        row_dt.addWidget(self.duration_spin)
        form.addRow("排期时间", row_dt)

        # Conflict warning banner (hidden until overlap detected)
        self.conflict_banner = QFrame(body)
        self.conflict_banner.setObjectName("WarnBanner")
        cb_layout = QVBoxLayout(self.conflict_banner)
        cb_layout.setContentsMargins(10, 8, 10, 8)
        cb_layout.setSpacing(6)
        self.conflict_label = CaptionLabel("", self.conflict_banner)
        self.conflict_label.setWordWrap(True)
        self.force_check = CheckBox("已知悉冲突，允许强制预约该会议室", self.conflict_banner)
        cb_layout.addWidget(self.conflict_label)
        cb_layout.addWidget(self.force_check)
        self.conflict_banner.setVisible(False)
        form.addRow("", self.conflict_banner)

        # Host & Template
        row_ht = QHBoxLayout()
        row_ht.setSpacing(8)
        self.host_combo = ComboBox(body)
        self.host_combo.addItem("不指定主持人", userData=None)
        for p in participants:
            self.host_combo.addItem(str(p.get("name") or f"参会人 #{p['id']}"), userData=int(p["id"]))
        self.template_combo = ComboBox(body)
        self.template_combo.addItem("默认纪要模板", userData=None)
        for t in templates:
            self.template_combo.addItem(str(t.get("name") or f"模板 #{t['id']}"), userData=int(t["id"]))
        row_ht.addWidget(self.host_combo, 1)
        row_ht.addWidget(self.template_combo, 1)
        form.addRow("主持与模板", row_ht)

        # Participants grid
        if participants:
            part_box = QWidget(body)
            grid = QGridLayout(part_box)
            grid.setContentsMargins(0, 2, 0, 2)
            grid.setHorizontalSpacing(14)
            grid.setVerticalSpacing(6)
            grid.setColumnStretch(0, 1)
            grid.setColumnStretch(1, 1)
            existing_pids = {
                int(p.get("participant_id") or (p.get("participant") or {}).get("id") or p.get("id"))
                for p in (meeting.get("participants") or [])
                if (p.get("participant_id") or (p.get("participant") or {}).get("id") or p.get("id")) is not None
            } if meeting else set()
            for idx, p in enumerate(participants):
                pid = int(p["id"])
                name = str(p.get("name") or "")
                role = str(p.get("role_title") or p.get("department") or "").strip()
                short_role = (role[:7] + "…") if len(role) > 8 else role
                label = f"{name} · {short_role}" if short_role else name
                full_tip = f"{name} · {role}" if role else name
                chk = CheckBox(label, part_box)
                chk.setToolTip(full_tip)
                if pid in existing_pids:
                    chk.setChecked(True)
                grid.addWidget(chk, idx // 2, idx % 2)
                self._participant_checks.append((pid, chk))
            form.addRow("参会人员", part_box)

        self.error_label = CaptionLabel("", body)
        self.error_label.setStyleSheet("color: #BE123C;")
        self.error_label.setVisible(False)
        form.addRow("", self.error_label)

        scroll.setWidget(body)
        self.viewLayout.addWidget(scroll)

        # Populate initial values
        self._init_values(settings or {}, meeting)

        # Wire live conflict checks
        self.room_combo.currentIndexChanged.connect(self._check_conflict_async)
        self.start_edit.dateTimeChanged.connect(self._check_conflict_async)
        self.duration_spin.valueChanged.connect(self._check_conflict_async)

        self.yesButton.setText("保存修改" if meeting else "创建会议")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(680)
        apply_dialog_qss(self.widget)
        self._on_host_viewport_changed(self.width(), self.height())
        if self.room_combo.currentData() is not None:
            self._check_conflict_async()

    def _on_host_viewport_changed(self, avail_w: int, avail_h: int) -> None:
        """Keep the scrollable form and bottom action buttons fully visible across compact/high-DPI windows."""
        target_w = min(680, max(420, avail_w - 24))
        self.widget.setMinimumWidth(target_w)
        chrome_h = 185
        max_scroll = max(140, min(540, avail_h - chrome_h))
        natural = max(200, min(500, self._form_body.sizeHint().height() + 14))
        self.scroll.setMaximumHeight(max_scroll)
        self.scroll.setMinimumHeight(min(natural, max_scroll))

    def _select_combo_data(self, combo: ComboBox, target: Any) -> None:
        for i in range(combo.count()):
            if combo.itemData(i) == target:
                combo.setCurrentIndex(i)
                return

    def _init_values(self, settings: dict[str, Any], meeting: dict[str, Any] | None) -> None:
        if meeting:
            self._select_combo_data(self.scene_combo, meeting.get("scene_type") or "meeting")
            self._select_combo_data(self.status_combo, meeting.get("status") or "scheduled")
            self._select_combo_data(self.src_lang_combo, meeting.get("language") or "zh")
            self._select_combo_data(self.tgt_lang_combo, meeting.get("target_language") or "en")
            self._select_combo_data(self.org_combo, meeting.get("organization_id"))
            self._select_combo_data(self.room_combo, meeting.get("room_id"))
            self._select_combo_data(self.template_combo, meeting.get("template_id"))
            self._select_combo_data(self.host_combo, meeting.get("host_id"))

            start_str = meeting.get("scheduled_start")
            if start_str:
                try:
                    dt = parse_utc_iso_to_local_naive(str(start_str))
                    self.start_edit.setDateTime(QDateTime(dt))
                except Exception:
                    self.start_edit.setDateTime(QDateTime.currentDateTime())
            else:
                self.start_edit.setDateTime(QDateTime.currentDateTime())
        else:
            default_src = settings.get("default_language") or "zh"
            default_tgt = settings.get("default_target_language") or "en"
            self._select_combo_data(self.src_lang_combo, default_src)
            self._select_combo_data(self.tgt_lang_combo, default_tgt)
            now = datetime.now().replace(minute=(datetime.now().minute // 15) * 15, second=0, microsecond=0)
            self.start_edit.setDateTime(QDateTime(now))

    def _check_conflict_async(self) -> None:
        self._conflict_check_id += 1
        check_id = self._conflict_check_id
        room_id = self.room_combo.currentData()
        # A selection change invalidates any in-flight response and old consent.
        self.conflict_banner.setVisible(False)
        self.force_check.setChecked(False)
        if room_id is None:
            return
        start_iso = local_naive_to_aware_iso(self.start_edit.dateTime().toPyDateTime())
        dur = self.duration_spin.value()
        exclude_id = int(self._meeting["id"]) if self._meeting else None

        def _on_ok(res: dict[str, Any]) -> None:
            if check_id != self._conflict_check_id or self.room_combo.currentData() != room_id:
                return
            current_start = local_naive_to_aware_iso(self.start_edit.dateTime().toPyDateTime())
            if current_start != start_iso or self.duration_spin.value() != dur:
                return
            if res and res.get("conflict"):
                msg = res.get("message") or "该会议室在所选时间段已有排期冲突。"
                self.conflict_label.setText(f"排期冲突提示：{msg}")
                self.conflict_banner.setVisible(True)
            else:
                self.conflict_banner.setVisible(False)
                self.force_check.setChecked(False)

        self._workers.run(
            self._client.check_room_conflict,
            int(room_id),
            start_iso,
            dur,
            exclude_id,
            on_ok=_on_ok,
        )

    def validate(self) -> bool:
        if not self.title_edit.text().strip():
            self.error_label.setText("请填写会议标题。")
            self.error_label.setVisible(True)
            self.title_edit.setFocus()
            return False
        if self.conflict_banner.isVisible() and not self.force_check.isChecked():
            self.error_label.setText("当前会议室存在排期冲突，请调整时间/会议室或勾选强制预约。")
            self.error_label.setVisible(True)
            return False
        self.error_label.setVisible(False)
        return True

    def get_payload(self) -> tuple[dict[str, Any], list[int]]:
        start_dt = self.start_edit.dateTime().toPyDateTime()
        participant_ids = [pid for pid, chk in self._participant_checks if chk.isChecked()]
        payload: dict[str, Any] = {
            "title": self.title_edit.text().strip(),
            "scene_type": self.scene_combo.currentData() or "meeting",
            "status": self.status_combo.currentData() or "scheduled",
            "language": self.src_lang_combo.currentData() or "zh",
            "target_language": self.tgt_lang_combo.currentData() or "en",
            "organization_id": self.org_combo.currentData(),
            "room_id": self.room_combo.currentData(),
            "template_id": self.template_combo.currentData(),
            "host_id": self.host_combo.currentData(),
            "scheduled_start": local_naive_to_aware_iso(start_dt),
            "participant_ids": participant_ids,
            "force_schedule": bool(self.force_check.isChecked()),
        }
        return payload, participant_ids

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._workers.wait_all(1000)
        super().closeEvent(event)
