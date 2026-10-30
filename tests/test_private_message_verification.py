"""Verification transitions against a local challenge fixture, never a live CAPTCHA."""
from __future__ import annotations

from unittest.mock import MagicMock, patch
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
import threading
import unittest

from tests import test_private_message_browser as browser_fixture
from dyops.private_message_browser import PrivateMessageBrowserTransport
from dyops.private_message_runtime import MessageCancelled, PauseControl
from dyops.private_message_verification import MessageVerificationMixin, VerificationRequired


class VerificationDOMTests(unittest.TestCase):
    def test_missing_body_is_not_misreported_as_completed_verification(self):
        page = MagicMock()
        page.locator.return_value.count.return_value = 0
        self.assertEqual(MessageVerificationMixin._body_text(page), "")
        page.locator.return_value.inner_text.assert_not_called()

    def test_body_detached_during_navigation_does_not_abort_task(self):
        page = MagicMock()
        page.locator.return_value.count.return_value = 1
        page.locator.return_value.inner_text.side_effect = PlaywrightTimeoutError("body detached")
        self.assertEqual(MessageVerificationMixin._body_text(page), "")

    def test_solver_success_log_is_provisional_until_ui_recheck(self):
        handler = MessageVerificationMixin()
        handler.service = MagicMock()
        handler.service.auto_solve_captcha = True
        handler.service._try_auto_solve.side_effect = lambda page, log, scene, stop: log("自动验证通过（私信发送，尝试 1 次），继续任务。")
        handler._has_challenge = MagicMock(return_value=True)
        handler._manual_verification = MagicMock(side_effect=VerificationRequired("待人工核实"))
        logs = []
        with self.assertRaises(VerificationRequired):
            handler._resolve_verification(MagicMock(), MagicMock(), threading.Event(), PauseControl(), logs.append)
        self.assertFalse(any("自动验证通过" in message for message in logs))
        self.assertTrue(any("正在复核" in message for message in logs))
        handler._manual_verification.assert_called_once()


class VerificationBrowserTests(browser_fixture.LocalBrowserTests):
    # Avoid inheriting the base suite's tests; these tests use its server/setup helpers.
    test_local_browser_success_preserves_exact_unicode_and_single_click = None
    test_identity_checks_prevent_submission = None
    test_receipt_failures_are_not_success_and_not_retried = None
    test_enter_is_single_submission_when_send_button_absent = None
    test_optional_actions_have_independent_receipts = None
    test_runner_to_browser_to_receipt_to_sqlite_end_to_end = None
    test_profile_route_does_not_prove_chat_recipient = None
    test_active_input_conversation_identifies_stack_layout_recipient = None
    test_react_conflict_sender_props_and_ambiguous_inputs_block_send = None
    test_list_only_panel_reopens_ui_once_and_rechecks_identity = None

    def run_challenge(self, scenario, auto=True, action="solve", solve_auto=False):
        self.server.case, self.server.sent = scenario, []
        self.service.auto_solve_captcha = auto
        stop, logs, manual_browsers, auto_calls, commits = threading.Event(), [], [], [], []
        transport = PrivateMessageBrowserTransport(
            self.service, origin=self.origin, timeout_ms=2000,
            # Production waits up to 300 s. Give a solved fixture enough time
            # for the deliberate 1 s healthy-page window on a busy Edge host;
            # the explicit timeout case retains its short deadline.
            manual_timeout_seconds=1.6 if action in ("wait", "missing") else 6.0,
        )
        self.assertTrue(transport.headless)
        try:
            with transport:
                def fake_auto(page, progress, scene, event):
                    auto_calls.append(scene)
                    if solve_auto:
                        page.locator("#fixture-verify").click()
                        page.wait_for_function("() => !document.getElementById('captcha_container')")
                    return solve_auto

                def launch_manual():
                    # Use a genuine, but headless, second browser only for this local test.
                    # 走统一 launch_options：Playwright 1.48 自带的 --headless=old 在
                    # Chrome 143 上已不可用，必须用 --headless=new。
                    browser = transport._playwright.chromium.launch(
                        **self.service.launch_options(self.service.require_edge(), True)
                    )
                    manual_browsers.append(browser)
                    return browser

                def progress(message):
                    logs.append(message)
                    if message.startswith("请在弹出的"):
                        page = manual_browsers[-1].contexts[0].pages[0]
                        if action == "solve":
                            page.locator("#fixture-verify").click()
                            page.wait_for_function("() => !document.getElementById('captcha_container')")
                        elif action == "stop":
                            stop.set()
                        elif action == "close":
                            page.close()

                with patch.object(self.service, "_try_auto_solve", side_effect=fake_auto), \
                        patch.object(transport, "_launch_manual_browser", side_effect=launch_manual):
                    outcome = transport.send(
                        self.account, self.storage, self.snapshot, lambda: commits.append(True),
                        stop, PauseControl(), progress,
                    )
            return outcome, logs, manual_browsers, auto_calls, commits
        finally:
            self.service.auto_solve_captcha = False

    def test_no_challenge_never_opens_manual_window(self):
        outcome, logs, browsers, auto_calls, commits = self.run_challenge("success")
        self.assertEqual(outcome.state, "sent", outcome.error)
        self.assertEqual((len(browsers), len(auto_calls), len(commits)), (0, 0, 1))

    def test_passive_verifycenter_iframe_and_empty_container_are_not_captcha(self):
        outcome, logs, browsers, auto_calls, commits = self.run_challenge("passive_verify_frame")
        self.assertEqual(outcome.state, "sent", outcome.error)
        self.assertEqual((len(browsers), len(auto_calls), len(commits)), (0, 0, 1))

    def test_manual_window_without_reproduced_challenge_never_reports_success(self):
        outcome, logs, browsers, auto_calls, commits = self.run_challenge("captcha_not_reproduced", action="missing")
        self.assertEqual(outcome.state, "needs_human", outcome.error)
        self.assertIn("未显示验证码", outcome.error)
        self.assertEqual((len(browsers), len(commits), len(self.server.sent)), (1, 0, 0))
        self.assertFalse(any("人工验证已通过" in message for message in logs))
        self.assertTrue(any("窗口保持打开" in message for message in logs))

    def test_automatic_success_remains_headless_and_sends_once(self):
        outcome, logs, browsers, auto_calls, commits = self.run_challenge("captcha_profile", solve_auto=True)
        self.assertEqual(outcome.state, "sent", outcome.error)
        self.assertEqual((len(browsers), len(auto_calls), len(commits)), (0, 1, 1))
        self.assertEqual(len(self.server.sent), 1)
        self.assertTrue(any("未打开可见浏览器" in line for line in logs))

    def test_auto_failure_hands_off_then_returns_to_headless(self):
        outcome, logs, browsers, auto_calls, commits = self.run_challenge("captcha_profile")
        self.assertEqual(outcome.state, "sent", outcome.error)
        self.assertEqual((len(browsers), len(auto_calls), len(commits)), (1, 1, 1))
        self.assertFalse(browsers[0].is_connected())
        self.assertEqual(len(self.server.sent), 1)
        self.assertTrue(any("恢复无头" in line for line in logs))

    def test_auto_disabled_goes_directly_to_manual(self):
        outcome, logs, browsers, auto_calls, commits = self.run_challenge("captcha_profile", auto=False)
        self.assertEqual(outcome.state, "sent", outcome.error)
        self.assertEqual((len(browsers), len(auto_calls), len(commits)), (1, 0, 1))

    def test_challenge_after_opening_dialog_handled_before_dispatch(self):
        outcome, logs, browsers, auto_calls, commits = self.run_challenge("captcha_after_open")
        self.assertEqual(outcome.state, "sent", outcome.error)
        self.assertEqual((len(browsers), len(commits), len(self.server.sent)), (1, 1, 1))

    def test_challenge_after_submission_is_not_replayed(self):
        outcome, logs, browsers, auto_calls, commits = self.run_challenge("captcha_post_send")
        self.assertEqual(outcome.state, "unknown", outcome.error)
        self.assertEqual((len(browsers), len(commits), len(self.server.sent)), (1, 1, 1))
        self.assertTrue(outcome.halt)

    def test_manual_timeout_retains_needs_human_without_submitting(self):
        outcome, logs, browsers, auto_calls, commits = self.run_challenge("captcha_profile", action="wait")
        self.assertEqual(outcome.state, "needs_human", outcome.error)
        self.assertIn("超时", outcome.error)
        self.assertEqual((len(commits), len(self.server.sent)), (0, 0))
        self.assertFalse(browsers[0].is_connected())

    def test_manual_window_closed_retains_needs_human(self):
        outcome, logs, browsers, auto_calls, commits = self.run_challenge("captcha_profile", action="close")
        self.assertEqual(outcome.state, "needs_human")
        self.assertIn("已关闭", outcome.error)
        self.assertEqual(commits, [])

    def test_manual_stop_is_cancellable_without_submitting(self):
        with self.assertRaises(MessageCancelled):
            self.run_challenge("captcha_profile", action="stop")
        self.assertEqual(self.server.sent, [])


if __name__ == "__main__":
    unittest.main()
