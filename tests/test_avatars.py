"""账号头像服务：Cookie 拼接、接口解析、下载、圆形裁切、两页共用。"""
from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtCore import QCoreApplication, Qt  # noqa: E402
from PySide6.QtGui import QColor, QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts, True)

from dyops import avatars  # noqa: E402
from dyops.avatars import AvatarService, circular_pixmap, cookie_header  # noqa: E402
from dyops.config import AppConfig  # noqa: E402
from dyops.database import Database  # noqa: E402
from dyops.models import AccountProfile, SessionStatus  # noqa: E402
from dyops.security import CredentialStore  # noqa: E402
from dyops.ui_accounts import AccountsPage  # noqa: E402


class _FakeResponse:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self) -> bytes:
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class AvatarHelpersTests(unittest.TestCase):
    def test_cookie_header_skips_nameless(self):
        cookies = [
            {"name": "sid", "value": "1"},
            {"name": "", "value": "x"},
            {"value": "no-name"},
            {"name": "ttwid", "value": "2"},
        ]
        self.assertEqual(cookie_header(cookies), "sid=1; ttwid=2")

    def test_fetch_avatar_url_reads_largest_first(self):
        payload = (
            b'{"status_code":0,"user":{"avatar_thumb":{"url_list":["https://t/s.jpg"]},'
            b'"avatar_larger":{"url_list":["https://l/l.jpg"]}}}'
        )
        with mock.patch.object(avatars.urllib.request, "urlopen", return_value=_FakeResponse(payload)):
            self.assertEqual(avatars.fetch_avatar_url("SEC", "sid=1"), "https://l/l.jpg")

    def test_fetch_avatar_url_returns_empty_on_error(self):
        with mock.patch.object(avatars.urllib.request, "urlopen", side_effect=OSError("boom")):
            self.assertEqual(avatars.fetch_avatar_url("SEC", "sid=1"), "")
        self.assertEqual(avatars.fetch_avatar_url("", "sid=1"), "")

    def test_download_image_writes_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            dest = Path(temp_dir) / "a.img"
            with mock.patch.object(avatars.urllib.request, "urlopen", return_value=_FakeResponse(b"IMG")):
                self.assertTrue(avatars.download_image("https://x/y.jpg", dest))
            self.assertEqual(dest.read_bytes(), b"IMG")

    def test_download_image_false_when_empty_payload(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            dest = Path(temp_dir) / "a.img"
            with mock.patch.object(avatars.urllib.request, "urlopen", return_value=_FakeResponse(b"")):
                self.assertFalse(avatars.download_image("https://x/y.jpg", dest))


class AvatarServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        config = AppConfig(database_path=os.path.join(self._temp.name, "av.db"))
        self.database = Database(config.database_path)
        self.database.initialize()
        self.account_id = self.database.create_account(
            "头像号", b"state", AccountProfile(nickname="头像号")
        )
        self.database.set_session_status(self.account_id, SessionStatus.VALID)
        self.service = AvatarService(self.database, CredentialStore())

    def tearDown(self) -> None:
        self._temp.cleanup()

    def _write_avatar(self) -> Path:
        path = self.service.cache_path(self.account_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        pixmap = QPixmap(48, 48)
        pixmap.fill(QColor("#1d4ed8"))
        pixmap.save(str(path), "PNG")
        return path

    def test_cache_path_under_data_dir(self):
        expected = Path(self.database.path).parent / "avatars" / "{}.img".format(self.account_id)
        self.assertEqual(self.service.cache_path(self.account_id), expected)

    def test_cached_and_pixmap_after_file_written(self):
        self.assertEqual(self.service.cached(self.account_id), "")
        path = self._write_avatar()
        self.assertEqual(self.service.cached(self.account_id), str(path))
        pixmap = self.service.pixmap(self.account_id, 22)
        self.assertIsNotNone(pixmap)
        self.assertEqual(pixmap.size().width(), 22)

    def test_request_skips_account_without_sec_uid(self):
        account = self.database.get_account(self.account_id)
        called = []
        with mock.patch.object(avatars, "fetch_avatar_url", side_effect=lambda *a: called.append(a) or ""):
            self.service.request(account)
        self.assertEqual(called, [])

    def test_request_missing_account_is_noop(self):
        self.service.request(None)   # 不应抛异常


class UserCellDelegateAvatarTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_delegate_returns_cached_avatar_for_account_id(self):
        """用户列 delegate：UserRole 里有账号 ID 且有缓存图时，必须返回图片。"""
        from PySide6.QtGui import QStandardItem, QStandardItemModel

        from dyops.ui_common import UserCellDelegate

        with tempfile.TemporaryDirectory() as temp_dir:
            config = AppConfig(database_path=os.path.join(temp_dir, "acc.db"))
            database = Database(config.database_path)
            database.initialize()
            account_id = database.create_account(
                "有头像", b"state", AccountProfile(nickname="有头像")
            )
            service = AvatarService(database, CredentialStore())
            path = service.cache_path(account_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            pixmap = QPixmap(40, 40)
            pixmap.fill(QColor("#0f8a5f"))
            pixmap.save(str(path), "PNG")

            delegate = UserCellDelegate(avatar_provider=lambda aid: service.pixmap(aid, 20))
            model = QStandardItemModel(1, 1)
            item = QStandardItem("有头像")
            item.setData(account_id, Qt.ItemDataRole.UserRole)
            model.setItem(0, 0, item)

            self.assertIsNotNone(delegate._avatar_image(model.index(0, 0)))

            # 没有账号 ID（例如别的表）时返回 None → 退回首字头像
            other = QStandardItem("无ID")
            model.setItem(0, 0, other)
            self.assertIsNone(delegate._avatar_image(model.index(0, 0)))


if __name__ == "__main__":
    unittest.main()
