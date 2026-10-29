"""抓私信卡片样本：以接收账号打开私信页，监听 WebSocket 帧（收发都抓）并落盘。

用法：
    python capture_card_sample.py [秒数]

期间让另一个账号（手机/网页）往这个账号发一条「分享视频到私信」，
脚本会把收到的每一帧存到 cases/diag/ws-frames/ 下，供解析卡片结构。
"""
import json
import os
import sys
import time

sys.path.insert(0, r"E:\抖鲸私信助手\src")

from playwright.sync_api import sync_playwright

from dyops.config import find_edge_executable
from dyops.database import Database
from dyops.security import CredentialStore

RECEIVER_ID = "7f7a3e49-2eb0-4760-bcca-a61707ffb64b"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36 Edg/130.0.0.0"
)
OUT_DIR = r"E:\逆向一切\cases\wakeyun-re-2026-10-28\reports\diag\ws-frames"
SECONDS = int(sys.argv[1]) if len(sys.argv) > 1 else 120
os.makedirs(OUT_DIR, exist_ok=True)

db = Database(r"E:\抖鲸私信助手\data\dyops.db")
state = CredentialStore().decrypt_json(db.get_account(RECEIVER_ID).encrypted_storage_state)

counter = {"sent": 0, "recv": 0}
index = {"n": 0}


def save_frame(direction, payload):
    index["n"] += 1
    counter[direction] += 1
    try:
        data = payload if isinstance(payload, (bytes, bytearray)) else str(payload).encode("utf-8")
    except Exception:
        return
    path = os.path.join(OUT_DIR, "{:05d}-{}.bin".format(index["n"], direction))
    with open(path, "wb") as handle:
        handle.write(data)


with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=str(find_edge_executable()),
                                 channel="msedge", headless=True, args=["--mute-audio"])
    context = browser.new_context(storage_state=state, viewport={"width": 1280, "height": 800},
                                  locale="zh-CN", user_agent=UA)
    page = context.new_page()

    def on_ws(ws):
        if "im" not in ws.url and "douyin" not in ws.url:
            return
        print("WS:", ws.url[:100])
        ws.on("framesent", lambda payload: save_frame("sent", payload))
        ws.on("framereceived", lambda payload: save_frame("recv", payload))

    page.on("websocket", on_ws)
    page.goto("https://www.douyin.com/?recommend=1", wait_until="commit", timeout=45000)
    time.sleep(5)
    try:
        page.get_by_text("消息", exact=True).first.click(timeout=6000)
        print("已打开私信页")
    except Exception as error:
        print("打开私信失败:", str(error).splitlines()[0][:80])
        page.goto("https://www.douyin.com/im", wait_until="commit", timeout=30000)

    print("开始监听 {} 秒，请让另一个账号往「胖子与瘦子」发一条分享卡片…".format(SECONDS))
    started = time.time()
    while time.time() - started < SECONDS:
        time.sleep(5)
        print("  已抓：发送 {} 帧 / 收到 {} 帧".format(counter["sent"], counter["recv"]))
    print("完成，帧目录：", OUT_DIR)
    context.close()
    browser.close()
