from __future__ import annotations

from typing import List, Optional

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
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
    QPlainTextEdit,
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
from .database import Database
from . import hardware
from . import ai_keywords
from .ui_common import (
    CardGlyph,
    FlowLayout,
    LivePill,
    card_head,
    line_icon,
    show_confirm_dialog,
    show_floating_toast,
)
from . import theme


_SETTINGS_ICONS = {
    "check": '<path d="m5 12 4 4 10-10"/>',
    "refresh": '<path d="M21 12a9 9 0 1 1-3-6.7"/><path d="M21 3v6h-6"/>',
    "plus": '<path d="M12 5v14"/><path d="M5 12h14"/>',
    "download": '<path d="M12 3v12"/><path d="m7 10 5 5 5-5"/><path d="M4 21h16"/>',
    "shield": (
        '<path d="M12 3 5 6v6c0 4 3 7 7 9 4-2 7-5 7-9V6Z"/>'
        '<path d="m9 12 2 2 4-4"/>'
    ),
    "trash": (
        '<path d="M4 7h16"/><path d="M9 7V5a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/>'
        '<path d="M6 7l1 13h10l1-13"/><path d="M10 11v5"/><path d="M14 11v5"/>'
    ),
    "users": (
        '<circle cx="9" cy="8" r="2.5"/><path d="M4 18c0-3 2-5 5-5"/>'
        '<circle cx="17" cy="9" r="2"/><path d="M14 18c0-2 1.5-4 3-4"/>'
    ),
    "wifi": (
        '<path d="M3 9a15 15 0 0 1 18 0"/><path d="M6.5 12.5a10 10 0 0 1 11 0"/>'
        '<path d="M10 16a5 5 0 0 1 4 0"/><circle cx="12" cy="19" r="1"/>'
    ),
}


def _format_time_text(raw) -> str:
    """把库里的 ISO 时间压成「YYYY-MM-DD HH:MM:SS」，空值显示破折号。"""
    text = str(raw or "").strip()
    if not text:
        return "—"
    return text.replace("T", " ")[:19]


class SettingsPage(QWidget):
    """系统设置：只留两个页签 ——「代理」和「运行」。

    刻意不展示的东西（用户不需要、只会造成困惑）：
    - 浏览器内核 / 版本 / 环境目录：那是排障信息，不是设置项；
    - 日志保留条数：默认 2000 条已经够用，暴露出来只会让人反复调。
    这两块的能力仍在代码里（默认值照旧生效），只是不再占界面。
    """

    proxy_list_changed = Signal(list)
    # 「自动分配」把代理写进了账号，请求主窗口刷新账号表
    accounts_proxy_assigned = Signal()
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
        root.setContentsMargins(18, 12, 18, 14)
        root.setSpacing(11)

        heading = QLabel("系统设置")
        heading.setObjectName("pageTitle")
        heading_row = QHBoxLayout()
        heading_row.setContentsMargins(0, 0, 0, 0)
        heading_row.setSpacing(10)
        heading_row.addWidget(heading)
        subtitle = QLabel("代理、AI 关键词与运行策略")
        subtitle.setObjectName("pageSubtitle")
        heading_row.addWidget(subtitle)
        heading_row.setAlignment(subtitle, Qt.AlignmentFlag.AlignBottom)
        heading_row.addStretch(1)
        self.settings_pill = LivePill("全局配置")
        heading_row.addWidget(self.settings_pill)
        root.addLayout(heading_row)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        root.addWidget(self.tabs, 1)

        # ---------- Tab1: 代理（左列全局配置，右列代理池） ----------
        tab1 = QWidget()
        t1 = QHBoxLayout(tab1)
        t1.setContentsMargins(4, 16, 4, 4)
        t1.setSpacing(12)

        left_col = QWidget()
        left_lay = QVBoxLayout(left_col)
        left_lay.setContentsMargins(0, 0, 0, 0)
        left_lay.setSpacing(12)
        t1.addWidget(left_col, 20)

        # 全局默认代理放最上面：日常只需要选一个，不必再翻第二个页签。
        global_card = QFrame()
        global_card.setObjectName("collectionControls")
        global_lay = QVBoxLayout(global_card)
        global_lay.setContentsMargins(16, 14, 16, 14)
        global_lay.setSpacing(10)
        global_lay.addLayout(card_head("全局默认代理", "", "grid"))
        gform = QFormLayout()
        gform.setSpacing(5)
        gform.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        gform.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        self.global_proxy_combo = QComboBox()
        self.global_proxy_combo.addItem("不使用代理", "")
        self.global_proxy_combo.addItem("手动输入代理…", "__manual__")
        gform.addRow("默认代理", self.global_proxy_combo)
        global_lay.addLayout(gform)
        save_row = QHBoxLayout()
        save_row.addStretch(1)
        self.save_global_btn = QPushButton("保存全局设置")
        self.save_global_btn.setObjectName("primaryButton")
        save_row.addWidget(self.save_global_btn)
        global_lay.addLayout(save_row)
        left_lay.addWidget(global_card)

        fetch_card = QFrame()
        fetch_card.setObjectName("collectionControls")
        fetch_lay = QVBoxLayout(fetch_card)
        fetch_lay.setContentsMargins(16, 14, 16, 14)
        fetch_lay.setSpacing(10)
        fetch_lay.addLayout(card_head("代理提取", "", "list"))
        form = QFormLayout()
        form.setSpacing(7)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        self.proxy_api_url = QLineEdit()
        self.proxy_api_url.setPlaceholderText("粘贴代理服务商后台的提取链接，形如 https://...")
        self.proxy_type = QComboBox()
        self.proxy_type.addItems(["HTTP", "HTTPS", "SOCKS5"])
        self.proxy_type.setFixedWidth(130)
        self.proxy_timeout = QSpinBox()
        self.proxy_timeout.setRange(5, 60)
        self.proxy_timeout.setValue(15)
        self.proxy_timeout.setFixedWidth(130)
        form.addRow("提取链接", self.proxy_api_url)
        form.addRow("代理类型", self.proxy_type)
        form.addRow("网络超时（秒）", self.proxy_timeout)
        fetch_lay.addLayout(form)

        btn_row = FlowLayout(spacing=8)
        self.fetch_btn = QPushButton("提取 IP")
        self.fetch_btn.setObjectName("primaryButton")
        self.add_proxy_btn = QPushButton("手动添加")
        self.add_proxy_btn.setObjectName("secondaryButton")
        self.verify_all_btn = QPushButton("验证全部")
        self.verify_all_btn.setObjectName("secondaryButton")
        self.clear_dead_btn = QPushButton("清空失效")
        self.clear_dead_btn.setObjectName("secondaryButton")
        self.assign_proxy_btn = QPushButton("自动分配给账号")
        self.assign_proxy_btn.setObjectName("secondaryButton")
        self.assign_proxy_btn.setToolTip(
            "把标记为「可用」的代理轮流分配给所有启用中的账号（多账号各走不同 IP）"
        )
        self.delete_proxy_btn = QPushButton("删除选中")
        self.delete_proxy_btn.setObjectName("secondaryButton")
        btn_row.addWidget(self.fetch_btn)
        btn_row.addWidget(self.add_proxy_btn)
        btn_row.addWidget(self.verify_all_btn)
        btn_row.addWidget(self.assign_proxy_btn)
        btn_row.addWidget(self.delete_proxy_btn)
        btn_row.addWidget(self.clear_dead_btn)
        fetch_lay.addLayout(btn_row)
        left_lay.addWidget(fetch_card)
        left_lay.addStretch(1)

        # 列只留用户真看得懂的：「归属地」原来恒为空（没接 IP 库），
        # 一直显示"—"反而像坏了，直接去掉。
        self.proxy_table = QTableWidget(0, 5)
        self.proxy_table.setHorizontalHeaderLabels(
            ["代理地址", "类型", "状态", "延迟", "最后验证"]
        )
        self.proxy_table.verticalHeader().setVisible(False)
        self.proxy_table.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.proxy_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.proxy_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        h = self.proxy_table.horizontalHeader()
        # 地址列吃掉剩余宽度，其余列按内容固定，避免「HTTP」两侧大片空白。
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column, width in ((1, 60), (2, 70), (3, 70)):
            h.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
            self.proxy_table.setColumnWidth(column, width)
        h.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self.proxy_table.setColumnWidth(4, 120)
        # 空表格只留一句占位，不再堆解释文案（设置页应当一眼看完）。
        self.proxy_empty_hint = QLabel("还没有代理", self.proxy_table.viewport())
        self.proxy_empty_hint.setObjectName("mutedLabel")
        self.proxy_empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.proxy_empty_hint.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.proxy_empty_hint.setVisible(False)

        proxy_card = QFrame()
        proxy_card.setObjectName("collectionControls")
        proxy_lay = QVBoxLayout(proxy_card)
        proxy_lay.setContentsMargins(16, 14, 16, 12)
        proxy_lay.setSpacing(8)
        proxy_head = QHBoxLayout()
        proxy_head.setContentsMargins(0, 0, 0, 0)
        proxy_head.setSpacing(7)
        proxy_head.addWidget(CardGlyph("user"))
        proxy_title = QLabel("代理池")
        proxy_title.setObjectName("panelTitle")
        proxy_head.addWidget(proxy_title)
        proxy_note = QLabel("0 个 · 0 个可用")
        proxy_note.setObjectName("cardNote")
        self.proxy_note = proxy_note
        proxy_head.addWidget(proxy_note)
        proxy_head.addStretch(1)
        self.proxy_refresh_button = QPushButton("刷新")
        self.proxy_refresh_button.setObjectName("secondaryButton")
        self.proxy_refresh_button.setFixedSize(74, 28)
        self.proxy_refresh_button.setToolTip("重新读取代理池")
        self.proxy_refresh_button.clicked.connect(self._load_proxies)
        proxy_head.addWidget(self.proxy_refresh_button)
        proxy_lay.addLayout(proxy_head)
        proxy_lay.addWidget(self.proxy_table, 1)
        proxy_hint = QLabel("右键可复制地址、单独验证或分配给选中账号。")
        proxy_hint.setObjectName("cardNote")
        proxy_hint.setWordWrap(True)
        proxy_lay.addWidget(proxy_hint)
        t1.addWidget(proxy_card, 23)

        self.tabs.addTab(tab1, "代理")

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
        run_cols = QHBoxLayout()
        run_cols.setSpacing(12)
        run_left = QVBoxLayout()
        run_left.setSpacing(12)
        self._run_right = QVBoxLayout()
        self._run_right.setSpacing(12)
        run_cols.addLayout(run_left, 3)
        run_cols.addLayout(self._run_right, 2)
        t3.addLayout(run_cols)
        t3.addStretch(1)
        self._verify_scroll.setWidget(verify_body)
        t3_outer.addWidget(self._verify_scroll)

        auto_card = QFrame()
        auto_card.setObjectName("collectionControls")
        auto_lay = QVBoxLayout(auto_card)
        auto_lay.setContentsMargins(16, 14, 16, 14)
        auto_lay.setSpacing(10)
        auto_lay.addLayout(card_head("自动验证", "", "user"))
        aform = QFormLayout()
        aform.setSpacing(7)
        aform.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        aform.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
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
        self.save_auto_btn = QPushButton("保存自动验证设置")
        self.save_auto_btn.setObjectName("primaryButton")
        auto_save_row.addWidget(self.save_auto_btn)
        auto_save_row.addStretch(1)
        auto_lay.addLayout(auto_save_row)
        run_left.addWidget(auto_card)

        mute_card = QFrame()
        mute_card.setObjectName("collectionControls")
        mute_lay = QVBoxLayout(mute_card)
        mute_lay.setContentsMargins(16, 14, 16, 14)
        mute_lay.setSpacing(10)
        mute_lay.addLayout(card_head("浏览器声音", "", "box"))
        mform = QFormLayout()
        mform.setSpacing(7)
        mform.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        mform.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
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
        self.save_mute_btn = QPushButton("保存声音设置")
        self.save_mute_btn.setObjectName("primaryButton")
        mute_save_row.addWidget(self.save_mute_btn)
        mute_save_row.addStretch(1)
        mute_lay.addLayout(mute_save_row)
        run_left.addWidget(mute_card)

        # 多账号并行（原「运行性能」页签）：和自动验证同属运行配置，合到一页

        parallel_card = QFrame()
        parallel_card.setObjectName("collectionControls")
        p_lay = QVBoxLayout(parallel_card)
        p_lay.setContentsMargins(16, 14, 16, 14)
        p_lay.setSpacing(10)
        p_lay.addLayout(card_head("多账号并行", "", "grid"))

        self.parallel_check = QCheckBox(
            "开启多账号并行（关闭后：一个账号跑完才跑下一个）"
        )
        p_lay.addWidget(self.parallel_check)

        pform = QFormLayout()
        pform.setSpacing(7)
        pform.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        pform.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)

        # 用下拉而不是数字框：数字框只有一个数字、看不出可选范围，
        # 看上去像「没有选项」。下拉把「自动 + 1~N 路」全列出来，点开就知道能选几个。
        self.auto_reply_channels_combo = QComboBox()
        self.auto_reply_channels_combo.setMaximumWidth(260)
        pform.addRow("自动回复同时运行", self.auto_reply_channels_combo)

        self.nurture_channels_combo = QComboBox()
        self.nurture_channels_combo.setMaximumWidth(260)
        pform.addRow("自动养号同时运行", self.nurture_channels_combo)
        p_lay.addLayout(pform)
        self._fill_channel_combo(
            self.auto_reply_channels_combo, 6, self._recommended_channels("auto_reply")
        )
        self._fill_channel_combo(
            self.nurture_channels_combo, 4, self._recommended_channels("nurture")
        )

        self.hardware_label = QLabel("—")
        self.hardware_label.setObjectName("mutedLabel")
        self.hardware_label.setWordWrap(True)
        p_lay.addWidget(self.hardware_label)

        ptip = QLabel(
            "每一路并行都会独立开一个无头浏览器（约 700~900MB 内存）。开太多会把内存吃满、"
            "页面加载超时，反而更慢；养号要解码视频、更吃 CPU，所以推荐值比自动回复更保守。"
            "选「自动」就按本机内存和 CPU 核数推荐。"
        )
        ptip.setObjectName("mutedLabel")
        ptip.setWordWrap(True)
        p_lay.addWidget(ptip)

        p_row = QHBoxLayout()
        p_row.setSpacing(8)
        self.recommend_parallel_btn = QPushButton("按本机重算推荐值")
        self.recommend_parallel_btn.setObjectName("secondaryButton")
        p_row.addWidget(self.recommend_parallel_btn)
        self.save_parallel_btn = QPushButton("保存")
        self.save_parallel_btn.setObjectName("primaryButton")
        p_row.addWidget(self.save_parallel_btn)
        p_row.addStretch(1)
        p_lay.addLayout(p_row)
        run_left.addWidget(parallel_card)

        self._run_ai_holder = QWidget()
        run_ai_lay = QVBoxLayout(self._run_ai_holder)
        run_ai_lay.setContentsMargins(0, 0, 0, 0)
        run_ai_lay.setSpacing(0)
        self._run_right.addWidget(self._run_ai_holder)
        self._run_right.addStretch(1)

        # AI 关键词推荐（DeepSeek）：地址/模型/提示词存数据库，API Key 用 DPAPI 加密落盘
        ai_card = QFrame()
        ai_card.setObjectName("collectionControls")
        ai_lay = QVBoxLayout(ai_card)
        ai_lay.setContentsMargins(16, 14, 16, 14)
        ai_lay.setSpacing(10)
        ai_lay.addLayout(card_head("AI 关键词推荐（DeepSeek）", "", "chart"))

        ai_form = QFormLayout()
        ai_form.setSpacing(7)
        ai_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        ai_form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
        self.ai_key_input = QLineEdit()
        self.ai_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.ai_key_input.setPlaceholderText("sk-…（留空表示不修改已保存的 Key）")
        self.ai_base_input = QLineEdit(ai_keywords.DEFAULT_BASE_URL)
        self.ai_model_input = QComboBox()
        self.ai_model_input.setEditable(True)
        self.ai_model_input.setCurrentText(ai_keywords.DEFAULT_MODEL)
        self.ai_model_input.setMinimumWidth(220)
        model_row = QHBoxLayout()
        model_row.setSpacing(8)
        model_row.addWidget(self.ai_model_input, 1)
        self.ai_fetch_models_btn = QPushButton("获取模型")
        self.ai_fetch_models_btn.setObjectName("secondaryButton")
        self.ai_fetch_models_btn.setToolTip("按当前 Key 拉取可用模型，选中后再保存")
        ai_form.addRow("API Key", self.ai_key_input)
        ai_form.addRow("接口地址", self.ai_base_input)
        ai_form.addRow("模型", model_row)
        ai_lay.addLayout(ai_form)

        ai_prompt_label = QLabel("默认提示词")
        ai_prompt_label.setObjectName("fieldLabel")
        ai_lay.addWidget(ai_prompt_label)
        self.ai_prompt_input = QPlainTextEdit()
        self.ai_prompt_input.setPlaceholderText(
            "告诉 DeepSeek 你是做什么的、客户是谁，例如：国际机票，客户是海外华人、留学生、商务出行"
        )
        self.ai_prompt_input.setFixedHeight(160)
        ai_lay.addWidget(self.ai_prompt_input)

        ai_tip = QLabel(
            "API Key 用 Windows DPAPI 加密保存在 data/ai_key.bin，不写进数据库明文；"
            "接口地址、模型和提示词存在数据库里，重启后保留。"
        )
        ai_tip.setObjectName("mutedLabel")
        ai_tip.setWordWrap(True)
        ai_lay.addWidget(ai_tip)

        ai_row = QHBoxLayout()
        ai_row.setSpacing(8)
        ai_row.addWidget(self.ai_fetch_models_btn)
        self.ai_test_btn = QPushButton("测试连接")
        self.ai_test_btn.setObjectName("secondaryButton")
        ai_row.addWidget(self.ai_test_btn)
        self.ai_save_btn = QPushButton("保存 AI 设置")
        self.ai_save_btn.setObjectName("primaryButton")
        ai_row.addWidget(self.ai_save_btn)
        self.ai_status = QLabel("")
        self.ai_status.setObjectName("mutedLabel")
        self.ai_status.setWordWrap(True)
        ai_row.addWidget(self.ai_status, 1)
        ai_lay.addLayout(ai_row)
        self.tabs.addTab(tab3, "运行")

        # AI 配置独立成一个页签，避免和运行参数混在一起
        self._ai_card = ai_card
        tab_ai = QWidget()
        ai_tab_layout = QHBoxLayout(tab_ai)
        ai_tab_layout.setContentsMargins(4, 16, 4, 4)
        ai_tab_layout.setSpacing(12)
        self._ai_tab_holder = QWidget()
        ai_holder_lay = QVBoxLayout(self._ai_tab_holder)
        ai_holder_lay.setContentsMargins(0, 0, 0, 0)
        ai_holder_lay.setSpacing(0)
        ai_tab_layout.addWidget(self._ai_tab_holder, 10)
        ai_info_card = QFrame()
        ai_info_card.setObjectName("collectionControls")
        ai_info_lay = QVBoxLayout(ai_info_card)
        ai_info_lay.setContentsMargins(16, 14, 16, 14)
        ai_info_lay.setSpacing(9)
        ai_info_lay.addLayout(card_head("配置说明", "", "box"))
        for line in (
            "AI 关键词推荐用于「视频采集」里的“推荐关键词”按钮。",
            "API Key 只保存在本地数据库，不上传。",
            "测试连接成功后会返回模型可用状态。",
        ):
            label = QLabel(line)
            label.setObjectName("mutedLabel")
            label.setWordWrap(True)
            ai_info_lay.addWidget(label)
        ai_info_lay.addStretch(1)
        ai_tab_layout.addWidget(ai_info_card, 11)
        self.tabs.addTab(tab_ai, "AI 设置")

        self.tabs.currentChanged.connect(self._sync_ai_card_tab)
        self._sync_ai_card_tab(self.tabs.currentIndex())

        # 信号
        self.global_proxy_combo.currentIndexChanged.connect(self._on_global_combo_changed)
        self.save_global_btn.clicked.connect(self._on_save_global)
        self.save_auto_btn.clicked.connect(self._on_save_auto_solve)
        self.save_mute_btn.clicked.connect(self._on_save_mute_audio)
        self.save_parallel_btn.clicked.connect(self._on_save_parallel)
        self.ai_save_btn.clicked.connect(self._on_save_ai)
        self.ai_test_btn.clicked.connect(self._on_test_ai)
        self.ai_fetch_models_btn.clicked.connect(self._on_fetch_models)
        self.recommend_parallel_btn.clicked.connect(self._apply_recommend_channels)
        self.fetch_btn.clicked.connect(self._on_fetch)
        self.add_proxy_btn.clicked.connect(self._on_add)
        self.verify_all_btn.clicked.connect(self._on_verify)
        self.assign_proxy_btn.clicked.connect(self._on_auto_assign)
        self.delete_proxy_btn.clicked.connect(self._on_delete_selected)
        self.clear_dead_btn.clicked.connect(self._on_clear_dead)
        self.parallel_check.toggled.connect(self._sync_parallel_state)
        # 未加载设置前先按「未勾选」处理，避免一开始就能改一个不生效的值
        self._sync_parallel_state()
        self._apply_action_icons()

    def _apply_action_icons(self) -> None:
        """设置页所有操作按钮按 B 补线性图标，主按钮白、次要/危险按钮取语义色。"""
        accent = theme.color("accent")
        danger = theme.color("danger")
        muted = theme.color("muted")
        for button, body, color in (
            (self.save_global_btn, _SETTINGS_ICONS["check"], "#ffffff"),
            (self.fetch_btn, _SETTINGS_ICONS["download"], "#ffffff"),
            (self.add_proxy_btn, _SETTINGS_ICONS["plus"], accent),
            (self.verify_all_btn, _SETTINGS_ICONS["shield"], accent),
            (self.assign_proxy_btn, _SETTINGS_ICONS["users"], accent),
            (self.delete_proxy_btn, _SETTINGS_ICONS["trash"], danger),
            (self.proxy_refresh_button, _SETTINGS_ICONS["refresh"], accent),
            (self.save_auto_btn, _SETTINGS_ICONS["check"], "#ffffff"),
            (self.save_mute_btn, _SETTINGS_ICONS["check"], "#ffffff"),
            (self.recommend_parallel_btn, _SETTINGS_ICONS["refresh"], accent),
            (self.save_parallel_btn, _SETTINGS_ICONS["check"], "#ffffff"),
            (self.ai_fetch_models_btn, _SETTINGS_ICONS["refresh"], accent),
            (self.ai_test_btn, _SETTINGS_ICONS["wifi"], accent),
            (self.ai_save_btn, _SETTINGS_ICONS["check"], "#ffffff"),
        ):
            button.setIconSize(QSize(14, 14))
            button.setIcon(line_icon(body, color, disabled_color=muted))

    def refresh_theme(self) -> None:
        self._apply_action_icons()
        self.settings_pill.refresh_theme()

    def _sync_ai_card_tab(self, index: int) -> None:
        """运行页右列和 AI 页共用同一张 AI 卡，切页时移动，避免复制控件。"""
        holder = self._ai_tab_holder if index == 2 else self._run_ai_holder
        old_parent = self._ai_card.parentWidget()
        if old_parent is not None and old_parent is not holder:
            old_layout = old_parent.layout()
            if old_layout is not None:
                old_layout.removeWidget(self._ai_card)
        holder.layout().addWidget(self._ai_card)

    def _sync_parallel_state(self, *_args) -> None:
        """关闭多账号并行后，两个「同时运行」下拉没有意义，直接置灰。"""
        enabled = self.parallel_check.isChecked()
        self.auto_reply_channels_combo.setEnabled(enabled)
        self.nurture_channels_combo.setEnabled(enabled)
        hint = "" if enabled else "已关闭多账号并行，通道数不生效"
        self.auto_reply_channels_combo.setToolTip(hint)
        self.nurture_channels_combo.setToolTip(hint)

    def set_database(self, database: Database) -> None:
        self._database = database
        self.load_settings()
        # 代理列表也要从库里读出来（表格 + 全局下拉 + 账号页下拉都靠它）
        self._load_proxies()
        try:
            self.settings_pill.set_text(
                "全局配置 · {} 个账号".format(len(database.list_accounts()))
            )
        except Exception:
            self.settings_pill.set_text("全局配置")

    def load_settings(self) -> None:
        if self._database is None:
            return
        enabled = self._database.get_setting("auto_solve_captcha", "1") == "1"
        self.auto_solve_check.setChecked(enabled)
        muted = self._database.get_setting("mute_browser_audio", "1") == "1"
        self.mute_audio_check.setChecked(muted)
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
        self.auto_reply_channels_combo.setCurrentIndex(
            max(0, self.auto_reply_channels_combo.findData(max(0, min(6, auto_channels))))
        )
        self.nurture_channels_combo.setCurrentIndex(
            max(0, self.nurture_channels_combo.findData(max(0, min(4, nurture_channels))))
        )
        self._sync_parallel_state()
        self.refresh_hardware_hint()

        # AI 关键词推荐配置：Key 不回显，只提示是否已保存
        try:
            ai_config = ai_keywords.load_config(self._database)
            self.ai_base_input.setText(ai_config["base_url"])
            self.ai_model_input.setCurrentText(ai_config["model"])
            self.ai_prompt_input.setPlainText(ai_config["prompt"])
            self.ai_key_input.clear()
            if ai_config["api_key"]:
                self.ai_key_input.setPlaceholderText("已保存 Key（留空不修改）")
            self.ai_status.setText("")
        except Exception:  # noqa: BLE001 - 配置读取失败不能挡住设置页
            pass

    def refresh_hardware_hint(self) -> None:
        """显示本机配置与推荐并发（读不到配置就显示「未知」，不抛异常）。"""
        try:
            self.hardware_label.setText(hardware.summary_text())
        except Exception:
            self.hardware_label.setText("本机配置读取失败，已按保守值（2 路 / 1 路）运行")

    @staticmethod
    def _recommended_channels(kind: str) -> int:
        """本机推荐的通道数；读不到配置就退回保守值。"""
        try:
            value = (
                hardware.recommend_auto_reply()
                if kind == "auto_reply"
                else hardware.recommend_nurture()
            )
            return max(1, int(value))
        except Exception:
            return 2 if kind == "auto_reply" else 1

    @staticmethod
    def _fill_channel_combo(combo: QComboBox, maximum: int, recommended: int) -> None:
        """「自动」+ 1~N 路，全部列成可点选项。"""
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("自动（推荐 {} 路）".format(recommended), 0)
        for value in range(1, maximum + 1):
            combo.addItem("{} 路".format(value), value)
        combo.blockSignals(False)

    @staticmethod
    def _select_channel(combo: QComboBox, value: int) -> None:
        index = combo.findData(int(value))
        combo.setCurrentIndex(index if index >= 0 else 0)

    def _apply_recommend_channels(self) -> None:
        """把两个通道数重置为「自动（按本机推荐）」，用户再点保存才生效。"""
        self.auto_reply_channels_combo.setCurrentIndex(0)
        self.nurture_channels_combo.setCurrentIndex(0)
        self.refresh_hardware_hint()
        show_floating_toast(self, "已填入本机推荐值，点「保存」后生效")

    def _on_save_parallel(self) -> None:
        if self._database is None:
            show_floating_toast(self, "数据库未就绪，无法保存。", "error")
            return
        enabled = self.parallel_check.isChecked()
        auto_setting = int(self.auto_reply_channels_combo.currentData() or 0)
        nurture_setting = int(self.nurture_channels_combo.currentData() or 0)
        self._database.set_setting("parallel_enabled", "1" if enabled else "0")
        self._database.set_setting("auto_reply_channels", str(auto_setting))
        self._database.set_setting("nurture_channels", str(nurture_setting))
        if not enabled:
            message = "已保存：关闭多账号并行，账号将逐个执行"
        else:
            auto_value = auto_setting or self._recommended_channels("auto_reply")
            nurture_value = nurture_setting or self._recommended_channels("nurture")
            message = "已保存：自动回复 {} 路、自动养号 {} 路并行（下次启动生效）".format(
                auto_value, nurture_value
            )
        show_floating_toast(self, message, "success")

    def _on_save_ai(self) -> None:
        if self._database is None:
            show_floating_toast(self, "数据库未就绪，无法保存。", "error")
            return
        api_key = self.ai_key_input.text().strip()
        try:
            ai_keywords.save_config(
                self._database,
                self.ai_base_input.text().strip() or ai_keywords.DEFAULT_BASE_URL,
                self.ai_model_input.currentText().strip() or ai_keywords.DEFAULT_MODEL,
                self.ai_prompt_input.toPlainText().strip() or ai_keywords.DEFAULT_PROMPT,
                api_key if api_key else None,
            )
        except ai_keywords.AIError as error:
            self.ai_status.setText(str(error))
            show_floating_toast(self, str(error), "error")
            return
        self.ai_key_input.clear()
        if ai_keywords.load_api_key():
            self.ai_key_input.setPlaceholderText("已保存 Key（留空不修改）")
        self.ai_status.setText("AI 设置已保存")
        show_floating_toast(self, "AI 设置已保存", "success")

    def _on_test_ai(self) -> None:
        if self._database is None:
            return
        api_key = self.ai_key_input.text().strip() or ai_keywords.load_api_key()
        config = {
            "api_key": api_key,
            "base_url": self.ai_base_input.text().strip() or ai_keywords.DEFAULT_BASE_URL,
            "model": self.ai_model_input.currentText().strip() or ai_keywords.DEFAULT_MODEL,
        }
        self.ai_test_btn.setEnabled(False)
        self.ai_status.setText("正在测试连接…")
        QApplication.processEvents()
        try:
            model = ai_keywords.test_connection(config)
        except ai_keywords.AIError as error:
            self.ai_status.setText(str(error))
        else:
            self.ai_status.setText("连接正常，模型：{}".format(model))
            show_floating_toast(self, "DeepSeek 连接正常", "success")
        finally:
            self.ai_test_btn.setEnabled(True)

    def _on_fetch_models(self) -> None:
        """按当前 Key 拉取可用模型，填进下拉框（第三方中转的模型名各不相同）。"""
        if self._database is None:
            return
        api_key = self.ai_key_input.text().strip() or ai_keywords.load_api_key()
        config = {
            "api_key": api_key,
            "base_url": self.ai_base_input.text().strip() or ai_keywords.DEFAULT_BASE_URL,
            "model": self.ai_model_input.currentText().strip() or ai_keywords.DEFAULT_MODEL,
        }
        self.ai_fetch_models_btn.setEnabled(False)
        self.ai_status.setText("正在获取模型列表…")
        QApplication.processEvents()
        try:
            models = ai_keywords.list_models(config)
        except ai_keywords.AIError as error:
            self.ai_status.setText(str(error))
            return
        finally:
            self.ai_fetch_models_btn.setEnabled(True)
        current = self.ai_model_input.currentText().strip()
        self.ai_model_input.blockSignals(True)
        self.ai_model_input.clear()
        self.ai_model_input.addItems(models)
        self.ai_model_input.blockSignals(False)
        target = current if current in models else models[0]
        self.ai_model_input.setCurrentText(target)
        self.ai_status.setText("共 {} 个模型，已选择 {}".format(len(models), target))
        show_floating_toast(self, "已获取 {} 个模型".format(len(models)), "success")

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
        alive = sum(1 for row in rows if str(row.get("status") or "") == "alive")
        self.proxy_note.setText("{} 个 · {} 个可用".format(len(rows), alive))
        self.proxy_table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            latency = int(row.get("latency_ms") or 0)
            address = str(row.get("address") or "")
            values = (
                address,
                str(row.get("kind") or "http").upper(),
                status_text.get(str(row.get("status") or "unknown"), "未验证"),
                "{} ms".format(latency) if latency else "—",
                _format_time_text(row.get("last_checked_at")),
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, address)
                self.proxy_table.setItem(index, column, item)
        self._sync_proxy_empty_hint()

    def _sync_proxy_empty_hint(self) -> None:
        """表格为空时把提示盖在表格可视区上；有数据就藏起来。"""
        hint = getattr(self, "proxy_empty_hint", None)
        if hint is None:
            return
        empty = self.proxy_table.rowCount() == 0
        hint.setVisible(empty)
        if empty:
            # 父控件是 viewport，所以直接用它的 rect（相对坐标）
            hint.setGeometry(self.proxy_table.viewport().rect())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        # 布局算完之前 viewport().rect() 还是旧尺寸，延到下一轮事件再摆位置
        QTimer.singleShot(0, self._sync_proxy_empty_hint)
        QTimer.singleShot(0, self._sync_proxy_columns)

    def _sync_proxy_columns(self) -> None:
        """窄窗口下收起「延迟/最后验证」，避免代理表出现横向滚动条。"""
        if not hasattr(self, "proxy_table"):
            return
        narrow = self.proxy_table.viewport().width() < 420
        for column in (3, 4):
            self.proxy_table.setColumnHidden(column, narrow)

    def _selected_proxy_addresses(self) -> List[str]:
        """取表格里选中的代理地址（按行去重，保持顺序）。"""
        model = self.proxy_table.selectionModel()
        if model is None:
            return []
        addresses: List[str] = []
        for index in model.selectedRows():
            item = self.proxy_table.item(index.row(), 0)
            if item is None:
                continue
            address = str(item.data(Qt.ItemDataRole.UserRole) or item.text() or "").strip()
            if address and address not in addresses:
                addresses.append(address)
        return addresses

    def _on_delete_selected(self) -> None:
        """删除选中的代理（原来只能清空「失效」的，好的删不掉）。"""
        if self._database is None:
            return
        addresses = self._selected_proxy_addresses()
        if not addresses:
            show_floating_toast(self, "请先在表格里选中要删除的代理。", "warning")
            return
        if not show_confirm_dialog(
            self,
            "删除代理",
            "确定删除选中的 {} 个代理吗？\n\n已绑定这些代理的账号会回到「跟随全局」。".format(
                len(addresses)
            ),
            confirm_text="删除",
            cancel_text="取消",
            danger=True,
        ):
            return
        removed = self._database.delete_proxies(addresses)
        self._load_proxies()
        show_floating_toast(self, "已删除 {} 个代理".format(removed))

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
        raw = str(text).strip()
        normalized = proxy_module.normalize(raw, self._proxy_kind())
        if not normalized:
            show_floating_toast(
                self,
                "这个地址格式不对。正确写法：1.2.3.4:8080（IP:端口）",
                "error",
            )
            return
        added = self._database.add_proxies([normalized], self._proxy_kind())
        self._load_proxies()
        if added:
            show_floating_toast(self, "已添加代理 {}".format(normalized))
        else:
            show_floating_toast(self, "这个代理已经在列表里了。", "warning")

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

    def _on_auto_assign(self) -> None:
        """把「可用」的代理轮流分配给所有启用中的账号。

        多个账号要各走不同 IP 时，一个个点下拉太费劲；这里按顺序轮流绑，
        代理比账号少就循环复用，账号比代理多也不会漏。
        """
        if self._database is None:
            return
        alive = [
            str(row.get("address") or "")
            for row in self._database.list_proxies()
            if str(row.get("status") or "") == "alive"
        ]
        if not alive:
            show_floating_toast(
                self,
                "没有「可用」的代理。先点「验证全部」，测通的才会参与分配。",
                "warning",
            )
            return
        try:
            accounts = [item for item in self._database.list_accounts() if item.enabled]
        except Exception:  # noqa: BLE001
            accounts = []
        if not accounts:
            show_floating_toast(self, "没有启用中的账号。", "warning")
            return
        if not show_confirm_dialog(
            self,
            "自动分配代理",
            "将把 {} 个可用代理轮流分配给 {} 个启用账号。\n\n"
            "账号原来单独指定的代理会被覆盖；「不使用代理」的账号也会被改成走代理。".format(
                len(alive), len(accounts)
            ),
            confirm_text="开始分配",
            cancel_text="取消",
            danger=False,
        ):
            return
        for index, account in enumerate(accounts):
            self._database.set_account_proxy(account.id, alive[index % len(alive)])
        self.accounts_proxy_assigned.emit()
        show_floating_toast(
            self,
            "已给 {} 个账号分配代理（{} 个 IP 轮流使用）".format(len(accounts), len(alive)),
        )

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
        self.global_proxy_combo.addItem("手动输入代理…", "__manual__")
        index = self.global_proxy_combo.findData(current) if current else 0
        self.global_proxy_combo.setCurrentIndex(max(0, index))
        self.global_proxy_combo.blockSignals(False)
        self.proxy_list_changed.emit(list(self._proxies))

    def _select_global_proxy(self, address: str) -> None:
        index = self.global_proxy_combo.findData(str(address or ""))
        self.global_proxy_combo.setCurrentIndex(index if index >= 0 else 0)

    def _on_global_combo_changed(self, _index: int) -> None:
        """选中「手动输入代理…」时当场填一个，不必先添加到池子再回来选。"""
        if str(self.global_proxy_combo.currentData() or "") != "__manual__":
            return
        previous = ""
        if self._database is not None:
            try:
                previous = str(self._database.global_proxy() or "")
            except Exception:  # noqa: BLE001
                previous = ""
        text, accepted = QInputDialog.getText(
            self,
            "手动输入代理",
            "填 IP:端口，也可以带账号密码（user:pass@IP:端口）：",
        )
        raw = str(text or "").strip()
        normalized = proxy_module.normalize(raw, self._proxy_kind()) if accepted and raw else ""
        if not normalized:
            if accepted and raw:
                show_floating_toast(
                    self, "这个地址格式不对。正确写法：1.2.3.4:8080（IP:端口）", "error"
                )
            # 取消或填错都退回原来的选择，不能留下一个「手动输入…」的假值。
            self._select_global_proxy(previous)
            return
        if self._database is not None:
            self._database.add_proxies([normalized], self._proxy_kind())
        self._load_proxies()
        self._select_global_proxy(normalized)
        show_floating_toast(
            self, "已添加 {}，点「保存全局设置」后生效".format(normalized)
        )

    def _on_save_global(self) -> None:
        """保存全局默认代理：写入 app_settings，浏览器开新窗口时按它生效。"""
        if self._database is None:
            return
        address = str(self.global_proxy_combo.currentData() or "")
        if address == "__manual__":
            show_floating_toast(self, "请先选一个代理，或用「手动输入代理…」添加。", "warning")
            return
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
