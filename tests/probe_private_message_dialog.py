"""Explicit read-only live DOM diagnostic. No message text input; send routes blocked.

Run manually, not collected by unittest. Writes structural metadata only.
"""
from pathlib import Path
import json
import re
import sys
import threading
from urllib.parse import quote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dyops.config import AppConfig
from dyops.database import Database
from dyops.security import CredentialStore
from dyops.browser import EdgeBrowserService
from dyops.private_message_browser import PrivateMessageBrowserTransport
from dyops.private_message_identity import collect_chat_evidence, evaluate_chat_evidence
from dyops.private_message_runtime import PauseControl


def main():
    config = AppConfig()
    database = Database(config.database_path)
    with database.connect() as conn:
        row = conn.execute("SELECT * FROM private_message_targets WHERE status='发送失败' ORDER BY updated_at DESC LIMIT 1").fetchone()
    if not row:
        raise RuntimeError("没有可用于只读诊断的失败目标")
    target = dict(row)
    accounts = [a for a in database.list_accounts() if a.session_status == "valid"]
    account = next((a for a in accounts if a.id == target.get("sender_account_id")), accounts[0] if accounts else None)
    if not account:
        raise RuntimeError("没有有效账号")
    state = CredentialStore().decrypt_json(account.encrypted_storage_state)
    report = {"mode": "read-only; all send routes blocked; no message/editor writes", "pages": [], "stages": []}
    with PrivateMessageBrowserTransport(EdgeBrowserService(config), headless=True) as transport:
        context = transport.service._new_context(transport._browser, state)
        def guard(route):
            if re.search(r"/message/send/?$|/follow/|/commit/item/digg/|/collect/", urlsplit(route.request.url).path):
                route.abort()
            else:
                route.continue_()
        context.route("**/*", guard)
        page = context.new_page()
        page.set_default_timeout(5000)
        network = []
        def stage(label):
            report["stages"].append({
                "label": label,
                "editors": len(transport._visible(page.locator("[contenteditable='true']"))),
                "dialogs": len(transport._visible(page.locator("[data-e2e='im-dialog']"))),
                "loading": len(transport._visible(page.locator("[class*='commonPageLoading']"))),
                "challenge": transport._has_challenge(page),
            })
        def failed(request):
            parsed = urlsplit(request.url)
            network.append({"host": parsed.hostname, "path": parsed.path[:180],
                            "type": request.resource_type, "failure": request.failure})
        page.on("requestfailed", failed)
        identifier = target.get("sec_uid") or target.get("uid")
        path = "/user/" if target.get("sec_uid") else "/user/profile/"
        page.goto("https://www.douyin.com" + path + quote(identifier, safe=""), wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(2000)
        if transport._has_challenge(page):
            report["status"] = "challenge, diagnostic stopped"
        else:
            buttons = transport._poll(page, lambda: transport._visible(page.get_by_role("button", name="私信", exact=True)), threading.Event()) or []
            if len(buttons) == 1:
                buttons[0].click()
                transport._poll(page, lambda: transport._visible(page.locator("[data-e2e='im-dialog']")), threading.Event())
                stage("after_first_profile_private_click")
                def gate(current):
                    if transport._has_challenge(current):
                        raise RuntimeError("challenge; read-only diagnostic stopped")
                transport._active_gate = gate
                report["prepare_logs"] = []
                try:
                    transport._prepare_dialog(page, threading.Event(), PauseControl(), report["prepare_logs"].append)
                    stage("after_production_prepare_dialog")
                except Exception as error:
                    report["prepare_error"] = str(error).splitlines()[0][:240]
                finally:
                    transport._active_gate = None
            report["component_structure"] = page.locator(
                "[data-e2e='im-dialog'], [data-e2e='conversation-item'], "
                "[class*='RightPanel'], [class*='StackLayoutstackLayer'], "
                "[class*='ConversationHeader'], [data-e2e='msg-input']"
            ).evaluate_all("""nodes => nodes.slice(0,40).map(el => {
                const key = Object.keys(el).find(k => k.startsWith('__reactFiber'));
                let fiber = key && el[key]; const ancestors = [];
                for (let i=0; fiber && i<14; i++,fiber=fiber.return) {
                    const p=fiber.memoizedProps;
                    ancestors.push({depth:i, keys:p && typeof p==='object'?Object.keys(p).filter(k=>!k.startsWith('on')):[],
                        objects:p && typeof p==='object'?Object.fromEntries(Object.entries(p).filter(([k,v])=>k!=='children' && v && typeof v==='object' && !Array.isArray(v)).map(([k,v])=>[k,Object.keys(v).slice(0,35)])):{}});
                }
                return {tag:el.tagName,cls:String(el.className).slice(0,160),ancestors};
            })""")
            dialogs = transport._visible(page.locator("[data-e2e='im-dialog']"))
            if len(dialogs) == 1:
                evidence = collect_chat_evidence(dialogs[0], transport._visible)
                report["identity_check"] = evaluate_chat_evidence(evidence, target, transport.origin)
            report["network_failures"] = network[:40]
            report["dialog_nodes"] = page.locator("[data-e2e='im-dialog']").evaluate_all(
                """(dialogs, targetName) => dialogs.flatMap(dialog => [...dialog.querySelectorAll('*')].slice(0,250).map(el=>({
                    tag:el.tagName,cls:String(el.className).slice(0,160),
                    attrKeys:[...el.attributes].map(a=>a.name),
                    visible:!!el.getClientRects().length,
                    targetNameExact:el.children.length===0 && el.textContent.trim()===targetName,
                    reactKeys:Object.keys(el).filter(k=>k.startsWith('__react')).map(k=>{
                        const o=el[k];return {kind:k.split('$')[0],keys:o && typeof o==='object'?Object.keys(o):[]};
                    })
                })))""",
                target.get("nickname", ""),
            )
            for opened in context.pages:
                for frame in opened.frames:
                    record = {"url": frame.url.split("?")[0], "nodes": []}
                    try:
                        record["nodes"] = frame.evaluate("""() => {
                            const visible = e => !!e.getClientRects().length;
                            const editors = [...document.querySelectorAll('[contenteditable],textarea')].filter(visible);
                            const roots = new Set(editors);
                            for (const el of editors) {let e = el; for(let i=0;i<6 && e;i++,e=e.parentElement) roots.add(e);}
                            for(const e of document.querySelectorAll('[data-e2e]')) if(visible(e)) roots.add(e);
                            return [...roots].slice(0,100).map(e => ({
                                tag:e.tagName,
                                attrs:Object.fromEntries([...e.attributes].filter(a=>['class','data-e2e','role','aria-selected','aria-current','data-state','data-uid','data-user-id','data-sec-uid','data-conversation-id','data-conversation-short-id','contenteditable'].includes(a.name)).map(a=>[a.name,a.value.slice(0,240)])),
                                links:[...e.querySelectorAll('a[href*="/user/"]')].slice(0,5).map(a=>a.getAttribute('href')),
                                children:[...e.children].slice(0,10).map(c=>({tag:c.tagName,cls:String(c.className).slice(0,160),'data-e2e':c.getAttribute('data-e2e')}))
                            }));
                        }""")
                    except Exception as error:
                        record["error"] = type(error).__name__
                    report["pages"].append(record)
    path = Path(config.database_path).parent / "diagnostics" / "private-message-readonly-dom.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(path.resolve())


if __name__ == "__main__":
    main()
