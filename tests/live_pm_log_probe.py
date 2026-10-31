"""实机探针：私信任务日志 + 设置页两处下拉的当前真实状态。

跑法：python tests/live_pm_log_probe.py
产出：data/diagnostics/pm-log-*.png，并把控件信息打到 stdout。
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

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QComboBox, QSpinBox  # noqa: E402

from dyops import theme  # noqa: E402
from dyops.browser import EdgeBrowserService  # noqa: E402
from dyops.config import AppConfig  # noqa: E402
from dyops.database import Database  # noqa: E402
from dyops.fonts import load_chinese_ui_font  # noqa: E402
from dyops.security import CredentialStore  # noqa: E402
from dyops.styles import build_stylesheet  # noqa: E402
from dyops.ui_main import MainWindow  # noqa: E402

OUT = PROJECT_ROOT / "data" / "diagnostics"
OUT.mkdir(parents=True, exist_ok=True)

# 复刻 2026-10-31 09:30 那次真实运行会写进日志的文本（来自库里 attempts 的 actions）
SAMPLE_LOG = [
    "私信任务已启动：本次计划 4 条；单账号上限 2，全局上限 不限，间隔 30-90 秒。",
    "正在启动无头浏览器私信发送...",
    "准备发送 1/4：Shawnn",
    "Shawnn：已发送",
    "附加动作 · 关注：没关注上（HTTP 403，页面提示「啊哦，服务器打瞌睡了」）；本次不再尝试，下次运行自动重试",
    "附加动作 · 点赞：已点赞",
    "附加动作 · 收藏：已收藏",
    "发送间隔：等待 47.3 秒（可暂停或停止）",
    "准备发送 2/4：安安",
    "安安：已发送",
    "附加动作 · 关注：跳过：抖音拒绝关注（HTTP 403）",
    "附加动作 · 点赞：已点赞",
    "附加动作 · 收藏：已收藏",
    "发送间隔：等待 62.8 秒（可暂停或停止）",
    "准备发送 3/4：悠然之父",
    "悠然之父：已发送",
    "附加动作 · 关注：跳过：抖音拒绝关注（HTTP 403）",
    "附加动作 · 点赞：未执行：这个号没有能点开的作品",
    "附加动作 · 收藏：未执行：这个号没有能点开的作品",
    "发送间隔：等待 71.0 秒（可暂停或停止）",
    "准备发送 4/4：宇智波大娃",
    "宇智波大娃：已发送",
    "附加动作 · 关注：跳过：抖音拒绝关注（HTTP 403）",
    "附加动作 · 点赞：已点赞",
    "附加动作 · 收藏：已收藏",
    "私信任务完成：4 条消息均收到确认回执。",
]


def main() -> None:
    theme.set_theme("light")
    app = QApplication(sys.argv)
    load_chinese_ui_font(app)
    app.setStyle("Fusion")
    app.setStyleSheet(build_stylesheet(theme.current_theme()))

    config = AppConfig()
    db = Database(config.database_path)
    db.initialize()
    window = MainWindow(
        database=db,
        credentials=CredentialStore(),
        browser_service=EdgeBrowserService(config),
        edge_path="",
    )
    window.resize(1360, 880)
    window.show()

    page = window.private_message_page
    window._select_page(4)  # 私信任务
    app.processEvents()

    # 1) 先看空日志面板本身
    QTimer.singleShot(400, lambda: window.grab().save(str(OUT / "pm-log-0-empty.png")))

    # 2) 把真实运行日志灌进去，看显示效果
    def replay():
        for line in SAMPLE_LOG:
            page.append_task_log(line)
        app.processEvents()
        QTimer.singleShot(400, lambda: window.grab().save(str(OUT / "pm-log-1-replay.png")))
        QTimer.singleShot(700, probe_controls)

    def probe_controls():
        window._select_page(8)
        settings = window.settings_page
        settings.tabs.setCurrentIndex(0)
        app.processEvents()
        combo = settings.global_proxy_combo
        print("[全局默认代理下拉] 选项数 =", combo.count())
        for i in range(combo.count()):
            print("   ", i, repr(combo.itemText(i)), "data=", repr(combo.itemData(i)))
        print("[代理池] 库里代理数 =", len(settings._proxies), settings._proxies)

        settings.tabs.setCurrentIndex(1)
        app.processEvents()
        for label, widget in (
            ("自动回复同时运行", settings.auto_reply_channels_combo),
            ("自动养号同时运行", settings.nurture_channels_combo),
        ):
            kind = type(widget).__name__
            shown = widget.text() if isinstance(widget, QSpinBox) else widget.currentText()
            print("[{}] 控件类型 = {}，显示文本 = {!r}".format(label, kind, shown))
            if isinstance(widget, QComboBox):
                print("     选项：", [widget.itemText(i) for i in range(widget.count())])
        window.grab().save(str(OUT / "pm-log-2-settings-run.png"))

        window._select_page(1)  # 账号管理
        app.processEvents()
        table = window.accounts_page.table
        for row in range(min(table.rowCount(), 3)):
            cell = table.cellWidget(row, 6)
            if isinstance(cell, QComboBox):
                print("[账号第 {} 行代理下拉]".format(row + 1),
                      [cell.itemText(i) for i in range(cell.count())],
                      "当前 =", repr(cell.currentText()))
        window.grab().save(str(OUT / "pm-log-3-accounts.png"))

        QTimer.singleShot(300, app.quit)

    QTimer.singleShot(900, replay)
    QTimer.singleShot(20000, app.quit)
    app.exec()
    print("截图：", sorted(p.name for p in OUT.glob("pm-log-*.png")))


if __name__ == "__main__":
    main()
