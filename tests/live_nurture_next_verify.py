"""真机验证：养号能不能在无头模式下真正播放并切到下一条（next_video 兜底）。

跑法：python tests/live_nurture_next_verify.py
"""
import os
import sys
import threading
import time

for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(key, None)

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
sys.path.insert(0, SRC)

from dyops.browser import EdgeBrowserService  # noqa: E402
from dyops.config import AppConfig  # noqa: E402
from dyops.database import Database  # noqa: E402
from dyops.nurture_browser import NurtureBrowserTransport  # noqa: E402
from dyops.private_message_runtime import PauseControl  # noqa: E402
from dyops.security import CredentialStore  # noqa: E402

if __name__ == "__main__":
    config = AppConfig()
    db = Database(config.database_path)
    db.initialize()
    account = next(
        (a for a in db.list_accounts() if a.session_status == "valid"), None,
    )
    if account is None:
        raise SystemExit("没有 valid 账号")
    storage = CredentialStore().decrypt_json(account.encrypted_storage_state)
    service = EdgeBrowserService(config)
    stop = threading.Event()
    pause = PauseControl()

    def progress(text):
        print("  ", text)

    transport = NurtureBrowserTransport(service, headless=True)
    with transport:
        print("账号：", account.display_name)
        session = transport.ensure_session(account, storage, stop, pause, progress)
        print("ensure_session:", session)
        if not session.get("ok"):
            raise SystemExit("会话不可用，跳过")

        opened = transport.open_recommend(account.id, stop, pause, progress)
        print("open_recommend:", opened)
        time.sleep(3)
        print("第 0 条 playable =", transport.has_playable_video(account.id),
              "| desc =", (transport.current_video_desc(account.id) or "")[:30])

        ok_count = 0
        for index in range(1, 4):
            started = time.monotonic()
            moved = transport.next_video(account.id, stop, pause)
            cost = round(time.monotonic() - started, 1)
            playable = transport.has_playable_video(account.id)
            desc = (transport.current_video_desc(account.id) or "")[:40]
            print("第 {} 次切下一条: moved={} playable={} 耗时={}s desc={}".format(
                index, moved, playable, cost, desc))
            if moved and playable:
                ok_count += 1
        print("\n切下一条成功 {}/3 次".format(ok_count))
