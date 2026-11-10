from __future__ import annotations

from typing import List, Tuple

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFrame, QGridLayout, QHBoxLayout,
    QLabel, QPlainTextEdit, QPushButton, QSpinBox, QVBoxLayout,
)

from .sensitive_words import PRESETS, ZERO_WIDTH, SensitiveSettings, process_text, strip_zero_width
from .message_text import process_template_text
from . import theme as _theme


def set_plain_text_preserving_bom(editor: QPlainTextEdit, text: str) -> None:
    """Qt treats an initial U+FEFF as a BOM; insert it as actual document content."""
    value = str(text or "")
    if value.startswith("\ufeff"):
        blocked = editor.blockSignals(True)
        undo_enabled = editor.isUndoRedoEnabled()
        try:
            editor.setUndoRedoEnabled(False)
            editor.setPlainText(" " + value)
            cursor = editor.textCursor()
            cursor.setPosition(0)
            cursor.setPosition(1, QTextCursor.MoveMode.KeepAnchor)
            cursor.removeSelectedText()
            editor.setTextCursor(cursor)
        finally:
            editor.setUndoRedoEnabled(undo_enabled)
            editor.blockSignals(blocked)
        if not blocked:
            editor.textChanged.emit()
    else:
        editor.setPlainText(value)


class SensitiveWordPanel(QFrame):
    """Offline text transformation; generated text never changes saved templates."""

    # QString conversion would consume an initial U+FEFF as a BOM.
    use_requested = Signal(object)
    INPUT_LIMIT = 2000

    def _preset_style(self) -> str:
        accent = _theme.color("accent")
        return (
            "QPushButton:checked { background: %s; color: #ffffff; "
            "border-color: %s; }" % (accent, accent)
        )

    def refresh_theme(self) -> None:
        """主题切换后刷新强度预设按钮的选中色。"""
        for button in self.preset_buttons.values():
            button.setStyleSheet(self._preset_style())

    def __init__(self, message_editor: QPlainTextEdit, parent=None) -> None:
        super().__init__(parent)
        self._message_editor = message_editor
        self._results: List[Tuple[str, str]] = []
        self._original = ""
        self.setObjectName("panel")
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(8)

        header = QHBoxLayout()
        title = QLabel("敏感词处理")
        title.setObjectName("panelTitle")
        header.addWidget(title)
        description = QLabel("本地生成文本变体 · 不会自动修改或发送私信")
        description.setObjectName("mutedLabel")
        header.addWidget(description)
        header.addStretch()
        root.addLayout(header)

        body = QHBoxLayout()
        body.setSpacing(16)
        left = QVBoxLayout()
        left.setSpacing(8)
        input_head = QHBoxLayout()
        input_head.addWidget(QLabel("原始文本"))
        self.input_count = QLabel("0 / 2000")
        self.input_count.setObjectName("mutedLabel")
        input_head.addWidget(self.input_count)
        input_head.addStretch()
        self.from_template_button = self._button("取用当前模板", self.load_editor)
        input_head.addWidget(self.from_template_button)
        left.addLayout(input_head)
        self.input = QPlainTextEdit()
        self.input.setPlaceholderText("输入需处理的文本，例如：我的微信号 abc123")
        self.input.setFixedHeight(68)
        self.input.textChanged.connect(self._update_input)
        left.addWidget(self.input)

        preset_row = QHBoxLayout()
        preset_row.setSpacing(6)
        preset_row.addWidget(QLabel("强度预设"))
        self.preset_buttons = {}
        for key, label in (("low", "低风险"), ("mid", "中风险"), ("high", "高风险"), ("ultra", "超强")):
            button = self._button(label, lambda _checked=False, preset=key: self.apply_preset(preset))
            button.setCheckable(True)
            button.setStyleSheet(self._preset_style())
            preset_row.addWidget(button)
            self.preset_buttons[key] = button
        preset_row.addStretch()
        left.addLayout(preset_row)

        methods = QHBoxLayout()
        methods.setSpacing(10)
        self.method_checks = {}
        for key, label in (
            ("synonym", "词语替换"), ("chinese", "汉字变体"),
            ("homoglyph", "同形异码"), ("gap", "字间零宽空白"),
        ):
            check = QCheckBox(label)
            check.setChecked(True)
            methods.addWidget(check)
            self.method_checks[key] = check
            check.toggled.connect(self._options_changed)
        methods.addStretch()
        left.addLayout(methods)

        options = QGridLayout()
        options.setHorizontalSpacing(8)
        options.setVerticalSpacing(6)
        self.chinese_intensity = self._combo((("轻度", "light"), ("标准", "normal"), ("增强", "strong")))
        self.homoglyph_type = self._combo((("西里尔 / 全角混合", "cyrillic"), ("仅全角字符", "fullwidth")))
        self.gap_type = self._combo((
            ("零宽混合", "mixed"), ("U+200B 零宽空格", "zwsp"), ("U+200C 非连接符", "zwnj"),
            ("U+200D 连接符", "zwj"), ("U+FEFF 零宽不换行", "bom"),
        ))
        self.gap_intensity = self._combo((("标准 · 1 个", "normal"), ("增强 · 2~4 个", "strong"), ("超强 · 5~10 个", "ultra")))
        for row, label, combo, column in (
            (0, "汉字强度", self.chinese_intensity, 0), (0, "异码类型", self.homoglyph_type, 2),
            (1, "零宽类型", self.gap_type, 0), (1, "插入密度", self.gap_intensity, 2),
        ):
            options.addWidget(QLabel(label), row, column)
            options.addWidget(combo, row, column + 1)
            combo.currentIndexChanged.connect(self._options_changed)
        options.setColumnStretch(1, 1)
        options.setColumnStretch(3, 1)
        left.addLayout(options)
        action_row = QHBoxLayout()
        self.combo_mode = QCheckBox("组合随机")
        self.combo_mode.setToolTip("按字随机选择汉字变体、同形异码或原字；词语替换和零宽插入独立叠加")
        self.combo_mode.toggled.connect(self._options_changed)
        action_row.addWidget(self.combo_mode)
        action_row.addWidget(QLabel("生成数量"))
        self.batch = QSpinBox()
        self.batch.setRange(1, 10)
        self.batch.setValue(3)
        self.batch.setFixedWidth(64)
        self.batch.valueChanged.connect(self._options_changed)
        action_row.addWidget(self.batch)
        action_row.addStretch()
        self.process_button = self._button("敏感处理", self.process, primary=True)
        action_row.addWidget(self.process_button)
        left.addLayout(action_row)
        body.addLayout(left, 6)

        right = QVBoxLayout()
        right.setSpacing(8)
        result_head = QHBoxLayout()
        result_head.addWidget(QLabel("处理结果"))
        self.result_count = QLabel("共 0 条")
        self.result_count.setObjectName("mutedLabel")
        result_head.addWidget(self.result_count)
        result_head.addStretch()
        self.copy_all_button = self._button("全部复制", self.copy_all)
        self.copy_all_button.setEnabled(False)
        result_head.addWidget(self.copy_all_button)
        right.addLayout(result_head)
        self.result_selector = QComboBox()
        self.result_selector.addItem("尚未生成结果")
        self.result_selector.setEnabled(False)
        self.result_selector.currentIndexChanged.connect(self._render_result)
        selection_row = QHBoxLayout()
        selection_row.setSpacing(4)
        selection_row.addWidget(self.result_selector, 1)
        self.previous_button = self._button("上一条", lambda: self._move_result(-1))
        self.next_button = self._button("下一条", lambda: self._move_result(1))
        self.previous_button.setEnabled(False)
        self.next_button.setEnabled(False)
        selection_row.addWidget(self.previous_button)
        selection_row.addWidget(self.next_button)
        right.addLayout(selection_row)
        self.result = QPlainTextEdit()
        self.result.setReadOnly(True)
        self.result.setPlaceholderText("点击“敏感处理”后在这里查看结果")
        self.result.setMinimumHeight(92)
        self.result.setMaximumHeight(120)
        right.addWidget(self.result, 1)
        self.original = QLabel("原文：—")
        self.original.setTextFormat(Qt.TextFormat.PlainText)
        self.original.setObjectName("mutedLabel")
        self.original.setWordWrap(True)
        self.original.setMaximumHeight(34)
        right.addWidget(self.original)
        self.show_invisible = QCheckBox("预览零宽字符位置（·），复制仍保留原字符")
        self.show_invisible.setToolTip("仅改变此处显示，不向复制结果添加可见间隔")
        self.show_invisible.toggled.connect(self._render_result)
        right.addWidget(self.show_invisible)
        result_actions = QHBoxLayout()
        self.copy_button = self._button("复制此条", self.copy_result)
        self.use_button = self._button("载入私信编辑器", self.use_result)
        self.copy_button.setEnabled(False)
        self.use_button.setEnabled(False)
        result_actions.addWidget(self.copy_button)
        result_actions.addWidget(self.use_button)
        result_actions.addStretch()
        right.addLayout(result_actions)
        body.addLayout(right, 4)
        root.addLayout(body)
        self.status = QLabel("每次处理前清理已有零宽字符；预设名称仅表示处理强度，不代表平台检测结果。")
        self.status.setObjectName("mutedLabel")
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        self.copy_notice = QLabel(self)
        self.copy_notice.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.copy_notice.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.copy_notice.setStyleSheet(
            "QLabel { background: #15803d; color: white; border-radius: 8px;"
            "padding: 10px 16px; font-weight: 600; }"
        )
        self.copy_notice.hide()
        self.copy_notice_timer = QTimer(self)
        self.copy_notice_timer.setSingleShot(True)
        self.copy_notice_timer.setInterval(2200)
        self.copy_notice_timer.timeout.connect(self.copy_notice.hide)

        # Match the reference's initial controls: all methods, normal Chinese,
        # strong gap, no combo, batch 3 (the high preset is not auto-applied).
        self.chinese_intensity.setCurrentIndex(1)
        self.gap_intensity.setCurrentIndex(1)
        self._options_changed()

    @staticmethod
    def _button(label, callback, primary=False):
        button = QPushButton(label)
        button.setObjectName("primaryButton" if primary else "secondaryButton")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(callback)
        return button

    @staticmethod
    def _combo(items):
        combo = QComboBox()
        combo.setMinimumWidth(0)
        for title, value in items:
            combo.addItem(title, value)
        return combo

    def _options_changed(self, *_args) -> None:
        self.chinese_intensity.setEnabled(self.method_checks["chinese"].isChecked())
        self.homoglyph_type.setEnabled(self.method_checks["homoglyph"].isChecked())
        for combo in (self.gap_type, self.gap_intensity):
            combo.setEnabled(self.method_checks["gap"].isChecked())
        self.batch.setEnabled(self.combo_mode.isChecked())
        for button in self.preset_buttons.values():
            button.setChecked(False)
        self._invalidate_result()

    def _invalidate_result(self) -> None:
        if self._results:
            for button in (self.copy_button, self.copy_all_button, self.use_button):
                button.setEnabled(False)
            self.status.setText("原文或参数已修改；当前预览是旧结果，请重新点击敏感处理。")

    def _update_input(self) -> None:
        text = self.input.toPlainText()
        # HTML maxlength uses UTF-16 code units, including two units per emoji.
        count = len(text.encode("utf-16-le")) // 2
        self.input_count.setText("{} / {}".format(count, self.INPUT_LIMIT))
        self.process_button.setEnabled(count <= self.INPUT_LIMIT)
        if count > self.INPUT_LIMIT:
            self.status.setText("原始文本超出 2000 字符，请缩短后处理（表情按 2 字符计）。")
        else:
            self.status.setText("生成结果仅保留在本页；载入编辑器并保存模板后，私信任务才会使用。")
        self._invalidate_result()

    def load_editor(self) -> None:
        set_plain_text_preserving_bom(self.input, self._message_editor.toPlainText())
        self.input.setFocus()

    def settings(self) -> SensitiveSettings:
        return SensitiveSettings(
            **{key: check.isChecked() for key, check in self.method_checks.items()},
            chinese_intensity=self.chinese_intensity.currentData(),
            homoglyph_type=self.homoglyph_type.currentData(),
            gap_type=self.gap_type.currentData(), gap_intensity=self.gap_intensity.currentData(),
        )

    def apply_preset(self, key: str) -> None:
        settings, combo_mode, batch = PRESETS[key]
        for name, check in self.method_checks.items():
            check.setChecked(getattr(settings, name))
        for name in ("chinese_intensity", "homoglyph_type", "gap_type", "gap_intensity"):
            control = getattr(self, name)
            control.setCurrentIndex(control.findData(getattr(settings, name)))
        self.combo_mode.setChecked(combo_mode)
        self.batch.setValue(batch)
        self._options_changed()
        self.preset_buttons[key].setChecked(True)

    def process(self) -> None:
        if len(self.input.toPlainText().encode("utf-16-le")) // 2 > self.INPUT_LIMIT:
            self._update_input()
            return
        self._results = process_template_text(self.input.toPlainText(), self.settings(), self.combo_mode.isChecked(), self.batch.value())
        self._original = strip_zero_width(self.input.toPlainText())
        self.result_selector.blockSignals(True)
        self.result_selector.clear()
        for index, (title, _text) in enumerate(self._results):
            self.result_selector.addItem("第 {} / {} 条".format(index + 1, len(self._results)))
        if not self._results:
            self.result_selector.addItem("尚未生成结果")
        self.result_selector.blockSignals(False)
        self.result_selector.setEnabled(bool(self._results))
        self.result_count.setText("共 {} 条".format(len(self._results)))
        for button in (self.copy_button, self.copy_all_button, self.use_button):
            button.setEnabled(bool(self._results))
        self._render_result()
        self.status.setText(
            "已生成 {} 条，当前显示第 1 条；可用下拉框或上一条/下一条切换。".format(len(self._results))
            if self._results else "请先输入有效文本，并至少勾选一种变体方式。"
        )
        if self._results:
            longest = max(len(line.encode("utf-16-le")) // 2 for _, text in self._results for line in text.split("\n"))
            if longest > 1000:
                self.status.setText("已生成；注意最长一行 {} 字符（含零宽），超过本地发送上限 1000，请缩短。".format(longest))

    def _selected_text(self) -> str:
        index = self.result_selector.currentIndex()
        return self._results[index][1] if 0 <= index < len(self._results) else ""

    def _render_result(self, *_args) -> None:
        index = self.result_selector.currentIndex()
        self.previous_button.setEnabled(bool(self._results) and index > 0)
        self.next_button.setEnabled(0 <= index < len(self._results) - 1)
        text = self._selected_text()
        if self.show_invisible.isChecked():
            for char in ZERO_WIDTH.values():
                text = text.replace(char, "·")
        set_plain_text_preserving_bom(self.result, text)
        self.original.setText("原文：{}".format(self._original or "—"))
        self.original.setToolTip(self._original)

    def _move_result(self, delta: int) -> None:
        index = self.result_selector.currentIndex() + delta
        if 0 <= index < len(self._results):
            self.result_selector.setCurrentIndex(index)

    def _notify_copy(self, message: str) -> None:
        self.status.setText(message)
        self.copy_notice.setText(message)
        self.copy_notice.adjustSize()
        self.copy_notice.move(max(8, (self.width() - self.copy_notice.width()) // 2), 8)
        self.copy_notice.show()
        self.copy_notice.raise_()
        self.copy_notice_timer.start()

    @staticmethod
    def _copy_text(text: str) -> None:
        # PySide's UTF-8 -> QString conversion consumes one initial BOM.
        QApplication.clipboard().setText(("\ufeff" if text.startswith("\ufeff") else "") + text)

    def copy_result(self) -> None:
        if self._results:
            text = self._selected_text()
            self._copy_text(text)
            self._notify_copy("已复制第 {} 条正文".format(self.result_selector.currentIndex() + 1))

    def copy_all(self) -> None:
        if self._results:
            self._copy_text("\n".join(text for _title, text in self._results))
            self._notify_copy("已复制全部 {} 条正文（不含标题）".format(len(self._results)))

    def use_result(self) -> None:
        if self._results:
            self.use_requested.emit(self._selected_text())
