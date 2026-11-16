"""使用教程页：把「先做什么、怎么配、注意什么」压成几张卡片，不写长文。"""
from __future__ import annotations

from typing import List, Sequence, Tuple

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget,
)

from .ui_common import card_head


class GuidePage(QWidget):
    """新手引导：按实际操作顺序排卡片，每张卡只列「做什么 / 注意什么」。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(10)
        title = QLabel("使用教程")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        subtitle = QLabel("按顺序做，每步 1-2 分钟；带 ⚠ 的是必须注意的")
        subtitle.setObjectName("pageSubtitle")
        head.addWidget(subtitle)
        head.setAlignment(subtitle, Qt.AlignmentFlag.AlignBottom)
        head.addStretch(1)
        root.addLayout(head)

        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 6, 0)
        body_layout.setSpacing(10)

        body_layout.addWidget(self._steps_card(
            "① 开始前（必做）", "login",
            [
                "1. 账号管理 → 「登录账号」，扫码或粘贴 Cookie 登录抖音",
                "2. 登录后点「校验」确认会话有效；侧边栏账号管理的红角标归零就对了",
                "3. 多个账号时，右键每个账号单独配代理（同一个 IP 挂多个号容易被关联）",
                "⚠ 账号一旦被标成「待人工处理」，采集/私信都会跳过它，先去处理再跑任务",
            ],
        ))

        body_layout.addWidget(self._steps_card(
            "② 采集：视频 → 评论", "collect",
            [
                "1. 视频采集：填关键词 → 选账号 → 设采集上限 → 启动",
                "2. 采完在「视频结果」里勾选 → 右键「推送选中的到评论采集」",
                "3. 评论采集：设采集上限 → 启动",
                "⚠ 没有评论的视频会自动跳过，不算失败",
                "⚠ 视频太大被「时长上限」截断时会记成暂停，下次启动会接着采，不会丢",
            ],
        ))

        body_layout.addWidget(self._steps_card(
            "③ 私信发送", "send",
            [
                "1. 评论采集结果里勾选用户 → 右键「推送本次采集新增的到私信任务」",
                "2. 私信内容：新建模板，一行一条话术",
                "3. 私信任务：选模板 → 调发送间隔 → 立即启动",
                "⚠ 发送前会二次核对目标身份，对不上就不发（防止发错人）",
                "⚠ 间隔太短会触发抖音限速，表现为「打开目标页超时」",
            ],
        ))

        body_layout.addWidget(self._steps_card(
            "④ 自动回复", "reply",
            [
                "1. 话术来自「私信内容」里的模板，先去那边建好",
                "2. 自动回复：勾选要监控的账号 → 设轮询间隔 → 启动",
                "3. 可以和采集/私信同时跑（用不同账号）",
                "⚠ 同一个客户回复超过设定次数后会跳过，避免刷屏",
            ],
        ))

        body_layout.addWidget(self._steps_card(
            "⑤ 自动养号", "nurture",
            [
                "1. 必须先停掉采集 / 私信 / 自动回复（养号要独占浏览器）",
                "2. 勾选账号 → 设刷视频条数 → 启动",
                "3. 它会模拟浏览、点赞、看评论、看主页",
                "⚠ 养号期间点停止会马上退出，不会卡住",
            ],
        ))

        body_layout.addWidget(self._table_card(
            "推荐参数", "参数",
            [
                ("私信发送间隔", "90 - 200 秒", "低于 60 秒容易撞验证码"),
                ("失败熔断", "连续失败 3 次 → 休息 10 分钟", "默认值就够，别关"),
                ("视频采集上限", "100 - 300 条", "一次别超 500，容易被限速"),
                ("评论采集上限", "500 - 2000 条", "超出时长上限会截断，可续采"),
                ("自动回复间隔", "60 - 120 秒", "太短会触发风控"),
                ("养号视频数量", "30 - 60 条", "再多收益不大"),
            ],
        ))

        body_layout.addWidget(self._steps_card(
            "常见问题", "alert",
            [
                "验证码：自动验证 3 次不过会停下来并弹窗，你过完验证后会**自动继续采集**",
                "提示「已有私信任务运行中」：去私信任务页点停止；如果那里没有运行中的任务，重启程序",
                "关键词采集一直报「会话失效」：账号管理 → 右键「重置该账号浏览器环境」，再重采",
                "私信一直「目标页打开超时」：间隔调长（150-300 秒），或换网络/代理",
                "账号显示「待人工处理」：在账号管理点「重新验证」，过完验证状态自动恢复",
            ],
        ))

        body_layout.addStretch(1)
        area.setWidget(body)
        root.addWidget(area, 1)

    # ------------------------------------------------------------------ 组件

    def _card_frame(self, title: str, kind: str) -> Tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setObjectName("card")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(7)
        layout.addLayout(card_head(title, "", kind))
        return frame, layout

    def _steps_card(self, title: str, kind: str, lines: Sequence[str]) -> QFrame:
        frame, layout = self._card_frame(title, kind)
        for line in lines:
            label = QLabel(line)
            label.setObjectName("guideLine")
            label.setWordWrap(True)
            layout.addWidget(label)
        return frame

    def _table_card(
        self,
        title: str,
        kind: str,
        rows: Sequence[Tuple[str, str, str]],
    ) -> QFrame:
        frame, layout = self._card_frame(title, kind)
        for name, value, note in rows:
            row = QHBoxLayout()
            row.setSpacing(10)
            name_label = QLabel(name)
            name_label.setObjectName("guideLine")
            name_label.setFixedWidth(130)
            value_label = QLabel(value)
            value_label.setObjectName("guideValue")
            value_label.setFixedWidth(220)
            note_label = QLabel(note)
            note_label.setObjectName("guideNote")
            note_label.setWordWrap(True)
            row.addWidget(name_label)
            row.addWidget(value_label)
            row.addWidget(note_label, 1)
            layout.addLayout(row)
        return frame
