"""自动养号页面。

界面结构对齐参考实现的「自动养号引流」面板：账号池（每个账号一行 + 「配置」）、
开始/停止、实时计数与状态、运行日志；另外用一个「养号记录」页签读本地库里的
运行记录与逐条事件，便于事后核对「哪个号刷了多少条、点了几个赞」。

页面只发信号，浏览器动作在 :mod:`dyops.nurture_runtime`。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (
    QMenu,
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QFrame,
    QHBoxLayout, QHeaderView, QLabel, QPlainTextEdit, QPushButton, QScrollArea,
    QSlider, QSpinBox, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout,
    QWidget,
)

from .models import AccountRecord, SessionStatus
from .nurture_store import (
    NURTURE_EVENT_KINDS,
    NURTURE_MODE_KEYWORD,
    NURTURE_MODE_LABELS,
    NURTURE_MODE_RECOMMEND,
    normalize_nurture_config,
    parse_nurture_keywords,
)
from .ui_common import AccountPickerDialog, CollectionLogPanel, FlowLayout, show_floating_toast


EVENT_COLUMNS = ("序号", "时间", "账号", "类型", "内容", "详情")
RUN_COLUMNS = ("序号", "开始时间", "账号", "模式", "状态", "视频", "点赞", "收藏", "评论", "主页", "原因")





def _install_context_menu(table, handler) -> None:
    """给表格挂右键菜单。"""
    table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    table.customContextMenuRequested.connect(handler)


def _selected_keys(table, column: int = 0):
    """取选中行第 column 列上挂的标识（存在 UserRole 里）。"""
    keys = []
    model = table.selectionModel()
    for index in (model.selectedRows() if model else []):
        item = table.item(index.row(), column)
        if item is None:
            continue
        value = item.data(Qt.ItemDataRole.UserRole)
        if value is not None:
            keys.append(value)
    return keys

class NurtureConfigDialog(QDialog):
    """单账号养号配置。默认值取参考实现「养号配置」弹窗。"""

    def __init__(self, account_name: str, config: Dict[str, object], parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("养号配置 · {}".format(account_name))
        self.setMinimumWidth(540)
        config = normalize_nurture_config(config)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        title = QLabel("养号配置")
        title.setObjectName("dialogTitle")
        root.addWidget(title)
        hint = QLabel("当前配置账号：{}".format(account_name))
        hint.setObjectName("mutedLabel")
        root.addWidget(hint)

        mode_row = QHBoxLayout()
        mode_row.setSpacing(8)
        mode_row.addWidget(_field_label("养号模式"))
        self.mode_combo = QComboBox()
        self.mode_combo.addItem(NURTURE_MODE_LABELS[NURTURE_MODE_RECOMMEND], NURTURE_MODE_RECOMMEND)
        self.mode_combo.addItem(NURTURE_MODE_LABELS[NURTURE_MODE_KEYWORD], NURTURE_MODE_KEYWORD)
        index = max(0, self.mode_combo.findData(str(config["mode"])))
        self.mode_combo.setCurrentIndex(index)
        self.mode_combo.currentIndexChanged.connect(self._sync_mode_ui)
        mode_row.addWidget(self.mode_combo)
        mode_row.addStretch(1)
        root.addLayout(mode_row)

        self.keywords_input = QPlainTextEdit()
        self.keywords_input.setFixedHeight(72)
        self.keywords_input.setPlaceholderText("刷视频关键词，一行一个，例如：\n宠物\n美食\n旅行")
        self.keywords_input.setPlainText(str(config["keywords"] or ""))
        self.keywords_field = _field("关键词（关键词模式必填，一行一个）", self.keywords_input)
        root.addWidget(self.keywords_field)

        grid = QHBoxLayout()
        grid.setSpacing(10)
        self.reseed_spin = QSpinBox()
        self.reseed_spin.setRange(1, 50)
        self.reseed_spin.setValue(int(config["reseed_every"]))
        grid.addWidget(_field("每刷几条重新取内容源（条）", self.reseed_spin))

        self.rest_every_spin = QSpinBox()
        self.rest_every_spin.setRange(0, 999)
        self.rest_every_spin.setValue(int(config["rest_every"]))
        grid.addWidget(_field("刷多少条后休息（条，0=不休息）", self.rest_every_spin))
        root.addLayout(grid)

        rest_row = QHBoxLayout()
        rest_row.setSpacing(8)
        self.rest_min_spin = QSpinBox()
        self.rest_min_spin.setRange(1, 600)
        self.rest_min_spin.setValue(int(config["rest_minutes_min"]))
        self.rest_max_spin = QSpinBox()
        self.rest_max_spin.setRange(1, 600)
        self.rest_max_spin.setValue(int(config["rest_minutes_max"]))
        rest_row.addWidget(_field("休息时长下限（分钟）", self.rest_min_spin))
        rest_row.addWidget(_field("休息时长上限（分钟）", self.rest_max_spin))
        root.addLayout(rest_row)

        watch_row = QHBoxLayout()
        watch_row.setSpacing(8)
        self.watch_min_spin = QSpinBox()
        self.watch_min_spin.setRange(1, 300)
        self.watch_min_spin.setValue(int(config["watch_seconds_min"]))
        self.watch_max_spin = QSpinBox()
        self.watch_max_spin.setRange(1, 300)
        self.watch_max_spin.setValue(int(config["watch_seconds_max"]))
        self.video_limit_spin = QSpinBox()
        self.video_limit_spin.setRange(0, 9999)
        self.video_limit_spin.setValue(int(config["video_limit"]))
        watch_row.addWidget(_field("观看时长下限（秒）", self.watch_min_spin))
        watch_row.addWidget(_field("观看时长上限（秒）", self.watch_max_spin))
        watch_row.addWidget(_field("刷视频数量（条，0=无限）", self.video_limit_spin))
        root.addLayout(watch_row)

        quota_row = QHBoxLayout()
        quota_row.setSpacing(8)
        self.quota_max_spin = QSpinBox()
        self.quota_max_spin.setRange(0, 99)
        self.quota_max_spin.setSpecialValueText("不限")
        self.quota_max_spin.setValue(int(config["account_window_max"]))
        self.quota_max_spin.setFixedWidth(88)
        self.quota_max_spin.setToolTip(
            "同一账号在该时间窗口内最多启动几次养号；按启动次数计，跨任务累计，"
            "重启软件也不清零。超限的账号本轮直接跳过（不排队）。0 为不限"
        )
        self.quota_window_spin = QSpinBox()
        self.quota_window_spin.setRange(1, 1440)
        self.quota_window_spin.setValue(int(config["account_window_minutes"]))
        self.quota_window_spin.setFixedWidth(96)
        quota_row.addWidget(_field("每账号频率上限（次，0=不限）", self.quota_max_spin))
        quota_row.addWidget(_field("时间窗口（分钟）", self.quota_window_spin))
        quota_row.addStretch(1)
        root.addLayout(quota_row)

        root.addWidget(_section_label("互动概率与次数"))
        chance_grid = QHBoxLayout()
        chance_grid.setSpacing(10)
        self.comment_chance, comment_row = _chance_row("打开评论区", int(config["comment_chance"]))
        self.like_chance, like_row = _chance_row("点赞", int(config["like_chance"]))
        chance_grid.addWidget(comment_row)
        chance_grid.addWidget(like_row)
        root.addLayout(chance_grid)

        chance_grid2 = QHBoxLayout()
        chance_grid2.setSpacing(10)
        self.collect_chance, collect_row = _chance_row("收藏", int(config["collect_chance"]))
        self.profile_chance, profile_row = _chance_row("进主页", int(config["profile_chance"]))
        chance_grid2.addWidget(collect_row)
        chance_grid2.addWidget(profile_row)
        root.addLayout(chance_grid2)


        scroll_row = QHBoxLayout()
        scroll_row.setSpacing(8)
        self.comment_scroll_min = QSpinBox(); self.comment_scroll_min.setRange(0, 20)
        self.comment_scroll_min.setValue(int(config["comment_scroll_min"]))
        self.comment_scroll_max = QSpinBox(); self.comment_scroll_max.setRange(0, 20)
        self.comment_scroll_max.setValue(int(config["comment_scroll_max"]))
        scroll_row.addWidget(_field("评论区滑动下限", self.comment_scroll_min))
        scroll_row.addWidget(_field("评论区滑动上限", self.comment_scroll_max))
        root.addLayout(scroll_row)

        profile_row_layout = QHBoxLayout()
        profile_row_layout.setSpacing(8)
        self.profile_scroll_min = QSpinBox(); self.profile_scroll_min.setRange(0, 20)
        self.profile_scroll_min.setValue(int(config["profile_scroll_min"]))
        self.profile_scroll_max = QSpinBox(); self.profile_scroll_max.setRange(0, 20)
        self.profile_scroll_max.setValue(int(config["profile_scroll_max"]))
        self.profile_stay_min = QSpinBox(); self.profile_stay_min.setRange(1, 60)
        self.profile_stay_min.setValue(int(config["profile_stay_min"]))
        self.profile_stay_max = QSpinBox(); self.profile_stay_max.setRange(1, 120)
        self.profile_stay_max.setValue(int(config["profile_stay_max"]))
        profile_row_layout.addWidget(_field("主页滑动下限", self.profile_scroll_min))
        profile_row_layout.addWidget(_field("主页滑动上限", self.profile_scroll_max))
        profile_row_layout.addWidget(_field("主页停留下限（秒）", self.profile_stay_min))
        profile_row_layout.addWidget(_field("主页停留上限（秒）", self.profile_stay_max))
        root.addLayout(profile_row_layout)

        footer = QHBoxLayout()
        reset = QPushButton("恢复默认值")
        reset.setObjectName("secondaryButton")
        reset.clicked.connect(self._reset_defaults)
        footer.addWidget(reset)
        footer.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setObjectName("secondaryButton")
        cancel.clicked.connect(self.reject)
        save = QPushButton("保存")
        save.setObjectName("primaryButton")
        save.clicked.connect(self.accept)
        footer.addWidget(cancel)
        footer.addWidget(save)
        root.addLayout(footer)
        self._sync_mode_ui()

    def _sync_mode_ui(self, *_args) -> None:
        is_keyword = self.mode_combo.currentData() == NURTURE_MODE_KEYWORD
        self.keywords_field.setVisible(is_keyword)

    def _reset_defaults(self) -> None:
        config = normalize_nurture_config(None)
        self.mode_combo.setCurrentIndex(max(0, self.mode_combo.findData(config["mode"])))
        self.keywords_input.setPlainText(str(config["keywords"] or ""))
        self.reseed_spin.setValue(int(config["reseed_every"]))
        self.rest_every_spin.setValue(int(config["rest_every"]))
        self.rest_min_spin.setValue(int(config["rest_minutes_min"]))
        self.rest_max_spin.setValue(int(config["rest_minutes_max"]))
        self.watch_min_spin.setValue(int(config["watch_seconds_min"]))
        self.watch_max_spin.setValue(int(config["watch_seconds_max"]))
        self.video_limit_spin.setValue(int(config["video_limit"]))
        self.quota_max_spin.setValue(int(config["account_window_max"]))
        self.quota_window_spin.setValue(int(config["account_window_minutes"]))
        self.comment_chance.setValue(int(config["comment_chance"]))
        self.like_chance.setValue(int(config["like_chance"]))
        self.collect_chance.setValue(int(config["collect_chance"]))
        self.profile_chance.setValue(int(config["profile_chance"]))
        self.comment_scroll_min.setValue(int(config["comment_scroll_min"]))
        self.comment_scroll_max.setValue(int(config["comment_scroll_max"]))
        self.profile_scroll_min.setValue(int(config["profile_scroll_min"]))
        self.profile_scroll_max.setValue(int(config["profile_scroll_max"]))
        self.profile_stay_min.setValue(int(config["profile_stay_min"]))
        self.profile_stay_max.setValue(int(config["profile_stay_max"]))

    def values(self) -> Dict[str, object]:
        return normalize_nurture_config(
            {
                "mode": self.mode_combo.currentData(),
                "keywords": self.keywords_input.toPlainText(),
                "reseed_every": self.reseed_spin.value(),
                "rest_every": self.rest_every_spin.value(),
                "rest_minutes_min": self.rest_min_spin.value(),
                "rest_minutes_max": self.rest_max_spin.value(),
                "watch_seconds_min": self.watch_min_spin.value(),
                "watch_seconds_max": self.watch_max_spin.value(),
                "video_limit": self.video_limit_spin.value(),
                "account_window_max": self.quota_max_spin.value(),
                "account_window_minutes": self.quota_window_spin.value(),
                "comment_chance": self.comment_chance.value(),
                "like_chance": self.like_chance.value(),
                "collect_chance": self.collect_chance.value(),
                "profile_chance": self.profile_chance.value(),
                "comment_scroll_min": self.comment_scroll_min.value(),
                "comment_scroll_max": self.comment_scroll_max.value(),
                "profile_scroll_min": self.profile_scroll_min.value(),
                "profile_scroll_max": self.profile_scroll_max.value(),
                "profile_stay_min": self.profile_stay_min.value(),
                "profile_stay_max": self.profile_stay_max.value(),
            }
        )


class NurturePage(QWidget):
    start_requested = Signal(object)
    stop_requested = Signal()
    pause_requested = Signal()
    refresh_requested = Signal()

    # 底部运行日志卡（长卡片）的固定高度；窗口低于 700px 时用紧凑值。
    LOG_CARD_HEIGHT = 188
    LOG_CARD_HEIGHT_COMPACT = 156

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.database = None
        self._accounts: List[AccountRecord] = []
        self._configs: Dict[str, Dict[str, object]] = {}
        self._row_boxes: Dict[str, QCheckBox] = {}
        self._counter_text = "已刷 0 条"
        self._busy = False
        self._running = False

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 14, 20, 18)
        root.setSpacing(10)

        controls = QFrame()
        controls.setObjectName("collectionControls")
        form = QVBoxLayout(controls)
        form.setContentsMargins(16, 12, 16, 12)
        form.setSpacing(9)

        heading = QHBoxLayout()
        heading.setSpacing(12)
        self.status_label = QLabel("未运行")
        self.status_label.setObjectName("statusBand")
        heading.addWidget(self.status_label)
        self.counter_label = QLabel(self._counter_text)
        self.counter_label.setObjectName("mutedLabel")
        heading.addWidget(self.counter_label)
        self.today_label = QLabel("今日：0 个账号 / 0 条视频")
        self.today_label.setObjectName("mutedLabel")
        heading.addWidget(self.today_label)
        heading.addStretch(1)
        # 账号工具按钮放在标题行，账号区独占整行，保证左右边缘对齐
        self.select_all_button = QPushButton("全选")
        self.select_all_button.clicked.connect(lambda: self._set_all_checked(True))
        self.clear_button = QPushButton("清空")
        self.clear_button.clicked.connect(lambda: self._set_all_checked(False))
        self.refresh_button = QPushButton("刷新")
        self.refresh_button.clicked.connect(self._request_refresh)
        for button in (self.select_all_button, self.clear_button, self.refresh_button):
            button.setObjectName("chipButton")
            button.setFixedSize(52, 30)
            heading.addWidget(button)
        heading.addSpacing(6)
        self.start_button = QPushButton("开始养号")
        self.start_button.setObjectName("primaryButton")
        self.start_button.clicked.connect(self._request_start)
        self.pause_button = QPushButton("暂停")
        self.pause_button.setObjectName("secondaryButton")
        self.pause_button.setEnabled(False)
        self.pause_button.clicked.connect(self.pause_requested)
        self.stop_button = QPushButton("停止")
        self.stop_button.setObjectName("secondaryButton")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self.stop_requested)
        heading.addWidget(self.pause_button)
        heading.addWidget(self.start_button)
        heading.addWidget(self.stop_button)
        form.addLayout(heading)

        # 账号区：默认按钮 + 已选账号标签；未选的收进「选择账号」弹窗
        account_row = QHBoxLayout()
        account_row.setSpacing(8)
        self.account_area = QScrollArea()
        self.account_area.setWidgetResizable(True)
        self.account_area.setFixedHeight(46)
        self.account_area.setObjectName("embeddedPanel")
        self.account_area.setToolTip("这里只显示已选账号；标签上的 × 可取消，右侧「选择账号」可增删。")
        self.account_host = QWidget()
        self.account_layout = FlowLayout(self.account_host, margin=6, spacing=6)
        self.account_area.setWidget(self.account_host)
        account_row.addWidget(self.account_area, 1)
        self.picker_button = QPushButton("选择账号")
        self.picker_button.setObjectName("secondaryButton")
        self.picker_button.setFixedSize(104, 30)
        self.picker_button.setToolTip("勾选要养号的账号")
        self.picker_button.clicked.connect(self._open_account_picker)
        account_row.addWidget(self.picker_button, 0, Qt.AlignmentFlag.AlignVCenter)
        form.addLayout(account_row)
        self._checked_ids: set = set()

        action_row = QHBoxLayout()
        action_row.addStretch(1)
        self.operation_status = QLabel("")
        self.operation_status.setObjectName("mutedLabel")
        self.operation_status.setVisible(False)
        action_row.addWidget(self.operation_status)
        form.addLayout(action_row)
        root.addWidget(controls)

        self.tabs = QTabWidget()
        runs_tab = QWidget()
        runs_layout = QVBoxLayout(runs_tab)
        runs_layout.setContentsMargins(0, 0, 0, 0)
        self.run_table = QTableWidget(0, len(RUN_COLUMNS))
        self.run_table.setObjectName("denseResultTable")
        self.run_table.setHorizontalHeaderLabels(list(RUN_COLUMNS))
        _configure_table(self.run_table, (56, 150, 130, 100, 80, 60, 60, 60, 60, 60, 220))
        runs_layout.addWidget(self.run_table)
        self.tabs.addTab(runs_tab, "养号记录")

        # 「逐条事件」不再作为页签展示：底部「运行日志」已经实时播报同样的进度
        # （观看第 N 条、点赞、看评论…），再单开一张表纯属重复、还把界面撑得很满。
        # 事件数据仍然逐条落库（nurture_events），排查时直接查库即可，不占界面。
        self.event_table = QTableWidget(0, len(EVENT_COLUMNS))
        self.event_table.setObjectName("denseResultTable")
        self.event_table.setHorizontalHeaderLabels(list(EVENT_COLUMNS))
        _configure_table(self.event_table, (56, 150, 130, 80, 320, 300))
        self.event_table.setVisible(False)
        # 两个表格都建好之后再挂右键菜单
        _install_context_menu(self.run_table, self._run_table_menu)
        _install_context_menu(self.event_table, self._event_table_menu)
        root.addWidget(self.tabs, 1)

        # 运行日志固定在底部，长卡片形态（与「私信任务」页的任务日志一致）。
        self.log_panel = CollectionLogPanel(self, draggable=False)
        self.log_panel.title_label.setText("运行日志")
        self.log_panel.setFixedHeight(self.LOG_CARD_HEIGHT)
        self.log_panel.show()
        root.addWidget(self.log_panel, 0)
        self._apply_log_card_height(self.LOG_CARD_HEIGHT)

    # ------------------------------------------------------------------ 外部

    def set_database(self, database) -> None:
        self.database = database
        self.refresh_records()

    def set_accounts(self, accounts: List[AccountRecord]) -> None:
        self._accounts = list(accounts)
        if self.database is not None:
            self._configs = self.database.list_nurture_configs()
        self._checked_ids = {
            account.id for account in self._accounts
            if account.enabled and int((self._configs.get(account.id) or {}).get("checked") or 0)
        }
        self._rebuild_account_rows()

    def checked_account_ids(self) -> List[str]:
        order = {account.id: index for index, account in enumerate(self._accounts)}
        return sorted((aid for aid in self._checked_ids if aid in order), key=lambda aid: order[aid])

    def start_payload(self) -> Dict[str, object]:
        return {"account_ids": self.checked_account_ids()}

    def set_busy(self, busy: bool, message: str = "") -> None:
        self._busy = busy
        self._running = busy
        self.start_button.setEnabled(not busy)
        # 按钮自身要能看出「在跑」：文字变化 + 禁用，避免点了没反应的感觉
        self.start_button.setText("养号中…" if busy else "开始养号")
        self.pause_button.setEnabled(busy)
        self.pause_button.setText("暂停")
        self.stop_button.setEnabled(busy)
        self.stop_button.setText("停止")
        self.refresh_button.setEnabled(not busy)
        # 运行中锁住账号与配置入口：改了也只对下一轮生效，用户会以为没保存上。
        for button in (self.picker_button, self.select_all_button, self.clear_button):
            button.setEnabled(not busy)
        self.account_area.setEnabled(not busy)
        self.picker_button.setToolTip(
            "养号运行中，账号与配置已锁定；停止后可修改" if busy else "勾选要养号的账号"
        )
        self.status_label.setText("运行中" if busy else "未运行")
        if message:
            self.operation_status.setText(message)
            self.operation_status.setVisible(True)
        if busy:
            self.begin_collection_logs(message or "养号已启动")

    def append_collection_log(self, message: str) -> None:
        self.log_panel.append(message)
        self._update_counter(message)
        if not self.log_panel.isVisible():
            self.log_panel.show()

    def begin_collection_logs(self, message: str = "") -> None:
        self.log_panel.clear()
        if message:
            self.log_panel.append(message)

    def mark_stopping(self) -> None:
        """点「停止」后到真正停下之间的中间态，给用户明确反馈。"""
        self.start_button.setEnabled(False)
        self.start_button.setText("正在停止…")
        self.pause_button.setEnabled(False)
        self.stop_button.setEnabled(False)
        self.stop_button.setText("停止中…")
        self.status_label.setText("停止中")

    def pause_toggle_label(self, paused: bool) -> None:
        """暂停/继续按钮的文案与状态：暂停后按钮变成「继续」。"""
        self.pause_button.setText("继续" if paused else "暂停")
        self.status_label.setText("已暂停" if paused else "运行中")

    def show_log(self) -> None:
        self.log_panel.show()

    def _toggle_log(self) -> None:  # 兼容旧调用：日志常驻，不再隐藏
        self.log_panel.show()

    def apply_run_result(self, result: object) -> None:
        data = result if isinstance(result, dict) else {}
        skipped = int(data.get("skipped") or 0)
        self.append_collection_log(
            "养号结束：{} 个账号，共刷 {} 条，点赞 {}{}。".format(
                data.get("accounts", 0), data.get("videos", 0), data.get("likes", 0),
                "，{} 个账号因频率上限跳过".format(skipped) if skipped else "",
            )
        )
        self.set_busy(False)
        self.status_label.setText("已停止")
        self.refresh_records()

    def refresh_records(self) -> None:
        if self.database is None:
            return
        runs = self.database.list_nurture_runs(limit=200)
        self.run_table.setRowCount(len(runs))
        for index, row in enumerate(runs):
            values = (
                str(index + 1),
                _format_time(row.get("started_at")),
                str(row.get("account_name") or ""),
                NURTURE_MODE_LABELS.get(str(row.get("mode") or ""), str(row.get("mode") or "")),
                _run_state_label(str(row.get("state") or "")),
                str(row.get("videos_watched") or 0),
                str(row.get("likes") or 0),
                str(row.get("collects") or 0),
                str(row.get("comments_opened") or 0),
                str(row.get("profiles_visited") or 0),
                str(row.get("reason") or ""),
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                if column == 1:
                    item.setData(Qt.ItemDataRole.UserRole, row.get("id"))
                self.run_table.setItem(index, column, item)

        try:
            totals = self.database.nurture_today_totals()
            self.today_label.setText(
                "今日：{} 个账号 / {} 条视频 / {} 次点赞".format(
                    totals.get("accounts", 0), totals.get("videos", 0), totals.get("likes", 0),
                )
            )
        except Exception:
            pass

        # 「逐条事件」表格已不对用户展示（底部运行日志覆盖同样信息），
        # 隐藏时不再往里灌数据，省掉每次刷新 500 行的无谓开销。
        if self.event_table.isVisible():
            events = self.database.list_nurture_events(limit=500)
            self.event_table.setRowCount(len(events))
            for index, row in enumerate(events):
                values = (
                    str(index + 1),
                    _format_time(row.get("created_at")),
                    str(row.get("account_name") or ""),
                    NURTURE_EVENT_KINDS.get(str(row.get("kind") or ""), str(row.get("kind") or "")),
                    str(row.get("message") or ""),
                    str(row.get("detail") or ""),
                )
                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    item.setToolTip(value)
                    if column == 1:
                        item.setData(Qt.ItemDataRole.UserRole, row.get("id"))
                    self.event_table.setItem(index, column, item)

    def _run_table_menu(self, position) -> None:
        if self.database is None:
            return
        menu = QMenu(self)
        delete_action = menu.addAction("删除选中记录")
        menu.addSeparator()
        clear_action = menu.addAction("清空全部养号记录")
        model = self.run_table.selectionModel()
        delete_action.setEnabled(bool(model.selectedRows()) if model else False)
        chosen = menu.exec(self.run_table.viewport().mapToGlobal(position))
        if chosen is delete_action:
            removed = self.database.delete_nurture_runs(_selected_keys(self.run_table, 1))
            self.append_collection_log("已删除 {} 条养号记录".format(removed))
            self.refresh_records()
        elif chosen is clear_action:
            removed = self.database.clear_nurture_runs()
            self.append_collection_log("已清空养号记录（{} 条）".format(removed))
            self.refresh_records()

    def _event_table_menu(self, position) -> None:
        if self.database is None:
            return
        menu = QMenu(self)
        delete_action = menu.addAction("删除选中事件")
        menu.addSeparator()
        clear_action = menu.addAction("清空全部逐条事件")
        model = self.event_table.selectionModel()
        delete_action.setEnabled(bool(model.selectedRows()) if model else False)
        chosen = menu.exec(self.event_table.viewport().mapToGlobal(position))
        if chosen is delete_action:
            removed = self.database.delete_nurture_events(_selected_keys(self.event_table, 1))
            self.append_collection_log("已删除 {} 条事件".format(removed))
            self.refresh_records()
        elif chosen is clear_action:
            removed = self.database.clear_nurture_events()
            self.append_collection_log("已清空逐条事件（{} 条）".format(removed))
            self.refresh_records()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        # 窗口压扁时收一点日志卡高度，别把上方表格挤没。
        wanted = (
            self.LOG_CARD_HEIGHT_COMPACT if self.height() < 700 else self.LOG_CARD_HEIGHT
        )
        if self.log_panel.height() != wanted:
            self._apply_log_card_height(wanted)

    def _apply_log_card_height(self, height: int) -> None:
        self.log_panel.setMinimumHeight(height)
        self.log_panel.setMaximumHeight(height)

    # ------------------------------------------------------------------ 内部

    def _update_counter(self, message: str) -> None:
        marker = "观看第 "
        if marker in message:
            tail = message.split(marker, 1)[1]
            number = tail.split(" ", 1)[0]
            if number.isdigit():
                self._counter_text = "本条账号已刷 {} 条".format(number)
                self.counter_label.setText(self._counter_text)

    def _request_refresh(self) -> None:
        """刷新并给可见反馈（原来点完没有任何提示）。"""
        self.refresh_requested.emit()
        show_floating_toast(self, "已刷新账号与养号记录", "success")

    def _request_start(self) -> None:
        if not self.checked_account_ids():
            show_floating_toast(self, "请先勾选至少一个养号账号", "error")
            return
        self.start_requested.emit(self.start_payload())

    def _rebuild_account_rows(self) -> None:
        while self.account_layout.count():
            item = self.account_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

        usable = [account for account in self._accounts if account.enabled]
        if not usable:
            self.account_layout.addWidget(_muted("暂无可用账号，请先在「账号管理」登录并启用"))
            return

        self.picker_button.setText(
            "选择账号 {}/{}".format(len(self._checked_ids), len(usable))
        )

        by_id = {account.id: account for account in usable}
        for account_id in self.checked_account_ids():
            account = by_id.get(account_id)
            if account is None:
                continue
            self.account_layout.addWidget(self._account_tag(account))

    def _account_tag(self, account) -> QWidget:
        name = account.nickname or account.display_name or account.id
        tag = QFrame()
        tag.setObjectName("accountTag")
        tag.setFixedHeight(26)
        layout = QHBoxLayout(tag)
        layout.setContentsMargins(8, 0, 2, 0)
        layout.setSpacing(2)
        label = QLabel(name)
        label.setObjectName("accountTagLabel")
        label.setToolTip(name)
        layout.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)
        remove = QPushButton("×")
        remove.setObjectName("tagClose")
        remove.setFixedSize(16, 16)
        remove.setToolTip("取消选择")
        remove.clicked.connect(lambda _checked=False, a=account: self._toggle_account(a.id, False))
        layout.addWidget(remove, 0, Qt.AlignmentFlag.AlignVCenter)
        return tag

    def _toggle_account(self, account_id: str, checked: bool) -> None:
        if checked:
            self._checked_ids.add(account_id)
        else:
            self._checked_ids.discard(account_id)
        self._persist_checked()
        self._rebuild_account_rows()

    def _open_account_picker(self) -> None:
        if self._busy:
            show_floating_toast(self, "养号运行中不能改账号或配置，请先停止", "warning")
            return
        usable = [account for account in self._accounts if account.enabled]
        dialog = AccountPickerDialog(
            "选择要养号的账号",
            usable,
            self._checked_ids,
            config_summary=lambda account: _summary_text(self._configs.get(account.id) or {}),
            on_config=self._open_config,
            parent=self,
        )
        dialog.exec()
        self._checked_ids = set(dialog.checked_ids())
        self._persist_checked()
        self._rebuild_account_rows()

    def _set_all_checked(self, checked: bool) -> None:
        usable = [account.id for account in self._accounts if account.enabled]
        self._checked_ids = set(usable) if checked else set()
        self._persist_checked()
        self._rebuild_account_rows()

    def _persist_checked(self) -> None:
        if self.database is None:
            return
        checked = list(self._checked_ids)
        unchecked = [
            account.id for account in self._accounts
            if account.enabled and account.id not in self._checked_ids
        ]
        try:
            self.database.set_nurture_checked(checked, True)
            self.database.set_nurture_checked(unchecked, False)
        except Exception:
            pass
        for account_id in list(self._checked_ids) + unchecked:
            config = dict(self._configs.get(account_id) or {})
            config["checked"] = 1 if account_id in self._checked_ids else 0
            self._configs[account_id] = config

    def _open_config(self, account: AccountRecord) -> None:
        if self.database is None:
            return
        if self._busy:
            show_floating_toast(self, "养号运行中不能改配置，请先停止", "warning")
            return
        config = self.database.get_nurture_config(account.id)
        dialog = NurtureConfigDialog(account.nickname or account.id, config, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        saved = self.database.save_nurture_config(account.id, dialog.values())
        self._configs[account.id] = saved
        self._rebuild_account_rows()
        show_floating_toast(self, "已保存「{}」的养号配置".format(account.nickname or account.id))

    def _start_single(self, account: AccountRecord) -> None:
        self._checked_ids = {account.id}
        self._persist_checked()
        self._rebuild_account_rows()
        self.start_requested.emit({"account_ids": [account.id]})


def _summary_text(config: Dict[str, object]) -> str:
    if not config:
        return "未配置 · 默认推荐页养号"
    mode = NURTURE_MODE_LABELS.get(str(config.get("mode") or ""), "推荐页养号")
    parts = [mode]
    if str(config.get("mode")) == NURTURE_MODE_KEYWORD:
        keywords = parse_nurture_keywords(config.get("keywords"))
        parts.append("关键词 {}".format("/".join(keywords[:3]) or "未填写"))
    parts.append("看 {}-{}s".format(config.get("watch_seconds_min"), config.get("watch_seconds_max")))
    parts.append("赞 {:.0f}%".format(float(config.get("like_chance") or 0)))
    limit = int(config.get("video_limit") or 0)
    parts.append("数量 {}".format(limit if limit else "不限"))
    window_max = int(config.get("account_window_max") or 0)
    if window_max:
        parts.append("频率 {}/{}min".format(window_max, int(config.get("account_window_minutes") or 60)))
    return " · ".join(parts)


def _run_state_label(state: str) -> str:
    return {
        "running": "运行中",
        "completed": "已完成",
        "stopped": "已停止",
        "failed": "失败",
    }.get(state, state or "—")


def _configure_table(table: QTableWidget, widths) -> None:
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.verticalHeader().setVisible(False)
    table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    header = table.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    for column, width in enumerate(widths):
        table.setColumnWidth(column, width)
    table.verticalHeader().setDefaultSectionSize(30)


def _field(label_text: str, widget: QWidget) -> QWidget:
    holder = QWidget()
    layout = QVBoxLayout(holder)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(3)
    label = QLabel(label_text)
    label.setObjectName("fieldLabel")
    layout.addWidget(label)
    layout.addWidget(widget)
    return holder


def _field_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("fieldLabel")
    return label


def _section_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("compactSectionTitle")
    return label


def _muted(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("mutedLabel")
    return label


def _chance_row(title: str, value: int):
    """概率控件：滑块 + 百分比标签，返回 (slider, 容器)。"""
    holder = QWidget()
    layout = QVBoxLayout(holder)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(3)
    head = QHBoxLayout()
    head.setSpacing(6)
    label = QLabel(title)
    label.setObjectName("fieldLabel")
    value_label = QLabel("{}%".format(value))
    value_label.setObjectName("mutedLabel")
    head.addWidget(label)
    head.addStretch(1)
    head.addWidget(value_label)
    layout.addLayout(head)
    slider = QSlider(Qt.Orientation.Horizontal)
    slider.setRange(0, 100)
    slider.setValue(value)
    slider.valueChanged.connect(lambda v, lb=value_label: lb.setText("{}%".format(v)))
    layout.addWidget(slider)
    return slider, holder


def _format_time(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return "—"
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone().strftime("%Y-%m-%d %H:%M:%S")
