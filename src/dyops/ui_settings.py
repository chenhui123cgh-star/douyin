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
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .config import AppConfig
from .database import Database
from . import hardware
from .profile_manager import ProfileManager, executable_version, profile_root
from .ui_common import ConfirmDialog, show_confirm_dialog, show_floating_toast


class SettingsPage(QWidget):
    """系统设置：标签式布局（代理IP / 全局代理 / 自动验证 / 浏览器环境）。"""

    proxy_list_changed = Signal(list)
    auto_solve_changed = Signal(bool)
    mute_audio_changed = Signal(bool)
    log_retention_changed = Signal(int)
    browser_env_reset = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._database: Optional[Database] = None
        self._proxies: List[str] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 24)
        root.setSpacing(14)

        heading = QLabel("系统设置")
        heading.setObjectName("pageTitle")
        root.addWidget(heading)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        root.addWidget(self.tabs, 1)

        # ---------- Tab1: 代理IP管理 ----------
        tab1 = QWidget()
        t1 = QVBoxLayout(tab1)
        t1.setContentsMargins(4, 16, 4, 4)
        t1.setSpacing(12)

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
        form.addRow("提取链接", self.proxy_api_url)
        form.addRow("代理类型", self.proxy_type)
        form.addRow("超时（秒）", self.proxy_timeout)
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
        t1.addWidget(fetch_card)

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
        t1.addWidget(self.proxy_table, 1)

        self.tabs.addTab(tab1, "代理IP管理")

        # ---------- Tab2: 全局代理 ----------
        tab2 = QWidget()
        t2 = QVBoxLayout(tab2)
        t2.setContentsMargins(4, 16, 4, 4)
        t2.setSpacing(12)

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
        t2.addWidget(global_card)
        t2.addStretch(1)
        self.tabs.addTab(tab2, "全局代理")

        # ---------- Tab3: 自动验证 ----------
        tab3 = QWidget()
        t3 = QVBoxLayout(tab3)
        t3.setContentsMargins(4, 16, 4, 4)
        t3.setSpacing(12)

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
        t3.addWidget(auto_card)

        mute_card = QFrame()
        mute_card.setObjectName("collectionControls")
        mute_lay = QVBoxLayout(mute_card)
        mute_lay.setContentsMargins(16, 14, 16, 14)
        mute_lay.setSpacing(10)
        mtitle = QLabel("浏览器声音")
        mtitle.setObjectName("panelTitle")
        mute_lay.addWidget(mtitle)
        mform = QFormLayout()
        mform.setSpacing(10)
        mform.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.mute_audio_check = QCheckBox("运行抖音时静音浏览器（默认开启）")
        self.mute_audio_check.setToolTip(
            "养号/私信等功能自动打开的浏览器窗口会被静音，刷视频不会突然出声。"
        )
        self.mute_audio_check.setChecked(True)
        mform.addRow("静音", self.mute_audio_check)
        mute_lay.addLayout(mform)
        mtip = QLabel("只影响程序自己打开的浏览器窗口，不影响你平时使用的浏览器。保存后对新启动的窗口生效。")
        mtip.setObjectName("mutedLabel")
        mtip.setWordWrap(True)
        mute_lay.addWidget(mtip)
        mute_save_row = QHBoxLayout()
        mute_save_row.addStretch(1)
        self.save_mute_btn = QPushButton("保存声音设置")
        self.save_mute_btn.setObjectName("primaryButton")
        mute_save_row.addWidget(self.save_mute_btn)
        mute_lay.addLayout(mute_save_row)
        t3.addWidget(mute_card)

        retention_card = QFrame()
        retention_card.setObjectName("collectionControls")
        r_lay = QVBoxLayout(retention_card)
        r_lay.setContentsMargins(16, 14, 16, 14)
        r_lay.setSpacing(10)
        rtitle = QLabel("日志保留")
        rtitle.setObjectName("panelTitle")
        r_lay.addWidget(rtitle)
        rform = QFormLayout()
        rform.setSpacing(10)
        rform.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.log_keep_spin = QSpinBox()
        self.log_keep_spin.setRange(100, 20000)
        self.log_keep_spin.setSingleStep(100)
        self.log_keep_spin.setValue(2000)
        rform.addRow("每个列表保留（条）", self.log_keep_spin)
        r_lay.addLayout(rform)
        rtip = QLabel(
            "自动回复的「回复记录 / 会话用户」、自动养号的「养号记录 / 逐条事件」，"
            "以及各页面底部运行日志，都只保留最新这么多条，超出的自动删除。"
            "采集到的视频、评论、私信目标和模板不受影响。"
        )
        rtip.setObjectName("mutedLabel")
        rtip.setWordWrap(True)
        r_lay.addWidget(rtip)
        r_save_row = QHBoxLayout()
        r_save_row.addStretch(1)
        self.save_retention_btn = QPushButton("保存并立即清理")
        self.save_retention_btn.setObjectName("primaryButton")
        r_save_row.addWidget(self.save_retention_btn)
        r_lay.addLayout(r_save_row)
        t3.addWidget(retention_card)

        # ---------- 浏览器环境 ----------
        browser_card = QFrame()
        browser_card.setObjectName("collectionControls")
        b_lay = QVBoxLayout(browser_card)
        b_lay.setContentsMargins(16, 14, 16, 14)
        b_lay.setSpacing(10)
        btitle = QLabel("浏览器环境")
        btitle.setObjectName("panelTitle")
        b_lay.addWidget(btitle)
        bform = QFormLayout()
        bform.setSpacing(10)
        bform.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.browser_kernel_label = QLabel("—")
        self.browser_kernel_label.setWordWrap(True)
        self.browser_version_label = QLabel("—")
        self.browser_profile_label = QLabel("—")
        self.browser_profile_label.setWordWrap(True)
        bform.addRow("内核", self.browser_kernel_label)
        bform.addRow("版本", self.browser_version_label)
        bform.addRow("环境目录", self.browser_profile_label)
        b_lay.addLayout(bform)

        b_row = QHBoxLayout()
        b_row.setSpacing(8)
        b_row.addWidget(QLabel("账号"))
        self.browser_account_combo = QComboBox()
        self.browser_account_combo.setMinimumWidth(220)
        b_row.addWidget(self.browser_account_combo, 1)
        self.reset_browser_env_btn = QPushButton("重置该账号浏览器环境")
        self.reset_browser_env_btn.setObjectName("secondaryButton")
        b_row.addWidget(self.reset_browser_env_btn)
        b_lay.addLayout(b_row)
        btip = QLabel(
            "内核优先用程序目录下随包自带的 Chromium（runtime/browser），找不到才退到本机 "
            "Playwright 缓存、系统 Chrome、系统 Edge——三条路径互不干扰，也不会改动你已装的浏览器。"
            "每个账号有固定的屏幕环境档案（分辨率 / 缩放），跨天不变；遇到登录态异常可对着该账号"
            "点「重置」，下次运行会重新建档。"
        )
        btip.setObjectName("mutedLabel")
        btip.setWordWrap(True)
        b_lay.addWidget(btip)
        t3.addWidget(browser_card)

        t3.addStretch(1)
        self.tabs.addTab(tab3, "自动验证")

        # ---------- 运行性能 / 多账号并行 ----------
        tab4 = QWidget()
        t4 = QVBoxLayout(tab4)
        t4.setContentsMargins(14, 14, 14, 14)
        t4.setSpacing(12)

        parallel_card = QFrame()
        parallel_card.setObjectName("collectionControls")
        p_lay = QVBoxLayout(parallel_card)
        p_lay.setContentsMargins(16, 14, 16, 14)
        p_lay.setSpacing(10)
        ptitle = QLabel("多账号并行")
        ptitle.setObjectName("panelTitle")
        p_lay.addWidget(ptitle)

        self.parallel_check = QCheckBox(
            "开启多账号并行（关闭后：一个账号跑完才跑下一个）"
        )
        p_lay.addWidget(self.parallel_check)

        pform = QFormLayout()
        pform.setSpacing(10)
        pform.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self.auto_reply_channels_spin = QSpinBox()
        self.auto_reply_channels_spin.setRange(0, 6)
        self.auto_reply_channels_spin.setSpecialValueText("自动（按本机推荐）")
        self.auto_reply_channels_spin.setSuffix(" 路")
        pform.addRow("自动回复同时运行", self.auto_reply_channels_spin)

        self.nurture_channels_spin = QSpinBox()
        self.nurture_channels_spin.setRange(0, 4)
        self.nurture_channels_spin.setSpecialValueText("自动（按本机推荐）")
        self.nurture_channels_spin.setSuffix(" 路")
        pform.addRow("自动养号同时运行", self.nurture_channels_spin)
        p_lay.addLayout(pform)

        self.hardware_label = QLabel("—")
        self.hardware_label.setObjectName("mutedLabel")
        self.hardware_label.setWordWrap(True)
        p_lay.addWidget(self.hardware_label)

        ptip = QLabel(
            "每一路并行都会独立开一个无头浏览器（约 700~900MB 内存）。开太多会把内存吃满、"
            "页面加载超时，反而更慢。养号要解码视频、更吃 CPU，所以推荐值比自动回复更保守。"
            "填 0 = 自动按本机内存和 CPU 核数推荐。"
        )
        ptip.setObjectName("mutedLabel")
        ptip.setWordWrap(True)
        p_lay.addWidget(ptip)

        p_row = QHBoxLayout()
        p_row.setSpacing(8)
        self.recommend_parallel_btn = QPushButton("按本机重算推荐值")
        self.recommend_parallel_btn.setObjectName("secondaryButton")
        p_row.addWidget(self.recommend_parallel_btn)
        p_row.addStretch(1)
        self.save_parallel_btn = QPushButton("保存")
        self.save_parallel_btn.setObjectName("primaryButton")
        p_row.addWidget(self.save_parallel_btn)
        p_lay.addLayout(p_row)
        t4.addWidget(parallel_card)
        t4.addStretch(1)
        self.tabs.addTab(tab4, "运行性能")

        # 信号
        self.save_global_btn.clicked.connect(self._on_save_global)
        self.save_auto_btn.clicked.connect(self._on_save_auto_solve)
        self.save_mute_btn.clicked.connect(self._on_save_mute_audio)
        self.save_retention_btn.clicked.connect(self._on_save_log_retention)
        self.save_parallel_btn.clicked.connect(self._on_save_parallel)
        self.recommend_parallel_btn.clicked.connect(self._apply_recommend_channels)
        self.reset_browser_env_btn.clicked.connect(self._on_reset_browser_env)
        self.fetch_btn.clicked.connect(self._on_fetch)
        self.add_proxy_btn.clicked.connect(self._on_add)
        self.verify_all_btn.clicked.connect(self._on_verify)
        self.clear_dead_btn.clicked.connect(self._on_clear_dead)

    def set_database(self, database: Database) -> None:
        self._database = database
        self.load_settings()

    def load_settings(self) -> None:
        if self._database is None:
            return
        enabled = self._database.get_setting("auto_solve_captcha", "1") == "1"
        self.auto_solve_check.setChecked(enabled)
        muted = self._database.get_setting("mute_browser_audio", "1") == "1"
        self.mute_audio_check.setChecked(muted)
        try:
            keep = int(self._database.get_setting("log_retain_limit", "2000") or 2000)
        except (TypeError, ValueError):
            keep = 2000
        self.log_keep_spin.setValue(max(100, min(20000, keep)))
        # 多账号并行设置
        try:
            self.parallel_check.setChecked(
                str(self._database.get_setting("parallel_enabled", "1")).strip().lower()
                not in ("0", "false", "off", "no")
            )
            auto_channels = int(str(self._database.get_setting("auto_reply_channels", "0")).strip() or 0)
            nurture_channels = int(str(self._database.get_setting("nurture_channels", "0")).strip() or 0)
        except (TypeError, ValueError):
            auto_channels, nurture_channels = 0, 0
        self.auto_reply_channels_spin.setValue(max(0, min(6, auto_channels)))
        self.nurture_channels_spin.setValue(max(0, min(4, nurture_channels)))
        self.refresh_hardware_hint()
        self.refresh_browser_environment()

    def refresh_hardware_hint(self) -> None:
        """显示本机配置与推荐并发（读不到配置就显示「未知」，不抛异常）。"""
        try:
            self.hardware_label.setText(hardware.summary_text())
        except Exception:
            self.hardware_label.setText("本机配置读取失败，已按保守值（2 路 / 1 路）运行")

    def _apply_recommend_channels(self) -> None:
        """把两个通道数重置为「自动（按本机推荐）」，用户再点保存才生效。"""
        self.auto_reply_channels_spin.setValue(0)
        self.nurture_channels_spin.setValue(0)
        self.refresh_hardware_hint()
        show_floating_toast(self, "已填入本机推荐值，点「保存」后生效")

    def _on_save_parallel(self) -> None:
        if self._database is None:
            show_floating_toast(self, "数据库未就绪，无法保存。", "error")
            return
        enabled = self.parallel_check.isChecked()
        self._database.set_setting("parallel_enabled", "1" if enabled else "0")
        self._database.set_setting("auto_reply_channels", str(self.auto_reply_channels_spin.value()))
        self._database.set_setting("nurture_channels", str(self.nurture_channels_spin.value()))
        if not enabled:
            message = "已保存：关闭多账号并行，账号将逐个执行"
        else:
            try:
                auto_value = self.auto_reply_channels_spin.value() or hardware.recommend_auto_reply()
                nurture_value = self.nurture_channels_spin.value() or hardware.recommend_nurture()
            except Exception:
                auto_value, nurture_value = 2, 1
            message = "已保存：自动回复 {} 路、自动养号 {} 路并行（下次启动生效）".format(
                auto_value, nurture_value
            )
        show_floating_toast(self, message, "success")

    def refresh_browser_environment(self) -> None:
        """显示当前内核、版本与环境目录，并刷新账号下拉。"""
        config = AppConfig()
        executable = config.resolved_browser_executable()
        if executable:
            source = config.browser_source()
            self.browser_kernel_label.setText("[{}] {}".format(source, executable))
            version = executable_version(executable) or "未知"
            kind = config.resolved_browser_kind()
            self.browser_version_label.setText(
                "{}（{}）".format(version, "Edge 内核" if kind == "edge" else "Chromium 内核")
            )
        else:
            self.browser_kernel_label.setText("未找到可用浏览器内核")
            self.browser_version_label.setText("—")
        self.browser_profile_label.setText(str(profile_root()))

        current = self.browser_account_combo.currentData()
        self.browser_account_combo.blockSignals(True)
        self.browser_account_combo.clear()
        if self._database is not None:
            try:
                accounts = self._database.list_accounts()
            except Exception:
                accounts = []
            for account in accounts:
                label = account.display_name or account.nickname or account.id
                self.browser_account_combo.addItem(label, account.id)
        if self.browser_account_combo.count() == 0:
            self.browser_account_combo.addItem("暂无账号", "")
        index = self.browser_account_combo.findData(current) if current else -1
        self.browser_account_combo.setCurrentIndex(max(0, index))
        self.browser_account_combo.blockSignals(False)
        self.reset_browser_env_btn.setEnabled(
            bool(self.browser_account_combo.currentData())
        )

    def _on_reset_browser_env(self) -> None:
        account_id = self.browser_account_combo.currentData()
        if not account_id:
            show_floating_toast(self, "请先选择账号。", "error")
            return
        label = self.browser_account_combo.currentText()
        confirmed = show_confirm_dialog(
            self,
            "重置浏览器环境",
            "将删除「{}」的浏览器环境目录（Cookie 缓存、指纹种子）。\n"
            "账号列表里的登录态不受影响，下次运行会重新建立环境。".format(label),
            confirm_text="重置",
        )
        if not confirmed:
            return
        removed = ProfileManager().reset(account_id)
        self.browser_env_reset.emit(account_id)
        show_floating_toast(
            self,
            "已重置「{}」的浏览器环境".format(label) if removed else "该账号还没有环境目录，无需重置",
        )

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
        text = self.global_proxy_combo.currentText()
        ConfirmDialog(
            self, title="保存成功",
            message="全局默认代理已设为：{}\n所有「跟随全局」的账号将使用此 IP。".format(text),
            buttons=[("确定", "accept")],
        ).exec()

    def _on_save_mute_audio(self) -> None:
        if self._database is None:
            return
        enabled = self.mute_audio_check.isChecked()
        self._database.set_setting("mute_browser_audio", "1" if enabled else "0")
        self.mute_audio_changed.emit(enabled)
        # 保存后给出明确反馈，避免"点了没反应、不知道有没有存"
        show_floating_toast(
            self,
            "已保存：以后打开的浏览器{}".format("静音" if enabled else "会播放声音"),
        )

    def _on_save_log_retention(self) -> None:
        if self._database is None:
            return
        keep = int(self.log_keep_spin.value())
        self._database.set_setting("log_retain_limit", str(keep))
        removed = {"records": 0, "conversations": 0, "runs": 0, "events": 0}
        try:
            removed.update(self._database.trim_auto_reply_history(keep))
        except Exception:
            pass
        try:
            removed.update(self._database.trim_nurture_history(keep))
        except Exception:
            pass
        self.log_retention_changed.emit(keep)
        show_floating_toast(
            self,
            "已保存：各列表保留最新 {} 条；本次清理 {}".format(
                keep,
                removed.get("records", 0) + removed.get("conversations", 0)
                + removed.get("runs", 0) + removed.get("events", 0),
            ),
        )

    def _on_save_auto_solve(self) -> None:
        if self._database is None:
            show_floating_toast(self, "数据库未就绪，无法保存。", "error")
            return
        enabled = self.auto_solve_check.isChecked()
        self._database.set_setting("auto_solve_captcha", "1" if enabled else "0")
        self.auto_solve_changed.emit(enabled)
        show_floating_toast(self, "已保存：自动滑块验证{}".format("已开启" if enabled else "已关闭"))
        show_floating_toast(
            self,
            "自动滑块验证已{}。".format("开启" if enabled else "关闭"),
            "success",
        )
