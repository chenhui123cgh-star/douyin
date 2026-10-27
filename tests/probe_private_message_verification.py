"""Manual read-only challenge diagnostic; never fills or submits a message."""
import json
from pathlib import Path
import re
import sys
from urllib.parse import quote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dyops.config import AppConfig
from dyops.database import Database
from dyops.browser import EdgeBrowserService
from dyops.security import CredentialStore
from dyops.private_message_browser import PrivateMessageBrowserTransport


def inspect(page, transport):
    record = {"detected": transport._has_challenge(page), "frames": []}
    for frame in page.frames:
        parsed = urlsplit(frame.url)
        item = {"frame": parsed.netloc + parsed.path, "main": frame == page.main_frame}
        try:
            if frame != page.main_frame:
                element = frame.frame_element()
                item["embedding"] = element.evaluate("""el => {
                    const r=el.getBoundingClientRect(); const s=getComputedStyle(el);
                    return {x:r.x,y:r.y,width:r.width,height:r.height,opacity:s.opacity,display:s.display,visibility:s.visibility};
                }""")
            item["candidates"] = frame.evaluate("""() => {
                const selectors="#captcha_container,.secsdk-captcha-wrapper,[class*='captcha-verify'],[class*='captcha_verify'],[data-e2e='captcha'],[role='slider'],.secsdk-captcha-drag-icon";
                const prompts=['请完成验证','拖动滑块','完成安全验证','请进行安全验证','向右拖动'];
                return [...document.querySelectorAll(selectors)].slice(0,30).map(el=>{
                    const r=el.getBoundingClientRect(); const chain=[];
                    for(let n=el;n && chain.length<8;n=n.parentElement){const s=getComputedStyle(n);chain.push({tag:n.tagName,cls:String(n.className).slice(0,120),opacity:s.opacity,display:s.display,visibility:s.visibility,pointerEvents:s.pointerEvents});}
                    return {tag:el.tagName,id:el.id,cls:String(el.className).slice(0,160),x:r.x,y:r.y,width:r.width,height:r.height,
                        promptMatches:prompts.filter(p=>el.innerText.includes(p)),chain,
                        children:[...el.querySelectorAll('img,canvas,input,button,[role=slider]')].slice(0,15).map(c=>{const q=c.getBoundingClientRect();const s=getComputedStyle(c);return {tag:c.tagName,cls:String(c.className).slice(0,120),width:q.width,height:q.height,opacity:s.opacity,display:s.display,visibility:s.visibility};})};
                });
            }""")
        except Exception as error:
            item["error"] = type(error).__name__
        record["frames"].append(item)
    return record


def main():
    config = AppConfig()
    database = Database(config.database_path)
    with database.connect() as conn:
        row = conn.execute("SELECT account_id,snapshot_json FROM private_message_attempts ORDER BY rowid DESC LIMIT 1").fetchone()
    account = database.get_account(row["account_id"])
    target = json.loads(row["snapshot_json"])
    storage = CredentialStore().decrypt_json(account.encrypted_storage_state)
    report = {"mode": "read-only; no editor writes or sends; no captcha interaction", "samples": []}
    with PrivateMessageBrowserTransport(EdgeBrowserService(config), headless=True) as transport:
        context = transport.service._new_context(transport._browser, storage)
        context.route("**/*", lambda route: route.abort() if re.search(
            r"/message/send/?$|/follow/|/commit/item/digg/|/collect/", urlsplit(route.request.url).path,
        ) else route.continue_())
        page = context.new_page()
        for label, path in (("home", "/"), ("target", "/user/" + quote(target["sec_uid"], safe=""))):
            try:
                page.goto(transport.origin + path, wait_until="domcontentloaded", timeout=30000)
                for _ in range(5):
                    page.wait_for_timeout(1000)
                    record = inspect(page, transport)
                    record["stage"] = label
                    report["samples"].append(record)
                    if record["detected"]:
                        break
            except Exception as error:
                report["samples"].append({"stage": label, "error": type(error).__name__})
    path = config.database_path.parent / "diagnostics" / "private-message-challenge-readonly.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(path)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
