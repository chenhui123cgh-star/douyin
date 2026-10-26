from __future__ import annotations

from typing import List, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .database import Database
from .ui_common import ConfirmDialog, show_floating_toast


class SettingsPage(QWidget):
    """系统设置：代理 IP 池管理 + 全局默认代理 + 自动验证开关。"""

    proxy_list_changed = Signal(list)  # 通知账号管理更新下拉选项
    auto_solve_changed = Signal(bool)  # 自动验证开关变化

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._database: Optional[Database] = None
        self._proxies: List[str] = []  # 内存中的代理地址列表

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 24)
        root.setSpacing(14)

        heading = QLabel("系统设置")
        heading.setObjectName("pageTitle")
        subtitle = QLabel("代理 IP 池管理。单个账号的代理绑定在「账号管理」中设置。")
        subtitle.setObjectName("pageSubtitle")
        root.addWidget(heading)
        root.addWidget(subtitle)

        # 提取配置
        fetch_card = QFrame()
        fetch_card.setObjectName("collectionControls")
        fetch_lay = QVBoxLayout(fetch_card)
        fetch_lay.setContentsMargins(16, 14, 16, 14)
        fetch_lay.setSpacing(10)
        title = QLabel("代理提取")
        title.setObjectName("panelTitle")
        fetch_lay.addWidget(title)

        form = QFormLayout()
        form.setSpacing(10)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.proxy_api_url = QLineEdit()
        self.proxy_api_url.setPlaceholderText("粘贴服务商提取 API 链接")
        self.proxy_type = QComboBox()
        self.proxy_type.addItems(["HTTP", "HTTPS", "SOCKS5"])
        self.proxy_type.setFixedWidth(120)
        self.proxy_timeout = QSpinBox()
        self.proxy_timeout.setRange(5, 60)
        self.proxy_timeout.setValue(15)
        self.proxy_timeout.setSuffix(" 秒")
        form.addRow("提取链接", self.proxy_api_url)
        form.addRow("代理类型", self.proxy_type)
        form.addRow("超时", self.proxy_timeout)
        fetch_lay.addLayout(form)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.fetch_btn = QPushButton("提取 IP")
        self.fetch_btn.setObjectName("primaryButton")
        self.add_proxy_btn = QPushButton("手动添加")
        self.add_proxy_btn.setObjectName("secondaryButton")
        self.verify_all_btn = QPushButton("验证全部")
        self.verify_all_btn.setObjectName("secondaryButton")
        self.clear_dead_btn = QPushButton("清空失效")
        self.clear_dead_btn.setObjectName("secondaryButton")
        btn_row.addWidget(self.fetch_btn)
        btn_row.addWidget(self.add_proxy_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(self.verify_all_btn)
        btn_row.addWidget(self.clear_dead_btn)
        fetch_lay.addLayout(btn_row)
        root.addWidget(fetch_card)

        # 全局默认代理
        global_card = QFrame()
        global_card.setObjectName("collectionControls")
        global_lay = QVBoxLayout(global_card)
        global_lay.setContentsMargins(16, 14, 16, 14)
        global_lay.setSpacing(10)
        gtitle = QLabel("全局默认代理")
        gtitle.setObjectName("panelTitle")
        global_lay.addWidget(gtitle)
        gform = QFormLayout()
        gform.setSpacing(10)
        gform.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.global_proxy_combo = QComboBox()
        self.global_proxy_combo.addItem("不使用代理", "")
        gform.addRow("默认代理", self.global_proxy_combo)
        gtip = QLabel("所有未单独绑定代理的账号默认使用此 IP；在账号管理中可为单个账号指定其他 IP。")
        gtip.setObjectName("mutedLabel")
        gtip.setWordWrap(True)
        global_lay.addLayout(gform)
        global_lay.addWidget(gtip)
        save_row = QHBoxLayout()
        save_row.addStretch(1)
        self.save_global_btn = QPushButton("保存全局设置")
        self.save_global_btn.setObjectName("primaryButton")
        save_row.addWidget(self.save_global_btn)
        global_lay.addLayout(save_row)
        root.addWidget(global_card)
        self.save_global_btn.clicked.connect(self._on_save_global)

        # 自动验证
        auto_card = QFrame()
        auto_card.setObjectName("collectionControls")
        auto_lay = QVBoxLayout(auto_card)
        auto_lay.setContentsMargins(16, 14, 16, 14)
        auto_lay.setSpacing(10)
        atitle = QLabel("自动验证")
        atitle.setObjectName("panelTitle")
        auto_lay.addWidget(atitle)
        aform = QFormLayout()
        aform.setSpacing(10)
        aform.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.auto_solve_check = QCheckBox("开启自动滑块验证")
        self.auto_solve_check.setToolTip(
            "检测到抖音滑块验证码时，先在本机自动尝试识别缺口并拖动；失败后转为人工验证。"
        )
        aform.addRow("自动验证码", self.auto_solve_check)
        atip = QLabel(
            "仅在开启后生效。自动处理仅覆盖拼图滑块；点选、短信、扫码等类型仍走人工验证。"
            "验证失败不会影响原有采集流程，会提示手动处理，运行日志会记录自动验证过程。"
        )
        atip.setObjectName("mutedLabel")
        atip.setWordWrap(True)
        auto_lay.addLayout(aform)
        auto_lay.addWidget(atip)
        auto_save_row = QHBoxLayout()
        auto_save_row.addStretch(1)
        self.save_auto_btn = QPushButton("保存自动验证设置")
        self.save_auto_btn.setObjectName("primaryButton")
        auto_save_row.addWidget(self.save_auto_btn)
        auto_lay.addLayout(auto_save_row)
        root.addWidget(auto_card)
        self.save_auto_btn.clicked.connect(self._on_save_auto_solve)

        # IP 列表
        self.proxy_table = QTableWidget(0, 6)
        self.proxy_table.setHorizontalHeaderLabels(
            ["代理地址", "类型", "状态", "归属地", "延迟", "最后验证"]
        )
        self.proxy_table.verticalHeader().setVisible(False)
        self.proxy_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        h = self.proxy_table.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        h.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        h.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        h.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        h.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        h.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.proxy_table.setColumnWidth(0, 180)
        root.addWidget(self.proxy_table, 1)

        self.fetch_btn.clicked.connect(self._on_fetch)
        self.add_proxy_btn.clicked.connect(self._on_add)
        self.verify_all_btn.clicked.connect(self._on_verify)
        self.clear_dead_btn.clicked.connect(self._on_clear_dead)

    def set_database(self, database: Database) -> None:
        self._database = database
        self.load_settings()

    def load_settings(self) -> None:
        """从数据库加载自动验证开关状态。"""
        if self._database is None:
            return
        enabled = self._database.get_setting("auto_solve_captcha", "1") == "1"
        self.auto_solve_check.setChecked(enabled)

    def _sync_global_combo(self) -> None:
        current = self.global_proxy_combo.currentData()
        self.global_proxy_combo.blockSignals(True)
        self.global_proxy_combo.clear()
        self.global_proxy_combo.addItem("不使用代理", "")
        for addr in self._proxies:
            self.global_proxy_combo.addItem(addr, addr)
        idx = self.global_proxy_combo.findData(current)
        self.global_proxy_combo.setCurrentIndex(max(0, idx))
        self.global_proxy_combo.blockSignals(False)
        self.proxy_list_changed.emit(list(self._proxies))

    def _on_fetch(self) -> None:
        ConfirmDialog(
            self, title="提取 IP",
            message="将从 API 链接拉取代理列表。\n当前为 UI 预览。",
            buttons=[("知道了", "accept")],
        ).exec()

    def _on_add(self) -> None:
        ConfirmDialog(
            self, title="手动添加",
            message="将弹出输入框填写 host:port。\n当前为 UI 预览。",
            buttons=[("知道了", "accept")],
        ).exec()

    def _on_verify(self) -> None:
        ConfirmDialog(
            self, title="验证全部",
            message="将逐个测试代理连通性。\n当前为 UI 预览。",
            buttons=[("知道了", "accept")],
        ).exec()

    def _on_clear_dead(self) -> None:
        ConfirmDialog(
            self, title="清空失效",
            message="将移除不可用代理。\n当前为 UI 预览。",
            buttons=[("知道了", "accept")],
        ).exec()

    def _on_save_global(self) -> None:
        addr = self.global_proxy_combo.currentData() or ""
        text = self.global_proxy_combo.currentText()
        ConfirmDialog(
            self, title="保存成功",
            message="全局默认代理已设为：{}\n所有「跟随全局」的账号将使用此 IP。".format(text),
            buttons=[("确定", "accept")],
        ).exec()

    def _on_save_auto_solve(self) -> None:
        if self._database is None:
            show_floating_toast(self, "数据库未就绪，无法保存。", "error")
            return
        enabled = self.auto_solve_check.isChecked()
        self._database.set_setting("auto_solve_captcha", "1" if enabled else "0")
        self.auto_solve_changed.emit(enabled)
        show_floating_toast(
            self,
            "自动滑块验证已{}。".format("开启" if enabled else "关闭"),
            "success",
        )
