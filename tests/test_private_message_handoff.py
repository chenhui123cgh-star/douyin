"""Original-page operator handoff against a local verification button only."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import threading
import unittest
from unittest.mock import patch

from tests.test_private_message_browser import LocalBrowserTests
from dyops.private_message_browser import PrivateMessageBrowserTransport
from dyops.private_message_handoff import VerificationViewSession
from dyops.private_message_runtime import MessageCancelled, PauseControl


class SamePageVerificationTests(unittest.TestCase):
    setUpClass = classmethod(LocalBrowserTests.setUpClass.__func__)
    tearDownClass = classmethod(LocalBrowserTests.tearDownClass.__func__)
    setUp = LocalBrowserTests.setUp
    tearDown = LocalBrowserTests.tearDown

    def run_view(self, scenario="captcha_not_reproduced", action="click"):
        self.server.case = scenario
        stop, pages, views, logs, commits = threading.Event(), [], [], [], []

        class TestView(VerificationViewSession):
            def publish(inner, png, width, height, geometry):
                super().publish(png, width, height, geometry)
                if inner.actions.qsize() or getattr(inner, "acted", False):
                    return
                inner.acted = True
                if action == "click":
                    box = pages[-1].locator("#fixture-verify").bounding_box()
                    x = (box["x"] + box["width"] / 2 - geometry[0]) / geometry[2]
                    y = (box["y"] + box["height"] / 2 - geometry[1]) / geometry[3]
                    inner.input("down", x, y, geometry)
                    inner.input("up", x, y, geometry)
                elif action == "cancel":
                    inner.cancelled.set()
                elif action == "stop":
                    stop.set()

        def factory():
            view = TestView()
            views.append(view)
            return view

        transport = PrivateMessageBrowserTransport(
            self.service, origin=self.origin, timeout_ms=2000,
            manual_timeout_seconds=1.7 if action == "wait" else 6,
            manual_view_factory=factory,
        )
        original = transport._manual_same_page

        def handoff(account, page, *args):
            pages.append(page)
            return original(account, page, *args)

        with transport, patch.object(transport, "_manual_same_page", side_effect=handoff), \
                patch.object(transport, "_launch_manual_browser", side_effect=AssertionError("new browser must not launch")):
            outcome = transport.send(self.account, self.storage, self.snapshot, lambda: commits.append(True),
                                     stop, PauseControl(), logs.append)
        return outcome, views, logs, commits

    def test_challenge_not_reproduced_on_reload_still_works_on_original_page(self):
        outcome, views, logs, commits = self.run_view()
        self.assertEqual(outcome.state, "sent", outcome.error)
        self.assertEqual((len(views), len(commits), len(self.server.sent)), (1, 1, 1))
        self.assertTrue(views[0].finished.is_set())
        self.assertIsNone(views[0].snapshot())
        self.assertTrue(any("继续同一个无头会话" in message for message in logs))

    def test_cancel_does_not_submit(self):
        outcome, views, logs, commits = self.run_view(action="cancel")
        self.assertEqual(outcome.state, "needs_human", outcome.error)
        self.assertEqual((commits, self.server.sent), ([], []))
        self.assertTrue(views[0].finished.is_set())

    def test_wait_without_human_input_never_claims_success(self):
        outcome, views, logs, commits = self.run_view(action="wait")
        self.assertEqual(outcome.state, "needs_human", outcome.error)
        self.assertFalse(any("人工验证已通过" in message for message in logs))
        self.assertEqual((commits, self.server.sent), ([], []))

    def test_stop_is_cancellable_without_submission(self):
        with self.assertRaises(MessageCancelled):
            self.run_view(action="stop")
        self.assertEqual(self.server.sent, [])

    def test_challenge_after_dispatch_is_never_replayed(self):
        outcome, views, logs, commits = self.run_view("captcha_post_send")
        self.assertNotEqual(outcome.state, "sent")
        self.assertEqual((len(commits), len(self.server.sent)), (1, 1))


# Do not expose the imported fixture TestCase to unittest's module discovery.
del LocalBrowserTests


if __name__ == "__main__":
    unittest.main()
