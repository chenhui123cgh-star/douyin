"""用户页兜底的风控识别测试。

`/user/<sec_uid>` 被风控时会返回 2~7KB 的验证壳。这种页面必须判成"不可用"，
否则会被当成"资料读到了、只是没写手机号"，记成 empty 终态永不重试。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from dyops.browser import _profile_html_is_user_page


class ProfilePageGuardTests(unittest.TestCase):
    def test_short_antibot_shell_is_rejected(self):
        shell = ('<!DOCTYPE html><html><head><script nonce="argus-csp-token">'
                 + "x" * 2400 + "</script></head></html>")
        self.assertLess(len(shell), 10000)
        self.assertFalse(_profile_html_is_user_page(shell, "MS4wLjABAAAA"))

    def test_typical_6k_verification_page_is_rejected(self):
        """实测被风控时返回的就是 6381 字节这种壳。"""
        shell = "<html><body>verify</body></html>" + "y" * 6350
        self.assertFalse(_profile_html_is_user_page(shell, "MS4wLjABAAAA"))

    def test_big_page_containing_sec_uid_is_accepted(self):
        html = "<html>" + "z" * 70000 + '"sec_uid":"MS4wLjABAAAAxyz"' + "z" * 1000
        self.assertTrue(_profile_html_is_user_page(html, "MS4wLjABAAAAxyz"))

    def test_big_page_with_profile_fields_is_accepted(self):
        html = '<html><script>{"signature":"简介","nickname":"用户"}' + "z" * 20000 + "</script></html>"
        self.assertTrue(_profile_html_is_user_page(html, "MS4wLjABAAAA"))

    def test_empty_html_is_rejected(self):
        self.assertFalse(_profile_html_is_user_page("", "MS4wLjABAAAA"))


if __name__ == "__main__":
    unittest.main()
