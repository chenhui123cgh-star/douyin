from __future__ import annotations

from datetime import datetime, timezone

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QSizePolicy,
    QWidget,
)


def _today_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


_ICONS = {
    "video": "\uE768",
    "film": "\uE714",
    "comment": "\uE8BD",
    "chart": "\uE9D2",
    "mail": "\uE715",
    "warn": "\uE7BA",
}


class _IconBadge(QLabel):
    def __init__(self, key: str, bg: str, fg: str):
        super().__init__(_ICONS[key])
        self.setFixedSize(40, 40)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFont(QFont("Segoe MDL2 Assets", 13))
        self.setStyleSheet("background:%s;color:%s;border-radius:8px;" % (bg, fg))


class _StatCard(QFrame):
    def __init__(self, title: str, icon_key: str, bg: str, fg: str):
        super().__init__()
        self.setObjectName("statCard")
        self.setStyleSheet(
            "QFrame#statCard{background:#FFFFFF;border:1px solid #EAECEF;border-radius:12px;}"
        )
        sh = QGraphicsDropShadowEffect(self)
        sh.setBlurRadius(18)
        sh.setOffset(0, 2)
        sh.setColor(QColor(30, 50, 70, 14))
        self.setGraphicsEffect(sh)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(0)

        outer.addWidget(_IconBadge(icon_key, bg, fg))
        outer.addSpacing(12)

        self.value = QLabel("0")
        self.value.setStyleSheet("font-size:26px;font-weight:700;color:#0F172A;background:transparent;border:none;")
        self.value.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        outer.addWidget(self.value)
        outer.addSpacing(2)

        self.title = QLabel(title)
        self.title.setStyleSheet("font-size:12px;color:#64748B;background:transparent;border:none;")
        self.title.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        outer.addWidget(self.title)


class _FlowNode(QFrame):
    def __init__(self, num: str, name: str, color: str):
        super().__init__()
        self.setStyleSheet("background:transparent;border:none;")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        dot = QLabel(num)
        dot.setFixedSize(32, 32)
        dot.setAlignment(Qt.AlignmentFlag.AlignCenter)
        dot.setStyleSheet(
            "background:%s;color:white;border-radius:16px;font-size:13px;font-weight:700;" % color
        )
        lay.addWidget(dot, 0, Qt.AlignmentFlag.AlignHCenter)

        n = QLabel(name)
        n.setStyleSheet("font-size:12px;color:#334155;background:transparent;border:none;")
        n.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(n, 0, Qt.AlignmentFlag.AlignHCenter)


class OverviewPage(QWidget):
    def __init__(self, database=None, parent=None):
        super().__init__(parent)
        self._db = database
        self.setStyleSheet("background:#F4F6F9;")

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 24)
        root.setSpacing(18)

        header = QVBoxLayout()
        header.setSpacing(4)
        title = QLabel("数据概览")
        title.setStyleSheet("font-size:20px;font-weight:700;color:#0F172A;background:transparent;border:none;")
        sub = QLabel("实时统计视频采集、评论采集与私信发送数据")
        sub.setStyleSheet("font-size:12px;color:#94A3B8;background:transparent;border:none;")
        header.addWidget(title)
        header.addWidget(sub)
        root.addLayout(header)

        row1 = QHBoxLayout()
        row1.setSpacing(14)
        self.today_video = _StatCard("今日视频采集", "video", "#EFF6FF", "#2563EB")
        self.total_video = _StatCard("累计视频采集", "film", "#ECFEFF", "#0891B2")
        self.today_comment = _StatCard("今日评论采集", "comment", "#F5F3FF", "#7C3AED")
        row1.addWidget(self.today_video, 1)
        row1.addWidget(self.total_video, 1)
        row1.addWidget(self.today_comment, 1)
        root.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(14)
        self.total_comment = _StatCard("累计评论采集", "chart", "#EEF2FF", "#4F46E5")
        self.today_sent = _StatCard("今日已私信", "mail", "#ECFDF5", "#059669")
        self.fail_sent = _StatCard("失败私信", "warn", "#FEF2F2", "#DC2626")
        row2.addWidget(self.total_comment, 1)
        row2.addWidget(self.today_sent, 1)
        row2.addWidget(self.fail_sent, 1)
        root.addLayout(row2)

        flow = QFrame()
        flow.setStyleSheet(
            "QFrame{background:#FFFFFF;border:1px solid #EAECEF;border-radius:12px;}"
        )
        fl = QVBoxLayout(flow)
        fl.setContentsMargins(24, 20, 24, 20)
        fl.setSpacing(16)
        ft = QLabel("功能使用流程")
        ft.setStyleSheet("font-size:14px;font-weight:600;color:#0F172A;background:transparent;border:none;")
        fl.addWidget(ft)

        steps = QHBoxLayout()
        steps.setSpacing(0)
        step_data = [
            ("1", "账号管理", "#2563EB"),
            ("2", "视频采集", "#0891B2"),
            ("3", "评论采集", "#7C3AED"),
            ("4", "私信发送", "#059669"),
        ]
        for i, (num, name, color) in enumerate(step_data):
            steps.addWidget(_FlowNode(num, name, color), 1)
            if i < 3:
                conn_line = QLabel("───")
                conn_line.setStyleSheet("color:#CBD5E1;background:transparent;border:none;")
                conn_line.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom)
                conn_line.setFixedHeight(32)
                steps.addWidget(conn_line, 0)
        fl.addLayout(steps)
        root.addWidget(flow)
        root.addStretch(1)

        self._timer = QTimer(self)
        self._timer.setInterval(10000)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.refresh()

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
            self.today_video.value.setText(str(tv))
            self.total_video.value.setText(str(tlv))
            self.today_comment.value.setText(str(tc))
            self.total_comment.value.setText(str(tlc))
            self.today_sent.value.setText(str(ts))
            self.fail_sent.value.setText(str(fs))
        except Exception:
            pass

    def set_database(self, db):
        self._db = db
        self.refresh()

    def update_counts(self, accounts):
        pass
