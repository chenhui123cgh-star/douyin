from __future__ import annotations

from datetime import datetime, timezone

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import theme


def _today_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class _StatCard(QFrame):
    """概览页数据卡：细边框，靠留白与配色形成层次。"""

    def __init__(self, label: str, accent: str):
        super().__init__()
        self.setObjectName("statCard")
        self._accent = accent
        self._apply_style()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(6)

        self.value = QLabel("0")
        self.value.setObjectName("statValue")
        self.value.setStyleSheet(
            "font-size:28px;font-weight:700;color:%s;background:transparent;border:none;" % accent
        )
        lay.addWidget(self.value)

        self.label = QLabel(label)
        self.label.setObjectName("statLabel")
        self.label.setStyleSheet(
            "font-size:12px;color:%s;background:transparent;border:none;" % theme.color("muted")
        )
        lay.addWidget(self.label)

    def _apply_style(self):
        self.setStyleSheet(
            "QFrame#statCard{background:%s;border:1px solid %s;border-radius:12px;}" %
            (theme.color("card"), theme.color("card_border"))
        )

    def refresh_theme(self):
        self._apply_style()
        self.label.setStyleSheet(
            "font-size:12px;color:%s;background:transparent;border:none;" % theme.color("muted")
        )


class _AccountPill(QFrame):
    """账号状态胶囊。"""

    def __init__(self, label: str, accent: str):
        super().__init__()
        self.setObjectName("accountPill")
        self._accent = accent
        self._apply_style()

        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(8)

        self.value = QLabel("0")
        self.value.setStyleSheet(
            "font-size:18px;font-weight:700;color:%s;background:transparent;border:none;" % accent
        )
        lay.addWidget(self.value)

        self.caption = QLabel(label)
        self.caption.setStyleSheet(
            "font-size:12px;color:%s;background:transparent;border:none;" % theme.color("muted")
        )
        lay.addWidget(self.caption)
        lay.addStretch(1)

    def _apply_style(self):
        self.setStyleSheet(
            "QFrame#accountPill{background:%s;border:1px solid %s;border-radius:10px;}" %
            (theme.color("card"), theme.color("card_border"))
        )

    def refresh_theme(self):
        self._apply_style()
        self.value.setStyleSheet(
            "font-size:18px;font-weight:700;color:%s;background:transparent;border:none;" % self._accent
        )
        self.caption.setStyleSheet(
            "font-size:12px;color:%s;background:transparent;border:none;" % theme.color("muted")
        )


class _QuickEntry(QPushButton):
    """快捷入口按钮。"""

    def __init__(self, text: str, hint: str):
        super().__init__(text)
        self.setObjectName("quickEntry")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(hint)
        self._apply_style()

    def _apply_style(self):
        self.setStyleSheet(
            "QPushButton#quickEntry{background:%s;color:%s;border:1px solid %s;"
            "border-radius:10px;min-height:52px;padding:0 16px;text-align:left;"
            "font-size:13px;font-weight:600;}" %
            (theme.color("card"), theme.color("text"), theme.color("card_border"))
            + "QPushButton#quickEntry:hover{background:%s;border-color:%s;}" %
            (theme.color("accent_soft"), theme.color("accent"))
            + "QPushButton#quickEntry:pressed{background:%s;}" % theme.color("hover")
        )

    def refresh_theme(self):
        self._apply_style()


class OverviewPage(QWidget):
    navigate_requested = Signal(int)

    def __init__(self, database=None, parent=None):
        super().__init__(parent)
        self._db = database
        self.setStyleSheet("background:%s;" % theme.color("bg"))

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 24)
        root.setSpacing(16)

        title = QLabel("工作台")
        title.setObjectName("pageTitle")
        root.addWidget(title)

        self._account_row = QHBoxLayout()
        self._account_row.setSpacing(12)
        self.pill_total = _AccountPill("账号总数", theme.color("accent"))
        self.pill_valid = _AccountPill("有效", theme.color("success"))
        self.pill_expired = _AccountPill("已失效", theme.color("danger"))
        self.pill_waiting = _AccountPill("待验证", theme.color("warning"))
        for pill in (
            self.pill_total, self.pill_valid, self.pill_expired, self.pill_waiting,
        ):
            self._account_row.addWidget(pill, 1)
        root.addLayout(self._account_row)

        self.stat_video_today = _StatCard("今日视频采集", theme.color("accent"))
        self.stat_video_total = _StatCard("累计视频采集", "#0891B2")
        self.stat_comment_today = _StatCard("今日评论采集", "#7C3AED")
        self.stat_comment_total = _StatCard("累计评论采集", "#4F46E5")
        self.stat_sent_today = _StatCard("今日已私信", theme.color("success"))
        self.stat_sent_fail = _StatCard("失败私信", theme.color("danger"))
        self._stats = [
            self.stat_video_today, self.stat_video_total,
            self.stat_comment_today, self.stat_comment_total,
            self.stat_sent_today, self.stat_sent_fail,
        ]
        for row_start in (0, 3):
            row = QHBoxLayout()
            row.setSpacing(12)
            for card in self._stats[row_start:row_start + 3]:
                row.addWidget(card, 1)
            root.addLayout(row)

        entry_title = QLabel("快捷操作")
        entry_title.setObjectName("panelTitle")
        root.addWidget(entry_title)
        self._entry_row = QHBoxLayout()
        self._entry_row.setSpacing(12)
        entries = [
            ("账号管理", "登录、校验、导入 Cookie"),
            ("视频采集", "按关键词采集视频"),
            ("评论采集", "采集视频评论与联系方式"),
            ("私信任务", "向目标批量发送私信"),
            ("自动回复", "监控并自动回复私信"),
            ("自动养号", "模拟真实用户养号"),
        ]
        self._entries = []
        for i, (text, hint) in enumerate(entries):
            btn = _QuickEntry(text, hint)
            btn.clicked.connect(lambda _c=False, idx=i + 1: self.navigate_requested.emit(idx))
            self._entries.append(btn)
            self._entry_row.addWidget(btn, 1)
        root.addLayout(self._entry_row)

        self._todo = QLabel("")
        self._todo.setObjectName("statusBand")
        self._todo.setWordWrap(True)
        self._todo.setStyleSheet(
            "QLabel#statusBand{background:%s;border:1px solid %s;border-radius:10px;"
            "padding:10px 14px;color:%s;font-size:12px;}" %
            (theme.color("accent_soft"), theme.color("accent"), theme.color("subtext"))
        )
        root.addWidget(self._todo)

        root.addStretch(1)

        self._timer = QTimer(self)
        self._timer.setInterval(10000)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.refresh()

    def refresh_theme(self):
        self.setStyleSheet("background:%s;" % theme.color("bg"))
        for pill in (
            self.pill_total, self.pill_valid, self.pill_expired, self.pill_waiting,
        ):
            pill.refresh_theme()
        for card in self._stats:
            card.refresh_theme()
        for btn in self._entries:
            btn.refresh_theme()
        self._todo.setStyleSheet(
            "QLabel#statusBand{background:%s;border:1px solid %s;border-radius:10px;"
            "padding:10px 14px;color:%s;font-size:12px;}" %
            (theme.color("accent_soft"), theme.color("accent"), theme.color("subtext"))
        )

    def refresh(self):
        if not self._db:
            return
        try:
            with self._db.connect() as conn:
                today = _today_str()
                tv = conn.execute(
                    "SELECT COUNT(*) FROM videos WHERE date(first_collected_at)=?", (today,)
                ).fetchone()[0]
                tlv = conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0]
                tc = conn.execute(
                    "SELECT COUNT(*) FROM comments WHERE date(first_collected_at)=?", (today,)
                ).fetchone()[0]
                tlc = conn.execute("SELECT COUNT(*) FROM comments").fetchone()[0]
                ts = conn.execute(
                    "SELECT COUNT(*) FROM private_message_targets "
                    "WHERE status='已发送' AND date(sent_at)=?", (today,)
                ).fetchone()[0]
                fs = conn.execute(
                    "SELECT COUNT(*) FROM private_message_targets WHERE status IN ('失败','发送失败')"
                ).fetchone()[0]
            self.stat_video_today.value.setText(str(tv))
            self.stat_video_total.value.setText(str(tlv))
            self.stat_comment_today.value.setText(str(tc))
            self.stat_comment_total.value.setText(str(tlc))
            self.stat_sent_today.value.setText(str(ts))
            self.stat_sent_fail.value.setText(str(fs))
            self._update_todo(int(fs))
        except Exception:
            pass

    def _update_todo(self, fail_sent: int):
        parts = []
        if self._db:
            try:
                with self._db.connect() as conn:
                    expired = conn.execute(
                        "SELECT COUNT(*) FROM accounts WHERE session_status='expired'"
                    ).fetchone()[0]
                    waiting = conn.execute(
                        "SELECT COUNT(*) FROM accounts WHERE session_status='needs_human'"
                    ).fetchone()[0]
            except Exception:
                expired = waiting = 0
        else:
            expired = waiting = 0
        if expired or waiting:
            parts.append("有 {} 个账号失效、{} 个待验证，请到「账号管理」处理".format(expired, waiting))
        if fail_sent:
            parts.append("有 {} 条私信发送失败，请到「私信任务」查看".format(fail_sent))
        if parts:
            self._todo.setText("　·　".join(parts))
            self._todo.setVisible(True)
        else:
            self._todo.setVisible(False)

    def set_database(self, db):
        self._db = db
        self.refresh()

    def update_counts(self, accounts):
        from .models import SessionStatus
        total = len(accounts)
        valid = sum(1 for a in accounts if a.session_status == SessionStatus.VALID.value)
        expired = sum(1 for a in accounts if a.session_status == SessionStatus.EXPIRED.value)
        waiting = sum(1 for a in accounts if a.session_status == SessionStatus.NEEDS_HUMAN.value)
        self.pill_total.value.setText(str(total))
        self.pill_valid.value.setText(str(valid))
        self.pill_expired.value.setText(str(expired))
        self.pill_waiting.value.setText(str(waiting))
