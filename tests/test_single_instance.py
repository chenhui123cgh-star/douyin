"""单实例的行为测试（不开窗口、不联网）。

要求只有一条：第二次启动不能再弹「程序已在运行」的提示框，
而是把已经在跑的那个窗口叫到前面，然后自己悄悄退出。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))


class SingleInstanceTests(unittest.TestCase):
    # 测试用独立管道名：本机真开着程序时也不受影响
    NAME = "dyops-test-single-instance"

    def setUp(self) -> None:
        from PySide6.QtNetwork import QLocalServer

        QLocalServer.removeServer(self.NAME)

    def tearDown(self) -> None:
        from PySide6.QtNetwork import QLocalServer

        QLocalServer.removeServer(self.NAME)

    def test_second_instance_hands_off_instead_of_complaining(self) -> None:
        from dyops.main import _activate_running_instance, _claim_single_instance

        class FakeApp:
            pass

        first = _claim_single_instance(FakeApp(), self.NAME)
        try:
            self.assertIsNotNone(first, "第一个实例应该拿到监听")
            # 第二个实例：拿到 None = 直接退出，不弹窗也不抢占
            self.assertIsNone(_claim_single_instance(FakeApp(), self.NAME))
            # 并且它确实通知到了前一个（前一个据此把窗口提到最前）
            self.assertTrue(_activate_running_instance(self.NAME))
        finally:
            first.close()

    def test_pipe_is_released_after_exit(self) -> None:
        """前一个关掉之后必须还能再启动，不然崩一次就再也打不开了。"""
        from dyops.main import _claim_single_instance

        class FakeApp:
            pass

        first = _claim_single_instance(FakeApp(), self.NAME)
        self.assertIsNotNone(first)
        first.close()
        again = _claim_single_instance(FakeApp(), self.NAME)
        self.assertIsNotNone(again)
        again.close()


if __name__ == "__main__":
    unittest.main()
