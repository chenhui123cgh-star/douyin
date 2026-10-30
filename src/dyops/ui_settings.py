from __future__ import annotations

from typing import List, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import proxy as proxy_module
from .config import AppConfig
from .database import Database
from . import hardware
from .profile_manager import ProfileManager, executable_version, profile_root
from .ui_common import ConfirmDialog, show_confirm_dialog, show_floating_toast


def _format_time_text(raw) -> str:
    """把库里的 ISO 时间压成「YYYY-MM-DD HH:MM:SS」，空值显示破折号。"""
    text = str(raw or "").strip()
    if not text:
        return "—"
    return text.replace("T", " ")[:19]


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
        # 代理表格的原始行（地址/类型/状态/延迟/时间），刷新表格时直接用
        self._proxy_rows: List[dict] = []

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
        self.proxy_timeout.setMaximumWidth(110)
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
        t3_outer = QVBoxLayout(tab3)
        t3_outer.setContentsMargins(0, 0, 0, 0)
        self._verify_scroll = QScrollArea()
        self._verify_scroll.setWidgetResizable(True)
        self._verify_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._verify_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        verify_body = QWidget()
        t3 = QVBoxLayout(verify_body)
        t3.setContentsMargins(4, 16, 4, 4)
        t3.setSpacing(12)
        self._verify_scroll.setWidget(verify_body)
        t3_outer.addWidget(self._verify_scroll)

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
        self.log_keep_spin.setMaximumWidth(170)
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
        # 不加限制会被 QFormLayout 拉成整行宽，看着像个坏掉的文本框
        self.auto_reply_channels_spin.setMaximumWidth(260)
        pform.addRow("自动回复同时运行", self.auto_reply_channels_spin)

        self.nurture_channels_spin = QSpinBox()
        self.nurture_channels_spin.setRange(0, 4)
        self.nurture_channels_spin.setSpecialValueText("自动（按本机推荐）")
        self.nurture_channels_spin.setSuffix(" 路")
        self.nurture_channels_spin.setMaximumWidth(260)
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
        # 代理列表也要从库里读出来（表格 + 全局下拉 + 账号页下拉都靠它）
        self._load_proxies()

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
            # 内核路径很长，直接铺在界面上会把这一行撑成好几行、卡片被挤瘪，
            # 这里只显示「来源 + 内核名」，完整路径放 tooltip。
            self.browser_kernel_label.setText(
                "{} · {}".format(
                    "Edge" if config.resolved_browser_kind() == "edge" else "Chromium",
                    source,
                )
            )
            self.browser_kernel_label.setToolTip(str(executable))
            version = executable_version(executable) or "未知"
            kind = config.resolved_browser_kind()
            self.browser_version_label.setText(
                "{}（{}）".format(version, "Edge 内核" if kind == "edge" else "Chromium 内核")
            )
        else:
            self.browser_kernel_label.setText("未找到可用浏览器内核")
            self.browser_kernel_label.setToolTip("")
            self.browser_version_label.setText("—")
        # 环境目录同理：只显示最后几级目录，完整路径放 tooltip
        root_text = str(profile_root())
        segments = root_text.replace("\\", "/").split("/")
        short = root_text if len(root_text) <= 56 else "…/" + "/".join(segments[-3:])
        self.browser_profile_label.setText(short)
        self.browser_profile_label.setToolTip(root_text)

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

    # ------------------------------------------------------------------ 代理

    def _proxy_kind(self) -> str:
        return {
            "HTTP": "http",
            "HTTPS": "https",
            "SOCKS5": "socks5",
        }.get(self.proxy_type.currentText(), "http")

    def _proxy_timeout(self) -> float:
        return float(self.proxy_timeout.value())

    def _load_proxies(self) -> None:
        """从库里读代理列表，刷新表格、全局下拉和账号页的下拉选项。"""
        if self._database is None:
            self._proxy_rows = []
            self._proxies = []
            return
        try:
            rows = self._database.list_proxies()
        except Exception:  # noqa: BLE001 - 读不到就显示空表，不该崩界面
            rows = []
        self._proxy_rows = rows
        self._proxies = [str(row.get("address") or "") for row in rows]
        self._refresh_proxy_table()
        self._sync_global_combo()
        try:
            current_global = self._database.global_proxy()
        except Exception:  # noqa: BLE001
            current_global = ""
        index = self.global_proxy_combo.findData(current_global)
        if index < 0 and current_global:
            # 兼容旧数据：库里可能是 host:port，下拉里是 http://host:port
            normalized = proxy_module.normalize(current_global, "http")
            index = self.global_proxy_combo.findData(normalized)
        if index >= 0:
            self.global_proxy_combo.setCurrentIndex(index)

    def _refresh_proxy_table(self) -> None:
        rows = getattr(self, "_proxy_rows", []) or []
        status_text = {"alive": "可用", "dead": "失效", "unknown": "未验证"}
        self.proxy_table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            latency = int(row.get("latency_ms") or 0)
            values = (
                str(row.get("address") or ""),
                str(row.get("kind") or "http").upper(),
                status_text.get(str(row.get("status") or "unknown"), "未验证"),
                str(row.get("region") or "—"),
                "{} ms".format(latency) if latency else "—",
                _format_time_text(row.get("last_checked_at")),
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.proxy_table.setItem(index, column, item)

    def _on_fetch(self) -> None:
        """按提取链接拉一批代理入库。"""
        if self._database is None:
            return
        url = self.proxy_api_url.text().strip()
        if not url:
            show_floating_toast(self, "请先填服务商的提取链接。", "error")
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            addresses = proxy_module.fetch(url, self._proxy_kind(), self._proxy_timeout())
        except Exception as error:  # noqa: BLE001 - 网络/解析失败都只是提示
            message = str(error).splitlines()[0][:80] if str(error) else error.__class__.__name__
            QApplication.restoreOverrideCursor()
            show_floating_toast(self, "提取失败：{}".format(message), "error")
            return
        QApplication.restoreOverrideCursor()
        if not addresses:
            show_floating_toast(self, "返回内容里没找到代理地址。", "error")
            return
        added = self._database.add_proxies(addresses, self._proxy_kind())
        self._load_proxies()
        show_floating_toast(
            self, "提取到 {} 个，新增 {} 个".format(len(addresses), added)
        )

    def _on_add(self) -> None:
        """手动加一个代理。"""
        if self._database is None:
            return
        text, accepted = QInputDialog.getText(
            self,
            "手动添加代理",
            "填 host:port，也可带账号密码（user:pass@host:port）：",
        )
        if not accepted or not str(text).strip():
            return
        added = self._database.add_proxies([str(text)], self._proxy_kind())
        self._load_proxies()
        if added:
            show_floating_toast(self, "已添加代理")
        else:
            show_floating_toast(self, "地址不合法或已存在。", "error")

    def _on_verify(self) -> None:
        """逐个测活：真发一次请求，结果写回库。"""
        rows = getattr(self, "_proxy_rows", []) or []
        if not rows or self._database is None:
            show_floating_toast(self, "还没有代理可验证。", "error")
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        alive = dead = 0
        try:
            for row in rows:
                address = str(row.get("address") or "")
                kind = str(row.get("kind") or "http")
                ok, latency, _reason = proxy_module.check(
                    address, kind, self._proxy_timeout()
                )
                self._database.set_proxy_status(
                    address, "alive" if ok else "dead", latency, ""
                )
                alive += 1 if ok else 0
                dead += 0 if ok else 1
                QApplication.processEvents()  # 让界面别卡成假死
        finally:
            QApplication.restoreOverrideCursor()
        self._load_proxies()
        show_floating_toast(self, "验证完成：可用 {} 个，失效 {} 个".format(alive, dead))

    def _on_clear_dead(self) -> None:
        if self._database is None:
            return
        removed = self._database.clear_dead_proxies()
        self._load_proxies()
        show_floating_toast(
            self,
            "已移除 {} 个失效代理".format(removed) if removed else "没有标记为失效的代理",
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

    def _on_save_global(self) -> None:
        """保存全局默认代理：写入 app_settings，浏览器开新窗口时按它生效。"""
        if self._database is None:
            return
        address = str(self.global_proxy_combo.currentData() or "")
        self._database.set_global_proxy(address)
        show_floating_toast(
            self,
            "全局默认代理已设为：{}".format(address or "不使用代理"),
        )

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
