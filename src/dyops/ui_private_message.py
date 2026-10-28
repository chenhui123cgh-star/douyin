from __future__ import annotations

import re
from typing import Dict, List, Sequence, Tuple

from PySide6.QtCore import QSettings, Qt, Signal, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QAbstractItemView, QComboBox, QDialog, QFrame, QGraphicsDropShadowEffect, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu, QMessageBox, QPushButton, QPlainTextEdit, QScrollArea, QSizePolicy, QSpinBox, QSlider, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget

from .private_targets import (
    PM_TARGET_SENT,
    private_target_matches,
    private_target_strong_keys,
)
from .models import (
    SessionStatus,
)
from .ui_common import (
    CollectionLogPanel,
    ConfirmDialog,
    _TickCheckBox,
    show_confirm_dialog,
    show_floating_toast,
)
from .ui_sensitive_words import SensitiveWordPanel, set_plain_text_preserving_bom
from .private_message_runtime import READY_STATUSES, validate_message
from .sensitive_words import strip_zero_width
from .message_text import expand_template


class PrivateMessageContentPage(QWidget):
    """Saved multi-line private-message template editor."""

    templates_changed = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._database = None
        self._template_id = ""
        self._saved_snapshot = ("", "")
        self._changing_template = False
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        wrap = QHBoxLayout()
        wrap.setContentsMargins(0, 0, 0, 0)
        container = QWidget()
        container.setMinimumWidth(860)
        container.setMaximumWidth(1040)
        container_layout = QVBoxLayout(container)
        container_layout.setContentsMargins(22, 16, 22, 18)
        container_layout.setSpacing(10)
        title = QLabel("私信内容")
        title.setObjectName("pageTitle")
        title.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        title.setFixedHeight(28)
        subtitle = QLabel("配置可复用的多行私信模板，私信任务会直接调用已保存内容。")
        subtitle.setObjectName("pageSubtitle")
        subtitle.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        subtitle.setFixedHeight(22)
        container_layout.addWidget(title)
        container_layout.addWidget(subtitle)

        panel = QFrame()
        panel.setObjectName("panel")
        panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)

        template_row = QHBoxLayout()
        template_row.setSpacing(10)
        template_label = QLabel("模板")
        template_label.setObjectName("fieldLabel")
        template_row.addWidget(template_label)
        self.template_combo = QComboBox()
        self.template_combo.addItem("选择模板", "")
        self.template_combo.currentIndexChanged.connect(self._load_selected)
        template_row.addWidget(self.template_combo, 1)
        name_label = QLabel("名称")
        name_label.setObjectName("fieldLabel")
        template_row.addWidget(name_label)
        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("例如：首次联系")
        self.name_input.setMaximumWidth(220)
        template_row.addWidget(self.name_input)
        layout.addLayout(template_row)

        self.editor = QPlainTextEdit()
        self.editor.setObjectName("messageEditor")
        self.editor.setPlaceholderText("每行输入一条私信内容；发送时按行顺序轮换。")
        self.editor.setMinimumHeight(92)
        self.editor.setMaximumHeight(128)
        layout.addWidget(self.editor)
        self.content_metrics = QLabel("0 条有效消息 · 0 字")
        self.content_metrics.setObjectName("mutedLabel")
        layout.addWidget(self.content_metrics)

        emoji_row = QHBoxLayout()
        emoji_row.setSpacing(10)
        emoji_label = QLabel("插入表情")
        emoji_label.setObjectName("fieldLabel")
        emoji_row.addWidget(emoji_label)
        self.emoji_combo = QComboBox()
        self.emoji_combo.setFixedWidth(180)
        for label, value in (
            ("选择表情", ""),
            ("🙂 微笑 ×1", "🙂"),
            ("🙂 微笑 ×2", "🙂 🙂"),
            ("✈️ 飞机 ×1", "✈️"),
            ("✈️ 飞机 ×2", "✈️ ✈️"),
            ("☀️ 太阳 ×1", "☀️"),
            ("🎉 庆祝 ×2", "🎉 🎉"),
            ("🎉 庆祝 ×3", "🎉 🎉 🎉"),
            ("👍 点赞 ×1", "👍"),
            ("❤️ 爱心 ×1", "❤️"),
            ("组合 🙂✈️", "🙂 ✈️"),
        ):
            self.emoji_combo.addItem(label, value)
        emoji_row.addWidget(self.emoji_combo)
        self.insert_button = QPushButton("插入到当前行")
        self.insert_button.setObjectName("secondaryButton")
        self.insert_button.clicked.connect(self.insert_emoji)
        emoji_row.addWidget(self.insert_button)
        emoji_row.addStretch(1)
        layout.addLayout(emoji_row)
        actions = QHBoxLayout()
        actions.setSpacing(10)
        self.save_button = QPushButton("保存模板")
        self.save_button.setObjectName("primaryButton")
        self.save_button.setFixedSize(96, 34)
        self.delete_button = QPushButton("删除模板")
        self.delete_button.setObjectName("dangerButton")
        self.delete_button.setEnabled(False)
        self.delete_button.setFixedSize(96, 34)
        actions.addWidget(self.save_button)
        actions.addWidget(self.delete_button)
        actions.addStretch(1)
        self.status = QLabel("请选择模板或新建模板")
        self.status.setObjectName("mutedLabel")
        actions.addWidget(self.status)
        layout.addLayout(actions)
        self.name_input.textChanged.connect(self._update_dirty_status)
        self.editor.textChanged.connect(self._update_dirty_status)
        self.editor.textChanged.connect(self._update_content_metrics)
        hint = QLabel("每行一条私信，空行会忽略；模板保存后可在私信任务的消息模板中直接调用。")
        hint.setObjectName("mutedLabel")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        cards_row = QHBoxLayout()
        cards_row.setSpacing(12)
        cards_row.addWidget(panel, 3)
        saved_panel = QFrame()
        saved_panel.setObjectName("panel")
        saved_layout = QVBoxLayout(saved_panel)
        saved_layout.setContentsMargins(14, 12, 14, 12)
        saved_layout.setSpacing(7)
        saved_title_row = QHBoxLayout()
        saved_title = QLabel("已保存模板")
        saved_title.setObjectName("panelTitle")
        saved_title_row.addWidget(saved_title)
        saved_title_row.addStretch(1)
        self.saved_template_count = QLabel("0 个")
        self.saved_template_count.setObjectName("mutedLabel")
        saved_title_row.addWidget(self.saved_template_count)
        saved_layout.addLayout(saved_title_row)
        self.saved_template_table = QTableWidget(0, 3)
        self.saved_template_table.setHorizontalHeaderLabels(["模板名称", "模板内容", "操作"])
        self.saved_template_table.verticalHeader().hide()
        self.saved_template_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.saved_template_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.saved_template_table.setAlternatingRowColors(True)
        self.saved_template_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.saved_template_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.saved_template_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.saved_template_table.setColumnWidth(0, 120)
        self.saved_template_table.setColumnWidth(2, 150)
        self.saved_template_table.setMinimumHeight(130)
        self.saved_template_table.setWordWrap(True)
        saved_layout.addWidget(self.saved_template_table)
        cards_row.addWidget(saved_panel, 7)
        container_layout.addLayout(cards_row)
        self.sensitive_panel = SensitiveWordPanel(self.editor)
        self.sensitive_panel.use_requested.connect(self._use_sensitive_result)
        container_layout.addWidget(self.sensitive_panel)
        container_layout.addStretch(1)
        wrap.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        wrap.addWidget(container, 1)
        scroll_content = QWidget()
        scroll_content.setLayout(wrap)
        self.content_scroll = QScrollArea()
        self.content_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.content_scroll.setWidgetResizable(True)
        self.content_scroll.setWidget(scroll_content)
        root.addWidget(self.content_scroll)

        self.save_button.clicked.connect(self.save_template)
        self.delete_button.clicked.connect(self.delete_template)

    def set_database(self, database) -> None:
        self._database = database
        self.refresh_templates()

    def _use_sensitive_result(self, text: str) -> None:
        # Applying a generated result is an editor change, never an implicit save.
        if self.editor.toPlainText() and not show_confirm_dialog(
            self, "载入处理结果", "将用此结果替换当前编辑区内容，保存模板后才会供私信任务调用。",
            confirm_text="载入结果", cancel_text="取消",
        ):
            return
        set_plain_text_preserving_bom(self.editor, text)
        self.editor.setFocus()
        self.content_scroll.ensureWidgetVisible(self.editor)

    def refresh_templates(self) -> None:
        if not self._database:
            return
        current = self._template_id
        self.template_combo.blockSignals(True)
        self.template_combo.clear()
        self.template_combo.addItem("选择模板", "")
        for row in self._database.list_private_message_templates():
            name = str(row.get("name") or "").strip()
            if not name:
                name = "未命名模板"
            self.template_combo.addItem(name, row)
        selected_index = 0
        still_exists = not current
        for index in range(1, self.template_combo.count()):
            row = self.template_combo.itemData(index, Qt.ItemDataRole.UserRole) or {}
            if str(row.get("id") or "") == current:
                selected_index = index
                still_exists = True
                break
        self.template_combo.setCurrentIndex(selected_index)
        self.template_combo.blockSignals(False)
        if (not current or not still_exists) and not self._is_dirty():
            # 当前编辑的模板已被删除或尚未选择，清空编辑区避免残留旧内容。
            self._template_id = ""
            self._load_template_values("", "")
            self.delete_button.setEnabled(False)
            self.status.setText("请选择模板或新建模板")
        self._render_saved_templates()

    def _current_snapshot(self) -> Tuple[str, str]:
        return (self.name_input.text().strip(), self.editor.toPlainText())

    def _is_dirty(self) -> bool:
        return self._current_snapshot() != self._saved_snapshot

    def _update_dirty_status(self, *_args) -> None:
        if self._changing_template:
            return
        if self._is_dirty():
            self.status.setText("有未保存的修改")

    def _update_content_metrics(self, *_args) -> None:
        content = self.editor.toPlainText()
        lines = [line.strip() for line in content.splitlines() if strip_zero_width(line).strip()]
        placeholders = {
            match.group(1).strip()
            for match in re.finditer(r"\{([^{}]+)\}", content)
        }
        unsupported = sorted(placeholders - {"昵称", "抖音号", "UID"})
        unbalanced_braces = PrivateMessagePage._has_unbalanced_template_braces(content.splitlines())
        text = "{} 条有效消息 · {} 字符".format(len(lines), len(content))
        if unsupported:
            text += " · 未识别变量：{}".format("、".join("{{{}}}".format(item) for item in unsupported))
        elif unbalanced_braces:
            text += " · 大括号不成对"
        self.content_metrics.setText(text)
        self.content_metrics.setProperty("validationWarning", bool(unsupported) or unbalanced_braces)
        self.content_metrics.style().unpolish(self.content_metrics)
        self.content_metrics.style().polish(self.content_metrics)

    def _confirm_pending_edits(self) -> bool:
        if not self._is_dirty():
            return True
        dialog = ConfirmDialog(
            self,
            title="模板尚未保存",
            message="当前模板有未保存的修改，要先保存再继续吗？",
            buttons=[
                ("保存并继续", "accept"),
                ("放弃修改", "destructive"),
                ("留在当前页", "cancel"),
            ],
            danger=False,
        )
        dialog.exec()
        role = dialog.result_role()
        if role == "accept":
            self.save_template()
            return not self._is_dirty()
        return role == "destructive"

    def _load_template_values(self, name: str, content: str) -> None:
        self._changing_template = True
        self.name_input.setText(name)
        set_plain_text_preserving_bom(self.editor, content)
        self._saved_snapshot = (name.strip(), content)
        self._changing_template = False
        self._update_content_metrics()

    def _render_saved_templates(self) -> None:
        if not self._database:
            return
        rows = self._database.list_private_message_templates()
        self.saved_template_count.setText("{} 个".format(len(rows)))
        self.saved_template_table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            template_id = str(row.get("id") or "")
            name = str(row.get("name") or "")
            content = str(row.get("content") or "")
            name_item = QTableWidgetItem(name)
            name_item.setToolTip(name)
            self.saved_template_table.setItem(index, 0, name_item)
            lines = [line.strip() for line in content.splitlines() if line.strip()]
            content_item = QTableWidgetItem(content)
            content_item.setToolTip(content)
            self.saved_template_table.setItem(index, 1, content_item)
            row_lines = max(1, len(lines))
            per_line_chars = 26
            rendered_lines = 0
            for content_line in lines:
                rendered_lines += max(
                    1, (len(content_line) + per_line_chars - 1) // per_line_chars
                )
            rendered_lines = max(rendered_lines, row_lines)
            self.saved_template_table.setRowHeight(index, min(360, max(48, 20 * rendered_lines + 12)))
            cell = QWidget()
            cell_layout = QHBoxLayout(cell)
            cell_layout.setContentsMargins(4, 2, 4, 2)
            cell_layout.setSpacing(4)
            use_button = QPushButton("使用")
            use_button.setObjectName("secondaryButton")
            use_button.setFixedSize(50, 26)
            use_button.setCursor(Qt.CursorShape.PointingHandCursor)
            use_button.clicked.connect(
                lambda _checked=False, selected_id=template_id: self.use_saved_template(selected_id)
            )
            delete_button = QPushButton("删除")
            delete_button.setObjectName("dangerButton")
            delete_button.setFixedSize(50, 26)
            delete_button.setCursor(Qt.CursorShape.PointingHandCursor)
            delete_button.clicked.connect(
                lambda _checked=False, selected_id=template_id: self._delete_template_by_id(selected_id)
            )
            cell_layout.addWidget(use_button)
            cell_layout.addWidget(delete_button)
            cell_layout.addStretch(1)
            self.saved_template_table.setCellWidget(index, 2, cell)

    def use_saved_template(self, template_id: str) -> None:
        if not self._database:
            return
        if str(template_id) != self._template_id and not self._confirm_pending_edits():
            return
        row = next((
            item for item in self._database.list_private_message_templates()
            if str(item.get("id") or "") == str(template_id)
        ), None)
        if not row:
            self.status.setText("模板已不存在，请刷新列表")
            show_floating_toast(self, "模板已不存在，请刷新列表", "warning")
            self.refresh_templates()
            return
        self._template_id = str(row.get("id") or "")
        self._load_template_values(str(row.get("name") or ""), str(row.get("content") or ""))
        self.delete_button.setEnabled(True)
        self.template_combo.blockSignals(True)
        for index in range(1, self.template_combo.count()):
            item = self.template_combo.itemData(index, Qt.ItemDataRole.UserRole) or {}
            if str(item.get("id") or "") == self._template_id:
                self.template_combo.setCurrentIndex(index)
                break
        self.template_combo.blockSignals(False)
        self.status.setText("已载入模板，可直接编辑或保存")

    def _load_selected(self, index: int) -> None:
        if self._changing_template:
            return
        row = self.template_combo.itemData(index, Qt.ItemDataRole.UserRole) or {}
        target_id = str(row.get("id") or "")
        if target_id != self._template_id and not self._confirm_pending_edits():
            self.template_combo.blockSignals(True)
            restore_index = next((
                item_index for item_index in range(self.template_combo.count())
                if str((self.template_combo.itemData(item_index, Qt.ItemDataRole.UserRole) or {}).get("id") or "") == self._template_id
            ), 0)
            self.template_combo.setCurrentIndex(restore_index)
            self.template_combo.blockSignals(False)
            return
        # Saving during the guard refreshes the combo; restore the requested
        # selection before applying the target row that triggered this change.
        selected_id = str(
            (self.template_combo.currentData(Qt.ItemDataRole.UserRole) or {}).get("id") or ""
        )
        if target_id != selected_id:
            self.template_combo.blockSignals(True)
            requested_index = next((
                item_index for item_index in range(self.template_combo.count())
                if str((self.template_combo.itemData(item_index, Qt.ItemDataRole.UserRole) or {}).get("id") or "") == target_id
            ), -1)
            if requested_index >= 0:
                self.template_combo.setCurrentIndex(requested_index)
            self.template_combo.blockSignals(False)
        if not row:
            self._template_id = ""
            self._load_template_values("", "")
            self.delete_button.setEnabled(False)
            self.status.setText("请选择模板或新建模板")
            return
        self._template_id = str(row.get("id") or "")
        self._load_template_values(str(row.get("name") or ""), str(row.get("content") or ""))
        self.delete_button.setEnabled(bool(self._template_id))
        self.status.setText("已加载模板")

    def new_template(self) -> None:
        if not self._confirm_pending_edits():
            return
        self._template_id = ""
        self.template_combo.blockSignals(True)
        self.template_combo.setCurrentIndex(0)
        self.template_combo.blockSignals(False)
        self._load_template_values("", "")
        self.delete_button.setEnabled(False)
        self.status.setText("请输入名称和多行内容")

    def save_template(self) -> None:
        if not self._database:
            return
        try:
            self._template_id = self._database.save_private_message_template(
                self.name_input.text(), self.editor.toPlainText(), self._template_id
            )
        except ValueError as error:
            self.status.setText(str(error))
            show_floating_toast(self, str(error), "warning")
            return
        saved = next((
            row for row in self._database.list_private_message_templates()
            if str(row.get("id") or "") == self._template_id
        ), None)
        if saved:
            self._load_template_values(str(saved.get("name") or ""), str(saved.get("content") or ""))
        self.status.setText("模板已保存")
        show_floating_toast(self, "模板已保存", "success")
        self.delete_button.setEnabled(True)
        self.refresh_templates()
        self.templates_changed.emit()

    def delete_template(self) -> None:
        if self._database and self._template_id:
            if not show_confirm_dialog(
                self,
                "删除模板",
                "确定删除模板“{}”吗？此操作不可撤销。".format(self.name_input.text().strip()),
                confirm_text="删除",
                cancel_text="取消",
                danger=True,
            ):
                return
            self._database.delete_private_message_template(self._template_id)
            self.status.setText("模板已删除")
            show_floating_toast(self, "模板已删除", "info")
            # Deleting a template explicitly also discards its unsaved local edits.
            self._saved_snapshot = self._current_snapshot()
            self.new_template()
            self.refresh_templates()
            self.templates_changed.emit()

    def _delete_template_by_id(self, template_id: str) -> None:
        if not self._database or not str(template_id or "").strip():
            return
        if not show_confirm_dialog(
            self,
            "删除模板",
            "确定删除该模板吗？此操作不可撤销。",
            confirm_text="删除",
            cancel_text="取消",
            danger=True,
        ):
            return
        self._database.delete_private_message_template(str(template_id))
        show_floating_toast(self, "模板已删除", "info")
        if str(template_id) == str(self._template_id or ""):
            self._saved_snapshot = self._current_snapshot()
            self.new_template()
        self.refresh_templates()
        self.templates_changed.emit()

    def insert_emoji(self) -> None:
        text = str(self.emoji_combo.currentData() or "")
        if not text:
            self.status.setText("请先选择表情")
            show_floating_toast(self, "请先选择表情", "warning")
            return
        cursor = self.editor.textCursor()
        cursor.insertText(text)
        self.editor.setTextCursor(cursor)
        self.editor.setFocus()


def _is_private_target_sent(target: Dict[str, object]) -> bool:
    return str(target.get("status") or "").strip() == PM_TARGET_SENT


class PrivateMessagePage(QWidget):
    """Private-message task design surface.

    The page follows a direct flow: choose targets and a saved template, configure
    the rate limits, then start. The transport runner is deliberately kept behind these controls so
    the page never presents a preview as a sent message.
    """

    start_requested = Signal(object)
    pause_requested = Signal()
    stop_requested = Signal()

    # 底部两张卡片的基准高度。比原来的 140 明显高一档，日志能多看好几行；
    # 页面高度不够时（小屏 / 窗口被压扁）自动退回紧凑高度，保证不顶出屏幕、
    # 也不把上面的目标表格挤没。页面底部留白收到 8，卡片一直顶到接近窗口下沿。
    BOTTOM_CARD_HEIGHT = 188
    BOTTOM_CARD_HEIGHT_COMPACT = 164
    BOTTOM_CARD_COMPACT_BELOW = 700

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._database = None
        self._targets: List[Dict[str, object]] = []
        self._visible_targets: List[Dict[str, object]] = []
        self._send_plan: List[Dict[str, object]] = []
        self._last_push_stats = {"input": 0, "duplicates": 0, "filtered": 0, "pushed": 0}

        root = QVBoxLayout(self)
        # 下边距 18 → 8：卡片底边贴着窗口下沿，底部不再留一条空带。
        root.setContentsMargins(22, 16, 22, 8)
        root.setSpacing(10)

        heading = QLabel("私信任务")
        heading.setObjectName("pageTitle")
        heading.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        heading.setFixedHeight(28)
        subtitle = QLabel("从已采集结果中选择目标，配置模板与发送参数后启动。")
        subtitle.setObjectName("pageSubtitle")
        subtitle.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        subtitle.setFixedHeight(22)
        root.addWidget(heading)
        root.addWidget(subtitle)

        config_panel = QFrame()
        config_panel.setObjectName("panel")
        config_panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        config_layout = QVBoxLayout(config_panel)
        config_layout.setContentsMargins(16, 12, 16, 12)
        config_layout.setSpacing(8)

        self.parameters_dialog = QDialog(self)
        self.parameters_dialog.setObjectName("parametersDialog")
        self.parameters_dialog.setWindowFlags(
            Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint
        )
        self.parameters_dialog.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.parameters_dialog.setModal(True)
        self.parameters_dialog.setMinimumSize(460, 360)
        self.parameters_dialog.resize(500, 400)
        dialog_outer = QVBoxLayout(self.parameters_dialog)
        dialog_outer.setContentsMargins(16, 16, 16, 16)
        dialog_card = QFrame()
        dialog_card.setObjectName("dialogCard")
        dialog_outer.addWidget(dialog_card)
        dialog_layout = QVBoxLayout(dialog_card)
        dialog_layout.setContentsMargins(22, 16, 22, 16)
        dialog_layout.setSpacing(10)
        dialog_title_row = QHBoxLayout()
        dialog_title_row.setSpacing(8)
        config_title = QLabel("任务参数")
        config_title.setObjectName("panelTitle")
        dialog_title_row.addWidget(config_title)
        dialog_title_row.addStretch(1)
        dialog_close_button = QPushButton("✕")
        dialog_close_button.setObjectName("dialogCloseButton")
        dialog_close_button.setFixedSize(28, 28)
        dialog_close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        dialog_close_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        dialog_close_button.clicked.connect(self.parameters_dialog.close)
        dialog_title_row.addWidget(dialog_close_button)
        dialog_layout.addLayout(dialog_title_row)
        self.source_combo = QComboBox()
        self.source_combo.addItem("评论采集结果", "comments")
        self.source_combo.setVisible(False)
        template_row = QHBoxLayout()
        template_row.setSpacing(8)
        template_row.addWidget(QLabel("消息模板"))
        self.template_combo = QComboBox()
        self.template_combo.addItem("未配置模板", "")
        self.template_combo.currentIndexChanged.connect(self._template_changed)
        template_row.addWidget(self.template_combo, 1)
        dialog_layout.addLayout(template_row)

        limits_row = QHBoxLayout()
        limits_row.setSpacing(8)
        limits_row.addWidget(QLabel("单账号上限"))
        self.account_limit = QSpinBox()
        self.account_limit.setRange(0, 99999)
        self.account_limit.setSpecialValueText("不限")
        self.account_limit.setValue(20)
        self.account_limit.setToolTip("本次任务的单账号尝试上限，不是每日额度；0 为不限")
        self.account_limit.setFixedWidth(66)
        self.account_limit.setSuffix(" 条")
        limits_row.addWidget(self.account_limit)
        limits_row.addSpacing(12)
        limits_row.addWidget(QLabel("全局上限"))
        self.global_limit = QSpinBox()
        self.global_limit.setRange(0, 999999)
        self.global_limit.setSpecialValueText("不限")
        self.global_limit.setValue(0)
        self.global_limit.setToolTip("本次任务所有账号的合计尝试上限；0 为不限")
        self.global_limit.setFixedWidth(78)
        self.global_limit.setSuffix(" 条")
        limits_row.addWidget(self.global_limit)
        limits_row.addStretch(1)
        dialog_layout.addLayout(limits_row)

        limits_row = QHBoxLayout()
        limits_row.setSpacing(8)
        limits_row.addWidget(QLabel("发送间隔（秒）"))
        self.interval_min_seconds = QSpinBox()
        self.interval_min_seconds.setRange(1, 86400)
        self.interval_min_seconds.setValue(30)
        self.interval_min_seconds.setFixedWidth(90)
        limits_row.addWidget(self.interval_min_seconds)
        limits_row.addWidget(QLabel("–"))
        self.interval_max_seconds = QSpinBox()
        self.interval_max_seconds.setRange(1, 86400)
        self.interval_max_seconds.setValue(90)
        self.interval_max_seconds.setFixedWidth(90)
        limits_row.addWidget(self.interval_max_seconds)
        limits_row.addStretch(1)
        self.interval_min_seconds.valueChanged.connect(
            lambda value: self.interval_max_seconds.setMinimum(value)
        )
        self.interval_max_seconds.valueChanged.connect(
            lambda value: self.interval_min_seconds.setMaximum(value)
        )
        dialog_layout.addLayout(limits_row)

        actions_title = QLabel("附加动作及概率")
        actions_title.setObjectName("panelTitle")
        dialog_layout.addWidget(actions_title)
        actions_grid = QGridLayout()
        actions_grid.setHorizontalSpacing(12)
        actions_grid.setVerticalSpacing(4)
        self.follow_option = _TickCheckBox("关注目标")
        self.like_option = _TickCheckBox("第一作品点赞")
        self.favorite_option = _TickCheckBox("第一作品收藏")
        self.follow_probability = self._probability_slider()
        self.like_probability = self._probability_slider()
        self.favorite_probability = self._probability_slider()
        for row, (option, slider) in enumerate((
            (self.follow_option, self.follow_probability),
            (self.like_option, self.like_probability),
            (self.favorite_option, self.favorite_probability),
        )):
            value_label = QLabel("10%")
            value_label.setMinimumWidth(40)
            value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            slider.valueChanged.connect(lambda value, label=value_label: label.setText("{}%".format(value)))
            slider.setEnabled(False)
            option.toggled.connect(slider.setEnabled)
            actions_grid.addWidget(option, row, 0)
            actions_grid.addWidget(slider, row, 1)
            actions_grid.addWidget(value_label, row, 2)
            setattr(self, "{}_probability_label".format(("follow", "like", "favorite")[row]), value_label)
        dialog_layout.addLayout(actions_grid)

        self.start_task_button = QPushButton("立即启动")
        self.start_task_button.setObjectName("primaryButton")
        self.start_task_button.setEnabled(True)
        self.start_task_button.setToolTip("按当前参数启动发送；运行中再次点击即停止")
        self.pause_task_button = QPushButton("暂停")
        self.pause_task_button.setEnabled(False)
        for button, width in (
            (self.start_task_button, 92),
            (self.pause_task_button, 64),
        ):
            button.setFixedWidth(width)
            button.setFixedHeight(36)
        self.save_params_button = QPushButton("保存参数")
        self.save_params_button.setObjectName("secondaryButton")
        self.save_params_button.setFixedWidth(84)
        self.save_params_button.setFixedHeight(34)
        self.close_params_button = QPushButton("完成")
        self.close_params_button.setObjectName("primaryButton")
        self.close_params_button.setFixedWidth(84)
        self.close_params_button.setFixedHeight(34)
        parameter_actions = QHBoxLayout()
        parameter_actions.setSpacing(10)
        parameter_actions.addStretch(1)
        parameter_actions.addWidget(self.save_params_button)
        parameter_actions.addWidget(self.close_params_button)
        dialog_layout.addLayout(parameter_actions)

        dialog_shadow = QGraphicsDropShadowEffect(dialog_card)
        dialog_shadow.setBlurRadius(40)
        dialog_shadow.setOffset(0, 10)
        dialog_shadow.setColor(QColor(15, 23, 42, 80))
        dialog_card.setGraphicsEffect(dialog_shadow)

        top_actions = QHBoxLayout()
        top_actions.setSpacing(10)
        self.template_summary = QLabel("未选择模板")
        self.template_summary.setObjectName("mutedLabel")
        top_actions.addWidget(self.template_summary)
        top_actions.addStretch(1)
        self.configure_params_button = QPushButton("配置参数")
        self.configure_params_button.setObjectName("secondaryButton")
        self.configure_params_button.setFixedWidth(92)
        self.configure_params_button.setFixedHeight(36)
        top_actions.addWidget(self.configure_params_button)
        top_actions.addWidget(self.start_task_button)
        top_actions.addWidget(self.pause_task_button)
        config_layout.addLayout(top_actions)

        self.operation_status = QLabel("等待加载目标")
        self.operation_status.setObjectName("mutedLabel")
        self.operation_status.setWordWrap(True)
        self.operation_status.setMinimumHeight(18)
        config_layout.addWidget(self.operation_status)

        self.task_summary = QLabel("")
        self.task_summary.setObjectName("mutedLabel")
        self.task_summary.setWordWrap(True)
        config_layout.addWidget(self.task_summary)
        config_layout.addStretch(1)

        target_panel = QFrame()
        target_panel.setObjectName("panel")
        target_layout = QVBoxLayout(target_panel)
        target_layout.setContentsMargins(12, 10, 12, 12)
        target_title_row = QHBoxLayout()
        target_title = QLabel("目标预览")
        target_title.setObjectName("panelTitle")
        target_title_row.addWidget(target_title)
        target_title_row.addStretch(1)
        self.target_count_label = QLabel("0 个目标")
        self.target_count_label.setObjectName("mutedLabel")
        target_title_row.addWidget(self.target_count_label)
        target_layout.addLayout(target_title_row)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)
        self.target_search = QLineEdit()
        self.target_search.setPlaceholderText("搜索昵称 / 抖音号 / UID / 视频ID / 发送账号")
        self.target_search.setClearButtonEnabled(True)
        filter_row.addWidget(self.target_search, 1)
        self.target_status_filter = QComboBox()
        self.target_status_filter.addItem("全部状态", "")
        for status in ("待发送", "已分配（未发送）", "已发送", "未分配（超出上限）", "发送失败", "结果未知", "待人工处理"):
            self.target_status_filter.addItem(status, status)
        self.target_status_filter.setFixedWidth(150)
        filter_row.addWidget(self.target_status_filter)
        target_layout.addLayout(filter_row)

        self.target_table = QTableWidget(0, 9)
        self.target_table.setHorizontalHeaderLabels(
            ["序号", "评论用户", "抖音号", "UID", "来源视频", "发送账号", "发送时间", "状态", "去重键"]
        )
        self.target_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.target_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.target_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.target_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.target_table.verticalHeader().hide()
        self.target_table.setAlternatingRowColors(True)
        self.target_table.horizontalHeader().setStretchLastSection(True)
        for column, width in {0: 48, 1: 140, 2: 120, 3: 140, 4: 130, 5: 120, 6: 145, 7: 82}.items():
            self.target_table.setColumnWidth(column, width)
        target_layout.addWidget(self.target_table, 1)
        root.addWidget(target_panel, 1)

        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(10)
        root.addLayout(bottom_row, 0)
        # 垂直方向不再写死按内容高度，跟着同行更高的日志卡片走，两张卡片上下齐平。
        config_panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        bottom_row.addWidget(config_panel, 3)
        self.task_log_panel = CollectionLogPanel(self, draggable=False)
        self.task_log_panel.setFixedHeight(self.BOTTOM_CARD_HEIGHT)
        self.task_log_panel.title_label.setText("任务日志")
        self.task_log_panel.show()
        bottom_row.addWidget(self.task_log_panel, 4)

        self.source_combo.currentIndexChanged.connect(lambda _index: self.load_targets())
        self.target_search.textChanged.connect(lambda _text: self._render_targets())
        self.target_status_filter.currentIndexChanged.connect(lambda _index: self._render_targets())
        self.target_table.customContextMenuRequested.connect(self._target_context_menu)
        self.start_task_button.clicked.connect(self._on_primary_clicked)
        self.save_params_button.clicked.connect(self.save_task_parameters)
        self.close_params_button.clicked.connect(self.parameters_dialog.accept)
        self.configure_params_button.clicked.connect(
            lambda: self.parameters_dialog.exec()
        )
        self.pause_task_button.clicked.connect(self.pause_requested.emit)
        self.refresh_templates()
        self._restore_task_parameters()

    def append_task_log(self, message: str) -> None:
        self.task_log_panel.append(message)
        if not self.task_log_panel.isVisible():
            self.task_log_panel.show()

    def _sync_bottom_card_height(self) -> None:
        """Pick the tall or compact bottom-card height for the current page size.

        The card is a fixed height so the grid above keeps the rest of the
        space; switching only between two known values keeps resizing stable
        (no feedback loop, no layout thrash).
        """
        wanted = (
            self.BOTTOM_CARD_HEIGHT_COMPACT
            if self.height() < self.BOTTOM_CARD_COMPACT_BELOW
            else self.BOTTOM_CARD_HEIGHT
        )
        if self.task_log_panel.maximumHeight() != wanted:
            self.task_log_panel.setFixedHeight(wanted)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync_bottom_card_height()

    @staticmethod
    def _probability_slider() -> QSlider:
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(0, 100)
        slider.setValue(10)
        slider.setMinimumWidth(220)
        slider.setTickPosition(QSlider.TickPosition.NoTicks)
        return slider

    # Shipped defaults for a fresh profile. 30 s is the floor for Douyin private
    # messages; 90 s keeps the average near a minute without looking mechanical.
    DEFAULT_ACCOUNT_LIMIT = 20
    DEFAULT_GLOBAL_LIMIT = 0
    DEFAULT_INTERVAL_MIN = 30
    DEFAULT_INTERVAL_MAX = 90
    TASK_SETTINGS_VERSION = 2

    # Tests inject a throwaway store so a run never writes the operator's own
    # saved parameters under HKCU.
    SETTINGS_OVERRIDE = None

    def _task_settings(self) -> QSettings:
        if PrivateMessagePage.SETTINGS_OVERRIDE is not None:
            return PrivateMessagePage.SETTINGS_OVERRIDE
        return QSettings("LocalTools", "DataOperationsConsole")

    def _restore_task_parameters(self) -> None:
        settings = self._task_settings()
        if int(settings.value("private_message/config_version", 0) or 0) < self.TASK_SETTINGS_VERSION:
            # One-off migration from builds that shipped a single-target probe
            # default (1/1). Applied exactly once; later operator edits persist.
            settings.setValue("private_message/account_limit", self.DEFAULT_ACCOUNT_LIMIT)
            settings.setValue("private_message/global_limit", self.DEFAULT_GLOBAL_LIMIT)
            settings.setValue("private_message/interval_min_seconds", self.DEFAULT_INTERVAL_MIN)
            settings.setValue("private_message/interval_max_seconds", self.DEFAULT_INTERVAL_MAX)
            settings.setValue("private_message/config_version", self.TASK_SETTINGS_VERSION)
            settings.sync()
        self.account_limit.setValue(int(settings.value("private_message/account_limit", self.DEFAULT_ACCOUNT_LIMIT)))
        self.global_limit.setValue(int(settings.value("private_message/global_limit", self.DEFAULT_GLOBAL_LIMIT)))
        minimum = int(settings.value("private_message/interval_min_seconds", self.DEFAULT_INTERVAL_MIN))
        maximum = int(settings.value("private_message/interval_max_seconds", self.DEFAULT_INTERVAL_MAX))
        if maximum < minimum:
            maximum = minimum
        self.interval_min_seconds.setValue(minimum)
        self.interval_max_seconds.setValue(maximum)
        for key, option, probability in (
            ("follow", self.follow_option, self.follow_probability),
            ("like", self.like_option, self.like_probability),
            ("favorite", self.favorite_option, self.favorite_probability),
        ):
            option.setChecked(settings.value("private_message/{}_enabled".format(key), False, type=bool))
            probability.setValue(int(settings.value("private_message/{}_probability".format(key), 10)))
        self._update_task_summary()

    def _update_task_summary(self) -> None:
        template = self.template_combo.currentData(Qt.ItemDataRole.UserRole)
        template_name = "未配置模板"
        if isinstance(template, dict) and str(template.get("id") or "").strip():
            template_name = str(template.get("name") or "未命名模板")
        account = "不限" if self.account_limit.value() == 0 else "{} 条".format(self.account_limit.value())
        global_limit = "不限" if self.global_limit.value() == 0 else "{} 条".format(self.global_limit.value())
        interval = "{}–{} 秒".format(self.interval_min_seconds.value(), self.interval_max_seconds.value())
        actions = []
        for key, option, probability in (
            ("关注", self.follow_option, self.follow_probability),
            ("点赞", self.like_option, self.like_probability),
            ("收藏", self.favorite_option, self.favorite_probability),
        ):
            if option.isChecked():
                actions.append("{}{}%".format(key, probability.value()))
        actions_text = "、".join(actions) if actions else "无"
        self.task_summary.setText(
            "模板：{} ｜ 单账号上限：{} ｜ 全局：{} ｜ 间隔：{} ｜ 附加动作：{}".format(
                template_name, account, global_limit, interval, actions_text
            )
        )

    def save_task_parameters(self) -> None:
        settings = self._task_settings()
        settings.setValue("private_message/config_version", self.TASK_SETTINGS_VERSION)
        settings.setValue("private_message/account_limit", self.account_limit.value())
        settings.setValue("private_message/global_limit", self.global_limit.value())
        settings.setValue("private_message/interval_min_seconds", self.interval_min_seconds.value())
        settings.setValue("private_message/interval_max_seconds", self.interval_max_seconds.value())
        template = self.template_combo.currentData(Qt.ItemDataRole.UserRole)
        if isinstance(template, dict) and str(template.get("id") or "").strip():
            settings.setValue("private_message/template_id", str(template.get("id")))
        for key, option, probability in (
            ("follow", self.follow_option, self.follow_probability),
            ("like", self.like_option, self.like_probability),
            ("favorite", self.favorite_option, self.favorite_probability),
        ):
            settings.setValue("private_message/{}_enabled".format(key), option.isChecked())
            settings.setValue("private_message/{}_probability".format(key), probability.value())
        settings.sync()
        self._update_task_summary()
        show_floating_toast(self, "私信任务参数已保存", "success")

    def set_database(self, database) -> None:
        self._database = database
        self.refresh_templates()
        self.load_targets()

    def refresh_templates(self) -> None:
        if not self._database:
            return
        selected = self.template_combo.currentData(Qt.ItemDataRole.UserRole)
        selected_id = str(selected.get("id") or "") if isinstance(selected, dict) else ""
        if not selected_id:
            selected_id = str(self._task_settings().value("private_message/template_id", "") or "")
        rows = self._database.list_private_message_templates()
        self.template_combo.blockSignals(True)
        self.template_combo.clear()
        self.template_combo.addItem("未配置模板", "")
        for row in rows:
            name = str(row.get("name") or "").strip()
            if not name:
                name = "未命名模板"
            self.template_combo.addItem(name, row)
        index = next((
            item_index for item_index in range(1, self.template_combo.count())
            if str((self.template_combo.itemData(item_index, Qt.ItemDataRole.UserRole) or {}).get("id") or "") == selected_id
        ), -1)
        self.template_combo.setCurrentIndex(index if index >= 0 else 0)
        self.template_combo.blockSignals(False)
        self._template_changed(self.template_combo.currentIndex())

    def _template_changed(self, index: int) -> None:
        row = self.template_combo.itemData(index, Qt.ItemDataRole.UserRole)
        if not isinstance(row, dict):
            self._task_settings().remove("private_message/template_id")
            self.template_summary.setText("未选择模板")
            self.template_summary.setToolTip("")
            self._update_task_summary()
            return
        self._task_settings().setValue(
            "private_message/template_id", str(row.get("id") or "")
        )
        lines = self._lines_from_content(str(row.get("content") or ""))
        name = str(row.get("name") or "未命名模板")
        self.template_summary.setText("{} · {} 条消息".format(name, len(lines)))
        self.template_summary.setToolTip("所选模板：{}，{} 条消息".format(name, len(lines)))
        self._update_task_summary()

    def _set_status(self, message: str) -> None:
        self.operation_status.setText(message)

    def reload_progress(self, message: str) -> None:
        self.append_task_log(message)
        self._set_status(message)

    def message_lines(self) -> List[str]:
        template = self.template_combo.currentData(Qt.ItemDataRole.UserRole)
        content = str(template.get("content") or "") if isinstance(template, dict) else ""
        return self._lines_from_content(content)

    @staticmethod
    def _lines_from_content(content: str) -> List[str]:
        return [line.strip() for line in content.splitlines() if strip_zero_width(line).strip()]

    def pause_task(self) -> None:
        self.pause_requested.emit()

    def stop_task(self) -> None:
        self.stop_requested.emit()

    def _on_primary_clicked(self) -> None:
        # One button owns the lifecycle: idle starts, running stops.
        if getattr(self, "_busy", False):
            self.stop_requested.emit()
        else:
            self.start_task(execute=True)

    def set_busy(self, busy: bool, message: str = "") -> None:
        self._busy = bool(busy)
        # The primary button stays clickable while running so it can stop the task.
        self.start_task_button.setText("运行中" if busy else "立即启动")
        self.start_task_button.setToolTip(
            "正在发送；点击停止当前任务" if busy else "按当前参数启动发送"
        )
        self.start_task_button.setEnabled(True)
        self.pause_task_button.setEnabled(bool(busy))
        self.configure_params_button.setEnabled(not busy)
        self.pause_task_button.setText("暂停")
        if not hasattr(self, "_progress_timer"):
            self._progress_timer = QTimer(self)
            self._progress_timer.setInterval(700)
            self._progress_timer.timeout.connect(lambda: self.load_targets(preserve_status=True))
        if busy:
            self._progress_timer.start()
        else:
            self._progress_timer.stop()
        if message:
            self._set_status(message)

    def apply_run_result(self, result: object) -> None:
        result = result if isinstance(result, dict) else {}
        self.load_targets()
        self._set_status(
            "私信任务结束：已发送 {sent}，失败 {failed}，结果未知 {unknown}，待人工 {needs_human}。{reason}".format(
                sent=result.get("sent", 0), failed=result.get("failed", 0),
                unknown=result.get("unknown", 0), needs_human=result.get("needs_human", 0),
                reason=result.get("reason", ""),
            )
        )

    def load_targets(self, preserve_status: bool = False) -> None:
        if not self._database:
            self._set_status("数据库尚未就绪")
            return
        rows = [dict(row) for row in self._database.list_private_message_targets()]
        if rows != self._targets:
            self._targets = rows
            self._render_targets()
        if not preserve_status:
            self._set_status("已加载 {} 个评论用户目标".format(len(self._targets)))

    def push_comments(self, rows: Sequence[Dict[str, object]]) -> int:
        """Queue comment authors, keeping exactly one target row per user.

        Users are matched by SecUID / UID / 抖音号, falling back to nickname only when the
        stored target has no identifier at all. Duplicates are skipped instead of being
        imported again, so re-pushing never adds a row and an existing 「已发送」 state can
        never return to the queue.
        """
        candidates: List[Dict[str, object]] = []
        for row in rows:
            sec_uid = str(row.get("sec_uid") or "").strip()
            uid = str(row.get("uid") or "").strip()
            unique_id = str(row.get("unique_id") or "").strip()
            nickname = str(row.get("nickname") or "").strip()
            if not (sec_uid or uid or unique_id or nickname):
                continue
            candidates.append({
                "sec_uid": sec_uid,
                "nickname": nickname,
                "unique_id": unique_id,
                "uid": uid,
                "aweme_id": str(row.get("aweme_id") or ""),
                "status": "待发送",
                "dedup_key": sec_uid or uid or unique_id or nickname,
            })

        if self._database:
            added = self._database.upsert_private_message_targets(candidates)
            self._targets = [
                dict(row) for row in self._database.list_private_message_targets()
            ]
        else:
            added = 0
            for candidate in candidates:
                strong_keys = private_target_strong_keys(candidate)
                if any(
                    private_target_matches(
                        target, strong_keys, str(candidate.get("nickname") or "")
                    )
                    for target in self._targets
                ):
                    continue
                self._targets.append(candidate)
                added += 1

        duplicate_count = len(candidates) - added
        self._last_push_stats = {
            "input": len(rows),
            "duplicates": duplicate_count,
            "filtered": duplicate_count,
            "pushed": added,
        }
        self._render_targets()
        self._set_status(
            "推送完成：收到 {} 条，重复 {} 条已跳过导入，成功推送 {} 条。".format(
                len(rows), duplicate_count, added
            )
        )
        return added

    def preview_targets(self) -> None:
        if not self._targets:
            self.load_targets()
        self._set_status("目标预览完成：当前队列共 {} 个目标，重复项已跳过导入。".format(len(self._targets)))

    def _filtered_targets(self) -> List[Dict[str, object]]:
        """目标表筛选只影响显示，不修改队列数据。"""
        text = self.target_search.text().strip().lower()
        status = str(self.target_status_filter.currentData() or "")
        visible: List[Dict[str, object]] = []
        for target in self._targets:
            if status and str(target.get("status") or "待发送") != status:
                continue
            if text:
                haystack = " ".join(
                    str(target.get(field) or "")
                    for field in ("nickname", "unique_id", "uid", "aweme_id", "sender_account")
                ).lower()
                if text not in haystack:
                    continue
            visible.append(target)
        return visible

    def _render_targets(self) -> None:
        self._visible_targets = self._filtered_targets()
        self.target_table.setRowCount(len(self._visible_targets))
        status_counts: Dict[str, int] = {}
        for row in self._targets:
            status = str(row.get("status") or "待发送")
            status_counts[status] = status_counts.get(status, 0) + 1
        for sequence, row in enumerate(self._visible_targets, start=1):
            values = (
                str(sequence), str(row.get("nickname") or ""),
                str(row.get("unique_id") or ""), str(row.get("uid") or ""),
                str(row.get("aweme_id") or ""), str(row.get("sender_account") or "—"),
                str(row.get("sent_at") or "—"), str(row.get("status") or "待发送"),
                str(row.get("dedup_key") or ""),
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(
                    (str(row.get("error_message") or "") + "\n消息ID：" + str(row.get("message_id") or "")).strip()
                    if column == 7 else value
                )
                self.target_table.setItem(sequence - 1, column, item)
        shown = len(self._visible_targets)
        visible_note = "" if shown == len(self._targets) else "（显示 {}）".format(shown)
        self.target_count_label.setText(
            "{} 个目标{}  ·  待发送 {}  ·  已分配 {}  ·  已发送 {}  ·  失败 {}  ·  待核实 {}".format(
                len(self._targets), visible_note,
                status_counts.get("待发送", 0),
                status_counts.get("已分配（未发送）", 0),
                status_counts.get("已发送", 0),
                status_counts.get("发送失败", 0) + status_counts.get("失败", 0),
                status_counts.get("结果未知", 0) + status_counts.get("待人工处理", 0),
            )
        )

    @staticmethod
    def _unknown_template_placeholders(lines: Sequence[str]) -> List[str]:
        supported = {"昵称", "抖音号", "UID"}
        found = {
            match.group(1).strip()
            for line in lines
            for match in re.finditer(r"\{([^{}]*)\}", line)
            if match.group(1).strip() not in supported
        }
        return sorted(found)

    @staticmethod
    def _has_unbalanced_template_braces(lines: Sequence[str]) -> bool:
        return any(re.search(r"[{}]", re.sub(r"\{[^{}]*\}", "", line)) for line in lines)

    def start_task(self, execute: bool = False) -> None:
        if getattr(self, "_busy", False):
            return
        self._send_plan = []
        self.pause_task_button.setEnabled(False)
        template = self.template_combo.currentData(Qt.ItemDataRole.UserRole)
        template_id = str(template.get("id") or "").strip() if isinstance(template, dict) else ""
        saved_template = next((
            row for row in self._database.list_private_message_templates()
            if str(row.get("id") or "") == template_id
        ), None) if self._database and template_id else None
        saved_lines = self._lines_from_content(
            str(saved_template.get("content") or "") if saved_template else ""
        )
        if not saved_template or not saved_lines:
            self.append_task_log("启动检查未通过：请先选择已保存且内容有效的私信模板")
            show_floating_toast(self, "请先选择已保存且内容有效的私信模板")
            self._set_status("模板无效，请先保存模板")
            return
        unknown_placeholders = self._unknown_template_placeholders(saved_lines)
        if unknown_placeholders:
            self.append_task_log("启动检查未通过：模板包含不支持的占位符 {}".format(
                "、".join("{{{}}}".format(value) for value in unknown_placeholders)
            ))
            self._set_status("模板包含不支持的占位符")
            return
        if self._has_unbalanced_template_braces(saved_lines):
            self.append_task_log("启动检查未通过：模板中存在未配对的大括号")
            self._set_status("模板大括号未配对")
            return
        self.template_combo.setItemData(self.template_combo.currentIndex(), saved_template, Qt.ItemDataRole.UserRole)
        self._template_changed(self.template_combo.currentIndex())
        self.load_targets(preserve_status=True)
        if not self._targets:
            self.load_targets()
        if not self._targets:
            self.append_task_log("启动检查未通过：当前没有可用目标，请先从评论采集推送用户")
            self._set_status("没有可用目标")
            return
        if self.interval_min_seconds.value() > self.interval_max_seconds.value():
            self.append_task_log("启动检查未通过：发送间隔范围无效")
            self._set_status("发送间隔范围无效")
            return
        accounts = self._database.list_accounts() if self._database else []
        valid_accounts = [
            account for account in accounts
            if account.session_status == SessionStatus.VALID.value and account.enabled
        ]
        if not valid_accounts:
            paused = any(
                account.session_status == SessionStatus.VALID.value and not account.enabled
                for account in accounts
            )
            self.append_task_log("启动检查未通过：" + (
                "有效账号已全部停用，请先在账号管理中启用账号"
                if paused else "没有有效登录账号，请先在账号管理中校验会话"
            ))
            self._set_status("有效账号已全部停用" if paused else "没有有效登录账号")
            return
        eligible_targets = [
            target for target in self._targets
            if str(target.get("status") or "待发送") in READY_STATUSES
        ]
        if not eligible_targets:
            self.append_task_log("没有待发送目标：已发送/失败/结果未知/待人工项不会自动重发；失败项可右键重置")
            self._set_status("没有待发送目标，请检查状态或右键查看记录")
            return
        self.save_task_parameters()
        self._prepare_target_assignments(valid_accounts)
        try:
            self._send_plan = self.build_send_plan()
            for entry in self._send_plan:
                validate_message(str(entry["message"]))
                if not (entry.get("uid") or entry.get("sec_uid")):
                    raise ValueError("目标 {} 缺少 UID/SecUID，请先补全或删除该目标".format(entry.get("nickname") or entry["dedup_key"]))
        except ValueError as error:
            self._set_status(str(error))
            self.append_task_log("启动检查未通过：" + str(error))
            return
        pending_targets = [target for target in self._targets if str(target.get("status") or "待发送") in READY_STATUSES]
        assigned = sum(1 for row in pending_targets if row.get("sender_account"))
        unassigned = len(pending_targets) - assigned
        skipped_sent = len(self._targets) - len(pending_targets)
        self.append_task_log(
            "启动检查通过：{} 个有效账号，已分配 {} 个待发送目标{}"
            "{}；已生成 {} 条发送计划{}。".format(
                len(valid_accounts), assigned,
                "、{} 个待发送目标因上限未分配".format(unassigned) if unassigned else "",
                "；跳过 {} 个已发送或待核实目标".format(skipped_sent) if skipped_sent else "",
                len(self._send_plan),
                "，将无头运行 Edge 实际发送；验证码自动未通过时打开可见 Edge 供人工处理" if execute else "（预览模式，不会实际发送）",
            )
        )
        self._set_status("已生成 {} 条发送计划{}".format(
            len(self._send_plan), "，正在启动真实发送" if execute else "（预览模式）"
        ))
        if execute:
            config = {
                "template_id": str(saved_template.get("id") or ""),
                "interval_min": self.interval_min_seconds.value(),
                "interval_max": self.interval_max_seconds.value(),
                "account_limit": self.account_limit.value(),
                "global_limit": self.global_limit.value(),
            }
            self.start_requested.emit({"plan": list(self._send_plan), "config": config})

    def build_send_plan(self) -> List[Dict[str, object]]:
        """Build a snapshot consumed by the durable browser sender."""
        lines = self.message_lines()
        if not lines:
            return []
        plan: List[Dict[str, object]] = []
        for target in self._targets:
            if not target.get("sender_account"):
                continue
            if str(target.get("status") or "待发送") not in READY_STATUSES:
                continue
            sequence = len(plan)
            line_index = sequence % len(lines)
            message = expand_template(lines[line_index], target)
            plan.append({
                "sequence": sequence + 1,
                "dedup_key": str(target.get("dedup_key") or ""),
                "sender_account": str(target.get("sender_account") or ""),
                "sender_account_id": str(target.get("sender_account_id") or ""),
                "nickname": str(target.get("nickname") or ""),
                "unique_id": str(target.get("unique_id") or ""),
                "uid": str(target.get("uid") or ""),
                "sec_uid": str(target.get("sec_uid") or ""),
                "template_id": str(self.template_combo.currentData(Qt.ItemDataRole.UserRole).get("id") or ""),
                "message": message,
                "line_index": line_index,
                "aweme_id": str(target.get("aweme_id") or ""),
                "actions": {
                    "follow": self.follow_probability.value() if self.follow_option.isChecked() else 0,
                    "like": self.like_probability.value() if self.like_option.isChecked() else 0,
                    "favorite": self.favorite_probability.value() if self.favorite_option.isChecked() else 0,
                },
            })
        return plan

    def _prepare_target_assignments(self, valid_accounts: Sequence[object]) -> None:
        """Preview a fair account rotation while honoring per-account and global caps."""
        accounts = list(valid_accounts)
        if not accounts:
            self._render_targets()
            return
        names = [str(getattr(account, "nickname", "") or getattr(account, "display_name", "账号")) for account in accounts]
        account_limit = self.account_limit.value()
        global_limit = self.global_limit.value()
        per_account_counts = [0 for _ in accounts]
        assigned = 0
        settings = self._task_settings()
        cursor = int(settings.value("private_message/account_rotation_index", 0)) % len(accounts)
        pending_targets = [target for target in self._targets if str(target.get("status") or "待发送") in READY_STATUSES]
        for target in pending_targets:
            target["sender_account"] = ""
            target["sender_account_id"] = ""
            target["sent_at"] = ""
            target["status"] = "未分配（超出上限）"
        for target in pending_targets:
            if global_limit and assigned >= global_limit:
                break
            searched = 0
            selected = None
            while searched < len(accounts):
                candidate = cursor % len(accounts)
                cursor += 1
                searched += 1
                if account_limit == 0 or per_account_counts[candidate] < account_limit:
                    selected = candidate
                    break
            if selected is None:
                break
            target["sender_account"] = names[selected]
            target["sender_account_id"] = str(getattr(accounts[selected], "id", "") or "")
            target["status"] = "已分配（未发送）"
            per_account_counts[selected] += 1
            assigned += 1
        if assigned:
            settings.setValue("private_message/account_rotation_index", cursor % len(accounts))
            settings.sync()
        if self._database:
            self._database.update_private_message_targets(self._targets)
        self._render_targets()

    def _target_context_menu(self, position) -> None:
        menu = QMenu(self)
        select_all = menu.addAction("全选目标")
        details = menu.addAction("查看选中目标发送记录")
        retry = menu.addAction("重置选中的失败/待人工项")
        confirm_sent = menu.addAction("结果未知：已在平台核实发送，标记已发送")
        delete_selected = menu.addAction("删除选中目标")
        delete_all = menu.addAction("删除全部目标")
        for action in (retry, confirm_sent, delete_selected, delete_all):
            action.setEnabled(not getattr(self, "_busy", False))
        action = menu.exec(self.target_table.viewport().mapToGlobal(position))
        if action is select_all:
            self.target_table.selectAll()
        elif action is details:
            self.show_selected_attempts()
        elif action is retry:
            self.retry_selected_failures()
        elif action is confirm_sent:
            self.confirm_selected_sent()
        elif action is delete_selected:
            self.remove_selected_targets()
        elif action is delete_all:
            self.remove_all_targets()

    def remove_selected_targets(self) -> None:
        if getattr(self, "_busy", False):
            self._set_status("请先停止私信任务再删除目标")
            return
        selected_rows = sorted(
            {index.row() for index in self.target_table.selectionModel().selectedRows()},
            reverse=True,
        )
        if not selected_rows:
            self._set_status("请先选择要删除的目标")
            return
        keys = [
            str(self._visible_targets[index].get("dedup_key") or "")
            for index in selected_rows
            if index < len(self._visible_targets)
        ]
        if self._database and keys:
            self._database.delete_private_message_targets(keys)
        key_set = set(keys)
        self._targets = [
            target for target in self._targets
            if str(target.get("dedup_key") or "") not in key_set
        ]
        self._render_targets()
        self._set_status("已删除 {} 个目标，其他目标保留。".format(len(keys)))

    def remove_all_targets(self) -> None:
        if getattr(self, "_busy", False):
            self._set_status("请先停止私信任务再删除目标")
            return
        count = len(self._targets)
        if not count:
            self._set_status("当前没有可删除的私信目标。")
            return
        if not self._confirm_delete_all_targets(count):
            self._set_status("已取消删除，私信目标保持不变。")
            return
        if self._database:
            self._database.delete_private_message_targets()
        self._targets.clear()
        self._render_targets()
        self._set_status("已删除全部 {} 个私信目标。".format(count))

    def _selected_target_keys(self) -> List[str]:
        return [
            str(self._visible_targets[i.row()]["dedup_key"])
            for i in self.target_table.selectionModel().selectedRows()
            if i.row() < len(self._visible_targets)
        ]

    def retry_selected_failures(self) -> None:
        keys = self._selected_target_keys()
        if not keys or not self._database or getattr(self, "_busy", False):
            return
        if not show_confirm_dialog(self, "重置失败项", "仅将选中的发送失败/待人工项重置为待发送。请先检查错误原因并恢复账号；已发送和结果未知项保持不变。", confirm_text="重置"):
            return
        try:
            self._database.reset_failed_private_message_targets(keys)
        except ValueError as error:
            self._set_status(str(error))
            return
        self.load_targets()

    def show_selected_attempts(self) -> None:
        keys = set(self._selected_target_keys())
        if not keys or not self._database:
            return
        rows = [r for r in self._database.list_private_message_attempts() if r["dedup_key"] in keys]
        dialog = QDialog(self)
        dialog.setWindowTitle("私信发送记录（结果未知项不自动重发）")
        dialog.resize(700, 440)
        layout = QVBoxLayout(dialog)
        editor = QPlainTextEdit()
        editor.setReadOnly(True)
        editor.setPlainText("\n\n".join(
            "目标：{dedup_key}\n账号ID：{account_id}\n状态：{state}\n消息ID：{message_id}\n时间：{updated_at}\n原因：{error}\n附加动作：{actions}".format(**r)
            for r in rows
        ) or "该目标暂无执行记录")
        layout.addWidget(editor)
        close = QPushButton("关闭")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close)
        dialog.exec()

    def confirm_selected_sent(self) -> None:
        keys = self._selected_target_keys()
        if not keys or not self._database or getattr(self, "_busy", False):
            return
        if not show_confirm_dialog(self, "人工核实已发送", "请先在平台会话记录中确认消息已发出。此操作只将选中的结果未知项标记为已发送，并记录人工确认；不会再次发送。", confirm_text="已核实，标记已发送"):
            return
        try:
            self._database.confirm_private_message_sent(keys)
        except ValueError as error:
            self._set_status(str(error))
            return
        self.load_targets()

    def _confirm_delete_all_targets(self, count: int) -> bool:
        return show_confirm_dialog(
            self,
            "删除全部目标",
            "确定删除全部 {} 个私信目标吗？此操作不可撤销。".format(count),
            confirm_text="删除",
            cancel_text="取消",
            danger=True,
        )
