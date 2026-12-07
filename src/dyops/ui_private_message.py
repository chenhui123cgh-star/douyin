from __future__ import annotations

import random
import re
from datetime import datetime
from typing import Dict, List, Sequence, Tuple

from PySide6.QtCore import QRect, QSize, QSettings, Qt, Signal, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QAbstractItemView, QCheckBox, QComboBox, QDialog, QFrame, QGraphicsDropShadowEffect, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu, QMessageBox, QPushButton, QPlainTextEdit, QScrollArea, QSizePolicy, QSpinBox, QSlider, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget

from .private_targets import (
    PM_TARGET_SENT,
    private_target_matches,
    private_target_strong_keys,
)
from . import theme as _theme
from .models import (
    SessionStatus,
)
from .ui_common import (
    CardGlyph,
    CollectionLogPanel,
    ConfirmDialog,
    LivePill,
    PillBadge,
    _TickCheckBox,
    line_icon,
    show_confirm_dialog,
    show_floating_toast,
    style_menu,
)


_TASK_ICONS = {
    "sliders": (
        '<path d="M4 21v-6"/><path d="M4 9V3"/><path d="M12 21v-9"/>'
        '<path d="M12 8V3"/><path d="M20 21v-4"/><path d="M20 11V3"/>'
        '<path d="M1 15h6"/><path d="M9 8h6"/><path d="M17 17h6"/>'
    ),
    "play": '<path d="M7 5v14l11-7Z"/>',
    "pause": (
        '<rect x="7" y="5" width="3" height="14" rx="1"/>'
        '<rect x="14" y="5" width="3" height="14" rx="1"/>'
    ),
    "check": '<path d="m5 12 4 4 10-10"/>',
    "trash": (
        '<path d="M4 7h16"/><path d="M9 7V5a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/>'
        '<path d="M6 7l1 13h10l1-13"/><path d="M10 11v5"/><path d="M14 11v5"/>'
    ),
}
from .ui_sensitive_words import SensitiveWordPanel, set_plain_text_preserving_bom
from .private_message_runtime import READY_STATUSES, validate_message
from .sensitive_words import strip_zero_width
from .message_text import expand_template


class PrivateMessageContentPage(QWidget):
    """Saved multi-line private-message template editor."""

    templates_changed = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        # 页面自身也要透出 WorkspaceSurface：只让 container 透明不够，
        # QWidget 的全局底色会先铺在页面这一层，仍会把渐变盖住。
        self.setProperty("pageRoot", True)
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
        # 这层容器原来被全局 QWidget 底色刷成整块 #edf3fb，挡住了
        # WorkspaceSurface 的雾面渐变，导致私信内容页比其它页偏白、发灰。
        container.setObjectName("pageBody")
        container.setMinimumWidth(860)
        container_layout = QVBoxLayout(container)
        container_layout.setContentsMargins(18, 12, 18, 14)
        container_layout.setSpacing(10)
        title = QLabel("私信内容")
        title.setObjectName("pageTitle")
        title.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        title.setFixedHeight(28)
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(10)
        title_row.addWidget(title)
        subtitle = QLabel("模板编辑与敏感词处理")
        subtitle.setObjectName("pageSubtitle")
        title_row.addWidget(subtitle)
        title_row.setAlignment(subtitle, Qt.AlignmentFlag.AlignBottom)
        title_row.addStretch(1)
        self.content_pill = LivePill("0 个模板")
        title_row.addWidget(self.content_pill)
        container_layout.addLayout(title_row)

        panel = QFrame()
        panel.setObjectName("panel")
        panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)

        panel_head = QHBoxLayout()
        panel_head.setContentsMargins(0, 0, 0, 0)
        panel_head.setSpacing(7)
        panel_head.addWidget(CardGlyph("list"))
        panel_title = QLabel("模板编辑")
        panel_title.setObjectName("panelTitle")
        panel_head.addWidget(panel_title)
        panel_note = QLabel("发送时按行顺序轮换")
        panel_note.setObjectName("cardNote")
        panel_head.addWidget(panel_note)
        panel_head.addStretch(1)
        layout.addLayout(panel_head)

        template_row = QHBoxLayout()
        template_row.setSpacing(10)
        template_box = QVBoxLayout()
        template_box.setSpacing(4)
        template_label = QLabel("消息模板")
        template_label.setObjectName("fieldLabel")
        template_box.addWidget(template_label)
        self.template_combo = QComboBox()
        self.template_combo.addItem("选择模板", "")
        self.template_combo.currentIndexChanged.connect(self._load_selected)
        self.template_combo.setFixedWidth(250)
        template_box.addWidget(self.template_combo)
        template_row.addLayout(template_box)
        name_box = QVBoxLayout()
        name_box.setSpacing(4)
        name_label = QLabel("模板名称")
        name_label.setObjectName("fieldLabel")
        name_box.addWidget(name_label)
        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("例如：首次联系")
        name_box.addWidget(self.name_input)
        template_row.addLayout(name_box, 1)
        layout.addLayout(template_row)

        content_label = QLabel("私信内容")
        content_label.setObjectName("fieldLabel")
        layout.addWidget(content_label)
        self.editor = QPlainTextEdit()
        self.editor.setObjectName("messageEditor")
        self.editor.setPlaceholderText("每行输入一条私信内容；发送时按行顺序轮换。")
        # 编辑器跟着标签页高度伸展：窗口越大写得越舒服，不再留一片空白。
        self.editor.setMinimumHeight(150)
        layout.addWidget(self.editor)
        self.content_metrics = QLabel("0 条有效消息 · 0 字")
        self.content_metrics.setObjectName("mutedLabel")
        toolbar_row = QHBoxLayout()
        toolbar_row.setSpacing(8)
        toolbar_row.addWidget(self.content_metrics)
        toolbar_row.addStretch(1)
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
        toolbar_row.addWidget(self.emoji_combo)
        self.insert_button = QPushButton("插入到当前行")
        self.insert_button.setObjectName("secondaryButton")
        self.insert_button.clicked.connect(self.insert_emoji)
        toolbar_row.addWidget(self.insert_button)
        layout.addLayout(toolbar_row)
        actions = QHBoxLayout()
        actions.setSpacing(10)
        self.save_button = QPushButton("保存模板")
        self.save_button.setObjectName("primaryButton")
        self.save_button.setFixedSize(110, 34)
        self.delete_button = QPushButton("删除模板")
        self.delete_button.setObjectName("dangerButton")
        self.delete_button.setEnabled(False)
        self.delete_button.setFixedSize(110, 34)
        self._apply_template_icons()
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
        saved_title_row.setContentsMargins(0, 0, 0, 0)
        saved_title_row.setSpacing(7)
        saved_title_row.addWidget(CardGlyph("grid"))
        saved_title = QLabel("已保存模板")
        saved_title.setObjectName("panelTitle")
        saved_title_row.addWidget(saved_title)
        saved_note = QLabel("0 个")
        saved_note.setObjectName("cardNote")
        self.saved_template_count = saved_note
        saved_title_row.addWidget(saved_note)
        saved_title_row.addStretch(1)
        saved_layout.addLayout(saved_title_row)
        self.saved_template_table = QTableWidget(0, 3)
        self.saved_template_table.setObjectName("savedTemplateTable")
        self.saved_template_table.setHorizontalHeaderLabels(["模板名称", "内容预览", "操作"])
        self.saved_template_table.verticalHeader().hide()
        self.saved_template_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.saved_template_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.saved_template_table.setAlternatingRowColors(True)
        # 内容列显示完整内容：换行展示所有条目，行高按内容自适应。
        # 表格吃掉卡片剩余高度，条目多时在表内滚动，卡片本身高度不变。
        self.saved_template_table.setWordWrap(True)
        self.saved_template_table.setTextElideMode(Qt.TextElideMode.ElideNone)
        header = self.saved_template_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.saved_template_table.setColumnWidth(0, 132)
        self.saved_template_table.setColumnWidth(2, 130)
        self.saved_template_table.verticalHeader().setDefaultSectionSize(44)
        self.saved_template_table.setMinimumHeight(150)
        # 行高由 _render_saved_templates 按内容行数自己算：ResizeToContents
        # 对换行文本估算偏小，三行会只给三十几像素，文字被裁掉。
        self.saved_template_table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        saved_layout.addWidget(self.saved_template_table)
        self.saved_template_table.horizontalHeader().sectionResized.connect(self._resize_preview_rows)
        cards_row.addWidget(saved_panel, 2)
        # 页面内容比窗口高，硬塞在一起就会顶出屏幕。改成两个标签页：
        # 「模板编辑」里两张卡片吃掉整页高度，「敏感词处理」单独一页放，
        # 两边都能看全，不用上下滚动，也不用把面板藏起来。
        self.sensitive_panel = SensitiveWordPanel(self.editor)
        self.sensitive_panel.use_requested.connect(self._use_sensitive_result)

        editor_tab = QWidget()
        editor_tab_layout = QVBoxLayout(editor_tab)
        editor_tab_layout.setContentsMargins(0, 0, 0, 0)
        editor_tab_layout.setSpacing(0)
        editor_tab_layout.addLayout(cards_row, 1)

        sensitive_tab = QWidget()
        sensitive_tab_layout = QVBoxLayout(sensitive_tab)
        sensitive_tab_layout.setContentsMargins(0, 0, 0, 0)
        sensitive_tab_layout.setSpacing(0)
        sensitive_tab_layout.addWidget(self.sensitive_panel)
        sensitive_tab_layout.addStretch(1)

        self.content_tabs = QTabWidget()
        self.content_tabs.setObjectName("contentTabs")
        self.content_tabs.addTab(editor_tab, "模板编辑")
        self.content_tabs.addTab(sensitive_tab, "敏感词处理")
        container_layout.addWidget(self.content_tabs, 1)
        wrap.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        wrap.addWidget(container, 1)
        scroll_content = QWidget()
        # 滚动区自身、viewport 和内容层都要透明，否则任意一层都会把
        # WorkspaceSurface 的雾面渐变盖成整块实色。
        scroll_content.setObjectName("pageBody")
        scroll_content.setLayout(wrap)
        self.content_scroll = QScrollArea()
        self.content_scroll.setObjectName("pageScroll")
        self.content_scroll.viewport().setObjectName("pageScrollViewport")
        self.content_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.content_scroll.setWidgetResizable(True)
        self.content_scroll.setWidget(scroll_content)
        root.addWidget(self.content_scroll)

        self.save_button.clicked.connect(self.save_template)
        self.delete_button.clicked.connect(self.delete_template)

    def set_database(self, database) -> None:
        self._database = database
        self.refresh_templates()
        self._adopt_task_template()

    def _adopt_task_template(self) -> None:
        """把「私信任务」页当前选中的模板带到内容页。

        不这么做的话，任务页显示用的是「直白」，内容页下拉却是「选择模板」、
        编辑区一片空白，看着像模板丢了。只在内容页还没选模板、也没开始编辑时
        才自动带出，绝不动用户正在写的东西。
        """
        if self._template_id or self._is_dirty():
            return
        if self.editor.toPlainText().strip():
            return
        try:
            settings = QSettings("LocalTools", "DataOperationsConsole")
            wanted = str(settings.value("private_message/template_id", "") or "")
        except Exception:
            return
        if not wanted:
            return
        for index in range(1, self.template_combo.count()):
            row = self.template_combo.itemData(index, Qt.ItemDataRole.UserRole) or {}
            if str(row.get("id") or "") == wanted:
                self.template_combo.setCurrentIndex(index)
                return

    def _use_sensitive_result(self, text: str) -> None:
        # Applying a generated result is an editor change, never an implicit save.
        if self.editor.toPlainText() and not show_confirm_dialog(
            self, "载入处理结果", "将用此结果替换当前编辑区内容，保存模板后才会供私信任务调用。",
            confirm_text="载入结果", cancel_text="取消",
        ):
            return
        set_plain_text_preserving_bom(self.editor, text)
        # 结果落在编辑区，直接切回“模板编辑”让人看见；这一步很容易漏保存，
        # 而私信任务只认已保存的模板，所以顺手在编辑区上方提示一句。
        if hasattr(self, "content_tabs"):
            self.content_tabs.setCurrentIndex(0)
        show_floating_toast(self, "已载入编辑区；点“保存模板”后才会被私信任务使用", "info")
        self.editor.setFocus()
        self.content_scroll.ensureWidgetVisible(self.editor)

    def _apply_template_icons(self) -> None:
        """保存/删除模板按 B 用勾与垃圾桶，删除保持 danger 描边主次。"""
        muted = _theme.color("muted")
        self.save_button.setIconSize(QSize(14, 14))
        self.save_button.setIcon(
            line_icon(_TASK_ICONS["check"], "#ffffff", disabled_color=muted)
        )
        self.delete_button.setIconSize(QSize(14, 14))
        self.delete_button.setIcon(
            line_icon(_TASK_ICONS["trash"], _theme.color("danger"), disabled_color=muted)
        )

    def refresh_theme(self) -> None:
        """主题切换时刷新自绘/内联样式（敏感词预设按钮）。"""
        self._apply_template_icons()
        self.sensitive_panel.refresh_theme()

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

    def has_unsaved_changes(self) -> bool:
        """给私信任务用：编辑器里是否有还没保存进库的修改。"""
        return self._is_dirty()

    def current_template_id(self) -> str:
        return str(self._template_id or "")

    def save_pending_changes(self) -> bool:
        """把编辑器里的修改直接落库；名称或内容不合法时返回 False。"""
        if not self._database or not self._is_dirty():
            return not self._is_dirty()
        self.save_template()
        return not self._is_dirty()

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

    @staticmethod
    def _template_preview(lines: List[str]) -> str:
        """内容列完整展示所有条目，每条一行；空模板给占位提示。"""
        if not lines:
            return "（空模板）"
        return "\n".join(lines)

    def _preview_row_height(self, lines: List[str]) -> int:
        """按内容实际占用高度给行高，够放所有行，又不至于撑爆卡片。"""
        return self._row_height_for_text(self._template_preview(lines))

    def _row_height_for_text(self, text: str) -> int:
        metrics = self.saved_template_table.fontMetrics()
        width = max(160, self.saved_template_table.columnWidth(1) - 20)
        rect = metrics.boundingRect(
            QRect(0, 0, width, 10000),
            int(Qt.TextFlag.TextWordWrap | Qt.TextFlag.TextWrapAnywhere),
            text,
        )
        return max(44, rect.height() + 14)

    def _resize_preview_rows(self, *_args) -> None:
        """列宽变了要重算行高，否则换行位置变了、高度还是旧值会裁字。"""
        table = self.saved_template_table
        for index in range(table.rowCount()):
            item = table.item(index, 1)
            if item is not None:
                table.setRowHeight(index, self._row_height_for_text(item.text()))

    def _render_saved_templates(self) -> None:
        if not self._database:
            return
        rows = self._database.list_private_message_templates()
        self.saved_template_count.setText("{} 个".format(len(rows)))
        self.content_pill.set_text("{} 个模板".format(len(rows)))
        self.saved_template_table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            template_id = str(row.get("id") or "")
            name = str(row.get("name") or "")
            content = str(row.get("content") or "")
            name_item = QTableWidgetItem(name)
            name_item.setToolTip(name)
            self.saved_template_table.setItem(index, 0, name_item)
            lines = [line.strip() for line in content.splitlines() if strip_zero_width(line).strip()]
            content_item = QTableWidgetItem(self._template_preview(lines))
            content_item.setToolTip(content)
            self.saved_template_table.setItem(index, 1, content_item)
            self.saved_template_table.setRowHeight(index, self._preview_row_height(lines))
            cell = QWidget()
            cell.setObjectName("tableActionCell")
            cell_layout = QHBoxLayout(cell)
            cell_layout.setContentsMargins(4, 2, 4, 2)
            cell_layout.setSpacing(4)
            use_button = QPushButton("使用")
            use_button.setObjectName("secondaryButton")
            use_button.setFixedHeight(26)
            use_button.setMinimumWidth(52)
            use_button.setCursor(Qt.CursorShape.PointingHandCursor)
            use_button.clicked.connect(
                lambda _checked=False, selected_id=template_id: self.use_saved_template(selected_id)
            )
            delete_button = QPushButton("删除")
            delete_button.setObjectName("dangerButton")
            delete_button.setFixedHeight(26)
            delete_button.setMinimumWidth(52)
            delete_button.setCursor(Qt.CursorShape.PointingHandCursor)
            delete_button.clicked.connect(
                lambda _checked=False, selected_id=template_id: self._delete_template_by_id(selected_id)
            )
            cell_layout.addWidget(use_button)
            cell_layout.addWidget(delete_button)
            cell_layout.addStretch(1)
            self.saved_template_table.setCellWidget(index, 2, cell)
        # 列宽在布局完成前还是默认值，等这一轮事件跑完按真实宽度再算一次行高。
        QTimer.singleShot(0, self._resize_preview_rows)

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
    BOTTOM_CARD_HEIGHT = 150
    BOTTOM_CARD_HEIGHT_COMPACT = 150
    BOTTOM_CARD_COMPACT_BELOW = 700

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._database = None
        self._targets: List[Dict[str, object]] = []
        self._visible_targets: List[Dict[str, object]] = []
        self._send_plan: List[Dict[str, object]] = []
        self._content_page = None
        self._last_push_stats = {"input": 0, "duplicates": 0, "filtered": 0, "pushed": 0}

        root = QVBoxLayout(self)
        # 下边距 18 → 8：卡片底边贴着窗口下沿，底部不再留一条空带。
        root.setContentsMargins(18, 12, 18, 12)
        root.setSpacing(10)

        heading = QLabel("私信任务")
        heading.setObjectName("pageTitle")
        heading.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        heading.setFixedHeight(28)
        heading_row = QHBoxLayout()
        heading_row.setContentsMargins(0, 0, 0, 0)
        heading_row.setSpacing(10)
        heading_row.addWidget(heading)
        subtitle = QLabel("模板、目标与发送队列")
        subtitle.setObjectName("pageSubtitle")
        heading_row.addWidget(subtitle)
        heading_row.setAlignment(subtitle, Qt.AlignmentFlag.AlignBottom)
        heading_row.addStretch(1)
        self.task_pill = LivePill("0 个目标 · 已发 0")
        heading_row.addWidget(self.task_pill)
        root.addLayout(heading_row)

        # 参数卡已撤掉：模板名进目标预览标题行，启动/暂停/配置按钮进搜索行，
        # 参数摘要只在“配置参数”弹窗里看。
        self.parameters_dialog = QDialog(self)
        self.parameters_dialog.setObjectName("parametersDialog")
        self.parameters_dialog.setWindowFlags(
            Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint
        )
        self.parameters_dialog.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.parameters_dialog.setModal(True)
        self.parameters_dialog.setMinimumSize(600, 520)
        self.parameters_dialog.resize(640, 620)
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

        # 表单标签统一宽度 + 统一间距，让每一行的输入框左边对齐成一条线。
        # 以前标签各自按文字长度撑开，输入框左边缘参差不齐。
        def field_label(text: str) -> QLabel:
            label = QLabel(text)
            label.setObjectName("fieldLabel")
            # 原来是固定 96px：「单账号上限（条）」「账号频率上限（条）」这类
            # 7~8 个全角字会被裁成「单账号上限（条」，用户看不出单位。
            label.setMinimumWidth(96)
            label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            return label

        def inline_label(text: str) -> QLabel:
            label = QLabel(text)
            label.setMinimumWidth(52)
            label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            return label

        def range_dash() -> QLabel:
            label = QLabel("–")
            label.setFixedWidth(10)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            return label

        def unit_label(text: str) -> QLabel:
            label = QLabel(text)
            label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            return label

        def field_block(text: str, widgets, stretch_first: bool = False) -> QVBoxLayout:
            """B 的 .field：标签上置，控件单独一行；同一行内不再塞左标签。"""
            box = QVBoxLayout()
            box.setContentsMargins(0, 0, 0, 0)
            box.setSpacing(4)
            label = field_label(text)
            label.setMinimumWidth(0)
            box.addWidget(label)
            controls = QHBoxLayout()
            controls.setContentsMargins(0, 0, 0, 0)
            controls.setSpacing(8)
            for index, widget in enumerate(widgets):
                controls.addWidget(widget, 1 if (stretch_first and index == 0) else 0)
            if not stretch_first:
                controls.addStretch(1)
            box.addLayout(controls)
            return box

        self.source_combo = QComboBox()
        self.source_combo.addItem("评论采集结果", "comments")
        self.source_combo.setVisible(False)
        self.template_combo = QComboBox()
        self.template_combo.addItem("未配置模板", "")
        self.template_combo.currentIndexChanged.connect(self._template_changed)

        form_grid = QGridLayout()
        form_grid.setContentsMargins(0, 0, 0, 0)
        form_grid.setHorizontalSpacing(18)
        form_grid.setVerticalSpacing(9)
        form_grid.addLayout(
            field_block("消息模板", (self.template_combo,), stretch_first=True),
            0,
            0,
            1,
            2,
        )

        self.account_limit = QSpinBox()
        self.account_limit.setRange(0, 99999)
        self.account_limit.setSpecialValueText("不限")
        self.account_limit.setValue(20)
        self.account_limit.setToolTip("本次任务的单账号尝试上限，不是每日额度；0 为不限")
        self.account_limit.setFixedWidth(92)
        form_grid.addLayout(
            field_block("单账号上限（条）", (self.account_limit,)), 1, 0
        )
        self.global_limit = QSpinBox()
        self.global_limit.setRange(0, 999999)
        self.global_limit.setSpecialValueText("不限")
        self.global_limit.setValue(0)
        self.global_limit.setToolTip("本次任务所有账号的合计尝试上限；0 为不限")
        self.global_limit.setFixedWidth(100)
        form_grid.addLayout(
            field_block("全局上限（条）", (self.global_limit,)), 1, 1
        )

        self.interval_min_seconds = QSpinBox()
        self.interval_min_seconds.setRange(1, 86400)
        self.interval_min_seconds.setValue(30)
        self.interval_min_seconds.setFixedWidth(90)
        self.interval_max_seconds = QSpinBox()
        self.interval_max_seconds.setRange(1, 86400)
        self.interval_max_seconds.setValue(90)
        self.interval_max_seconds.setFixedWidth(90)
        form_grid.addLayout(
            field_block(
                "发送间隔（秒）",
                (self.interval_min_seconds, range_dash(), self.interval_max_seconds),
            ),
            2,
            0,
        )
        self.interval_min_seconds.valueChanged.connect(
            lambda value: self.interval_max_seconds.setMinimum(value)
        )
        self.interval_max_seconds.valueChanged.connect(
            lambda value: self.interval_min_seconds.setMaximum(value)
        )

        self.daily_limit = QSpinBox()
        self.daily_limit.setRange(0, 9999)
        self.daily_limit.setSpecialValueText("不限")
        self.daily_limit.setValue(50)
        self.daily_limit.setFixedWidth(96)
        self.daily_limit.setToolTip("该账号今天已确认发送的条数计入消耗；0 为不限。跨任务累计，重启软件也不清零")
        form_grid.addLayout(
            field_block("每账号每日上限（条）", (self.daily_limit,)), 2, 1
        )
        self.message_rotation = QComboBox()
        self.message_rotation.addItem("按行顺序", "sequence")
        self.message_rotation.addItem("随机取一条", "random")
        self.message_rotation.setFixedWidth(110)
        self.message_rotation.setToolTip("模板有多行时如何取用：按行顺序（跨任务接着上次那一行）或每条随机")
        form_grid.addLayout(
            field_block("消息轮换", (self.message_rotation,)), 3, 0
        )

        # 发送时自动附带微信号：勾选后每条私信末尾拼接「前缀 + 该账号绑定的微信号」。
        self.wechat_follow_box = QCheckBox("发送时自动附带微信号")
        self.wechat_follow_box.setToolTip(
            "勾选后，每条私信末尾自动拼接该发送账号绑定的微信号（前缀可自定义）。\n"
            "话术里已写 {微信号} 占位符时不会重复拼接。"
        )
        self.wechat_prefix_input = QLineEdit()
        self.wechat_prefix_input.setPlaceholderText("如：微信号：")
        self.wechat_prefix_input.setFixedWidth(150)
        form_grid.addLayout(
            field_block("自动附带微信号", (self.wechat_follow_box, self.wechat_prefix_input)), 3, 2
        )

        self.rate_max = QSpinBox()
        self.rate_max.setRange(0, 9999)
        self.rate_max.setSpecialValueText("不限")
        self.rate_max.setValue(self.DEFAULT_RATE_MAX)
        self.rate_max.setFixedWidth(88)
        self.rate_max.setToolTip(
            "同一账号在时间窗口内最多发出多少条：到上限时任务会等窗口释放后继续，"
            "不会判失败。跨任务累计，重启软件也不清零。0 为不限"
        )
        self.rate_window = QSpinBox()
        self.rate_window.setRange(1, 1440)
        self.rate_window.setValue(self.DEFAULT_RATE_WINDOW)
        self.rate_window.setFixedWidth(88)
        form_grid.addLayout(
            field_block(
                "账号频率上限（条）",
                (self.rate_max, unit_label("条 /"), self.rate_window, unit_label("分钟")),
            ),
            3,
            1,
        )

        self.retry_times = QSpinBox()
        self.retry_times.setRange(0, 5)
        self.retry_times.setSpecialValueText("不重试")
        self.retry_times.setValue(1)
        self.retry_times.setFixedWidth(92)
        self.retry_times.setToolTip("只重试确定没发出去的失败项（提交后失败不重试，避免重复私信）")
        self.retry_delay_seconds = QSpinBox()
        self.retry_delay_seconds.setRange(5, 600)
        self.retry_delay_seconds.setValue(30)
        self.retry_delay_seconds.setFixedWidth(96)
        form_grid.addLayout(
            field_block(
                "失败重试（次）",
                (self.retry_times, unit_label("间隔（秒）"), self.retry_delay_seconds),
            ),
            4,
            0,
        )

        self.breaker_failures = QSpinBox()
        self.breaker_failures.setRange(0, 50)
        self.breaker_failures.setSpecialValueText("关闭")
        self.breaker_failures.setValue(5)
        self.breaker_failures.setFixedWidth(92)
        self.breaker_pause_minutes = QSpinBox()
        self.breaker_pause_minutes.setRange(1, 720)
        self.breaker_pause_minutes.setValue(10)
        self.breaker_pause_minutes.setFixedWidth(108)
        self.breaker_pause_minutes.setToolTip("连续失败达到设定次数后自动停这么久，然后自动继续；期间可手动停止")
        form_grid.addLayout(
            field_block(
                "连续失败（次）",
                (
                    self.breaker_failures,
                    unit_label("暂停（分钟）"),
                    self.breaker_pause_minutes,
                ),
            ),
            4,
            1,
        )
        dialog_layout.addLayout(form_grid)

        # 说明单独一行：挤在这一行里会被输入框挤到只剩半句。
        breaker_hint = QLabel("连续失败到这个次数就自动停一阵，时间到了自己继续")
        breaker_hint.setObjectName("mutedLabel")
        breaker_hint.setWordWrap(True)
        dialog_layout.addWidget(breaker_hint)

        # 分隔线：把「频率/额度」和「附加动作」两块视觉上分开。
        divider = QFrame()
        divider.setObjectName("dialogDivider")
        divider.setFixedHeight(1)
        dialog_layout.addWidget(divider)

        actions_title = QLabel("附加动作及概率")
        actions_title.setObjectName("panelTitle")
        dialog_layout.addWidget(actions_title)
        actions_grid = QGridLayout()
        actions_grid.setHorizontalSpacing(12)
        actions_grid.setVerticalSpacing(4)
        self.follow_option = _TickCheckBox("关注目标")
        # 实际行为是「从目标最新 3 条作品里随机挑一条」，不是固定第一条；
        # 原来写「第一作品点赞」会让人以为只点最新的那条。
        self.like_option = _TickCheckBox("作品点赞")
        self.like_option.setToolTip("从该用户最新 3 条作品里随机挑一条点赞")
        self.favorite_option = _TickCheckBox("作品收藏")
        self.favorite_option.setToolTip("从该用户最新 3 条作品里随机挑一条收藏")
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

        settle_row = QHBoxLayout()
        settle_row.setSpacing(8)
        settle_row.addWidget(field_label("动作间隔（秒）"))
        self.action_delay_min = QSpinBox()
        self.action_delay_min.setRange(0, 120)
        self.action_delay_min.setValue(2)
        self.action_delay_min.setFixedWidth(76)
        settle_row.addWidget(self.action_delay_min)
        settle_row.addWidget(range_dash())
        self.action_delay_max = QSpinBox()
        self.action_delay_max.setRange(0, 300)
        self.action_delay_max.setValue(5)
        self.action_delay_max.setFixedWidth(76)
        settle_row.addWidget(self.action_delay_max)
        settle_row.addStretch(1)
        dialog_layout.addLayout(settle_row)
        settle_hint = QLabel("每个附加动作之间随机等这么久，节奏别太急")
        settle_hint.setObjectName("mutedLabel")
        settle_hint.setWordWrap(True)
        dialog_layout.addWidget(settle_hint)
        self.action_delay_min.valueChanged.connect(
            lambda value: self.action_delay_max.setMinimum(value)
        )
        self.action_delay_max.valueChanged.connect(
            lambda value: self.action_delay_min.setMaximum(value)
        )

        self.start_task_button = QPushButton("立即启动")
        self.start_task_button.setObjectName("primaryButton")
        self.start_task_button.setEnabled(True)
        self.start_task_button.setToolTip("按当前参数启动发送；运行中再次点击即停止")
        self.pause_task_button = QPushButton("暂停")
        self.pause_task_button.setEnabled(False)
        for button, width in (
            (self.start_task_button, 108),
            (self.pause_task_button, 80),
        ):
            button.setFixedWidth(width)
            button.setFixedHeight(36)
        self.save_params_button = QPushButton("保存参数")
        self.save_params_button.setObjectName("primaryButton")
        self.save_params_button.setFixedWidth(84)
        self.save_params_button.setFixedHeight(34)
        self.close_params_button = QPushButton("完成")
        self.close_params_button.setObjectName("secondaryButton")
        self.close_params_button.setFixedWidth(84)
        self.close_params_button.setFixedHeight(34)
        parameter_actions = QHBoxLayout()
        parameter_actions.setSpacing(10)
        parameter_actions.addStretch(1)
        parameter_actions.addWidget(self.close_params_button)
        parameter_actions.addWidget(self.save_params_button)
        dialog_layout.addLayout(parameter_actions)

        dialog_shadow = QGraphicsDropShadowEffect(dialog_card)
        dialog_shadow.setBlurRadius(40)
        dialog_shadow.setOffset(0, 10)
        dialog_shadow.setColor(
            QColor(0, 0, 0, 90) if _theme.is_dark() else QColor(15, 23, 42, 80)
        )
        dialog_card.setGraphicsEffect(dialog_shadow)

        # 模板名挂在目标预览标题行；三个按钮等搜索行建好后塞进搜索行，
        # 跟“全部状态”下拉框同一水平线，省掉整张参数卡。
        self.template_summary = QLabel("未选择模板")
        self.template_summary.setObjectName("mutedLabel")
        self.configure_params_button = QPushButton("配置参数")
        self.configure_params_button.setObjectName("secondaryButton")
        self.configure_params_button.setFixedWidth(104)
        self.configure_params_button.setFixedHeight(36)
        self._apply_action_icons()

        target_panel = QFrame()
        target_panel.setObjectName("panel")
        target_layout = QVBoxLayout(target_panel)
        target_layout.setContentsMargins(14, 12, 14, 14)
        target_title_row = QHBoxLayout()
        target_title_row.setSpacing(7)
        target_title_row.addWidget(CardGlyph("user"))
        target_title = QLabel("目标预览")
        target_title.setObjectName("panelTitle")
        target_title_row.addWidget(target_title)
        target_title_row.addSpacing(8)
        target_note = QLabel("评论用户、发送账号与发送状态")
        target_note.setObjectName("cardNote")
        target_title_row.addWidget(target_note)
        target_title_row.addSpacing(10)
        target_title_row.addWidget(self.template_summary)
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
        # 搜索框原来占满整行，现在收窄成固定宽度，右边让给状态下拉和三个操作按钮。
        self.target_search.setFixedWidth(380)
        filter_row.addWidget(self.target_search)
        self.target_status_filter = QComboBox()
        self.target_status_filter.addItem("全部状态", "")
        for status in ("待发送", "已分配（未发送）", "已发送", "未分配（超出上限）", "发送失败", "结果未知", "待人工处理", "目标已注销", "私密用户"):
            self.target_status_filter.addItem(status, status)
        self.target_status_filter.setFixedWidth(150)
        # 固定高度：跟同行的「配置参数/立即启动/暂停」按钮（36）对齐。QComboBox
        # 没设高度时，在 QHBoxLayout 里会随行高被垂直拉伸（实测被拉到 480），
        # 既难看又会让按钮与下拉框中心线错位。
        self.target_status_filter.setFixedHeight(36)
        filter_row.addWidget(self.target_status_filter)
        # 中间留弹性，配置参数 / 立即启动 / 暂停 跟状态下拉同一水平线、贴右端对齐。
        filter_row.addStretch(1)
        filter_row.addWidget(self.configure_params_button)
        filter_row.addWidget(self.start_task_button)
        filter_row.addWidget(self.pause_task_button)
        target_layout.addLayout(filter_row)

        self.target_table = QTableWidget(0, 10)
        self.target_table.setHorizontalHeaderLabels(
            ["序号", "评论用户", "抖音号", "IP属地", "UID", "来源视频", "发送账号", "发送时间", "状态", "去重键"]
        )
        self.target_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.target_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.target_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.target_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.target_table.verticalHeader().hide()
        self.target_table.setAlternatingRowColors(True)
        self.target_table.horizontalHeader().setStretchLastSection(False)
        # 宽度按 1024 宽窗口配平：8 个固定列合计约 744px，「来源视频」给一个较窄的
        # 固定宽度（以前是 Stretch，会把这一列拉得很长、把状态列挤出视野）。
        # 序号列给 60px：三位数（第 100 条以后）在 42px 下会被截成「…」。
        for column, width in {
            0: 60, 1: 124, 2: 100, 3: 76, 4: 110, 5: 132, 6: 116, 7: 132, 8: 78,
        }.items():
            self.target_table.setColumnWidth(column, width)
        self.target_table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.Stretch
        )
        # 「去重键」是内部字段（sec_uid/uid 派生），显示出来只会把状态列挤出视野。
        self.target_table.setColumnHidden(9, True)
        target_layout.addWidget(self.target_table, 1)

        pager_row = QHBoxLayout()
        pager_row.setContentsMargins(0, 6, 0, 0)
        pager_row.setSpacing(8)
        pager_row.addStretch(1)
        self.pager_filter_label = QLabel("当前筛选：全部状态 · 0 条")
        self.pager_filter_label.setObjectName("cardNote")
        pager_row.addWidget(self.pager_filter_label)
        self.pager_ok = PillBadge("成功 0", "ok")
        self.pager_bad = PillBadge("失败 0", "bad")
        self.pager_warn = PillBadge("待人工 0", "warn")
        # 目标侧终态单独一个徽章：这类目标永远发不了，和「失败」分开统计更清楚
        self.pager_unreachable = PillBadge("不可达 0", "neutral")
        pager_row.addWidget(self.pager_ok)
        pager_row.addWidget(self.pager_bad)
        pager_row.addWidget(self.pager_warn)
        pager_row.addWidget(self.pager_unreachable)
        target_layout.addLayout(pager_row)
        root.addWidget(target_panel, 1)

        # 参数卡撤掉后，任务日志独占底部整行，宽度跟上面的目标预览卡对齐。
        self.task_log_panel = CollectionLogPanel(self, draggable=False)
        self.task_log_panel.setFixedHeight(self.BOTTOM_CARD_HEIGHT)
        self.task_log_panel.title_label.setText("任务日志")
        root.addWidget(self.task_log_panel, 0)
        self._apply_bottom_card_height(self.BOTTOM_CARD_HEIGHT)

        self.source_combo.currentIndexChanged.connect(lambda _index: self.load_targets())
        self.target_search.textChanged.connect(lambda _text: self._render_targets())
        self.target_status_filter.currentIndexChanged.connect(lambda _index: self._render_targets())
        self.target_table.customContextMenuRequested.connect(self._target_context_menu)
        self.start_task_button.clicked.connect(self._on_primary_clicked)
        # 显式无参调用：clicked 带 checked 布尔，直接连过去会被当成 notify=False。
        self.save_params_button.clicked.connect(lambda: self.save_task_parameters())
        self.close_params_button.clicked.connect(self._confirm_task_parameters)
        self.configure_params_button.clicked.connect(
            lambda: self.parameters_dialog.exec()
        )
        self.pause_task_button.clicked.connect(self.pause_requested.emit)
        self.refresh_templates()
        self._restore_task_parameters()

    def append_task_log(self, message: str) -> None:
        # 日志只写不显示：界面上的运行轨迹统一在「实况大屏」看。
        self.task_log_panel.append(message)

    def _sync_bottom_card_height(self) -> None:
        """Pick the tall or compact log-card height for the current page size.

        The log card keeps a fixed height so the table above owns the leftover
        space; switching only between two known values keeps resizing stable
        (no feedback loop, no layout thrash).
        """
        wanted = (
            self.BOTTOM_CARD_HEIGHT_COMPACT
            if self.height() < self.BOTTOM_CARD_COMPACT_BELOW
            else self.BOTTOM_CARD_HEIGHT
        )
        self._apply_bottom_card_height(wanted)

    def _apply_bottom_card_height(self, height: int) -> None:
        """底部只剩任务日志卡：宽度铺满，高度在小屏和常规之间切换。"""
        self.task_log_panel.setFixedHeight(height)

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
    # 每日上限、失败重试与熔断的出厂值；新增参数不改 config_version，
    # 老用户没有这些键时按这里的默认值取值，不会覆盖已保存的上限。
    DEFAULT_DAILY_LIMIT = 50
    # 账号级频率配额（跨任务累计的滚动窗口）。默认间隔 30~90 秒约 1 分钟 1 条，
    # 正常配置碰不到 60 条 / 30 分钟；它拦的是「把间隔改成几秒」或「反复重启任务」。
    DEFAULT_RATE_MAX = 60
    DEFAULT_RATE_WINDOW = 30
    DEFAULT_RETRY_TIMES = 1
    DEFAULT_RETRY_DELAY = 30
    DEFAULT_BREAKER_FAILURES = 5
    DEFAULT_BREAKER_PAUSE = 10
    DEFAULT_ACTION_DELAY_MIN = 2
    DEFAULT_ACTION_DELAY_MAX = 5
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
        self.daily_limit.setValue(int(settings.value("private_message/daily_limit", self.DEFAULT_DAILY_LIMIT)))
        self.rate_max.setValue(int(settings.value("private_message/account_window_max", self.DEFAULT_RATE_MAX)))
        self.rate_window.setValue(int(settings.value("private_message/account_window_minutes", self.DEFAULT_RATE_WINDOW)))
        rotation = str(settings.value("private_message/message_rotation", "sequence") or "sequence")
        rotation_index = self.message_rotation.findData(rotation)
        self.message_rotation.setCurrentIndex(rotation_index if rotation_index >= 0 else 0)
        self.wechat_follow_box.setChecked(settings.value("private_message/wechat_follow", False, type=bool))
        self.wechat_prefix_input.setText(str(settings.value("private_message/wechat_prefix", "微信号：") or "微信号："))
        self.retry_times.setValue(int(settings.value("private_message/retry_times", self.DEFAULT_RETRY_TIMES)))
        self.retry_delay_seconds.setValue(int(settings.value("private_message/retry_delay_seconds", self.DEFAULT_RETRY_DELAY)))
        self.breaker_failures.setValue(int(settings.value("private_message/breaker_failures", self.DEFAULT_BREAKER_FAILURES)))
        self.breaker_pause_minutes.setValue(int(settings.value("private_message/breaker_pause_minutes", self.DEFAULT_BREAKER_PAUSE)))
        delay_min = int(settings.value("private_message/action_delay_min", self.DEFAULT_ACTION_DELAY_MIN))
        delay_max = int(settings.value("private_message/action_delay_max", self.DEFAULT_ACTION_DELAY_MAX))
        if delay_max < delay_min:
            delay_max = delay_min
        self.action_delay_min.setValue(delay_min)
        self.action_delay_max.setValue(delay_max)

    def save_task_parameters(self, notify: bool = True) -> None:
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
        settings.setValue("private_message/daily_limit", self.daily_limit.value())
        settings.setValue("private_message/account_window_max", self.rate_max.value())
        settings.setValue("private_message/account_window_minutes", self.rate_window.value())
        settings.setValue("private_message/message_rotation", str(self.message_rotation.currentData() or "sequence"))
        settings.setValue("private_message/wechat_follow", self.wechat_follow_box.isChecked())
        settings.setValue("private_message/wechat_prefix", self.wechat_prefix_input.text().strip())
        settings.setValue("private_message/retry_times", self.retry_times.value())
        settings.setValue("private_message/retry_delay_seconds", self.retry_delay_seconds.value())
        settings.setValue("private_message/breaker_failures", self.breaker_failures.value())
        settings.setValue("private_message/breaker_pause_minutes", self.breaker_pause_minutes.value())
        settings.setValue("private_message/action_delay_min", self.action_delay_min.value())
        settings.setValue("private_message/action_delay_max", self.action_delay_max.value())
        settings.sync()
        if not notify:
            return
        # 参数弹窗是独立的置顶窗口，提示挂在页面上的话会被弹窗整个盖住；
        # 弹窗开着时把提示挂到弹窗里，保证「已保存」在视线内出现。
        toast_parent = self.parameters_dialog if self.parameters_dialog.isVisible() else self
        show_floating_toast(toast_parent, "私信任务参数已保存", "success")

    def _confirm_task_parameters(self) -> None:
        """「完成」= 保存并关闭，避免改完参数点完成却没存下来。"""
        self.save_task_parameters(notify=False)
        self.parameters_dialog.accept()

    def set_database(self, database) -> None:
        self._database = database
        self.refresh_templates()
        # 首次装载不算「运行日志」：启动时往任务日志里写一条「已加载 N 个目标」
        # 只会让真正的发送记录被顶上去。
        self.load_targets(preserve_status=True)

    def _apply_action_icons(self) -> None:
        """配置/启动/暂停补线性图标，颜色跟随主题。"""
        accent = _theme.color("accent")
        muted = _theme.color("muted")
        for button, body, color in (
            (self.configure_params_button, _TASK_ICONS["sliders"], accent),
            (self.start_task_button, _TASK_ICONS["play"], "#ffffff"),
            (self.pause_task_button, _TASK_ICONS["pause"], accent),
        ):
            button.setIconSize(QSize(14, 14))
            button.setIcon(line_icon(body, color, disabled_color=muted))

    def refresh_theme(self) -> None:
        self._apply_action_icons()
        for badge in (self.pager_ok, self.pager_bad, self.pager_warn):
            badge.refresh_theme()

    def set_content_page(self, page) -> None:
        """私信内容页：启动前用来检查模板有没有未保存的修改。"""
        self._content_page = page

    def select_template(self, template_id: str) -> None:
        for index in range(1, self.template_combo.count()):
            row = self.template_combo.itemData(index, Qt.ItemDataRole.UserRole) or {}
            if str(row.get("id") or "") == str(template_id or ""):
                self.template_combo.setCurrentIndex(index)
                return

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
            return
        self._task_settings().setValue(
            "private_message/template_id", str(row.get("id") or "")
        )
        lines = self._lines_from_content(str(row.get("content") or ""))
        name = str(row.get("name") or "未命名模板")
        self.template_summary.setText("{} · {} 条消息".format(name, len(lines)))
        self.template_summary.setToolTip("所选模板：{}，{} 条消息".format(name, len(lines)))

    def _set_status(self, message: str) -> None:
        """一次性状态提示统一写进任务日志。

        界面上只有任务日志一处显示运行信息：进度、失败细节、启动校验结果
        都走 append_task_log，不再有卡片内的状态行或徽章。
        """
        text = str(message or "").strip()
        if not text:
            return
        self._last_status = text
        if hasattr(self, "task_log_panel"):
            self.append_task_log(text)

    def reload_progress(self, message: str) -> None:
        """运行进度只写任务日志；卡片上不再有第二处显示。"""
        self._last_status = str(message or "").strip()
        self.append_task_log(message)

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
        # 运行中锁模板选择：换模板/换目标会让本轮任务参数不一致。
        self.template_combo.setEnabled(not busy)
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
        # 只刷表格，不写「已加载 N 个目标」：收尾信息已经由运行线程写过一次，
        # 这里再写一条会让日志出现「完成 → 已加载 N 个目标 → 任务结束」的假重启。
        self.load_targets(preserve_status=True)
        if str(getattr(self, "_last_status", "")).startswith("私信任务"):
            return
        self._set_status(
            "私信任务结束：已发送 {sent}，失败 {failed}，结果未知 {unknown}，待人工 {needs_human}。{reason}".format(
                sent=result.get("sent", 0), failed=result.get("failed", 0),
                unknown=result.get("unknown", 0), needs_human=result.get("needs_human", 0),
                reason=result.get("reason", ""),
            )
        )

    def task_progress(self) -> tuple:
        """私信进度：已发送 / 目标总数（给实况大屏的进度条用）。"""
        rows = self._targets or []
        done = sum(
            1 for row in rows if str(row.get("status") or "") in ("已发送", "sent")
        )
        return done, len(rows)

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
                "ip_label": str(row.get("ip_label") or ""),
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

    @staticmethod
    def _format_sent_at(value: object) -> str:
        """把库里存的 UTC ISO 时间（2026-10-28T08:24:53+00:00）显示成本地时间。

        以前直接 str() 打到表里，会原样带出 ``T`` 和时区后缀，列宽一挤还只剩
        半截；这里统一转成本地时区、按“年-月-日 时:分”输出。历史数据里如果有
        不带时区的旧值，astimezone() 会按本地时间处理，不会偏移；解析不了就原样
        返回，别把已有数据弄丢。
        """
        text = str(value or "").strip()
        if not text:
            return "—"
        try:
            return datetime.fromisoformat(text).astimezone().strftime("%Y-%m-%d %H:%M")
        except (ValueError, OSError):
            return text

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
                    for field in ("nickname", "unique_id", "uid", "aweme_id", "ip_label", "sender_account")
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
                str(row.get("unique_id") or ""), str(row.get("ip_label") or ""),
                str(row.get("uid") or ""),
                str(row.get("aweme_id") or ""), str(row.get("sender_account") or "—"),
                self._format_sent_at(row.get("sent_at")), str(row.get("status") or "待发送"),
                str(row.get("dedup_key") or ""),
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(
                    (str(row.get("error_message") or "") + "\n消息ID：" + str(row.get("message_id") or "")).strip()
                    if column == 8 else value
                )
                if column == 8:
                    # 状态列着色：已发送/失败/已注销/私密 一眼分得出来
                    tone = {
                        "已发送": "#16a34a",
                        "发送失败": "#dc2626",
                        "目标已注销": "#9333ea",
                        "私密用户": "#f59e0b",
                        "结果未知": "#0ea5e9",
                        "待人工处理": "#d97706",
                    }.get(str(value))
                    if tone:
                        item.setForeground(QColor(tone))
                self.target_table.setItem(sequence - 1, column, item)
        shown = len(self._visible_targets)
        visible_note = "" if shown == len(self._targets) else "（显示 {}）".format(shown)
        self.target_count_label.setText(
            "{} 个目标{}  ·  待发送 {}  ·  已分配 {}  ·  已发送 {}  ·  失败 {}  ·  待核实 {}  ·  不可达 {}".format(
                len(self._targets), visible_note,
                status_counts.get("待发送", 0),
                status_counts.get("已分配（未发送）", 0),
                status_counts.get("已发送", 0),
                status_counts.get("发送失败", 0) + status_counts.get("失败", 0),
                status_counts.get("结果未知", 0) + status_counts.get("待人工处理", 0),
                status_counts.get("目标已注销", 0) + status_counts.get("私密用户", 0),
            )
        )
        self.task_pill.set_text(
            "{} 个目标 · 已发 {}".format(
                len(self._targets), status_counts.get("已发送", 0)
            )
        )
        self.pager_filter_label.setText(
            "当前筛选：{} · {} 条".format(
                self.target_status_filter.currentText(), shown
            )
        )
        self.pager_ok.set_text("成功 {}".format(status_counts.get("已发送", 0)))
        self.pager_bad.set_text(
            "失败 {}".format(
                status_counts.get("发送失败", 0) + status_counts.get("失败", 0)
            )
        )
        self.pager_warn.set_text(
            "待人工 {}".format(
                status_counts.get("结果未知", 0) + status_counts.get("待人工处理", 0)
            )
        )
        unreachable = status_counts.get("目标已注销", 0) + status_counts.get("私密用户", 0)
        self.pager_unreachable.set_text("不可达 {}".format(unreachable))
        self.pager_unreachable.setVisible(bool(unreachable))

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
        # 发送用的是「已保存的模板」，编辑器里没保存的修改不会生效。
        # 这里先问一句，避免在私信内容页处理完敏感词、直接来启动却发了旧文案。
        content_page = self._content_page
        if content_page is not None and content_page.has_unsaved_changes():
            dialog = ConfirmDialog(
                self,
                title="私信内容有未保存的修改",
                message="启动发送只会用已保存的模板。当前编辑器里的修改还没保存，要先保存吗？",
                buttons=[
                    ("保存并继续", "accept"),
                    ("用已保存内容继续", "destructive"),
                    ("取消启动", "cancel"),
                ],
            )
            dialog.exec()
            role = dialog.result_role()
            if role == "cancel":
                self.append_task_log("已取消启动：私信内容页模板有未保存的修改")
                self._set_status("私信内容有未保存的修改，已取消启动")
                return
            if role == "accept":
                if not content_page.save_pending_changes():
                    self.append_task_log("启动检查未通过：模板保存失败，请检查模板名称和内容")
                    show_floating_toast(self, "模板保存失败，请检查模板名称和内容", "warning")
                    return
                self.refresh_templates()
                self.select_template(content_page.current_template_id())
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
        # 撞过平台发送上限的账号只暂停到明天（登录态是好的），不参与本次轮换。
        pauses = self._database.account_pause() if self._database else {}
        paused_accounts = [account for account in accounts if str(account.id) in pauses]
        if paused_accounts:
            self.append_task_log("以下账号已达平台发送上限，暂停到 {}，本次不参与：{}".format(
                "、".join(sorted({pauses[str(a.id)]["resume_at"] for a in paused_accounts})),
                "、".join(a.display_name for a in paused_accounts),
            ))
        valid_accounts = [
            account for account in accounts
            if account.session_status == SessionStatus.VALID.value and account.enabled
            and str(account.id) not in pauses
        ]
        if not valid_accounts:
            paused = any(
                account.session_status == SessionStatus.VALID.value and not account.enabled
                for account in accounts
            )
            self.append_task_log("启动检查未通过：" + (
                "账号已达平台发送上限，暂停到 {} 自动恢复".format(
                    "、".join(sorted({pauses[str(a.id)]["resume_at"] for a in paused_accounts}))
                )
                if paused_accounts else
                "有效账号已全部停用，请先在账号管理中启用账号"
                if paused else "没有有效登录账号，请先在账号管理中校验会话"
            ))
            self._set_status("账号暂停中，待恢复" if paused_accounts else (
                "有效账号已全部停用" if paused else "没有有效登录账号"))
            return
        eligible_targets = [
            target for target in self._targets
            if str(target.get("status") or "待发送") in READY_STATUSES
        ]
        if not eligible_targets:
            self.append_task_log("没有待发送目标：已发送/失败/结果未知/待人工项不会自动重发；失败项可右键重置")
            self._set_status("没有待发送目标，请检查状态或右键查看记录")
            show_floating_toast(self, "没有待发送目标：请从评论采集推送新用户，或右键重置失败项", "warning")
            return
        self.save_task_parameters()
        self._prepare_target_assignments(valid_accounts, keep_existing=True)
        try:
            self._send_plan = self.build_send_plan(advance_rotation=execute)
            for entry in self._send_plan:
                validate_message(str(entry["message"]))
                if not (entry.get("uid") or entry.get("sec_uid")):
                    raise ValueError("目标 {} 缺少 UID/SecUID，请先补全或删除该目标".format(entry.get("nickname") or entry["dedup_key"]))
        except ValueError as error:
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
                "，将无头运行浏览器实际发送；验证码自动未通过时打开可见浏览器供人工处理" if execute else "（预览模式，不会实际发送）",
            )
        )
        if not self._send_plan:
            # 额度用尽/目标都未分配时计划是 0 条：不能提示「正在启动真实发送」，
            # 否则用户会以为任务已经跑起来了。
            self.append_task_log("发送计划为空：额度已用尽或目标都未分配，未启动发送")
            self._set_status("发送计划为空，未启动")
            return
        self._set_status("已生成 {} 条发送计划{}".format(
            len(self._send_plan), "，正在启动真实发送" if execute else "（预览模式）"
        ))
        if len(saved_lines) == 1 and len(self._send_plan) > 1:
            # 同一条文案连发几十个，是最容易被判定营销话术的形态，先说清楚。
            self.append_task_log(
                "提示：模板只有 1 条内容，本轮 {} 条私信会用完全相同的文案。"
                "建议在私信内容页多写几行，并把消息轮换改成“随机取一条”。".format(len(self._send_plan))
            )
        if execute:
            config = {
                "template_id": str(saved_template.get("id") or ""),
                "interval_min": self.interval_min_seconds.value(),
                "interval_max": self.interval_max_seconds.value(),
                "account_limit": self.account_limit.value(),
                "global_limit": self.global_limit.value(),
                "daily_limit": self.daily_limit.value(),
                "account_window_max": self.rate_max.value(),
                "account_window_minutes": self.rate_window.value(),
                "retry_times": self.retry_times.value(),
                "retry_delay_seconds": self.retry_delay_seconds.value(),
                "breaker_failures": self.breaker_failures.value(),
                "breaker_pause_seconds": self.breaker_pause_minutes.value() * 60,
            }
            self.start_requested.emit({"plan": list(self._send_plan), "config": config})

    def build_send_plan(self, advance_rotation: bool = False) -> List[Dict[str, object]]:
        """Build a snapshot consumed by the durable browser sender."""
        lines = self.message_lines()
        if not lines:
            return []
        random_rotation = str(self.message_rotation.currentData() or "sequence") == "random"
        plan_rng = random.Random()
        settings = self._task_settings()
        # 顺序轮换要跨任务续轮：否则每次重新启动都从第 1 行开始，
        # 模板行数多于单轮目标数时，后面的行永远发不出去。
        start_line = 0 if random_rotation else int(
            settings.value("private_message/line_rotation_cursor", 0) or 0
        ) % len(lines)
        action_delay = {
            "min": self.action_delay_min.value(),
            "max": self.action_delay_max.value(),
        }
        # 发送账号 -> 微信号：话术里的 {微信号} 占位符按当前发送账号展开。
        wechat_by_account = {}
        if self._database:
            try:
                for account in self._database.list_accounts():
                    wechat_by_account[str(account.id)] = (account.wechat or "").strip()
            except Exception:  # noqa: BLE001 - 读微信号失败不影响发送，占位符留空则按缺变量报错
                wechat_by_account = {}
        plan: List[Dict[str, object]] = []
        # 暂停中的账号（平台限流）不生成计划，目标留在「已分配（未发送）」，明天原样可发。
        pauses = self._database.account_pause() if self._database else {}
        for target in self._targets:
            if not target.get("sender_account"):
                continue
            if str(target.get("sender_account_id") or "") in pauses:
                continue
            if str(target.get("status") or "待发送") not in READY_STATUSES:
                continue
            sequence = len(plan)
            if random_rotation:
                line_index = plan_rng.randrange(len(lines))
            else:
                line_index = (start_line + sequence) % len(lines)
            sender_wechat = wechat_by_account.get(str(target.get("sender_account_id") or ""), "")
            message = expand_template(lines[line_index], target, sender_wechat)
            # 勾选「自动附带微信号」时，把微信号按前缀拼到话术末尾。
            # 去重：原话术里已写 {微信号} 占位符（展开后已含微信号）就不重复拼。
            if self.wechat_follow_box.isChecked() and sender_wechat:
                if sender_wechat not in message:
                    prefix = self.wechat_prefix_input.text().strip() or "微信号："
                    message = message + prefix + sender_wechat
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
                "action_delay": dict(action_delay),
            })
        if advance_rotation and plan and not random_rotation:
            settings.setValue(
                "private_message/line_rotation_cursor", (start_line + len(plan)) % len(lines)
            )
            settings.sync()
        return plan

    def _prepare_target_assignments(self, valid_accounts: Sequence[object], keep_existing: bool = False) -> None:
        """Preview a fair account rotation while honoring per-account and global caps.

        默认 ``keep_existing=False``：清空后按轮询游标重排（手动重分配、新增账号走这里）。
        启动检查传 ``keep_existing=True``：先沿用仍然有效的旧分配，只给空出来的目标补账号。
        以前启动时也走清空重排，重启后「已分配（未发送）」全变回「待发送」，
        用户只能再点一次重分配。
        """
        accounts = list(valid_accounts)
        if not accounts:
            self._render_targets()
            return
        names = [str(getattr(account, "nickname", "") or getattr(account, "display_name", "账号")) for account in accounts]
        account_limit = self.account_limit.value()
        global_limit = self.global_limit.value()
        # 每日上限是跨任务累计的：今天已经确认发送的条数先扣掉，只分配剩下的额度。
        daily_limit = self.daily_limit.value()
        sent_today = {}
        if daily_limit and self._database:
            try:
                sent_today = self._database.count_private_message_sent_today() or {}
            except Exception:
                sent_today = {}
        quotas = []
        for account in accounts:
            if not daily_limit:
                quotas.append(None)
                continue
            used = int(sent_today.get(str(getattr(account, "id", "") or ""), 0))
            quotas.append(max(0, daily_limit - used))
        per_account_counts = [0 for _ in accounts]
        assigned = 0
        settings = self._task_settings()
        cursor = int(settings.value("private_message/account_rotation_index", 0)) % len(accounts)
        pending_targets = [target for target in self._targets if str(target.get("status") or "待发送") in READY_STATUSES]
        # 账号 ID -> 账号池下标：沿用旧分配前先确认那个账号还在可用池里。
        slot_by_id = {
            str(getattr(account, "id", "") or ""): index for index, account in enumerate(accounts)
        }

        def _fits(index: int) -> bool:
            if global_limit and assigned >= global_limit:
                return False
            if account_limit and per_account_counts[index] >= account_limit:
                return False
            quota = quotas[index]
            return quota is None or per_account_counts[index] < quota

        for target in pending_targets:
            slot = slot_by_id.get(str(target.get("sender_account_id") or ""))
            if keep_existing and slot is not None and _fits(slot):
                target["sender_account"] = names[slot]
                target["sender_account_id"] = str(getattr(accounts[slot], "id", "") or "")
                target["status"] = "已分配（未发送）"
                per_account_counts[slot] += 1
                assigned += 1
                continue
            target["sender_account"] = ""
            target["sender_account_id"] = ""
            target["sent_at"] = ""
            target["status"] = "未分配（超出上限）"
        for target in pending_targets:
            if target.get("sender_account"):
                continue
            if global_limit and assigned >= global_limit:
                break
            searched = 0
            selected = None
            while searched < len(accounts):
                candidate = cursor % len(accounts)
                cursor += 1
                searched += 1
                if _fits(candidate):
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

    def pending_target_count(self) -> int:
        """还没发出去的目标数（待发送/已分配/未分配），供界面决定要不要提示重分配。"""
        return sum(
            1 for target in self._targets
            if str(target.get("status") or "待发送") in READY_STATUSES
        )

    def _valid_send_accounts(self):
        """当前可用于发送的账号：会话有效且已启用。"""
        if self._database is None:
            return []
        try:
            accounts = self._database.list_accounts()
        except Exception:  # noqa: BLE001 - 账号读取失败按无可用账号处理
            return []
        return [
            account for account in accounts
            if account.session_status == SessionStatus.VALID.value and account.enabled
        ]

    def reassign_targets(self, reason: str = "手动") -> bool:
        """把未发送的目标按当前账号重新分配（不动已发送/失败/待人工项）。"""
        if getattr(self, "_busy", False):
            self.append_task_log("重新分配跳过：私信任务正在运行，请先停止任务")
            return False
        if self._database is None:
            return False
        pending = [
            target for target in self._targets
            if str(target.get("status") or "待发送") in READY_STATUSES
        ]
        if not pending:
            self.append_task_log("重新分配跳过：没有待发送的目标")
            self._set_status("没有待发送目标")
            return False
        accounts = self._valid_send_accounts()
        if not accounts:
            self.append_task_log("重新分配跳过：没有有效且启用的账号")
            self._set_status("没有可用账号")
            return False
        self._prepare_target_assignments(accounts, keep_existing=False)
        assigned = sum(
            1 for target in self._targets
            if str(target.get("status") or "") == "已分配（未发送）"
        )
        unassigned = max(0, len(pending) - assigned)
        self.append_task_log(
            "重新分配完成（{}）：{} 个账号，待发送 {} 条，已分配 {} 条{}".format(
                reason, len(accounts), len(pending), assigned,
                "，{} 条超出上限未分配".format(unassigned) if unassigned else "",
            )
        )
        self._set_status("已重新分配 {} 条".format(assigned))
        return True

    def on_accounts_changed(self, reason: str = "新增账号") -> None:
        """账号池变化（新增/启用）后自动重分配；任务运行中不打断。"""
        if getattr(self, "_busy", False):
            self.append_task_log(
                "账号变化（{}）：任务正在运行，本次不重分配，停止后会按新账号池分配".format(reason)
            )
            return
        if not self._targets:
            return
        self.reassign_targets(reason)

    def _target_context_menu(self, position) -> None:
        busy = getattr(self, "_busy", False)
        selected_rows = [index.row() for index in self.target_table.selectionModel().selectedRows()]
        selected_status = {
            str(self._visible_targets[row].get("status") or "")
            for row in selected_rows
            if row < len(self._visible_targets)
        }
        has_selection = bool(selected_rows)
        has_rows = self.target_table.rowCount() > 0
        menu = QMenu(self)
        style_menu(menu)
        select_all = menu.addAction("全选目标")
        details = menu.addAction("查看选中目标发送记录")
        retry = menu.addAction("重置选中的失败/待人工项")
        retry_all = menu.addAction("重置全部失败/待人工项")
        confirm_sent = menu.addAction("结果未知：已在平台核实发送，标记已发送")
        reassign = menu.addAction("重新分配发送账号")
        clean_no_id = menu.addAction("清理缺少 UID/SecUID 的目标")
        delete_selected = menu.addAction("删除选中目标")
        delete_all = menu.addAction("删除全部目标")
        # 没选中就没有可操作的对象：直接置灰，省得点下去才弹「请先选择」。
        select_all.setEnabled(has_rows)
        details.setEnabled(has_selection)
        retry.setEnabled(
            has_selection and not busy and bool(selected_status & {"发送失败", "待人工处理"})
        )
        # 「全部」按整张目标表判断，与当前筛选/选中无关（失败项可能被筛掉了）
        retry_all.setEnabled(
            has_rows and not busy and any(
                str(target.get("status") or "") in ("发送失败", "待人工处理")
                for target in self._targets
            )
        )
        confirm_sent.setEnabled(has_selection and not busy and "结果未知" in selected_status)
        # 缺 UID/SecUID 的目标会让「启动检查」整批拒绝，这里给一键清理
        no_id_count = sum(
            1 for target in self._targets
            if not str(target.get("sec_uid") or "").strip()
            and not str(target.get("uid") or "").strip()
        )
        reassign.setEnabled(has_rows and not busy)
        clean_no_id.setEnabled(no_id_count > 0 and not busy)
        clean_no_id.setText("清理缺少 UID/SecUID 的目标（{} 条）".format(no_id_count))
        delete_selected.setEnabled(has_selection and not busy)
        delete_all.setEnabled(has_rows and not busy)
        action = menu.exec(self.target_table.viewport().mapToGlobal(position))
        if action is select_all:
            self.target_table.selectAll()
        elif action is details:
            self.show_selected_attempts()
        elif action is retry:
            self.retry_selected_failures()
        elif action is retry_all:
            self.retry_all_failures()
        elif action is confirm_sent:
            self.confirm_selected_sent()
        elif action is reassign:
            self.reassign_targets("右键重分配")
        elif action is clean_no_id:
            self.clean_targets_without_ids()
        elif action is delete_selected:
            self.remove_selected_targets()
        elif action is delete_all:
            self.remove_all_targets()

    def clean_targets_without_ids(self) -> None:
        """删除没有 secUid/UID 的目标：这些目标私信定位不到人，还会让启动检查整批失败。"""
        if getattr(self, "_busy", False):
            self._set_status("请先停止私信任务再清理目标")
            return
        if self._database is None:
            return
        keys = [
            str(target.get("dedup_key") or "")
            for target in self._targets
            if not str(target.get("sec_uid") or "").strip()
            and not str(target.get("uid") or "").strip()
        ]
        keys = [key for key in keys if key]
        if not keys:
            self._set_status("没有缺少 UID/SecUID 的目标")
            return
        if not show_confirm_dialog(
            self, "清理目标",
            "这 {} 条目标没有 UID/SecUID，私信无法定位到人，且会让启动检查失败。\n"
            "确定删除它们吗？".format(len(keys)),
        ):
            return
        removed = self._database.delete_private_message_targets(keys)
        self.append_task_log("已清理缺少 UID/SecUID 的目标 {} 条".format(removed))
        self.load_targets()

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
            try:
                self._database.delete_private_message_targets(keys)
            except ValueError as error:
                # 有任务在跑时 DB 会拒绝：和重置/确认那几处一样给出明确原因，
                # 否则用户点完确认后什么都没发生，也不知道为什么。
                self._set_status(str(error))
                show_floating_toast(self, str(error), "warning")
                return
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

    def retry_all_failures(self) -> None:
        """把所有「发送失败/待人工处理」目标一次性重置为待发送。

        与「重置选中」共用同一个数据库入口，只是 key 取整张目标表里的失败项，
        不依赖当前筛选条件或选中状态——失败项常被状态筛选挡在视野外。
        """
        if not self._database or getattr(self, "_busy", False):
            return
        keys = [
            str(target.get("dedup_key") or "")
            for target in self._targets
            if str(target.get("status") or "") in ("发送失败", "待人工处理")
        ]
        if not keys:
            self._set_status("当前没有发送失败/待人工处理的目标")
            return
        if not show_confirm_dialog(
            self,
            "重置全部失败项",
            "将把全部 {} 个「发送失败/待人工处理」目标重置为待发送。\n\n"
            "已发送、结果未知项保持不变；请先确认错误原因已处理（账号已恢复、网络已恢复）。".format(
                len(keys)
            ),
            confirm_text="全部重置",
        ):
            return
        try:
            self._database.reset_failed_private_message_targets(keys)
        except ValueError as error:
            self._set_status(str(error))
            return
        self.load_targets()
        self._set_status("已重置 {} 个失败/待人工目标为待发送。".format(len(keys)))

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
