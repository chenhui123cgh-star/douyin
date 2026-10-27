from __future__ import annotations

import json
import os
from pathlib import Path
import random
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from PySide6.QtWidgets import QApplication

from dyops.database import Database
from dyops.sensitive_words import (
    PRESETS, ZERO_WIDTH, SensitiveSettings, add_zero_width, homoglyph_variants,
    process_text, strip_zero_width,
)
from dyops.ui_private_message import PrivateMessageContentPage


class ReferenceRandom:
    """Same reproducible LCG stream used to exercise the recovered JS functions."""

    def __init__(self, seed: int) -> None:
        self.seed = seed

    def random(self) -> float:
        self.seed = (self.seed * 1664525 + 1013904223) & 0xffffffff
        return self.seed / 4294967296


class SensitiveWordAlgorithmTests(unittest.TestCase):
    def test_matches_reference_functions_for_all_fixtures(self) -> None:
        data = json.loads((ROOT / "tests/fixtures/sensitive_reference_cases.json").read_text(encoding="utf-8"))
        self.assertEqual(len(data["cases"]), 84)
        for index, case in enumerate(data["cases"]):
            with self.subTest(index=index, preset=case.get("preset")):
                result = process_text(
                    case["text"], SensitiveSettings(**case["settings"]),
                    case["combo"], case["batch"], ReferenceRandom(case["seed"]),
                )
                self.assertEqual([list(row) for row in result], case["expected"])

    def test_homoglyphs_keep_digits_fullwidth_not_chinese(self) -> None:
        self.assertEqual(homoglyph_variants("aceXYZ012"), "асеХУＺ０１２")
        self.assertEqual(homoglyph_variants("aceXYZ012", "fullwidth"), "ａｃｅＸＹＺ０１２")

    def test_zero_width_density_and_four_kinds(self) -> None:
        for kind, char in ZERO_WIDTH.items():
            for intensity, low, high in (("normal", 1, 1), ("strong", 2, 4), ("ultra", 5, 10)):
                with self.subTest(kind=kind, intensity=intensity):
                    result = add_zero_width("你🙂好", kind, intensity, random.Random(7))
                    self.assertEqual(result.replace(char, ""), "你🙂好")
                    chunks = [part for part in result.replace("你", "|").replace("🙂", "|").replace("好", "|").split("|") if part]
                    self.assertEqual(len(chunks), 4 if intensity == "ultra" else 2)
                    self.assertTrue(all(low <= len(part) <= high for part in chunks))

    def test_cleanup_before_repeat_processing(self) -> None:
        settings = SensitiveSettings(False, False, False, True, gap_type="zwsp", gap_intensity="normal")
        first = process_text("你好🙂", settings)[0][1]
        second = process_text(first, settings)[0][1]
        self.assertEqual(first, second)
        self.assertEqual(strip_zero_width("\u200b\u200c\u200d\ufeff\u2060\u00ad"), "")

    def test_empty_input_and_no_methods(self) -> None:
        for text in ("", "\n \t", "\u200b\ufeff"):
            self.assertEqual(process_text(text, SensitiveSettings()), [])
        self.assertEqual(process_text("abc", SensitiveSettings(False, False, False, False), True, 3), [])


class SensitiveWordUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        toast_patch = patch("dyops.ui_private_message.show_floating_toast")
        toast_patch.start()
        self.addCleanup(toast_patch.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.temp.name) / "test.db")
        self.database.initialize()
        self.page = PrivateMessageContentPage()
        self.page.set_database(self.database)
        self.panel = self.page.sensitive_panel

    def tearDown(self) -> None:
        self.page.close()
        self.page.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def test_all_presets_and_batch_controls(self) -> None:
        for name, (settings, combo, batch) in PRESETS.items():
            with self.subTest(name=name):
                self.panel.apply_preset(name)
                self.assertEqual(self.panel.settings(), settings)
                self.assertEqual(self.panel.combo_mode.isChecked(), combo)
                self.assertEqual(self.panel.batch.value(), batch)
                self.assertEqual(self.panel.batch.isEnabled(), combo)
                self.assertTrue(self.panel.preset_buttons[name].isChecked())
        self.panel.method_checks["gap"].setChecked(False)
        self.assertFalse(self.panel.gap_type.isEnabled())
        self.assertFalse(self.panel.gap_intensity.isEnabled())
        self.assertTrue(all(not button.isChecked() for button in self.panel.preset_buttons.values()))

    def test_preview_and_copy_keep_actual_zero_width_characters(self) -> None:
        self.panel.input.setPlainText("<b>你好🙂 abc123</b>")
        self.panel.apply_preset("high")
        self.panel.process()
        self.assertEqual(len(self.panel._results), 5)
        self.panel.result_selector.setCurrentIndex(3)
        selected = self.panel._results[3][1]
        self.panel.show_invisible.setChecked(True)
        self.assertIn("·", self.panel.result.toPlainText())
        self.panel.copy_button.click()
        self.assertEqual(QApplication.clipboard().text(), selected)
        self.panel.copy_all_button.click()
        self.assertEqual(QApplication.clipboard().text(), "\n".join(text for _title, text in self.panel._results))
        self.assertNotIn("【组合变体", QApplication.clipboard().text())
        self.assertIn("不含标题", self.panel.copy_notice.text())
        self.assertFalse(self.panel.copy_notice.isHidden())
        self.assertTrue(self.panel.copy_notice_timer.isActive())
        self.assertIn("<b>", self.panel.original.text())

    def test_six_results_navigation_and_feedback(self) -> None:
        self.panel.input.setPlainText("你好 abc123")
        self.panel.apply_preset("ultra")
        self.panel.process()
        self.assertEqual(self.panel.result_selector.count(), 6)
        self.assertEqual(self.panel.result_count.text(), "共 6 条")
        self.assertFalse(self.panel.previous_button.isEnabled())
        for index in range(1, 6):
            self.panel.next_button.click()
            self.assertEqual(self.panel.result_selector.currentIndex(), index)
            self.assertEqual(self.panel.result.toPlainText(), self.panel._results[index][1])
        self.assertFalse(self.panel.next_button.isEnabled())
        self.panel.previous_button.click()
        self.assertEqual(self.panel.result_selector.currentIndex(), 4)
        self.panel.copy_button.click()
        self.assertEqual(self.panel.copy_notice.text(), "已复制第 5 条正文")
        self.panel.copy_all_button.click()
        self.assertEqual(QApplication.clipboard().text(), "\n".join(text for _, text in self.panel._results))
        self.assertEqual(self.panel.copy_notice.text(), "已复制全部 6 条正文（不含标题）")
        self.panel.copy_notice_timer.timeout.emit()
        self.assertTrue(self.panel.copy_notice.isHidden())

    def test_use_selected_result_then_explicit_save_and_reload(self) -> None:
        self.panel.input.setPlainText("你好 abc123")
        self.panel.apply_preset("ultra")
        self.panel.process()
        self.panel.result_selector.setCurrentIndex(4)
        selected = self.panel._results[4][1]
        self.panel.use_button.click()
        self.assertEqual(self.page.editor.toPlainText(), selected)
        self.assertTrue(self.page._is_dirty())
        self.assertEqual(self.database.list_private_message_templates(), [])
        self.page.name_input.setText("生成模板")
        self.page.save_template()
        self.assertEqual(self.database.list_private_message_templates()[0]["content"], selected)
        page = PrivateMessageContentPage()
        page.set_database(self.database)
        page.use_saved_template(self.page._template_id)
        self.assertEqual(page.editor.toPlainText(), selected)
        page.close()

    def test_leading_feff_survives_editor_save_and_reload(self) -> None:
        selected = "\ufeff\ufeff\ufeff\u200b你好\u200c\u200d\ufeff"
        self.panel._results = [("测试", selected)]
        self.panel._render_result()
        self.assertEqual(self.panel.result.toPlainText(), selected)
        self.panel.copy_result()
        self.assertEqual(QApplication.clipboard().text(), selected)
        self.assertEqual(bytes(QApplication.clipboard().mimeData().data("text/plain")), selected.encode("utf-8"))
        self.panel.use_result()
        self.assertEqual(self.page.editor.toPlainText(), selected)
        self.page.name_input.setText("零宽头尾")
        self.page.save_template()
        self.assertFalse(self.page._is_dirty())
        self.assertEqual(self.page.editor.toPlainText(), selected)
        stored = self.database.list_private_message_templates()[0]
        self.assertEqual(stored["content"], selected)
        self.page._load_template_values(stored["name"], stored["content"])
        self.assertEqual(self.page.editor.toPlainText(), selected)

    def test_cancel_loading_preserves_unsaved_template(self) -> None:
        self.page.editor.setPlainText("未保存内容")
        self.panel.input.setPlainText("你好 abc")
        self.panel.process()
        with patch("dyops.ui_private_message.show_confirm_dialog", return_value=False):
            self.panel.use_result()
        self.assertEqual(self.page.editor.toPlainText(), "未保存内容")
        with patch("dyops.ui_private_message.show_confirm_dialog", return_value=True):
            self.panel.use_result()
        self.assertEqual(self.page.editor.toPlainText(), self.panel._results[0][1])

    def test_from_template_and_input_limit(self) -> None:
        self.page.editor.setPlainText("你好🙂\nabc")
        self.panel.from_template_button.click()
        self.assertEqual(self.panel.input.toPlainText(), self.page.editor.toPlainText())
        self.assertEqual(self.panel.input_count.text(), "8 / 2000")
        self.panel.input.setPlainText("🙂" * 1001)
        self.assertFalse(self.panel.process_button.isEnabled())
        self.panel.process()
        self.assertEqual(self.panel._results, [])
        self.panel.input.setPlainText("x" * 2000)
        self.assertTrue(self.panel.process_button.isEnabled())
        self.panel.process()
        self.assertEqual(len(self.panel._results), 1)

    def test_empty_state_clears_old_results_and_disables_actions(self) -> None:
        self.panel.input.setPlainText("你好 abc")
        self.panel.process()
        self.panel.input.clear()
        self.panel.process()
        self.assertEqual(self.panel.result.toPlainText(), "")
        self.assertFalse(self.panel.copy_button.isEnabled())
        self.assertFalse(self.panel.copy_all_button.isEnabled())
        self.assertFalse(self.panel.use_button.isEnabled())
        self.panel.input.setPlainText("abc")
        for check in self.panel.method_checks.values():
            check.setChecked(False)
        self.panel.combo_mode.setChecked(True)
        self.panel.process()
        self.assertEqual(self.panel._results, [])

    def test_small_window_can_scroll_to_bottom_controls(self) -> None:
        self.page.resize(900, 600)
        self.page.show()
        self.app.processEvents()
        scroll = self.page.content_scroll
        self.assertGreater(scroll.verticalScrollBar().maximum(), 0)
        scroll.ensureWidgetVisible(self.panel.process_button)
        self.app.processEvents()
        self.assertTrue(self.panel.process_button.isVisibleTo(scroll))
        self.assertGreater(scroll.verticalScrollBar().value(), 0)


if __name__ == "__main__":
    unittest.main()
