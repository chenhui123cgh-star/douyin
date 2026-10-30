"""真机验证：多账号并行通道（每通道独立浏览器）+ 并行下扫描结果正确。

跑法：python tests/live_parallel_verify.py
"""
import os
import sys
import threading
import time

for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(key, None)

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
sys.path.insert(0, SRC)

from dyops.auto_reply_browser import AutoReplyBrowserTransport  # noqa: E402
from dyops.browser import EdgeBrowserService  # noqa: E402
from dyops.concurrency import run_in_channels  # noqa: E402
from dyops.config import AppConfig  # noqa: E402
from dyops.database import Database  # noqa: E402
from dyops.security import CredentialStore  # noqa: E402


RESULTS = []
RESULTS_LOCK = threading.Lock()


class ScanRunner:
    """模拟真实 runner：每个通道自建 transport（独立浏览器），跑完自己关闭。"""

    def __init__(self, service):
        self.transport = AutoReplyBrowserTransport(service, headless=True)
        self.tag = "-"

    def run(self, jobs, stop_event, progress):
        scanned = 0
        with self.transport:
            for job in jobs:
                started = time.monotonic()
                result = self.transport.scan_conversations(
                    job["account"], job["storage"], 50, stop_event, None, progress,
                )
                cost = time.monotonic() - started
                count = len(result.get("items") or [])
                scanned += count
                with RESULTS_LOCK:
                    RESULTS.append({
                        "account": job["account"].display_name,
                        "ok": bool(result.get("ok")),
                        "count": count,
                        "cost": round(cost, 1),
                        "started_at": round(started - T0, 1),
                        "error": (result.get("error") or "")[:80],
                    })
        return {"scanned": scanned, "state": "completed"}


if __name__ == "__main__":
    T0 = time.monotonic()
    config = AppConfig()
    db = Database(config.database_path)
    db.initialize()
    store = CredentialStore()

    jobs = []
    for account in db.list_accounts():
        if account.session_status != "valid":
            continue
        storage = store.decrypt_json(account.encrypted_storage_state)
        jobs.append({"account": account, "storage": storage})

    print("纳入并行测试的账号：", [j["account"].display_name for j in jobs])
    if not jobs:
        raise SystemExit("没有 valid 账号，跳过")

    channels = min(2, len(jobs))
    service = EdgeBrowserService(config)
    started = time.monotonic()
    summary = run_in_channels(
        jobs,
        lambda: ScanRunner(service),
        channels,
        threading.Event(),
        progress=lambda text: print("  [通道]", text),
    )
    wall = time.monotonic() - started

    print("\n=== 结果 ===")
    for row in sorted(RESULTS, key=lambda item: item["started_at"]):
        print(
            "  {account}: ok={ok} 会话={count} 耗时={cost}s 开始于第{started_at}s {error}".format(**row)
        )
    print("总耗时 {:.1f}s（{} 路并行）".format(wall, channels))
