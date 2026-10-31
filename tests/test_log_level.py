"""日志级别判定：暂停/继续不能报错，计数为 0 的「失败」不能标红，「未成功」不能标绿。"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dyops.ui_common import CollectionLogPanel  # noqa: E402


class LogLevelTests(unittest.TestCase):
    def level(self, text):
        return CollectionLogPanel._level_for(text)

    def test_pause_and_resume_are_plain_info(self):
        for text in (
            "私信任务已暂停；当前发送项会完成回执核验",
            "私信任务已继续",
            "自动回复已暂停；当前这条回复会先做完",
            "自动回复已继续",
            "养号已暂停；当前这条视频会先看完再停",
            "养号已继续",
            "私信任务已停止",
            "操作已停止",
        ):
            self.assertEqual(self.level(text), "信息", text)

    def test_verification_pause_still_warns(self):
        """验证导致的暂停要保留警告，别被「已暂停=信息」掩盖掉。"""
        self.assertEqual(self.level("采集已暂停，请先在账号管理中完成验证。"), "警告")

    def test_negative_success_is_not_green(self):
        self.assertEqual(self.level("已连续 3 次未成功，自动暂停 10 分钟后继续"), "警告")
        self.assertEqual(self.level("关注没成功：抖音拒绝了关注请求"), "警告")

    def test_zero_failure_count_is_not_red(self):
        self.assertEqual(
            self.level("私信任务结束：已发送 4，失败 0，结果未知 0，待人工 0。"), "成功"
        )
        self.assertEqual(
            self.level("私信任务结束：已发送 3，失败 2，结果未知 0，待人工 0。"), "错误"
        )

    def test_real_errors_stay_red(self):
        self.assertEqual(self.level("操作失败：浏览器启动超时"), "错误")
        self.assertEqual(self.level("任务中断（ConnectionError）"), "错误")

    def test_optional_action_results_read_naturally(self):
        self.assertEqual(self.level("附加动作 · 点赞：已点赞"), "成功")
        self.assertEqual(self.level("附加动作 · 关注：跳过：抖音拒绝关注（HTTP 403）"), "警告")


if __name__ == "__main__":
    unittest.main()
