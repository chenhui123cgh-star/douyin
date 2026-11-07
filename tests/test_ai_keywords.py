"""DeepSeek 关键词推荐：解析、配置读写与视频页入口。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtWidgets import QApplication  # noqa: E402

from dyops import ai_keywords  # noqa: E402
from dyops.database import Database  # noqa: E402
from dyops.ui_video import VideoCollectionPage  # noqa: E402


class ParseKeywordTests(unittest.TestCase):
    def test_json_array(self):
        self.assertEqual(
            ai_keywords.parse_keywords('["美国华人", "洛杉矶华人"]'),
            ["美国华人", "洛杉矶华人"],
        )

    def test_numbered_lines(self):
        text = "1. 美国华人\n2、洛杉矶华人\n- 美国留学生"
        self.assertEqual(
            ai_keywords.parse_keywords(text),
            ["美国华人", "洛杉矶华人", "美国留学生"],
        )

    def test_comma_and_dedupe(self):
        self.assertEqual(
            ai_keywords.parse_keywords("美国华人，洛杉矶华人, 美国华人"),
            ["美国华人", "洛杉矶华人"],
        )

    def test_code_block(self):
        text = '```json\n["国际机票", "回国机票"]\n```'
        self.assertEqual(ai_keywords.parse_keywords(text), ["国际机票", "回国机票"])

    def test_empty(self):
        self.assertEqual(ai_keywords.parse_keywords(""), [])


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(os.path.join(self._tmp.name, "t.db"))
        self.db.initialize()
        self.key_path = Path(self._tmp.name) / "key.bin"

    def tearDown(self):
        self._tmp.cleanup()

    def test_save_and_load(self):
        ai_keywords.save_config(
            self.db,
            "https://api.deepseek.com",
            "deepseek-chat",
            "行业提示词",
            "sk-test",
            key_path=self.key_path,
        )
        config = ai_keywords.load_config(self.db, key_path=self.key_path)
        self.assertEqual(config["base_url"], "https://api.deepseek.com")
        self.assertEqual(config["model"], "deepseek-chat")
        self.assertEqual(config["prompt"], "行业提示词")
        self.assertEqual(config["api_key"], "sk-test")

    def test_clear_key(self):
        ai_keywords.save_config(
            self.db, "https://api.deepseek.com", "deepseek-chat", "", "sk-test",
            key_path=self.key_path,
        )
        ai_keywords.save_config(
            self.db, "https://api.deepseek.com", "deepseek-chat", "", "",
            key_path=self.key_path,
        )
        self.assertEqual(
            ai_keywords.load_config(self.db, key_path=self.key_path)["api_key"], ""
        )

    def test_missing_key_raises(self):
        with self.assertRaises(ai_keywords.AIError):
            ai_keywords.recommend_keywords("国际机票", {"api_key": ""})


class ModelListTests(unittest.TestCase):
    def test_parses_openai_style(self):
        class Resp:
            status_code = 200
            text = ""

            def json(self):
                return {"data": [{"id": "deepseek-v4.1-flash"}, {"id": "gpt-4o"}]}

        with mock.patch.object(ai_keywords.requests, "get", return_value=Resp()):
            models = ai_keywords.list_models(
                {"api_key": "sk-test", "base_url": "https://jp.zxcbug.com"}
            )
        self.assertEqual(models, ["deepseek-v4.1-flash", "gpt-4o"])

    def test_falls_back_from_v1_on_plain_404(self):
        calls = []

        class Resp404:
            status_code = 404
            text = "404 page not found"

            def json(self):
                raise ValueError("not json")

        class Resp200:
            status_code = 200
            text = ""

            def json(self):
                return {"data": [{"id": "m1"}]}

        def fake_get(url, headers=None, timeout=None):
            calls.append(url)
            return Resp404() if len(calls) == 1 else Resp200()

        with mock.patch.object(ai_keywords.requests, "get", side_effect=fake_get):
            models = ai_keywords.list_models(
                {"api_key": "sk-test", "base_url": "https://x.example.com"}
            )
        self.assertEqual(models, ["m1"])
        self.assertEqual(calls[0], "https://x.example.com/v1/models")

    def test_missing_key_raises(self):
        with self.assertRaises(ai_keywords.AIError):
            ai_keywords.list_models({"api_key": ""})


class VideoPageEntryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_suggest_button_and_append(self):
        page = VideoCollectionPage(keyword_suggester=lambda industry: ["美国华人"])
        try:
            self.assertTrue(page.suggest_btn.isEnabled())
            self.assertIsNotNone(page.industry_input)
            page._append_keywords(["美国华人", "洛杉矶华人"])
            self.assertEqual(page.normalized_keywords(), ["美国华人", "洛杉矶华人"])
            # 重复填入不产生重复项
            page._append_keywords(["洛杉矶华人"])
            self.assertEqual(page.normalized_keywords(), ["美国华人", "洛杉矶华人"])
        finally:
            page.close()
            page.deleteLater()

    def test_button_disabled_without_suggester(self):
        page = VideoCollectionPage()
        try:
            self.assertFalse(page.suggest_btn.isEnabled())
        finally:
            page.close()
            page.deleteLater()

    def test_candidates_panel_add_and_clear(self):
        page = VideoCollectionPage(keyword_suggester=lambda industry: [])
        try:
            page._append_keywords(["美国华人", "洛杉矶华人"])
            self.assertEqual(page.normalized_keywords(), ["美国华人", "洛杉矶华人"])
            page._clear_keywords()
            self.assertEqual(page.normalized_keywords(), [])
        finally:
            page.close()
            page.deleteLater()

    def test_dialog_returns_editable_text(self):
        from dyops.ui_video import KeywordSuggestionDialog

        dialog = KeywordSuggestionDialog(["美国华人", "洛杉矶华人"])
        try:
            self.assertEqual(
                dialog.keywords_text().splitlines(), ["美国华人", "洛杉矶华人"]
            )
        finally:
            dialog.close()
            dialog.deleteLater()

    def test_card_layout_sizes(self):
        page = VideoCollectionPage()
        try:
            self.assertEqual(page.keyword_input.height(), 110)
            self.assertEqual(page.industry_input.height(), 34)
            self.assertEqual(page.start_button.height(), 34)
        finally:
            page.close()
            page.deleteLater()


class SettingsTabTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_ai_tab_exists(self):
        from dyops.ui_settings import SettingsPage

        page = SettingsPage()
        try:
            titles = [page.tabs.tabText(i) for i in range(page.tabs.count())]
            self.assertIn("AI 设置", titles)
        finally:
            page.close()
            page.deleteLater()


if __name__ == "__main__":
    unittest.main()
