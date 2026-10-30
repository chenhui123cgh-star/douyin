"""验证 UI 行为：自动回复实时刷新定时器、养号暂停按钮状态机。

跑法：python tests/live_ui_behavior_check.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(key, None)

from PySide6.QtWidgets import QApplication  # noqa: E402

from dyops.config import AppConfig  # noqa: E402
from dyops.database import Database  # noqa: E402
from dyops.fonts import load_chinese_ui_font  # noqa: E402
from dyops.ui_auto_reply import AutoReplyPage  # noqa: E402
from dyops.ui_nurture import NurturePage  # noqa: E402


def main():
    app = QApplication(sys.argv)
    load_chinese_ui_font(app)
    db = Database(AppConfig().database_path)
    db.initialize()
    failures = []

    # 1) 自动回复：运行中定时器自动触发，停止后关掉
    page = AutoReplyPage()
    page.set_database(db)
    page.show()
    app.processEvents()
    timer = getattr(page, "_refresh_timer", None)
    print("1) 实时刷新定时器:", "存在" if timer else "缺失")
    if timer is None:
        failures.append("自动回复页没有 _refresh_timer")
    else:
        print("   空闲时 isActive =", timer.isActive(), "间隔 =", timer.interval(), "ms")
        page.set_busy(True, "运行中")
        app.processEvents()
        running_active = timer.isActive()
        print("   运行中 isActive =", running_active)
        page.set_busy(False)
        app.processEvents()
        idle_active = timer.isActive()
        print("   停止后 isActive =", idle_active)
        if not running_active:
            failures.append("运行中定时器没启动")
        if idle_active:
            failures.append("停止后定时器没关掉")
        if timer.interval() > 5000:
            failures.append("刷新间隔过长：{}ms".format(timer.interval()))

    # 2) 养号：暂停按钮存在，且随运行状态启停
    nurture = NurturePage()
    nurture.set_database(db)
    nurture.show()
    app.processEvents()
    pause_button = getattr(nurture, "pause_button", None)
    print("2) 养号暂停按钮:", "存在" if pause_button else "缺失")
    if pause_button is None:
        failures.append("养号页没有 pause_button")
    else:
        print("   空闲时 启用 =", pause_button.isEnabled(), "文字 =", pause_button.text())
        nurture.set_busy(True, "养号中")
        app.processEvents()
        print("   运行中 启用 =", pause_button.isEnabled(), "文字 =", pause_button.text())
        if not pause_button.isEnabled():
            failures.append("运行中暂停按钮未启用")
        nurture.pause_toggle_label(True)
        app.processEvents()
        print("   暂停后 文字 =", pause_button.text())
        if "继续" not in pause_button.text():
            failures.append("暂停后按钮文字没变成「继续」")
        nurture.pause_toggle_label(False)
        app.processEvents()
        print("   继续后 文字 =", pause_button.text())
        if "暂停" not in pause_button.text():
            failures.append("继续后按钮文字没恢复成「暂停」")
        nurture.set_busy(False)
        app.processEvents()
        if pause_button.isEnabled():
            failures.append("停止后暂停按钮仍可点")

    print("\n结果:", "全部通过" if not failures else "失败 -> " + "；".join(failures))
    raise SystemExit(1 if failures else 0)


if __name__ == "__main__":
    main()
