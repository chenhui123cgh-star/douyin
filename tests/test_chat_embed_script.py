"""会话抓取脚本：未读数必须「可见 + 有数字」才算，已读残留的节点不能继续算未读。"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dyops.chat_embed import _conversation_script, _parse_conversation_rows  # noqa: E402


class ConversationScriptShapeTests(unittest.TestCase):
    def test_unread_requires_visible_node(self):
        """抖音已读后不删未读节点，只隐藏/清空：只按节点存在判断会永远显示角标。"""
        script = _conversation_script()
        self.assertIn("getBoundingClientRect", script)
        self.assertIn("display !== 'none'", script)
        self.assertIn("visibility !== 'hidden'", script)
        # 不能再用「节点存在但读不到数字 => 1」的兜底
        self.assertNotIn(": 1;", script)

    def test_script_caps_rows_without_reassigning_const(self):
        script = _conversation_script()
        self.assertIn("out.length = 60", script)
        self.assertNotIn("out = out.slice", script)


class ParseRowsTests(unittest.TestCase):
    def test_parse_keeps_zero_unread(self):
        rows = _parse_conversation_rows('[{"name":"甲","snippet":"你好","unread":0}]')
        self.assertEqual(rows[0]["unread"], 0)

    def test_parse_garbage_returns_empty(self):
        self.assertEqual(_parse_conversation_rows("not-json"), [])
        self.assertEqual(_parse_conversation_rows('{"a":1}'), [])


@unittest.skipUnless(
    os.environ.get("DYOPS_WEBENGINE_TEST") == "1",
    "需要真实 QtWebEngine（设 DYOPS_WEBENGINE_TEST=1 运行）",
)
class ConversationScriptWebEngineTests(unittest.TestCase):
    """在真实 WebEngine 里跑一遍：隐藏 / 空白的未读节点都必须算 0。"""

    HTML = """
    <html><body>
      <div data-e2e="conversation-item">
        <span class="conversationConversationItemtitle">甲</span>
        <span class="ConversationItemHinttextBox">你好</span>
        <span class="ConversationItemUnReadCount">3</span>
      </div>
      <div data-e2e="conversation-item">
        <span class="conversationConversationItemtitle">乙</span>
        <span class="ConversationItemHinttextBox">在吗</span>
        <span class="ConversationItemUnReadCount" style="display:none">2</span>
      </div>
      <div data-e2e="conversation-item">
        <span class="conversationConversationItemtitle">丙</span>
        <span class="ConversationItemHinttextBox">已读会话</span>
        <span class="ConversationItemUnReadCount"></span>
      </div>
      <div data-e2e="conversation-item">
        <span class="conversationConversationItemtitle">丁</span>
        <span class="ConversationItemHinttextBox">已读会话2</span>
        <span class="ConversationItemUnReadCount" style="visibility:hidden">9</span>
      </div>
    </body></html>
    """

    def test_hidden_or_empty_badge_is_zero(self):
        flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
        for extra in ("--disable-gpu", "--no-sandbox"):
            if extra not in flags:
                flags = (flags + " " + extra).strip()
        os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = flags

        from PySide6.QtCore import QCoreApplication, QTimer, Qt

        QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts, True)
        from PySide6.QtWidgets import QApplication
        from PySide6.QtWebEngineWidgets import QWebEngineView

        app = QApplication.instance() or QApplication([])
        view = QWebEngineView()
        titles = []
        view.titleChanged.connect(lambda title: titles.append(title))
        view.setHtml(self.HTML)
        view.show()

        done = {"value": False}

        def read() -> None:
            view.page().runJavaScript(_conversation_script())
            QTimer.singleShot(800, finish)

        def finish() -> None:
            done["value"] = True
            app.quit()

        view.loadFinished.connect(lambda ok: QTimer.singleShot(400, read))
        QTimer.singleShot(15000, finish)
        app.exec()
        view.deleteLater()

        payload = next((t for t in titles if str(t).startswith("MCROWS:")), "")
        self.assertTrue(payload, "脚本没有回传会话行")
        rows = {row["name"]: row for row in _parse_conversation_rows(payload[len("MCROWS:"):])}
        self.assertEqual(rows["甲"]["unread"], 3)
        self.assertEqual(rows["乙"]["unread"], 0)   # display:none
        self.assertEqual(rows["丙"]["unread"], 0)   # 空节点
        self.assertEqual(rows["丁"]["unread"], 0)   # visibility:hidden


if __name__ == "__main__":
    unittest.main()
