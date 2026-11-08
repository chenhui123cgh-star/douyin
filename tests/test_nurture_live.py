"""养号「是否在直播间」的 URL 判定。

回归的是实机测出来的一个问题：``https://live.douyin.com/`` 这种直播广场页，
URL 里天然带 ``//live``，旧实现用 ``"/live" in url`` 把广场页也判成直播间，
养号于是永远停在「跳过直播」里退不出来。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from dyops.nurture_browser import live_url_reason  # noqa: E402


class LiveUrlReasonTests(unittest.TestCase):
    def test_recommend_feed_is_not_live(self):
        self.assertEqual(live_url_reason("https://www.douyin.com/?recommend=1"), "")

    def test_live_square_is_not_a_room(self):
        self.assertEqual(live_url_reason("https://live.douyin.com/"), "")

    def test_room_id_is_live(self):
        self.assertTrue(live_url_reason("https://live.douyin.com/81420397816").startswith("url:"))

    def test_root_live_path_is_live(self):
        self.assertTrue(live_url_reason("https://www.douyin.com/root/live/123").startswith("url:"))

    def test_room_id_query_is_live(self):
        self.assertTrue(live_url_reason("https://www.douyin.com/?room_id=123").startswith("url:"))


if __name__ == "__main__":
    unittest.main()
