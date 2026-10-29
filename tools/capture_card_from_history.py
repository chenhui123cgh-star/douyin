"""收取卡片样本：打开「胖子与瘦子」私信，抓取消息列表接口响应 + 卡片气泡 HTML。"""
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
OUT = r"E:\逆向一切\cases\wakeyun-re-2026-10-28\reports\diag\card-sample"
os.makedirs(OUT, exist_ok=True)

db = Database(r"E:\抖鲸私信助手\data\dyops.db")
state = CredentialStore().decrypt_json(db.get_account(RECEIVER_ID).encrypted_storage_state)

captured = []
index = {"n": 0}


def on_response(response):
    url = response.url
    if "imapi" not in url:
        return
    try:
        body = response.body()
    except Exception:
        return
    index["n"] += 1
    path = os.path.join(OUT, "{:03d}-{}".format(index["n"], url.split("?")[0].split("/")[-1][:20]))
    with open(path + ".bin", "wb") as handle:
        handle.write(body)
    request_body = ""
    try:
        request_body = response.request.post_data or ""
    except Exception:
        pass
    captured.append({"url": url[:160], "status": response.status, "size": len(body), "file": path + ".bin",
                     "req_body": request_body[:200]})

request_log = []


def on_request(request):
    if "imapi" not in request.url:
        return
    try:
        body = request.post_data_buffer
    except Exception:
        body = None
    if body:
        index["n"] += 1
        path = os.path.join(OUT, "{:03d}-req-{}".format(index["n"], request.url.split("/")[-1][:20]))
        with open(path + ".bin", "wb") as handle:
            handle.write(body)
        request_log.append({"url": request.url[:160], "file": path + ".bin", "size": len(body)})


with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=str(find_edge_executable()),
                                 channel="msedge", headless=True, args=["--mute-audio"])
    context = browser.new_context(storage_state=state, viewport={"width": 1280, "height": 800},
                                  locale="zh-CN", user_agent=UA)
    page = context.new_page()
    page.on("response", on_response)
    page.on("request", on_request)

    page.goto("https://www.douyin.com/?recommend=1", wait_until="commit", timeout=45000)
    time.sleep(6)
    for text in ("我知道了", "知道了"):
        try:
            button = page.get_by_role("button", name=text, exact=False)
            if button.count():
                button.first.click(timeout=1500)
                time.sleep(0.8)
        except Exception:
            pass

    try:
        page.locator("[data-e2e='im-entry']").first.click(timeout=8000)
        print("已点消息入口")
    except Exception as error:
        print("消息入口失败:", str(error).splitlines()[0][:60])
    time.sleep(8)

    rows = page.evaluate(
        """() => {
        const out = [];
        for (const el of document.querySelectorAll("[data-e2e='conversation-item']")) {
          const r = el.getBoundingClientRect();
          out.push({text: (el.innerText || '').replace(/\\s+/g, ' ').slice(0, 40), y: Math.round(r.top)});
        }
        return out.slice(0, 8); }"""
    )
    print("会话列表:", json.dumps(rows, ensure_ascii=False)[:600])

    if rows:
        page.locator("[data-e2e='conversation-item']").first.click(timeout=8000)
        time.sleep(6)

    bubbles = page.evaluate(
        """() => {
        const out = [];
        for (const el of document.querySelectorAll("[class*='MessageItem'], [class*='messageItem'], [class*='Message']")) {
          const r = el.getBoundingClientRect();
          if (r.width < 60 || r.height < 20) continue;
          const html = el.outerHTML || '';
          out.push({cls: String(el.className).slice(0, 50), w: Math.round(r.width), h: Math.round(r.height),
                    text: (el.innerText || '').replace(/\\s+/g, ' ').slice(0, 60),
                    html: html.slice(0, 400)});
          if (out.length > 12) break;
        }
        return out; }"""
    )
    print("气泡数:", len(bubbles))
    for item in bubbles[:8]:
        print(" -", item["cls"], "|", item["text"][:40])

    with open(os.path.join(OUT, "summary.json"), "w", encoding="utf-8") as handle:
        json.dump({"conversations": rows, "bubbles": bubbles, "responses": captured, "requests": request_log},
                  handle, ensure_ascii=False, indent=1)
    page.screenshot(path=os.path.join(OUT, "chat.png"))
    print("imapi 响应:", len(captured), "| 请求:", len(request_log), "| 目录:", OUT)
    context.close()
    browser.close()
