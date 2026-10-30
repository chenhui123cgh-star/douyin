from __future__ import annotations

from pathlib import Path
import json
import sys
from urllib.parse import quote, urlsplit


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from playwright.sync_api import sync_playwright

from dyops.browser import EdgeBrowserService, response_json_payload, video_records_from_payload
from dyops.config import AppConfig
from dyops.database import Database
from dyops.models import SessionStatus
from dyops.security import CredentialStore


def main() -> int:
    config = AppConfig(database_path=PROJECT_ROOT / "data" / "dyops.db")
    database = Database(config.database_path)
    account = next(
        item
        for item in database.list_accounts()
        if item.session_status == SessionStatus.VALID.value
    )
    state = CredentialStore().decrypt_json(account.encrypted_storage_state)
    seen = set()
    stream_inspected = False

    def describe(value, path="root", depth=0):
        if depth > 6:
            return
        if isinstance(value, dict):
            keys = sorted(str(key) for key in value.keys())
            print("{}.keys={}".format(path, keys))
            for key, child in value.items():
                if isinstance(child, (dict, list)):
                    describe(child, "{}.{}".format(path, key), depth + 1)
        elif isinstance(value, list):
            print("{}=list count={}".format(path, len(value)))
            if value:
                describe(value[0], "{}[0]".format(path), depth + 1)
        else:
            print("{}={}".format(path, type(value).__name__))

    service = EdgeBrowserService(config)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            **service.launch_options(service.browser_executable(), True)
        )
        context = browser.new_context(
            storage_state=state,
            viewport={"width": 600, "height": 600},
        )
        page = context.new_page()

        def observe(response):
            nonlocal stream_inspected
            resource_type = response.request.resource_type
            path = urlsplit(response.url).path
            if resource_type not in ("xhr", "fetch") and "search" not in path.lower():
                return
            key = (response.status, resource_type, path)
            if key not in seen:
                seen.add(key)
                print("{} {} {}".format(*key))
            if path.endswith("/general/search/stream/") and not stream_inspected:
                stream_inspected = True
                print("content_type={}".format(response.headers.get("content-type", "")))
                try:
                    payload = response_json_payload(response)
                    print("json_type={}".format(type(payload).__name__))
                    print("parsed_videos={}".format(len(video_records_from_payload(payload))))
                    if isinstance(payload, dict):
                        print("status_code={}".format(payload.get("status_code")))
                        print("result_status={}".format(payload.get("result_status")))
                        print("ops={}".format(payload.get("ops")))
                        print("search_nil_info={}".format(payload.get("search_nil_info")))
                    describe(payload)
                except Exception as error:
                    body = response.body().decode("utf-8", errors="replace")
                    prefix = body[:500]
                    prefix = prefix.replace("英国", "<keyword>")
                    print("json_error={}".format(type(error).__name__))
                    print("body_length={}".format(len(body)))
                    print("body_prefix={}".format(json.dumps(prefix, ensure_ascii=True)))

        context.on("response", observe)
        url = "https://www.douyin.com/jingxuan/search/{}?type=general".format(
            quote("英国", safe="")
        )
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(12000)
        for _ in range(5):
            page.mouse.wheel(0, 1600)
            page.wait_for_timeout(1500)
        print("page_url={}".format(page.url))
        print("title={}".format(page.title()))
        print("responses={}".format(len(seen)))
        browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
