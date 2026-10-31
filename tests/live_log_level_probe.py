"""实机检查：暂停/继续/停止等日志被判定成什么级别（[错误]/[警告]/[成功]/[信息]）。

跑法：python tests/live_log_level_probe.py
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))
for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(key, None)

from PySide6.QtWidgets import QApplication  # noqa: E402

from dyops import theme  # noqa: E402
from dyops.styles import build_stylesheet  # noqa: E402
from dyops.ui_common import CollectionLogPanel  # noqa: E402

CASES = [
    "私信任务已暂停；当前发送项会完成回执核验",
    "私信任务已继续",
    "自动回复已暂停；当前这条回复会先做完",
    "自动回复已继续",
    "养号已暂停；当前这条视频会先看完再停",
    "养号已继续",
    "私信任务已停止",
    "操作已停止",
    "任务超时未响应，已强制结束",
    "发送间隔：等待 47.3 秒（可暂停或停止）",
    "已连续 3 次未成功，自动暂停 10 分钟后继续（可随时停止）",
    "采集已暂停，请先在账号管理中完成验证。",
    "验证已处理，重试一次关注",
    "附加动作 · 关注：跳过：抖音拒绝关注（HTTP 403）",
    "私信任务完成：4 条消息均收到确认回执。",
]


def main() -> None:
    theme.set_theme("light")
    app = QApplication(sys.argv)
    app.setStyleSheet(build_stylesheet(theme.current_theme()))
    panel = CollectionLogPanel()
    for text in CASES:
        panel.append(text)
    panel.flush()
    html = panel.output.toHtml()
    print("级别判定结果：")
    for text in CASES:
        level = CollectionLogPanel._level_for(text)
        rendered = "[{}]".format(level) in html
        print("  [{}]{} {}".format(
            level, "" if rendered else "  （未渲染到面板！）", text))

    # 再把同一批日志放进私信页面板截图，确认颜色与标签在真界面里的样子
    from PySide6.QtCore import QTimer
    from dyops.ui_private_message import PrivateMessagePage

    page = PrivateMessagePage()
    page.resize(1100, 720)
    page.show()
    for text in CASES:
        page.append_task_log(text)
    page.task_log_panel.flush()
    OUT = PROJECT_ROOT / "data" / "diagnostics"
    OUT.mkdir(parents=True, exist_ok=True)

    def shot():
        # 滚到顶部，先看暂停/继续那几行的标签
        page.task_log_panel.output.verticalScrollBar().setValue(0)
        app.processEvents()
        page.grab().save(str(OUT / "log-levels.png"))
        app.quit()

    QTimer.singleShot(600, shot)
    app.exec()
    print("截图：", OUT / "log-levels.png")


if __name__ == "__main__":
    main()
